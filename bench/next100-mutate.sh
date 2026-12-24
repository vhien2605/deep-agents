#!/usr/bin/env bash
# Mutation testing of the 100 full-agent tests (nocw scoring), one project at a time.
cd "$(dirname "$0")/.." ; export MSYS_NO_PATHCONV=1
log(){ echo "$(date '+%d/%m %H:%M:%S') $*" | tee -a runs/next100-full/mutate.log; }
for proj in tinyxml2 json.cpp hjson-cpp re2 yaml-cpp ninja leveldb; do
  dir=runs/next100-full/$proj-nocw
  [ -d "$dir/build-llvm" ] || { log "$proj: no build-llvm, skip"; continue; }
  log "$proj: mutate start"
  docker rm -f n100m-$proj >/dev/null 2>&1
  docker run --name n100m-$proj -v "$PWD:/app:ro" -v "$PWD/runs:/app/runs" -v "$PWD/data:/app/data" -w /app deepagents-bench mutate \
    --out "$dir" --build-dir "$dir/build-llvm" --max-mutants 20 --resume > "$dir/mutate.log" 2>&1
  log "$proj: mutate exit $?"
done
log "MUTATE FINISHED"
