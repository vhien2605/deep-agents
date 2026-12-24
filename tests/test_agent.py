"""Tests for src/agent.py — model selection and subagent/tool wiring."""

import pytest
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from src import agent as agent_module
from src.agent import create_cpp_unittest_agent
from src.orchestrator_guard import ORCHESTRATOR_BLOCKED_TOOLS, OrchestratorGuardMiddleware


@pytest.fixture
def project(tmp_path):
    (tmp_path / "main.cpp").write_text("int main() { return 0; }\n")
    return tmp_path


def test_missing_project_root_raises(tmp_path):
    with pytest.raises(FileNotFoundError, match="project root not found"):
        create_cpp_unittest_agent(tmp_path / "nope", model=FakeListChatModel(responses=["x"]))


def test_explicit_model_is_used_without_touching_the_env(project, monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("must not build a model when one is supplied")

    monkeypatch.setattr(agent_module, "build_chat_model", fail)
    assert create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"])) is not None


def test_orchestrator_only_gets_read_only_analysis_tools(project, monkeypatch):
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))

    names = {t.name for t in captured["tools"]}
    assert names == {"analyze_source_file", "get_function_source", "list_source_files"}
    assert any(isinstance(m, OrchestratorGuardMiddleware) for m in captured["middleware"])


def test_full_orchestrator_holds_every_tool_and_keeps_its_subagents(project, monkeypatch):
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    model = FakeListChatModel(responses=["x"])
    create_cpp_unittest_agent(project, model=model, restrict_orchestrator=False)
    assert {"solve_branch_inputs", "make_target", "coverage_report"} <= {t.name for t in captured["tools"]}
    assert len(captured["subagents"]) == 5
    assert "You cannot write files" not in captured["system_prompt"]
    assert "@@" not in captured["system_prompt"]
    assert not any(isinstance(m, OrchestratorGuardMiddleware) for m in captured["middleware"])
    with pytest.raises(ValueError, match="cannot be combined"):
        create_cpp_unittest_agent(
            project, model=model, restrict_orchestrator=False, ablate=["path-solver"])


def test_orchestrator_cannot_see_write_or_execute_tools(project):
    """End-to-end: the model request for the main agent lacks the hands-on tools."""
    seen = {}

    class Spy(FakeListChatModel):
        def bind_tools(self, tools, **kwargs):
            seen["tools"] = {t["function"]["name"] if isinstance(t, dict) else t.name for t in tools}
            return self

    agent = create_cpp_unittest_agent(project, model=Spy(responses=["done"]))
    agent.invoke({"messages": [{"role": "user", "content": "hi"}]})

    assert {"write_todos", "task"} <= seen["tools"]
    assert not seen["tools"] & ORCHESTRATOR_BLOCKED_TOOLS


def test_path_solver_subagent_is_registered_with_the_solver_tools(project, monkeypatch):
    captured = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return "agent"

    monkeypatch.setattr(agent_module, "create_deep_agent", fake_create)
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))

    subagents = {s["name"]: s for s in captured["subagents"]}
    assert "path-solver" in subagents
    assert "solve_branch_inputs" in {t.name for t in subagents["path-solver"]["tools"]}
    # The generator needs them too, so it can solve a branch it was not given.
    assert "solve_branch_inputs" in {t.name for t in subagents["test-generator"]["tools"]}


def test_the_orchestrator_prompt_leaves_the_order_of_subagents_open(project, monkeypatch):
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))

    prompt = captured["system_prompt"]
    assert "no fixed sequence of stages" in prompt
    assert "path-solver first" not in prompt
    for name in ("code-analyzer", "path-solver", "test-generator", "test-fixer", "coverage-auditor"):
        assert f"- {name}:" in prompt

    from bench.runner import FULL_PIPELINE_POLICY
    from src.orchestrator_guard import DELEGATION_NUDGE

    assert "path-solver" not in FULL_PIPELINE_POLICY.format(name="f")
    assert "path-solver first" not in DELEGATION_NUDGE


def test_skills_directory_is_passed_through(project, monkeypatch):
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))
    assert captured["skills"] and captured["skills"][0].endswith("skills")


def test_coverage_target_reaches_the_prompt(project, monkeypatch):
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, coverage_target=95.0, model=FakeListChatModel(responses=["x"]))
    assert "95.0" in captured["system_prompt"]


def test_todo_middleware_is_registered(project, monkeypatch):
    """deepagents >= 0.7 dropped the built-in todo list, but the orchestrator
    prompt still tells the agent to plan with one — so we must pass it."""
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))
    assert any(isinstance(m, TodoListMiddleware) for m in captured["middleware"])


def test_write_todos_is_bound_to_the_real_agent(project):
    """End-to-end guard: the compiled graph actually exposes write_todos."""
    agent = create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))
    tools_node = agent.nodes["tools"]
    tools_node = getattr(tools_node, "bound", tools_node)
    assert "write_todos" in tools_node.tools_by_name


def test_orchestrator_prompt_states_the_task_call_shape(project, monkeypatch):
    """The model kept passing a `prompt` argument that `task` rejects, wasting a
    turn on every first delegation; the prompt must name the real arguments."""
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))
    prompt = " ".join(captured["system_prompt"].split())
    assert "`subagent_type`" in prompt and "`description`" in prompt
    assert "no `prompt` argument" in prompt


def test_orchestrator_prompt_delegates_a_concrete_write_request(project, monkeypatch):
    """Without write_file the orchestrator once read for 20+ calls and ended its
    turn on a "write the tests to <path>" request without delegating."""
    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]))
    prompt = " ".join(captured["system_prompt"].split())
    assert "cannot write files or run commands yourself" in prompt
    assert "exact path given" in prompt
    assert "nothing was produced" in prompt


def test_auditor_prompt_limits_scope_to_line_coverage():
    from src import prompts

    text = " ".join(prompts.AUDITOR_PROMPT.split())
    assert "LINE coverage only" in text
    assert "do not probe" in text


def test_orchestrator_is_nudged_when_it_stops_before_delegating(project):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    script = iter([
        AIMessage(content="I read it; nothing more to do."),           # stops early
        AIMessage(content="", tool_calls=[{
            "name": "task", "id": "c1",
            "args": {"description": "write tests", "subagent_type": "general-purpose"},
        }]),
        AIMessage(content="sub done"),
        AIMessage(content="finished"),
    ])
    agent = create_cpp_unittest_agent(project, model=Fake(messages=script))
    result = agent.invoke({"messages": [{"role": "user", "content": "go"}]})

    texts = [str(m.content) for m in result["messages"]]
    assert any("[delegation-reminder]" in t for t in texts)
    assert any(getattr(m, "name", "") == "task" for m in result["messages"])
    assert texts[-1] == "finished"


def test_nudge_is_bounded_and_skipped_after_delegation(project):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    stubborn = iter([AIMessage(content=f"no {i}") for i in range(6)])
    agent = create_cpp_unittest_agent(project, model=Fake(messages=stubborn))
    result = agent.invoke({"messages": [{"role": "user", "content": "go"}]})
    reminders = [m for m in result["messages"] if "[delegation-reminder]" in str(m.content)]
    assert len(reminders) == 2     # bounded, then the run ends


def test_generator_prompt_checks_the_namespace_before_using_a_symbol():
    from src import prompts

    text = " ".join(prompts.GENERATOR_PROMPT.split())
    assert "grep the declaring header for the `namespace`" in text
    assert "Trust the header" in text


def test_boundary_path_check():
    from src.project_boundary import is_inside

    assert is_inside("/work/proj", "/work/proj/a.cc")
    assert is_inside("/work/proj", "tests/a.cc")
    assert is_inside("/work/proj", "/work/proj")
    assert not is_inside("/work/proj", "/work/proj2/a.cc")
    assert not is_inside("/work/proj", "/scratch/re2_out/x.cpp")
    assert not is_inside("/work/proj", "../other/a.cc")
    assert not is_inside("/work/proj", "/work/proj/../secret")


def test_every_agent_is_confined_to_the_project(project):
    """End-to-end: each role's file tools refuse a path outside the project."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    for subagent in ("code-analyzer", "path-solver", "test-generator", "test-fixer",
                     "coverage-auditor", "general-purpose"):
        (project / "inside.txt").write_text("project file")
        script = iter([
            AIMessage(content="", tool_calls=[{"name": "task", "id": "t", "args": {
                "description": "x", "subagent_type": subagent}}]),
            AIMessage(content="", tool_calls=[
                {"name": "read_file", "id": "a", "args": {"file_path": "/etc/hostname"}},
                {"name": "read_file", "id": "b", "args": {"file_path": "inside.txt"}},
            ]),
            AIMessage(content="sub done"),
            AIMessage(content="done"),
        ])
        agent = create_cpp_unittest_agent(project, model=Fake(messages=script))
        result = agent.invoke({"messages": [{"role": "user", "content": "go"}]})
        # Sub-agent tool messages are not in the parent's list; the run completing
        # without the outside read leaking is checked via the middleware unit below.
        assert result["messages"][-1].content == "done"


def test_boundary_middleware_refuses_outside_calls(tmp_path):
    from types import SimpleNamespace

    from src.project_boundary import ProjectBoundaryMiddleware

    mw = ProjectBoundaryMiddleware(tmp_path)
    def call(name, **args):
        return SimpleNamespace(tool_call={"name": name, "id": "1", "args": args})

    assert mw._refusal(call("read_file", file_path="/etc/passwd")).status == "error"
    assert mw._refusal(call("grep", pattern="x", path=str(tmp_path.parent))).status == "error"
    assert mw._refusal(call("read_file", file_path="src/a.cc")) is None
    assert mw._refusal(call("grep", pattern="x")) is None            # defaults to the root
    assert mw._refusal(call("execute", command="ls /")) is None      # shell is out of scope
    assert mw._refusal(call("task", description="/etc/passwd")) is None


def test_boundary_path_check():
    from src.project_boundary import is_inside

    assert is_inside("/work/proj", "/work/proj/a.cc")
    assert is_inside("/work/proj", "tests/a.cc")
    assert is_inside("/work/proj", "/work/proj")
    assert not is_inside("/work/proj", "/work/proj2/a.cc")
    assert not is_inside("/work/proj", "/scratch/re2_out/x.cpp")
    assert not is_inside("/work/proj", "../other/a.cc")
    assert not is_inside("/work/proj", "/work/proj/../secret")


def test_every_agent_is_confined_to_the_project(project):
    """End-to-end: each role's file tools refuse a path outside the project."""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    for subagent in ("code-analyzer", "path-solver", "test-generator", "test-fixer",
                     "coverage-auditor", "general-purpose"):
        (project / "inside.txt").write_text("project file")
        script = iter([
            AIMessage(content="", tool_calls=[{"name": "task", "id": "t", "args": {
                "description": "x", "subagent_type": subagent}}]),
            AIMessage(content="", tool_calls=[
                {"name": "read_file", "id": "a", "args": {"file_path": "/etc/hostname"}},
                {"name": "read_file", "id": "b", "args": {"file_path": "inside.txt"}},
            ]),
            AIMessage(content="sub done"),
            AIMessage(content="done"),
        ])
        agent = create_cpp_unittest_agent(project, model=Fake(messages=script))
        result = agent.invoke({"messages": [{"role": "user", "content": "go"}]})
        # Sub-agent tool messages are not in the parent's list; the run completing
        # without the outside read leaking is checked via the middleware unit below.
        assert result["messages"][-1].content == "done"


def test_boundary_middleware_refuses_outside_calls(tmp_path):
    from types import SimpleNamespace

    from src.project_boundary import ProjectBoundaryMiddleware

    mw = ProjectBoundaryMiddleware(tmp_path)
    def call(name, **args):
        return SimpleNamespace(tool_call={"name": name, "id": "1", "args": args})

    assert mw._refusal(call("read_file", file_path="/etc/passwd")).status == "error"
    assert mw._refusal(call("grep", pattern="x", path=str(tmp_path.parent))).status == "error"
    assert mw._refusal(call("read_file", file_path="src/a.cc")) is None
    assert mw._refusal(call("grep", pattern="x")) is None            # defaults to the root
    assert mw._refusal(call("execute", command="ls /")) is None      # shell is out of scope
    assert mw._refusal(call("task", description="/etc/passwd")) is None


def test_ablation_names_are_validated_and_normalised():
    from src.agent import parse_ablation

    assert parse_ablation("") == frozenset()
    assert parse_ablation("path-solver, test-fixer") == {"path-solver", "test-fixer"}
    with pytest.raises(ValueError):
        parse_ablation("path-solvr")


def _orchestrator_tool_names(project, ablate):
    captured = {}

    class Spy(FakeListChatModel):
        def bind_tools(self, tools, **kwargs):
            captured["tools"] = {getattr(t, "name", None) or t.get("name") for t in tools}
            return self

    agent = create_cpp_unittest_agent(project, model=Spy(responses=["done"]), ablate=ablate)
    agent.invoke({"messages": [{"role": "user", "content": "go"}]})
    return captured["tools"]


def test_orchestrator_takes_over_the_tools_of_a_removed_subagent(project):
    full = _orchestrator_tool_names(project, [])
    assert "write_file" not in full and "execute" not in full
    no_gen = _orchestrator_tool_names(project, ["test-generator"])
    assert "write_file" in no_gen and "execute" not in no_gen
    no_fix = _orchestrator_tool_names(project, ["test-fixer"])
    assert "execute" in no_fix and "write_file" in no_fix
    no_solver = _orchestrator_tool_names(project, ["path-solver"])
    assert "solve_branch_inputs" in no_solver


def _run_with_script(project, script, **kwargs):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

    class Fake(GenericFakeChatModel):
        def bind_tools(self, tools, **kw):
            return self

    agent = create_cpp_unittest_agent(project, model=Fake(messages=iter(script)), **kwargs)
    return agent.invoke({"messages": [{"role": "user", "content": "go"}]})


def _task(call_id, kind):
    return {"name": "task", "id": call_id, "args": {"description": "d", "subagent_type": kind}}


def _task_results(result):
    return {m.tool_call_id: m for m in result["messages"] if getattr(m, "name", "") == "task"}


def test_second_call_to_the_same_subagent_is_refused(project):
    from langchain_core.messages import AIMessage

    result = _run_with_script(project, [
        AIMessage(content="", tool_calls=[_task("c1", "code-analyzer")]),
        AIMessage(content="analysis"),                                  # first call's report
        AIMessage(content="", tool_calls=[_task("c2", "code-analyzer")]),
        AIMessage(content="", tool_calls=[_task("c3", "path-solver")]),
        AIMessage(content="solved"),                                    # path-solver's report
        AIMessage(content="finished"),
    ], with_build_tools=False, once_per_subagent=True)

    results = _task_results(result)
    assert results["c1"].status != "error"
    assert results["c2"].status == "error" and "already been called" in results["c2"].content
    assert results["c3"].status != "error"          # a different subagent is still allowed


def test_parallel_duplicate_calls_in_one_message_are_capped(project):
    from langchain_core.messages import AIMessage

    result = _run_with_script(project, [
        AIMessage(content="", tool_calls=[_task("p1", "code-analyzer"), _task("p2", "code-analyzer")]),
        AIMessage(content="report"),
        AIMessage(content="finished"),
    ], with_build_tools=False, once_per_subagent=True)

    results = _task_results(result)
    assert results["p1"].status != "error"
    assert results["p2"].status == "error"


def test_repeat_calls_are_allowed_unless_the_cap_is_on(project):
    from langchain_core.messages import AIMessage

    result = _run_with_script(project, [
        AIMessage(content="", tool_calls=[_task("c1", "code-analyzer")]),
        AIMessage(content="a"),
        AIMessage(content="", tool_calls=[_task("c2", "code-analyzer")]),
        AIMessage(content="b"),
        AIMessage(content="finished"),
    ])
    assert all(m.status != "error" for m in _task_results(result).values())


def test_no_build_mode_has_no_way_to_run_anything(project):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    spawning = {"execute", "make_target", "run_command", "run_test_binary",
                "run_coverage_build", "coverage_report"}
    for ablate in ((), ("subagents",)):
        offered = []

        class Spy(GenericFakeChatModel):
            def bind_tools(self, tools, **kw):
                offered.append({t["function"]["name"] if isinstance(t, dict) else t.name for t in tools})
                return self

        kinds = ["code-analyzer", "path-solver", "test-generator"] if not ablate else []
        script = [AIMessage(content="", tool_calls=[_task(f"s{i}", k) for i, k in enumerate(kinds)])] if kinds else []
        script += [AIMessage(content="done")] * (len(kinds) + 1)
        agent = create_cpp_unittest_agent(
            project, model=Spy(messages=iter(script)), with_build_tools=False,
            once_per_subagent=True, ablate=ablate)
        agent.invoke({"messages": [{"role": "user", "content": "go"}]})
        for tools in offered:
            assert not tools & spawning, (ablate, tools & spawning)


def test_ablating_a_build_subagent_without_build_tools_is_rejected(project):
    for name in ("test-fixer", "coverage-auditor"):
        with pytest.raises(ValueError, match="without build tools"):
            create_cpp_unittest_agent(
                project, model=FakeListChatModel(responses=["x"]),
                with_build_tools=False, ablate=[name])


def test_boundary_lets_the_agent_read_but_not_write_the_skills(tmp_path):
    from src.project_boundary import ProjectBoundaryMiddleware

    skills = tmp_path / "skills"
    project = tmp_path / "project"
    mw = ProjectBoundaryMiddleware(project, readable=(skills,))

    def call(name, path):
        class R:
            tool_call = {"name": name, "args": {"file_path": path}, "id": "1"}
        return mw._refusal(R())

    assert call("read_file", f"{skills}/cpp-analysis/SKILL.md") is None
    assert call("write_file", f"{skills}/cpp-analysis/SKILL.md") is not None
    assert call("read_file", str(tmp_path / "other" / "x.cc")) is not None
    assert call("read_file", f"{project}/re2/a.cc") is None


def test_boundary_refusal_points_at_the_real_path_when_the_hash_was_mistyped(tmp_path):
    from src.project_boundary import ProjectBoundaryMiddleware

    root = tmp_path / "re2-bc423653fdf2"
    (root / "re2").mkdir(parents=True)
    (root / "re2" / "regexp.cc").write_text("x")
    mw = ProjectBoundaryMiddleware(root)

    class R:
        tool_call = {"name": "read_file", "id": "1",
                     "args": {"file_path": str(tmp_path / "re2-bc4236563fdf2" / "re2" / "regexp.cc")}}

    msg = mw._refusal(R()).content
    assert "`re2/regexp.cc`" in msg and "mistype" in msg


def test_boundary_stops_a_whole_disk_glob_and_says_gtest_is_installed(tmp_path):
    from src.project_boundary import ProjectBoundaryMiddleware

    mw = ProjectBoundaryMiddleware(tmp_path / "proj")

    def call(pattern, **extra):
        class R:
            tool_call = {"name": "glob", "id": "1", "args": {"pattern": pattern, **extra}}
        return mw._refusal(R())

    msg = call("/**/libgtest_main.so.1.318").content
    assert "GoogleTest" in msg and "libgtest.a" in msg
    assert call("re2/**/*.h") is None                       # relative: inside the project
    assert call(f"{tmp_path}/proj/re2/*.cc") is None        # absolute but inside it


def test_an_identical_call_repeated_is_refused_then_stops_the_run():
    from langchain_core.messages import AIMessage
    from src.orchestrator_guard import RepeatedCallMiddleware

    def call(i, offset=620):
        return {"name": "read_file", "args": {"file_path": "p.cc", "offset": offset}, "id": f"c{i}"}

    def state(n, other_at=None):
        msgs = [AIMessage(content="", tool_calls=[call(i, 999 if i == other_at else 620)]) for i in range(n)]
        return {"messages": msgs}

    mw = RepeatedCallMiddleware(warn_at=3, stop_at=5)

    class Req:
        def __init__(self, st, c): self.state = st; self.tool_call = c

    assert mw._refusal(Req(state(2), call(1))) is None           # twice is fine
    assert "repeat-loop" in mw._refusal(Req(state(3), call(2))).content
    assert mw._refusal(Req(state(4, other_at=3), call(3, 999))) is None  # a different call resets it
    assert mw._halt(state(4)) is None
    assert mw._halt(state(5))["jump_to"] == "end"


def test_an_identical_call_repeated_is_refused_then_stops_the_run():
    from langchain_core.messages import AIMessage
    from src.orchestrator_guard import RepeatedCallMiddleware

    def call(i, offset=620):
        return {"name": "read_file", "args": {"file_path": "p.cc", "offset": offset}, "id": f"c{i}"}

    def state(n, other_at=None):
        msgs = [AIMessage(content="", tool_calls=[call(i, 999 if i == other_at else 620)]) for i in range(n)]
        return {"messages": msgs}

    mw = RepeatedCallMiddleware(warn_at=3, stop_at=5)

    class Req:
        def __init__(self, st, c): self.state = st; self.tool_call = c

    assert mw._refusal(Req(state(2), call(1))) is None           # twice is fine
    assert "repeat-loop" in mw._refusal(Req(state(3), call(2))).content
    assert mw._refusal(Req(state(4, other_at=3), call(3, 999))) is None  # a different call resets it
    assert mw._halt(state(4)) is None
    assert mw._halt(state(5))["jump_to"] == "end"


def test_boundary_answers_a_garbage_path_instead_of_crashing_the_run(tmp_path):
    from src.project_boundary import ProjectBoundaryMiddleware

    mw = ProjectBoundaryMiddleware(tmp_path)

    def call(path):
        class R:
            tool_call = {"name": "read_file", "id": "1", "args": {"file_path": path}}
        return mw._refusal(R())

    assert "not a valid path" in call(f"{tmp_path.as_posix()}/re2" + "653" * 200).content
    assert "not a valid path" in call("/outside/" + "x" * 5000).content
    assert call("re2/regexp.cc") is None


@pytest.mark.parametrize("ablate", [
    (), "code-analyzer", "path-solver", "test-generator", "test-fixer",
    "coverage-auditor", "subagents"])
def test_every_configuration_has_the_same_loop_guards(project, monkeypatch, ablate):
    from src.orchestrator_guard import MalformedToolCallMiddleware, RepeatedCallMiddleware

    captured = {}
    monkeypatch.setattr(agent_module, "create_deep_agent", lambda **kw: captured.update(kw) or "a")
    create_cpp_unittest_agent(project, model=FakeListChatModel(responses=["x"]), ablate=ablate)
    for guard in (MalformedToolCallMiddleware, RepeatedCallMiddleware):
        assert sum(isinstance(m, guard) for m in captured["middleware"]) == 1
