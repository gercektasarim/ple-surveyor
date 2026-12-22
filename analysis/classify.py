#!/usr/bin/env python3
"""First-pass failure classification of an eval/run.py run, from its own logs and grader output.

  python3 analysis/classify.py <run-dir> [more runs...] [--md] [--json out.json]

For every task: score, a SYMPTOM class decided by fixed rules below, and the evidence behind it (calls per role,
rate-limit failures, compactions, budget stop, deliverable present, grader gate fields, verifier verdicts).
The symptom is what the logs show; the ROOT CAUSE (context / retrieval / reasoning / planning / model capability /
execution / verification / ambiguity) is a human judgement made after reading the trace, recorded in
analysis/root_causes.md. Only `hint` is suggested here.

Symptoms, first match wins:
  infra         no measurement: image not built, evaluator or environment failure
  provider      the model endpoint refused calls (429 daily quota or concurrency) and the harness gave up
  harness       the harness exited with another error
  no_output     the session ended without any deliverable file
  gate_zero     deliverable present but the grader could not grade it or a validity gate zeroed it
  constraints   graded, most content right, hard-constraint compliance pulls the score down
  low_content   graded, low score on content (rubric points or item scores)
  partial       0.3 <= score < 0.7
  good          score >= 0.7
"""

import collections
import glob
import json
import os
import re
import sys


def read(path):
  try:
    return open(path, errors="replace").read()
  except OSError:
    return ""


def load_json(path):
  try:
    return json.load(open(path))
  except (OSError, ValueError):
    return {}


def find(obj, key):
  """First value of `key` anywhere in a nested dict/list."""
  if isinstance(obj, dict):
    if key in obj:
      return obj[key]
    for v in obj.values():
      r = find(v, key)
      if r is not None:
        return r
  elif isinstance(obj, list):
    for v in obj:
      r = find(v, key)
      if r is not None:
        return r
  return None


def trial_evidence(trial_dir):
  ev = {}
  logs = "".join(read(p) for p in glob.glob(os.path.join(trial_dir, "agent", "*.txt")))
  serve = read(os.path.join(trial_dir, "agent", "serve.log"))
  calls = collections.Counter(re.findall(r"harness: (planner|worker|verifier\d*): (?:bash|read_file|write_file|edit_file|inspect|view_image|mcp_\w+) ", logs))
  ev["tool_calls"] = dict(calls)
  ev["rate_limited"] = len(re.findall(r"model call failed \(Error code: 429", logs))
  ev["daily_quota"] = "daily_token_limit_exceeded" in logs + serve
  ev["capacity"] = bool(re.search(r"gave up: \w+Error: Error code: 50[23]|model_capacity_exhausted.{0,400}gave up", serve + logs, re.S))
  ev["retries"] = len(re.findall(r"model call failed", logs))
  ev["compactions"] = len(re.findall(r"context: ", logs))
  ev["budget_stop"] = len(re.findall(r"token budget for this step is used up", logs))
  ev["metrics"] = {}
  for raw in re.findall(r"harness: metric (\{.*?\})\s*$", logs, re.M):
    try:
      mm = json.loads(raw)
      ev["metrics"][mm.get("phase", "?")] = mm
    except ValueError:
      pass
  mt = ev["metrics"]
  ev["route"] = mt.get("route", {}).get("route", "")
  ev["assurance"] = mt.get("assure_final", {}).get("decision", "")
  ev["design"] = mt.get("assure_design1", {}).get("decision", "")
  ev["prescore"] = mt.get("prescore_2", mt.get("prescore_1", {})).get("score")  # last estimate, vs. the real grade
  ev["prescore_first"] = mt.get("prescore_1", {}).get("score")
  ev["rollbacks"] = sum(1 for k, v in mt.items() if k.startswith("fix") and v.get("rolled_back"))
  ev["check_errors"] = [v.get("check_errors") for k, v in sorted(mt.items()) if k.startswith("verify")]
  m = re.search(r"tokens: (\d+) of (\d+) budgeted", logs)
  ev["budget_used"] = [int(m.group(1)), int(m.group(2))] if m else None
  verdicts = re.findall(r"harness: verifier (\d+) \(\d+ calls\): (.{0,40})", logs)
  ev["verifier"] = ["PASS" if v.strip("*_.# ").upper().startswith("PASS") else "gaps" for _, v in verdicts]
  ev["audit_gaps"] = "audit gaps:" in logs
  ev["gave_up"] = (re.search(r"the harness gave up: (\w+)", serve + logs) or [None, None])[1]
  deliv = os.path.join(trial_dir, "deliverables")
  ev["deliverable_files"] = sum(len(f) for _, _, f in os.walk(deliv)) if os.path.isdir(deliv) else 0
  grade = {}
  for name in ("grade.json", "metrics.json"):
    grade.update(load_json(os.path.join(trial_dir, "verifier", name)))
  g = {}
  for key in ("valid", "verdict", "exec_status", "judge_status", "mean_p", "frac_gated", "frac_full_compliance", "mean_O",
              "weighted_points", "possible_weighted_points"):
    v = find(grade, key)
    if v is not None:
      g[key] = v
  errs = find(grade, "gate_errors")
  if errs:
    g["gate_errors"] = len(errs)
  ev["grader"] = g
  return ev


def symptom(task, ev):
  status, score, g = task.get("status", ""), task.get("score") or 0.0, ev.get("grader", {})
  if not task.get("measured", True) or status.startswith(("evaluator", "its image")) or "grader failed" in status:
    return "infra", "not a harness result; rerun"
  if status.startswith("harness"):
    if ev.get("daily_quota") or ev.get("gave_up") in ("RateLimitError", "InternalServerError", "APITimeoutError",
                                                       "APIConnectionError") or ev.get("capacity"):
      return "provider", "endpoint quota or concurrency; rerun within limits"
    return "harness", "execution failure: read serve.log"
  if not ev.get("deliverable_files") or g.get("exec_status") == "ERR_NO_SUBMISSION":
    return "no_output", "execution or planning: nothing was written"
  if score >= 0.7:
    return "good", ""
  if score >= 0.3:
    return "partial", "read grader items for the missing part"
  if g.get("valid") in (0, 0.0) or g.get("gate_errors") or str(g.get("verdict", "")).upper().endswith("FAILED"):
    return "gate_zero", "format or validity gate: verification should have caught it"
  if g.get("mean_p", 0) >= 0.5 and g.get("frac_full_compliance", 1) < 0.5:
    return "constraints", "hard constraints missed: context (constraint register) or reasoning"
  return "low_content", "content: context/retrieval or model capability; read the trace"


def classify(run_dir):
  r = load_json(os.path.join(run_dir, "results.json"))
  rows = []
  for t in r.get("tasks", []):
    ev = trial_evidence(os.path.join(run_dir, t["trial"])) if t.get("trial") else {}
    s, hint = symptom(t, ev)
    tok = t.get("tokens") or {}
    rows.append({
        "id": t["id"], "score": t.get("score") or 0.0, "status": t.get("status", "").split("\n")[0][:60], "symptom": s,
        "hint": hint, "min": round(t["seconds"] / 60, 1) if t.get("seconds") else None,
        "in": tok.get("input"), "out": tok.get("output"), **ev,
    })
  return r, rows


def main(argv):
  md = "--md" in argv
  out = argv[argv.index("--json") + 1] if "--json" in argv else None
  runs = [a for i, a in enumerate(argv) if not a.startswith("--") and (i == 0 or argv[i - 1] != "--json")]
  everything = {}
  for run in runs:
    r, rows = classify(run)
    name = os.path.basename(run.rstrip("/"))
    everything[name] = rows
    counts = collections.Counter(x["symptom"] for x in rows)
    valid = [x for x in rows if x["symptom"] not in ("infra", "provider")]
    mean = sum(x["score"] for x in valid) / len(valid) if valid else float("nan")
    print(f"\n## {name}: {r.get('submission')} / {r.get('model')}")
    print(f"tasks {len(rows)}; valid measurements {len(valid)}; mean over valid {mean:.3f}; symptoms {dict(counts)}")
    if md:
      print("| task | score | symptom | min | in | out | tools p/w/v | 429 | compact | budget | files | verifier | route |"
            " assure | rollback | grader |")
      print("|---|--:|---|--:|--:|--:|---|--:|--:|---|--:|---|---|---|--:|---|")
    for x in sorted(rows, key=lambda x: (x["symptom"], x["id"])):
      tc = x.get("tool_calls", {})
      tools = f"{tc.get('planner', 0)}/{tc.get('worker', 0)}/{sum(v for k, v in tc.items() if k.startswith('verifier'))}"
      bu = x.get("budget_used")
      budget = (f"{bu[0] / bu[1]:.0%}" if bu else "") + ("*" if x.get("budget_stop") else "")
      g = " ".join(f"{k}={v:.2f}" if isinstance(v, float) else f"{k}={v}" for k, v in x.get("grader", {}).items())
      cells = [x["id"], f"{x['score']:.3f}", x["symptom"], x["min"] or "", x["in"] or "", x["out"] or "", tools,
               x.get("rate_limited", ""), x.get("compactions", ""), budget, x.get("deliverable_files", ""),
               ",".join(x.get("verifier", [])), x.get("route", ""), x.get("assurance", ""), x.get("rollbacks", ""), g[:90]]
      print(("| " + " | ".join(str(c) for c in cells) + " |") if md else "  ".join(str(c) for c in cells))
  if out:
    json.dump(everything, open(out, "w"), indent=1, default=str)


if __name__ == "__main__":
  main(sys.argv[1:])
