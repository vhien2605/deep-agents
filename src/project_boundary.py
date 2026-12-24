"""Keep the built-in file tools inside the project under test.

The backend is rooted at the project but uses real paths, so an agent can read
anything the process can: earlier runs' generated tests, other projects, the
benchmark's own results. That makes a measured run non-independent.
deepagents' `permissions=` would express this, but it refuses to combine with a
backend that provides `execute`, so the check is a tool-call middleware instead.

Scope: read_file / write_file / edit_file / ls / glob / grep. The `execute` shell
is not confined (the build and coverage subagents need a real shell).
"""

import posixpath
import re
from collections.abc import Awaitable, Callable
from pathlib import Path

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

FILE_TOOLS = frozenset({"read_file", "write_file", "edit_file", "ls", "glob", "grep"})
# The tools that only look. Extra readable roots (the skills) are open to these.
READ_TOOLS = frozenset({"read_file", "ls", "glob", "grep"})
_PATH_ARGS = ("file_path", "path")
_ABSOLUTE = re.compile(r"^(/|[A-Za-z]:/)")


def is_inside(root: str, candidate: str) -> bool:
    """True if `candidate` (absolute, or relative to `root`) stays within `root`."""
    root = posixpath.normpath(root.replace("\\", "/"))
    path = candidate.replace("\\", "/")
    if not _ABSOLUTE.match(path):
        path = posixpath.join(root, path)
    path = posixpath.normpath(path)
    return path == root or path.startswith(root.rstrip("/") + "/")


class ProjectBoundaryMiddleware(AgentMiddleware):
    """Refuse file-tool calls whose path leaves the project root."""

    def __init__(self, project_root: str | Path, readable: tuple = ()) -> None:
        """`readable`: extra directories the agent may read but never write.

        The skills live outside the project, and the prompt tells the agent to
        follow them. Refusing them made the model repeat the same refused read
        hundreds of times (234 in 40 s) until the step limit.
        """
        super().__init__()
        self._root = Path(project_root).as_posix()
        self._readable = tuple(Path(r).as_posix() for r in readable)

    def _hint(self, value: str) -> str:
        """Say what to send instead.

        The usual cause is a mistyped long absolute path (a hash in the project
        directory name came out with two extra characters); a bare "outside the
        project" made the model resend the same wrong path 250+ times. Point at
        the longest tail of the path that exists under the root.
        """
        parts = [p for p in value.replace("\\", "/").split("/") if p]
        for i in range(len(parts)):
            tail = "/".join(parts[i:])
            if (Path(self._root) / tail).exists():
                return (
                    f"Did you mistype the project path? `{tail}` exists: use the "
                    f"relative path `{tail}` (paths are relative to the project root)."
                )
        return (
            "Use paths relative to the project root (for example `re2/regexp.cc`), "
            "not absolute ones: a long absolute path is easy to mistype."
        )

    def _glob_refusal(self, call) -> ToolMessage | None:
        """A glob pattern that is itself an absolute path outside the project.

        `glob('/**/libgtest_main.so.1.318')` slipped past the path check (the
        path is in `pattern`, not `path`) and scanned the whole disk; the model
        then tried .319, .320 ... 375 times to find out whether GoogleTest is
        installed. It is, as static libraries, and the harness links it.
        """
        pattern = (call.get("args") or {}).get("pattern")
        if call["name"] != "glob" or not isinstance(pattern, str):
            return None
        if not _ABSOLUTE.match(pattern.replace("\\", "/")):
            return None
        fixed = re.split(r"[*?\[{]", pattern, maxsplit=1)[0] or "/"
        if is_inside(self._root, fixed) or any(is_inside(r, fixed) for r in self._readable):
            return None
        return ToolMessage(
            content=(
                f"ERROR: the glob pattern `{pattern}` searches outside the project "
                f"({self._root}). Search inside the project with a relative pattern "
                "(for example `re2/**/*.h`). Do not look for system libraries: "
                "GoogleTest and gmock are installed system-wide (headers in "
                "/usr/include/gtest, static libraries libgtest.a and libgtest_main.a) "
                "and the harness links them, so there is nothing to find or check."
            ),
            tool_call_id=call["id"],
            name=call["name"],
            status="error",
        )

    def _too_long(self, call) -> ToolMessage | None:
        """A "path" no filesystem accepts.

        The model sometimes runs its reply into the path argument. The backend
        then raises OSError (File name too long), which is not a tool result: it
        ends the whole run. Answer it as an ordinary tool error instead.
        """
        for key in _PATH_ARGS:
            value = (call.get("args") or {}).get(key)
            if not isinstance(value, str):
                continue
            parts = value.replace("\\", "/").split("/")
            if len(value.encode()) > 4000 or any(len(x.encode()) > 255 for x in parts):
                return ToolMessage(
                    content=(
                        f"ERROR: `{key}` is not a valid path (it is {len(value)} characters "
                        "long and looks like other text got into it). Send only the path, "
                        "relative to the project root, for example `re2/regexp.cc`."
                    ),
                    tool_call_id=call["id"],
                    name=call["name"],
                    status="error",
                )
        return None

    def _refusal(self, request) -> ToolMessage | None:
        call = request.tool_call
        if call["name"] not in FILE_TOOLS:
            return None
        too_long = self._too_long(call)
        if too_long is not None:
            return too_long
        glob_refusal = self._glob_refusal(call)
        if glob_refusal is not None:
            return glob_refusal
        args = call.get("args") or {}
        for key in _PATH_ARGS:
            value = args.get(key)
            if (
                isinstance(value, str) and value and not is_inside(self._root, value)
                and not (
                    call["name"] in READ_TOOLS
                    and any(is_inside(r, value) for r in self._readable)
                )
            ):
                return ToolMessage(
                    content=(
                        f"ERROR: `{value}` is outside the project ({self._root}). "
                        "Only files under the project root may be read or written. "
                        + self._hint(value)
                    ),
                    tool_call_id=call["id"],
                    name=call["name"],
                    status="error",
                )
        return None

    def wrap_tool_call(self, request, handler):
        return self._refusal(request) or handler(request)

    async def awrap_tool_call(self, request, handler: Callable[..., Awaitable]):
        return self._refusal(request) or await handler(request)
