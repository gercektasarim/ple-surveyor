# Copyright 2026 Turker Aktas. Licensed under the Apache License, Version 2.0.
"""Pure decision logic of the ple-surveyor harness: no model calls, no I/O, unit-testable.

serve.py runs the conversation; this module decides what goes into it and how its answers are read:

  P1  task specification     SPEC_SYSTEM, parse_spec(), merge_survey_paths(), render_spec()
  P2  context pack           score_item(), select_context(), render_pack(); CONTEXT_CHECK_NOTE
  P3  strategy and plan      choose_route(), method_notes(), STEPS_NOTE, parse_steps(), render_steps()
  P4  per-role model use     role_settings()
  P5  evidence verdicts      CRITERIA_NOTE, parse_criteria(), criteria_gaps()
  P5b engineering assurance  ASSURE_DESIGN_SYSTEM, ASSURE_FINAL_HEAD + ASSURE_FORMAT, parse_assurance(), decide(), render_assurance()
  P8  researcher role        RESEARCHER_SYSTEM

Everything here is generic: decisions come from the task text, the workspace and the model's own outputs,
never from a task's identity.
"""

from __future__ import annotations

import collections
import csv
import dataclasses
import io
import json
import math
import os
import re
from typing import Any

STATUSES = ("PASS", "PARTIAL", "FAIL", "INCONCLUSIVE")

# ---------------------------------------------------------------------------- JSON from model text


def parse_json_block(text: str) -> Any:
  """The last JSON object or array in a reply: a ```json fence first, else the outermost {...} or [...]."""
  if not text:
    return None
  fences = re.findall(r"```(?:json)?\s*\n(.*?)```", text, re.S)
  for body in reversed(fences):
    try:
      return json.loads(body)
    except ValueError:
      continue
  for opener, closer in (("{", "}"), ("[", "]")):
    start, end = text.find(opener), text.rfind(closer)
    while start != -1 and end > start:
      try:
        return json.loads(text[start:end + 1])
      except ValueError:
        start = text.find(opener, start + 1)
  return None


def _text(v: Any, limit: int = 600) -> str:
  return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()[:limit]


def _level(v: Any) -> str:
  v = _text(v, 20).lower()
  return v if v in ("low", "medium", "high") else "medium"


# ---------------------------------------------------------------------------- P1 task specification

SPEC_SYSTEM = """You turn an engineering task into a machine-readable specification. You get the task text and an \
inventory of the workspace. Do not solve the task. Reply with one JSON object and nothing else:

{"objective": "one sentence",
 "decision_asked": "the decision or answer the task asks for, or empty",
 "deliverables": [{"path": "exact path from the task", "format": "docx|xlsx|zip|pdf|py|ifc|dxf|csv|md|json|...",
                   "must_contain": ["sections, sheets, columns, fields or files the task requires"],
                   "template": "path of a template to preserve, or empty"}],
 "constraints": [{"id": "C1", "text": "requirement in the task's words", "hard": true,
                  "value": "number with unit, or empty", "source": "where the task says it governs, or empty"}],
 "acceptance": [{"id": "A1", "text": "a checkable statement the finished work must make true",
                 "check": "how to check it: file opens, value within X, section present, ..."}],
 "inputs": ["files or folders the task names as inputs"],
 "unknowns": ["what the task leaves open and must be found in the files or stated as an assumption"],
 "key_terms": ["5-15 short search phrases for the governing information: codes, item numbers, quantities"],
 "risk": "low|medium|high", "complexity": "low|medium|high", "ambiguity": "low|medium|high"}

Hard constraints are safety, code minimums, capacities, clearances, deadlines, formats and paths: anything whose \
failure voids the work. Copy paths exactly. List every deliverable the task names, and only those."""


@dataclasses.dataclass
class Spec:
  objective: str = ""
  decision_asked: str = ""
  deliverables: list[dict[str, Any]] = dataclasses.field(default_factory=list)
  constraints: list[dict[str, Any]] = dataclasses.field(default_factory=list)
  acceptance: list[dict[str, Any]] = dataclasses.field(default_factory=list)
  inputs: list[str] = dataclasses.field(default_factory=list)
  unknowns: list[str] = dataclasses.field(default_factory=list)
  key_terms: list[str] = dataclasses.field(default_factory=list)
  risk: str = "medium"
  complexity: str = "medium"
  ambiguity: str = "medium"
  parsed: bool = False  # False: the model's reply was not usable and this spec comes from the survey alone

  @property
  def hard_constraints(self) -> list[dict[str, Any]]:
    return [c for c in self.constraints if c.get("hard", True)]

  def as_dict(self) -> dict[str, Any]:
    return dataclasses.asdict(self)


def parse_spec(text: str) -> Spec:
  data = parse_json_block(text)
  if not isinstance(data, dict):
    return Spec()
  spec = Spec(parsed=True)
  spec.objective = _text(data.get("objective"), 400)
  spec.decision_asked = _text(data.get("decision_asked"), 400)
  for d in data.get("deliverables") or []:
    if isinstance(d, str):
      d = {"path": d}
    if isinstance(d, dict) and _text(d.get("path")):
      spec.deliverables.append({
          "path": _text(d.get("path"), 300),
          "format": _text(d.get("format"), 20).lower() or ext_of(_text(d.get("path"))),
          "must_contain": [_text(x, 200) for x in (d.get("must_contain") or []) if _text(x)][:25],
          "template": _text(d.get("template"), 300),
      })
  for i, c in enumerate(data.get("constraints") or [], 1):
    if isinstance(c, str):
      c = {"text": c}
    if isinstance(c, dict) and _text(c.get("text")):
      hard = c.get("hard", True)
      spec.constraints.append({
          "id": _text(c.get("id"), 12) or f"C{i}", "text": _text(c.get("text"), 400),
          "hard": hard if isinstance(hard, bool) else str(hard).lower() not in ("false", "no", "0"),
          "value": _text(c.get("value"), 80), "source": _text(c.get("source"), 200),
      })
  for i, a in enumerate(data.get("acceptance") or [], 1):
    if isinstance(a, str):
      a = {"text": a}
    if isinstance(a, dict) and _text(a.get("text")):
      spec.acceptance.append({"id": _text(a.get("id"), 12) or f"A{i}", "text": _text(a.get("text"), 400),
                              "check": _text(a.get("check"), 300)})
  spec.inputs = [_text(x, 300) for x in (data.get("inputs") or []) if _text(x)][:40]
  spec.unknowns = [_text(x, 300) for x in (data.get("unknowns") or []) if _text(x)][:20]
  spec.key_terms = [_text(x, 80) for x in (data.get("key_terms") or []) if _text(x)][:20]
  spec.risk, spec.complexity, spec.ambiguity = (_level(data.get(k)) for k in ("risk", "complexity", "ambiguity"))
  return spec


def ext_of(path: str) -> str:
  base = path.rstrip("/").rsplit("/", 1)[-1]
  return base.rsplit(".", 1)[-1].lower() if "." in base else ("dir" if path.endswith("/") else "")


def merge_survey_paths(spec: Spec, survey_paths: list[str]) -> list[str]:
  """Adds deliverable paths the deterministic survey found in the task text but the model left out."""
  have = {d["path"].rstrip("/") for d in spec.deliverables}
  added = []
  for p in survey_paths:
    if p.rstrip("/") not in have and not any(h.startswith(p.rstrip("/") + "/") for h in have):
      spec.deliverables.append({"path": p, "format": ext_of(p) or "dir", "must_contain": [], "template": ""})
      added.append(p)
  return added


def render_spec(spec: Spec) -> str:
  lines = ["## Task specification (extracted by the harness; correct it where the files show otherwise)"]
  if spec.objective:
    lines.append(f"Objective: {spec.objective}")
  if spec.decision_asked:
    lines.append(f"Decision asked: {spec.decision_asked}")
  if spec.deliverables:
    lines.append("Deliverables:")
    for d in spec.deliverables:
      extra = f"; must contain: {'; '.join(d['must_contain'])}" if d.get("must_contain") else ""
      tmpl = f"; preserve template {d['template']}" if d.get("template") else ""
      lines.append(f"- {d['path']} ({d.get('format') or '?'}){extra}{tmpl}")
  if spec.constraints:
    lines.append("Constraints (H = hard gate):")
    for c in spec.constraints:
      val = f" [{c['value']}]" if c.get("value") else ""
      src = f" (source: {c['source']})" if c.get("source") else ""
      lines.append(f"- {c['id']}{' H' if c.get('hard') else ''}: {c['text']}{val}{src}")
  if spec.acceptance:
    lines.append("Acceptance criteria:")
    lines += [f"- {a['id']}: {a['text']}" + (f" (check: {a['check']})" if a.get("check") else "") for a in spec.acceptance]
  if spec.unknowns:
    lines.append("Open points to settle from the files, or to state as assumptions:")
    lines += [f"- {u}" for u in spec.unknowns]
  return "\n".join(lines)


# ---------------------------------------------------------------------------- requirement register ('reqs')

REQS_SYSTEM = """You read project documents for an engineering task and list the requirements they impose on the work. \
Do not solve the task. A requirement is a statement the design or deliverables must satisfy: a limit, minimum, maximum, \
mandatory material or method, required check, required content, or a value that must be used. Take only what the text \
below states; skip background, definitions and requirements about unrelated disciplines.
Reply with one JSON array and nothing else, one object per requirement:
[{"document": "the name after DOCUMENT:", "clause": "section, article, table or note number exactly as printed, or empty",
  "requirement": "the requirement in at most 25 words", "value": "the number it sets, or empty", "unit": "or empty",
  "applies_to": "what it binds, or empty"}]
Reply [] when the text states none."""

REQ_FIELDS = ("document", "clause", "requirement", "value", "unit", "applies_to")


def _json_objects(reply: str) -> list[dict]:
  """Every flat JSON object in the reply that states a requirement: survives a reply cut off inside the array."""
  dec, out, i = json.JSONDecoder(), [], reply.find("{")
  while i != -1:
    try:
      obj, end = dec.raw_decode(reply, i)
    except ValueError:
      i = reply.find("{", i + 1)
      continue
    if isinstance(obj, dict):
      inner = obj.get("requirements") or obj.get("rows")
      out += [x for x in inner if isinstance(x, dict)] if isinstance(inner, list) else [obj]
    i = reply.find("{", end)
  return out


def parse_requirements(reply: str, source: str, docs: list[str]) -> dict[str, Any]:
  """Rows of the model's reply, checked against the text it read: a clause number or a value that does not occur
  there was not read from it. A row with an unfound clause is dropped; an unfound value is blanked."""
  data = _json_objects(reply)
  flat = re.sub(r"(\d),(\d{3})\b", r"\1\2", source.lower())
  rows, dropped = [], 0
  for item in data:
    if not _text(item.get("requirement")):
      continue
    row = {k: _text(item.get(k), 240 if k == "requirement" else 80) for k in REQ_FIELDS}
    if row["document"] not in docs:
      if len(docs) != 1:
        match = [d for d in docs if row["document"] and row["document"].lower() in d.lower()]
        if len(match) != 1:
          dropped += 1
          continue
        row["document"] = match[0]
      else:
        row["document"] = docs[0]
    numbers = re.findall(r"\d+(?:\.\d+)*", row["clause"])
    if numbers and not all(re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\d|\.\d)", flat) for n in numbers):
      dropped += 1
      continue
    values = re.findall(r"\d+(?:\.\d+)?", re.sub(r"(\d),(\d{3})\b", r"\1\2", row["value"]))
    if values and not all(v in flat for v in values):
      row["value"] = row["unit"] = ""
    rows.append(row)
  return {"rows": rows, "dropped": dropped}


def merge_requirements(rows: list[dict]) -> list[dict]:
  """One row per (document, clause, value, wording), in document and clause order."""
  seen = {}
  for r in rows:
    key = (r["document"], r["clause"], r["value"], re.sub(r"[^a-z0-9]+", "", r["requirement"].lower())[:60])
    seen.setdefault(key, r)
  natural = lambda s: [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.findall(r"\d+|\D+", s)]
  return sorted(seen.values(), key=lambda r: (r["document"], natural(r["clause"])))


def requirements_csv(rows: list[dict]) -> str:
  out = io.StringIO()
  w = csv.DictWriter(out, fieldnames=REQ_FIELDS, lineterminator="\n")
  w.writeheader()
  w.writerows(rows)
  return out.getvalue()


def render_requirements(rows: list[dict], path: str, limit: int) -> str:
  docs = collections.Counter(r["document"] for r in rows)
  head = (f"## Requirements read from the governing documents ({len(rows)} rows; full list in {path})\n"
          + "; ".join(f"{d}: {n}" for d, n in docs.most_common()) + "\n"
          "How to use it: this is your design checklist. Make the design satisfy every row that applies, and check each\n"
          "against its value with code. If the task asks for a constraint or requirements register, build it from this\n"
          "file in the task's columns and naming: one row per requirement that applies and that you satisfied, after\n"
          "confirming its clause and value; leave out rows that are background. The list may be incomplete or wrong:\n"
          "open the source where it matters, and add what you find.")
  lines, size, shown = [], len(head), 0
  for r in rows:
    val = f" [{r['value']} {r['unit']}".rstrip() + "]" if r["value"] else ""
    line = f"- {r['document']} {r['clause']}: {r['requirement']}{val}"
    if size + len(line) + 1 > limit:
      break
    lines.append(line)
    size += len(line) + 1
    shown += 1
  if shown < len(rows):
    lines.append(f"(... {len(rows) - shown} more rows: read {path})")
  return head + "\n" + "\n".join(lines)


def render_register(reg: dict) -> str:
  """The worker's note after 'register' reviewed its register file."""
  lines = [f"\n\n[Register review of {reg['path']}: {reg['rows']} rows, {reg['bad']} problem rows."]
  lines += [f"- {x}" for x in reg.get("findings", [])]
  if reg.get("uncited"):
    lines.append("Documents in force with requirement wording and no row (requirement phrases): " + ", ".join(reg["uncited"]))
  if reg.get("cited_documents"):
    lines.append("Cited documents, check you have a row for each requirement that applies: " + "; ".join(reg["cited_documents"]))
  if reg.get("unfiled"):
    lines.append(f"The requirement list read from the governing documents has {reg['listed']} rows; {reg['unfiled']} of"
                 " them have no register row (same document and clause). Go through requirements.csv row by row; the"
                 " first ones without a row:")
    lines += [f"  * {x}" for x in reg.get("unfiled_rows", [])]
  lines.append("Fix wrong rows, add the requirements that apply and you satisfy; leave out what does not apply.]")
  return "\n".join(lines)


# ---------------------------------------------------------------------------- P2 context check and pack

CONTEXT_CHECK_NOTE = """## Context check (deterministic, before you started)
{report}

How to use it: a document family with several revisions is governed by its latest revision unless the task names \
another; say which one you used. A "possible conflict" is a lead, not a fact: open both sources and decide. A file \
the task names but the workspace lacks is a missing input: do not invent its content; state the gap and the \
assumption you make instead.
Keep an assumption register as you work: every value you could not find in the files, with the value you used and \
why. Put it where the deliverable has room for notes or assumptions (a memo's assumptions paragraph, a report's \
notes section); never add sheets, columns or files a template or the task does not ask for. List the assumptions \
again in your final summary."""

DEFAULT_WEIGHTS = {"rel": 1.0, "conf": 0.4, "fresh": 0.4, "imp": 0.6, "noise": 0.6}


def parse_weights(text: str | None) -> dict[str, float]:
  w = dict(DEFAULT_WEIGHTS)
  for part in (text or "").split(","):
    if "=" in part:
      k, v = part.split("=", 1)
      try:
        if k.strip() in w:
          w[k.strip()] = float(v)
      except ValueError:
        pass
  return w


def noise_of(text: str) -> float:
  """0 (clean prose or data) .. 1 (separators, boilerplate, near-empty)."""
  if not text.strip():
    return 1.0
  alnum = sum(ch.isalnum() for ch in text)
  junk = 1 - alnum / max(1, len(text))
  short = 1.0 if len(text) < 80 else 0.0
  repeated = 1 - len(set(text.split())) / max(1, len(text.split()))
  return max(0.0, min(1.0, 0.5 * max(0.0, junk - 0.3) / 0.7 + 0.3 * short + 0.4 * max(0.0, repeated - 0.5)))


def score_item(item: dict[str, Any], w: dict[str, float]) -> float:
  """Context Score = rel*Wr + conf*Wc + fresh*Wf + imp*Wi - noise*Wn, every factor in 0..1.

  item: relevance (normalised retrieval score), confidence (document status), freshness (revision rank),
  importance (weight of the query that found it), and text (for noise)."""
  noise = item.get("noise")
  if noise is None:
    noise = noise_of(item.get("text", ""))
  return (w["rel"] * float(item.get("relevance", 0)) + w["conf"] * float(item.get("confidence", 0.7))
          + w["fresh"] * float(item.get("freshness", 0.7)) + w["imp"] * float(item.get("importance", 0.5))
          - w["noise"] * float(noise))


def _shingles(text: str) -> set[str]:
  words = re.findall(r"\w+", text.lower())
  return {" ".join(words[i:i + 4]) for i in range(max(1, len(words) - 3))}


def select_context(items: list[dict[str, Any]], budget_tokens: int, w: dict[str, float] | None = None,
                   dup_threshold: float = 0.7, min_relevance: float = 0.15,
                   max_noise: float = 0.75, doc_share: float = 0.0) -> list[dict[str, Any]]:
  """Greedy selection under a token budget: best score first, near-duplicates dropped (4-word shingle Jaccard).

  Items below `min_relevance` or above `max_noise` are dropped whatever their other factors. With `doc_share`
  (0 = off) one document gets at most that share of the budget, so a single long document cannot fill the pack.
  Returned in position-aware order: the best item first, the second best last, the rest in between, so the
  strongest evidence sits where long-context models attend most."""
  w = w or DEFAULT_WEIGHTS
  ranked = sorted(items, key=lambda it: score_item(it, w), reverse=True)
  chosen, used, seen = [], 0, []
  per_doc: dict[str, int] = {}
  for it in ranked:
    noise = it.get("noise", noise_of(it.get("text", "")))
    if score_item(it, w) <= 0 or float(it.get("relevance", 0)) < min_relevance or noise > max_noise:
      continue  # good metadata never rescues an irrelevant or junk passage
    cost = max(1, len(it.get("text", "")) // 4 + 30)
    if used + cost > budget_tokens:
      continue
    if doc_share and per_doc.get(it.get("path", ""), 0) + cost > doc_share * budget_tokens:
      continue
    sh = _shingles(it.get("text", ""))
    if any(len(sh & s) / max(1, len(sh | s)) >= dup_threshold for s in seen):
      continue
    chosen.append({**it, "score": round(score_item(it, w), 3)})
    seen.append(sh)
    used += cost
    per_doc[it.get("path", "")] = per_doc.get(it.get("path", ""), 0) + cost
  if len(chosen) > 2:
    chosen = [chosen[0]] + chosen[2:] + [chosen[1]]
  return chosen


def render_pack(items: list[dict[str, Any]]) -> str:
  if not items:
    return ""
  parts = ["## Context pack (passages the harness retrieved for the constraints and criteria above; each shows its"
           " source: open the source before you rely on a number)"]
  for it in items:
    meta = [it.get("path", "?")]
    if it.get("loc"):
      meta.append(it["loc"])
    if it.get("revision"):
      meta.append(f"rev {it['revision']}")
    if it.get("status"):
      meta.append(it["status"])
    parts.append(f"[{' | '.join(meta)} | for: {it.get('query', '')[:60]} | score {it.get('score', 0)}]\n"
                 f"{it.get('text', '').strip()}")
  return "\n\n".join(parts)


REF_CLAUSE_RE = re.compile(r"\b(?:section|sect\.|clause|cl\.?|paragraph|para\.?|article|art\.|table|figure|fig\.|"
                           r"appendix|annex|chapter)\s+([A-Z]?\d+(?:\.\d+)*[a-z]?)\b|§\s*(\d+(?:\.\d+)*)", re.I)
# document and drawing codes: "TWP-09", "EDS-26", "A-301", "UFC 3-520-01", "CFR 1926.703"
REF_DOC_RE = re.compile(r"\b(?:[A-Z]{2,6}-\d{1,4}|[A-Z]-\d{2,4})(?:[-.]\d{1,4}){0,2}\b"
                        r"|\b[A-Z]{2,6} \d{1,4}[-.]\d{1,4}(?:[-.]\d{1,4})?\b")
REF_CUE_RE = re.compile(r"\b(?:see|per|refer to|reference|in accordance with|according to|under|as required by|"
                        r"complies? with|conform(?:s|ing)? to|defined in|given in|shown on|from)\s+(?:the\s+)?$", re.I)
REF_STOP = ("utf-", "iso-8859", "http", "sha-", "md-5")


def reference_queries(items: list[dict[str, Any]], known: list[str], limit: int = 12) -> list[tuple[str, float]]:
  """Second-round queries: the clauses and document codes the chosen passages point to ("see clause 7.2",
  "per EDS-26"), most cited first. A reference already named in a first-round query is left out."""
  have = " ".join(known).lower()
  count: dict[str, float] = {}
  for it in items:
    text = it.get("text", "")
    found: dict[str, float] = {}
    for m in list(REF_CLAUSE_RE.finditer(text)) + list(REF_DOC_RE.finditer(text)):
      ref = re.sub(r"\s+", " ", m.group(0)).strip()
      cued = bool(REF_CUE_RE.search(text[max(0, m.start() - 30):m.start()]))  # "see ...", "per ...": a real pointer
      found[ref] = max(found.get(ref, 0), 2.0 if cued else 1.0)
    own = os.path.basename(it.get("path", "")).lower()
    for ref, weight in found.items():
      low = ref.lower()
      if low in have or low.replace(" ", "-") in own or low.replace(" ", "_") in own or low.startswith(REF_STOP):
        continue
      count[ref] = count.get(ref, 0) + weight
  ranked = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
  return [(ref, 0.7) for ref, n in ranked[:limit] if n >= 2]  # cited with a cue, or in two passages


def pack_queries(spec: Spec, extended: bool = False) -> list[tuple[str, float]]:
  """(query, importance): hard constraints first, then acceptance criteria, unknowns and key terms.

  extended ('pack2'): one query per deliverable and per member file it must contain comes first (format, template,
  required content), and up to 48 queries are kept instead of 30."""
  qs: list[tuple[str, float]] = []
  if extended:
    for d in spec.deliverables:
      name = os.path.basename(str(d.get("path", "")))
      if name and not name.lower().endswith(".zip"):
        qs.append((f"{name} {d.get('format', '')} required content columns format".strip(), 0.9))
      if d.get("template"):
        qs.append((f"{os.path.basename(str(d['template']))} template", 0.9))
      for member in (d.get("must_contain") or [])[:8]:
        qs.append((f"{member} required content columns format", 0.9))
  for c in spec.constraints:
    qs.append((f"{c['text']} {c.get('value', '')}".strip(), 1.0 if c.get("hard") else 0.6))
  for a in spec.acceptance:
    qs.append((a["text"], 0.8))
  for u in spec.unknowns:
    qs.append((u, 0.7))
  for t in spec.key_terms:
    qs.append((t, 0.6))
  seen, out = set(), []
  for q, imp in qs:
    k = q.lower()[:120]
    if k not in seen:
      seen.add(k)
      out.append((q[:300], imp))
  return out[:48 if extended else 30]


# ---------------------------------------------------------------------------- P3 strategy and plan


@dataclasses.dataclass
class Route:
  name: str  # light | standard | deep
  plan: bool
  verify_rounds: int
  assure: bool
  score: float
  why: str


def choose_route(spec: Spec, n_files: int, override: str = "auto", max_rounds: int = 2) -> Route:
  """Lightweight path for small, clear tasks; deep path for large, risky or ambiguous ones.

  The score counts what makes a task hard to get right: deliverables, hard constraints, acceptance criteria,
  open points, workspace size, and the model's own risk/ambiguity reading."""
  lv = {"low": 0, "medium": 1, "high": 2}
  s = (1.0 * len(spec.deliverables) + 0.5 * len(spec.hard_constraints) + 0.25 * len(spec.acceptance)
       + 0.5 * len(spec.unknowns) + (2 if n_files > 60 else 1 if n_files > 15 else 0)
       + 1.5 * lv[spec.risk] + 1.0 * lv[spec.ambiguity] + 1.0 * lv[spec.complexity])
  name = override if override in ("light", "standard", "deep") else (
      "light" if s < 5 and spec.risk != "high" else "deep" if s >= 12 or spec.risk == "high" else "standard")
  if not spec.parsed and override not in ("light", "standard", "deep"):
    name = "standard"  # no reliable reading of the task: do not take the lightweight path
  route = {
      "light": Route("light", plan=False, verify_rounds=min(1, max_rounds), assure=False, score=s, why=""),
      "standard": Route("standard", plan=True, verify_rounds=min(1, max_rounds), assure=False, score=s, why=""),
      "deep": Route("deep", plan=True, verify_rounds=max_rounds, assure=True, score=s, why=""),
  }[name]
  route.why = (f"score {s:.1f} from {len(spec.deliverables)} deliverables, {len(spec.hard_constraints)} hard"
               f" constraints, {len(spec.acceptance)} criteria, {len(spec.unknowns)} open points, {n_files} files,"
               f" risk {spec.risk}, ambiguity {spec.ambiguity}, complexity {spec.complexity}")
  return route


METHOD_NOTES = {
    "xlsx": "Spreadsheet: keep the template's sheets, headers and row keys; numbers as numbers (no text in numeric "
            "columns); where the task asks for live formulas, write formulas AND make sure cached values exist (recalculate "
            "with libreoffice --headless --convert-to xlsx if it is installed), since a reader without Excel sees empty "
            "cells otherwise.",
    "docx": "Memo or report: the decision in the first paragraph; one section per question the task asks; every "
            "finding with its number, unit and source document; negative findings stated plainly.",
    "zip": "Package: build every member from one script, list the members the task requires, open the zip again "
           "and compare its member list with the task before you finish.",
    "py": "Code deliverable: follow the interface the task specifies exactly (function names, arguments, output "
          "schema); run it on the provided inputs and check its output before you finish.",
    "ifc": "IFC model: every element needs a real geometric representation and placement; check the file opens "
           "and that no product has an empty Representation. Create entities with ifcopenshell.api (root.create_entity "
           "sets GlobalId; pset.add_pset + pset.edit_pset fill property sets), never a bare create_entity without "
           "GlobalId, and run ifcopenshell.validate on the written file before you finish.",
    "dxf": "Drawing: use the layer names the task specifies; check entity counts and text with inspect after writing.",
    "pdf": "PDF: generate it from the same source as the other deliverables and check its text is extractable.",
    "csv": "CSV: the exact header the task specifies, one row per item, no empty or placeholder cells.",
    "md": "Markdown report: answer every question the task asks, with numbers, units and sources.",
}


def method_notes(spec: Spec) -> str:
  fmts = []
  for d in spec.deliverables:
    f = d.get("format") or ext_of(d["path"])
    f = {"xlsm": "xlsx", "markdown": "md", "txt": "md"}.get(f, f)
    if f in METHOD_NOTES and f not in fmts:
      fmts.append(f)
  if not fmts:
    return ""
  return "## Method notes for these deliverable formats\n" + "\n".join(f"- {METHOD_NOTES[f]}" for f in fmts)


STEPS_NOTE = """

After the contract, add the execution plan as one JSON block (```json ... ```), an array of steps:
[{"id": "S1", "objective": "...", "context": "files or facts it needs", "depends_on": [],
  "expected": "what exists or is known when it is done", "risk": "low|medium|high",
  "verify": "how to check it with code or inspect"}]
Keep it short: 3-6 steps for a simple task, at most 12 for a complex one. The last step checks every deliverable."""


def parse_steps(text: str) -> list[dict[str, Any]]:
  data = parse_json_block(text)
  if isinstance(data, dict):
    data = data.get("steps") or data.get("plan")
  if not isinstance(data, list):
    return []
  steps = []
  for i, s in enumerate(data, 1):
    if not isinstance(s, dict) or not _text(s.get("objective")):
      continue
    deps = s.get("depends_on") or []
    steps.append({
        "id": _text(s.get("id"), 8) or f"S{i}", "objective": _text(s.get("objective"), 300),
        "context": _text(s.get("context"), 300), "depends_on": [_text(d, 8) for d in deps if _text(d)][:8],
        "expected": _text(s.get("expected"), 300), "risk": _level(s.get("risk")),
        "verify": _text(s.get("verify"), 300), "status": "pending", "note": "",
    })
  return steps[:12]


def render_steps(steps: list[dict[str, Any]]) -> str:
  if not steps:
    return ""
  lines = ["## Execution plan (mark progress with plan_status)"]
  for s in steps:
    dep = f" after {','.join(s['depends_on'])}" if s["depends_on"] else ""
    note = f" ({s['note']})" if s.get("note") else ""
    lines.append(f"- [{s['status']}] {s['id']}{dep}: {s['objective']} -> {s['expected']}; verify: {s['verify']}{note}")
  return "\n".join(lines)


# ---------------------------------------------------------------------------- P4 per-role model settings


def role_settings(text: str | None) -> dict[str, dict[str, str]]:
  """ROLE_SETTINGS like "planner:effort=high;worker:effort=medium,output=16000" -> {role: {key: value}}."""
  out: dict[str, dict[str, str]] = {}
  for part in (text or "").split(";"):
    if ":" not in part:
      continue
    role, kv = part.split(":", 1)
    for item in kv.split(","):
      if "=" in item:
        k, v = item.split("=", 1)
        out.setdefault(role.strip(), {})[k.strip()] = v.strip()
  return out


# ---------------------------------------------------------------------------- P5 evidence-based verdicts

CRITERIA_NOTE = """

You also get the task specification and the harness's deterministic file checks. Judge each acceptance criterion \
and each hard constraint separately, from what you opened yourself, not from the engineer's summary. A criterion \
without evidence you observed is INCONCLUSIVE, never PASS. If a plan was given, also list where the delivered work \
differs from it.

Reply with one JSON object:
{"criteria": [{"id": "A1 or C2 or CHECK", "status": "PASS|PARTIAL|FAIL|INCONCLUSIVE",
               "evidence": "what you observed: file, location, value", "fix": "what to change, if not PASS"}],
 "plan_differences": ["..."],
 "overall": "PASS|PARTIAL|FAIL|INCONCLUSIVE"}
Order the criteria by grading impact: missing or misplaced deliverables, failed hard constraints, wrong numbers, \
presentation."""


def parse_criteria(text: str) -> dict[str, Any]:
  """Reads a criteria verdict. A PASS without evidence becomes INCONCLUSIVE; overall cannot be better than its parts."""
  data = parse_json_block(text)
  if not isinstance(data, dict) or not isinstance(data.get("criteria"), list):
    plain = (text or "").strip("*_.# \r\n\t").upper()
    if plain == "PASS":
      return {"criteria": [], "overall": "INCONCLUSIVE", "plan_differences": [], "parsed": False}
    return {"criteria": [{"id": "REVIEW", "status": "FAIL", "evidence": "", "fix": _text(text, 4000)}],
            "overall": "FAIL", "plan_differences": [], "parsed": False}
  crit = []
  for c in data["criteria"]:
    if not isinstance(c, dict):
      continue
    status = _text(c.get("status"), 20).upper()
    status = status if status in STATUSES else "INCONCLUSIVE"
    evidence = _text(c.get("evidence"), 500)
    if status == "PASS" and len(evidence) < 8:
      status = "INCONCLUSIVE"
    crit.append({"id": _text(c.get("id"), 12) or "?", "status": status, "evidence": evidence,
                 "fix": _text(c.get("fix"), 500)})
  worst = worst_status([c["status"] for c in crit]) if crit else "INCONCLUSIVE"
  overall = _text(data.get("overall"), 20).upper()
  overall = overall if overall in STATUSES else worst
  overall = worst_status([overall, worst])  # the whole cannot be better than its worst part
  diffs = [_text(x, 300) for x in (data.get("plan_differences") or []) if _text(x)][:10]
  return {"criteria": crit, "overall": overall, "plan_differences": diffs, "parsed": True}


def worst_status(statuses: list[str]) -> str:
  """FAIL > PARTIAL > INCONCLUSIVE > PASS for deciding whether work remains."""
  order = {"FAIL": 3, "PARTIAL": 2, "INCONCLUSIVE": 1, "PASS": 0}
  return max(statuses, key=lambda s: order.get(s, 1)) if statuses else "INCONCLUSIVE"


def criteria_gaps(verdict: dict[str, Any], check_errors: list[str]) -> str:
  """The numbered fix list for the worker: deterministic check errors first, then non-PASS criteria."""
  items = [f"[file check] {e}" for e in check_errors]
  for c in verdict.get("criteria", []):
    if c["status"] in ("FAIL", "PARTIAL"):
      items.append(f"[{c['id']} {c['status']}] {c['fix'] or c['evidence']}" + (
          f" (seen: {c['evidence']})" if c["fix"] and c["evidence"] else ""))
  for c in verdict.get("criteria", []):
    if c["status"] == "INCONCLUSIVE" and c.get("fix"):
      items.append(f"[{c['id']} unverified] {c['fix']}")
  for d in verdict.get("plan_differences", []):
    items.append(f"[differs from plan] {d}")
  return "\n".join(f"{i}. {t}" for i, t in enumerate(items, 1))


# ---------------------------------------------------------------------------- P5b engineering assurance

DIMENSIONS = ("feasibility", "human_factors", "fitness")

_ASSURE_FORMAT = """Reply with one JSON object:
{"feasibility": {"status": "PASS|PARTIAL|FAIL|INCONCLUSIVE", "critical": false,
                 "evidence": [{"claim": "...", "source": "file/location or 'plan'", "kind": "fact|assumption|estimate|hypothesis"}],
                 "gaps": ["..."], "risks": ["..."], "actions": ["corrective action"]},
 "human_factors": {...same fields...},
 "fitness": {...same fields...}}
Rules: PASS only with evidence you can point to; with no evidence the status is INCONCLUSIVE. "critical": true \
means the failure voids the work (a hard constraint fails, a required deliverable is missing or wrong, the task's \
question is not answered). Keep the three dimensions independent: strength in one never offsets a failure in another."""

ASSURE_DESIGN_SYSTEM = """You are an engineering assurance reviewer. Before any work starts, you assess an \
engineering plan for a task against three independent questions:
1. Feasibility: can this design be carried out and built with the inputs, tools, codes and constraints the task \
gives? Do the hard constraints hold by the plan's method? Is anything assumed that the files may not support?
2. Human factors: can the reviewing engineer follow and check the work: are inputs and revisions named, \
assumptions to be recorded, the decision stated, items that need an engineer's approval or sign-off flagged?
3. Fitness for purpose: does the plan answer the question the task asks, deliver every required file at its path \
and format, and avoid work the task did not ask for?
You see the task, its specification and the plan; you do not see files.

""" + _ASSURE_FORMAT

ASSURE_FINAL_HEAD = """You are an engineering assurance reviewer. The work is finished. Assess the delivered files \
against three independent questions, from what you open yourself with your read-only tools (bash starts in \
{workdir}; inspect renders office, PDF, DXF, IFC and zip files) and from the harness's deterministic file checks:
1. Feasibility: would the delivered design work and be buildable: do the hard constraints hold in the numbers \
actually delivered, are the calculations consistent, are the governing inputs the right revisions?
2. Human factors: can the reviewing engineer follow, check and act on it: sources cited, assumptions stated, the \
decision explicit, items needing an engineer's approval flagged, failures and uncertainties reported, not hidden?
3. Fitness for purpose: does it answer the question the task asks, are all deliverables present at the right \
paths and formats, are the acceptance criteria met?
Do not create or change any file.{mcp}

"""  # filled with str.format(workdir=..., mcp=...); ASSURE_FORMAT is appended after formatting (it holds braces)
ASSURE_FORMAT = _ASSURE_FORMAT


def parse_assurance(text: str) -> dict[str, Any]:
  data = parse_json_block(text)
  out: dict[str, Any] = {"parsed": isinstance(data, dict)}
  for dim in DIMENSIONS:
    d = data.get(dim) if isinstance(data, dict) else None
    d = d if isinstance(d, dict) else {}
    status = _text(d.get("status"), 20).upper()
    status = status if status in STATUSES else "INCONCLUSIVE"
    evidence = []
    for e in d.get("evidence") or []:
      if isinstance(e, str):
        e = {"claim": e}
      if isinstance(e, dict) and _text(e.get("claim")):
        kind = _text(e.get("kind"), 12).lower()
        evidence.append({"claim": _text(e.get("claim"), 300), "source": _text(e.get("source"), 200),
                         "kind": kind if kind in ("fact", "assumption", "estimate", "hypothesis") else "hypothesis"})
    if status == "PASS" and not any(e["kind"] == "fact" and e["source"] for e in evidence):
      status = "INCONCLUSIVE"  # never PASS without a sourced fact
    critical = d.get("critical", False)
    out[dim] = {
        "status": status,
        "critical": status == "FAIL" and (critical if isinstance(critical, bool) else str(critical).lower() == "true"),
        "evidence": evidence[:12],
        "gaps": [_text(x, 300) for x in (d.get("gaps") or []) if _text(x)][:10],
        "risks": [_text(x, 300) for x in (d.get("risks") or []) if _text(x)][:10],
        "actions": [_text(x, 300) for x in (d.get("actions") or []) if _text(x)][:10],
    }
  out["decision"] = decide(out)
  return out


def decide(a: dict[str, Any]) -> str:
  """No averaging: any critical failure rejects; missing evidence is never approval."""
  dims = [a[d] for d in DIMENSIONS if d in a]
  if any(d["status"] == "FAIL" and d["critical"] for d in dims):
    return "REJECTED"
  if any(d["status"] == "INCONCLUSIVE" for d in dims):
    return "INSUFFICIENT EVIDENCE"
  if all(d["status"] == "PASS" for d in dims):
    return "APPROVED"
  return "CONDITIONALLY APPROVED"


def blockers(a: dict[str, Any]) -> list[str]:
  out = []
  for dim in DIMENSIONS:
    d = a.get(dim) or {}
    if d.get("status") in ("FAIL", "PARTIAL"):
      for act in d.get("actions") or d.get("gaps") or []:
        out.append(f"[{dim}{' CRITICAL' if d.get('critical') else ''}] {act}")
  return out


def render_assurance(a: dict[str, Any], title: str = "Engineering assurance") -> str:
  names = {"feasibility": "Feasibility", "human_factors": "Human factors", "fitness": "Fitness for purpose"}
  lines = [f"## {title}: {a.get('decision', '?')}"]
  for dim in DIMENSIONS:
    d = a.get(dim) or {}
    lines.append(f"- {names[dim]}: {d.get('status', '?')}{' (critical)' if d.get('critical') else ''}")
    for e in (d.get("evidence") or [])[:4]:
      lines.append(f"  - {e['kind']}: {e['claim']}" + (f" [{e['source']}]" if e.get("source") else ""))
    for g in (d.get("gaps") or [])[:3]:
      lines.append(f"  - gap: {g}")
  return "\n".join(lines)


# ---------------------------------------------------------------------------- P8 researcher role

RESEARCHER_SYSTEM = """You are a research assistant for an engineer working in a Linux container. Answer one \
question from the project files, with read-only tools (bash starts in {workdir}; inspect renders office, PDF, DXF, \
IFC and zip files; search_docs searches every document in the workspace). Do not create or change any file.

Answer in at most 250 words: the answer first, then each supporting fact with its exact source (file, page or \
sheet, revision) and value with unit. If the files do not settle it, say so and list what you checked. If sources \
disagree, give both and say which revision governs."""


def section_items(report: str, header_prefix: str) -> list[str]:
  """The '- ' lines under the first header line that starts with `header_prefix` in a context report."""
  items, inside = [], False
  for line in report.splitlines():
    if line.startswith(header_prefix):
      inside = True
    elif inside and line.startswith("- "):
      items.append(line[2:])
    elif inside:
      break
  return items


def env_float(name: str, default: float) -> float:
  try:
    return float(os.environ.get(name, default))
  except ValueError:
    return default


def log2_norm(scores: list[float]) -> list[float]:
  """Retrieval scores to 0..1 within one result list (log-scaled, so one huge hit does not flatten the rest)."""
  if not scores:
    return []
  top = max(scores)
  return [0.0 if top <= 0 else math.log1p(max(0.0, s)) / math.log1p(top) for s in scores]


# ---- pre-score: estimate the grade before delivery, with the competition's own formula -------------------------
# Per deliverable item s = 0.4 p + 0.6 G O' (p: share of constraints met, G: 1 only if every hard constraint is
# met, O': normalized design objective); the task score is the mean of s. The estimate is deliberately pessimistic:
# a constraint counts as met only with evidence from the files, so "unknown" earns nothing.

PRESCORE_SYSTEM = """You estimate, before delivery, the grade an engineering task's deliverables would get. You \
do not have the grader and must not look for one: never open test, grader or answer files, only the task text and \
the deliverables in {workdir}. Use the read-only tools to open the delivered files and check them.

The grade works like this. Each deliverable item (a file, or a distinct part the task asks for) is scored
  s = 0.4 * p + 0.6 * G * O'
where p is the share of the item's constraints that are met, G is 1 only if every hard constraint (safety,
feasibility, code limits, mandatory format) is met and 0 otherwise, and O' (0 to 1) is how close the design's
objective (cost, weight, length, energy, ...) is to the best achievable, against a plain compliant design. An item
the task gives no objective for has objective null. The task score is the mean of s over items; a missing or
unreadable file scores 0 for its items.

List every constraint the task states or clearly implies (values, units, clauses, templates, file formats, names
and paths). For each, open the file and decide met "yes", "no" or "unknown"; "yes" needs evidence: what you read,
where (file, sheet/cell, page, line). Be strict: a value you could not find is "unknown", not "yes".

Reply with one JSON object:
```json
{{"items": [{{"deliverable": "path or part", "exists": true,
  "constraints": [{{"text": "...", "hard": true, "met": "yes|no|unknown", "evidence": "file and place, what it shows",
                    "fix": "what would make it met (empty if met)"}}],
  "objective": {{"estimate": 0.5, "basis": "why this value; null estimate if the task sets no objective"}}}}]}}
```"""


def _met(v: Any) -> str:
  v = _text(v, 12).lower()
  return {"true": "yes", "met": "yes", "pass": "yes", "false": "no", "fail": "no"}.get(v, v if v in ("yes", "no") else "unknown")


def parse_prescore(text: str) -> dict[str, Any]:
  """The estimator's JSON to scored items. Never optimistic: 'yes' without evidence becomes 'unknown'."""
  data = parse_json_block(text)
  raw = data.get("items") if isinstance(data, dict) else data if isinstance(data, list) else None
  items = []
  for it in raw or []:
    if not isinstance(it, dict):
      continue
    cons = []
    for c in it.get("constraints") or []:
      if isinstance(c, str):
        c = {"text": c}
      if not isinstance(c, dict) or not _text(c.get("text")):
        continue
      met, ev = _met(c.get("met")), _text(c.get("evidence"), 300)
      if met == "yes" and not ev:
        met = "unknown"
      hard = c.get("hard", False)
      cons.append({"text": _text(c.get("text"), 300), "hard": hard if isinstance(hard, bool) else str(hard).lower() == "true",
                   "met": met, "evidence": ev, "fix": _text(c.get("fix"), 300)})
    obj = it.get("objective") if isinstance(it.get("objective"), dict) else {}
    est = obj.get("estimate")
    try:
      est = None if est is None else min(1.0, max(0.0, float(est)))
    except (TypeError, ValueError):
      est = None
    exists = it.get("exists", True)
    items.append({"deliverable": _text(it.get("deliverable"), 200) or "?", "constraints": cons[:40],
                  "exists": exists if isinstance(exists, bool) else str(exists).lower() != "false",
                  "objective": est, "objective_basis": _text(obj.get("basis"), 300)})
  out = {"parsed": bool(items), "items": items[:20]}
  out.update(prescore_value(out["items"]))
  return out


def item_score(it: dict[str, Any]) -> dict[str, float]:
  cons = it["constraints"]
  if not it["exists"]:
    return {"s": 0.0, "p": 0.0, "G": 0.0, "O": 0.0}
  p = sum(c["met"] == "yes" for c in cons) / len(cons) if cons else 0.0
  g = 1.0 if all(c["met"] == "yes" for c in cons if c["hard"]) else 0.0
  if it["objective"] is None:  # no objective: the item is graded on its constraints alone
    return {"s": p * g + 0.4 * p * (1 - g), "p": p, "G": g, "O": 1.0}
  o = it["objective"]
  return {"s": 0.4 * p + 0.6 * g * o, "p": p, "G": g, "O": o}


def prescore_value(items: list[dict[str, Any]]) -> dict[str, Any]:
  """Mean item score, and the losses ranked by how many points fixing each would recover."""
  if not items:
    return {"score": 0.0, "losses": [], "hard_open": 0, "unknown": 0}
  scores = [item_score(it) for it in items]
  losses = []
  n = len(items)
  for it, sc in zip(items, scores):
    if not it["exists"]:
      losses.append((1.0 / n, f"{it['deliverable']}: missing or unreadable; produce it"))
      continue
    cons = it["constraints"]
    k = max(1, len(cons))
    hard_open = [c for c in cons if c["hard"] and c["met"] != "yes"]
    for c in cons:
      if c["met"] == "yes":
        continue
      gain = 0.4 / k
      if c["hard"] and len(hard_open) == 1:  # the last open hard constraint also unlocks the objective term
        gain += 0.6 * sc["O"]
      elif c["hard"]:
        gain += 0.6 * sc["O"] / len(hard_open)
      what = f"{it['deliverable']}: {'HARD ' if c['hard'] else ''}{c['text']} ({c['met']})"
      losses.append((gain / n, what + (f"; fix: {c['fix']}" if c["fix"] else "")))
    if it["objective"] is not None and it["objective"] < 0.7 and sc["G"]:
      losses.append((0.6 * (1 - it["objective"]) / n * 0.5,
                     f"{it['deliverable']}: objective about {it['objective']:.2f}; improve the design"
                     + (f" ({it['objective_basis']})" if it['objective_basis'] else "")))
  losses.sort(key=lambda x: -x[0])
  return {"score": round(sum(s["s"] for s in scores) / n, 3),
          "losses": [{"gain": round(g, 3), "what": w} for g, w in losses[:15]],
          "hard_open": sum(1 for it in items for c in it["constraints"] if c["hard"] and c["met"] != "yes"),
          "unknown": sum(1 for it in items for c in it["constraints"] if c["met"] == "unknown")}


def render_prescore(ps: dict[str, Any], target: float) -> str:
  lines = [f"Estimated grade {ps['score']:.2f} (target {target:.2f}); {ps['hard_open']} hard constraint(s) not shown"
           f" to be met, {ps['unknown']} constraint(s) without evidence. Points to recover, largest first:"]
  lines += [f"- (+{x['gain']:.2f}) {x['what']}" for x in ps["losses"]]
  return "\n".join(lines)
