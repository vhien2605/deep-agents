# deep-agents-unittest

*English · [Tiếng Việt](README.vi.md)*

A deep agent that generates unit tests for **C++, Python, and Java** projects, built on [`deepagents`](https://docs.langchain.com/labs/deep-agents/overview) (LangChain). The agent detects the project language on its own (Makefile → C++/make/lcov; pyproject.toml/uv.lock → Python/pytest/coverage.py; pom.xml → Java/Maven/JUnit 5/JaCoCo) and loads the matching skill set.

It runs a loop: **analyze the source (tree-sitter) → generate tests → build & self-repair (make) → measure coverage (gcov/lcov) → repeat** until the coverage threshold is met.

## Architecture

```
main.py (CLI)
└── create_cpp_unittest_agent(project_root)          # src/agent.py
    ├── Model: from .env — LLM_PROVIDER openai (any OpenAI-compatible endpoint) · openrouter · anthropic
    ├── Backend: LocalShellBackend(root=project)      # read/write/edit/glob/grep/execute on the real project
    ├── Skills (progressive disclosure, skills/*/SKILL.md)
    │   ├── C++:     cpp-analysis · make-build · coverage-lcov
    │   ├── Python:  python-analysis · pytest-testing · coverage-py
    │   ├── Java:    java-analysis · maven-junit · coverage-jacoco
    │   ├── Shared:  test-repair — self-repair loop, tells a wrong test from a real bug
    │   └── Shared:  symbolic-execution — solves path constraints with Z3
    ├── Tools (src/tools/)
    │   ├── analysis.py  — analyze_source_file, get_function_source, list_source_files
    │   │                  (tree-sitter cpp + python + java, multi-language)
    │   ├── build.py     — make_target (C++), run_command (pytest/coverage/mvn...), run_test_binary
    │   ├── coverage.py  — coverage_report (lcov) + coverage_py_report (coverage.py)
    │   │                  + jacoco_report (JaCoCo XML) — all on one JSON schema
    │   └── symbolic.py  — solve_branch_inputs, extract_path_conditions,
    │                      solve_path_constraints (engine in src/symbolic.py, Z3)
    └── Subagents (context isolation, one job each)
        ├── code-analyzer    — map the codebase, score by branch_count, read-only
        ├── path-solver      — solve path conditions → concrete inputs per branch
        ├── test-generator   — write test files following the project's conventions
        ├── test-fixer       — build → read errors → fix tests → repeat until green
        └── coverage-auditor — measure lcov, list uncovered functions/lines
```

The orchestrator plans with a todo list (LangChain's `TodoListMiddleware`, registered explicitly in `src/agent.py` — as of deepagents 0.7 it is no longer included by default), and decides after every report which subagent to call next. There is no fixed sequence of stages; the prompt states when each subagent is worth calling and what must be true at the end.

### Symbolic execution in the loop

For branches whose inputs are hard to find by reading, the orchestrator can call path-solver:
`solve_branch_inputs` parses the AST, builds each branch's path condition, translates it
to Z3 syntax, and solves it. Results come in three shapes — `sat` (concrete inputs that
enter the branch), `unsat` (the branch is **unreachable** → dead code, no test written),
and `skipped` (something could not be translated, with the reason). This spares the agent
from guessing inputs and burning a generate → build → measure cycle.

The translator handles: `&&`/`||`/`!`, `and`/`or`/`not`, Python chained comparisons
(`0 < b < 2`), C/Java integer promotion (`BitVec32` meeting `BitVec64` becomes
`SignExt`/`ZeroExt`), unsigned comparison (`ULT`/`UGT`), literal suffixes (`3L`, `10u`),
and `len(s)` / `s.length()` / `strlen(s)` → `Length`. Anything it cannot translate (calls
to other functions, field access, locals that are not parameters) is **reported** rather
than guessed.

## Requirements

- `g++`/`clang++`, `make`, `lcov` (macOS: `brew install lcov`)
- A `.env` file at the repo root (copy from `.env.example`). `LLM_PROVIDER` picks
  `openai` (any OpenAI-compatible endpoint), `openrouter`, or `anthropic`:
  ```
  LLM_PROVIDER=openai
  LLM_BASE_URL=http://host01:9207/v1
  LLM_API_KEY=sk-...
  LLM_MODEL=zai-org/GLM-5.2
  ```
- `uv sync` to install the Python dependencies

## Running

```bash
# Demo: the bundled calculator project (which has no tests yet)
uv run main.py --project examples/demo_calculator

# A real project, 90% coverage threshold, with extra instructions
uv run main.py --project /path/to/cpp/project --coverage 90 \
    --task "Only generate tests for src/parser.cpp, use doctest"
```

The target project needs a `Makefile` with a `test` target (build + run tests). A `coverage` target (build with `--coverage`, run tests, emit `coverage.info`) is optional — without it, the agent builds an instrumented binary itself and calls `lcov --capture` (see `skills/coverage-lcov/SKILL.md`).

## Using the VS Code extension (chat with the agent)

Instead of running commands, chat with the agent in a VS Code side panel: name the project to test and the agent finds it, generates tests, builds, repairs, measures coverage and reports back, with the reply streamed token by token. Full step-by-step guide (Vietnamese): [README.vi.md](README.vi.md#hướng-dẫn-dùng-extension-vs-code-chat-với-agent).

**Install** (needs Node.js ≥ 18, VS Code ≥ 1.90):

```bash
uv sync
cd vscode-extension && npm install && npm run package
code --install-extension unittest-agent-0.1.0.vsix
```

**Configure**: `.env` as in [Requirements](#requirements) (for recent Claude models also set `LLM_TEMPERATURE=none`; they reject `temperature`). In VS Code settings set `unittestAgent.repoPath` to this repo's absolute path (required for a `.vsix` install) and, if `uv` is not on VS Code's PATH, `unittestAgent.uvPath`.

**Use**: open the folder to test, click the **Unit-test Agent** icon in the activity bar, and type e.g. *"write tests for this project, 90% coverage"*. The agent writes test files into the real project — commit first. Logs: Output panel → *Unit-test Agent*.

| `/` command | Effect |
|---|---|
| `/test [coverage]` | Generate tests for the open project (default 80%) |
| `/projects` | List projects in the workspace |
| `/new` · `/stop` | New conversation · stop the running agent (also loses the conversation) |
| `/help` | Table of commands and skills |
| `/<skill> [request]` | Run with a skill from `skills/`, e.g. `/pytest-testing only utils.py`; the agent reads its `SKILL.md` first |

How it works: the extension spawns `uv run python -m src.chat_server` (JSON lines over stdio, protocol documented in that file). The chat agent in `src/chat.py` has two tools, `find_projects` and `generate_tests`; the latter runs the same agent as `main.py`. Only the chat model streams (`build_chat_model(streaming=True)`); the inner agent keeps streaming off.

## Step budget (`recursion_limit`)

LangGraph counts every node execution as one super-step, and one agent turn costs three of them (`model` → `TodoListMiddleware.after_model` → `tools`), so a limit of N allows only about **N/3 tool calls**. LangGraph's own default of 200 is ~66 tool calls, which the analyze → solve → generate → fix → measure loop exhausts on any non-trivial project, and the run dies with `GraphRecursionError`.

The default here is therefore **1200** (`config.DEFAULT_RECURSION_LIMIT`, about 400 tool calls; 600 let about 14% of the methods in a trial run reach the limit), overridable per run with `--recursion-limit`, globally with `AGENT_RECURSION_LIMIT` in `.env`. Every subagent inherits the same budget for its own run — and because a `GraphRecursionError` raised inside a subagent propagates out of the `task` tool, one runaway subagent ends the whole session.

Raising the budget is not a substitute for terminating: the orchestrator, test-fixer, and coverage-auditor prompts carry explicit stop conditions (missing toolchain, unmeasurable coverage, two iterations with no coverage gain, iteration caps), and a missing `make`/`g++`/`lcov`/`mvn` is reported as `TOOLCHAIN MISSING` — a terminal error the agent is told never to retry.

## Running in Docker (VS Code extension)

By default the extension (`vscode-extension/`) runs the agent inside a Docker image built from the
root `Dockerfile` (g++, make, lcov, GoogleTest, Python deps), so tests are compiled and measured
with one fixed Linux toolchain — also on Windows. The repo is mounted at `/app` (so `.env` is read
from there) and the folder open in VS Code at `/workspace`. The image is built automatically on
the first message; build it by hand with `docker build -t deepagents-agent .`.

Settings: `unittestAgent.runMode` (`docker` | `local`), `unittestAgent.dockerImage`,
`unittestAgent.dockerPath`, `unittestAgent.repoPath`. Use `local` to run `uv run python -m
src.chat_server` on the host instead.


### Team setup

```bash
scripts/setup.sh        # Linux / macOS / Git Bash
scripts\setup.ps1       # Windows PowerShell
```

The script creates `.env` from `.env.example` if missing (fill in the API key), builds the
extension, installs it into VS Code, records where the repo lives (no need to set
`unittestAgent.repoPath`) and builds the Docker image. It needs Node.js 18+, the `code`
command and Docker. Afterwards reload VS Code, open a project folder and open the
**Unit-test Agent** view.

## Benchmark (`bench/`, reference only)

`bench/` is the evaluation harness used for the experiments: it measures the agent the way the
CITYWALK paper measures C++ unit-test generators (one agent run per focal method, then
compile / execute / cover the result and report per-method CSR, EPR, line/branch coverage and
mutation score). It is kept for reference and reproducibility. It is **not** part of the
extension, which always runs the full agent. See [`bench/README.md`](bench/README.md) for the
commands and the output columns; it has its own `bench/Dockerfile` (clang/llvm-cov, gcovr).

The experiments of the thesis are listed in [`bench/README-kltn.md`](bench/README-kltn.md).

## Tests

The test suite runs offline — no LLM, no API key:

```bash
uv run --with pytest pytest -q
```

## Safety rules baked into the prompts

- Never modify production source to make a test pass — fix the test instead.
- When a test exposes a real bug, keep the correct assertion, mark it `// BUG:`, and report it.
- No "fixing" by deleting assertions or loosening expectations until things pass.

Note: `LocalShellBackend` lets the agent run a real shell on your machine — use it only for local projects you trust, or wrap it in a sandbox/container when running unfamiliar code.
