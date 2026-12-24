"""Strip the orchestrator's hands-on tools so it can only plan and delegate.

deepagents' `FilesystemMiddleware` injects write_file / edit_file / execute into
the main agent whatever `tools=` says, and `permissions=` only covers path
access (not `execute`). This middleware is attached to the main agent only —
subagents do not inherit it — so the specialists keep their full toolset while
the orchestrator is left with todos, read-only inspection, and `task`.
"""

from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import ToolMessage

# Tools that let the orchestrator produce or run tests itself.
ORCHESTRATOR_BLOCKED_TOOLS = frozenset({"write_file", "edit_file", "execute"})


def _name(tool) -> str | None:
    return tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None)


class OrchestratorGuardMiddleware(AgentMiddleware):
    """Hide blocked tools from the model and refuse them if called anyway."""

    def __init__(
        self,
        blocked: frozenset[str] = ORCHESTRATOR_BLOCKED_TOOLS,
        *,
        role: str = "orchestrator",
        advice: str = "Delegate this to the right subagent with the `task` tool.",
    ) -> None:
        super().__init__()
        self._blocked = blocked
        self._role = role
        self._advice = advice

    def _filter(self, request):
        return request.override(
            tools=[t for t in request.tools if _name(t) not in self._blocked]
        )

    def _refusal(self, request) -> ToolMessage | None:
        call = request.tool_call
        if call["name"] not in self._blocked:
            return None
        return ToolMessage(
            content=(
                f"ERROR: the {self._role} may not call `{call['name']}`. {self._advice}"
            ),
            tool_call_id=call["id"],
            name=call["name"],
            status="error",
        )

    def wrap_model_call(self, request, handler):
        return handler(self._filter(request))

    async def awrap_model_call(self, request, handler: Callable[..., Awaitable]):
        return await handler(self._filter(request))

    def wrap_tool_call(self, request, handler):
        return self._refusal(request) or handler(request)

    async def awrap_tool_call(self, request, handler: Callable[..., Awaitable]):
        return self._refusal(request) or await handler(request)


INSPECTION_TOOLS = frozenset({"read_file", "grep", "glob", "ls"})
_READ_LOOP_MARK = "[read-loop]"


class ReadBudgetMiddleware(AgentMiddleware):
    """Cap how much the orchestrator may read before it must delegate.

    On a large project the model keeps reading (170+ calls, millions of tokens)
    instead of handing the work to code-analyzer, until the context is so big
    the endpoint times out. Reading is the subagents' job; the orchestrator gets
    a small budget for orientation, then reads are refused with a pointer back
    to `task`.
    """

    def __init__(
        self,
        limit: int = 12,
        tools: frozenset[str] = INSPECTION_TOOLS,
        message: str | None = None,
        patience: int = 10,
    ) -> None:
        super().__init__()
        self._limit = limit
        self._tools = tools
        self._message = message
        self._patience = patience

    def _used(self, state) -> int:
        from langchain_core.messages import AIMessage

        return sum(
            1
            for m in state.get("messages", [])
            if isinstance(m, AIMessage)
            for c in m.tool_calls
            if c["name"] in self._tools
        )

    def _stop(self, state):
        """End the run when the model keeps reading after being refused.

        Refusing each call is not enough: some runs ignored the error and
        repeated the call 477-588 times until the step limit (23-68M tokens).
        Taking the tools away instead made the model write the call as plain
        text, which the endpoint cannot parse, so the tools stay and the run
        is ended with an explicit reason once the refusals pile up.
        """
        from langchain_core.messages import AIMessage

        messages = state.get("messages", [])
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or not any(
            c["name"] in self._tools for c in last.tool_calls
        ):
            return None
        if self._used(state) <= self._limit + self._patience:
            return None
        return {
            "jump_to": "end",
            "messages": [AIMessage(content=(
                f"{_READ_LOOP_MARK} stopped: {self._used(state)} read/search calls, "
                f"{self._patience} of them after the budget of {self._limit} was refused."
            ))],
        }

    @hook_config(can_jump_to=["end"])
    def after_model(self, state, runtime):
        return self._stop(state)

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state, runtime):
        return self._stop(state)

    def _refusal(self, request) -> ToolMessage | None:
        call = request.tool_call
        if call["name"] not in self._tools:
            return None
        used = self._used(request.state)
        if used <= self._limit:
            return None
        return ToolMessage(
            content=self._message or (
                f"ERROR: read budget of {self._limit} calls is used up. The "
                "orchestrator does not explore the code: delegate with the "
                "`task` tool (code-analyzer to read, path-solver for branches, "
                "test-generator to write) and put what you already know in "
                "`description`."
            ),
            tool_call_id=call["id"],
            name=call["name"],
            status="error",
        )

    def wrap_tool_call(self, request, handler):
        return self._refusal(request) or handler(request)

    async def awrap_tool_call(self, request, handler: Callable[..., Awaitable]):
        return self._refusal(request) or await handler(request)


class SubagentOnceMiddleware(AgentMiddleware):
    """Let the orchestrator call each subagent at most `limit` times.

    The benchmark compares against a baseline that gets one generation attempt
    and one repair, so an orchestrator that can re-delegate until the file is
    right would hold a feedback loop the baseline does not. The cap is enforced
    on the `task` tool call itself: a call is refused when `limit` earlier calls
    (including parallel ones in the same message, in order) went to the same
    `subagent_type`.
    """

    def __init__(self, limit: int = 1) -> None:
        super().__init__()
        self._limit = limit

    def _refusal(self, request) -> ToolMessage | None:
        from langchain_core.messages import AIMessage

        call = request.tool_call
        if call["name"] != "task":
            return None
        kind = (call.get("args") or {}).get("subagent_type")
        earlier = 0
        for message in request.state.get("messages", []):
            if not isinstance(message, AIMessage):
                continue
            for other in message.tool_calls:
                if other["id"] == call["id"]:
                    break
                if other["name"] == "task" and (other.get("args") or {}).get("subagent_type") == kind:
                    earlier += 1
            else:
                continue
            break
        if earlier < self._limit:
            return None
        return ToolMessage(
            content=(
                f"ERROR: `{kind}` has already been called {earlier} time(s) in this run "
                f"and the limit is {self._limit}. Work from the report you already "
                "have; call a subagent you have not used yet, or finish."
            ),
            tool_call_id=call["id"],
            name=call["name"],
            status="error",
        )

    def wrap_tool_call(self, request, handler):
        return self._refusal(request) or handler(request)

    async def awrap_tool_call(self, request, handler: Callable[..., Awaitable]):
        return self._refusal(request) or await handler(request)


_NUDGE_MARK = "[delegation-reminder]"
DELEGATION_NUDGE = (
    f"{_NUDGE_MARK} You ended your turn without delegating, so nothing was "
    "produced: you cannot write files or run commands yourself. Call the `task` "
    "tool now (arguments `subagent_type` and `description`), copying the output "
    "path and every constraint from the request into `description`. "
    "test-generator writes the file; call another subagent first only if you "
    "need what it finds out."
)


class DelegationNudgeMiddleware(AgentMiddleware):
    """Send the orchestrator back to work if it stops before delegating.

    Stripped of write_file/execute it cannot finish a request itself, yet the
    model sometimes reads a few files and answers with no tool call, ending a
    run that produced nothing. If it has never called `task`, push it back at
    most `max_nudges` times; after that let the run end honestly.
    """

    def __init__(self, max_nudges: int = 2) -> None:
        super().__init__()
        self._max = max_nudges

    def _nudge(self, state):
        from langchain_core.messages import AIMessage, HumanMessage

        messages = state["messages"]
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or last.tool_calls:
            return None
        delegated = any(
            isinstance(m, AIMessage) and any(c["name"] == "task" for c in m.tool_calls)
            for m in messages
        )
        nudged = sum(
            isinstance(m, HumanMessage) and _NUDGE_MARK in str(m.content) for m in messages
        )
        if delegated or nudged >= self._max:
            return None
        return {"jump_to": "model", "messages": [HumanMessage(content=DELEGATION_NUDGE)]}

    @hook_config(can_jump_to=["model"])
    def after_model(self, state, runtime):
        return self._nudge(state)

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state, runtime):
        return self._nudge(state)


_MALFORMED_MARK = "[malformed-tool-call]"
MALFORMED_TOOL_CALL_REMINDER = (
    f"{_MALFORMED_MARK} Your last message wrote a tool call as plain text "
    "(`<tool_call>...`), so nothing was executed and the run would have ended. "
    "Call tools only through the function-calling interface. If a tool you "
    "wanted (read_file, grep, glob, ls) is no longer offered, you have read "
    "enough: write the required test file now."
)


class MalformedToolCallMiddleware(AgentMiddleware):
    """Send the agent back to work when its tool call came out as plain text.

    The endpoint sometimes returns a call as literal `<tool_call>` text instead
    of a structured tool call. The graph reads that as a final answer and the
    run ends having done nothing. This is a harness fault, not a result, so it
    is recovered for every configuration alike, at most `max_nudges` times.
    """

    def __init__(self, max_nudges: int = 8) -> None:
        super().__init__()
        self._max = max_nudges

    def _nudge(self, state):
        from langchain_core.messages import AIMessage, HumanMessage

        messages = state["messages"]
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or last.tool_calls:
            return None
        if "<tool_call>" not in str(last.content):
            return None
        nudged = sum(
            isinstance(m, HumanMessage) and _MALFORMED_MARK in str(m.content)
            for m in messages
        )
        if nudged >= self._max:
            return None
        return {"jump_to": "model", "messages": [HumanMessage(content=MALFORMED_TOOL_CALL_REMINDER)]}

    @hook_config(can_jump_to=["model"])
    def after_model(self, state, runtime):
        return self._nudge(state)

    @hook_config(can_jump_to=["model"])
    async def aafter_model(self, state, runtime):
        return self._nudge(state)


_REPEAT_MARK = "[repeat-loop]"


def _signature(call) -> str:
    import json

    return f"{call.get('name')}:{json.dumps(call.get('args') or {}, sort_keys=True, default=str)}"


def _trailing_repeats(messages, current_id=None) -> int:
    """How many of the most recent tool calls are the same call, current included."""
    from langchain_core.messages import AIMessage

    calls = [c for m in messages if isinstance(m, AIMessage) for c in m.tool_calls]
    if current_id is not None:
        ids = [c.get("id") for c in calls]
        if current_id in ids:
            calls = calls[: ids.index(current_id) + 1]
    if not calls:
        return 0
    last = _signature(calls[-1])
    n = 0
    for c in reversed(calls):
        if _signature(c) != last:
            break
        n += 1
    return n


class RepeatedCallMiddleware(AgentMiddleware):
    """Break the loop where the model sends the exact same tool call again and again.

    Seen in ablation runs: `read_file(parse.cc, offset=620, limit=60)` answered
    successfully 394 times in a row until the step limit (40 M tokens, no file).
    The same call with the same result is never a decision about the task, so
    from the `warn_at`-th identical call the result is replaced by an instruction
    to use what it already has, and at `stop_at` the run ends with that reason.
    Applies to every configuration alike.
    """

    def __init__(self, warn_at: int = 3, stop_at: int = 12) -> None:
        super().__init__()
        self._warn = warn_at
        self._stop = stop_at

    def _refusal(self, request) -> ToolMessage | None:
        call = request.tool_call
        n = _trailing_repeats(request.state.get("messages", []), call.get("id"))
        if n < self._warn:
            return None
        return ToolMessage(
            content=(
                f"{_REPEAT_MARK} You have now made this exact call {n} times in a row "
                "and it returns the same result each time. Do not repeat it: you "
                "already have what it gives you. Move to the next step of the task "
                "(plan the test cases and write the test file)."
            ),
            tool_call_id=call["id"],
            name=call["name"],
            status="error",
        )

    def _halt(self, state):
        from langchain_core.messages import AIMessage

        messages = state.get("messages", [])
        last = messages[-1] if messages else None
        if not isinstance(last, AIMessage) or not last.tool_calls:
            return None
        n = _trailing_repeats(messages, last.tool_calls[-1].get("id"))
        if n < self._stop:
            return None
        return {
            "jump_to": "end",
            "messages": [AIMessage(content=f"{_REPEAT_MARK} stopped: the same tool call was made {n} times in a row.")],
        }

    def wrap_tool_call(self, request, handler):
        return self._refusal(request) or handler(request)

    async def awrap_tool_call(self, request, handler: Callable[..., Awaitable]):
        return self._refusal(request) or await handler(request)

    @hook_config(can_jump_to=["end"])
    def after_model(self, state, runtime):
        return self._halt(state)

    @hook_config(can_jump_to=["end"])
    async def aafter_model(self, state, runtime):
        return self._halt(state)
