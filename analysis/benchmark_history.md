# Benchmark history: default profile decisions

Each row records why `PHASES` in `harness/submission.yaml` changed. Measurements: 6 dev tasks, 1 run per task,
gemma-4-31b on EVREN, budget 1.1M tokens/task, judge glm-5.3, gate `analysis/gate.py` (gain >= 0.03, no task
below -0.10, tokens <= +15%).

| Date | Default | Evidence | Gate | Decided by |
|---|---|---|---|---|
| (kit) | `survey,plan,work,verify,audit` | starting configuration | - | - |
| 2026-12-03 | K2gp = `survey,index,spec,validate,pack,route,steps,plan,work,guard,register,autopath` | g7 K2g 0.058 vs g7 K2 0.045 (+0.012, worst -0.002, tokens -2%); g8 K2gp 0.049 vs g7 K2g (-0.009, worst -0.024, tokens -6%); `autopath` ended all failed worker `write_file` calls (g8 K2gp: 0; K2gz: 6) | INCONCLUSIVE both steps (no ACCEPT) | user, 3 Dec 2026 |

Notes on the 2026-12-03 change:
- Not a gate ACCEPT: differences are within run-to-run noise with one run per task. The choice rests on fewer tokens
  and on removing a known failure mode (pathless writes), not on a measured score gain.
- Rejected on the way: K2r (`reqs`, g6) and K2n (`computed`, g7; frame 0.180 -> 0). `autopack` (g8 K2gz) never fired
  in a run and stays off.
- Measured on gemma-4-31b, which is not on the kit's model list; the listed model (gemma-4-26b) is unmeasured.
- The measurements used `TOKEN_BUDGET=1100000`; `submission.yaml` sets no budget, so checkpoints follow the clock.

## 22 Dec 2026: submitted profile K2gg, 4M tokens per task, model google-cloud/gemma-4-26b

- K2gg = K2gp + pack2, docmap, reqs, autopack, draft, gate (repair loop on file checks), early, ifc, verify, checks,
  recheck, snapshot, improve. Final runs (gemma-4-31b, one run per task, 4M): e10 (six tasks, harness 04871d3),
  e13 (eleven tasks, 618d0d4), e14 (device takeoff, 3e91ed3). 14 graded tasks, mean 0.066, 4 at zero, 3.32M tokens
  per task; three tasks ungraded (local judge returned HTTP 503).
- Not a gate ACCEPT either: profile and budget changed together against K2gp at 1.1M (0.035 over 16 tasks), and each
  task has one run. The user decided to submit the configuration with the highest measured mean.
- Budget: on three tasks that used 96-98% of 4M, 8M scored 0.029 against 0.042 (e15) and one run took 3.6 h of the
  6 h limit. 4M stays.
- gemma-4-26b itself is unmeasured; every run used gemma-4-31b.
