"""Drive the deep agent once per focal method and collect what it cost.

Generation is deliberately separate from measurement: this module only produces
test files and cost metrics, and `bench.harness` scores them afterwards. That
split means a scoring bug can be fixed and every row recomputed without paying
for generation again.
"""

import time
from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.callbacks import UsageMetadataCallbackHandler

from bench.discover import FocalMethod

# Where generated tests land inside the project under test. Kept out of the
# project's own test directory so discovery never mistakes them for production
# code and the tree can be wiped between sweeps.
GENERATED_TESTS_DIRNAME = "bench_generated_tests"

TASK_TEMPLATE = """\
Produce GoogleTest unit tests for exactly ONE function of this C++ project.
{role_intro}

Focal function
  file:      {file}
  signature: {signature}
  lines:     {start_line}-{end_line} (as of the current file contents)
  name:      {name}

Requirements — the benchmark measures these, so follow them exactly:
1. Write the tests to `{output_path}` and to no other file. Do not modify any
   production source, build file, or existing test.
2. Use GoogleTest: `#include <gtest/gtest.h>` and `TEST(SuiteName, CaseName)`
   blocks. Do not write a `main()`; the harness links gtest_main.
3. Every case must exercise `{name}` — directly, or through the smallest public
   entry point that reaches it if the function is not publicly reachable.
4. Cover the branches of the focal function. It has cyclomatic complexity
   {complexity} ({branch_count} branch points), so aim for at least that many
   meaningfully distinct cases where the inputs allow it.
5. Include whatever project headers the code needs, using paths as the project
   itself includes them.
6. Assertions must encode the behaviour you determined from reading the source.
   Never weaken an assertion just to make it pass.

{closing}
{build_policy}"""

ORCHESTRATOR_INTRO = """\
You are the orchestrator: you cannot write files or run commands yourself, so
the file is written by delegating to your subagents with the `task` tool."""
ORCHESTRATOR_ABLATED_INTRO = """\
You are the orchestrator. The file is written by delegating to the subagents
that exist with the `task` tool; for each subagent that is unavailable you do
its work yourself, with the tools you hold."""

ORCHESTRATOR_CLOSING = """\
Start by reading the focal function and the headers that declare its types,
then delegate. Pass the subagents the requirements above verbatim."""

# Ablation, single agent: no subagents exist, so the instructions say so.
SINGLE_AGENT_INTRO = """\
You are a single agent with no subagents: you read the code, write the file and,
where the policy below allows, build and measure it yourself."""
SINGLE_AGENT_CLOSING = """\
Start by reading the focal function and the headers that declare its types,
then write the tests yourself."""

SINGLE_AGENT_POLICY = """
Run the whole pipeline yourself: read the function and its types, solve branch
inputs with `solve_branch_inputs` when the function has branches, write the
file, compile and run it and repair failures, then measure line coverage of
`{name}`. If lines are missed, add cases. Stop when `{name}` is covered or no
further progress is possible.
"""

# Appended when the agent may build. It states the outcome and leaves the choice
# and order of subagents to the orchestrator, which can neither write nor run
# anything itself. (Runs before 2026-12-22 were told to go through all five
# subagents in a fixed order.)
FULL_PIPELINE_POLICY = """
You may build, run and measure, through your subagents. Which subagents you call,
in what order and how often is your decision: base it on this function and on
what each report tells you. The result must meet these conditions:
- the test file exists at the path above, and its final version compiles and
  passes;
- line coverage of `{name}` was measured on that final version;
- lines still missed were either targeted with further cases or explained.
Stop when `{name}` is covered or no further progress is possible.
"""

# Appended when the benchmark enforces the repair budget itself. The prohibition
# is also enforced at tool level (no build or coverage tools, `execute` hidden
# from every role, and a second `task` call to the same subagent refused); the
# text tells the model what to expect so it plans around the limits instead of
# discovering them through refusals.
NO_BUILD_POLICY = """
Do NOT compile, build, link, or run anything — no g++, no make, no cmake, no
test binary. You get exactly one attempt at the file: write it correctly from
reading the source. Each subagent may be called at most ONCE, so put everything
it needs in its `description`, and ask path-solver for every branch in one call.
Repair, if any, happens outside this run.
"""


@dataclass
class GenerationResult:
    """What one agent run produced and what it cost."""

    focal: FocalMethod
    output_path: Path
    wrote_file: bool = False
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # The fields above count only the messages the top-level graph streams, i.e.
    # the orchestrator's own calls. These count every LLM call in the run,
    # subagents included (a callback the subagents inherit from the parent).
    all_total_tokens: int = 0
    all_input_tokens: int = 0
    all_output_tokens: int = 0
    duration_s: float = 0.0
    fix_phase: int = 0
    model: str = ""
    error: str = ""
    tool_calls: dict = field(default_factory=dict)
    # Which subagent each `task` call went to, in order, and the orchestrator's
    # last message. Without these a run that ends with no file cannot be told
    # apart from one that never delegated.
    delegations: list = field(default_factory=list)
    nudges: int = 0
    final_message: str = ""
    # The last few messages (calls with their arguments, and tool results), so a
    # run that ends in a loop or an error can be read without being re-run.
    trace_tail: list = field(default_factory=list)


def output_path_for(project_root: Path, focal: FocalMethod, index: int) -> Path:
    """A collision-free test path derived from the focal method's identity.

    Method names alone collide (overloads, same name in different files), so the
    file stem carries the source stem, a sanitised method name, and the index.
    """
    safe_name = "".join(c if c.isalnum() else "_" for c in focal.name).strip("_")
    stem = Path(focal.file).stem
    return project_root / GENERATED_TESTS_DIRNAME / f"test_{stem}_{safe_name}_{index}.cpp"


def _usage_from(message) -> tuple[int, int, int]:
    """(input, output, total) tokens for one AI message, zeros when absent."""
    usage = getattr(message, "usage_metadata", None) or {}
    if not usage:
        metadata = getattr(message, "response_metadata", None) or {}
        usage = metadata.get("token_usage") or metadata.get("usage") or {}
        return (
            int(usage.get("prompt_tokens", 0)),
            int(usage.get("completion_tokens", 0)),
            int(usage.get("total_tokens", 0)),
        )
    input_tokens = int(usage.get("input_tokens", 0))
    output_tokens = int(usage.get("output_tokens", 0))
    total = int(usage.get("total_tokens", 0)) or input_tokens + output_tokens
    return input_tokens, output_tokens, total


def _brief(message) -> str:
    """One short line for a message: who, what it called (with arguments), or its text."""
    kind = getattr(message, "type", "?")
    calls = getattr(message, "tool_calls", None) or []
    if calls:
        shown = "; ".join(f"{c.get('name')}({str(c.get('args'))[:160]})" for c in calls)
        return f"ai calls: {shown}"
    text = message.content if isinstance(message.content, str) else str(message.content)
    return f"{kind}: {text[:220]}"


def _model_from(message) -> str:
    metadata = getattr(message, "response_metadata", None) or {}
    return str(metadata.get("model_name") or metadata.get("model") or "")


# Tool names that mean the agent went back to the compiler — the signal for
# how many build/fix rounds a run needed.
BUILD_TOOL_NAMES = {"make_target", "run_command", "run_test_binary"}


def generate_for_method(
    agent,
    project_root: Path,
    focal: FocalMethod,
    index: int,
    *,
    recursion_limit: int,
    stream_callback=None,
    allow_build: bool = True,
    ablate=frozenset(),
) -> GenerationResult:
    """Run the agent for one focal method and return the run's cost metrics."""
    output_path = output_path_for(project_root, focal, index)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.unlink(missing_ok=True)

    relative_output = output_path.relative_to(project_root).as_posix()
    single = "subagents" in ablate
    if single:
        build_policy = SINGLE_AGENT_POLICY.format(name=focal.name) if allow_build else NO_BUILD_POLICY
    elif allow_build:
        build_policy = FULL_PIPELINE_POLICY.format(name=focal.name)
        removed = sorted(ablate)
        if removed:
            build_policy += (
                "\nThese subagents are NOT available in this run: "
                f"{', '.join(removed)}. Do not call them. You hold their tools "
                "and instructions yourself, so when their work is needed, do "
                "that work directly instead of delegating it.\n"
            )
    else:
        build_policy = NO_BUILD_POLICY
    task = TASK_TEMPLATE.format(
        file=focal.file,
        signature=focal.signature,
        start_line=focal.start_line,
        end_line=focal.end_line,
        name=focal.name,
        complexity=focal.complexity,
        branch_count=focal.branch_count,
        output_path=relative_output,
        role_intro=(SINGLE_AGENT_INTRO if single else
                    ORCHESTRATOR_ABLATED_INTRO if ablate else ORCHESTRATOR_INTRO),
        closing=SINGLE_AGENT_CLOSING if single else ORCHESTRATOR_CLOSING,
        build_policy=build_policy,
    )

    result = GenerationResult(focal=focal, output_path=output_path)
    started = time.monotonic()
    build_calls = 0
    usage_handler = UsageMetadataCallbackHandler()
    try:
        for update in agent.stream(
            {"messages": [{"role": "user", "content": task}]},
            stream_mode="updates",
            config={
                "recursion_limit": recursion_limit,
                "run_name": "bench-gen",
                "callbacks": [usage_handler],
            },
        ):
            for _node, payload in update.items():
                if not isinstance(payload, dict):
                    continue
                for message in payload.get("messages", []) or []:
                    kind = getattr(message, "type", "")
                    result.trace_tail.append(_brief(message))
                    del result.trace_tail[:-12]
                    if kind == "human" and "[delegation-reminder]" in str(message.content):
                        result.nudges += 1
                    if kind != "ai":
                        continue
                    if not (getattr(message, "tool_calls", None) or []):
                        text = message.content if isinstance(message.content, str) else str(message.content)
                        result.final_message = text[:1500]
                    input_tokens, output_tokens, total = _usage_from(message)
                    result.input_tokens += input_tokens
                    result.output_tokens += output_tokens
                    result.total_tokens += total
                    if not result.model:
                        result.model = _model_from(message)
                    for call in getattr(message, "tool_calls", []) or []:
                        name = call.get("name", "")
                        result.tool_calls[name] = result.tool_calls.get(name, 0) + 1
                        if name == "task":
                            result.delegations.append(
                                (call.get("args") or {}).get("subagent_type", "?")
                            )
                        if name in BUILD_TOOL_NAMES:
                            build_calls += 1
            if stream_callback:
                stream_callback(update)
    except Exception as exc:  # noqa: BLE001 — one bad run must not kill the sweep
        result.error = f"{type(exc).__name__}: {exc}"[:500]

    for usage in usage_handler.usage_metadata.values():
        result.all_input_tokens += int(usage.get("input_tokens", 0))
        result.all_output_tokens += int(usage.get("output_tokens", 0))
        result.all_total_tokens += int(usage.get("total_tokens", 0))
    result.duration_s = round(time.monotonic() - started, 2)
    # The first build is generation, not repair; every later one is a fix round.
    result.fix_phase = max(0, build_calls - 1)
    result.wrote_file = output_path.is_file() and output_path.stat().st_size > 0
    return result
