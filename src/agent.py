"""Assemble the deep agent: model, backend, tools, skills, and subagents."""

from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import LocalShellBackend
from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from src import prompts
from src.config import DEFAULT_COVERAGE_TARGET, SKILLS_DIR
from src.llm import build_chat_model
from src.tools import (
    make_analysis_tools,
    make_build_tools,
    make_coverage_tools,
    make_symbolic_tools,
)


# What the orchestrator may use itself: plan, look at files, and delegate. It
# cannot write files, run commands, build or measure; that work belongs to the
# subagents (which keep every tool, since they have their own middleware).
ORCHESTRATOR_TOOLS = frozenset({"task", "write_todos", "read_file", "ls", "glob", "grep"})
READ_ONLY_TOOLS = frozenset({"read_file", "ls", "glob", "grep"})


def _tool_name(tool) -> str | None:
    return tool.get("name") if isinstance(tool, dict) else getattr(tool, "name", None)


class OrchestratorToolFilter(AgentMiddleware):
    """Show the orchestrator only `allowed` tools, hiding the rest from the model.

    deepagents injects write_file/edit_file/execute into every agent, and a model
    holding them tends to do the work itself instead of delegating, however the
    prompt reads. This is attached to the orchestrator only; subagents are
    unaffected.
    """

    def __init__(self, allowed: frozenset[str] = ORCHESTRATOR_TOOLS) -> None:
        self._allowed = allowed

    def _filtered(self, request):
        return request.override(tools=[t for t in request.tools if _tool_name(t) in self._allowed])

    def wrap_model_call(self, request, handler):
        return handler(self._filtered(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._filtered(request))


def _read_only_general_purpose() -> dict:
    """Replacement for deepagents' auto-added `general-purpose` subagent.

    The default one has every tool, including write_file and execute, so a
    restricted orchestrator could hand it the whole job and bypass the
    specialised subagents. A subagent with the same name overrides it.
    """
    return {
        "name": "general-purpose",
        "description": (
            "Read-only lookup helper: reads and searches files to answer a question about "
            "the code. It cannot write files, run commands, build or measure; use the "
            "specialised subagents for that."
        ),
        "system_prompt": "You answer questions about the code by reading and searching files. You cannot write or run anything.",
        "tools": [],
        "middleware": [OrchestratorToolFilter(READ_ONLY_TOOLS)],
    }


def create_cpp_unittest_agent(
    project_root: str | Path,
    *,
    coverage_target: float = DEFAULT_COVERAGE_TARGET,
    model: BaseChatModel | None = None,
    checkpointer=None,
    restrict_orchestrator: bool = True,
):
    """Create a deep agent that generates unit tests for the C++ project at
    `project_root`. With `restrict_orchestrator` (the default) the orchestrator
    can only plan, read and delegate; pass False to give it every tool, which is
    the ablation baseline. Returns a compiled LangGraph agent; invoke it with
    {"messages": [{"role": "user", "content": <task>}]}.

    The model defaults to the provider configured in .env
    (LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL).
    """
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
        },
        {
            "name": "path-solver",
            "description": (
                "Derives concrete argument values that reach a specific branch by "
                "solving its path constraints with Z3, and proves which branches are "
                "unreachable. Read-only; use before writing tests for branchy code."
            ),
            "system_prompt": prompts.SOLVER_PROMPT.format(**fmt),
            "tools": analysis_tools + symbolic_tools,
        },
        {
            "name": "test-generator",
            "description": (
                "Writes new C++ unit-test files for a given batch of functions/"
                "classes, following the project's test framework and conventions."
            ),
            "system_prompt": prompts.GENERATOR_PROMPT.format(**fmt),
            "tools": analysis_tools + symbolic_tools,
        },
        {
            "name": "test-fixer",
            "description": (
                "Builds with make, runs the tests, and repairs compile errors or "
                "failing assertions in generated tests until the suite passes."
            ),
            "system_prompt": prompts.FIXER_PROMPT.format(**fmt),
            "tools": analysis_tools + build_tools,
        },
        {
            "name": "coverage-auditor",
            "description": (
                "Measures line coverage with gcov/lcov and reports uncovered "
                "functions and line ranges, filtered to production sources."
            ),
            "system_prompt": prompts.AUDITOR_PROMPT.format(**fmt),
            "tools": analysis_tools + build_tools + coverage_tools + symbolic_tools,
        },
    ]
    # Every domain tool lives on a subagent; the orchestrator keeps none of its
    # own unless it is deliberately left unrestricted.
    top_level_tools = [] if restrict_orchestrator else analysis_tools + build_tools + coverage_tools + symbolic_tools
    middleware = [TodoListMiddleware()]
    if restrict_orchestrator:
        middleware.append(OrchestratorToolFilter())
        subagents.append(_read_only_general_purpose())

    return create_deep_agent(
        model=model,
        tools=top_level_tools,
        system_prompt=prompts.ORCHESTRATOR_PROMPT.format(**fmt),
        subagents=subagents,
        skills=skill_sources,
        backend=backend,
        # deepagents >= 0.7 no longer bundles the todo list; the orchestrator
        # prompt plans the ANALYZE -> SOLVE -> GENERATE -> FIX -> MEASURE loop
        # with it, so restore write_todos explicitly.
        middleware=middleware,
        checkpointer=checkpointer,
    )
