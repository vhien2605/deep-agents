"""Assemble the deep agent: model, backend, tools, skills, and subagents."""

from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from deepagents.profiles import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)
from langchain.agents.middleware import TodoListMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from src import prompts
from src.project_boundary import ProjectBoundaryMiddleware
from src.orchestrator_guard import (
    ORCHESTRATOR_BLOCKED_TOOLS,
    DelegationNudgeMiddleware,
    OrchestratorGuardMiddleware,
    ReadBudgetMiddleware,
    MalformedToolCallMiddleware,
    RepeatedCallMiddleware,
    SubagentOnceMiddleware,
)
from src.config import DEFAULT_COVERAGE_TARGET, SKILLS_DIR
from src.llm import build_chat_model
from src.tools import (
    make_analysis_tools,
    make_build_tools,
    make_coverage_tools,
    make_symbolic_tools,
)


# deepagents adds an unrestricted `general-purpose` subagent (every tool the main
# agent has, `execute` included) to any agent that does not define one itself.
# This project's roles are fixed, and that default would let the orchestrator
# route around the role guards, so it is switched off for every provider
# src/llm.py can build (openrouter uses the OpenAI client). Registration is
# process-wide and additive; the chat agent in src/chat.py is not a deep agent
# and has no subagents, so it is unaffected.
for _provider in ("openai", "anthropic"):
    register_harness_profile(
        _provider,
        HarnessProfile(general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False)),
    )

_READ_ONLY = frozenset({"write_file", "edit_file", "execute"})

# Components an ablation run may remove. "subagents" removes the delegation
# structure altogether and leaves one agent holding every tool.
ABLATABLE = frozenset(
    {"code-analyzer", "path-solver", "test-generator", "test-fixer",
     "coverage-auditor", "subagents"}
)


def parse_ablation(value) -> frozenset[str]:
    """Normalise `--ablate a,b` (or an iterable) to a validated set of names."""
    if not value:
        return frozenset()
    names = (
        {n.strip() for n in value.split(",") if n.strip()}
        if isinstance(value, str) else set(value)
    )
    unknown = names - ABLATABLE
    if unknown:
        raise ValueError(
            f"cannot ablate {sorted(unknown)}; choose from {sorted(ABLATABLE)}"
        )
    return frozenset(names)


def _role_guard(role: str, blocked: frozenset[str] = _READ_ONLY, *, boundary) -> list:
    """Tool-level enforcement of a subagent's role (the prompt alone is advisory)."""
    return [
        boundary,
        RepeatedCallMiddleware(),
        OrchestratorGuardMiddleware(
            blocked,
            role=role,
            advice="That is outside your role; report it to the orchestrator and return.",
        )
    ]


def create_cpp_unittest_agent(
    project_root: str | Path,
    *,
    coverage_target: float = DEFAULT_COVERAGE_TARGET,
    model: BaseChatModel | None = None,
    checkpointer=None,
    with_build_tools: bool = True,
    once_per_subagent: bool = False,
    ablate=(),
    restrict_orchestrator: bool = True,
):
    """Create a deep agent that generates unit tests for the C++ project at
    `project_root`. Returns a compiled LangGraph agent; invoke it with
    {"messages": [{"role": "user", "content": <task>}]}.

    The model defaults to the provider configured in .env
    (LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL).

    `with_build_tools=False` withholds the compiler and the test-fixer
    subagent, leaving an agent that can read and analyse the project but not
    build it. Benchmarks that must bound the repair budget use this: an agent
    holding a compiler decides for itself how many times to retry, which makes
    "one repair round" unenforceable.

    `once_per_subagent=True` refuses a second `task` call to any subagent, so
    the orchestrator gets one attempt per stage, as a one-shot baseline does.

    `ablate` removes components for an ablation study: any of the subagent
    names "code-analyzer", "path-solver", "test-generator", "test-fixer",
    "coverage-auditor", or
    "subagents" for a single agent that holds all the tools and delegates to
    nobody.

    `restrict_orchestrator=False` gives the orchestrator every tool while
    keeping all its subagents. It cannot be combined with `ablate`, a run
    without build tools, or `once_per_subagent`.
    """
    ablate = parse_ablation(ablate)
    if not restrict_orchestrator and (ablate or once_per_subagent or not with_build_tools):
        raise ValueError(
            "restrict_orchestrator=False cannot be combined with ablate, "
            "once_per_subagent or with_build_tools=False"
        )
    if not with_build_tools and ablate & {"test-fixer", "coverage-auditor"}:
        # Ablating a subagent hands its tools to the orchestrator, which would
        # return the compiler to a run that is meant to have none.
        raise ValueError(
            "cannot ablate test-fixer/coverage-auditor without build tools: "
            "they do not exist in that run and their tools would be handed over"
        )
    project_root = Path(project_root).resolve()
    if not project_root.is_dir():
        raise FileNotFoundError(f"project root not found: {project_root}")

    if model is None:
        model = build_chat_model()

    analysis_tools = make_analysis_tools(project_root)
    build_tools = make_build_tools(project_root)
    coverage_tools = make_coverage_tools(project_root)
    symbolic_tools = make_symbolic_tools(project_root)

    # Backend: real filesystem + shell rooted at the C++ project, so the agent's
    # built-in read/write/edit/glob/grep/execute tools operate on the project.
    backend = LocalShellBackend(root_dir=project_root, virtual_mode=False)

    boundary = ProjectBoundaryMiddleware(
        project_root, readable=(SKILLS_DIR,) if SKILLS_DIR.is_dir() else ()
    )
    fmt = {"project_root": project_root, "coverage_target": coverage_target}
    skill_sources = [str(SKILLS_DIR)] if SKILLS_DIR.is_dir() else None

    subagents: list[dict] = [
        {
            "name": "code-analyzer",
            "description": (
                "Maps the C++ codebase with tree-sitter: files, classes, functions, "
                "signatures, branch counts, and which units lack tests. Read-only."
            ),
            "system_prompt": prompts.ANALYZER_PROMPT.format(**fmt),
            "tools": analysis_tools,
            "middleware": _role_guard("code-analyzer", boundary=boundary),
        },
        {
            "name": "path-solver",
            "description": (
                "Derives concrete argument values that reach a specific branch by "
                "solving its path constraints with Z3, and proves which branches are "
                "unreachable. Read-only; use when a guard is hard to satisfy by reading."
            ),
            "system_prompt": prompts.SOLVER_PROMPT.format(**fmt),
            "tools": analysis_tools + symbolic_tools,
            "middleware": _role_guard("path-solver", boundary=boundary),
        },
        {
            "name": "test-generator",
            "description": (
                "Writes new C++ unit-test files for a given batch of functions/"
                "classes, following the project's test framework and conventions."
            ),
            "system_prompt": prompts.GENERATOR_PROMPT.format(**fmt),
            "tools": analysis_tools + symbolic_tools,
            # Writes test files, but never builds or runs anything.
            "middleware": _role_guard("test-generator", frozenset({"execute"}), boundary=boundary),
        },
        {
            "name": "coverage-auditor",
            "description": (
                "Measures line coverage with gcov/lcov and reports uncovered "
                "functions and line ranges, filtered to production sources."
            ),
            "system_prompt": prompts.AUDITOR_PROMPT.format(**fmt),
            "tools": analysis_tools + build_tools + coverage_tools + symbolic_tools,
            "middleware": [boundary, RepeatedCallMiddleware()],
        },
    ]

    if with_build_tools:
        subagents.insert(3, {
            "name": "test-fixer",
            "description": (
                "Builds with make, runs the tests, and repairs compile errors or "
                "failing assertions in generated tests until the suite passes."
            ),
            "system_prompt": prompts.FIXER_PROMPT.format(**fmt),
            "tools": analysis_tools + build_tools,
            "middleware": [boundary, RepeatedCallMiddleware()],
        })
    else:
        subagents = [s for s in subagents if s["name"] != "coverage-auditor"]

    if "subagents" in ablate:
        return create_deep_agent(
            model=model,
            tools=analysis_tools + symbolic_tools + (
                build_tools + coverage_tools if with_build_tools else []
            ),
            system_prompt=prompts.SINGLE_AGENT_PROMPT.format(**fmt),
            subagents=[],
            skills=skill_sources,
            backend=backend,
            # Same project boundary and todo list as the full system, but no
            # orchestrator guards (this agent must write and build) and `task`
            # hidden so deepagents' default sub-agent cannot be used to delegate.
            middleware=[
                TodoListMiddleware(),
                boundary,
                OrchestratorGuardMiddleware(
                    frozenset({"task"}) | (frozenset() if with_build_tools else frozenset({"execute"})),
                    role="single agent",
                    advice="There are no subagents in this run; do the work yourself.",
                ),
                # The same loop guards as every other configuration.
                MalformedToolCallMiddleware(),
                RepeatedCallMiddleware(),
            ],
            checkpointer=checkpointer,
        )

    if not restrict_orchestrator:
        return create_deep_agent(
            model=model,
            tools=analysis_tools + build_tools + coverage_tools + symbolic_tools,
            system_prompt=prompts.ORCHESTRATOR_PROMPT_TEMPLATE.replace(
                "@@DELEGATE_ONLY@@", ""
            ).format(**fmt),
            subagents=subagents,
            skills=skill_sources,
            backend=backend,
            middleware=[
                TodoListMiddleware(), boundary,
                MalformedToolCallMiddleware(), RepeatedCallMiddleware(),
            ],
            checkpointer=checkpointer,
        )

    subagents = [s for s in subagents if s["name"] not in ablate]

    # The orchestrator only plans and delegates: read-only analysis tools for
    # language detection, no build / coverage / solver tools. Its built-in
    # write_file / edit_file / execute are stripped by OrchestratorGuardMiddleware.
    top_level_tools = list(analysis_tools)
    blocked = ORCHESTRATOR_BLOCKED_TOOLS
    system_prompt = prompts.ORCHESTRATOR_PROMPT.format(**fmt)

    # Ablation: a removed subagent's work does not disappear, the orchestrator
    # takes it over. It receives that subagent's tools, the built-in tools the
    # subagent was allowed to use, and its role prompt, so what is measured is
    # the cost of not delegating that role and not the cost of losing a step.
    takeover = _takeover(ablate, analysis_tools, symbolic_tools, build_tools, coverage_tools)
    for tool in takeover["tools"]:
        if tool.name not in {t.name for t in top_level_tools}:
            top_level_tools.append(tool)
    blocked = blocked - takeover["unblock"]
    if takeover["unblock"]:
        # It can now write or run things, so "you cannot write files" would be
        # false and would steer it away from the work it has just inherited.
        system_prompt = prompts.ORCHESTRATOR_PROMPT_TEMPLATE.replace(
            "@@DELEGATE_ONLY@@", prompts.ORCHESTRATOR_HANDS_ON
        ).format(**fmt)
    for name in sorted(ablate):
        system_prompt += (
            f"\n\n## Duties of the removed {name} subagent\n"
            f"The {name} subagent is not available in this run. Do its work "
            "yourself, with your own tools, whenever it is needed. Its instructions were:\n\n"
            + _ROLE_PROMPTS[name].format(**fmt)
        )
    guards = [TodoListMiddleware(), boundary, OrchestratorGuardMiddleware(blocked)]
    # The 12-call read budget is part of the full method: it keeps the orchestrator
    # from exploring what code-analyzer is for. An ablation run has no such cap,
    # and the nudge pushes a run that never called `task` back to delegating,
    # which is wrong once the orchestrator holds a role itself. What the
    # orchestrator does with its 2400 steps is its own decision, and a run that
    # loops is a result of that configuration.
    if not ablate:
        guards.append(ReadBudgetMiddleware())
    if once_per_subagent:
        guards.append(SubagentOnceMiddleware())
    if not takeover["unblock"]:
        guards.append(DelegationNudgeMiddleware())
    guards.append(MalformedToolCallMiddleware())
    guards.append(RepeatedCallMiddleware())

    return create_deep_agent(
        model=model,
        tools=top_level_tools,
        system_prompt=system_prompt,
        subagents=subagents,
        skills=skill_sources,
        backend=backend,
        # deepagents >= 0.7 no longer bundles the todo list; the orchestrator
        # plans with it, so restore write_todos explicitly.
        middleware=guards,
        checkpointer=checkpointer,
    )


_ROLE_PROMPTS = {
    "code-analyzer": prompts.ANALYZER_PROMPT,
    "path-solver": prompts.SOLVER_PROMPT,
    "test-generator": prompts.GENERATOR_PROMPT,
    "test-fixer": prompts.FIXER_PROMPT,
    "coverage-auditor": prompts.AUDITOR_PROMPT,
}


def _takeover(ablate, analysis_tools, symbolic_tools, build_tools, coverage_tools) -> dict:
    """Tools and built-in permissions the orchestrator inherits from removed subagents."""
    tools: list = []
    unblock: set[str] = set()
    if "path-solver" in ablate:
        tools += symbolic_tools
    if "test-generator" in ablate:
        tools += symbolic_tools
        unblock |= {"write_file", "edit_file"}
    if "test-fixer" in ablate:
        tools += build_tools
        unblock |= {"write_file", "edit_file", "execute"}
    if "coverage-auditor" in ablate:
        tools += build_tools + coverage_tools + symbolic_tools
        unblock |= {"execute"}
    return {"tools": tools, "unblock": frozenset(unblock)}

