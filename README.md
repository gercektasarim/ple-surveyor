# ple-surveyor

An open-source agent harness for the [Physical-Engineering's Last Exam](https://github.com/google-research/ple)
competition. It drives one OpenAI-compatible model (any `google-cloud/<id>` model) through a long-horizon
engineering task in the task container and is built on the kit's `custom-openai` sample (streaming, MCP tools,
context compaction, deadline-aware retries). Apache-2.0.

## What it adds, and why

The PLE paper's failure analysis is the design brief: with the best model, deliverables satisfy ~91% of
constraints but only ~41% of items pass **every hard constraint**, so most of the objective credit is lost; a
quarter of zero-score runs end with **no gradeable deliverable** at all; and harness choice moves a model by
0.7–12 points. The harness therefore spends its extra calls on the two things graders punish hardest: missing
or malformed deliverables, and unverified hard constraints.

| Phase (`PHASES`) | What happens | Model calls |
|---|---|---|
| `survey` | Before the first call, `ple_tools.py` runs in the task container: file tree with sizes, importable engineering libraries, and the deliverable paths named in the task (and whether they exist). The result is appended to the task text. | 0 |
| `plan` | A planner with read-only tools writes a *deliverable contract*: each file's exact path, format, template rules, governing inputs and revisions, hard constraints with clauses, method with units, and how to check it. | a few |
| `work` | The worker produces the deliverables with `bash`, `read_file`, `write_file`, `edit_file`, `inspect` (xlsx/docx/pdf/dxf/ifc/zip/pptx rendered to text), `view_image` (PNG drawing sheets, for vision models) and the task's MCP application tools. | most |
| `verify` | A verifier with a fresh context and read-only tools re-opens every deliverable, recomputes key numbers, checks template structure, placeholders, units and each hard constraint, and returns `PASS` or an ordered gap list that goes back to the worker (up to `MAX_FIX_ROUNDS`). | a few per round |
| `audit` | A deterministic last check: every deliverable path named in the task exists, archives/office files open, no empty outputs. One nudge to the worker if something is missing. | 0–1 |

Every phase is a switch, so each one can be ablated on the dev set (`PHASES=work` is the plain tool loop).

### Context-driven phases (all off unless named in `PHASES`)

Each one is measured on its own before it becomes a default (`scripts/profiles.json` K0 to K5 add them in order).
All decisions come from the task text, the workspace and the model's own outputs; nothing depends on a task's
identity. Pure decision logic lives in `engine.py` (unit-tested without a model).

| Switch | Module | What happens | Model calls |
|---|---|---|---|
| `index` | context manager | `ple_tools.py index` builds a BM25 passage index of every workspace document (PDF, Word, Excel, DXF, IFC, text, mail) with revision, status and date per file; identical files are one document. Adds the `search_docs` tool to every role. | 0 |
| `spec` | task analyzer | One tool-free call turns the task and survey into a JSON specification: deliverables (path, format, required content, template), constraints (hard or not, value, source), acceptance criteria, open points, search terms, risk/complexity/ambiguity. Survey paths the model missed are merged back. | 1 |
| `validate` | context validator | Deterministic report: revision families and their latest member, documents marked superseded/void/draft, files the task names that are absent, possible value conflicts for the hard constraints. The worker keeps an assumption register. | 0 |
| `pack` | context allocation | Queries from the specification retrieve passages; each gets `score = rel*Wr + conf*Wc + fresh*Wf + imp*Wi - noise*Wn` (`CONTEXT_WEIGHTS`), near-duplicates are dropped, the best fit `PACK_TOKENS` and are placed best-first, second-best-last. | 0 |
| `pack2` | context allocation, second version | Needs `pack`. Retrieval leaves out the workspace copy of the task text (a document whose text is at least 60% contained in the instruction) and documents not in force (status superseded/void/withdrawn/obsolete, or an older revision of a family); each deliverable and each member file it must contain gets its own query (up to 48 queries); clause and document codes cited in the chosen passages ("see clause 7.2", "per EDS-26") are searched once more; one document fills at most `PACK_DOC_SHARE` (35%) of the pack. | 0 |
| `docmap` | document map | Needs `index`. One line per indexed document, documents in force first: type, size, revision, status, section headings, sheet names, or row count and column names of a table; flags the task-text copy, documents not in force and older versions. The first `DOCMAP_CHARS` go into the prompt, the whole map is a file in the container. | 0 |
| `gate` | delivery gate | After the worker says it is done, `ple_tools.py check` opens every deliverable (and zip member). The errors go back to the worker as a numbered list to work through one at a time, and the check runs again after each round (up to `GATE_ROUNDS`, 4; it stops when two rounds change nothing, and says so when the worker's edits did not reach the checked paths). The worker also gets a `check_files` tool to run the same checks itself. Errors: placeholder or provisional content, a report of a few words, sheets of the input template that are missing, have lost columns or have no data rows, files invalid in their format (IFC schema, JSON, Excel errors), a generator script that fails, an archive holding older copies of files changed after it was written. IFC schema errors come with an example entity and the fix. | 0 |
| `early` | early file check | Needs `guard`. After a script run that changed a deliverable, the same file checks run at once and new errors are added to the tool result (at most `EARLY_NOTES`, 6), so a format error such as an invalid IFC model is seen while the worker still has budget to repair it. Also offers `check_files`. | 0 |
| `ifc` | IFC schema notes | Needs `guard`. When a script fails on an IFC entity or attribute name (unknown entity, unknown or missing attribute, wrong value type), the tool result gets that entity's attributes in positional order as the installed schema has them, near names for an unknown entity, and a pointer to `ple_tools.py ifcrecipe`, a tested script with spatial structure, solid geometry and placement (at most `IFC_HINTS`, 8). No model call. | 0 |
| `conform` | conformance script | After the gate an independent checker (own context, cannot change deliverables) writes one Python script that tests the delivered files against the requirement list and the documents, item by item: limits, identifiers that must exist in the input tables, time rules, peak use against stock, sizes built from catalogue units, agreement between files. The harness runs the script, sends the failures grouped by rule to the worker, and runs the same script again (up to `CONFORM_ROUNDS`, 2). A repair that breaks the file checks or raises the failure count is rolled back. | 0 |
| `recheck` | recompute duties | Needs `verify`. The verifier is told to recompute every declared number from the inputs, to test every hard constraint on every item against the limit in the governing document, to look for unit errors, and to compare a requested register with the documents (the `reqs` register is attached when present). | 0 |
| `improve` | objective pass | When the file checks are clean and at least a fifth of the token budget is left, one worker round on the task's objective: re-check hard constraints, test better choices with code, keep only compliant gains. The deliverables are restored if the file checks get worse. | 0 |
| `reqs` | requirement register | Needs `index`. One tool-free call per part of the governing prose documents (superseded and older versions left out, most requirement wording first) lists document, clause, requirement, value, unit and what it binds. Rows whose clause number or value does not occur in the text read are dropped or blanked. The worker gets the rows as a design checklist and as the basis of any register the task asks for. At most `REQS_SHARE` of the token budget. Runs without reasoning effort and with replies of at most 8,000 tokens (`ROLE_SETTINGS` `reqs:...` overrides). | 1 per part |
| `route` | strategy engine | Light / standard / deep path from the specification and workspace size (`ROUTE` to force one): how many verify rounds, whether to plan and to run assurance; method notes per deliverable format. | 0 |
| `steps` | planning engine | The planner also returns a JSON step list (id, objective, context, dependencies, expected result, risk, verification); the worker marks progress with `plan_status`. | 0 |
| `checks` | verification engine | `ple_tools.py check`: every deliverable (and zip member) opens; placeholders; Excel error cells, text in numeric columns, formulas without cached values; IFC products without geometry; Python syntax and import; a generator script (a `__main__` block reading `sys.argv`) is run once as a grader would, `python script <out>` in a scratch folder, and the files it writes are checked too; byte-identical template copies. The verifier then judges each criterion PASS/PARTIAL/FAIL/INCONCLUSIVE with evidence; a PASS without evidence becomes INCONCLUSIVE. | 0 (+ verifier) |
| `snapshot` | controlled executor | Deliverables are copied aside before each fix round and restored if the round raised the check errors or removed a deliverable. | 0 |
| `assure` | engineering assurance | Three independent questions (feasibility, human factors, fitness for purpose) at the design gate (plan revised once on a critical failure) and the final gate (one corrective round when REJECTED). The decision is computed, never averaged: a critical FAIL rejects, missing evidence is never approval. | 1-2 + a few |
| `guard` | controlled executor | At 35/60/85% of the worker's step (tokens or clock), checks deterministically that the deliverable paths named in the task exist, are not empty, are not a CSV/TSV with only a header row, and differ from the file present at the start (a starter stub left in place counts as missing); if not, tells the worker to stop exploring and write them. A final answer given while a deliverable is missing is sent back `GUARD_STOP` times (content pasted into a reply is not a file). A file with a deliverable's name written during the run in another folder (a relative path resolved against the wrong directory) is pointed out at each checkpoint, and copied to the required path at the end when it is the only candidate. After a bash call that ran Python, a table left with only a header is pointed out at once, and two script runs in a row ending in a Python error redirect the worker to a small edit and a signature check instead of a rewrite. Deliverable paths come from the task text, absolute or relative to the working directory (paths the text calls optional are skipped). Aimed at the dominant P0 failure: nothing delivered. | 0 |
| `register` | register review | When the task asks for a requirement register: says how to build one, and after each change of the register on disk checks it against the indexed documents (document exists and is in force, clause and value appear in it, one requirement per row) and lists documents with requirement wording that no row cites. At most 3 reviews. Needs `index`. | 0 |
| `computed` | numbers from code | One rule in the worker's instructions: every number in a deliverable comes from code it ran, with row counts printed and the written file opened. | 0 |
| `autopath` | pathless writes | Text sent to `write_file` without a path goes to the one missing deliverable of its kind (script, table, text); a script with no such deliverable is saved as `build_worker_<n>.py` in the task folder and the worker is told to run it. | 0 |
| `draft` | forced first version | Needs `guard`. From the second checkpoint that still finds a deliverable missing, every tool result is shortened to `DRAFT_CLIP` characters (1,500) with a note naming the missing files, until all of them exist; then full output returns. Aimed at workers that keep reading after the checkpoints. | 0 |
| `autopack` | archive packing | From 85% of the worker's step (`AUTOPACK_AT`) and at the end, a missing `.zip` deliverable is packed from the files written in its folder during the run; a harness-packed zip nobody rebuilt is packed again at the end. | 0 |
| `prescore` | pre-delivery estimate | After the audit, a read-only estimator opens the deliverables and scores them with the competition's own formula (per item `0.4 p + 0.6 G O'`; mean over items). It never sees a grader; a constraint counts as met only with evidence from the files. Below `PRESCORE_TARGET` the worker gets one round with the points to recover, largest first (open hard constraints first, since one caps an item at 0.4); a second estimate follows, and with `snapshot` a round that lowered the estimate is rolled back. `analysis/ledger.py calibration` compares estimates with real grades. | 1-2 estimates + 1 fix round |
| `research` | multi-agent | The worker can call `ask_researcher`: a read-only assistant answers one question from the files in its own context, capped by `RESEARCH_TOKENS` and `RESEARCH_CALLS`, so the worker's context stays small. | a few per question |

Every phase logs a `metric {...}` line; `analysis/classify.py` reads them.

### `ple_tools.py`

Uploaded into the task container at `/tmp/.ple/` and called through `bash`. Prefers the libraries already in
the container (openpyxl, python-docx, pypdf/pdfplumber, ezdxf, ifcopenshell) and falls back to standard-library
parsers (OOXML zips, DXF group codes, IFC STEP lines, `pdftotext`), so `inspect` never fails with an
ImportError. Commands: `tree`, `inspect`, `xlsx [--formulas]`, `docx`, `pdf [--pages a-b]`, `dxf`, `ifc`,
`zip`, `pylibs`, `deliverables`, `index`, `search`, `context`, `check`, `snapshot`.

## Files

| File | Purpose |
|---|---|
| `serve.py` | Orchestration (`solve`), `Workspace` (MCP, helper upload, survey, index, checks, snapshots, audit), `Agent` (tool loop per role) |
| `engine.py` | Pure decision logic: specification, context scoring and selection, routing, plans, verdicts, assurance |
| `ple_tools.py` | Container-side inspection helpers |
| `taskbridge.py` | The kit's serve-protocol implementation (unchanged) |
| `submission.yaml` | Model declaration, build and serve commands, phase settings |
| `requirements.txt` | Pinned `openai`, `websockets`, `pillow` (image downscaling for `view_image`) |

## Settings (`env:` in `submission.yaml`)

The submitted `submission.yaml` sets profile K2gg (every switch that the final dev runs used), `TOKEN_BUDGET` 4000000,
`MAX_OUTPUT_TOKENS` 16000 and `COMPACT_AT_TOKENS` 40000. The table gives the code defaults when a variable is not set.

| Variable | Default | Meaning |
|---|---|---|
| `PHASES` | `survey,index,spec,validate,pack,route,steps,plan,work,guard,register,autopath` (profile K2gp) | Which phases run |
| `REASONING_EFFORT` | model's highest | `low`/`medium`/`high`/`max` |
| `MAX_OUTPUT_TOKENS` | `32000` | Output cap per call |
| `COMPACT_AT_TOKENS` | `150000` | Prompt size that triggers compaction |
| `ROUTE` | `auto` | With `route`: `light`, `standard` or `deep` forces a path |
| `PACK_TOKENS` | `6000` | With `pack`: size of the context pack |
| `REQS_SHARE` / `REQS_MAX_CHARS` | `0.15` / `400000` | With `reqs`: most of the token budget, and most document text, the extraction may use (`REQS_PART_CHARS` 20000 per call, `REQS_SHOW_CHARS` 8000 shown in prompts) |
| `CONTEXT_WEIGHTS` | `rel=1,conf=0.4,fresh=0.4,imp=0.6,noise=0.6` | With `pack`: weights of the context score |
| `ROLE_SETTINGS` | (none) | Per role effort and output cap, e.g. `planner:effort=high;worker:effort=medium,output=16000` |
| `ASSURE_REPORT` | `log` | With `assure`: `final` also appends the assurance summary to the final answer |
| `RESEARCH_TOKENS`, `RESEARCH_CALLS` | `150000`, `12` | With `research`: caps per question |
| `INDEX_SECONDS` | `240` | With `index`: time limit for building the index |
| `GUARD_AT` | `0.35,0.6,0.85` | With `guard`: shares of the worker step at which deliverables are checked |
| `GUARD_STOP` | `1` | With `guard`: times a final answer is sent back while a deliverable is missing |
| `PLE_RUN_PY` | `1` | With `checks`: run generator scripts (`0`: only compile and import them) |
| `PRESCORE_TARGET` | `0.8` | With `prescore`: an estimated grade below this triggers the improvement round |
| `PRESCORE_RESCORE` | `1` | With `prescore`: `0` skips the second estimate (and so the rollback) |
| `TOKEN_BUDGET` | `0` (no cap) | Prompt + completion tokens one task may spend; split across phases like the clock, and it lowers the compaction threshold to budget/30 |
| `VISION` | `auto` | `off` never offers `view_image`; `auto` drops it when the endpoint refuses images |
| `MAX_FIX_ROUNDS` | `2` | Verify-and-fix rounds |
| `PLAN_SHARE` / `CHECK_SHARE` | `0.08` / `0.22` | Clock share for planning / reserved for verification |

## Running locally

```bash
uv run python -m kit check ../harness --env-file ../local.env     # from the google-research/ple clone
uv run python eval/run.py ../harness --env-file ../local.env       # dev set -> ../harness/artifacts/
```

The entry contains no API keys; the model URL and key arrive in `MODEL_BASE_URL` / `MODEL_API_KEY`.

## Tests

`tests/run.sh` runs 101 tests without Docker or a model: unit tests of `engine.py`, container-helper tests of
`ple_tools.py`, and ON/OFF tests of every switch on a simulated task (`tests/simkit.py`: a fake session runs commands
in a local folder, a scripted fake model answers each role, including bad answers such as placeholders, a harmful fix
round and a PASS without evidence). Each test belongs to a feature group; groups are switched in
`tests/features.json`, or per run with `--features a,b` / `--skip-features a,b` (or `PLE_TEST_FEATURES` /
`PLE_SKIP_FEATURES`). A test without a known group fails the run, so no feature ships without its switch.

## Files

`serve.py` (server, tool loop, `solve()`), `harness.py` (entry module mapping the parts; `python harness.py` = serve.py),
`engine.py` (pure decision logic), `ple_tools.py` (container helper), `taskbridge.py` (kit bridge), `LICENSE` (Apache-2.0).

## Measurement files

`analysis/` holds the run ledger (`ledger.jsonl`, one row per task run), the classifier, the regression gate, the
figure script and the decision history (`benchmark_history.md`, `root_causes.md`). `scripts/` holds the run
scripts and `profiles.json`, the named `PHASES` profiles. They expect the layout of the development machine (this
repository as `harness/` beside a clone of the kit) and an OpenAI-compatible endpoint of your own.
