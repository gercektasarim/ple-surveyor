#!/usr/bin/env python3
"""Writeup figures and the ablation table, from analysis/ledger.jsonl (measured rows only).

  python3 analysis/figures.py [--out writeup] [--labels K0,K2gp] [--runs ab-f] [--of 29] [--table-only]
      [--sweep ab-g8-k2gp,ab-g9-k2gp,ab-b055,ab-b200]

--runs keeps rows whose run name starts with one of the given prefixes (the full dev runs); --of N counts the tasks
of the set that have no row (not run) as their own symptom; --sweep names the runs of one profile at several token
budgets (right panel of figure 2).

fig1_architecture.png    the phase pipeline; every box is a PHASES switch (drawn, not measured)
fig2_score_cost.png      mean score vs. mean tokens per task, one point per (model, profile)
fig3_failure_breakdown.png  symptom shares per (model, profile): where the points are lost
ablation.md              the table the writeup quotes: valid n, mean, zero share, tokens, per model and profile

Rows with symptom infra/provider are excluded from scores (not harness results) but counted in the table.
Labels missing from the ledger are skipped, so the script runs before, during and after the measurements.
"""

import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.environ.get("PLE_LEDGER") or os.path.join(HERE, "ledger.jsonl")
ORDER = ["K0", "K0g", "K0gp", "K1", "K2", "K2r", "K2n", "K2g", "K2gp", "K2gg", "K2gz", "K3", "K4", "K4p", "K5", "legacy",
         "legacy_g"]
SYMPTOMS = ["good", "partial", "constraints", "low_content", "gate_zero", "no_output", "harness", "not_run"]
COLORS = {"good": "#2f7d4f", "partial": "#7fb069", "constraints": "#e3b23c", "low_content": "#d98c3f",
          "gate_zero": "#c8553d", "no_output": "#8e2c2c", "harness": "#6b6b6b", "not_run": "#c9c9c9"}
OF = 0  # --of: size of the task set; tasks without a row count as not_run


def rows_of(runs=None):
  rows = [json.loads(l) for l in open(LEDGER)] if os.path.exists(LEDGER) else []
  return [r for r in rows if not runs or str(r.get("run", "")).startswith(tuple(runs))]


def load(labels=None, runs=None):
  rows = rows_of(runs)
  groups = collections.defaultdict(list)
  for r in rows:
    lab = r.get("label") or r.get("phases")
    if labels and lab not in labels:
      continue
    groups[(r.get("model", "?").split("/")[-1], lab)].append(r)
  key = lambda k: (k[0], ORDER.index(k[1]) if k[1] in ORDER else 99, k[1])
  return dict(sorted(groups.items(), key=lambda kv: key(kv[0])))


def summary(g):
  valid = [r for r in g if r["symptom"] not in ("infra", "provider")]
  n = len(valid)
  tok = [(r.get("input_tokens") or 0) + (r.get("output_tokens") or 0) for r in valid]
  return {"rows": len(g), "valid": n, "mean": sum(r["score"] for r in valid) / n if n else None,
          "zero": sum(r["score"] == 0 for r in valid) / n if n else None,
          "tokens": sum(tok) / n if n else None,
          "symptoms": collections.Counter(r["symptom"] for r in valid), "tasks": len({r["task"] for r in g})}


def table(groups):
  out = ["| model | profile | rows | valid | mean score | zero-score share | tokens/task | dominant symptom |",
         "|---|---|--:|--:|--:|--:|--:|---|"]
  for (model, lab), g in groups.items():
    s = summary(g)
    if not s["valid"]:
      out.append(f"| {model} | {lab} | {s['rows']} | 0 | | | | |")
      continue
    dom = s["symptoms"].most_common(1)[0][0]
    out.append(f"| {model} | {lab} | {s['rows']} | {s['valid']} | {s['mean']:.3f} | {s['zero']:.0%} |"
               f" {s['tokens'] / 1e6:.2f}M | {dom} |")
  return "\n".join(out) + "\n"


def fig_architecture(path):
  import matplotlib.pyplot as plt
  from matplotlib.patches import FancyBboxPatch
  stages = [("survey", "inventory"), ("index", "BM25\nindex"), ("spec", "task spec\n(JSON)"),
            ("validate", "revisions,\ngaps"), ("pack", "context\npack"), ("route", "light/\nstd/deep"),
            ("plan", "planner,\ngate 1"), ("steps", "step plan"), ("work", "worker\n(+guard)"),
            ("gate", "file checks,\nrepair loop"), ("verify", "verifier,\nchecks"), ("improve", "last\nrevision"),
            ("audit", "deliverable\naudit"), ("assure", "final\ngate 3")]
  fig, ax = plt.subplots(figsize=(15, 3.2))
  ax.set_xlim(0, len(stages)); ax.set_ylim(0, 3); ax.axis("off")
  core = {"work"}
  default = {"survey", "index", "spec", "validate", "pack", "route", "plan", "steps", "gate", "verify",
             "improve"}  # submitted profile K2gg
  for i, (name, sub) in enumerate(stages):
    c = "#2f5d8a" if name in core else ("#b8cde3" if name in default else "#f2f2f2")
    ax.add_patch(FancyBboxPatch((i + 0.08, 1.0), 0.84, 1.2, boxstyle="round,pad=0.02", fc=c, ec="#2f5d8a"))
    ax.text(i + 0.5, 1.85, name, ha="center", va="center", fontsize=10, weight="bold",
            color="white" if name in core else "#1b2a3a")
    ax.text(i + 0.5, 1.35, sub, ha="center", va="center", fontsize=7.5, color="white" if name in core else "#33475b")
    if i < len(stages) - 1:
      ax.annotate("", (i + 1.08, 1.6), (i + 0.92, 1.6), arrowprops=dict(arrowstyle="->", color="#555"))
  ax.text(0.05, 2.65, "Every box is a PHASES switch; only `work` is required. Blue: on in the submitted profile"
          " (K2gg); grey: measured, off. Worker add-ons: guard, register review, autopath, early draft, IFC notes.",
          fontsize=9)
  ax.text(0.05, 0.45, "Token budget split across phases; guard forces deliverable checkpoints; final note states"
          " anything not delivered.", fontsize=9)
  fig.savefig(path, dpi=160, bbox_inches="tight"); plt.close(fig)


def fig_cover(path):
  """Media Gallery cover (2:1): the headline, no measured numbers."""
  import matplotlib.pyplot as plt
  from matplotlib.patches import FancyBboxPatch
  fig = plt.figure(figsize=(12, 6), dpi=150)
  ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 12); ax.set_ylim(0, 6); ax.axis("off")
  ax.add_patch(plt.Rectangle((0, 0), 12, 6, color="#13263a"))
  ax.text(0.7, 4.6, "ple-surveyor", fontsize=40, weight="bold", color="white")
  ax.text(0.7, 3.85, "An agent harness for Physical-Engineering's Last Exam", fontsize=19, color="#b8cde3")
  ax.text(0.7, 3.1, "Most lost points are files that never arrive.", fontsize=17, color="#f2c14e", style="italic")
  steps = ["read the project", "plan the deliverables", "write files early", "check what is on disk"]
  for i, t in enumerate(steps):
    x = 0.7 + i * 2.75
    ax.add_patch(FancyBboxPatch((x, 1.0), 2.45, 1.05, boxstyle="round,pad=0.04", fc="#2f5d8a", ec="#b8cde3"))
    ax.text(x + 1.225, 1.52, t, ha="center", va="center", fontsize=13, color="white")
    if i < len(steps) - 1:
      ax.annotate("", (x + 2.72, 1.52), (x + 2.5, 1.52), arrowprops=dict(arrowstyle="->", color="#b8cde3", lw=2))
  ax.text(0.7, 0.4, "Every addition is a switch with an ON/OFF test, kept only if a fixed gate does not reject it.",
          fontsize=11.5, color="#b8cde3")
  fig.savefig(path, dpi=150); plt.close(fig)


def fig_score_cost(groups, path, sweep=None):
  import matplotlib.pyplot as plt
  sweep_rows = [r for r in rows_of(sweep) if r["symptom"] not in ("infra", "provider")] if sweep else []
  if sweep_rows:
    fig, (ax, bx) = plt.subplots(1, 2, figsize=(11.5, 4.4))
  else:
    fig, ax = plt.subplots(figsize=(6.4, 4.4))
  markers = {}
  for (model, lab), g in groups.items():
    s = summary(g)
    if not s["valid"]:
      continue
    m = markers.setdefault(model, "osD^v"[len(markers) % 5])
    ax.scatter(s["tokens"] / 1e6, s["mean"], marker=m, s=60, color=f"C{list(markers).index(model)}", label=model)
    ax.annotate(lab, (s["tokens"] / 1e6, s["mean"]), textcoords="offset points", xytext=(5, 4), fontsize=8)
  handles, names = ax.get_legend_handles_labels()
  seen = {}
  for h, n in zip(handles, names):
    seen.setdefault(n, h)
  if seen:
    ax.legend(seen.values(), seen.keys(), fontsize=8)
  ax.set_xlabel("mean tokens per task (millions)"); ax.set_ylabel("mean score (valid runs)")
  ax.set_title("Score vs. cost per harness profile"); ax.grid(alpha=0.3)
  if sweep_rows:
    by = collections.defaultdict(list)
    for r in sweep_rows:
      by[int(r.get("budget") or 0)].append(r)
    pts = sorted((b / 1e6, sum(r["score"] for r in g) / len(g),
                  sum((r.get("input_tokens") or 0) + (r.get("output_tokens") or 0) for r in g) / len(g) / 1e6, len(g))
                 for b, g in by.items() if b)
    bx.plot([p[0] for p in pts], [p[1] for p in pts], "o-", color="C0", label="mean score")
    for b, m, t, n in pts:
      bx.annotate(f"{t:.2f}M used, n={n}", (b, m), textcoords="offset points", xytext=(5, 4), fontsize=8)
    bx.set_xlabel("token budget per task (millions)"); bx.set_ylabel("mean score")
    bx.set_title("One profile at several budgets"); bx.grid(alpha=0.3)
  fig.savefig(path, dpi=160, bbox_inches="tight"); plt.close(fig)


def fig_failures(groups, path):
  import matplotlib.pyplot as plt
  keys = [k for k, g in groups.items() if summary(g)["valid"]]
  fig, ax = plt.subplots(figsize=(max(6, 0.7 * len(keys) + 2), 4.4))
  bottom = [0.0] * len(keys)
  for sym in SYMPTOMS:
    vals = []
    for k in keys:
      s = summary(groups[k])
      runs_per_task = s["valid"] / max(1, s["tasks"])
      total = max(s["valid"], OF * runs_per_task) if OF else s["valid"]
      n = (total - s["valid"]) if sym == "not_run" else s["symptoms"].get(sym, 0)
      vals.append(n / total)
    ax.bar(range(len(keys)), vals, bottom=bottom, color=COLORS[sym], label=sym)
    bottom = [b + v for b, v in zip(bottom, vals)]
  ax.set_xticks(range(len(keys)))
  one_model = len({m for m, _ in keys}) == 1
  ax.set_xticklabels([l if one_model else f"{l}\n{m}" for m, l in keys], fontsize=7.5, rotation=0 if one_model else 30)
  if one_model:
    ax.set_xlabel(f"profile ({keys[0][0]})")
  ax.set_ylabel(f"share of the {OF} dev tasks" if OF else "share of valid task runs")
  ax.set_title("Where points are lost (symptom per task run)")
  ax.legend(fontsize=7.5, bbox_to_anchor=(1.01, 1), loc="upper left")
  fig.savefig(path, dpi=160, bbox_inches="tight"); plt.close(fig)


def main(argv):
  out = argv[argv.index("--out") + 1] if "--out" in argv else os.path.join(HERE, "..", "writeup")
  global OF
  labels = set(argv[argv.index("--labels") + 1].split(",")) if "--labels" in argv else None
  runs = argv[argv.index("--runs") + 1].split(",") if "--runs" in argv else None
  sweep = argv[argv.index("--sweep") + 1].split(",") if "--sweep" in argv else None
  OF = int(argv[argv.index("--of") + 1]) if "--of" in argv else 0
  os.makedirs(out, exist_ok=True)
  groups = load(labels, runs)
  t = table(groups)
  open(os.path.join(out, "ablation.md"), "w").write(t)
  print(t)
  if "--table-only" in argv:
    return 0
  fig_cover(os.path.join(out, "cover.png"))
  fig_architecture(os.path.join(out, "fig1_architecture.png"))
  fig_score_cost(groups, os.path.join(out, "fig2_score_cost.png"), sweep)
  fig_failures(groups, os.path.join(out, "fig3_failure_breakdown.png"))
  print("figures written to", os.path.abspath(out))
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
