#!/usr/bin/env bash
# Ablation runner: one model, a list of harness profiles (scripts/profiles.json), the fixed 6-task set,
# a pinned harness commit, and the EVREN daily quota respected. Runs on the VM.
#
#   scripts/ablate.sh <tag> <model> <parallel> <profile> [profile ...]   (parallel = eval/run.py --trials: tasks at once)
#   e.g. scripts/ablate.sh g1 gemma-4-31b 1 K0 K0g K1 K3 K4
#
# Env: COMMIT (harness commit to pin; default: harness HEAD), BUDGET (tokens/task, default 1100000),
#      TASKS (comma list; default the P0 set), DAY_CAP (tokens/day this script may plan to use, default 13000000:
#      the 15M quota minus room for the judge), DRY=1 (print the plan, run nothing).
# Each profile: wait for quota room and an open endpoint, make the entry, eval/run.py, classify, ledger add.
# Log: ~/ple/runs/ablate.log. A profile that ends with provider/quota failures is rerun once after the reset.
export PATH=$HOME/.local/bin:$PATH
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
TAG=$1; MODEL=$2; TRIALS=$3; shift 3; PROFILES=("$@")
[ ${#PROFILES[@]} -gt 0 ] || { sed -n 2,12p "$0"; exit 2; }
TASKS=${TASKS:-landscape-sheet-revision,data-hall-mep-routing,wind-diaphragm-shear,mv-conveyance-study,frame-extension-method,lv-cable-sizing}
BUDGET=${BUDGET:-1100000}
DAY_CAP=${DAY_CAP:-13000000}
NTASK=$(echo "$TASKS" | tr ',' '\n' | wc -l)
NEED=$(( NTASK * BUDGET ))  # worst case for one profile (--trials is concurrency, one run per task)
COMMIT=${COMMIT:-$(git -C harness rev-parse --short HEAD)}
PIN=$ROOT/harness-$COMMIT
LOG=$ROOT/runs/ablate.log
mkdir -p runs
say() { echo "$(date -u +%F_%T) [$TAG] $*" | tee -a "$LOG"; }
for p in "${PROFILES[@]}"; do
  python3 -c "import json,sys; json.load(open('scripts/profiles.json'))[sys.argv[1]]" "$p" 2>/dev/null \
    || { echo "unknown profile $p (see scripts/profiles.json)"; exit 2; }
done
say "plan: model=$MODEL commit=$COMMIT parallel=$TRIALS tasks=$NTASK budget=$BUDGET profiles=${PROFILES[*]}" \
    "worst case $(( NEED / 1000000 ))M tokens/profile, day cap $(( DAY_CAP / 1000000 ))M"
[ "${DRY:-0}" = 1 ] && exit 0

# Pin the harness: a clean checkout of COMMIT, shared by every profile of this tag.
if [ ! -d "$PIN" ]; then
  git -C harness worktree add --detach "$PIN" "$COMMIT" >/dev/null 2>&1 || git clone -q harness "$PIN"
  git -C "$PIN" checkout -q "$COMMIT"
fi
export HARNESS_SRC=$PIN

set -a; . "$ROOT/local.env"; set +a
probe() {  # one 1-token call; prints the HTTP status
  curl -s -o /dev/null -w '%{http_code}' -m 60 https://your-endpoint.example/v1/chat/completions \
    -H "Authorization: Bearer $MODEL_API_KEY" -H 'Content-Type: application/json' \
    -d "{\"model\":\"$MODEL\",\"max_tokens\":1,\"messages\":[{\"role\":\"user\",\"content\":\"ok\"}]}"
}
used_today() {  # tokens this ledger already holds for runs dated today (UTC)
  python3 - "$ROOT/analysis/ledger.jsonl" <<'PY'
import json, sys, datetime, os
day = datetime.datetime.utcnow().strftime("%Y-%m-%d"); n = 0
if os.path.exists(sys.argv[1]):
  for l in open(sys.argv[1]):
    r = json.loads(l)
    if (r.get("date") or "").startswith(day):
      n += (r.get("input_tokens") or 0) + (r.get("output_tokens") or 0)
print(n)
PY
}
sleep_to_reset() {  # until 00:03 UTC tomorrow
  local now next; now=$(date -u +%s); next=$(( (now / 86400 + 1) * 86400 + 180 ))
  say "$1; sleeping until $(date -u -d @$next +%F_%T)"; sleep $(( next - now ))
}
wait_room() {
  local used; used=$(used_today)
  [ $(( used + NEED )) -gt "$DAY_CAP" ] && sleep_to_reset "quota: used ${used} today, profile may need ${NEED}"
  for i in $(seq 1 36); do
    code=$(probe); [ "$code" = 200 ] && return 0
    say "endpoint answered $code; waiting 10 min ($i/36)"; sleep 600
  done
  sleep_to_reset "endpoint never opened"; [ "$(probe)" = 200 ]
}
run_profile() {
  local p=$1 name out
  name="ab-$TAG-$(echo "$p" | tr 'A-Z_' 'a-z-')"  # submission names: a-z, 0-9 and '-' 
  wait_room || { say "SKIP $p: endpoint closed"; return 1; }
  scripts/make_entry.sh "$name" "$MODEL" "@$p" "" "$BUDGET" >/dev/null
  out=$ROOT/runs/$name-$(date -u +%m%d-%H%M)
  say "START $p -> $out"
  (cd upstream/ple && uv run python eval/run.py "$ROOT/scratch/entries/$name" --env-file "$ROOT/local.env" \
     --tasks-dir "$ROOT/tasks_git/ple-dev/tasks" --tasks "$TASKS" --trials "$TRIALS" --no-export --out "$out") \
     > "$out.log" 2>&1
  if [ ! -f "$out/results.json" ]; then
    say "FAIL $p: no results.json; last lines of $out.log:"; tail -5 "$out.log" | tee -a "$LOG"; exit 1
  fi
  python3 analysis/classify.py "$out" --md --json "$out/classify.json" > "$out.classify.md" 2>&1
  python3 analysis/ledger.py add "$out" --label "$p" --note "ablate $TAG, harness $COMMIT, budget $BUDGET" | tee -a "$LOG"
  prov=$(python3 -c "import json,sys; print(sum(r['symptom']=='provider' for rows in json.load(open(sys.argv[1])).values() for r in rows))" \
         "$out/classify.json" 2>/dev/null || echo 0)
  infra=$(python3 -c "import json,sys; print(sum(r['symptom']=='infra' for rows in json.load(open(sys.argv[1])).values() for r in rows))" \
          "$out/classify.json" 2>/dev/null || echo 0)
  if [ "$infra" -gt 0 ]; then  # usually the judge was busy (EVREN fair-share 429): grade those tasks again
    say "$p: $infra infra row(s); regrading once"; scripts/regrade.sh "$out"
  fi
  say "DONE $p -> $out (provider failures: $prov)"
  LAST_PROV=$prov
}
for p in "${PROFILES[@]}"; do
  run_profile "$p"
  if [ "${LAST_PROV:-0}" -ge 2 ]; then
    say "$p had $LAST_PROV provider failures; rerunning once after the quota reset"
    sleep_to_reset "provider failures"; run_profile "$p"
  fi
done
say "ABLATE_DONE"
