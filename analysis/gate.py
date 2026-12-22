#!/usr/bin/env python3
"""P7 regression gate: may a candidate harness change replace the baseline?

  python3 analysis/gate.py <baseline-run> <candidate-run> [--min-gain 0.03] [--max-regress 0.10]
                           [--max-token-increase 0.15] [--record "what changed"]

PROPOSE -> ISOLATE -> TEST -> BENCHMARK -> COMPARE -> APPROVE -> DEPLOY: this is COMPARE. It looks only at tasks
measured validly in both runs (infra and provider failures excluded) and returns

  ACCEPT        mean gain >= min-gain, no task drops by more than max-regress, input tokens up by at most
                max-token-increase; or the same score (|gain| < min-gain, no regression) with >= 20% fewer tokens
  REJECT        a task regressed beyond max-regress, or the mean fell by more than min-gain, or tokens grew beyond
                the limit without the required gain
  INCONCLUSIVE  fewer than 3 shared valid tasks, or the difference is within noise (|gain| < min-gain) at equal cost

Exit code 0 only for ACCEPT. With --record the decision is appended to analysis/benchmark_history.md.
APPROVE (a person reads the result) and DEPLOY (commit the change as the default) stay manual.
"""

import datetime
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import classify  # noqa: E402


def valid(run):
  r, rows = classify.classify(run)
  return r, {x["id"]: x for x in rows if x["symptom"] not in ("infra", "provider")}


def main(argv):
  if len(argv) < 2:
    print(__doc__)
    return 2
  opt = lambda f, d: float(argv[argv.index(f) + 1]) if f in argv else d
  min_gain, max_reg, max_tok = opt("--min-gain", 0.03), opt("--max-regress", 0.10), opt("--max-token-increase", 0.15)
  rb, base = valid(argv[0])
  rc, cand = valid(argv[1])
  shared = sorted(set(base) & set(cand))
  lines = [f"baseline {os.path.basename(argv[0].rstrip('/'))} ({rb.get('submission')}), candidate"
           f" {os.path.basename(argv[1].rstrip('/'))} ({rc.get('submission')}); {len(shared)} shared valid tasks",
           "| task | baseline | candidate | delta | input tokens b -> c |", "|---|--:|--:|--:|---|"]
  if len(shared) < 3:
    decision, why = "INCONCLUSIVE", "fewer than 3 shared valid tasks"
  else:
    for t in shared:
      b, c = base[t], cand[t]
      lines.append(f"| {t} | {b['score']:.3f} | {c['score']:.3f} | {c['score'] - b['score']:+.3f} |"
                   f" {b['in'] or 0:,} -> {c['in'] or 0:,} |")
    mb = sum(base[t]["score"] for t in shared) / len(shared)
    mc = sum(cand[t]["score"] for t in shared) / len(shared)
    gain = mc - mb
    worst = min(cand[t]["score"] - base[t]["score"] for t in shared)
    tb = sum(base[t]["in"] or 0 for t in shared)
    tc = sum(cand[t]["in"] or 0 for t in shared)
    tok = (tc - tb) / tb if tb else 0.0
    lines.append(f"mean {mb:.3f} -> {mc:.3f} ({gain:+.3f}); worst task delta {worst:+.3f}; input tokens {tok:+.0%}")
    if worst < -max_reg:
      decision, why = "REJECT", f"a task regressed by {worst:+.3f} (limit {-max_reg:+.2f})"
    elif gain <= -min_gain:
      decision, why = "REJECT", f"mean score fell by {gain:+.3f}"
    elif gain >= min_gain and tok <= max_tok:
      decision, why = "ACCEPT", f"gain {gain:+.3f} at {tok:+.0%} tokens"
    elif gain >= min_gain:
      decision, why = "REJECT", f"gain {gain:+.3f} costs {tok:+.0%} tokens (limit {max_tok:+.0%})"
    elif tok <= -0.20:
      decision, why = "ACCEPT", f"same score within {min_gain} at {tok:+.0%} tokens"
    else:
      decision, why = "INCONCLUSIVE", f"gain {gain:+.3f} is within noise ({min_gain}) at {tok:+.0%} tokens"
  lines.append(f"**{decision}**: {why}")
  print("\n".join(lines))
  if "--record" in argv:
    note = argv[argv.index("--record") + 1]
    with open(os.path.join(HERE, "benchmark_history.md"), "a") as fh:
      fh.write(f"\n## {datetime.date.today()} {note}\n\n" + "\n".join(lines) + "\n")
  return 0 if decision == "ACCEPT" else 1


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
