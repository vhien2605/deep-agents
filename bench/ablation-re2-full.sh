#!/usr/bin/env bash
# Ablation study of the FULL agent on RE2 (28 hard methods).
# The agent may build, fix and measure coverage itself (no --no-agent-fix, no
# once-per-subagent cap): this is the method as shipped. Each config removes one
# subagent and hands its tools + prompt to the orchestrator (src/agent.py
# `ablate`); "full" is the unablated baseline under the same protocol.
#
# All configs generate in parallel (network-bound; each worker has its own copy
# of the project). Eval compiles RE2 and runs one config at a time afterwards,
# twice: with CITYWALK's repair rules (runs/.../<cfg>) and without them
# (runs/.../<cfg>-nocw). The rule merge_includes can break a correct test by
# pulling a non-inline header definition into a second translation unit (seen
# on Prog::EmptyFlags), so both scorings are kept.
#
#   bench/ablation-re2-full.sh                       # full + the 5 ablations
#   bench/ablation-re2-full.sh path-solver full      # a subset
#   WORKERS=4 bench/ablation-re2-full.sh             # workers per config
#
# Safe to re-run after an interruption: the first pass only runs methods that
# have no manifest row yet.
#
# Results: runs/ablation-re2-full/<config>[-nocw]/{manifest.json,results.csv,rows.jsonl}
export MSYS_NO_PATHCONV=1  # Git Bash would rewrite -w /app
cd "$(dirname "$0")/.."
ROOT=runs/ablation-re2-full
PROJ=data/re2-bc423653fdf28618554da96e1532662d1e33eaca
KEYS=bench/ablation-re2-hard30.json
WORKERS=${WORKERS:-4}
CONFIGS=("$@")
[ ${#CONFIGS[@]} -gt 0 ] || CONFIGS=(full code-analyzer path-solver test-generator test-fixer coverage-auditor)
mkdir -p "$ROOT"
log() { echo "$(date +%T) $*" >> "$ROOT/chain.log"; }

infra='Error code: 5|InternalServerError|Server disconnected|Timeout|timed out|Connection error|APIConnection'

# Docker Desktop has died mid-run before, and every later `docker run` then
# fails instantly. Wait for it (restarting once) instead of burning the retries.
docker_ready() {
  local i
  for i in 1 2 3 4 5 6; do
    docker info > /dev/null 2>&1 && return 0
    [ "$i" = 2 ] && { log "docker not responding, restarting Docker Desktop"; docker desktop restart > /dev/null 2>&1; }
    sleep 60
  done
  log "docker still not responding"; return 1
}

gen_config() {
  local cfg=$1 OUT=$ROOT/$1 round abl=$1
  [ "$cfg" = full ] && abl=""
  local common=(--project "$PROJ" --out "$OUT" --only-keys "$KEYS"
                --recursion-limit 2400 --workers "$WORKERS" --ablate "$abl")
  docker_ready && docker rm -f "abl-gen-$cfg" > /dev/null 2>&1
  docker run --name "abl-gen-$cfg" -v "$PWD:/app" -w /app deepagents-bench gen \
    "${common[@]}" --only-missing >> "$OUT.log" 2>&1
  log "$cfg: first pass done (exit $?)"
  # Gateway faults are measurement faults, not results: retry only those, and
  # wait between rounds so an endpoint outage cannot burn them all at once.
  for round in 1 2 3 4; do
    sleep $((round * 300))
    docker_ready || break
    docker rm -f "abl-gen-$cfg" > /dev/null 2>&1
    docker run --name "abl-gen-$cfg" -v "$PWD:/app" -w /app deepagents-bench gen \
      "${common[@]}" --retry-failed --retry-cause "$infra" >> "$OUT.log" 2>&1 || break
    log "$cfg: retry round $round done"
  done
  log "$cfg: gen finished"
}

for cfg in "${CONFIGS[@]}"; do
  log "$cfg: gen started ($WORKERS workers)"
  gen_config "$cfg" &
done
wait

score() {  # score <dir> [extra eval flags]
  local dir=$1; shift
  docker_ready || { log "$dir: eval FAILED (docker down)"; return 1; }
  docker rm -f abl-eval > /dev/null 2>&1
  docker run --name abl-eval -v "$PWD:/app" -w /app deepagents-bench eval \
    --out "$dir" --project "$PROJ" --build-dir "$dir/build-llvm" \
    --jobs 2 --repair-rounds 0 "$@" >> "$dir.log" 2>&1
  if [ -f "$dir/results.csv" ]; then log "$dir: eval done"; else log "$dir: eval FAILED (no results.csv)"; fi
}

for cfg in "${CONFIGS[@]}"; do
  OUT=$ROOT/$cfg
  [ -f "$OUT/manifest.json" ] || { log "$cfg: no manifest, not scored"; continue; }
  # The second scoring works on a copy of the generated files, so the two
  # result sets never overwrite each other.
  mkdir -p "$OUT-nocw"
  cp "$OUT/manifest.json" "$OUT-nocw/" && cp -r "$OUT/generated" "$OUT-nocw/" 2>/dev/null
  score "$OUT"
  score "$OUT-nocw" --no-cw-rules
done
log "CHAIN FINISHED (check for FAILED lines above)"
