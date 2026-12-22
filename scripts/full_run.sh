#!/usr/bin/env bash
# Full dev-set run in quota-sized chunks: the 17 filesystem dev tasks (the 12 MCP-world tasks cannot start on this
# VM: its CPU has no AVX2), one model and one profile, each chunk through scripts/ablate.sh (quota waits, classify,
# ledger, regrade). Runs on the VM.
#
#   COMMIT=<sha> scripts/full_run.sh <tag> <model> <profile> [chunk size, default 5]
#   e.g. COMMIT=ed49847 scripts/full_run.sh f1 gemma-4-31b K2gp
#
# Each chunk is its own run dir runs/ab-<tag>-c<n>-<profile>-<time>/ with its artifacts/ copy; merge them into an entry
# with: uv run python -m kit artifacts <entry> --from <run dir>   (one call per chunk).
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
TAG=$1; MODEL=$2; PROFILE=$3; SIZE=${4:-5}
[ -n "$PROFILE" ] || { sed -n 2,10p "$0"; exit 2; }
ALL=(fire-test-validation-memo landscape-sheet-revision data-center-site-model data-hall-mep-routing
     data-hall-mep-routing-offset cooling-water-flush-plan data-hall-device-takeoff division-26-specifications
     heat-rejection-life-cycle-cost mv-conveyance-study roof-deck-design seismic-diaphragm-shear wind-diaphragm-shear
     eor-review-corrections foundation-strategy frame-extension-method lv-cable-sizing)
n=0
for ((i = 0; i < ${#ALL[@]}; i += SIZE)); do
  n=$((n + 1))
  chunk=$(IFS=,; echo "${ALL[*]:i:SIZE}")
  TASKS=$chunk scripts/ablate.sh "$TAG-c$n" "$MODEL" 2 "$PROFILE" || echo "$(date -u +%F_%T) [$TAG] chunk $n failed" >> runs/ablate.log
done
echo "$(date -u +%F_%T) [$TAG] FULL_DONE" >> runs/ablate.log
