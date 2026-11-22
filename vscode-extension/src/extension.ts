import * as vscode from "vscode";
import * as cp from "child_process";
import * as fs from "fs";
import * as path from "path";
import * as crypto from "crypto";

/** Run a command to completion, optionally streaming its output. */
function runCommand(
  command: string,
  args: string[],
  cwd?: string,
  onData?: (chunk: string) => void,
): Promise<{ code: number; out: string }> {
  return new Promise((resolve) => {
    let out = "";
    const proc = cp.spawn(command, args, { cwd });
    const collect = (chunk: Buffer) => {
      out += chunk.toString("utf8");
      onData?.(chunk.toString("utf8"));
    };
    proc.stdout.on("data", collect);
    proc.stderr.on("data", collect);
    proc.on("error", (err) => resolve({ code: -1, out: err.message }));
    proc.on("close", (code) => resolve({ code: code ?? -1, out }));
  });
}

/** How to start the Python agent: directly with uv, or inside the Docker image. */
interface Launch {
  command: string;
  args: string[];
  cwd: string;
  key: string; // changes when the process must be restarted (e.g. another workspace)
  dockerPath: string;
  container?: string;
}

type AgentEvent = { id?: string; type: "ready" | "text" | "tool" | "error" | "done"; text?: string };

/** Owns the Python chat agent process (src/chat_server.py, JSON lines over stdio). */
class AgentBridge {
  private proc: cp.ChildProcessWithoutNullStreams | undefined;
  private buffer = "";
  private launched = "";
  private container: string | undefined;
  private dockerPath = "docker";

  constructor(private readonly output: vscode.OutputChannel, private readonly onEvent: (e: AgentEvent) => void) {}

  get running(): boolean {
    return this.proc !== undefined;
  }

  send(request: object, launch: Launch): void {
    // The container mounts one workspace; a different folder needs a new one.
    if (this.proc && this.launched !== launch.key) this.stop();
    if (!this.proc) {
      this.start(launch);
    }
    this.proc!.stdin.write(JSON.stringify(request) + "\n");
  }

  stop(): void {
    const proc = this.proc;
    const container = this.container;
    this.proc = undefined;
    this.container = undefined;
    if (!proc) return;
    // Killing the `docker run` client does not stop the container on Windows
    // (no signal is forwarded), so remove the container by name.
    if (container) {
      cp.spawn(this.dockerPath, ["rm", "-f", container], { stdio: "ignore" }).on("error", () => {});
    }
    // The agent's own children (make, a running test binary) must stop too.
    // On POSIX the agent leads its own process group, so signal the group.
    try {
      if (process.platform !== "win32" && proc.pid) process.kill(-proc.pid, "SIGTERM");
      else proc.kill();
    } catch {
      proc.kill(); // group already gone
    }
  }

  private start(launch: Launch): void {
    this.dockerPath = launch.dockerPath;
    this.launched = launch.key;
    this.container = launch.container;
    this.output.appendLine(`Starting agent: ${launch.command} ${launch.args.join(" ")}`);
    const proc = cp.spawn(launch.command, launch.args, {
      cwd: launch.cwd,
      env: { ...process.env, PYTHONUNBUFFERED: "1", PYTHONUTF8: "1" },
      detached: process.platform !== "win32", // own process group, see stop()
    });
    this.proc = proc;
    this.buffer = "";
    // A failed spawn or a dead child turns writes into EPIPE; without a listener
    // that error would be thrown in the extension host. `exit`/`error` report it.
    proc.stdin.on("error", (err) => this.output.appendLine(`[stdin] ${err.message}`));
    proc.stdout.setEncoding("utf8");
    proc.stdout.on("data", (chunk: string) => {
      this.buffer += chunk;
      let nl: number;
      while ((nl = this.buffer.indexOf("\n")) >= 0) {
        const line = this.buffer.slice(0, nl).trim();
        this.buffer = this.buffer.slice(nl + 1);
        if (!line) continue;
        try {
          this.onEvent(JSON.parse(line));
        } catch {
          this.output.appendLine(`[stdout] ${line}`);
        }
      }
    });
    proc.stderr.setEncoding("utf8");
    proc.stderr.on("data", (chunk: string) => this.output.append(chunk));
    proc.on("error", (err) => {
      if (this.proc === proc) this.proc = undefined; // next message retries the spawn
      this.onEvent({ type: "error", text: `Cannot start agent (${launch.command}): ${err.message}` });
      this.onEvent({ type: "done" });
    });
    proc.on("exit", (code, signal) => {
      this.output.appendLine(`Agent exited (code ${code}, signal ${signal})`);
      if (this.proc === proc) {
        this.proc = undefined;
        this.container = undefined;
        this.onEvent({ type: "done" });
      }
    });
  }
}

class ChatViewProvider implements vscode.WebviewViewProvider {
  private view: vscode.WebviewView | undefined;
  private threadId = crypto.randomUUID();
  private readonly bridge: AgentBridge;

  constructor(private readonly context: vscode.ExtensionContext, private readonly output: vscode.OutputChannel) {
    this.bridge = new AgentBridge(output, (event) => this.post(event));
  }

  dispose(): void {
    this.bridge.stop();
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    const media = vscode.Uri.joinPath(this.context.extensionUri, "media");
    view.webview.options = { enableScripts: true, localResourceRoots: [media] };
    view.webview.html = this.html(view.webview);
    view.webview.onDidReceiveMessage((msg) => {
      if (msg.type === "send" && typeof msg.text === "string") void this.ask(msg.text);
      if (msg.type === "stop") this.stop();
      if (msg.type === "newChat") this.newChat();
      if (msg.type === "ready") this.post({ type: "skills", items: this.skills() });
    });
  }

  newChat(): void {
    // A new chat must not keep receiving the old turn's events.
    this.bridge.stop();
    this.threadId = crypto.randomUUID();
    this.post({ type: "clear" });
  }

  stop(): void {
    // The agent runs one turn at a time, so stopping means killing the process;
    // conversation memory lives in that process and goes with it.
    if (this.bridge.running) {
      this.bridge.stop();
      this.threadId = crypto.randomUUID();
      this.post({ type: "error", text: "Đã dừng. Tin nhắn tiếp theo sẽ bắt đầu cuộc trò chuyện mới." });
      // bridge.stop() detaches the process first, so its exit sends no "done".
      this.post({ type: "done" });
    }
  }

  private async ask(text: string): Promise<void> {
    const fail = (message: string) => {
      this.post({ type: "error", text: message });
      this.post({ type: "done" });
    };
    const workspace = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    if (!workspace) return fail("Open a folder first: the agent looks for projects inside the workspace.");
    const repoPath = this.repoPath();
    if (!repoPath) {
      return fail(
        "Set `unittestAgent.repoPath` to the deep-agents repo (the folder containing src/chat_server.py and .env).",
      );
    }
    const config = vscode.workspace.getConfiguration("unittestAgent");
    const dockerPath = config.get<string>("dockerPath") || "docker";
    let launch: Launch;
    let agentWorkspace = workspace;
    if ((config.get<string>("runMode") || "docker") === "local") {
      const uvPath = config.get<string>("uvPath") || "uv";
      launch = {
        command: uvPath,
        args: ["run", "python", "-m", "src.chat_server"],
        cwd: repoPath,
        key: "local",
        dockerPath,
      };
    } else {
      const image = config.get<string>("dockerImage") || "deepagents-agent";
      const problem = await this.ensureImage(dockerPath, image, repoPath);
      if (problem) return fail(problem);
      // The agent sees the repo at /app and the user's folder at /workspace.
      // .env is read from /app, so no key is ever passed on the command line.
      const container = `unittest-agent-${crypto.randomBytes(4).toString("hex")}`;
      agentWorkspace = "/workspace";
      launch = {
        command: dockerPath,
        args: [
          "run", "--rm", "-i", "--init", "--name", container,
          "-v", `${repoPath}:/app`, "-v", `${workspace}:/workspace`, "-w", "/app",
          "-e", "PYTHONUNBUFFERED=1", "-e", "PYTHONUTF8=1",
          "--entrypoint", "python", image, "-m", "src.chat_server",
        ],
        cwd: repoPath,
        key: `docker:${workspace}`,
        dockerPath,
        container,
      };
    }
    this.bridge.send(
      { id: crypto.randomUUID(), thread_id: this.threadId, workspace: agentWorkspace, message: text },
      launch,
    );
  }

  private building: Promise<string | undefined> | undefined;

  /** Resolves to an error message, or undefined when the image is ready to run. */
  private ensureImage(docker: string, image: string, repoPath: string): Promise<string | undefined> {
    this.building ??= this.prepareImage(docker, image, repoPath).finally(() => (this.building = undefined));
    return this.building;
  }

  private async prepareImage(docker: string, image: string, repoPath: string): Promise<string | undefined> {
    const daemon = await runCommand(docker, ["version", "--format", "{{.Server.Version}}"]);
    if (daemon.code !== 0) {
      return `Docker chưa sẵn sàng (${docker}). Hãy mở Docker Desktop, đợi nó chạy xong rồi gửi lại tin nhắn. ${daemon.out.trim().slice(0, 200)}`;
    }
    if ((await runCommand(docker, ["image", "inspect", image])).code === 0) return undefined;
    this.post({ type: "tool", text: `Lần đầu: đang build image Docker "${image}" (vài phút, xem Output "Unit-test Agent")…` });
    this.output.appendLine(`Building image ${image} from ${repoPath}`);
    const build = await runCommand(docker, ["build", "-t", image, "-f", "Dockerfile", "."], repoPath, (chunk) =>
      this.output.append(chunk),
    );
    return build.code === 0 ? undefined : `Build image thất bại (mã ${build.code}). Xem Output "Unit-test Agent".`;
  }

  private repoPath(): string | undefined {
    const configured = vscode.workspace.getConfiguration("unittestAgent").get<string>("repoPath")?.trim();
    // scripts/setup writes repo-path.txt into the extension, so a team member
    // does not have to set unittestAgent.repoPath by hand.
    const recorded = path.join(this.context.extensionPath, "repo-path.txt");
    const fromSetup = fs.existsSync(recorded) ? fs.readFileSync(recorded, "utf8").trim() : "";
    const candidate = configured || fromSetup || path.resolve(this.context.extensionPath, "..");
    return fs.existsSync(path.join(candidate, "src", "chat_server.py")) ? candidate : undefined;
  }

  /** Skills offered as "/" commands: name + description from each SKILL.md frontmatter. */
  private skills(): { name: string; description: string }[] {
    const repoPath = this.repoPath();
    if (!repoPath) return [];
    const dir = path.join(repoPath, "skills");
    const items: { name: string; description: string }[] = [];
    for (const entry of fs.existsSync(dir) ? fs.readdirSync(dir).sort() : []) {
      const file = path.join(dir, entry, "SKILL.md");
      if (!fs.existsSync(file)) continue;
      const front = /^---\r?\n([\s\S]*?)\r?\n---/.exec(fs.readFileSync(file, "utf8"))?.[1] ?? "";
      const description = /^description:\s*(.+)$/m.exec(front)?.[1].trim() ?? "";
      // The command is the folder name: that is what src/chat.py looks up.
      items.push({ name: entry, description });
    }
    return items;
  }

  private post(message: object): void {
    this.view?.webview.postMessage(message);
  }

  private html(webview: vscode.Webview): string {
    const nonce = crypto.randomBytes(16).toString("hex");
    const asset = (name: string) =>
      webview.asWebviewUri(vscode.Uri.joinPath(this.context.extensionUri, "media", name));
    return /* html */ `<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${webview.cspSource} data:; style-src ${webview.cspSource}; font-src ${webview.cspSource}; script-src 'nonce-${nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="${asset("chat.css")}">
</head>
<body>
<div id="log"></div>
<div id="composer">
  <div class="box">
    <textarea id="input" rows="1" placeholder="Nhắn cho agent…"></textarea>
    <button id="send" title="Gửi"></button>
  </div>
  <div class="hint">Enter để gửi · Shift+Enter xuống dòng · / để xem lệnh</div>
</div>
<script nonce="${nonce}" src="${asset("marked.umd.js")}"></script>
<script nonce="${nonce}" src="${asset("chat.js")}"></script>
</body>
</html>`;
  }
}

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel("Unit-test Agent");
  const provider = new ChatViewProvider(context, output);
  context.subscriptions.push(
    output,
    provider,
    vscode.window.registerWebviewViewProvider("unittestAgent.chat", provider, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.commands.registerCommand("unittestAgent.newChat", () => provider.newChat()),
    vscode.commands.registerCommand("unittestAgent.stop", () => provider.stop()),
  );
}

export function deactivate(): void {}
