# Experiments of the thesis

Build the image first (`docker build -t deepagents-bench -f bench/Dockerfile .`),
put the subject projects under `data/<name>-<commit>/` (commits in
`README-focal-set.md`) and fill in `.env`. Results go to `runs/`, which is not
tracked. The scripts use `python` on the host; set `PYTHON` to use another one.

| Experiment | How to run |
|---|---|
| Full agent and five single-role ablations, 28 hard re2 methods | `bench/ablation-re2-full.sh` |
| Single-agent configuration, same 28 methods | `bench/ablation-re2-single.sh` |
| Full agent, 100 further methods in 7 projects | `bench/next100-full.sh` (rescore only: `bench/next100-eval.sh`) |
| Benchmark mode, same 100 methods | `bench/next100-benchmark.sh` |
| Full agent and benchmark mode, 28 methods, tokens of all agents | `bench/token-rerun.sh` |
| Mutation analysis, 100 methods of the Full agent | `bench/next100-mutate.sh` |
| Mutation analysis, 128 methods, three systems | `bench/mutation-128-stage.py`, then `bench/mutation-128.sh` |
| Ten-project sweep (1288 entries) | `bench/run-suite.sh`, `bench/eval-llvm-suite.sh`, `bench/mutate-suite.sh`, `bench/mutate-citywalk-suite.sh` |

Method lists: `ablation-re2-hard30.json` (28 methods, despite the name),
`next100-candidates.json` (100), `focal-set.json` (all 1286).

Configurations:

- **Full agent**: all five subagents, may build, repair and measure.
- **Benchmark mode** (`--no-agent-fix`): no build tools, three subagents, each
  called at most once.
- **Ablations** (`--ablate <name>`): the named subagent is removed and the
  orchestrator takes over its tools and instructions; `subagents` leaves one
  agent holding every tool.

`-iso` directories hold the scoring without CITYWALK's rules, with a crashing
test binary rerun case by case:
`eval --repair-rounds 0 --no-cw-rules --isolate-crashes`.

## What this repository does not reproduce by itself

- The reported numbers were produced with an earlier prompt that prescribed the
  order analyze, solve, generate, fix, measure. The current prompt leaves the
  order to the orchestrator and has not been measured yet, so a new run is not
  expected to match them.
- `mutation-128-stage.py` needs CITYWALK's own generated tests (`CITYWALK_DIR`),
  and reads the benchmark-mode run on the 28 methods from `runs/re2-fair28` and
  `runs/re2-fair28-iso`, and the Full run's `-iso` scoring from
  `runs/ablation-re2-full/full-iso`. No script here creates those three.
