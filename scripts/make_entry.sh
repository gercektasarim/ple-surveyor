#!/usr/bin/env bash
# Make a local-run variant of harness/ for a model served by an OpenAI-compatible endpoint (EVREN), as its own
# committed git repo under scratch/entries/<name>/, so kit check and eval/run.py accept it.
#   scripts/make_entry.sh <name> <model> [PHASES] [REASONING_EFFORT]
#   e.g. scripts/make_entry.sh gemma-full gemma-4-31b "survey,plan,work,verify,audit"
#        scripts/make_entry.sh glm-base   glm-5.3     "work" high
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NAME="$1"; MODEL="$2"; PHASES="${3:-survey,plan,work,verify,audit}"; EFFORT="${4:-}"; BUDGET="${5:-}"
if [[ "$PHASES" == @* ]]; then  # a named profile from scripts/profiles.json
  PHASES="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])" "$ROOT/scripts/profiles.json" "${PHASES#@}")"
fi
BASE_URL="${MODEL_BASE_URL_PUBLIC:-https://your-endpoint.example/v1}"
DEST="$ROOT/scratch/entries/$NAME"
SRC="${HARNESS_SRC:-$ROOT/harness}"  # P0 pins a fixed harness commit here
mkdir -p "$DEST"
rsync -a --delete --exclude .git --exclude artifacts --exclude runs "$SRC/" "$DEST/"
python3 - "$DEST/submission.yaml" "$NAME" "$MODEL" "$BASE_URL" "$PHASES" "$EFFORT" "$BUDGET" <<'PY'
import os, re, sys
p, name, model, url, phases, effort, budget = sys.argv[1:8]
s = open(p).read()
s = re.sub(r"^name: .*$", f"name: ple-{name}", s, flags=re.M)
s = re.sub(r"^model_api: .*$", f"model_api: openai-compatible/{model}\nmodel_base_url: {url}", s, flags=re.M)
s = re.sub(r'^  PHASES: ".*"$', f'  PHASES: "{phases}"', s, flags=re.M)
def setenv(s, key, val):  # replace the key under env:, or add it
    if re.search(rf'^  {key}: ".*"$', s, flags=re.M):
        return re.sub(rf'^  {key}: ".*"$', f'  {key}: "{val}"', s, flags=re.M)
    return s.rstrip("\n") + f'\n  {key}: "{val}"\n'
s = setenv(s, "MAX_OUTPUT_TOKENS", "16000")
if effort:
    s = setenv(s, "REASONING_EFFORT", effort)
if budget:
    s = setenv(s, "TOKEN_BUDGET", budget)
for pair in filter(None, os.environ.get("EXTRA_ENV", "").split(",")):  # EXTRA_ENV="KEY=VAL,KEY2=VAL2"
    k, v = pair.split("=", 1)
    s = setenv(s, k.strip(), v.strip())
open(p, "w").write(s)
PY
cd "$DEST"
[ -d .git ] || git init -q
git add -A
git -c user.name=ple -c user.email=ple@local commit -qm "entry $NAME: $MODEL phases=$PHASES" || true
echo "$DEST"; grep -v '^#' submission.yaml
