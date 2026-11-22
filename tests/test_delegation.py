"""Tests for src/delegation.py: how much of a run the orchestrator delegated."""

from types import SimpleNamespace

from src.delegation import DelegationCounter


def _ai(*calls):
    return SimpleNamespace(type="ai", tool_calls=[{"name": n, "args": a} for n, a in calls])


def _update(*messages):
    return {"model": {"messages": list(messages)}}


def test_counts_task_calls_per_subagent():
    counter = DelegationCounter()
    counter.feed(_update(_ai(("task", {"subagent_type": "code-analyzer"}))))
    counter.feed(_update(_ai(("task", {"subagent_type": "test-generator"}), ("task", {"subagent_type": "test-generator"}))))

    assert counter.by_subagent == {"code-analyzer": 1, "test-generator": 2}
    assert counter.delegated == 3
    assert counter.ratio == 1.0


def test_planning_calls_are_not_work():
    counter = DelegationCounter()
    counter.feed(_update(_ai(("write_todos", {}), ("task", {"subagent_type": "code-analyzer"}))))

    assert counter.planning == 1
    assert counter.ratio == 1.0


def test_direct_tool_calls_lower_the_ratio():
    counter = DelegationCounter()
    counter.feed(_update(_ai(("task", {"subagent_type": "test-fixer"}), ("write_file", {}), ("execute", {}), ("execute", {}))))

    assert counter.direct == {"write_file": 1, "execute": 2}
    assert counter.ratio == 0.25


def test_ratio_is_none_when_nothing_was_called():
    counter = DelegationCounter()
    counter.feed(_update(SimpleNamespace(type="ai", tool_calls=[])))
    assert counter.ratio is None
    assert "n/a" in counter.summary()


def test_ignores_tool_results_and_non_dict_payloads():
    counter = DelegationCounter()
    counter.feed({"tools": {"messages": [SimpleNamespace(type="tool", tool_calls=None)]}, "x": None})
    assert counter.delegated == 0 and not counter.direct


def test_summary_names_the_split():
    counter = DelegationCounter()
    counter.feed(_update(_ai(("task", {"subagent_type": "code-analyzer"}), ("write_file", {}))))
    text = counter.summary()
    assert "50%" in text and "code-analyzer=1" in text and "write_file=1" in text
