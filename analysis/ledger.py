#!/usr/bin/env python3
"""P6 result ledger: every measured run, one row per task, in analysis/ledger.jsonl; statistics over it.

  python3 analysis/ledger.py add <run-dir> [--label K3] [--note "..."]   append a run (after eval/run.py; replaces that run's rows)
  python3 analysis/ledger.py stats [--by config|model|route|symptom|assurance]
  python3 analysis/ledger.py calibration          pre-score estimate vs. real grade (runs with 'prescore')

A row keeps what is needed to reproduce and compare: harness commit (from the entry's git log), model, phases,
budget, task, score, symptom (analysis/classify.py), tokens, minutes, route and assurance decision. Rows whose
symptom is infra or provider are kept but excluded from score statistics: they are not harness results.
Only measured facts go in; root causes are written by hand in analysis/root_causes.md.
"""

import collections
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.environ.get("PLE_LEDGER") or os.path.join(HERE, "ledger.jsonl")
sys.path.insert(0, HERE)
import classify  # noqa: E402


def entry_info(sub_dir: str) -> dict:
  info = {"commit": "", "phases": "", "budget": ""}
  if not sub_dir or not os.path.isdir(sub_dir):
    return info
  try:
    info["commit"] = subprocess.run(["git", "-C", sub_dir, "log", "-1", "--format=%h %s"], capture_output=True,
                                    text=True, timeout=10).stdout.strip()
  except (OSError, subprocess.SubprocessError):
    pass
  try:
    for line in open(os.path.join(sub_dir, "submission.yaml")):
      line = line.strip()
      if line.startswith("PHASES:"):
        info["phases"] = line.split(":", 1)[1].strip().strip('"')
      if line.startswith("TOKEN_BUDGET:"):
        info["budget"] = line.split(":", 1)[1].strip().strip('"')
  except OSError:
    pass
  return info


def add(run: str, label: str, note: str) -> int:
  r, rows = classify.classify(run)
  info = entry_info(r.get("submission_dir", ""))
  name = os.path.basename(run.rstrip("/"))
  if os.path.exists(LEDGER):  # re-adding a run (e.g. after --regrade) replaces its rows
    keep = [l for l in open(LEDGER) if l.strip() and json.loads(l).get("run") != name]
    with open(LEDGER, "w") as fh:
      fh.writelines(keep)
  n = 0
  with open(LEDGER, "a") as fh:
    for x in rows:
      fh.write(json.dumps({
          "run": name, "date": r.get("date"), "label": label, "note": note,
          "submission": r.get("submission"), "model": r.get("model"), "judge": r.get("judge_model"), **info,
          "task": x["id"], "score": x["score"], "symptom": x["symptom"], "minutes": x["min"],
          "input_tokens": x["in"], "output_tokens": x["out"], "route": x.get("route", ""),
          "assurance": x.get("assurance", ""), "rollbacks": x.get("rollbacks", 0),
          "prescore": x.get("prescore"),
      }) + "\n")
      n += 1
  print(f"added {n} rows from {run} (label {label or '-'}, commit {info['commit'] or '?'})")
  return 0


def calibration() -> int:
  """How well the harness's own pre-score predicts the grade: mean error, and how often it was optimistic."""
  rows = [json.loads(l) for l in open(LEDGER)] if os.path.exists(LEDGER) else []
  pairs = [(r["prescore"], r["score"]) for r in rows if r.get("prescore") is not None
           and r["symptom"] not in ("infra", "provider")]
  if not pairs:
    print("no rows with a pre-score yet")
    return 0
  err = [p - s for p, s in pairs]
  print(f"rows {len(pairs)}; mean estimate {sum(p for p, _ in pairs) / len(pairs):.3f}; mean grade"
        f" {sum(s for _, s in pairs) / len(pairs):.3f}; mean error {sum(err) / len(err):+.3f};"
        f" mean |error| {sum(abs(e) for e in err) / len(err):.3f}; optimistic (>0.1 over) {sum(e > 0.1 for e in err)}")
  return 0


def stats(by: str) -> int:
  rows = [json.loads(l) for l in open(LEDGER)] if os.path.exists(LEDGER) else []
  key = {"config": lambda r: r.get("label") or r.get("phases"), "model": lambda r: r.get("model"),
         "route": lambda r: r.get("route") or "-", "symptom": lambda r: r.get("symptom"),
         "assurance": lambda r: r.get("assurance") or "-"}[by]
  groups = collections.defaultdict(list)
  for r in rows:
    groups[key(r)].append(r)
  print(f"| {by} | rows | valid | mean score | zero-score share | mean input tokens | success (>=0.5) |")
  print("|---|--:|--:|--:|--:|--:|--:|")
  for k, g in sorted(groups.items(), key=lambda kv: str(kv[0])):
    valid = [r for r in g if r["symptom"] not in ("infra", "provider")]
    if not valid:
      print(f"| {k} | {len(g)} | 0 | | | | |")
      continue
    mean = sum(r["score"] for r in valid) / len(valid)
    zero = sum(r["score"] == 0 for r in valid) / len(valid)
    toks = [r["input_tokens"] for r in valid if r.get("input_tokens")]
    succ = sum(r["score"] >= 0.5 for r in valid) / len(valid)
    print(f"| {k} | {len(g)} | {len(valid)} | {mean:.3f} | {zero:.0%} | {sum(toks) / len(toks) if toks else 0:,.0f} |"
          f" {succ:.0%} |")
  return 0


def main(argv):
  if not argv:
    print(__doc__)
    return 2
  opt = lambda f, d="": argv[argv.index(f) + 1] if f in argv else d
  if argv[0] == "add":
    return add(argv[1], opt("--label"), opt("--note"))
  if argv[0] == "stats":
    return stats(opt("--by", "config"))
  if argv[0] == "calibration":
    return calibration()
  print(__doc__)
  return 2


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
