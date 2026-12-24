#!/usr/bin/env bash
# BENCHMARK mode (no agent-side build: --no-agent-fix, one call per subagent) on the same 100 focal methods (bench/next100-candidates.json)
# as bench/next100-full.sh, to compare the two modes. The repo is mounted read-only
# (only runs/ is writable): a generated test once wiped the repo from inside a
# root container.
#
# Projects generate in parallel; eval runs one at a time, with and without CITYWALK's repair rules.
#
# Safe to re-run after an interruption.
# Results: runs/next100-benchmark/<project>[-nocw]/{manifest.json,results.csv,rows.jsonl}
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT=runs/next100-benchmark
KEYDIR=$ROOT/keys
mkdir -p "$KEYDIR"
log() { echo "$(date '+%d/%m %T') $*" >> "$ROOT/chain.log"; }

infra='Error code: 5|InternalServerError|Server disconnected|Timeout|timed out|Connection error|APIConnection'
PROJECTS=(ninja yaml-cpp leveldb hjson-cpp json.cpp tinyxml2 re2)
declare -A WORKERS=([ninja]=6 [yaml-cpp]=6 [leveldb]=4 [hjson-cpp]=2 [json.cpp]=2 [tinyxml2]=2 [re2]=1)

"${PYTHON:-python}" -c "
import json
for name, keys in json.load(open('bench/next100-candidates.json', encoding='utf-8')).items():
    json.dump(keys, open('$KEYDIR/' + name + '.json', 'w', encoding='utf-8'), indent=1)
" || { log "FAILED to write key files"; exit 1; }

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

gen_project() {
  local name=$1 out=$ROOT/$1 round
  local common=(--project "$(project_dir "$name")" --out "$out" --only-keys "$KEYDIR/$name.json"
                --recursion-limit 2400 --no-agent-fix --workers "${WORKERS[$name]}")
  docker_ready && docker rm -f "n100b-gen-$name" > /dev/null 2>&1
  docker run --name "n100b-gen-$name" -v "$PWD:/app:ro" -v "$PWD/runs:/app/runs" -v "$PWD/data:/app/data" -w /app deepagents-bench gen \
    "${common[@]}" --only-missing >> "$out.log" 2>&1
  log "$name: first pass done (exit $?)"
  for round in 1 2 3 4; do
    sleep $((round * 300))
    docker_ready || break
    docker rm -f "n100b-gen-$name" > /dev/null 2>&1
    docker run --name "n100b-gen-$name" -v "$PWD:/app:ro" -v "$PWD/runs:/app/runs" -v "$PWD/data:/app/data" -w /app deepagents-bench gen \
      "${common[@]}" --retry-failed --retry-cause "$infra" >> "$out.log" 2>&1 || break
    log "$name: retry round $round done"
  done
  log "$name: gen finished"
}

for name in "${PROJECTS[@]}"; do
  log "$name: gen started (${WORKERS[$name]} workers)"
  gen_project "$name" &
done
wait

score() {  # score <project> <dir> [extra eval flags]
  local name=$1 dir=$2; shift 2
  docker_ready || { log "$dir: eval FAILED (docker down)"; return 1; }
  docker rm -f n100b-eval > /dev/null 2>&1
  docker run --name n100b-eval -v "$PWD:/app:ro" -v "$PWD/runs:/app/runs" -v "$PWD/data:/app/data" -w /app deepagents-bench eval \
    --out "$dir" --project "$(project_dir "$name")" --build-dir "$dir/build-llvm" \
    --jobs 2 --repair-rounds 0 "$@" >> "$dir.log" 2>&1
  if [ -f "$dir/results.csv" ]; then log "$dir: eval done"; else log "$dir: eval FAILED (no results.csv)"; fi
}

for name in "${PROJECTS[@]}"; do
  out=$ROOT/$name
  [ -f "$out/manifest.json" ] || { log "$name: no manifest, not scored"; continue; }
  mkdir -p "$out-nocw"
  cp "$out/manifest.json" "$out-nocw/" && cp -r "$out/generated" "$out-nocw/" 2>/dev/null
  score "$name" "$out-nocw" --no-cw-rules
  score "$name" "$out"
done
log "CHAIN FINISHED (check for FAILED lines above)"
