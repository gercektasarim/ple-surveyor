# Copyright 2026 Google LLC (original custom-openai sample)
# Copyright 2026 Turker Aktas (survey, roles, inspection tools, audit)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""ple-surveyor: an engineering-deliverable harness for any OpenAI-compatible model.

Built on the kit's `custom-openai` sample (streaming, MCP tools, context
compaction, deadline-aware retries). What it adds, each switchable through
`PHASES` so that every stage can be ablated on the dev set:

  survey   Before the first model call, a deterministic pass inventories the
           workspace inside the task container (file tree, importable
           engineering libraries, the deliverable paths the task names) and
           hands it to the model, so it spends no turns on `ls` and `pip list`.
  plan     A planner turn (read-only tools) writes a deliverable contract: each
           file, its exact path and format, the hard constraints it must meet,
           the method, and how to check it.
  work     The worker produces the deliverables with every tool, including the
           `inspect` tool (xlsx/docx/pdf/dxf/ifc/zip rendered to text by
           `ple_tools.py`, uploaded into the container) and `view_image` for
           drawing sheets delivered as PNG.
  verify   A verifier with a fresh context and read-only tools recomputes the
           key numbers and checks every hard constraint and format rule; its
           gap list goes back to the worker for up to `MAX_FIX_ROUNDS` rounds.
  audit    A deterministic final check that every deliverable path named in
           the task exists, opens (zip/xlsx/docx integrity) and is not a
           template copy, with one nudge to the worker if something is missing.

Further switches, each measured on its own (see README): index, spec, validate,
pack, route, steps, checks, snapshot, assure, research. engine.py holds their
pure decision logic.

Environment: `MODEL_NAME`, `MODEL_BASE_URL`, `MODEL_API_KEY` (set by the
evaluator); optional `PHASES`, `REASONING_EFFORT`, `MAX_OUTPUT_TOKENS`,
`COMPACT_AT_TOKENS`, `VISION`, `MAX_FIX_ROUNDS`, `PLAN_SHARE`, `CHECK_SHARE`,
`TOKEN_BUDGET` (prompt + completion tokens one task may spend; 0 = no cap).

The token budget is split like the clock: the planner may use `PLAN_SHARE` of
it, the worker stops when `CHECK_SHARE` is left, and every step wraps up
instead of starting a call it cannot pay for. With a budget set, the prompt is
compacted early enough that the budget buys at least `BUDGET_CALLS` full-size
calls, since re-sent context, not output, is what a long tool loop pays for.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import posixpath
import re
import shlex
import sys
import time
import types
from typing import Any

import engine
import openai
import taskbridge

MODEL = os.environ.get("MODEL_NAME", "")
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT = os.environ.get("REASONING_EFFORT") or (
    "max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high"
)
RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions"
)
CACHE_MARK = "claude" in MODEL.lower()
COMPACT_AT_TOKENS = int(os.environ.get("COMPACT_AT_TOKENS", "150000"))
TOKEN_BUDGET = int(float(os.environ.get("TOKEN_BUDGET", "0") or 0))  # per task; 0 = no cap
BUDGET_CALLS = 30  # full-size calls the budget must be able to pay for
MIN_COMPACT_AT = 24000
if TOKEN_BUDGET:
  COMPACT_AT_TOKENS = min(COMPACT_AT_TOKENS, max(MIN_COMPACT_AT, TOKEN_BUDGET // BUDGET_CALLS))
TOOL_RESULT_CHARS = 30_000
DIRECT_MCP_CHARS = 40_000
MAX_TOOLS = 128
KEEP_RECENT_RESULTS = 12
KEEP_RECENT_IMAGES = 2
FINISH_MARGIN_SEC = 180
RETRY_WAITS = (5, 15, 30, 60, 120)
# a 429 is the endpoint asking for patience (rate or concurrency cap), so it earns more, longer waits
RATE_LIMIT_WAITS = (10, 20, 40, 60, 90, 120, 180, 240, 300, 300)
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens",
    re.I,
)
MIN_OUTPUT = 1024
UNREAD_KEEP = 600
CONTEXT_MARGIN = 1024
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)"
    r"|extra (inputs|fields)|unexpected",
    re.I,
)
# how endpoints refuse image content from a text-only model
NO_VISION = re.compile(
    r"image|vision|multimodal|content.{0,40}(type|part)|must be a string", re.I
)
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

# ---- phase configuration (ablation switches) -------------------------------
PHASES = {
    p.strip()
    for p in os.environ.get("PHASES", "survey,index,spec,validate,pack,route,steps,plan,work,guard,register,autopath").split(",")
    if p.strip()
}
# "auto": offer view_image and drop it if the endpoint refuses image content;
# "off": never offer it
VISION = os.environ.get("VISION", "auto").lower()
MAX_FIX_ROUNDS = int(os.environ.get("MAX_FIX_ROUNDS", "2"))
GATE_ROUNDS = int(os.environ.get("GATE_ROUNDS", "4"))  # with `gate`: times the file checks send the worker back

RECHECK_NOTE = """

Recompute, do not read. For every number the deliverables declare (loads, capacities, heights, lengths, areas, \
volumes, durations, dates, costs, counts), recompute it with code from the governing input values and compare; a \
declared value that differs from yours by more than rounding is a gap, reported with both values. A value ten or a \
thousand times the physical size of the thing it describes is a unit error. For every hard constraint, find its limit \
in the governing document (clause or table), compute the delivered value for every item it applies to, not a sample, \
and report each item that fails with the limit and the value. When the selected component is taken from a catalogue \
or schedule, check its rated range against the demand of the item it serves. When the task asks for a register or \
list of requirements, compare it with the project documents and name the requirements it leaves out."""

GATE_PROMPT = """The harness opened your deliverables at the paths the grader reads. They are not finished \
({n} errors{before}):
{errors}{warnings}
{stuck}
These are facts about the files, not opinions. Work through them in order, one at a time: fix the first, call \
check_files, confirm it is gone, then take the next. Finish the work rather than hiding the symptom: every required \
sheet, table and section filled with values derived from the project documents, no provisional or placeholder \
content, files valid in their format. After changing a file that is packed in an archive, rebuild the archive; \
after changing a generator script, run it again. Reply with your updated summary only when check_files reports no \
errors."""

GATE_STUCK = """
The same errors as in the previous check: your changes did not reach the files that are checked. The checked paths \
are exactly the ones named above (a path with `!` is a member inside that archive). Look at what is at those paths \
now, with inspect or bash, before changing anything else.
"""

IMPROVE_PROMPT = """The deliverables pass the file checks. The grade also rewards how good the solution is on the \
task's objective (for example cost, duration, length, quantity), but only for items where every hard constraint \
holds. Use the remaining budget for one improvement pass:
1. State the objective the task optimises and your current value for each item.
2. With code, re-check every hard constraint for every item. Fix any that fails first; that matters more than the \
objective.
3. Name the two or three choices that drive the objective most and test better ones with code.
4. Keep a change only if the objective improves and every hard constraint still holds; then rewrite the affected \
files so that all deliverables agree with each other.
Reply with your updated summary, giving the objective before and after."""
# 'conform': after the gate an independent checker writes one script that tests the delivered files against the
# requirements, item by item; the harness runs it, sends the failures to the worker and runs it again (same script)
CONFORM_ROUNDS = int(os.environ.get("CONFORM_ROUNDS", "2"))
CONFORM_TOKENS = int(os.environ.get("CONFORM_TOKENS", "400000"))
CONFORM_CALLS = 40
CONFORM_SYSTEM = """You are an independent compliance checker for engineering deliverables. You did not write them and \
you do not change them. Working directory: {workdir}.

Write ONE Python script at {script} that tests the delivered files against the requirements, run it, and repair the \
script until it runs to the end. The harness will run this script again after every fix, so it must read everything \
from disk each time.

Delivered files: {targets}
{reqs}
How to write the tests:
- Read the task text and the requirement list, then open the governing documents and input tables for the values. \
Take every limit from the input files and documents, never from the deliverable: an "ok" column, a declared capacity \
or a stated margin in a deliverable is a claim to be tested, not evidence.
- Load delivered files and input tables with code (csv, json, openpyxl, zipfile); do not retype their values.
- Test every item (every row, zone, element, circuit), not a sample.
- Cover each kind of rule that applies:
  * limits: a delivered value against the minimum or maximum the documents give for that item;
  * identifiers: every catalogue item, code, size or id a deliverable cites exists in the input table it comes from;
  * time: day differences between activities against required minimum ages, durations and orders;
  * totals over time: sweep the programme or schedule and compare the peak concurrent use of each resource with its \
stock, capacity or cap;
  * sizes built from catalogue units: a delivered dimension is a whole combination of the catalogue sizes;
  * agreement: the same quantity has the same value in every delivered file;
  * documents in force: a value comes from the latest revision, not a superseded one.
- Print one line per result, nothing else:
  FAIL <document clause> | <item> | found <value> | required <value>
  PASS <document clause> | <n> items
  SKIP <document clause> | <why it cannot be tested from the files>
- A test you are not sure of is still worth printing; say what you compared.

Do not edit, move or delete any delivered file. When the script runs, reply with its path and the number of FAIL lines."""
CONFORM_PROMPT = """An independent compliance check ran a test script on your delivered files ({script}; do not edit \
it). It reports {n} failures in {groups} rules:
{fails}

Work through the rules in order. For each one open the cited clause and the input table: if the delivered design \
breaks the rule, change the design so that every item passes, then rewrite every delivered file that holds the \
affected values so they agree with each other (and rebuild the archive if there is one). If the test itself misreads \
the rule, leave the design and say why in your summary. Do not hide a failure by editing a claim column: the design \
values must change. Run `python3 {script}` after each fix to see what is left. Then reply with your updated summary."""
PLAN_SHARE = float(os.environ.get("PLAN_SHARE", "0.08"))  # planner's share of the clock
CHECK_SHARE = float(os.environ.get("CHECK_SHARE", "0.22"))  # time left when the worker stops
# 'register': the task asks for a requirement register when its text matches this; at most this many reviews are sent
REGISTER_TASK_RE = re.compile(r"(constraint|requirements?|compliance)[ _-]register|register\.(xlsx|csv)", re.I)
REGISTER_NOTES = 3
# also a register the task describes by its content: the word, then its requirement and clause/document columns
REGISTER_DESC_RE = re.compile(r"\bregister\b(?=.{0,400}?\brequirements?\b)(?=.{0,400}?\b(clause|document)\b)", re.I | re.S)
# 'gate' with 'register': a register with fewer rows than this share of the requirement list (when the list has at
# least REGISTER_LIST_MIN rows) or fewer than REGISTER_MIN_ROWS is sent back as unfinished
REGISTER_SHARE = float(os.environ.get("REGISTER_SHARE", "0.25"))
REGISTER_MIN_ROWS = 8
REGISTER_LIST_MIN = 20
REGISTER_MAX_FLOOR = 20  # the gate never asks for more register rows than this


def asks_register(text: str) -> bool:
  return bool(REGISTER_TASK_RE.search(text) or REGISTER_DESC_RE.search(text))
REGISTER_NOTE = """## The requirement register is graded work
Build it as you design, not at the end, from the governing documents themselves:
- go through every governing document and list each requirement it imposes that applies to this job;
- one requirement per row: one document, one clause as the document numbers it, one value with its unit;
- cite only documents in force (no superseded or older revision), with clause numbers you have seen in the text;
- register what your design actually satisfies, and check those values with code.
A register of a handful of rows misses most of what applies."""
# 'computed': numbers in the deliverables come from scripts
COMPUTED_NOTE = """
Every number in a deliverable comes from code you ran: read the inputs with the script (do not retype tables from \
memory), compute in the script, print the row count of each table you load and write, and open the written file to \
confirm it holds the rows you expect before you report it."""
MIN_STEP_SEC = 240  # a verify or fix step needs this long to be worth starting
MIN_STEP_TOKENS = 40000  # ... and this many tokens
# P1-P8 switches beyond the original five phases (all off unless named in PHASES):
#   spec index validate pack route steps snapshot checks assure research guard prescore
ROUTE = os.environ.get("ROUTE", "auto")  # auto | light | standard | deep (with the 'route' phase)
PACK_TOKENS = int(os.environ.get("PACK_TOKENS", "6000"))  # context pack size (with 'pack')
SEARCH_BATCH = 6  # queries per helper call (with 'pack'), so the JSON stays parseable
# 'pack2' (needs 'pack'): the task text's copy and documents not in force are left out of retrieval, deliverables get
# their own queries, references in the chosen passages are followed once, one document fills at most this share
PACK_DOC_SHARE = engine.env_float("PACK_DOC_SHARE", 0.35)
# 'docmap' (needs 'index'): characters of the document map put in the prompt (the whole map is a file in the container)
DOCMAP_CHARS = int(os.environ.get("DOCMAP_CHARS", "8000"))
# 'reqs': requirement extraction from the governing documents
REQS_SHARE = engine.env_float("REQS_SHARE", 0.15)  # most of the token budget the extraction may use
REQS_PART_CHARS = int(os.environ.get("REQS_PART_CHARS", "20000"))  # document text per extraction call
REQS_MAX_CHARS = int(os.environ.get("REQS_MAX_CHARS", "400000"))  # document text read in all
REQS_SHOW_CHARS = int(os.environ.get("REQS_SHOW_CHARS", "8000"))  # of the register shown in the prompts
CONTEXT_WEIGHTS = engine.parse_weights(os.environ.get("CONTEXT_WEIGHTS"))
# extraction is copying, not reasoning: at high effort one part took minutes; without effort, under 30 s (gemma-4-31b)
ROLE_DEFAULTS = {"reqs": {"effort": "none", "output": "8000"}}
ROLE_SETTINGS = engine.role_settings(os.environ.get("ROLE_SETTINGS"))  # "planner:effort=high;worker:output=16000"
ASSURE_REPORT = os.environ.get("ASSURE_REPORT", "log")  # log | final: also append the assurance summary to the answer
RESEARCH_TOKENS = int(os.environ.get("RESEARCH_TOKENS", "150000"))  # per ask_researcher call
RESEARCH_CALLS = int(os.environ.get("RESEARCH_CALLS", "12"))
INDEX_SECONDS = int(os.environ.get("INDEX_SECONDS", "240"))
SPEC_MIN_SEC = 180  # the specification call may use at least this long
PLAN_MIN_SEC = 300  # ... and the planner (only matters on short clocks; on 6 h its share is far larger)
# 'guard': shares of the worker's step (tokens or clock, whichever is further) at which missing deliverables are checked
GUARD_AT = [float(x) for x in os.environ.get("GUARD_AT", "0.35,0.6,0.85").split(",") if x.strip()]
# guard: how often a worker that answers while deliverables are missing is sent back to write them
GUARD_STOP = int(os.environ.get("GUARD_STOP", "1"))
# 'draft' (needs 'guard'): from the second checkpoint that still finds a deliverable missing, every tool result is
# shortened to this many characters until all deliverables exist, so the budget cannot go on reading
DRAFT_CLIP = int(os.environ.get("DRAFT_CLIP", "1500"))
# guard: after this many script runs in a row with a Python error (and every such step after) the worker is redirected
SCRIPT_FAILS = 2
# 'early' (needs 'guard'): after a script run that changed a deliverable the file checks run at once and their
# errors are added to the tool result, at most this many times (the gate otherwise reports them only at the end)
EARLY_NOTES = int(os.environ.get("EARLY_NOTES", "6"))
IFC_HINTS = int(os.environ.get("IFC_HINTS", "8"))  # 'ifc': schema notes after a failed script, per agent
# ifcopenshell errors that name an entity: unknown attribute, missing attribute, wrong value type, unknown entity
IFC_ERROR_RE = re.compile(r"(?:entity instance of type|for entity|Entity with name) '((?:IFC\w+\.)?Ifc\w+)'")
# argument names some models use for write_file's path
PATH_ALIASES = ("file_path", "filepath", "filename", "file_name", "file", "target_file")
# 'autopath': text sent to write_file without a path goes to the one missing deliverable of its kind, and a script
# with no such deliverable becomes a build script in the task folder
SCRIPT_RE = re.compile(r"\s*(#!|import \w|from [\w.]+ import |def \w|class \w)")
TEXT_KINDS = {"python": (".py",), "table": (".csv", ".tsv"), "text": (".md", ".txt", ".json", ".yaml", ".yml", ".html")}
OUTPUT_DIRS = ("output", "outputs", "deliverables", "submission", "results")
# 'autopack': from this share of the worker's step, and at the end, a missing zip deliverable is packed by the harness
# from the files written in its folder during the run (at most this many)
AUTOPACK_AT = engine.env_float("AUTOPACK_AT", 0.85)
AUTOPACK_FILES = 60
# 'prescore': estimated grade below this triggers one improvement round; PRESCORE_RESCORE=0 skips the second estimate
PRESCORE_TARGET = engine.env_float("PRESCORE_TARGET", 0.8)
PRESCORE_RESCORE = os.environ.get("PRESCORE_RESCORE", "1") != "0"
EXTRA_ROOTS = ("/filesystem",)  # input trees outside the working directory that some tasks use
IMAGE_MAX_SIDE = 1568  # pixels; larger drawings are downscaled before they are sent
IMAGE_MAX_BYTES = 4_000_000
TOOLS_DIR = "/tmp/.ple"
SURVEY_CHARS = 14_000

client = openai.AsyncOpenAI(
    base_url=os.environ.get("MODEL_BASE_URL"),
    api_key=os.environ.get("MODEL_API_KEY") or "none",
    max_retries=0,
    timeout=900,
)

# ---- prompts ---------------------------------------------------------------

ENGINEERING_RULES = """\
Engineering discipline that the graders reward:
- Deliverables are graded by scripts and by an expert reviewer. A deliverable that is missing, at the wrong path, in \
the wrong format, or still a template copy scores zero, whatever the engineering behind it. Write every deliverable \
early at its exact path, then refine it.
- Hard constraints (safety, code minimums, feasibility, clearances, capacities) are gates: one failed hard constraint \
voids the credit for optimizing cost or weight. First make every hard constraint hold with margin, verified by code; \
only then optimize the objective.
- When a template, schedule or register is provided, keep its sheet names, headers, columns and row keys exactly and \
fill every row. Leave no placeholder, "TBD", or example value in place.
- Build every deliverable from one script you keep in the working directory (for example build_deliverables.py) that parses the governing inputs and computes every reported value; never type a result number by hand. When a check or a reviewer finds a wrong or implausible number, fix the calculation in the script and regenerate; never edit the number to look plausible. A value that does not vary where the physics says it must (the same force in every scenario) is a placeholder and will be graded as wrong.
- Compute with code (python3), never by hand. Keep units explicit in variable names and check every unit conversion \
(kPa/psf, kN/kip, m/ft, in/mm, kcmil/mm2). State the governing clause (code, section, table) next to each requirement \
you apply, with the value it gives.
- Read the whole workspace before deciding: superseded files, revision letters, dates, and correspondence often change \
the governing inputs. Use the latest revision unless the task says otherwise, and say which one you used.
- When the task asks for a constraint or requirements register, it is graded as strictly as the design: a requirement counts only if the design satisfies it AND its governing clause (document, section, value) is listed. Enter every requirement you applied, one row each, citing only clauses you actually opened in the project files; do not pad the register with guesses.
- Never leave a placeholder or text ("TBD", "N/A", "see calc") in a numeric column: one such cell can void the file.
- Report what the records actually show, including negative findings: "not verified", "no record on file", "cannot issue", "does not comply" are valid engineering answers when the evidence says so. Do not assume a missing record exists, and do not soften a failed check.
- State key figures as exact numbers with units, computed from the governing inputs, not rounded estimates.
- For documents (memos, narratives), answer every question the task asks explicitly, with numbers, and state the \
decision (accept / reject / can issue on date X / cannot because ...) in the first paragraph."""

WORKER_SYSTEM = """You are an expert licensed engineer working on a task in a Linux container. Your tools act inside \
it: bash (it starts in {workdir}), read_file, write_file, edit_file, inspect (renders xlsx, docx, pdf, dxf, ifc and zip \
files to text){vision_note}. The container has no internet access.{mcp}

How to work:
- Read the whole task, then look at the files you were given (inspect renders office, PDF, DXF and IFC files) \
before choosing an approach.{plan_note}
- Work in small, verified steps. After writing a deliverable, open it again with inspect and compare it with the task's \
requirements item by item.
- Produce office and binary formats (docx, xlsx, pdf, dxf, ifc, zip) with code, such as python3 and the libraries in \
the container, so they are real files of that format.
- You have about {minutes} minutes in total; the time left is shown after the results of your tools. Leave the \
deliverables in a complete, gradeable state at all times.

{rules}

When the work is done, answer without calling a tool: a summary of what you delivered (the path of each file), the \
governing inputs you used, the key results with units, and the decision the task asked for. That answer is graded \
together with your files."""

PLANNER_SYSTEM = """You plan an engineering task that another engineer will carry out in a Linux container with no \
internet access. Inspect the task's files with your tools (bash starts in {workdir}; inspect renders xlsx, docx, pdf, \
dxf, ifc and zip files), but do not create or change any file.{mcp}

Reply with a deliverable contract in Markdown:
1. For each deliverable: its exact path and file format, what it must contain (sheets, columns, sections, fields), \
and whether a template must be preserved.
2. The governing inputs: which files and revisions hold the loads, geometry, quantities, prices or records to use, \
and any conflicts between files and how to resolve them.
3. The hard constraints (safety, code minimums, feasibility) that must hold, each with its clause and value, and the \
objective (cost, weight, time) that is optimized only once they hold.
4. The method, step by step, with the units at each step.
5. How the result will be checked, so the engineer can run the same checks.
Be specific and brief: paths, names, numbers, clauses. No preamble."""

VERIFIER_SYSTEM = """You review an engineer's deliverables for a task in a Linux container. You get the task, the \
plan, and the engineer's summary. Open every deliverable with your tools (bash starts in {workdir}; inspect renders \
xlsx, docx, pdf, dxf, ifc and zip files) and check it against the task: the exact path and format, every item the \
task asks for, template structure preserved and every row filled, no placeholders, units consistent, each hard \
constraint satisfied, and the key numbers recomputed independently with code. Do not create or change any file.{mcp}

If everything holds, reply with the single word PASS and nothing else. Otherwise reply with a numbered list of the \
gaps in order of grading impact (missing or misplaced deliverables first, failed hard constraints second, wrong \
numbers third, presentation last), each specific enough to fix: the file, the location, what is wrong, what it \
should be."""

MCP_DIRECT = """

The task also offers its own tools (the functions named <server>__<tool>): the project's applications (documents, \
spreadsheets, mail, calendar, CAD, tracking). When the task asks to send, file, record or open something in an \
application, do it through these tools; the graders read the applications' data."""

MCP_CATALOG = """

The task also offers its own tools, listed below by server: the project's applications (documents, spreadsheets, \
mail, calendar, CAD, tracking). Call mcp_find to see a tool's parameters, then mcp_call to run it. When the task \
asks to send, file, record or open something in an application, do it through these tools; the graders read the \
applications' data.
{catalog}"""

VISION_NOTE = ", and view_image (shows you a PNG/JPEG drawing sheet)"
PLAN_NOTE = (
    "\n- A deliverable contract written by a planner follows the task. Follow it, and correct it where the files"
    " show it is wrong."
)

SUMMARY_PROMPT = """The conversation is getting long, so the earlier turns will be removed. Write notes that let you \
continue without them: what the task requires, what you found in the files (governing inputs, revisions, numbers with \
units), every file you created or changed (with its path and state), the constraints checked so far and their \
results, decisions taken, and what remains to do. Be specific."""

SURVEY_TEMPLATE = """## Workspace survey (generated by the harness before you started)
Working directory: {workdir}

### Deliverable paths named in the task, and whether they exist now
{deliverables}

### Python libraries available in the container
{pylibs}

### File tree
{tree}
"""


def tool(name: str, description: str, required: list[str], **properties: Any) -> dict[str, Any]:
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {"type": "object", "properties": properties, "required": required},
      },
  }


BASH_TOOL = tool(
    "bash",
    "Run a bash command in the task container and return its exit code and output. Each call starts a new shell in"
    " the working directory: only files persist between calls.",
    ["command"],
    command={"type": "string"},
    timeout_sec={"type": "integer", "description": "Stop the command after this many seconds (default 120)."},
)
READ_TOOL = tool("read_file", "Read a text file from the task container.", ["path"], path={"type": "string"})
WRITE_TOOL = tool(
    "write_file",
    "Create or overwrite a text file in the task container; parent directories are created. For office or binary"
    " formats, write a python3 script with this tool and run it with bash instead.",
    ["path", "content"],
    path={"type": "string"},
    content={"type": "string"},
    append={"type": "boolean", "description": "Add to the end of the file instead (write a large file in parts)."},
)
EDIT_TOOL = tool(
    "edit_file",
    "Replace exact text in a file. old_text must occur exactly once unless replace_all is true.",
    ["path", "old_text", "new_text"],
    path={"type": "string"},
    old_text={"type": "string"},
    new_text={"type": "string"},
    replace_all={"type": "boolean"},
)
INSPECT_TOOL = tool(
    "inspect",
    "Render a workspace file to text: xlsx/xlsm (every sheet as rows; formulas with args '--formulas'), docx"
    " (paragraphs and tables), pdf (text and tables per page; args '--pages 3-5'), dxf (layers, entity counts,"
    " text and dimension strings), ifc (entity counts, named elements, property sets), zip (member list),"
    " pptx, or a directory (file tree). Plain text files are returned as they are.",
    ["path"],
    path={"type": "string"},
    args={"type": "string", "description": "Optional flags, e.g. '--formulas', '--pages 1-3', '--max 40000'."},
)
VIEW_IMAGE_TOOL = tool(
    "view_image",
    "Show yourself a PNG, JPEG, GIF or WebP image from the task container (a drawing sheet, a plot). The image is"
    " attached to the conversation after this call's result. Large images are downscaled to 1568 px.",
    ["path"],
    path={"type": "string"},
)
SEARCH_TOOL = tool(
    "search_docs",
    "Search every document in the workspace (PDF, Word, Excel, DXF, IFC, text, mail) for passages about a topic,"
    " ranked by relevance. Each hit shows its file, page or sheet, revision and status, and whether a newer"
    " version of the file exists. Use codes, item numbers, quantities and exact terms as the query.",
    ["query"],
    query={"type": "string"},
    k={"type": "integer", "description": "Number of passages (default 8, at most 15)."},
    path={"type": "string", "description": "Only files whose path contains this text."},
)
CHECK_TOOL = tool(
    "check_files",
    "Run the harness's file checks on your deliverables at their required paths (inside archives too): they open,"
    " are valid in their format, hold no placeholders, keep the template's sheets and columns, and a generator"
    " script runs. Returns the errors and warnings. Call it after you change a deliverable; the work is not"
    " finished while it reports errors.",
    [],
)
PLAN_STATUS_TOOL = tool(
    "plan_status",
    "Record progress on a step of the execution plan; returns the updated plan.",
    ["step_id", "status"],
    step_id={"type": "string"},
    status={"type": "string", "enum": ["pending", "in_progress", "done", "blocked", "skipped"]},
    note={"type": "string", "description": "What was found or produced, or why it is blocked."},
)
RESEARCH_TOOL = tool(
    "ask_researcher",
    "Ask a research assistant one question about the project files (for example: which revision governs X, what"
    " value the specification gives for Y, every place Z is required). It searches and reads the files in its own"
    " context and returns a short answer with sources, so your context stays small. One question per call.",
    ["question"],
    question={"type": "string"},
)
MCP_TOOLS = [
    tool(
        "mcp_find",
        "Show the description and parameters of the task's own tools that match a query.",
        ["query"],
        query={"type": "string", "description": "A tool name, or words describing what you need."},
    ),
    tool(
        "mcp_call",
        "Run one of the task's own tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
    ),
]
WRITE_TOOLS = {"write_file", "edit_file"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return f"{text[:head]}\n[... {len(text) - limit} characters cut ...]\n{text[-(limit - head):]}"


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  def reject(constant):
    raise ValueError(f"{constant} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=reject)
    if not isinstance(args, dict):
      raise ValueError("the arguments must be a JSON object")
    call["arguments"] = json.dumps(args, ensure_ascii=False).encode("utf-8", "replace").decode("utf-8")
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return f"error: the arguments are not a valid JSON object ({exc}); send the call again"


def unique_name(name: str, taken: Any) -> str:
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def visible(text: str) -> str:
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def merged(old: Any, new: Any, key: str = "") -> Any:
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def thinking_blocks(blocks: list[dict[str, Any]], new: list[Any]) -> list[dict[str, Any]]:
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def signed(block: Any) -> bool:
  return isinstance(block, dict) and bool(block.get("signature") or block.get("data"))


def drop_thinking(message: dict[str, Any], unless: Any = lambda block: False) -> dict[str, Any]:
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [b for b in message["thinking_blocks"] if unless(b)]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(fields.get("thinking_blocks"), list):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Marks the system prompt and the newest message for Claude prompt caching."""
  if not CACHE_MARK:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {**m, "content": [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]}
    elif isinstance(content, list) and content and isinstance(content[-1], dict):
      parts = list(content)
      parts[-1] = {**parts[-1], "cache_control": {"type": "ephemeral"}}
      out[i] = {**m, "content": parts}
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def text_of(content: Any) -> str:
  """The text of a message's content, whether a string or content parts."""
  if isinstance(content, str):
    return content
  if isinstance(content, list):
    return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text")
  return ""


def is_image_message(m: dict[str, Any]) -> bool:
  return m.get("role") == "user" and isinstance(m.get("content"), list) and any(
      isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"]
  )


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
    elif m["role"] != "assistant":
      content = m["content"]
      if isinstance(content, list):
        content = [
            {"type": "input_image", "image_url": p["image_url"]["url"]}
            if p.get("type") == "image_url"
            else {"type": "input_text", "text": p.get("text", "")}
            for p in content
        ]
      items.append({"role": m["role"], "content": content})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {**item, "call_id": call["id"], "name": call["function"]["name"], "arguments": call["function"]["arguments"]}
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {"type": "function_call", "call_id": c["id"], "name": c["function"]["name"], "arguments": c["function"]["arguments"]}
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(cached_tokens=getattr(details, "cached_tokens", 0) or 0),
  )


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="ple-surveyor")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    result = await self.call_tool(name, arguments)
    parts = []
    content = result.get("content") if isinstance(result.get("content"), list) else []
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"))[:TOOL_RESULT_CHARS])
      elif kind == "resource_link":
        parts.append(json.dumps(item)[:TOOL_RESULT_CHARS])
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


class Reply:
  """Accumulates a streamed chat-completion response and its tool calls."""

  def __init__(self):
    self.text, self.reasoning, self.calls, self.usage, self.finish = "", "", {}, None, None
    self.extra = {}
    self._by_index, self._by_id, self._last = {}, {}, None

  def add_call(self, part: Any) -> None:
    index, call_id = getattr(part, "index", None), getattr(part, "id", None) or ""
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if key is not None and call_id and self.calls[key]["id"] not in ("", call_id):
      key = None
    if key is not None and not call_id and name and self._another_call(self.calls[key], name):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {"id": "", "name": "", "arguments": "", "extra": {}, "function_extra": {}}
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (getattr(function, "arguments", None) or "") if function else ""
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(call["function_extra"], extra_fields(function, FUNCTION_FIELDS))
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    message = {**self.extra, "role": "assistant", "content": self.text or None}
    if self.calls:
      message["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {**c["function_extra"], "name": c["name"], "arguments": c["arguments"]},
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      message["reasoning_content"] = self.reasoning
    return drop_thinking(message, unless=signed)


class OutOfTime(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when retrying a failed model call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):  # pylint: disable=g-bad-exception-name
  """Raised when a streamed reply is cut off by its per-call deadline."""


class StreamBadRequest(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """An SSE stream reported a non-retryable bad request error."""


class StreamCut(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """An SSE stream ended before reporting a finish reason."""


BAD_REQUEST = frozenset({"invalid_request_error", "context_length_exceeded", "invalid_value", "invalid_prompt"})


def stream_error(error: Any) -> openai.OpenAIError:
  def field(name: str) -> Any:
    if isinstance(error, dict):
      return error.get(name)
    return getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


class Workspace:
  """What the harness knows about the task container: MCP tools, helper script, survey, audit."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.mcp_functions: list[dict[str, Any]] = []
    self.mcp_note = ""
    self.tools_path: str | None = None
    self.deliverable_paths: list[str] = []
    self.start_prints: dict[str, str] = {}  # guard: deliverable files present before the worker started
    self.start_mark = ""  # guard: a file touched when the worker started (find -newer)
    self.packed: dict[str, str] = {}  # autopack: zip path -> cksum when the harness packed it
    self.vision = VISION != "off"
    # endpoint quirks learned from 400 responses, shared by every role so each is paid for once
    self.quirks: dict[str, Any] = {}
    self.spent = 0  # prompt + completion tokens billed so far, all roles
    self.indexed = False
    self.roots: list[str] = []
    self.spec: engine.Spec | None = None
    self.steps: list[dict[str, Any]] = []

  def tokens_left(self) -> int | None:
    return TOKEN_BUDGET - self.spent if TOKEN_BUDGET else None

  async def setup(self) -> None:
    await self.connect_mcp()
    await self.upload_tools()

  async def connect_mcp(self) -> None:
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(f"MCP server {server.name}: {len(server.tools)} tools")
    if not self.mcp:
      return
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {k: v for k, v in (t.get("inputSchema") or {}).items() if k != "$schema"}
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    if len(json.dumps(functions)) <= DIRECT_MCP_CHARS and 8 + len(functions) <= MAX_TOOLS:
      self.mcp_functions = functions
      self.mcp_note = MCP_DIRECT
      return
    self.mcp_functions = list(MCP_TOOLS)
    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    self.mcp_note = MCP_CATALOG.format(
        catalog="\n".join(f"{s}: {', '.join(names)}" for s, names in servers.items())
    )

  async def upload_tools(self) -> None:
    """Puts ple_tools.py into the task container (outside every deliverable path)."""
    here = os.path.dirname(os.path.abspath(__file__))
    try:
      with open(os.path.join(here, "ple_tools.py"), "rb") as fh:
        code = fh.read()
    except OSError as exc:
      await self.session.log(f"ple_tools.py missing in the harness: {exc}")
      return
    for base in (TOOLS_DIR, "/dev/shm/.ple", "/var/tmp/.ple"):
      path = f"{base}/ple_tools.py"
      try:
        await self.session.write_file(path, code)
        check = await self.session.exec(f"python3 -I {shlex.quote(path)} pylibs", timeout_sec=60)
        if check["exit_code"] == 0:
          self.tools_path = path
          self.pylibs = check["output"].strip()
          return
        await self.session.log(f"ple_tools at {path} failed: {check['output'][:200]}")
      except taskbridge.TaskError as exc:
        await self.session.log(f"cannot place ple_tools at {path}: {exc}")
    self.pylibs = "(ple_tools.py could not run in this container; python3 may be missing)"

  async def run_tools(self, command: str, *args: str, timeout: int = 120) -> str:
    if not self.tools_path:
      return "error: the inspect helper is not available in this container; use bash and python3 directly"
    cmd = f"python3 -I {shlex.quote(self.tools_path)} {command} " + " ".join(shlex.quote(a) for a in args)
    result = await self.session.exec(cmd, timeout_sec=timeout)
    text = result["output"] or "(no output)"
    if result["exit_code"] != 0:
      text = f"exit code {result['exit_code']}\n{text}"
    return text

  async def survey(self) -> str:
    """The deterministic workspace inventory handed to the first model call."""
    workdir = self.session.workdir
    tree = pylibs = deliverables = "(unavailable)"
    if self.tools_path:
      await self.session.write_file(f"{posixpath.dirname(self.tools_path)}/instruction.md", self.session.instruction)
      tree_task = self.run_tools("tree", workdir, "--max", str(SURVEY_CHARS - 3000), timeout=90)
      deliv_task = self.run_tools("deliverables", f"{posixpath.dirname(self.tools_path)}/instruction.md", timeout=60)
      tree, deliverables = await asyncio.gather(tree_task, deliv_task)
      pylibs = getattr(self, "pylibs", "(unknown)")
      self.deliverable_paths = [
          line.split(None, 1)[1].split("  (")[0]
          for line in deliverables.splitlines()
          if line.startswith(("MISSING ", "FILE ", "DIR "))
      ]
    else:
      result = await self.session.exec(f"find {shlex.quote(workdir)} -maxdepth 4 | head -300", timeout_sec=60)
      tree = result["output"]
    return SURVEY_TEMPLATE.format(workdir=workdir, deliverables=deliverables, pylibs=pylibs, tree=tree)

  async def audit(self) -> str:
    """Checks the deliverable paths after the work; returns the gaps or an empty string."""
    if not self.tools_path:
      return ""
    report = await self.run_tools("deliverables", f"{posixpath.dirname(self.tools_path)}/instruction.md", timeout=60)
    gaps = []
    for line in report.splitlines():
      if line.startswith("MISSING "):
        gaps.append(f"{line.split(None, 1)[1]} does not exist")
      elif line.startswith("DIR ") and "(0 files)" in line:
        gaps.append(f"{line.split(None, 1)[1].split('  (')[0]} is an empty directory")
      elif line.startswith("FILE "):
        path = line.split(None, 1)[1].split("  (")[0]
        if path.lower().endswith((".zip", ".xlsx", ".xlsm", ".docx", ".pptx")):
          check = await self.run_tools("zip", path, "--max", "2000", timeout=60)
          if check.startswith("exit code") or "error:" in check[:200]:
            gaps.append(f"{path} does not open as a {path.rsplit('.', 1)[-1]} archive: {check[:200]}")
          elif path.lower().endswith(".zip") and check.startswith("0 members"):
            gaps.append(f"{path} is an empty archive")
    return "\n".join(f"- {g}" for g in gaps)

  async def input_roots(self) -> list[str]:
    if not self.roots:
      roots = [self.session.workdir]
      for extra in EXTRA_ROOTS:
        if extra.rstrip("/") == self.session.workdir.rstrip("/"):
          continue
        probe = await self.session.exec(f"test -d {shlex.quote(extra)} && echo yes", timeout_sec=30)
        if "yes" in probe["output"]:
          roots.append(extra)
      self.roots = roots
    return self.roots

  async def build_index(self) -> str:
    roots = await self.input_roots()
    out = await self.run_tools("index", *roots, "--seconds", str(INDEX_SECONDS), timeout=INDEX_SECONDS + 180)
    self.indexed = out.startswith("indexed")
    return out

  async def search(self, query: str, k: int = 8, path: str = "") -> str:
    if not self.indexed:
      return "error: the document index is not available; use inspect and bash"
    return await self.run_tools("search", query, "--k", str(k), *(["--path", path] if path else []), timeout=120)

  async def docmap(self) -> str:
    base = posixpath.dirname(self.tools_path or TOOLS_DIR + "/x")
    await self.session.write_file(f"{base}/instruction.md", self.session.instruction)
    out = await self.run_tools("docmap", "--instruction", f"{base}/instruction.md", "--out", f"{base}/docmap.md",
                               "--max", str(DOCMAP_CHARS), timeout=120)
    return "" if out.startswith(("exit code", "error")) else out

  async def search_many(self, queries: list[str], k: int = 5, fresh: bool = False) -> list[list[dict[str, Any]]]:
    base = posixpath.dirname(self.tools_path or TOOLS_DIR + "/x")
    extra = ["--fresh", "--instruction", f"{base}/instruction.md"] if fresh else []
    if fresh:
      await self.session.write_file(f"{base}/instruction.md", self.session.instruction)
    lines = [re.sub(r"\s+", " ", q).strip() or "-" for q in queries]
    results: list[list[dict[str, Any]]] = []
    batches = [lines[i:i + SEARCH_BATCH] for i in range(0, len(lines), SEARCH_BATCH)]
    while batches:
      batch = batches.pop(0)
      await self.session.write_file(f"{base}/queries.txt", "\n".join(batch))
      out = await self.run_tools("search", "-", "--queries", f"{base}/queries.txt", "--k", str(k), *extra,
                                 timeout=300)
      try:
        hits = json.loads(out)
        if len(hits) != len(batch):
          raise ValueError("wrong number of result lists")
        results += hits
      except (ValueError, TypeError):  # too much output to parse: halve the batch rather than lose it
        if len(batch) > 1:
          half = len(batch) // 2
          batches[:0] = [batch[:half], batch[half:]]
        else:
          await self.session.log(f"search failed for one query: {out[:200]}")
          results.append([])
    return results

  async def extract_corpus(self) -> dict[str, Any]:
    base = posixpath.dirname(self.tools_path or TOOLS_DIR + "/x")
    out = await self.run_tools("corpus", f"{base}/corpus", str(REQS_PART_CHARS), str(REQS_MAX_CHARS), timeout=180)
    try:
      return json.loads(out)
    except ValueError:
      await self.session.log(f"corpus failed: {out[:300]}")
      return {"parts": []}

  async def context_report(self, spec: engine.Spec | None) -> str:
    base = posixpath.dirname(self.tools_path or TOOLS_DIR + "/x")
    args = ["--instruction", f"{base}/instruction.md"]
    await self.session.write_file(f"{base}/instruction.md", self.session.instruction)
    if spec:
      terms = [c["text"] for c in spec.hard_constraints if c.get("value")] + spec.key_terms
      await self.session.write_file(f"{base}/terms.txt", "\n".join(t[:120] for t in terms[:30]))
      outputs = [d["path"] + " " + " ".join(d.get("must_contain") or []) for d in spec.deliverables]
      await self.session.write_file(f"{base}/exclude.txt", "\n".join(outputs + self.deliverable_paths))
      args += ["--terms", f"{base}/terms.txt", "--exclude", f"{base}/exclude.txt"]
    return await self.run_tools("context", *args, timeout=180)

  def targets(self) -> list[str]:
    """Deliverable paths to check: the specification's, else the ones the survey found in the task text."""
    paths = [d["path"] for d in self.spec.deliverables] if self.spec and self.spec.deliverables else list(self.deliverable_paths)
    out = []
    for p in paths:
      p = p if p.startswith("/") else posixpath.join(self.session.workdir, p)
      if p not in out:
        out.append(p)
    return out

  async def check(self) -> dict[str, Any]:
    """Deterministic deliverable checks: {'errors': [...], 'warnings': [...], 'text': str, 'n_errors', 'n_warnings'}."""
    paths = await self.ensure_targets()
    empty = {"errors": [], "warnings": [], "text": "", "n_errors": 0, "n_warnings": 0, "missing": []}
    if not paths or not self.tools_path:
      return {**empty, "text": "no deliverable paths known to check"}
    roots = await self.input_roots()
    out = await self.run_tools("check", *paths, "--roots", ",".join(roots), "--json", timeout=480)
    try:
      rep = json.loads(out)
    except ValueError:
      return {**empty, "text": f"the file check did not run: {out[:300]}"}
    errors = [f"{f['path']}: {e}" for f in rep["files"] for e in f["errors"]]
    missing = [f["path"] for f in rep["files"] if "does not exist" in f["errors"]]
    warnings = [f"{f['path']}: {w}" for f in rep["files"] for w in f["warnings"]]
    lines = [f"{len(errors)} errors, {len(warnings)} warnings"]
    for f in rep["files"]:
      lines.append(f"{f['path']}: {'; '.join(f['info'])}")
      lines += [f"  ERROR {e}" for e in f["errors"]] + [f"  WARN  {w}" for w in f["warnings"]]
    return {"errors": errors, "warnings": warnings, "text": clip("\n".join(lines), 12000),
            "n_errors": len(errors), "n_warnings": len(warnings), "missing": missing}

  async def register_gate(self) -> str:
    """'gate' when the task asks for a register: an error text when none is delivered or it is far thinner than the
    requirement list read from the governing documents; else ''."""
    paths = await self.ensure_targets()
    if not paths or not self.indexed:
      return ""
    rep = engine.parse_json_block(await self.run_tools("register", *paths, timeout=120))
    if not isinstance(rep, dict):
      return ""
    regs = rep.get("registers", [])
    if not regs:
      return ("requirement register: the task asks for one and no delivered table has a document and a clause column."
              " File it in the columns the task names, one requirement per row.")
    reg = max(regs, key=lambda x: x["rows"])
    listed = reg.get("listed", 0)
    floor = max(REGISTER_MIN_ROWS, int(listed * REGISTER_SHARE)) if listed >= REGISTER_LIST_MIN else REGISTER_MIN_ROWS
    floor = min(floor, REGISTER_MAX_FLOOR)  # the list is a reading aid of uneven quality, not the target size
    if reg["rows"] >= floor:
      return ""
    more = ""
    if listed:
      more = (f" The requirement list read from the governing documents (requirements.csv beside the harness tools) has"
              f" {listed} rows and {reg.get('unfiled', 0)} have no register row. Use it to find what you missed: add"
              " the requirements your design actually applied, each with the document and clause as the source"
              " document writes them and the value you used. Do not copy the list into the register: a row the design"
              " did not use counts against it, and the design itself must not be changed for this. First rows without"
              " an entry: " + " | ".join(reg.get("unfiled_rows", [])[:12]))
    return (f"{reg['path']}: the requirement register has {reg['rows']} rows; a register this short misses most of what"
            " applies and the register is graded as strictly as the design." + more)

  async def ensure_targets(self) -> list[str]:
    """targets(), reading the output paths from the task text when neither the survey nor the spec has run."""
    if not self.targets() and self.tools_path and not getattr(self, "_paths_probed", False):
      self._paths_probed = True
      base = posixpath.dirname(self.tools_path)
      await self.session.write_file(f"{base}/instruction.md", self.session.instruction)
      report = await self.run_tools("deliverables", f"{base}/instruction.md", timeout=60)
      self.deliverable_paths = [
          line.split(None, 1)[1].split("  (")[0]
          for line in report.splitlines()
          if line.startswith(("MISSING ", "FILE ", "DIR "))
      ]
    return self.targets()

  async def missing_targets(self) -> list[str]:
    """Deliverable paths that do not exist yet, are empty files, or are empty directories."""
    paths = await self.ensure_targets()
    if not paths:
      return []
    script = "; ".join(
        f'p={shlex.quote(p)}; if [ -d "$p" ]; then [ -n "$(ls -A "$p" 2>/dev/null)" ] || echo "$p"; '
        f'elif [ ! -s "$p" ]; then echo "$p"; fi'
        for p in paths)
    out = await self.session.exec(script, timeout_sec=60)
    missing = [line.strip() for line in out["output"].splitlines() if line.strip()]
    if "guard" in PHASES:  # a table with a header and no rows is not a delivery
      missing += [p for p in await self.hollow_targets() if p not in missing]
    if self.start_prints:  # a starter stub or template left in place is not a deliverable
      now = await self.prints([p for p in paths if p in self.start_prints and p not in missing])
      missing += [p for p, v in now.items() if v == self.start_prints[p]]
    return missing

  async def hollow_targets(self) -> list[str]:
    """guard: CSV/TSV deliverables that hold a header row and nothing else."""
    paths = [p for p in await self.ensure_targets() if p.lower().endswith((".csv", ".tsv"))]
    if not paths:
      return []
    script = "; ".join(
        f'p={shlex.quote(p)}; [ -f "$p" ] && [ -s "$p" ] && [ "$(tr \'\\r\' \'\\n\' < "$p" | grep -c \'[^[:space:]]\')" -le 1 ]'
        ' && echo "$p"' for p in paths) + "; true"
    out = await self.session.exec(script, timeout_sec=60)
    return [line.strip() for line in out["output"].splitlines() if line.strip() in paths]

  def task_dir(self) -> str:
    """The folder the deliverables belong to: the common folder of their paths, above an output folder."""
    dirs = [posixpath.dirname(p.rstrip("/")) for p in self.targets() if p.startswith("/")]
    root = self.session.workdir or "/tmp"
    if not dirs:
      return root
    common = posixpath.commonpath(dirs)
    if posixpath.basename(common).lower() in OUTPUT_DIRS:
      common = posixpath.dirname(common)
    return common if common not in ("", "/") else root

  async def pack_zips(self, missing: list[str]) -> list[str]:
    """'autopack': build each missing .zip deliverable from the files written in its folder during this run."""
    mark = getattr(self, "start_mark", "")
    done = []
    for target in [p for p in missing if p.lower().endswith(".zip")]:
      folder = posixpath.dirname(target)
      if not mark or folder in ("", "/") or posixpath.normpath(folder) == posixpath.normpath(self.session.workdir or "/"):
        continue
      script = (
          "import os, sys, zipfile\n"
          "target, folder, mark, cap = sys.argv[1], sys.argv[2], os.path.getmtime(sys.argv[3]), int(sys.argv[4])\n"
          "files = []\n"
          "for d, subs, names in os.walk(folder):\n"
          "  subs[:] = [s for s in subs if not s.startswith('.')]\n"
          "  for n in names:\n"
          "    p = os.path.join(d, n)\n"
          "    if n.startswith('.') or os.path.abspath(p) == os.path.abspath(target) or n.lower().endswith('.zip'):\n"
          "      continue\n"
          "    if os.path.isfile(p) and os.path.getsize(p) > 0 and os.path.getmtime(p) >= mark:\n"
          "      files.append(p)\n"
          "if not files or len(files) > cap:\n"
          "  sys.exit(0)\n"
          "with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as z:\n"
          "  for p in sorted(files):\n"
          "    z.write(p, os.path.relpath(p, folder))\n"
          "print('PACKED ' + ' '.join(sorted(os.path.relpath(p, folder) for p in files)))\n")
      cmd = (f"python3 -I -c {shlex.quote(script)} {shlex.quote(target)} {shlex.quote(folder)} {shlex.quote(mark)}"
             f" {AUTOPACK_FILES}")
      out = await self.session.exec(cmd, timeout_sec=120)
      line = next((l for l in out["output"].splitlines() if l.startswith("PACKED ")), "")
      if line:
        done.append(f"{target} ({line[7:]})")
        self.packed.update(await self.prints([target]))
    return done

  async def stale_packs(self) -> list[str]:
    """'autopack': zips the harness packed that nobody rebuilt since (they are packed again at the end)."""
    now = await self.prints(list(self.packed))
    return [p for p, v in self.packed.items() if now.get(p) == v]

  async def prints(self, paths: list[str]) -> dict[str, str]:
    """cksum (checksum and size) of each non-empty regular file among paths."""
    if not paths:
      return {}
    script = "; ".join(f'p={shlex.quote(p)}; [ -f "$p" ] && [ -s "$p" ] && echo "$(cksum < "$p") $p"'
                       for p in paths) + "; true"
    out = await self.session.exec(script, timeout_sec=60)
    found = {}
    for line in out["output"].splitlines():
      parts = line.split(None, 2)
      if len(parts) == 3 and parts[2] in paths:
        found[parts[2]] = f"{parts[0]} {parts[1]}"
    return found

  async def fingerprint_targets(self) -> None:
    """guard: remember the deliverable files that exist before the worker starts (a starter stub, a template in place),
    so that a file still identical to its starting state counts as not delivered."""
    self.start_prints = await self.prints(await self.ensure_targets())
    mark = posixpath.join(posixpath.dirname(self.tools_path) if self.tools_path else "/tmp", ".ple_start")
    out = await self.session.exec(f"touch {shlex.quote(mark)} && echo ok", timeout_sec=30)
    self.start_mark = mark if "ok" in out["output"] else ""

  async def misplaced(self, missing: list[str]) -> dict[str, list[str]]:
    """guard: for each missing deliverable, non-empty files with the same name written during this run elsewhere under
    the working directory (a relative path resolved against the wrong folder is the usual cause)."""
    if not missing or not getattr(self, "start_mark", ""):
      return {}
    root = self.session.workdir or "/"
    found: dict[str, list[str]] = {}
    for target in missing[:8]:
      base = posixpath.basename(target.rstrip("/"))
      if not base:
        continue
      cmd = (f"find {shlex.quote(root)} -maxdepth 6 \\( -path /proc -o -path /sys -o -path /dev -o -path '*/.ple*' \\)"
             f" -prune -o -type f -name {shlex.quote(base)} -size +0 -newer {shlex.quote(self.start_mark)} -print"
             " 2>/dev/null | head -5")
      out = await self.session.exec(cmd, timeout_sec=60)
      hits = [l.strip() for l in out["output"].splitlines() if l.strip().startswith("/") and l.strip() != target]
      if hits:
        found[target] = hits
    return found

  async def place_misplaced(self, missing: list[str]) -> list[str]:
    """guard, at the end: copy a misplaced deliverable to its required path when exactly one candidate exists."""
    moved = []
    for target, hits in (await self.misplaced(missing)).items():
      if len(hits) == 1:
        out = await self.session.exec(f"mkdir -p {shlex.quote(posixpath.dirname(target))} && cp -p"
                                      f" {shlex.quote(hits[0])} {shlex.quote(target)} && echo ok", timeout_sec=60)
        if "ok" in out["output"]:
          moved.append(f"{hits[0]} -> {target}")
    return moved

  async def misplaced_note(self, missing: list[str]) -> str:
    found = await self.misplaced(missing)
    if not found:
      return ""
    pairs = "; ".join(f"{', '.join(h[:2])} (required: {t})" for t, h in found.items())
    return (f" Files with these names were written in this run in the wrong place: {pairs}. Relative paths resolve"
            f" against {self.session.workdir}, not the task folder: write to the exact absolute paths above.")

  async def snapshot(self, action: str, name: str) -> str:
    paths = await self.ensure_targets() if action == "save" else []
    return await self.run_tools("snapshot", action, name, *paths, timeout=300)

  def find_mcp(self, query: str) -> str:
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item):
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (query == name) * 100 + sum(w in name.lower() for w in words) * 3 + sum(w in text for w in words)

    best = [item for item in sorted(self.mcp.items(), key=score, reverse=True)[:8] if score(item) > 0]
    if not best:
      return f"no tool matches {query!r}; the names are listed in the system prompt"
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters: {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > TOOL_RESULT_CHARS:
      found.pop()
    return "\n\n".join(found)


class Agent:
  """One role's conversation: tool loop, streaming, retries, compaction."""

  def __init__(
      self,
      ws: Workspace,
      system: str,
      user: str,
      tools: list[dict[str, Any]],
      until: float,
      final: bool = False,
      name: str = "agent",
      wrap_up: str = "",
      tokens_until: int = 0,
      max_calls: int = 0,
      cap_tokens: int = 0,
  ):
    self.wrap_up = wrap_up or (
        "Stop working now and answer with your final summary: what you delivered, where, the key results with"
        " units, and the decision the task asked for."
    )
    self.ws = ws
    self.session = ws.session
    self.tools = list(tools)
    self.until = until  # the step wraps up when this many seconds are left on the task clock
    self.tokens_until = tokens_until  # ... or when this many tokens are left in the task's budget
    self.final = final
    self.name = name
    self.messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    self.prompt_tokens = 0
    self.output_ceiling = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    self.context_window: int | None = None
    self.max_output = self.output_ceiling
    self.token_limit = ws.quirks.get("token_limit", "max_completion_tokens")
    self.effort = ws.quirks.get("effort", {"reasoning_effort": EFFORT})
    self.responses = ws.quirks.get("responses", MODEL.lower().startswith(RESPONSES_MODELS))
    self.output_ceiling = min(self.output_ceiling, ws.quirks.get("output_ceiling", self.output_ceiling))
    self.max_output = self.output_ceiling
    self.pending_images: list[dict[str, Any]] = []
    self.calls = 0
    self.used = 0  # tokens this agent billed
    self.guard_marks: list[float] = []  # set for the worker when 'guard' is on
    self.guard_stop = 0  # guard: times a premature final answer is sent back while deliverables are missing
    self.guard = False  # set for the worker when 'guard' is on: notes after a script run
    self.script_fails = 0  # guard: script runs in a row that ended in a Python error
    self.hollow_seen: set[str] = set()  # guard: header-only tables already pointed out
    self.early = False  # set for the worker when 'early' is on: file checks after a script run
    self.ifc = False  # set for the worker when 'ifc' is on: schema notes after a failed IFC script
    self.ifc_hints = 0
    self.early_prints: dict[str, str] = {}  # early: the deliverables as last checked
    self.early_seen: set[str] | None = None  # early: the errors last shown
    self.early_notes = 0
    self.unsaved = 0  # write_file calls without a path, kept in scratch files
    self.autopacked = False  # 'autopack': the mid-step pack was made
    self.draft = False  # set for the worker when 'draft' is on
    self.draft_on = False  # 'draft': deliverables were still missing at the second checkpoint; results are shortened
    self.register = False  # set for the worker when 'register' is on and the task asks for one
    self.register_seen: set[str] = set()  # contents already reviewed
    self.left0: float | None = None  # clock at the start of this agent's first run
    self.max_calls = max_calls  # 0 = no limit
    self.cap_tokens = cap_tokens  # 0 = no own cap (the task budget still applies)
    role = re.sub(r"\d+$", "", name)
    settings = {**ROLE_DEFAULTS.get(role, {}), **ROLE_SETTINGS.get(role, {})}
    if settings.get("effort") and "effort" not in ws.quirks:  # an endpoint that refused effort keeps it off
      self.effort = {} if settings["effort"] in ("none", "off") else {"reasoning_effort": settings["effort"]}
    if settings.get("output", "").isdigit():
      self.output_ceiling = min(self.output_ceiling, int(settings["output"]))
      self.max_output = self.output_ceiling

  def has_tool(self, name: str) -> bool:
    return any(t["function"]["name"] == name for t in self.tools)

  def drop_tool(self, name: str) -> None:
    self.tools = [t for t in self.tools if t["function"]["name"] != name]

  async def run(self) -> str:
    """Runs the tool loop until the model answers without a tool call, or the step's time is up."""
    nudges, head = 0, ""
    if self.left0 is None:
      self.left0 = self.session.time_left()
    while True:
      left = self.session.time_left()
      if left is not None and left < self.until:
        return await self.finish("Time is up for this step.")
      if self.out_of_tokens():
        await self.session.log(f"{self.name}: token budget for this step is used up ({self.ws.spent} spent)")
        return await self.finish("The token budget for this step is used up.")
      if self.max_calls and self.calls >= self.max_calls:
        return await self.finish("You have used the model calls for this step.")
      try:
        reply = await self.complete(head=head)
      except OutOfTime:
        return await self.finish("Time is almost up, and the model is not answering.")
      except CutOff:
        return await self.finish("Time is up for this step.")
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      if reply.text or reply.calls:
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      if self.final and text:
        self.session.final_message = text
      if not reply.calls:
        if visible(reply.text) and reply.finish == "length":
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token output limit. Continue where it"
                  " stopped, and put long content in files with write_file rather than in a reply."
              ),
          })
          continue
        if visible(reply.text) or nudges >= 2:
          if await self.stop_refused():
            nudges = 0
            continue
          return text
        nudges += 1
        self.messages.append({
            "role": "user",
            "content": "Continue the task; when it is done, answer with your summary of the deliverables.",
        })
        continue
      nudges, head = 0, ""
      for call, args in zip(reply.calls.values(), arguments):
        result = await self.run_tool(call["name"], args) if isinstance(args, dict) else args
        if reply.finish == "length" and isinstance(args, str):
          result += f" Your reply hit the {self.max_output}-token output limit; write large files in parts."
        if isinstance(args, str):
          await self.session.log(f"{self.name}: {call['name']} failed: {result[:300]}")
        elif self.guard and call["name"] == "bash":
          result += await self.script_note(str(args.get("command", "")), result)
        if self.register and isinstance(args, dict) and call["name"] in ("bash", "write_file", "edit_file"):
          result += await self.register_review()
        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
      if self.draft_on:
        await self.draft_press(len(reply.calls))
      left = self.session.time_left()
      if left is not None:
        self.messages[-1]["content"] += f"\n[{int(max(0, left - self.until) // 60)} minutes left for this step]"
      calls_left = self.calls_left()
      if calls_left is not None and calls_left <= 12:
        self.messages[-1]["content"] += (
            f"\n[token budget: about {calls_left} more tool calls in this step; finish the deliverables first]"
        )
      if self.guard_marks:
        await self.guard_check()
      if "autopack" in PHASES and self.name == "worker" and not self.autopacked:
        await self.autopack_check()
      if self.pending_images:
        self.messages.extend(self.pending_images)
        self.pending_images = []
      if self.prompt_tokens > self.compact_at():
        await self.compact()

  def step_tokens(self) -> int | None:
    left = self.ws.tokens_left()
    return None if left is None else left - self.tokens_until

  def out_of_tokens(self) -> bool:
    """True when the next call (the prompt as it stands plus a reply) no longer fits this step's tokens."""
    # the prompt as it stands now (the last call's size plus the tool results added since), and room for both this
    # call and the wrap-up call that follows a stop, so stopping never overshoots the budget
    prompt = max(self.prompt_tokens, self.estimate_prompt_tokens())
    need = 2 * (prompt + MIN_OUTPUT)
    if self.cap_tokens and self.used + need > self.cap_tokens:
      return True
    room = self.step_tokens()
    return room is not None and room < need

  def calls_left(self) -> int | None:
    room = self.step_tokens()
    if room is None:
      return None
    return max(0, room // max(1, (self.prompt_tokens or self.estimate_prompt_tokens()) + 1500))

  def progress(self) -> float | None:
    """How much of this step's tokens or clock is used (0..1), whichever is further."""
    parts = []
    room = self.step_tokens()
    if room is not None:
      parts.append(self.used / max(1, self.used + max(0, room)))
    if self.cap_tokens:
      parts.append(self.used / self.cap_tokens)
    left = self.session.time_left()
    if left is not None and self.left0 is not None and self.left0 - self.until > 0:
      parts.append((self.left0 - left) / (self.left0 - self.until))
    return max(parts) if parts else None

  async def stop_refused(self) -> bool:
    """guard: a final answer while a deliverable is missing, empty or unchanged from its starting file is sent back once
    (code or tables pasted into a reply are not files, and only files are graded)."""
    if self.guard_stop <= 0 or self.out_of_tokens():
      return False
    missing = await self.ws.missing_targets()
    if not missing:
      return False
    self.guard_stop -= 1
    await metric(self.session, phase="guard_stop", missing=len(missing), calls=self.calls)
    self.messages.append({
        "role": "user",
        "content": (
            "Delivery check: these required deliverables are not on disk yet (missing, empty, header row only, or still identical to"
            f" the file that was there at the start): {', '.join(missing[:8])}. Content in a reply is not delivered;"
            " only files at these exact paths are graded. Write each one now with write_file or a script (run the"
            " script, and if the deliverable is itself a script, write it to that path), check that the file exists,"
            " then give your summary." + await self.ws.misplaced_note(missing)
        ),
    })
    return True

  async def script_note(self, command: str, result: str) -> str:
    """'guard', after a bash call that ran Python: point out a run of failures, and tables left with only a header."""
    if "python" not in command:
      return ""
    if "Traceback (most recent call last)" in result or "SyntaxError:" in result:
      self.script_fails += 1
      hint = await self.ifc_hint(result)
      if hint:
        return hint
      if self.script_fails < SCRIPT_FAILS or self.script_fails % SCRIPT_FAILS:
        return ""
      await metric(self.session, phase="guard_script", fails=self.script_fails, calls=self.calls)
      return (f"\n\n[{self.script_fails} script runs in a row ended in a Python error. Do not rewrite the whole file:"
              " fix the reported line with edit_file. Before calling a library function again, read its signature and an"
              " example (python3 -c \"import inspect, pkg; print(inspect.signature(pkg.func)); help(pkg.func)\") and"
              " try that one call alone. Get a first valid output from the parts that work, then add the rest.]")
    self.script_fails = 0
    early = await self.early_check()
    hollow = [p for p in await self.ws.hollow_targets() if p not in self.hollow_seen]
    if not hollow:
      return early
    self.hollow_seen.update(hollow)
    await metric(self.session, phase="guard_hollow", files=len(hollow), calls=self.calls)
    return (f"\n\n[These deliverables now hold only a header row, no data: {', '.join(hollow[:8])}. The script ran but"
            " produced nothing: print the number of rows at each step, find where they are lost, and fix it.]") + early

  async def ifc_hint(self, result: str) -> str:
    """'ifc': a script failed on an IFC entity or attribute name: add that entity's attributes as the installed
    schema has them (no model call)."""
    if not self.ifc or self.ifc_hints >= IFC_HINTS or not self.ws.tools_path or "ifcopenshell" not in result:
      return ""
    tail = result[-3000:]
    names = [n.split(".")[-1] for n in IFC_ERROR_RE.findall(tail)]
    names = [n for i, n in enumerate(names) if n not in names[:i]][:4]
    if not names:
      return ""
    self.ifc_hints += 1
    listed = clip(await self.ws.run_tools("ifcattrs", *names, timeout=60), 2500)
    await metric(self.session, phase="ifc_hint", entities=len(names), calls=self.calls)
    more = ""
    if "AGGREGATE OF DOUBLE" in tail:
      more = " Coordinates and direction ratios are floats: (0.0, 0.0, 1.0), not (0, 0, 1)."
    return ("\n\n[From the IFC schema installed here (attributes in positional order):\n" + listed + "\n"
            "Use exactly these names." + more + " A tested script that builds the spatial structure and elements with"
            f" solid geometry and placement: python3 -I {self.ws.tools_path} ifcrecipe. Start from it instead of"
            " trying entities one at a time.]")

  async def early_check(self) -> str:
    """'early': when a script run changed a deliverable, run the file checks now and report new errors."""
    if not self.early or self.early_notes >= EARLY_NOTES or not self.ws.tools_path:
      return ""
    now = await self.ws.prints(await self.ws.ensure_targets())
    if not now or now == self.early_prints:
      return ""
    self.early_prints = now
    errors = [e for e in (await self.ws.check())["errors"] if not e.endswith(": does not exist")]
    if not errors or set(errors) == self.early_seen:
      self.early_seen = set(errors)
      return ""
    self.early_seen = set(errors)
    self.early_notes += 1
    await metric(self.session, phase="early", errors=len(errors), calls=self.calls)
    listed = "\n".join(f"{i}. {clip(e, 1200)}" for i, e in enumerate(errors[:6], 1))
    return ("\n\n[File check of the deliverables as they are on disk now, the same check that runs at the end:\n"
            f"{listed}\nThese are facts about the files. Fix them now, before adding anything else: a file that fails"
            " this check is not graded. Call check_files after each fix.]")

  async def register_review(self) -> str:
    """'register': review the register on disk whenever its content changes (no model call)."""
    if len(self.register_seen) >= REGISTER_NOTES or not self.ws.indexed:
      return ""
    paths = await self.ws.ensure_targets()
    if not paths:
      return ""
    report = engine.parse_json_block(await self.ws.run_tools("register", *paths, timeout=120))
    notes = []
    for reg in (report or {}).get("registers", []) if isinstance(report, dict) else []:
      if reg["sha1"] in self.register_seen or len(self.register_seen) >= REGISTER_NOTES:
        continue
      self.register_seen.add(reg["sha1"])
      await metric(self.session, phase="register", rows=reg["rows"], bad=reg["bad"], uncited=len(reg["uncited"]),
                   calls=self.calls)
      notes.append(engine.render_register(reg))
    return "".join(notes)

  async def autopack_check(self) -> None:
    """'autopack': late in the step, pack a missing zip deliverable from what was written, and say so."""
    frac = self.progress()
    if frac is None or frac < AUTOPACK_AT:
      return
    packed = await self.ws.pack_zips(await self.ws.missing_targets())
    if not packed:  # tried again after the next tool call: the member files may not exist yet
      return
    self.autopacked = True
    await metric(self.session, phase="autopack", at=round(frac, 2), zips=len(packed), calls=self.calls)
    self.messages[-1]["content"] += (
        f"\n\n[The harness packed the missing archive from the files you wrote: {'; '.join(packed)}. Check that its"
        " members are the files the task asks for, with the required names; rebuild it yourself if not. If you change"
        " a member file and do not rebuild the archive, the harness packs it again at the end.]")

  async def draft_press(self, n: int) -> None:
    """'draft': while a deliverable is missing after the second checkpoint, the last n tool results are shortened."""
    missing = await self.ws.missing_targets()
    if not missing:
      self.draft_on = False
      await metric(self.session, phase="draft_end", calls=self.calls)
      return
    note = (f"\n[Output shortened to {DRAFT_CLIP} characters: {', '.join(missing[:4])} must exist before you read"
            " further. Write a complete first version now with one script, from what you already know; full tool"
            " output returns as soon as every deliverable exists.]")
    for m in self.messages[-n:]:
      if m.get("role") == "tool" and isinstance(m.get("content"), str):
        text = m["content"]
        if len(text) > DRAFT_CLIP:
          half = DRAFT_CLIP // 2
          text = text[:half] + "\n...\n" + text[-half:]
        m["content"] = text + note

  async def guard_check(self) -> None:
    """'guard': at fixed shares of the step, the required deliverables must exist, or the worker is told to write them."""
    frac = self.progress()
    if frac is None or frac < self.guard_marks[0]:
      return
    first = len(self.guard_marks) == len(GUARD_AT)
    while self.guard_marks and frac >= self.guard_marks[0]:
      self.guard_marks.pop(0)
    missing = await self.ws.missing_targets()
    await metric(self.session, phase="guard", at=round(frac, 2), missing=len(missing), calls=self.calls)
    if not missing:
      self.guard_marks = []  # everything exists: no more checkpoints
      return
    if self.draft and not first and not self.draft_on:
      self.draft_on = True
      await metric(self.session, phase="draft", at=round(frac, 2), missing=len(missing), calls=self.calls)
    listed = ", ".join(missing[:8])
    hint = await self.ws.misplaced_note(missing)
    if first:
      note = (f"\n\n[Checkpoint: about {frac:.0%} of this step's budget is used and these required deliverables do not"
              f" exist yet (or hold only a header row, or are unchanged from the starting file): {listed}. Stop exploring. In your next tool calls write a complete first version of each at"
              " its exact path, built by one script from what you already know; where a value is still unknown, use your"
              " best engineering estimate and record it as an assumption (never a placeholder in a numeric cell). Then"
              " refine it." + hint + "]")
    else:
      note = (f"\n\n[Checkpoint: {frac:.0%} of this step's budget is used and these deliverables are still missing:"
              f" {listed}. Write them now, before anything else: an imperfect file is graded, a missing file scores zero." + hint
              + "]")
    self.messages[-1]["content"] += note

  async def finish(self, why: str) -> str:
    self.messages.append({
        "role": "user",
        "content": f"{why} {self.wrap_up}",
    })
    left = self.session.time_left()
    reserve = 0 if left is None else max(0, left - max(5, taskbridge.time_share(left, 30)))
    try:
      text = visible((await self.complete(tool_choice="none", reserve=reserve, head="")).text)
    except (CutOff, openai.OpenAIError, OutOfTime):
      text = ""
    if self.final and text:
      self.session.final_message = text
    return text or (self.session.final_message if self.final else "")

  async def complete(self, tool_choice: str = "auto", reserve: float | None = None, head: str | None = None) -> Reply:
    reserve = self.until if reserve is None else reserve
    waits, patient = iter(RETRY_WAITS), False
    while True:
      try:
        reply = await self.stream(self.messages, tool_choice, reserve, head)
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code == 400 and await self.remedy(str(exc)):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        if exc.status_code in (429, 503) and not patient:  # rate, concurrency or capacity: the endpoint asks to wait
          waits, patient = iter(RATE_LIMIT_WAITS), True
        failure = exc
      except StreamBadRequest as exc:
        if await self.remedy(str(exc)):
          continue
        raise
      except (openai.APIError, StreamCut) as exc:
        failure = exc
      wait = next(waits, None)
      if wait is None:
        raise failure
      left = self.session.time_left()
      if left is not None and left - wait < reserve:
        await self.session.log(f"{self.name}: model call failed ({str(failure)[:300]}); no time left to wait {wait}s")
        raise OutOfTime(str(failure)[:300]) from failure
      await self.session.log(f"{self.name}: model call failed ({str(failure)[:300]}); again in {wait}s")
      await asyncio.sleep(wait)

  async def remedy(self, error: str) -> bool:
    if CONTEXT_FULL.search(error):
      sent, measured = self.max_output, self.learn_context(error)
      if measured and self.room() >= MIN_OUTPUT and self.output_limit() < sent:
        return True
      return bool(
          await self.compact(force=True)
          or (not measured and self.output_limit() < sent)
          or self.cut_unread()
      )
    return (
        self.drop_images(error)
        or self.use_responses(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error)
    )

  def drop_images(self, error: str) -> bool:
    """A text-only model refused image content: replace the images with a note and stop offering the tool."""
    images = [m for m in self.messages if is_image_message(m)]
    if not images or not NO_VISION.search(error):
      return False
    for m in images:
      m["content"] = (
          text_of(m["content"]) + "\n[this model cannot view images; analyze the file with python3 instead"
          " (PIL/numpy pixel statistics, OCR if available)]"
      )
    self.ws.vision = False
    self.drop_tool("view_image")
    return True

  def use_responses(self, error: str) -> bool:
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = self.ws.quirks["responses"] = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    if self.token_limit != "max_completion_tokens" or "max_completion_tokens" not in error or not UNSUPPORTED.search(error):
      return False
    self.token_limit = self.ws.quirks["token_limit"] = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    if not self.effort or not re.search(r"reasoning[._]effort", error):
      return False
    self.effort = self.ws.quirks["effort"] = {}
    return True

  def shrink_output(self, error: str) -> bool:
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed )?(?:number of )?(?:output|completion)"
        r" tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = self.ws.quirks["output_ceiling"] = new
    return True

  def learn_context(self, error: str) -> bool:
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.prompt_tokens = int(next(g for g in prompt.groups() if g))
    return bool(prompt and self.context_window)

  def room(self) -> int | None:
    return self.context_window - self.prompt_tokens - CONTEXT_MARGIN if self.context_window else None

  def output_limit(self) -> int:
    room = self.room()
    return self.output_ceiling if room is None else max(MIN_OUTPUT, min(self.output_ceiling, room))

  def compact_at(self) -> int:
    if not self.context_window:
      return COMPACT_AT_TOKENS
    room = min(self.output_ceiling, self.context_window // 2)
    return max(self.context_window // 4, min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN))

  def estimate_prompt_tokens(self) -> int:
    total = 0
    for m in self.messages:
      if is_image_message(m):
        total += 1600 * sum(1 for p in m["content"] if p.get("type") == "image_url") + len(text_of(m["content"])) // 4
      else:
        total += len(json.dumps({k: v for k, v in m.items() if k != "output_items"})) // 4
    return total

  async def stream(self, messages: list[dict[str, Any]], tool_choice: str, reserve: float, head: str | None = None) -> Reply:
    left = self.session.time_left()
    self.max_output = self.output_limit()
    reply = Reply()

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice)
        return
      stream = await client.chat.completions.create(
          model=MODEL,
          messages=marked(messages),
          **({"tools": self.tools, "tool_choice": tool_choice} if self.tools else {}),
          stream=True,
          stream_options={"include_usage": True},
          **self.effort,
          **{self.token_limit: self.max_output},
      )
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None) or ""
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    try:
      await asyncio.wait_for(read(), None if left is None else max(1, left - reserve))
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None and self.final:
        self.session.final_message = visible(head + reply.text) or self.session.final_message
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(stream_error(said), StreamCut):
        raise
      raise StreamBadRequest(said["message"]) from exc
    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      call["name"] = call["name"].split("<|")[0].strip()
    self.calls += 1
    return reply

  async def respond(self, reply: Reply, messages: list[dict[str, Any]], tool_choice: str) -> None:
    effort = self.effort.get("reasoning_effort")
    stream = await client.responses.create(
        model=MODEL,
        input=response_input(messages),
        **({"tools": [{"type": "function", **t["function"], "strict": False} for t in self.tools],
            "tool_choice": tool_choice} if self.tools else {}),
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(getattr(getattr(event, "response", None), "error", None) or event)
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def record(self, reply: Reply) -> None:
    if reply.usage is None:
      self.prompt_tokens = self.estimate_prompt_tokens()
      self.ws.spent += self.prompt_tokens + (len(reply.text) + len(reply.reasoning)) // 4
      return
    self.prompt_tokens = reply.usage.prompt_tokens or 0
    await self.report(reply)

  async def report(self, reply: Reply) -> None:
    usage = reply.usage
    if usage is None:
      return
    cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0
    self.ws.spent += (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
    self.used += (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
    await self.session.usage(MODEL, usage.prompt_tokens or 0, usage.completion_tokens or 0, cached)

  # ---- tools ---------------------------------------------------------------

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    await self.session.log(f"{self.name}: {name} {json.dumps(args)[:400]}")
    result = await self.call_tool(name, args)
    if result.startswith("error:"):
      await self.session.log(f"{self.name}: {name} failed (arguments {sorted(args)}): {result[:300]}")
    return result

  async def call_tool(self, name: str, args: dict[str, Any]) -> str:
    if not self.has_tool(name) and name not in self.ws.mcp:
      return f"error: there is no tool named {name} in this step"
    try:
      if name == "mcp_call":
        name, args = str(args.get("tool", "")), args.get("arguments") or {}
        args = json.loads(args) if isinstance(args, str) else args
        if name not in self.ws.mcp:
          return f"error: no tool named {name!r}; use mcp_find"
      if name in self.ws.mcp:
        server, t = self.ws.mcp[name]
        return clip(await server.call(t["name"], args))
      if name == "mcp_find":
        return self.ws.find_mcp(str(args.get("query", "")))
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "inspect": self.inspect,
          "view_image": self.view_image,
          "search_docs": self.search_docs,
          "plan_status": self.plan_status,
          "check_files": self.check_files,
          "ask_researcher": self.ask_researcher,
      }.get(name)
      return clip(await handler(**args)) if handler else f"error: there is no tool named {name}"
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  def path(self, path: str) -> str:
    return path if path.startswith("/") else posixpath.join(self.session.workdir, path)

  async def search_docs(self, query: str, k: int = 8, path: str = "") -> str:
    k = max(1, min(15, int(k or 8)))
    return await self.ws.search(str(query), k, str(path or ""))

  async def check_files(self) -> str:
    return (await self.ws.check())["text"]

  async def plan_status(self, step_id: str, status: str, note: str = "") -> str:
    for step in self.ws.steps:
      if step["id"].lower() == str(step_id).lower():
        step["status"], step["note"] = str(status), str(note)[:200]
        return engine.render_steps(self.ws.steps)
    return f"error: no step {step_id!r}; the steps are {', '.join(s['id'] for s in self.ws.steps)}"

  async def ask_researcher(self, question: str) -> str:
    fmt = dict(workdir=self.session.workdir)
    researcher = Agent(
        self.ws, engine.RESEARCHER_SYSTEM.format(**fmt), str(question)[:2000],
        role_tools(self.ws, write=False), self.until, name="researcher", tokens_until=self.tokens_until,
        max_calls=RESEARCH_CALLS, cap_tokens=RESEARCH_TOKENS,
        wrap_up="Stop searching and answer now with what you found, each fact with its source.",
    )
    t0 = self.session.time_left()
    answer = await researcher.run()
    await metric(self.session, phase="researcher", calls=researcher.calls, tokens=researcher.used,
                 seconds=None if t0 is None else round(t0 - (self.session.time_left() or 0)))
    return answer or "The researcher could not find an answer in the files."

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.until)))
    result = await self.session.exec(command, taskbridge.positive_int(timeout_sec, 120, cap))
    note = " (timed out)" if result.get("timed_out") else ""
    return f"exit code {result['exit_code']}{note}\n{result['output'] or '(no output)'}"

  async def read_file(self, path: str) -> str:
    data = await self.session.read_file(self.path(path))
    if b"\0" in data[:8192]:
      ext = posixpath.splitext(path)[1].lower()
      hint = "view_image" if ext in IMAGE_TYPES else "inspect"
      return f"{path} is a binary file ({len(data)} bytes); use {hint}, or bash (python3, unzip -l, ...)"
    return data.decode("utf-8", "replace") or "(empty file)"

  async def write_file(self, path: str = "", content: str | None = None, append: bool = False,
                       **other: Any) -> str:
    path = path or next((str(other[k]) for k in PATH_ALIASES if other.get(k)), "")
    if not isinstance(content, str):
      return "error: write_file needs path and content; nothing was written"
    if not path and "autopath" in PHASES:
      placed = await self.place_pathless(content)
      if placed:
        return placed
    if not path:  # keep the text, so a long script is not sent (and billed) again
      self.unsaved += 1
      base = posixpath.dirname(self.ws.tools_path) if self.ws.tools_path else "/tmp/.ple"
      kept = f"{base}/unsaved_{self.name}_{self.unsaved}.txt"
      await self.session.write_file(kept, content)
      return (f"error: write_file was called without a path. Your {len(content)} characters are kept in {kept}:"
              f" do not send them again, move the file with bash (mv {kept} <the path you meant>).")
    size = await self.session.write_file(self.path(path), content, append=bool(append))
    return f"{path} now holds {size} bytes"

  async def place_pathless(self, content: str) -> str:
    """'autopath': write text sent without a path to the one missing deliverable of its kind; a script with no such
    deliverable is saved as a build script in the task folder. Returns the tool result, or "" to keep the text."""
    head = content.lstrip()[:400]
    if SCRIPT_RE.match(content):
      kind = "python"
    elif head.count("\n") >= 1 and "," in head.split("\n", 1)[0] and not head.startswith("#"):
      kind = "table"
    else:
      kind = "text"
    missing = [p for p in await self.ws.missing_targets() if p.lower().endswith(TEXT_KINDS[kind])]
    if len(missing) == 1:
      dest, why = missing[0], "the only missing deliverable of this kind"
    elif kind == "python":
      self.unsaved += 1
      dest, why = posixpath.join(self.ws.task_dir(), f"build_{self.name}_{self.unsaved}.py"), "a build script"
    else:
      return ""
    await self.session.exec(f"mkdir -p {shlex.quote(posixpath.dirname(dest))}", timeout_sec=30)
    size = await self.session.write_file(dest, content)
    await metric(self.session, phase="autopath", kind=kind, deliverable=dest in missing, calls=self.calls)
    run = f" Run it with: python3 {dest}" if kind == "python" else ""
    return (f"write_file had no path, so the text was written to {dest} ({why}; {size} bytes). Do not send it again;"
            f" change it with edit_file on that path.{run}")

  async def edit_file(self, path: str, old_text: str, new_text: str, replace_all: bool = False) -> str:
    text = (await self.session.read_file(self.path(path))).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return f"error: old_text occurs {count} times in {path}; add context to make it unique, or set replace_all"
    await self.session.write_file(self.path(path), text.replace(old_text, new_text, -1 if replace_all else 1))
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  async def inspect(self, path: str, args: str = "") -> str:
    extra = shlex.split(args or "")
    return await self.ws.run_tools("inspect", self.path(path), *extra, timeout=180)

  async def view_image(self, path: str) -> str:
    if not self.ws.vision:
      return "error: this model cannot view images; analyze the file with python3 instead"
    full = self.path(path)
    ext = posixpath.splitext(full)[1].lower()
    if ext not in IMAGE_TYPES:
      return f"error: {path} is not a PNG/JPEG/GIF/WebP image; for PDF drawings use inspect, or render a page to PNG with python3"
    data = await self.session.read_file(full)
    mime, note = IMAGE_TYPES[ext], ""
    try:
      from PIL import Image  # type: ignore

      img = Image.open(io.BytesIO(data))
      w, h = img.size
      scale = min(1.0, IMAGE_MAX_SIDE / max(w, h))
      if scale < 1.0 or len(data) > IMAGE_MAX_BYTES or ext == ".webp":
        img = img.convert("RGB").resize((max(1, int(w * scale)), max(1, int(h * scale))))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        data, mime = buf.getvalue(), "image/png"
        note = f" (downscaled from {w}x{h} to {img.size[0]}x{img.size[1]})"
      dims = f"{w}x{h}"
    except Exception as exc:  # pylint: disable=broad-except
      dims = f"? ({type(exc).__name__})"
    if len(data) > IMAGE_MAX_BYTES * 2:
      return f"error: {path} is {len(data)} bytes, too large to send; downscale it with python3 (PIL) first"
    url = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    self.pending_images.append({
        "role": "user",
        "content": [
            {"type": "text", "text": f"Image {path} ({dims}{note}):"},
            {"type": "image_url", "image_url": {"url": url, "detail": "high"}},
        ],
    })
    return f"image {path} ({dims}{note}) is attached below this result"

  # ---- context management --------------------------------------------------

  def unread(self) -> list[dict[str, Any]]:
    last = max((n for n, m in enumerate(self.messages) if m["role"] == "assistant"), default=0)
    return [m for m in self.messages[last:] if m["role"] == "tool"]

  async def compact(self, force: bool = False) -> bool:
    unread = {id(m) for m in self.unread()}
    cuts = []
    # 1. old images first: each is worth about 1,600 tokens and is rarely needed twice
    images = [m for m in self.messages if is_image_message(m)]
    for m in images[:-KEEP_RECENT_IMAGES] if not force else images:
      m["content"] = text_of(m["content"]) + "\n[image removed to save context; view it again if needed]"
      cuts.append("image")
    results = [(n, m) for n, m in enumerate(self.messages) if m["role"] == "tool"]
    size = max(self.estimate_prompt_tokens(), self.prompt_tokens if force else 0)
    for n, m in results if force else results[:-KEEP_RECENT_RESULTS]:
      if force and self.context_window and size <= self.compact_at():
        break
      if len(m["content"]) > 600 and id(m) not in unread:
        size -= (len(m["content"]) - 400) // 4
        m["content"] = m["content"][:400] + "\n[... removed to save context; run the tool again if needed ...]"
        cuts.append(n)
    if cuts:
      await self.session.log(f"{self.name}: context: cut {len(cuts)} old tool results/images")
      self.prompt_tokens = self.estimate_prompt_tokens()
      if not force or not self.context_window or self.prompt_tokens <= self.compact_at():
        return True
    cut = len(self.messages) - 6
    while cut > 3 and self.messages[cut]["role"] == "tool":
      cut -= 1
    if cut < 10:
      return bool(cuts)
    try:
      notes = await self.stream(
          self.messages[:cut] + [{"role": "user", "content": SUMMARY_PROMPT}], "none", self.until
      )
    except (openai.APIError, StreamCut, asyncio.TimeoutError) as exc:
      await self.session.log(f"{self.name}: context: notes failed ({str(exc)[:200] or 'out of time'})")
      return bool(cuts)
    await self.report(notes)
    if notes.finish is None or not visible(notes.text):
      await self.session.log(f"{self.name}: context: the notes came back empty or cut, so the turns are kept")
      return bool(cuts)
    text = visible(notes.text)
    if notes.finish == "length":
      text += "\n[the notes were cut off at the output limit]"
    self.messages = (
        self.messages[:2]
        + [{"role": "user", "content": "Your notes on the work so far (earlier turns were removed to save context):\n" + text}]
        + self.messages[cut:]
    )
    await self.session.log(f"{self.name}: context: replaced {cut - 2} messages with notes")
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True

  def cut_unread(self) -> bool:
    unread = [m for m in self.unread() if len(m["content"]) > 2 * UNREAD_KEEP]
    if not unread:
      return False
    share = None
    if self.context_window:
      rest = self.estimate_prompt_tokens() - sum(len(m["content"]) for m in unread) // 4
      share = (self.compact_at() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True


# ---- orchestration ----------------------------------------------------------


def role_tools(ws: Workspace, write: bool, research: bool = False) -> list[dict[str, Any]]:
  tools = [BASH_TOOL, READ_TOOL]
  if write:
    tools += [WRITE_TOOL, EDIT_TOOL]
  if ws.tools_path:
    tools.append(INSPECT_TOOL)
  if ws.vision:
    tools.append(VIEW_IMAGE_TOOL)
  if ws.indexed:
    tools.append(SEARCH_TOOL)
  if write and ws.steps:
    tools.append(PLAN_STATUS_TOOL)
  if write and ws.tools_path and ("gate" in PHASES or "early" in PHASES):
    tools.append(CHECK_TOOL)
  if research:
    tools.append(RESEARCH_TOOL)
  tools += ws.mcp_functions
  return tools


def conform_lines(output: str) -> tuple[list[str], int]:
  """(FAIL lines, number of PASS lines) of a conformance script's output."""
  lines = [l.strip() for l in output.splitlines()]
  return [l for l in lines if l.startswith("FAIL ")], sum(l.startswith("PASS ") for l in lines)


def conform_groups(fails: list[str], rules: int = 12, each: int = 2) -> tuple[str, int]:
  """The failures grouped by rule (the text before the first '|'), numbered, with a count and the first lines."""
  groups: dict[str, list[str]] = {}
  for line in fails:
    groups.setdefault(line[5:].split("|")[0].strip()[:80], []).append(line)
  out = []
  for i, (rule, lines) in enumerate(sorted(groups.items(), key=lambda kv: -len(kv[1]))[:rules], 1):
    out.append(f"{i}. {rule}: {len(lines)} items fail")
    out += [f"   {clip(l, 300)}" for l in lines[:each]]
  return "\n".join(out), len(groups)


async def conform(ws: "Workspace", worker: "Agent", summary: str, reqs_path: str, finish_margin: float,
                  token_margin: int, has_time) -> str:
  """'conform': checker writes the test script; the harness runs it, the worker repairs, the harness runs it again."""
  session = ws.session
  script = f"{posixpath.dirname(ws.tools_path)}/conform.py"
  targets = await ws.ensure_targets()
  if not targets:
    return summary
  await ws.snapshot("save", "conform")
  before_prints = await ws.prints(targets)
  reqs = (f"Requirement list read from the governing documents (may be incomplete): {reqs_path} (columns document,"
          " clause, requirement, value, unit, applies_to)\n") if reqs_path else ""
  left = ws.tokens_left()
  checker = Agent(
      ws, CONFORM_SYSTEM.format(workdir=session.workdir, script=script, targets=", ".join(targets[:12]), reqs=reqs),
      f"## Task\n{session.instruction}\n\nWrite and run the test script now.",
      role_tools(ws, write=False) + [WRITE_TOOL], finish_margin, name="checker",
      tokens_until=max(token_margin, (left or 0) - CONFORM_TOKENS) if TOKEN_BUDGET else 0,
      max_calls=CONFORM_CALLS, cap_tokens=CONFORM_TOKENS,
      wrap_up="Stop now: make sure the script runs to the end and reply with its path.")
  await checker.run()
  if await ws.prints(targets) != before_prints:  # the checker must not touch the deliverables
    await ws.snapshot("restore", "conform")
  try:
    code = await session.read_file(script)
  except Exception:  # pylint: disable=broad-except
    code = b""
  if not code.strip():
    await metric(session, phase="conform", skipped="no script", calls=checker.calls, tokens=checker.used)
    return summary

  async def run() -> tuple[list[str], int, str]:
    await session.write_file(script, code)  # the checker's script, not an edited one
    res = await session.exec(f"cd {shlex.quote(session.workdir or '/tmp')} && python3 {shlex.quote(script)}", 300)
    fails, passes = conform_lines(res["output"] or "")
    return fails, passes, (res["output"] or "")[-400:]

  fails, passes, tail = await run()
  if not fails and not passes:
    await metric(session, phase="conform", skipped="script printed no result", calls=checker.calls,
                 tokens=checker.used, tail=tail[-200:])
    return summary
  base = await ws.check()
  for c in range(1, CONFORM_ROUNDS + 1):
    listed, groups = conform_groups(fails)
    await metric(session, phase=f"conform{c}", fails=len(fails), rules=groups, passes=passes,
                 calls=checker.calls, tokens=checker.used)
    if not fails or not has_time():
      break
    await session.log(f"conform {c}: " + listed[:1500])
    await ws.snapshot("save", "conform")
    kept = summary
    worker.until, worker.tokens_until = finish_margin, token_margin
    worker.messages.append({"role": "user", "content": CONFORM_PROMPT.format(
        script=script, n=len(fails), groups=groups, fails=listed)})
    summary = await worker.run() or summary
    after = await ws.check()
    now, passes, _ = await run()
    if after["n_errors"] > base["n_errors"] or set(after["missing"]) - set(base["missing"]) or len(now) > len(fails):
      await ws.snapshot("restore", "conform")
      await metric(session, phase="conform_end", fails=len(fails), rolled_back=True, fails_after=len(now),
                   check_errors=after["n_errors"])
      return kept
    fails = now
  else:
    await metric(session, phase="conform_end", fails=len(fails), rolled_back=False)
  return summary


async def metric(session: taskbridge.Session, **fields: Any) -> None:
  """One machine-readable line per phase for the offline analysis (analysis/classify.py reads 'metric {...}')."""
  await session.log("metric " + json.dumps(fields, default=str))


VERIFIER_CRITERIA_HEAD = VERIFIER_SYSTEM.split("\n\nIf everything holds")[0]  # + engine.CRITERIA_NOTE after format()


async def make_spec(ws: Workspace, task: str, until: float, tokens_until: int) -> engine.Spec:
  """P1: one tool-free call turns the task and the survey into a machine-readable specification."""
  agent = Agent(ws, engine.SPEC_SYSTEM, task, [], until, name="spec", tokens_until=tokens_until, max_calls=3,
                wrap_up="Reply now with the JSON object only.")
  spec = engine.parse_spec(await agent.run())
  if not spec.parsed and agent.calls < 3:
    agent.messages.append({"role": "user", "content": "That was not one valid JSON object. Reply with the JSON object only."})
    spec = engine.parse_spec(await agent.run())
  added = engine.merge_survey_paths(spec, ws.deliverable_paths)
  await metric(ws.session, phase="spec", parsed=spec.parsed, deliverables=len(spec.deliverables),
               hard=len(spec.hard_constraints), criteria=len(spec.acceptance), added_from_survey=len(added),
               risk=spec.risk, complexity=spec.complexity, ambiguity=spec.ambiguity, tokens=agent.used)
  return spec


async def extract_requirements(ws: Workspace, spec: engine.Spec | None, until: float, tokens_until: int) -> list[dict]:
  """'reqs': one tool-free call per part of the governing documents lists the requirements it states. The harness
  keeps only rows whose clause (and value) can be found in that text, and writes them to a file the worker reads."""
  manifest = await ws.extract_corpus()
  parts = manifest.get("parts") or []
  rows: list[dict] = []
  read = used = dropped = 0
  floor = max(tokens_until, (ws.tokens_left() or 0) - int(TOKEN_BUDGET * REQS_SHARE)) if TOKEN_BUDGET else 0
  objective = spec.objective if spec else ws.session.instruction[:600]
  for part in parts:
    left, tokens = ws.session.time_left(), ws.tokens_left()
    if (left is not None and left - until < 60) or (tokens is not None and tokens - floor < part["chars"] // 3 + 3000):
      break
    try:
      text = (await ws.session.read_file(part["path"])).decode("utf-8", "replace")
    except taskbridge.TaskError as exc:
      await ws.session.log(f"reqs: cannot read {part['path']}: {exc}")
      continue
    agent = Agent(ws, engine.REQS_SYSTEM, f"## The work\n{objective}\n\n## Documents\n{text}", [], until,
                  name=f"reqs{read}", tokens_until=floor, max_calls=1, wrap_up="Reply now with the JSON array only.")
    found = engine.parse_requirements(await agent.run(), text, part["docs"])
    read += 1
    used += agent.used
    rows += found["rows"]
    await ws.session.log(f"reqs part {read}/{len(parts)}: {len(found['rows'])} rows, {found['dropped']} dropped, {agent.used} tokens")
    dropped += found["dropped"]
  rows = engine.merge_requirements(rows)
  await metric(ws.session, phase="reqs", parts=len(parts), read=read, rows=len(rows), dropped=dropped, tokens=used,
               documents=len({r["document"] for r in rows}))
  return rows


async def solve(session: taskbridge.Session) -> str:
  print(
      f"task: workdir {session.workdir}, model {MODEL}, {len(session.mcp_servers)} MCP server(s), phases {sorted(PHASES)}",
      file=sys.stderr,
  )
  t_start = time.monotonic()
  ws = Workspace(session)
  await ws.setup()
  total = session.time_left()
  finish_margin = FINISH_MARGIN_SEC if total is None else min(FINISH_MARGIN_SEC, max(total, 0) / 4)

  def left_at(share: float) -> float:
    """Seconds left on the clock when `share` of the total time remains."""
    return finish_margin if total is None else max(finish_margin, total * share)

  # the wrap-up call of the last step must still be affordable: one compacted prompt plus a reply
  token_margin = min(TOKEN_BUDGET // 10, COMPACT_AT_TOKENS + 4000) if TOKEN_BUDGET else 0

  def tokens_at(share: float) -> int:
    """Tokens left in the budget when `share` of it remains (never less than the wrap-up margin)."""
    return max(token_margin, int(TOKEN_BUDGET * share)) if TOKEN_BUDGET else 0

  def time_for(until: float, tokens_until: int = 0, min_sec: float = MIN_STEP_SEC,
               min_tokens: int = MIN_STEP_TOKENS) -> bool:
    left, tokens = session.time_left(), ws.tokens_left()
    if tokens is not None and tokens - tokens_until < min_tokens:
      return False
    return left is None or left - until >= min_sec

  task = session.instruction
  n_files = 0
  if "survey" in PHASES:
    try:
      survey = await ws.survey()
      task = f"{task}\n\n{survey}"
      n_files = sum(int(n) for n in re.findall(r": (\d+) files, ", survey))
    except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
      await session.log(f"survey failed: {exc}")
  minutes = int(total / 60) if total else "unlimited"
  fmt = dict(workdir=session.workdir, mcp=ws.mcp_note)

  # ---- P1: document index and task specification
  if "index" in PHASES and ws.tools_path:
    t0 = time.monotonic()
    note = await ws.build_index()
    await session.log(f"index: {note[:600]}")
    await metric(session, phase="index", ok=ws.indexed, seconds=round(time.monotonic() - t0))
  spec = None
  # the specification is one cheap call: it gets its share of the clock, but never less than SPEC_MIN_SEC, so a
  # slow survey or index on a short clock does not skip it
  left_now = session.time_left()
  spec_until = left_at(1 - PLAN_SHARE / 2) if left_now is None else min(
      left_at(1 - PLAN_SHARE / 2), max(finish_margin, left_now - SPEC_MIN_SEC))
  spec_tokens = tokens_at(1 - PLAN_SHARE / 2)
  if "spec" in PHASES and time_for(spec_until, spec_tokens, 60, 15000):
    spec = await make_spec(ws, task, spec_until, spec_tokens)
    ws.spec = spec
    await session.log(engine.render_spec(spec)[:3000])

  # ---- P3: strategy (route) chosen from the specification
  rounds_max, do_plan, do_assure = MAX_FIX_ROUNDS, "plan" in PHASES, "assure" in PHASES
  if "route" in PHASES:
    route = engine.choose_route(spec or engine.Spec(), n_files, ROUTE, MAX_FIX_ROUNDS)
    rounds_max, do_plan, do_assure = route.verify_rounds, do_plan and route.plan, do_assure and route.assure
    await session.log(f"route: {route.name} ({route.why})")
    await metric(session, phase="route", route=route.name, score=round(route.score, 2), plan=do_plan,
                 verify_rounds=rounds_max, assure=do_assure)

  # ---- P2: context check and context pack
  context_note = pack = ""
  if "validate" in PHASES and ws.indexed:
    report = await ws.context_report(spec)
    context_note = engine.CONTEXT_CHECK_NOTE.format(report=clip(report, 6000))
    await metric(session, phase="validate", chars=len(report), families=report.count("- latest:"),
                 flagged=len(engine.section_items(report, "Documents marked")),
                 missing=len(engine.section_items(report, "Files the task names")),
                 conflicts=len(engine.section_items(report, "Possible conflicts")))
  docmap_note = ""
  if "docmap" in PHASES and ws.indexed:
    text = await ws.docmap()
    if text:
      docmap_note = ("## Document map (every indexed document; the whole map is the file "
                     f"{posixpath.dirname(ws.tools_path)}/docmap.md)\n" + text)
      await metric(session, phase="docmap", documents=text.count("\n- "), chars=len(text))
  if "pack" in PHASES and ws.indexed and spec:
    v2 = "pack2" in PHASES
    queries = engine.pack_queries(spec, extended=v2)

    async def retrieve(qs: list[tuple[str, float]]) -> list[dict[str, Any]]:
      found = []
      for (q, imp), hits in zip(qs, await ws.search_many([q for q, _ in qs], 5, fresh=v2)):
        for h, rel in zip(hits, engine.log2_norm([h["score"] for h in hits])):
          found.append({**h, "relevance": rel, "importance": imp, "query": q})
      return found

    items = await retrieve(queries)
    share = PACK_DOC_SHARE if v2 else 0.0
    chosen = engine.select_context(items, PACK_TOKENS, CONTEXT_WEIGHTS, doc_share=share)
    refs = engine.reference_queries(chosen, [q for q, _ in queries]) if v2 else []
    if refs:
      items += await retrieve(refs)
      chosen = engine.select_context(items, PACK_TOKENS, CONTEXT_WEIGHTS, doc_share=share)
    pack = engine.render_pack(chosen)
    await metric(session, phase="pack", queries=len(queries), candidates=len(items), chosen=len(chosen),
                 tokens=len(pack) // 4, refs=len(refs), documents=len({c.get("path") for c in chosen}))

  # ---- requirement register from the governing documents
  reqs_note = reqs_path = ""
  reqs_spent = 0  # the planning steps' token floors move down by this, or the extraction would leave them nothing
  if "reqs" in PHASES and ws.indexed and time_for(left_at(1 - PLAN_SHARE), tokens_at(1 - PLAN_SHARE - REQS_SHARE)):
    before = ws.spent
    reqs = await extract_requirements(ws, spec, left_at(1 - PLAN_SHARE), tokens_at(1 - PLAN_SHARE - REQS_SHARE))
    reqs_spent = ws.spent - before
    if reqs:
      path = f"{posixpath.dirname(ws.tools_path or TOOLS_DIR + '/x')}/requirements.csv"
      await session.write_file(path, engine.requirements_csv(reqs))
      reqs_note = engine.render_requirements(reqs, path, REQS_SHOW_CHARS)
      reqs_path = path

  spec_text = engine.render_spec(spec) if spec else ""
  methods = engine.method_notes(spec) if spec and "route" in PHASES else ""
  wants_register = "register" in PHASES and asks_register(session.instruction)
  register_note = REGISTER_NOTE if wants_register else ""
  enriched = "\n\n".join(x for x in (task, spec_text, context_note, docmap_note, reqs_note, register_note, methods,
                                     pack) if x)

  # ---- planning, with design assurance (gate 1)
  plan = plan_text = design_note = ""
  left_now = session.time_left()
  plan_until = left_at(1 - PLAN_SHARE) if left_now is None else min(
      left_at(1 - PLAN_SHARE), max(finish_margin, left_now - PLAN_MIN_SEC))
  def plan_floor(shares: float) -> int:
    floor = tokens_at(1 - shares * PLAN_SHARE)
    return max(token_margin, floor - reqs_spent) if TOKEN_BUDGET else 0

  if do_plan and time_for(plan_until, plan_floor(1)):
    planner = Agent(
        ws, PLANNER_SYSTEM.format(**fmt) + (engine.STEPS_NOTE if "steps" in PHASES else ""), enriched,
        role_tools(ws, write=False), plan_until, name="planner",
        tokens_until=plan_floor(1),
        wrap_up="Stop inspecting and reply now with the deliverable contract from what you have seen so far; mark"
        " anything you could not check as 'to confirm'.",
    )
    plan = await planner.run()
    await session.log(f"plan ({planner.calls} calls): {plan[:1500]}")
    if do_assure and plan and time_for(left_at(1 - 1.5 * PLAN_SHARE), plan_floor(1.5)):
      for attempt in (1, 2):
        design = await assure(ws, engine.ASSURE_DESIGN_SYSTEM, f"## Task\n{session.instruction}\n\n{spec_text}\n\n## Plan\n{plan}",
                              [], left_at(1 - 1.5 * PLAN_SHARE), plan_floor(1.5), f"design{attempt}")
        problems = engine.blockers(design)
        if design["decision"] != "REJECTED" or not problems:
          break
        if attempt == 2 or not time_for(left_at(1 - 2 * PLAN_SHARE), plan_floor(2)):
          design_note = ("## Unresolved design-review issues\nAn assurance review found these critical issues in the plan."
                         " Resolve them; any you cannot resolve must be stated plainly in the deliverable and your summary:\n"
                         + "\n".join(f"- {b}" for b in problems))
          break
        planner.until, planner.tokens_until = left_at(1 - 2 * PLAN_SHARE), plan_floor(2)
        planner.messages.append({"role": "user", "content": (
            "An independent assurance review of your plan found critical problems:\n" + "\n".join(f"- {b}" for b in problems)
            + "\nRevise the whole contract to fix them, and reply with the complete revised contract.")})
        plan = await planner.run() or plan
    if "steps" in PHASES:
      ws.steps = engine.parse_steps(plan)
      await metric(session, phase="steps", steps=len(ws.steps))
    plan_text = re.sub(r"```json.*?```", "", plan, flags=re.S).strip() if ws.steps else plan

  checks = "verify" in PHASES or "audit" in PHASES
  worker_task = "\n\n".join(x for x in (
      enriched, f"## Deliverable contract (from the planner)\n{plan_text}" if plan_text else "",
      engine.render_steps(ws.steps), design_note) if x)
  worker = Agent(
      ws,
      WORKER_SYSTEM.format(
          **fmt,
          vision_note=VISION_NOTE if ws.vision else "",
          plan_note=PLAN_NOTE if plan else "",
          minutes=minutes,
          rules=ENGINEERING_RULES,
      ) + (COMPUTED_NOTE if "computed" in PHASES else ""),
      worker_task,
      role_tools(ws, write=True, research="research" in PHASES),
      left_at(CHECK_SHARE) if checks else finish_margin,
      final=True,
      name="worker",
      tokens_until=tokens_at(CHECK_SHARE) if checks else token_margin,
  )
  worker.register = wants_register
  if "guard" in PHASES:
    worker.guard_marks = sorted(GUARD_AT)
    worker.guard_stop = GUARD_STOP
    worker.guard = True
    worker.early = "early" in PHASES
    worker.ifc = "ifc" in PHASES
    worker.draft = "draft" in PHASES
  if "guard" in PHASES or "autopack" in PHASES:
    await ws.fingerprint_targets()
  summary = await worker.run()
  await session.log(f"worker done ({worker.calls} calls)")
  await metric(session, phase="work", calls=worker.calls, tokens=worker.used)

  # ---- delivery gate: the worker's "done" is accepted only when the deterministic file checks find no error
  if "gate" in PHASES:
    previous: list[str] | None = None
    stuck = 0
    for g in range(1, GATE_ROUNDS + 1):
      if not time_for(finish_margin, token_margin):
        break
      gate = await ws.check()
      if wants_register:
        thin = await ws.register_gate()
        if thin:
          gate["errors"].append(thin)
          gate["n_errors"] += 1
      same = previous is not None and set(gate["errors"]) == set(previous)
      stuck = stuck + 1 if same else 0
      await metric(session, phase=f"gate{g}", errors=gate["n_errors"], warnings=gate["n_warnings"], stuck=stuck)
      if not gate["errors"] or stuck >= 2:
        break
      await session.log(f"gate {g}: " + "; ".join(gate["errors"][:8])[:1500])
      worker.until, worker.tokens_until = finish_margin, token_margin
      worker.messages.append({"role": "user", "content": GATE_PROMPT.format(
          n=gate["n_errors"], before=f", {len(previous)} at the previous check" if previous is not None else "",
          errors="\n".join(f"{i}. {clip(e, 900)}" for i, e in enumerate(gate["errors"][:12], 1)),
          warnings=("\nAlso check:\n" + "\n".join(f"- {w}" for w in gate["warnings"][:6])) if gate["warnings"] else "",
          stuck=GATE_STUCK if same else "")})
      previous = gate["errors"]
      summary = await worker.run() or summary

  # ---- conformance: an independent test script on the delivered files, failures back to the worker
  if "conform" in PHASES and ws.tools_path and time_for(finish_margin, token_margin) and (
      not TOKEN_BUDGET or (ws.tokens_left() or 0) > max(3 * token_margin, TOKEN_BUDGET // 6)):
    summary = await conform(ws, worker, summary, reqs_path, finish_margin, token_margin,
                            lambda: time_for(finish_margin, token_margin))

  # ---- verification (P5: deterministic checks + per-criterion evidence), with rollback (P4)
  rounds = 0
  recheck = (RECHECK_NOTE + (f"\n\n{reqs_note}" if reqs_note else "")) if "recheck" in PHASES else ""
  if "verify" in PHASES:
    for rounds in range(1, rounds_max + 1):
      if not time_for(left_at(CHECK_SHARE / 2), tokens_at(CHECK_SHARE / 2)):
        break
      check = await ws.check() if "checks" in PHASES else None
      if check is not None:
        review = (f"## Task\n{session.instruction}\n\n{spec_text}\n\n## Plan\n{plan_text or '(none)'}\n\n"
                  f"## The engineer's summary\n{summary}\n\n## Deterministic file checks (by the harness)\n{check['text']}")
        system = VERIFIER_CRITERIA_HEAD.format(**fmt) + recheck + engine.CRITERIA_NOTE
      else:
        review = f"## Task\n{session.instruction}\n\n## Plan\n{plan or '(none)'}\n\n## The engineer's summary\n{summary}"
        head, sep, tail = VERIFIER_SYSTEM.format(**fmt).partition("\n\nIf everything holds")
        system = head + recheck + sep + tail
      verifier = Agent(
          ws, system, review, role_tools(ws, write=False), left_at(CHECK_SHARE / 2), name=f"verifier{rounds}",
          tokens_until=tokens_at(CHECK_SHARE / 2),
          wrap_up=("Stop checking and reply now with the JSON verdict for what you have checked so far."
                   if check is not None else "Stop checking and reply now with the numbered list of gaps you have"
                   " found so far, or the single word PASS if you found none."),
      )
      verdict_text = await verifier.run()
      await session.log(f"verifier {rounds} ({verifier.calls} calls): {verdict_text[:1500]}")
      if check is not None:
        verdict = engine.parse_criteria(verdict_text)
        gaps = engine.criteria_gaps(verdict, check["errors"])
        counts = {s: sum(c["status"] == s for c in verdict["criteria"]) for s in engine.STATUSES}
        await metric(session, phase=f"verify{rounds}", overall=verdict["overall"], parsed=verdict["parsed"],
                     check_errors=check["n_errors"], check_warnings=check["n_warnings"], calls=verifier.calls,
                     tokens=verifier.used, **counts)
        done = verdict["overall"] == "PASS" and not check["errors"]
      else:
        gaps = verdict_text
        done = verdict_text.strip("*_.# \r\n\t").upper() == "PASS"  # no reply is no verdict, not a PASS
        await metric(session, phase=f"verify{rounds}",
                     overall="PASS" if done else "gaps" if verdict_text.strip() else "none", calls=verifier.calls,
                     tokens=verifier.used)
      if done or not gaps.strip() or not time_for(finish_margin, token_margin):
        break
      before = None
      if "snapshot" in PHASES:
        await ws.snapshot("save", f"round{rounds}")
        before = check if check is not None else await ws.check()
      summary_before = summary
      worker.until, worker.tokens_until = finish_margin, token_margin
      worker.messages.append({
          "role": "user",
          "content": (
              "An independent reviewer checked your files and found these gaps:\n"
              f"{gaps}\n\nFix them in order (deliverables and hard constraints first), re-open each fixed file to"
              " confirm, then reply with your updated summary."
          ),
      })
      summary = await worker.run() or summary
      if before is not None:
        after = await ws.check()
        lost = sorted(set(after["missing"]) - set(before["missing"]))  # a deliverable that existed is gone
        rolled = after["n_errors"] > before["n_errors"] or bool(lost)
        if rolled:
          await ws.snapshot("restore", f"round{rounds}")
          summary = summary_before
          worker.messages.append({"role": "user", "content": (
              f"The harness restored the deliverables to their state before this fix round: your changes"
              + (f" removed {', '.join(lost)} and" if lost else "")
              + f" left {after['n_errors']} file-check errors against {before['n_errors']} before ("
              + "; ".join(after["errors"][:5]) + "). Do not repeat those changes.")})
        await metric(session, phase=f"fix{rounds}", errors_before=before["n_errors"], errors_after=after["n_errors"],
                     lost=len(lost), rolled_back=rolled)

  # ---- deterministic audit (+ file checks when enabled)
  if "audit" in PHASES and time_for(finish_margin, token_margin):
    try:
      gaps = await ws.audit()
    except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
      gaps = ""
      await session.log(f"audit failed: {exc}")
    if "checks" in PHASES:
      final_check = await ws.check()
      if final_check["errors"]:
        gaps = "\n".join(x for x in (gaps, *(f"- {e}" for e in final_check["errors"][:15])) if x)
    if gaps:
      await session.log(f"audit gaps:\n{gaps}")
      worker.until, worker.tokens_until = finish_margin, token_margin
      worker.messages.append({
          "role": "user",
          "content": (
              "A final automated check of the deliverable paths named in the task found:\n"
              f"{gaps}\n\nIf a path is genuinely required by the task, create it now at exactly that path (a complete"
              " file, not a placeholder). If the task does not require it, say so. Then reply with your final summary."
          ),
      })
      summary = await worker.run() or summary
    await metric(session, phase="audit", gaps=gaps.count("\n") + 1 if gaps else 0)

  # ---- improvement pass on the objective, kept only if the file checks do not get worse
  if "improve" in PHASES and time_for(finish_margin, token_margin) and (
      not TOKEN_BUDGET or (ws.tokens_left() or 0) > max(2 * token_margin, TOKEN_BUDGET // 5)):
    before = await ws.check()
    if not before["errors"]:
      await ws.snapshot("save", "improve")
      summary_before = summary
      worker.until, worker.tokens_until = finish_margin, max(token_margin, (ws.tokens_left() or 0) - TOKEN_BUDGET // 4)
      worker.messages.append({"role": "user", "content": IMPROVE_PROMPT})
      summary = await worker.run() or summary
      after = await ws.check()
      rolled = after["n_errors"] > 0 or bool(set(after["missing"]) - set(before["missing"]))
      if rolled:
        await ws.snapshot("restore", "improve")
        summary = summary_before
      await metric(session, phase="improve", errors_after=after["n_errors"], rolled_back=rolled)
    else:
      await metric(session, phase="improve", skipped="file check errors", errors=before["n_errors"])

  # ---- pre-score: estimate the grade with the competition's formula; one improvement round below the target
  if "prescore" in PHASES and time_for(finish_margin, token_margin):
    summary = await prescore(ws, worker, summary, finish_margin, token_margin,
                             lambda: time_for(finish_margin, token_margin))

  # ---- final engineering assurance (gate 3), with one corrective round on a critical failure
  if do_assure and time_for(finish_margin, token_margin):
    check = await ws.check()
    review = (f"## Task\n{session.instruction}\n\n{spec_text}\n\n## Plan\n{plan_text or '(none)'}\n\n"
              f"## The engineer's summary\n{summary}\n\n## Deterministic file checks (by the harness)\n{check['text']}")
    final_until = left_at(CHECK_SHARE / 4)
    final = await assure(ws, engine.ASSURE_FINAL_HEAD.format(**fmt) + engine.ASSURE_FORMAT, review, role_tools(ws, write=False),
                         final_until, max(token_margin, tokens_at(CHECK_SHARE / 4)), "final")
    problems = engine.blockers(final)
    if final["decision"] == "REJECTED" and problems and time_for(finish_margin, token_margin):
      worker.until, worker.tokens_until = finish_margin, token_margin
      worker.messages.append({"role": "user", "content": (
          "A final engineering assurance review rejected the work for these reasons:\n"
          + "\n".join(f"- {b}" for b in problems)
          + "\nFix what you can in the files now. Anything you cannot fix must be stated plainly in the deliverable"
          " and in your summary. Then reply with your final summary.")})
      summary = await worker.run() or summary
      await metric(session, phase="assure_fix", blockers=len(problems))
    if ASSURE_REPORT == "final" and summary:
      summary = f"{summary}\n\n{engine.render_assurance(final, 'Engineering assurance (harness review)')}"
      session.final_message = summary

  if "autopack" in PHASES:  # a zip the model never built is packed from the files it did write
    packed = await ws.pack_zips(await ws.missing_targets() + await ws.stale_packs())
    if packed:
      await session.log("autopack built: " + "; ".join(packed))
      await metric(session, phase="autopack", at="end", zips=len(packed))
  if "guard" in PHASES:  # never let the answer claim a deliverable that is not there
    missing = await ws.missing_targets()
    moved = await ws.place_misplaced(missing) if missing else []
    if moved:
      await session.log("guard placed misplaced deliverables: " + "; ".join(moved))
      await metric(session, phase="guard_moved", moved=len(moved))
      missing = await ws.missing_targets()
    if missing:
      note = ("Not delivered: " + ", ".join(missing[:10]) + " could not be produced within the budget; the summary"
              " above describes intended content, not files on disk.")
      summary = f"{summary}\n\n{note}" if summary else note
      session.final_message = summary
    await metric(session, phase="guard_end", missing=len(missing))
  if TOKEN_BUDGET:
    await session.log(f"tokens: {ws.spent} of {TOKEN_BUDGET} budgeted")
  await metric(session, phase="end", tokens=ws.spent, seconds=round(time.monotonic() - t_start), rounds=rounds,
               phases=sorted(PHASES))
  return summary or session.final_message


async def estimate(ws: Workspace, until: float, tokens_until: int, label: str) -> dict[str, Any]:
  """One read-only estimate of the grade (engine.parse_prescore); logged as metric prescore_<label>."""
  agent = Agent(ws, engine.PRESCORE_SYSTEM.format(workdir=ws.session.workdir), f"## Task\n{ws.session.instruction}",
                role_tools(ws, write=False), until, name="prescore", tokens_until=tokens_until, max_calls=30,
                wrap_up="Stop checking and reply now with the JSON estimate for what you have checked so far;"
                " anything you did not check is 'unknown'.")
  result = engine.parse_prescore(await agent.run())
  await ws.session.log(engine.render_prescore(result, PRESCORE_TARGET)[:3000])
  await metric(ws.session, phase=f"prescore_{label}", score=result["score"], parsed=result["parsed"],
               items=len(result["items"]), hard_open=result["hard_open"], unknown=result["unknown"],
               calls=agent.calls, tokens=agent.used)
  return result


async def prescore(ws: Workspace, worker: "Agent", summary: str, finish_margin: float, token_margin: int,
                   room) -> str:
  """Estimate, improve once if below PRESCORE_TARGET, re-estimate; keep the better state (snapshot when enabled)."""
  left = ws.session.time_left()
  # the estimate may use half of what is left beyond the finish margin, so a fix round still fits
  until = finish_margin if left is None else max(finish_margin, finish_margin + (left - finish_margin) / 2)
  tokens = ws.tokens_left()
  tokens_until = token_margin if tokens is None else max(token_margin, token_margin + (tokens - token_margin) // 2)
  first = await estimate(ws, until, tokens_until, "1")
  if not first["parsed"] or first["score"] >= PRESCORE_TARGET or not first["losses"] or not room():
    return summary
  saved = "snapshot" in PHASES
  if saved:
    await ws.snapshot("save", "prescore")
  summary_before = summary
  worker.until, worker.tokens_until = finish_margin, token_margin
  worker.messages.append({"role": "user", "content": (
      "A pre-delivery estimate of the grade, made with the competition's scoring formula (per item 0.4 x share of"
      " constraints met + 0.6 x all-hard-constraints-met x objective quality), found:\n"
      + engine.render_prescore(first, PRESCORE_TARGET)
      + "\n\nWork down this list: hard constraints first (one open hard constraint caps an item at 0.4), then"
      " missing evidence (make the value explicit in the file), then the rest. Re-open each changed file to confirm,"
      " then reply with your updated summary.")})
  summary = await worker.run() or summary
  if not PRESCORE_RESCORE or not room():
    await metric(ws.session, phase="prescore_fix", before=first["score"], after=None, rolled_back=False)
    return summary
  second = await estimate(ws, finish_margin, token_margin, "2")
  rolled = saved and second["parsed"] and second["score"] < first["score"] - 0.05
  if rolled:
    await ws.snapshot("restore", "prescore")
    summary = summary_before
  await metric(ws.session, phase="prescore_fix", before=first["score"], after=second["score"], rolled_back=rolled)
  return summary


async def assure(ws: Workspace, system: str, review: str, tools: list[dict[str, Any]], until: float,
                 tokens_until: int, label: str) -> dict[str, Any]:
  """P5b: one independent three-dimension assessment; the decision is computed, never averaged."""
  agent = Agent(ws, system, review, tools, until, name="assure", tokens_until=tokens_until,
                max_calls=3 if not tools else 25,
                wrap_up="Stop and reply now with the JSON assessment of what you have checked so far.")
  result = engine.parse_assurance(await agent.run())
  await ws.session.log(engine.render_assurance(result, f"Assurance ({label})")[:3000])
  await metric(ws.session, phase=f"assure_{label}", decision=result["decision"], parsed=result["parsed"],
               calls=agent.calls, tokens=agent.used,
               **{d: result[d]["status"] + ("!" if result[d]["critical"] else "") for d in engine.DIMENSIONS})
  return result


if __name__ == "__main__":
  taskbridge.run(solve)
