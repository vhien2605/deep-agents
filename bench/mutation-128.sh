#!/usr/bin/env bash
# 128-method mutation comparison: Full agent, benchmark mode, CITYWALK.
# Inputs staged by bench/mutation-128-stage.py (see units.json). One container at
# a time. Safe to re-run: eval is skipped once results.csv exists, mutate resumes.
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT=runs/mutation-128
[ -f "$ROOT/units.json" ] || { echo "run bench/mutation-128-stage.py first" >&2; exit 1; }
MAX=${MAX_MUTANTS:-20}
log() { echo "$(date '+%d/%m %T') $*" >> "$ROOT/chain.log"; }

docker_ready() {
  local i
  for i in 1 2 3 4 5 6; do
    docker info > /dev/null 2>&1 && return 0
    [ "$i" = 2 ] && { log "docker not responding, restarting Docker Desktop"; docker desktop restart > /dev/null 2>&1; }
    sleep 60
  done
  log "docker still not responding"; return 1
}

project_dir() { local d=(data/"$1"-*); echo "${d[0]}"; }

run_box() {  # run_box <logfile> <bench args...>
  local logf=$1; shift
  docker_ready || return 1
  docker rm -f mut128 > /dev/null 2>&1
  docker run --name mut128 -v "$PWD:/app:ro" -v "$PWD/runs:/app/runs" -v "$PWD/data:/app/data" \
    -w /app deepagents-bench "$@" >> "$logf" 2>&1
}

PROJECTS=(hjson-cpp json.cpp leveldb ninja tinyxml2 yaml-cpp re2)

# 1. Score CITYWALK's tests with this harness (CW rules on: its files still carry main()).
for p in "${PROJECTS[@]}"; do
  out=$ROOT/cw/$p
  [ -f "$out/results.csv" ] && continue
  log "cw/$p: eval start"
  run_box "$out.eval.log" eval --out "$out" --project "$(project_dir "$p")" \
    --jobs 2 --repair-rounds 0 --isolate-crashes
  if [ -f "$out/results.csv" ]; then log "cw/$p: eval done"; else log "cw/$p: eval FAILED"; fi
done

# 2. Mutation, system by system: Full, then benchmark mode, then CITYWALK.
mutate_unit() {  # mutate_unit <system> <unit> <build dir>
  local out=$ROOT/$1/$2 build=$3 attempt
  [ -f "$out/rows.jsonl" ] || { log "$1/$2: no rows, skipped"; return; }
  for attempt in 1 2 3; do
    log "$1/$2: mutate start (attempt $attempt)"
    run_box "$out.mutate.log" mutate --out "$out" --build-dir "$build" --max-mutants "$MAX" --resume
    local rc=$?
    log "$1/$2: mutate exit $rc, methods recorded $(wc -l < "$out/mutation.jsonl" 2>/dev/null)"
    [ $rc = 0 ] && return
  done
  log "$1/$2: mutate FAILED after 3 attempts"
}

mutate_unit full re2-28 runs/ablation-re2-full/full-nocw/build-llvm
for p in "${PROJECTS[@]}"; do mutate_unit full "$p" "runs/next100-full/$p-nocw/build-llvm"; done
mutate_unit bench re2-28 runs/re2-fair28/work/build
for p in "${PROJECTS[@]}"; do mutate_unit bench "$p" "runs/next100-benchmark/$p-nocw/build-llvm"; done
for p in "${PROJECTS[@]}"; do mutate_unit cw "$p" "$ROOT/cw/$p/work/build"; done
log "CHAIN FINISHED (check for FAILED lines above)"
