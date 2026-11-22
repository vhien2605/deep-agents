"""Measure how much of a run the orchestrator delegated.

The design is that the orchestrator plans and delegates while subagents do the
work. A run that quietly breaks that (the orchestrator writing tests itself)
measures a different system, so the CLI reports how the orchestrator's own tool
calls split between delegating (`task`), planning (`write_todos`) and doing
(everything else). Only the main graph's updates are counted: subagent steps
run in their own graphs and are not streamed here.
"""

from collections import Counter

DELEGATE_TOOL = "task"
PLANNING_TOOLS = frozenset({"write_todos"})


class DelegationCounter:
    def __init__(self) -> None:
        self.by_subagent: Counter[str] = Counter()
        self.direct: Counter[str] = Counter()
        self.planning = 0

    def feed(self, update: dict) -> None:
        """Consume one `stream_mode="updates"` item (`{node: payload}`)."""
        for payload in update.values():
            if not isinstance(payload, dict):
                continue
            messages = payload.get("messages", [])
            for message in messages if isinstance(messages, list) else []:
                if getattr(message, "type", "") != "ai":
                    continue
                for call in getattr(message, "tool_calls", None) or []:
                    name = call.get("name", "")
                    if name == DELEGATE_TOOL:
                        self.by_subagent[(call.get("args") or {}).get("subagent_type", "?")] += 1
                    elif name in PLANNING_TOOLS:
                        self.planning += 1
                    else:
                        self.direct[name] += 1

    @property
    def delegated(self) -> int:
        return sum(self.by_subagent.values())

    @property
    def ratio(self) -> float | None:
        """Share of the orchestrator's work calls (excluding planning) that were
        delegations; None when it made none."""
        work = self.delegated + sum(self.direct.values())
        return self.delegated / work if work else None

    def summary(self) -> str:
        ratio = self.ratio
        pct = "n/a" if ratio is None else f"{ratio:.0%}"
        subagents = ", ".join(f"{k}={v}" for k, v in sorted(self.by_subagent.items())) or "-"
        direct = ", ".join(f"{k}={v}" for k, v in sorted(self.direct.items())) or "-"
        return (
            f"Delegation: {pct} of orchestrator work calls were task() delegations "
            f"({self.delegated} delegated: {subagents}; {sum(self.direct.values())} direct: {direct}; "
            f"{self.planning} planning)"
        )
