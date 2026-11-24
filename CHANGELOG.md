# Changelog

Every change that alters behaviour is measured before it becomes a default (analysis/gate.py). Defaults in
`submission.yaml` change only with an ACCEPT decision recorded in analysis/benchmark_history.md.

## Unreleased: deliverable guard
- `guard` switch (`GUARD_AT`): deliverable checkpoints in the worker step. P0 showed 10 of 22 valid task runs ending
  with no deliverable after spending the budget. Simulation: without guard nothing written; with guard written at
  the first checkpoint, 34% fewer tokens.
- 503 capacity errors get the patient 429 waits.

## 610b0c5: context-driven phases (P1-P8), all off by default
- `index`, `spec`, `validate`, `pack`, `route`, `steps`, `checks`, `snapshot`, `assure`, `research` switches;
  `engine.py` for their pure logic; `ROLE_SETTINGS` per-role effort and output caps.
- `ple_tools.py`: `index`, `search`, `context`, `check`, `snapshot`; paths relative to where it is uploaded.
- Default behaviour (`PHASES=survey,plan,work,verify,audit`) is unchanged apart from extra `metric` log lines.

## 2f5c0f7: token budget
- `TOKEN_BUDGET` per task, split across phases like the clock; budget-aware compaction; patient 429 retries.
- This commit is the P0 baseline (VM `~/ple/harness-p0`).
