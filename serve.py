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
import types
from typing import Any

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
    for p in os.environ.get("PHASES", "survey,plan,work,verify,audit").split(",")
    if p.strip()
}
# "auto": offer view_image and drop it if the endpoint refuses image content;
# "off": never offer it
VISION = os.environ.get("VISION", "auto").lower()
MAX_FIX_ROUNDS = int(os.environ.get("MAX_FIX_ROUNDS", "2"))
PLAN_SHARE = float(os.environ.get("PLAN_SHARE", "0.08"))  # planner's share of the clock
CHECK_SHARE = float(os.environ.get("CHECK_SHARE", "0.22"))  # time left when the worker stops
MIN_STEP_SEC = 240  # a verify or fix step needs this long to be worth starting
MIN_STEP_TOKENS = 40000  # ... and this many tokens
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
    self.vision = VISION != "off"
    # endpoint quirks learned from 400 responses, shared by every role so each is paid for once
    self.quirks: dict[str, Any] = {}
    self.spent = 0  # prompt + completion tokens billed so far, all roles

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

  def has_tool(self, name: str) -> bool:
    return any(t["function"]["name"] == name for t in self.tools)

  def drop_tool(self, name: str) -> None:
    self.tools = [t for t in self.tools if t["function"]["name"] != name]

  async def run(self) -> str:
    """Runs the tool loop until the model answers without a tool call, or the step's time is up."""
    nudges, head = 0, ""
    while True:
      left = self.session.time_left()
      if left is not None and left < self.until:
        return await self.finish("Time is up for this step.")
      if self.out_of_tokens():
        await self.session.log(f"{self.name}: token budget for this step is used up ({self.ws.spent} spent)")
        return await self.finish("The token budget for this step is used up.")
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
        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
      left = self.session.time_left()
      if left is not None:
        self.messages[-1]["content"] += f"\n[{int(max(0, left - self.until) // 60)} minutes left for this step]"
      calls_left = self.calls_left()
      if calls_left is not None and calls_left <= 12:
        self.messages[-1]["content"] += (
            f"\n[token budget: about {calls_left} more tool calls in this step; finish the deliverables first]"
        )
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
    room = self.step_tokens()
    return room is not None and room < (self.prompt_tokens or self.estimate_prompt_tokens()) + MIN_OUTPUT

  def calls_left(self) -> int | None:
    room = self.step_tokens()
    if room is None:
      return None
    return max(0, room // max(1, (self.prompt_tokens or self.estimate_prompt_tokens()) + 1500))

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
        if exc.status_code == 429 and not patient:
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
          tools=self.tools,
          tool_choice=tool_choice,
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
        tools=[{"type": "function", **t["function"], "strict": False} for t in self.tools],
        tool_choice=tool_choice,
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
    await self.session.usage(MODEL, usage.prompt_tokens or 0, usage.completion_tokens or 0, cached)

  # ---- tools ---------------------------------------------------------------

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    await self.session.log(f"{self.name}: {name} {json.dumps(args)[:400]}")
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
      }.get(name)
      return clip(await handler(**args)) if handler else f"error: there is no tool named {name}"
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  def path(self, path: str) -> str:
    return path if path.startswith("/") else posixpath.join(self.session.workdir, path)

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

  async def write_file(self, path: str, content: str, append: bool = False) -> str:
    size = await self.session.write_file(self.path(path), content, append=bool(append))
    return f"{path} now holds {size} bytes"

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


def role_tools(ws: Workspace, write: bool) -> list[dict[str, Any]]:
  tools = [BASH_TOOL, READ_TOOL]
  if write:
    tools += [WRITE_TOOL, EDIT_TOOL]
  if ws.tools_path:
    tools.append(INSPECT_TOOL)
  if ws.vision:
    tools.append(VIEW_IMAGE_TOOL)
  tools += ws.mcp_functions
  return tools


async def solve(session: taskbridge.Session) -> str:
  print(
      f"task: workdir {session.workdir}, model {MODEL}, {len(session.mcp_servers)} MCP server(s), phases {sorted(PHASES)}",
      file=sys.stderr,
  )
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

  def time_for(until: float, tokens_until: int = 0) -> bool:
    left, tokens = session.time_left(), ws.tokens_left()
    if tokens is not None and tokens - tokens_until < MIN_STEP_TOKENS:
      return False
    return left is None or left - until >= MIN_STEP_SEC

  task = session.instruction
  if "survey" in PHASES:
    try:
      task = f"{task}\n\n{await ws.survey()}"
    except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
      await session.log(f"survey failed: {exc}")
  minutes = int(total / 60) if total else "unlimited"
  fmt = dict(workdir=session.workdir, mcp=ws.mcp_note)

  plan = ""
  if "plan" in PHASES and time_for(left_at(1 - PLAN_SHARE), tokens_at(1 - PLAN_SHARE)):
    planner = Agent(
        ws, PLANNER_SYSTEM.format(**fmt), task, role_tools(ws, write=False), left_at(1 - PLAN_SHARE), name="planner",
        tokens_until=tokens_at(1 - PLAN_SHARE),
        wrap_up="Stop inspecting and reply now with the deliverable contract from what you have seen so far; mark"
        " anything you could not check as 'to confirm'.",
    )
    plan = await planner.run()
    await session.log(f"plan ({planner.calls} calls): {plan[:1500]}")

  checks = "verify" in PHASES or "audit" in PHASES
  worker_task = f"{task}\n\n## Deliverable contract (from the planner)\n{plan}" if plan else task
  worker = Agent(
      ws,
      WORKER_SYSTEM.format(
          **fmt,
          vision_note=VISION_NOTE if ws.vision else "",
          plan_note=PLAN_NOTE if plan else "",
          minutes=minutes,
          rules=ENGINEERING_RULES,
      ),
      worker_task,
      role_tools(ws, write=True),
      left_at(CHECK_SHARE) if checks else finish_margin,
      final=True,
      name="worker",
      tokens_until=tokens_at(CHECK_SHARE) if checks else token_margin,
  )
  summary = await worker.run()
  await session.log(f"worker done ({worker.calls} calls)")

  rounds = 0
  if "verify" in PHASES:
    for rounds in range(1, MAX_FIX_ROUNDS + 1):
      if not time_for(left_at(CHECK_SHARE / 2), tokens_at(CHECK_SHARE / 2)):
        break
      review = f"## Task\n{session.instruction}\n\n## Plan\n{plan or '(none)'}\n\n## The engineer's summary\n{summary}"
      verifier = Agent(
          ws, VERIFIER_SYSTEM.format(**fmt), review, role_tools(ws, write=False), left_at(CHECK_SHARE / 2), name=f"verifier{rounds}",
          tokens_until=tokens_at(CHECK_SHARE / 2),
          wrap_up="Stop checking and reply now with the numbered list of gaps you have found so far, or the single"
          " word PASS if you found none.",
      )
      verdict = await verifier.run()
      await session.log(f"verifier {rounds} ({verifier.calls} calls): {verdict[:1500]}")
      if verdict.strip("*_.# \r\n\t").upper() in ("", "PASS") or not time_for(finish_margin, token_margin):
        break
      worker.until, worker.tokens_until = finish_margin, token_margin
      worker.messages.append({
          "role": "user",
          "content": (
              "An independent reviewer checked your files and found these gaps:\n"
              f"{verdict}\n\nFix them in order (deliverables and hard constraints first), re-open each fixed file to"
              " confirm, then reply with your updated summary."
          ),
      })
      summary = await worker.run() or summary

  if "audit" in PHASES and time_for(finish_margin, token_margin):
    try:
      gaps = await ws.audit()
    except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
      gaps = ""
      await session.log(f"audit failed: {exc}")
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
  if TOKEN_BUDGET:
    await session.log(f"tokens: {ws.spent} of {TOKEN_BUDGET} budgeted")
  return summary or session.final_message


if __name__ == "__main__":
  taskbridge.run(solve)
