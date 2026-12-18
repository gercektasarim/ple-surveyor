# Changelog

Every change that alters behaviour is measured before it becomes a default (analysis/gate.py). Defaults in
`submission.yaml` change only with a decision recorded in analysis/benchmark_history.md (a gate ACCEPT, or
an explicit user decision stating the gate result).

## After run e13 (18 Dec 2026)

- `check` reads the numbered requirement tables of the input documents (first column a run of ids such as `E-01`,
  under a header that speaks of requirements) and compares a delivered requirement register with them: an id the
  register does not name is an error, with the advice to file one row per id with the id in the first column.
  The survey lists such a table as `REQUIREMENT IDS`. Reason: in run e13 the device-takeoff register met 7 of 23
  clauses and named none of them, so the grader counted all as uncited and the task scored 0; the same files with
  only the ids added to the register score 0.122.

## After run e10 (16 Dec 2026)

Run e10 (six zero-score tasks, 4M tokens each) still scored 0 but moved four tasks one gate further. Fixes:

- `step_schema_check` with an embedded table of argument counts and attribute names for IFC4, IFC2X3 and IFC4X3
  (`IFC_ARITY_B85`): where no IFC library exists, a hand-written IFC file is checked for unknown entity types, wrong
  argument counts, empty required attributes, malformed numbers (`4.0.`), zero or flat extrusions, and values of
  another kind than the task's example IFC uses at that attribute.
- `ifcrecipe`: name elements with the task's own words; never build placements by hand. Hint for `PlacementRelTo`.
- The 4M cap of the test runs is not a product limit (the kit limits time only, `TOKEN_BUDGET=0` by default); the
  next test runs use 8M per task.

## Checks learned from corrected deliverables (15 Dec 2026)

Six zero-score tasks were worked by hand (a stronger model fixed the small model's deliverable and had the official
grader score it; grader source was never read). Each cause became a generic check in `ple_tools.py`:

- `against_example_ifc`: a delivered IFC is compared, as text, with an IFC file the task ships: argument count per
  entity type, GlobalId form, unit assignment on the project, properties of same-named property sets. The survey
  lists such a file as `EXAMPLE`.
- `against_column_schema`: a CSV is compared with a shipped `<name>.schema.json` (`columns` list; `A | B | C` notes
  give a column's vocabulary). The survey lists the schema's columns.
- `doc_json_shapes` / `shape_errors`: a JSON deliverable is compared with a fenced JSON example that an input
  document gives right after naming the file (keys, placeholder keys, `A|B|C` values, numbers). Listed as `SHAPE`.
- `against_instruction_keys`: keys listed in a table of the task text (first column of code-quoted keys) must
  appear in the deliverables; a table found only in part is an error.
- `ifcrecipe` gained `bar()`, a horizontal run extruded along its local Z with a turned placement; the fallback
  where rules now include the extrusion direction and depth of `IfcExtrudedAreaSolid`.
- `self_clash`: model extent and overlapping element pairs from world bounding boxes; an overlap is an error (the counts matched the
  official clash count on three models: 13 366, 26, 0); when most pairs overlap it is reported as a unit or
  placement fault.

## Scan of every failing task (14 Dec 2026)
- Scan: grader output of our own runs for all 17 tasks (f1, f3, e4-e8a). Three causes that a file check can catch:
  1. Templates not followed (7 tasks ship templates). seismic: `design_record.json` without the template's keys, the
     grader could not read it (twice); eor and foundation: "header row not found". The check compared workbooks only.
  2. A container with no IFC library (site model): the worker wrote the STEP text by hand with quoted enumerations,
     quoted typed values and references to undefined instances; a parser stops at the first such line and drops the
     rest, so the grader found no IfcBuilding. Our text scan reported "no building elements" instead, which was wrong
     (the model is made of buildings) and sent the worker in circles for three gate rounds.
  3. Unit mismatch (data-hall e7): no length unit assigned, solid sizes in millimetres read as metres, placements in
     metres: solids 1000 times too long, 54 216 clashes.
- File check: a delivered .json, .dxf or .csv is compared with the shipped template of the same name (key paths,
  layer names, header columns); the survey lists every template with its keys, layers or sheets (TEMPLATE lines).
- IFC without a library: STEP syntax check (quoted enumerations, quoted typed values, undefined references,
  unbalanced parentheses, missing end line; mixed-case names as a warning). A model with IfcBuilding and no
  elements is no longer an error, with or without the library.
- IFC with the library: unit-mismatch error when the largest solid is over 1 km and 20 times the span of the
  placements (or the reverse); warning when no length unit is assigned.
- Register gate: the floor is capped at 20 rows and the note says not to copy the requirement list (run e6, mv: a
  237-row copy of the list, hard recall 0, design score down).
- Not addressed (design quality, not format): hard rule families failing in frame, mv, wind, roof, lv, cooling,
  division-26; routing clashes in data-hall.

## IFC where rules and schema notes (13 Dec 2026, not a default)
- Finding (run e6, data-hall): the early file check cut the schema violations of the delivered model from 518 to 39,
  but the 39 left were EXPRESS where rules (a proxy element without Name), which the file check did not run
  (`express_rules=False`), so the worker never saw them. All 225 elements had no geometry: the worker tried IFC
  entities one at a time (about 25 failed calls on wrong entity and attribute names) and gave up.
- File check: IFC validation now runs the where rules too. Where the rule executor cannot run in the container
  (it needs pytest), two common rules are checked directly (proxy without Name; USERDEFINED without ObjectType) and
  a warning says so. The "no geometric Representation" error points to the recipe. This changes every profile with
  `gate` or `early`.
- Tool commands: `ifcattrs <Entity>...` (attributes in positional order, near names for a wrong one) and `ifcrecipe`
  (a tested ifcopenshell 0.8 script: project, units, context, storey, a box with extruded solid, placement and
  property set, validation with where rules). Library knowledge only, nothing from a task.
- New switch `ifc` (off by default, needs `guard`): after a script fails on an IFC name the attribute list of that
  entity is added to the tool result. Profile K2gg = K2gb + `ifc`. Scores not measured yet.

## conformance script (12 Dec 2026, not a default)
- Finding (grader output of runs e1-e5, frame task): no item passes every hard rule family; the failures are design
  rules the harness verifier did not test (an activity earlier than its minimum age, an item not in the input
  catalogue, peak concurrent use above stock, a declared capacity below the demand, a size that is not a combination
  of catalogue units). The verifier judged the same deliverables 11 of 12 criteria PASS.
- New switch `conform` (off by default): an independent checker writes one test script for the delivered files, the
  harness runs it, the worker repairs the failures, the harness runs the same script again; rollback when the file
  checks get worse or failures rise. Profile K2gf = K2gb + `conform` - `improve` (they compete for the same budget).
- Scores not measured yet.

## early file check (12 Dec 2026, not a default)
- Finding (run e4, data-hall): the delivered script wrote an IFC model with 260 schema violations; the worker saw the
  first schema report at step 357 of 369, in the gate, and the budget ended after two repair rounds.
- New switch `early` (off by default, needs `guard`): after a script run that changed a deliverable the file checks
  run at once and new errors are added to the tool result (at most 6 notes); `check_files` is offered with `early` too.
- IFC report: for a missing mandatory attribute the report lists every mandatory attribute of that entity with its
  type, read from the schema.
- Register (run e4, mv: 1 register row filed, about 40 expected): the task describes its register by content
  ("Register - the requirements you applied: document, clause, ...") and the `register` switch did not recognise it,
  so no register note and no review were sent. Now recognised by the word followed by its requirement and
  clause/document columns. The review compares the register with requirements.csv (the list from `reqs`) and names
  the listed requirements that have no row. With `gate`, a missing register, or one under 8 rows or under 25% of
  the list, is sent back as unfinished. This changes `register` in every profile that has it.
- Profile K2gb = K2ga + `early`. Scores not measured yet.

## context selection, second version (11 Dec 2026, not a default)
- Finding (run m1 and an offline replay on four dev workspaces): 35-64% of the context pack was the workspace copy
  of the task text, which the worker already holds; the worker never called `search_docs`.
- `gate` as a repair loop (run e3: the gate found the errors, the worker did not repair them in two rounds): numbered
  errors worked one at a time, re-check after each round, up to 4 rounds, stop when nothing changes, `check_files`
  tool for the worker. Checks: stale archive members, IFC violations with an example entity and fix, empty hidden
  files ignored, a bare member name no longer checked as a path of its own.
- New switches `gate`, `recheck`, `improve` (all off by default), profile K2ga = K2gc + `reqs,gate,verify,checks,recheck,snapshot,improve`.
  From the grader output of run e1 (three tasks, gemma, 4M): one task delivered its provisional draft (placeholder
  rows, seven empty template sheets, a six-word report), one an IFC model with 579 schema violations, one failed
  seven hard constraint families by one systematic error each and filed 14 of 60 register rows.
- File checks: workbook compared with the input template (missing sheets, lost columns, sheets with no data rows),
  `provisional` and stub cells count as placeholders, a text deliverable under 30 words is an error.
- Fix: the index gives each file at most 40 s (PDF page loop stops at the limit); before, one large PDF used the
  whole time limit and the task ran without index, context pack and document map.
- New switches `pack2` and `docmap` (both off by default), profile K2gc = K2gd + `pack2` + `docmap`. Offline, same
  specification, old vs new pack: task text 35-64% -> 0%, documents in the pack 7-11 -> 9-17, 14-17 new passages.
- Fix (all profiles): a first-page line that names the document being replaced ("Superseded decision number: X")
  no longer marks the document itself as superseded.
- Scores not measured yet.

## forced first version (11 Dec 2026, not a default)
- New switch `draft` (off by default): after the second `guard` checkpoint with a deliverable still missing, tool
  results are shortened until every deliverable exists. Reason: on gemini-3.8-flash (run m1) two of six tasks used
  the whole budget reading, received all three checkpoints and wrote nothing.
- Profile K2gd = K2gp + `autopack` + `draft`; first measured at TOKEN_BUDGET 4M with COMPACT_AT_TOKENS 40000
  (a larger budget alone raised the prompt size per call, not the number of calls: 33-49 calls at 2M).

## default profile K2gp (3 Dec 2026)
- `PHASES` default (submission.yaml and serve.py) is now K2gp: `survey,index,spec,validate,pack,route,steps,plan,work,
  guard,register,autopath`. User decision on INCONCLUSIVE gate results; see analysis/benchmark_history.md.
- g8: K2gp 0.049 and K2gz 0.057 vs g7 K2g 0.058, both INCONCLUSIVE; `autopack` never fired and stays off.

## pathless writes and unbuilt archives (1 Dec 2026)
From g7 traces (gemma-4-31b): every failed worker `write_file` (22 in three runs) was a build script sent without a
path, usually sent again in full right after; K2n frame ended with no files at all.
- New switch `autopath`: a pathless text goes to the one missing deliverable of its kind, or a script becomes a build
  script in the task folder.
- New switch `autopack`: a missing zip deliverable is packed by the harness from the files written in its folder.
- `computed` (K2n) was REJECTED by the gate against g7 K2 (frame 0.180 -> 0); it stays off.
- Not yet measured.

## register review, computed numbers (29 Nov 2026)
Ideas taken from public competition notebooks; their reported gains are not verified here.
- New switch `register` (profile K2g): build note plus a deterministic review of the delivered register.
- New switch `computed` (profile K2n): numbers in deliverables come from scripts.
- Fix: a `verify` round with an empty verifier reply (without `steps`) was counted as PASS.
- Not yet measured.

## lost writes, header-only tables, script error loops (29 Nov 2026)
From g6 traces (gemma-4-31b): 27 of 83 worker `write_file` calls never reached a file, a K2r run delivered header-only
CSVs that `guard` counted as delivered, and data-hall runs failed 25 of 26 Python executions.
- `write_file` without `path` keeps the text in a scratch file and says how to move it; common other names for `path`
  are accepted; every failed tool call is now logged (the cause of the lost writes was not in the logs).
- `guard`: a CSV/TSV deliverable with only a header row counts as missing and is pointed out after the script run.
- `guard`: two Python errors in a row redirect the worker to a small edit and a signature check.
- Not yet measured.

## pack fix and requirement register (28 Nov 2026)

- Fix: the container helper cut every output to 20,000 characters, including the JSON the harness parses. `pack` got
  no passages whenever its search results were longer (4 of 6 measured runs: 0 passages), and a long `checks` report
  could not be parsed. JSON output now keeps up to 95,000 characters, searches run in batches of 6 queries, and a batch
  that still cannot be parsed is split instead of dropped. Ablations of K1-K4 before this date ran without a pack.
- New switch `reqs` (profile K2r): requirements are extracted from the governing documents into a checked register.

## checks: run generator scripts (27 Nov 2026)
From ablation g4 (K3 and K4p, gemma-4-31b): data-hall-mep-routing delivered a `solution.py` that compiles and
imports, so `checks` passed it, but the grader runs it and it crashed (`IfcRectangleProfileDef` has no `Xdim`).
- `ple_tools.py check` runs a Python deliverable that has a `__main__` block reading `sys.argv` once, as
  `python script <out>` in a scratch folder (240 s), reports a crash with its last line and the script line, and
  checks the files it writes (for example the IFC schema). The deliverable's own folder is not touched.
  `PLE_RUN_PY=0` turns it off. On the real g4 script it reports the `Xdim` error.
- Fixed: the import check doubled a relative path.
- Tests: 2 tool tests; 80 in total.

## checks: IFC schema validation (25 Nov 2026)
From ablation g2 (K0g, gemma-4-31b): data-hall-mep-routing delivered a real `solution.py`, graded ERR_VALIDATE with
1096 schema violations. Reproduced locally (ifcopenshell 0.8.4): 793 IfcRoot entities without GlobalId (bare
`create_entity`) and 303 empty `IfcPropertySet.HasProperties`.
- `ple_tools.py check` runs `ifcopenshell.validate` on IFC deliverables and reports violations grouped by attribute,
  with the fix for GlobalId and empty property sets; without ifcopenshell, a text scan counts IfcRoot entities with
  `$` as GlobalId (placements excluded).
- The IFC method note asks for ifcopenshell.api (GlobalId, filled property sets) and a validate run before finishing.
- Tests: 1 tool test; 78 in total.

## guard: stubs, premature answers, relative paths (25 Nov 2026)
From the K0 logs on gemma-4-31b (ablation g1): data-hall-mep-routing ended at 6% of its budget with the model's
script pasted into its final answer and the shipped stub `output/solution.py` untouched (grader: stub never
replaced); mv-conveyance-study ended at 76% claiming a `submission.zip` that was not on disk. In K0g (guard on) the
cause showed: bash starts in `/filesystem`, the task folder is one level down, and the model's relative `output/`
went to `/filesystem/output/` (mv-conveyance `submission.zip`, lv-cable `wire_schedule.csv`); guard reported the
target missing three times and the model never found out why.
- `guard` fingerprints the deliverable files present before the worker starts (cksum); a file still identical to its
  start counts as missing, for the checkpoints and for the final "Not delivered" note.
- `guard` sends a final answer back once (`GUARD_STOP`, default 1) while a deliverable is missing; metric `guard_stop`.
- `ple_tools.py deliverables` also reads relative paths (`output/x.py`) and resolves them against the working
  directory, skipping paths the text calls optional; before, three dev tasks had no detectable deliverable path.
- `guard` looks for files with a missing deliverable's name written during the run elsewhere under the working
  directory (`find -newer` a mark touched at the worker's start) and names them in each checkpoint and push-back; at
  the end, a single candidate is copied to the required path (metric `guard_moved`).
- Tests: 6 ON/OFF simulation tests (`quitter`, `stub`, `misplacer` workers) and 1 tool test; 77 in total.
- Not yet measured: the running ablation g1 is pinned to 7e2de6f and does not include this change.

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
