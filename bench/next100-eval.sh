#!/usr/bin/env bash
# Score the 100 generated methods of bench/next100-full.sh: coverage without
# CITYWALK's repair rules first (the main number), then with them.
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT=runs/next100-full
log() { echo "$(date '+%d/%m %T') $*" >> "$ROOT/eval.log"; }
for mode in nocw cw; do
  for name in re2 tinyxml2 json.cpp hjson-cpp leveldb yaml-cpp ninja; do
    dir=$ROOT/$name; flags=()
    [ $mode = nocw ] && { dir=$ROOT/$name-nocw; flags=(--no-cw-rules); }
    proj=(data/"$name"-*)
    docker rm -f n100-eval > /dev/null 2>&1
    docker run --name n100-eval -v "$PWD:/app" -w /app deepagents-bench eval \
      --out "$dir" --project "${proj[0]}" --build-dir "$dir/build-llvm" \
      --jobs 2 --repair-rounds 0 "${flags[@]}" > "$dir.log" 2>&1
    if [ -f "$dir/results.csv" ]; then log "$dir: eval done"; else log "$dir: eval FAILED (no results.csv)"; fi
  done
done
log "EVAL FINISHED"
