# Changelog

Every change that alters behaviour is measured before it becomes a default (analysis/gate.py). Defaults in
`submission.yaml` change only with an ACCEPT decision recorded in analysis/benchmark_history.md.

## prescore (24 Nov 2026)
- New switch `prescore`: estimates the grade before delivery with the competition's scoring formula, from evidence in
  the files only (no grader access); below `PRESCORE_TARGET` one improvement round driven by the ranked point losses,
  then a second estimate; rollback with `snapshot` when the round lowered it. Metrics `prescore_1/2`, `prescore_fix`.
- engine: `PRESCORE_SYSTEM`, `parse_prescore`, `item_score`, `prescore_value`, `render_prescore`.
- Tests: 3 unit + 6 ON/OFF simulation tests (feature group `prescore`); 70 in total.

## Unreleased: deliverable guard
- `guard` switch (`GUARD_AT`): deliverable checkpoints in the worker step. P0 showed 10 of 22 valid task runs ending
  with no deliverable after spending the budget. Simulation: without guard nothing written; with guard written at
  the first checkpoint, 34% fewer tokens.
- 503 capacity errors get the patient 429 waits.
- `guard` also ends the answer with "Not delivered: ..." when deliverables are missing, so the answer never claims
  files that are not there.
- `checks` imports Python deliverables (top level only) and reports import failures (P0: solution.py ERR_EXEC).
- Checks, snapshots and guard read the output paths from the task text themselves; before, with neither `survey`
  nor `spec` on, they silently checked nothing.
- Budget stop counts the current prompt and the wrap-up call (a 60k budget was overshot by 23%).
- Planner gets at least 5 minutes on short clocks.
- Tests moved into `tests/` with per-feature switches (61 tests).

## 610b0c5: context-driven phases (P1-P8), all off by default
- `index`, `spec`, `validate`, `pack`, `route`, `steps`, `checks`, `snapshot`, `assure`, `research` switches;
  `engine.py` for their pure logic; `ROLE_SETTINGS` per-role effort and output caps.
- `ple_tools.py`: `index`, `search`, `context`, `check`, `snapshot`; paths relative to where it is uploaded.
- Default behaviour (`PHASES=survey,plan,work,verify,audit`) is unchanged apart from extra `metric` log lines.

## 2f5c0f7: token budget
- `TOKEN_BUDGET` per task, split across phases like the clock; budget-aware compaction; patient 429 retries.
- This commit is the P0 baseline (VM `~/ple/harness-p0`).
