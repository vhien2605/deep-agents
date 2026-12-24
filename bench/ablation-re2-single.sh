#!/usr/bin/env bash
# Single-agent configuration of the RE2 ablation (28 hard methods): no
# subagents, one agent holds every tool (src/agent.py `ablate=subagents`).
# Generation and the cw/nocw scorings come from ablation-re2-full.sh; this adds
# the scoring Table 3.7 uses: no CITYWALK rules, no repair round, and a test
# binary that aborts is rerun one case at a time (--isolate-crashes).
#
#   bench/ablation-re2-single.sh
#
# Results: runs/ablation-re2-full/subagents{,-nocw,-iso}/
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT=runs/ablation-re2-full
PROJ=data/re2-bc423653fdf28618554da96e1532662d1e33eaca
log() { echo "$(date +%T) $*" >> "$ROOT/chain.log"; }

bash bench/ablation-re2-full.sh subagents

OUT=$ROOT/subagents
[ -f "$OUT/manifest.json" ] || { log "subagents: no manifest, iso not scored"; exit 1; }
mkdir -p "$OUT-iso"
cp "$OUT/manifest.json" "$OUT-iso/" && cp -r "$OUT/generated" "$OUT-iso/" 2>/dev/null
docker rm -f abl-eval > /dev/null 2>&1
docker run --name abl-eval -v "$PWD:/app" -w /app deepagents-bench eval \
  --out "$OUT-iso" --project "$PROJ" --build-dir "$OUT-iso/build-llvm" \
  --jobs 2 --repair-rounds 0 --no-cw-rules --isolate-crashes >> "$OUT-iso.log" 2>&1
if [ -f "$OUT-iso/results.csv" ]; then log "$OUT-iso: eval done"; else log "$OUT-iso: eval FAILED"; fi
log "SINGLE-AGENT CHAIN FINISHED"
