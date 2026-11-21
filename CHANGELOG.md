# Changelog

Every change that alters behaviour is measured before it becomes a default (analysis/gate.py). Defaults in
`submission.yaml` change only with an ACCEPT decision recorded in analysis/benchmark_history.md.

## Unreleased: context-driven phases (P1-P8), all off by default
- `index`, `spec`, `validate`, `pack`, `route`, `steps`, `checks`, `snapshot`, `assure`, `research` switches;
  `engine.py` for their pure logic; `ROLE_SETTINGS` per-role effort and output caps.
- `ple_tools.py`: `index`, `search`, `context`, `check`, `snapshot`; paths relative to where it is uploaded.
- Default behaviour (`PHASES=survey,plan,work,verify,audit`) is unchanged apart from extra `metric` log lines.

## 2f5c0f7: token budget
- `TOKEN_BUDGET` per task, split across phases like the clock; budget-aware compaction; patient 429 retries.
- This commit is the P0 baseline (VM `~/ple/harness-p0`).
