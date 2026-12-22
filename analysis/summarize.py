#!/usr/bin/env python3
"""Summarize eval/run.py runs: per-task score, status, runtime, tokens and list-price cost.

  python3 analysis/summarize.py upstream/ple/runs/<run>  [more runs...] [--md]

Costs use analysis/prices.json (USD per 1M tokens; cache_read for cached input). A run's model is read from
results.json ("model": google-cloud/<id> or openai-compatible/<name>); unknown models get cost null.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PRICES = json.load(open(os.path.join(HERE, "prices.json")))


def price_of(model: str):
  key = model.split("/", 1)[-1]
  p = PRICES.get(key)
  return p if p and p.get("input") is not None else None


def cost(tokens: dict | None, price: dict | None):
  if not tokens or not price:
    return None
  inp = tokens.get("input", 0) or 0
  cached = tokens.get("cache", 0) or 0
  out = tokens.get("output", 0) or 0
  return ((inp - cached) * price["input"] + cached * price["cache_read"] + out * price["output"]) / 1e6


def load(run_dir: str):
  r = json.load(open(os.path.join(run_dir, "results.json")))
  price = price_of(r.get("model", ""))
  rows = []
  for t in r["tasks"]:
    rows.append({
        "id": t["id"],
        "score": t.get("score", 0.0),
        "status": t.get("status", ""),
        "min": None if t.get("seconds") is None else round(t["seconds"] / 60, 1),
        "tokens": t.get("tokens"),
        "cost": cost(t.get("tokens"), price),
    })
  return r, rows


def main(argv):
  md = "--md" in argv
  runs = [a for a in argv if a != "--md"]
  for run in runs:
    r, rows = load(run)
    costs = [x["cost"] for x in rows if x["cost"] is not None]
    name = f"{r.get('submission')} / {r.get('model')} / judge {r.get('judge_model')} / {r.get('date')}"
    print(f"\n## {os.path.basename(run.rstrip('/'))}: {name}")
    print(f"mean score {r.get('score'):.4f} over {len(rows)} tasks; complete={r.get('complete')}; "
          f"cost/task ${sum(costs) / len(costs):.2f} (n={len(costs)})" if costs else f"mean score {r.get('score'):.4f}; no cost data")
    if md:
      print("| task | score | status | min | in | cache | out | $ |")
      print("|---|--:|---|--:|--:|--:|--:|--:|")
    for x in sorted(rows, key=lambda x: x["id"]):
      tk = x["tokens"] or {}
      c = "" if x["cost"] is None else f"{x['cost']:.2f}"
      if md:
        print(f"| {x['id']} | {x['score']:.3f} | {x['status']} | {x['min'] or ''} | {tk.get('input', '')} | "
              f"{tk.get('cache', '')} | {tk.get('output', '')} | {c} |")
      else:
        print(f"{x['id']:38s} {x['score']:.3f}  {x['status'][:28]:28s} {str(x['min'] or ''):>6} min  "
              f"in={tk.get('input', '')} cache={tk.get('cache', '')} out={tk.get('output', '')} ${c}")


if __name__ == "__main__":
  main(sys.argv[1:])
