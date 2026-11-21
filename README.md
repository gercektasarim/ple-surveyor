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

### `ple_tools.py`

Uploaded into the task container at `/tmp/.ple/` and called through `bash`. Prefers the libraries already in
the container (openpyxl, python-docx, pypdf/pdfplumber, ezdxf, ifcopenshell) and falls back to standard-library
parsers (OOXML zips, DXF group codes, IFC STEP lines, `pdftotext`), so `inspect` never fails with an
ImportError. Commands: `tree`, `inspect`, `xlsx [--formulas]`, `docx`, `pdf [--pages a-b]`, `dxf`, `ifc`,
`zip`, `pylibs`, `deliverables`.

## Files

| File | Purpose |
|---|---|
| `serve.py` | Orchestration (`solve`), `Workspace` (MCP, helper upload, survey, audit), `Agent` (tool loop per role) |
| `ple_tools.py` | Container-side inspection helpers |
| `taskbridge.py` | The kit's serve-protocol implementation (unchanged) |
| `submission.yaml` | Model declaration, build and serve commands, phase settings |
| `requirements.txt` | Pinned `openai`, `websockets`, `pillow` (image downscaling for `view_image`) |

## Settings (`env:` in `submission.yaml`)

| Variable | Default | Meaning |
|---|---|---|
| `PHASES` | `survey,plan,work,verify,audit` | Which phases run |
| `REASONING_EFFORT` | model's highest | `low`/`medium`/`high`/`max` |
| `MAX_OUTPUT_TOKENS` | `32000` | Output cap per call |
| `COMPACT_AT_TOKENS` | `150000` | Prompt size that triggers compaction |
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
