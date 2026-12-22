#!/usr/bin/env bash
# Re-grade runs whose judge failed (infra rows), one run at a time, then replace their ledger rows.
#   scripts/regrade.sh <run-dir> [run-dir ...]     (on the VM; label and note are kept from the ledger)
export PATH=$HOME/.local/bin:$PATH
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
LOG=$ROOT/runs/ablate.log
say() { echo "$(date -u +%F_%T) [regrade] $*" | tee -a "$LOG"; }
for run in "$@"; do
  run=$(cd "$run" && pwd); name=$(basename "$run")
  meta=$(python3 - "$name" <<'PY'
import json, sys
for l in open("analysis/ledger.jsonl"):
  r = json.loads(l)
  if r.get("run") == sys.argv[1]:
    print(json.dumps([r.get("label") or "", r.get("note") or ""])); break
PY
)
  label=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])[0])" "$meta")
  note=$(python3 -c "import json,sys; print(json.loads(sys.argv[1])[1])" "$meta")
  say "START $name (label $label)"
  (cd upstream/ple && uv run python eval/run.py --regrade "$run" --env-file "$ROOT/local.env" \
     --tasks-dir "$ROOT/tasks_git/ple-dev/tasks") > "$run.regrade.log" 2>&1
  python3 analysis/classify.py "$run" --md --json "$run/classify.json" > "$run.classify.md" 2>&1
  python3 analysis/ledger.py add "$run" --label "$label" --note "$note; regraded" | tee -a "$LOG"
  say "DONE $name"
done
