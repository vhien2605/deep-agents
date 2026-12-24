"""generate_for_method records who the orchestrator delegated to and how it ended."""

from langchain_core.messages import AIMessage, HumanMessage

from bench import runner
from bench.discover import FocalMethod

FOCAL = FocalMethod("a.cc", "f", "int f(int)", 1, 5, 3, 2)


class FakeAgent:
    def __init__(self, updates):
        self._updates = updates

    def stream(self, *_a, **_k):
        yield from self._updates


def _task(subagent):
    return AIMessage(content="", tool_calls=[
        {"name": "task", "id": "t", "args": {"description": "d", "subagent_type": subagent}}
    ])


def test_records_delegations_nudges_and_final_message(tmp_path):
    updates = [
        {"model": {"messages": [AIMessage(content="<tool_call>write_file ...")]}},
        {"nudge": {"messages": [HumanMessage(content="[delegation-reminder] delegate")]}},
        {"model": {"messages": [_task("path-solver")]}},
        {"model": {"messages": [_task("test-generator")]}},
        {"model": {"messages": [AIMessage(content="all done")]}},
    ]
    result = runner.generate_for_method(
        FakeAgent(updates), tmp_path, FOCAL, 0, recursion_limit=10
    )
    assert result.delegations == ["path-solver", "test-generator"]
    assert result.nudges == 1
    assert result.final_message == "all done"
    assert result.tool_calls["task"] == 2


def test_a_run_that_never_delegates_is_visible(tmp_path):
    updates = [{"model": {"messages": [AIMessage(content="I cannot write files.")]}}]
    result = runner.generate_for_method(
        FakeAgent(updates), tmp_path, FOCAL, 0, recursion_limit=10
    )
    assert result.delegations == []
    assert result.final_message == "I cannot write files."
    assert not result.wrote_file


class RecordingAgent(FakeAgent):
    """Keeps the task text the harness sent, so prompts can be asserted on."""

    def stream(self, payload, *_a, **_k):
        self.task = payload["messages"][0]["content"]
        yield from self._updates


def _task_text(tmp_path, **kwargs):
    agent = RecordingAgent([])
    runner.generate_for_method(agent, tmp_path, FOCAL, 0, recursion_limit=10, **kwargs)
    return agent.task


def test_task_prompt_tells_the_orchestrator_to_delegate(tmp_path):
    task = _task_text(tmp_path)
    assert "you cannot write files or run commands yourself" in task
    assert "`task`" in task
    assert "NOT available" not in task


def test_an_ablated_subagent_is_named_as_unavailable(tmp_path):
    task = _task_text(tmp_path, ablate=frozenset({"path-solver", "test-fixer"}))
    assert "NOT available in this run" in task
    assert "path-solver, test-fixer" in task
    assert "its work yourself" in task
    assert "you cannot write files or run commands yourself" not in task


def test_single_agent_task_does_not_talk_about_delegating(tmp_path):
    task = _task_text(tmp_path, ablate=frozenset({"subagents"}))
    assert "single agent" in task
    assert "delegat" not in task
    assert "orchestrator" not in task


def test_without_a_generator_the_orchestrator_writes_the_file_itself(tmp_path):
    task = _task_text(tmp_path, ablate=frozenset({"test-generator"}))
    assert "test-generator" in task
    assert "do that work directly" in task
    assert "delegate the writing to test-fixer" not in task
