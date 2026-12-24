#!/usr/bin/env bash
# Re-runs generation on the 28 RE2 ablation methods only to measure tokens with
# the full counter (all_total_tokens: orchestrator + subagents). The earlier
# runs recorded the orchestrator's tokens only. Full agent first, then
# benchmark mode (same flags as runs/re2-fair28), one after the other so they
# do not share the gateway. Coverage of the thesis stays with the scored runs;
# these files are scored only as a sanity check (Table 3.7 scoring).
#
#   bench/token-rerun.sh              # full, then benchmark
#   bench/token-rerun.sh benchmark    # a subset
#
# Results: runs/token-rerun/<config>/manifest.json (all_total_tokens per entry)
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT=runs/token-rerun
PROJ=data/re2-bc423653fdf28618554da96e1532662d1e33eaca
KEYS=bench/ablation-re2-hard30.json
WORKERS=${WORKERS:-6}
ROUNDS=${ROUNDS:-4}
CONFIGS=("$@")
[ ${#CONFIGS[@]} -gt 0 ] || CONFIGS=(full benchmark)
mkdir -p "$ROOT"
log() { echo "$(date +%T) $*" >> "$ROOT/chain.log"; }
infra='Error code: 5|InternalServerError|Server disconnected|Timeout|timed out|Connection error|APIConnection'

docker_ready() {
  local i
  for i in 1 2 3 4 5 6; do
    docker info > /dev/null 2>&1 && return 0
    [ "$i" = 2 ] && { log "docker not responding, restarting Docker Desktop"; docker desktop restart > /dev/null 2>&1; }
    sleep 60
  done
  log "docker still not responding"; return 1
}

run_config() {
  local cfg=$1 OUT=$ROOT/$1 round
  local common=(--project "$PROJ" --out "$OUT" --only-keys "$KEYS"
                --recursion-limit 2400 --workers "$WORKERS" --ablate "")
  [ "$cfg" = benchmark ] && common+=(--no-agent-fix)
  log "$cfg: gen started ($WORKERS workers)"
  docker_ready && docker rm -f "tok-gen-$cfg" > /dev/null 2>&1
  docker run --name "tok-gen-$cfg" -v "$PWD:/app" -w /app deepagents-bench gen \
    "${common[@]}" --only-missing >> "$OUT.log" 2>&1
  log "$cfg: first pass done"
  # Endpoint faults are measurement faults: retry only those.
  for round in $(seq 1 "$ROUNDS"); do
    sleep 300
    docker_ready || break
    docker rm -f "tok-gen-$cfg" > /dev/null 2>&1
    docker run --name "tok-gen-$cfg" -v "$PWD:/app" -w /app deepagents-bench gen \
      "${common[@]}" --retry-failed --retry-cause "$infra" >> "$OUT.log" 2>&1
    log "$cfg: retry round $round done"
  done
  docker rm -f "tok-gen-$cfg" > /dev/null 2>&1
  log "$cfg: gen finished"
  local dir=$OUT-iso
  docker_ready || { log "$dir: eval FAILED (docker down)"; return; }
  mkdir -p "$dir"; rm -rf "$dir/generated"
  cp "$OUT/manifest.json" "$dir/" && cp -r "$OUT/generated" "$dir/" 2>/dev/null
  docker rm -f tok-eval > /dev/null 2>&1
  docker run --name tok-eval -v "$PWD:/app" -w /app deepagents-bench eval \
    --out "$dir" --project "$PROJ" --build-dir "$dir/build-llvm" --jobs 2 \
    --repair-rounds 0 --no-cw-rules --isolate-crashes >> "$dir.log" 2>&1
  docker rm -f tok-eval > /dev/null 2>&1
  if [ -f "$dir/results.csv" ]; then log "$dir: eval done"; else log "$dir: eval FAILED"; fi
}

for cfg in "${CONFIGS[@]}"; do run_config "$cfg"; done
log "TOKEN RERUN FINISHED"
