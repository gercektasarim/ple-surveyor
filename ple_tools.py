#!/usr/bin/env python3
# Copyright 2026 Turker Aktas. Licensed under the Apache License, Version 2.0.
"""Workspace inspection helpers that run *inside* the task container.

The harness uploads this file to the task container and calls it through
`bash`, so the model gets compact, structured text for the engineering file
formats a project workspace holds (spreadsheets, Word documents, PDFs, DXF
drawings, IFC models, zips) without writing a parser for each one.

Every reader prefers the libraries that are already installed in the
container (openpyxl, python-docx, pypdf/pdfplumber, ezdxf, ifcopenshell) and
falls back to a standard-library parser when they are not, so the output is
never an ImportError.

Usage (always `python3 /tmp/.ple/ple_tools.py <command> ...`):

  tree <dir> [--max N]        file tree with sizes, newest-first hints, skipping noise
  inspect <file> [--max N]    best-effort text rendering of one file (format by suffix)
  xlsx <file> [--formulas]    every sheet as TSV rows (values, or formulas)
  docx <file>                 paragraphs and tables as text
  pdf <file> [--pages a-b]    text per page
  dxf <file>                  layers, entity counts, text/mtext/dimension strings, extents
  ifc <file>                  schema, entity counts, named elements, property sets
  ifcrecipe                   a tested ifcopenshell script: spatial structure, solids with geometry, validation
  ifcattrs <Entity>...        the attributes of IFC4 entities in order (near names for a wrong one)
  zip <file>                  member list with sizes
  pylibs                      which engineering libraries import in this container
  deliverables <text-file>    absolute output paths mentioned in a task text, and whether they exist
  index <dir>... [--seconds N]  build the passage index of every document (BM25), with revision/status per file
  search <query> [--k N] [--path substr] [--json]   ranked passages with source, revision and status
  corpus <outdir> [part_chars] [max_chars]   governing documents cut into parts for requirement extraction (JSON)
  docmap [--instruction f] [--out f]   one line per indexed document: type, size, revision, status, sections or columns
  context [--instruction f] [--terms f]  revision families, flagged documents, missing named files, value conflicts
  check <path>... [--roots a,b] [--json]  deterministic deliverable checks (opens, placeholders, errors, geometry)
  snapshot save|restore <name> [paths...]  copy deliverables aside and put them back
"""

from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET

MAX_CHARS = 20_000
JSON_CHARS = 95_000  # output the harness parses: never cut to MAX_CHARS (the kit itself keeps 100,000 bytes)
NOISE_DIRS = {".git", "__pycache__", "node_modules", ".cache", ".venv", "venv", ".apps_data"}


def out(text: str, limit: int) -> None:
  if len(text) > limit:
    head = limit * 2 // 3
    text = f"{text[:head]}\n[... {len(text) - limit} characters cut; narrow the request ...]\n{text[-(limit - head):]}"
  sys.stdout.write(text)
  if not text.endswith("\n"):
    sys.stdout.write("\n")


def human(n: int) -> str:
  for unit in ("B", "K", "M", "G"):
    if n < 1024 or unit == "G":
      return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
    n /= 1024
  return str(n)


# --------------------------------------------------------------------------- tree


def tree(root: str, limit: int) -> str:
  lines, count, total = [], 0, 0
  by_ext: collections.Counter = collections.Counter()
  for dirpath, dirnames, filenames in os.walk(root):
    dirnames[:] = sorted(d for d in dirnames if d not in NOISE_DIRS)
    rel = os.path.relpath(dirpath, root)
    depth = 0 if rel == "." else rel.count(os.sep) + 1
    if rel != ".":
      lines.append(f"{'  ' * (depth - 1)}{os.path.basename(dirpath)}/")
    for f in sorted(filenames):
      p = os.path.join(dirpath, f)
      try:
        size = os.path.getsize(p)
      except OSError:
        size = 0
      count += 1
      total += size
      by_ext[os.path.splitext(f)[1].lower() or "(none)"] += 1
      lines.append(f"{'  ' * depth}{f}  ({human(size)})")
  summary = f"{root}: {count} files, {human(total)}; by type: " + ", ".join(
      f"{e} {n}" for e, n in by_ext.most_common(12)
  )
  return summary + "\n" + "\n".join(lines)


# --------------------------------------------------------------------------- xlsx


def xlsx(path: str, formulas: bool = False) -> str:
  try:
    import openpyxl  # type: ignore

    wb = openpyxl.load_workbook(path, data_only=not formulas, read_only=False)
    parts = []
    for ws in wb.worksheets:
      parts.append(f"## sheet {ws.title!r} dims={ws.dimensions} max_row={ws.max_row} max_col={ws.max_column}")
      merged = list(ws.merged_cells.ranges) if hasattr(ws, "merged_cells") else []
      if merged:
        parts.append(f"merged: {', '.join(str(m) for m in merged[:30])}")
      for row in ws.iter_rows():
        cells = [("" if c.value is None else str(c.value)) for c in row]
        if any(cells):
          parts.append(f"{row[0].row}\t" + "\t".join(cells).rstrip())
    return "\n".join(parts)
  except ImportError:
    pass
  # standard-library fallback: parse the OOXML directly (values only)
  ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
  with zipfile.ZipFile(path) as z:
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
      root = ET.fromstring(z.read("xl/sharedStrings.xml"))
      for si in root.findall("m:si", ns):
        shared.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    wbx = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rid_to_target = {r.get("Id"): r.get("Target") for r in rels}
    parts = []
    for sh in wbx.find("m:sheets", ns):
      rid = sh.get("{%s}id" % ns["r"])
      target = rid_to_target.get(rid, "").lstrip("/")
      target = target if target.startswith("xl/") else "xl/" + target
      parts.append(f"## sheet {sh.get('name')!r}")
      try:
        sroot = ET.fromstring(z.read(target))
      except KeyError:
        parts.append("(sheet xml missing)")
        continue
      for row in sroot.iter("{%s}row" % ns["m"]):
        vals = []
        for c in row.findall("m:c", ns):
          t, ref = c.get("t"), c.get("r")
          f = c.find("m:f", ns)
          v = c.find("m:v", ns)
          if formulas and f is not None and f.text:
            text = "=" + f.text
          elif t == "s" and v is not None:
            text = shared[int(v.text)]
          elif t == "inlineStr":
            text = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
          else:
            text = v.text if v is not None else ""
          vals.append(f"{ref}={text}" if text else "")
        if any(vals):
          parts.append(f"{row.get('r')}\t" + "\t".join(v for v in vals if v))
    return "\n".join(parts)


# --------------------------------------------------------------------------- docx


def docx(path: str) -> str:
  try:
    import docx as _docx  # type: ignore

    d = _docx.Document(path)
    parts = []
    for p in d.paragraphs:
      if p.text.strip():
        style = p.style.name if p.style is not None else ""
        tag = f"[{style}] " if style and style != "Normal" else ""
        parts.append(tag + p.text)
    for i, t in enumerate(d.tables):
      parts.append(f"## table {i + 1} ({len(t.rows)}x{len(t.columns)})")
      for r in t.rows:
        parts.append("\t".join(c.text.replace("\n", " ") for c in r.cells))
    return "\n".join(parts)
  except ImportError:
    pass
  w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
  with zipfile.ZipFile(path) as z:
    root = ET.fromstring(z.read("word/document.xml"))
  parts = []
  body = root.find(w + "body")
  for el in body if body is not None else []:
    if el.tag == w + "p":
      text = "".join(t.text or "" for t in el.iter(w + "t"))
      if text.strip():
        parts.append(text)
    elif el.tag == w + "tbl":
      parts.append("## table")
      for tr in el.iter(w + "tr"):
        cells = ["".join(t.text or "" for t in tc.iter(w + "t")) for tc in tr.findall(w + "tc")]
        parts.append("\t".join(cells))
  return "\n".join(parts)


# --------------------------------------------------------------------------- pdf


_DEADLINE: list = [None, None]  # [time limit, character limit] for one inspect() call while indexing


def out_of_time(chars: int = 0) -> bool:
  import time

  return bool((_DEADLINE[0] and time.time() > _DEADLINE[0]) or (_DEADLINE[1] and chars > _DEADLINE[1]))


def pdf(path: str, pages: str | None = None) -> str:
  first, last = 1, 10**9
  if pages:
    a, _, b = pages.partition("-")
    first = int(a or 1)
    last = int(b or a or 10**9)
  try:
    import pdfplumber  # type: ignore

    parts = []
    with pdfplumber.open(path) as doc:
      n = len(doc.pages)
      parts.append(f"{n} pages")
      for i, page in enumerate(doc.pages, 1):
        if i < first or i > last:
          continue
        if out_of_time(sum(len(x) for x in parts[-400:]) if _DEADLINE[1] else 0):
          parts.append(f"(stopped before page {i} of {n})")
          break
        parts.append(f"## page {i}")
        parts.append(page.extract_text() or "(no text layer)")
        for t in ([] if out_of_time() else page.extract_tables() or []):
          parts.append("## table")
          parts.extend("\t".join("" if c is None else str(c) for c in row) for row in t)
    return "\n".join(parts)
  except ImportError:
    pass
  try:
    try:
      from pypdf import PdfReader  # type: ignore
    except ImportError:
      from PyPDF2 import PdfReader  # type: ignore

    r = PdfReader(path)
    parts = [f"{len(r.pages)} pages"]
    for i, page in enumerate(r.pages, 1):
      if first <= i <= last:
        parts.append(f"## page {i}")
        parts.append(page.extract_text() or "(no text layer)")
    return "\n".join(parts)
  except ImportError:
    pass
  for cmd in (["pdftotext", "-layout", path, "-"],):
    try:
      return subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError):
      continue
  return "no PDF library (pdfplumber, pypdf, PyPDF2) or pdftotext in this container; try `strings` or install one with pip if allowed"


# --------------------------------------------------------------------------- dxf


def dxf(path: str) -> str:
  try:
    import ezdxf  # type: ignore

    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    counts = collections.Counter(e.dxftype() for e in msp)
    parts = [f"DXF {doc.dxfversion}; units code {doc.header.get('$INSUNITS', '?')}; "
             f"layers: {', '.join(l.dxf.name for l in doc.layers)}",
             "entities: " + ", ".join(f"{k} {v}" for k, v in counts.most_common())]
    try:
      ext = doc.header.get("$EXTMIN"), doc.header.get("$EXTMAX")
      parts.append(f"extents: {ext[0]} .. {ext[1]}")
    except Exception:  # pylint: disable=broad-except
      pass
    for e in msp:
      t = e.dxftype()
      if t in ("TEXT", "MTEXT", "ATTRIB"):
        text = e.plain_text() if hasattr(e, "plain_text") else e.dxf.text
        pos = getattr(e.dxf, "insert", None)
        parts.append(f"{t} [{e.dxf.layer}] @{tuple(round(c, 2) for c in pos) if pos else '?'}: {text}")
      elif t == "DIMENSION":
        parts.append(f"DIMENSION [{e.dxf.layer}] text={e.dxf.text!r} measurement={getattr(e, 'get_measurement', lambda: '?')()}")
      elif t == "INSERT":
        attrs = {a.dxf.tag: a.dxf.text for a in getattr(e, "attribs", [])}
        parts.append(f"INSERT {e.dxf.name} [{e.dxf.layer}] @{tuple(round(c, 2) for c in e.dxf.insert)} {attrs if attrs else ''}")
    blocks = [b.name for b in doc.blocks if not b.name.startswith("*")]
    if blocks:
      parts.append("blocks: " + ", ".join(blocks[:50]))
    return "\n".join(parts)
  except ImportError:
    pass
  # standard-library fallback: walk group-code pairs
  with open(path, "r", errors="replace") as fh:
    lines = [l.rstrip("\r\n") for l in fh]
  pairs = list(zip(lines[0::2], lines[1::2]))
  section, counts, layers, texts = None, collections.Counter(), set(), []
  i = 0
  while i < len(pairs):
    code, val = pairs[i][0].strip(), pairs[i][1].strip()
    if code == "0" and val == "SECTION" and i + 1 < len(pairs):
      section = pairs[i + 1][1].strip()
    elif code == "0" and section == "ENTITIES" and val not in ("ENDSEC",):
      counts[val] += 1
      if val in ("TEXT", "MTEXT"):
        j, layer, text = i + 1, "?", []
        while j < len(pairs) and pairs[j][0].strip() != "0":
          c, v = pairs[j][0].strip(), pairs[j][1]
          if c == "8":
            layer = v.strip()
          if c in ("1", "3"):
            text.append(v)
          j += 1
        texts.append(f"{val} [{layer}]: {''.join(text)}")
    elif code == "8":
      layers.add(val)
    i += 1
  return "\n".join([
      "entities: " + ", ".join(f"{k} {v}" for k, v in counts.most_common()),
      "layers: " + ", ".join(sorted(layers)[:80]),
      *texts,
  ])


# --------------------------------------------------------------------------- ifc


def ifc(path: str) -> str:
  try:
    import ifcopenshell  # type: ignore

    f = ifcopenshell.open(path)
    counts = collections.Counter(e.is_a() for e in f)
    parts = [f"IFC schema {f.schema}; {len(counts)} entity types",
             "counts: " + ", ".join(f"{k} {v}" for k, v in counts.most_common(40))]
    for e in f.by_type("IfcProduct"):
      name = getattr(e, "Name", None)
      if name:
        parts.append(f"{e.is_a()} #{e.id()} {name!r}")
    for ps in f.by_type("IfcPropertySet")[:200]:
      props = []
      for p in getattr(ps, "HasProperties", []) or []:
        v = getattr(p, "NominalValue", None)
        props.append(f"{p.Name}={getattr(v, 'wrappedValue', v)}")
      parts.append(f"PSET {ps.Name}: {'; '.join(props)}")
    return "\n".join(parts)
  except ImportError:
    pass
  counts: collections.Counter = collections.Counter()
  names, psets, schema = [], [], "?"
  with open(path, "r", errors="replace") as fh:
    for line in fh:
      m = re.match(r"#(\d+)\s*=\s*([A-Z0-9_]+)\((.*)\);?\s*$", line.strip())
      if line.startswith("FILE_SCHEMA"):
        schema = line.strip()
      if not m:
        continue
      eid, typ, args = m.groups()
      counts[typ] += 1
      if typ.startswith("IFC") and ("'" in args) and typ not in ("IFCPROPERTYSINGLEVALUE",):
        quoted = re.findall(r"'([^']*)'", args)
        # IfcRoot entities: GlobalId, OwnerHistory, Name, Description, ...
        sm = re.match(r"(.*)", quoted[1] if len(quoted) > 1 else (quoted[0] if quoted else ""))
        if sm and typ in ("IFCBUILDINGELEMENTPROXY", "IFCWALL", "IFCSLAB", "IFCCOLUMN", "IFCBEAM", "IFCSPACE",
                          "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCDISTRIBUTIONELEMENT",
                          "IFCFLOWSEGMENT", "IFCCABLECARRIERSEGMENT", "IFCPIPESEGMENT", "IFCPROPERTYSET"):
          (psets if typ == "IFCPROPERTYSET" else names).append(f"{typ} #{eid} {sm.group(1)!r}")
  return "\n".join([schema, "counts: " + ", ".join(f"{k} {v}" for k, v in counts.most_common(40)),
                    *names[:300], *psets[:100]])


# --------------------------------------------------------------------------- zip / misc


def zipinfo(path: str) -> str:
  with zipfile.ZipFile(path) as z:
    rows = [f"{i.file_size:>10}  {i.filename}" for i in z.infolist()]
  return f"{len(rows)} members\n" + "\n".join(rows)


def pylibs() -> str:
  libs = ["openpyxl", "pandas", "numpy", "scipy", "docx", "pypdf", "PyPDF2", "pdfplumber", "fitz", "ezdxf",
          "ifcopenshell", "shapely", "matplotlib", "reportlab", "xlsxwriter", "pptx", "lxml", "yaml", "sympy",
          "networkx", "trimesh", "pint", "pytest"]
  have, missing = [], []
  for name in libs:
    try:
      mod = __import__(name)
      have.append(f"{name} {getattr(mod, '__version__', '')}".strip())
    except Exception:  # pylint: disable=broad-except
      missing.append(name)
  tools = [t for t in ("pdftotext", "libreoffice", "soffice", "unzip", "zip", "node") if shutil_which(t)]
  return f"python {sys.version.split()[0]}\nimportable: {', '.join(have)}\nmissing: {', '.join(missing)}\ncli: {', '.join(tools)}"


def shutil_which(name: str) -> str | None:
  import shutil

  return shutil.which(name)


def deliverables(text_path: str) -> str:
  text = open(text_path, errors="replace").read()
  paths = sorted(set(re.findall(r"(?<![\w.])(/(?:app|filesystem|workspace|home|tmp)[\w./\-]*?(?:output|submission|deliverables?)[\w./\-]*)", text)))
  # relative paths (output/x.py), resolved against the working directory, unless the text calls them optional or an
  # absolute path already names the same file
  names = {p.rstrip(".,;:)").split("/")[-1] for p in paths}
  for m in re.finditer(r"(?<![\w./\-])((?:output|submission|deliverables?)/[\w./\-]*\w\.\w+)", text):
    before = text[max(0, m.start() - 120):m.start()].lower()
    rel = m.group(1).rstrip(".,;:)")
    if "optional" in before or "may write" in before or rel.split("/")[-1] in names:
      continue
    paths.append(os.path.abspath(rel))
  paths = sorted(set(paths))
  rows = []
  for p in paths:
    p = p.rstrip(".,;:)")
    if os.path.isdir(p):
      n = sum(len(fs) for _, _, fs in os.walk(p))
      rows.append(f"DIR  {p}  ({n} files)")
    elif os.path.exists(p):
      rows.append(f"FILE {p}  ({human(os.path.getsize(p))})")
    else:
      rows.append(f"MISSING {p}")
  try:  # templates the task ships: their structure is the contract of the deliverable
    rows.extend(template_notes([os.getcwd()]))
  except Exception:  # pylint: disable=broad-except
    pass
  return "\n".join(rows) or "no output paths found in the text"


def inspect(path: str) -> str:
  ext = os.path.splitext(path)[1].lower()
  if os.path.isdir(path):
    return tree(path, MAX_CHARS)
  if ext in (".xlsx", ".xlsm"):
    return xlsx(path)
  if ext == ".docx":
    return docx(path)
  if ext == ".pdf":
    return pdf(path)
  if ext == ".dxf":
    return dxf(path)
  if ext == ".ifc":
    return ifc(path)
  if ext in (".zip",):
    return zipinfo(path)
  if ext in (".pptx",):
    return docx_like_pptx(path)
  with open(path, "rb") as fh:
    data = fh.read(2_000_000)
  if b"\0" in data[:8192]:
    return f"binary file, {os.path.getsize(path)} bytes; first bytes: {data[:64]!r}"
  return data.decode("utf-8", "replace")


def docx_like_pptx(path: str) -> str:
  a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
  parts = []
  with zipfile.ZipFile(path) as z:
    slides = sorted(n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n))
    for s in slides:
      root = ET.fromstring(z.read(s))
      parts.append(f"## {s}")
      parts.append(" ".join(t.text or "" for t in root.iter(a + "t")))
  return "\n".join(parts)


# --------------------------------------------------------------------------- P1 document index and search

TOOL_HOME = os.path.dirname(os.path.abspath(__file__))  # where the harness put this file
INDEX_PATH = os.path.join(TOOL_HOME, "index.json")
INDEX_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".py", ".yaml", ".yml", ".ini",
             ".cfg", ".toml", ".tex", ".eml", ".log", ".sql", ".inp", ".dat", ".docx", ".xlsx", ".xlsm", ".pdf",
             ".dxf", ".ifc", ".pptx", ".rtf"}
SKIP_ROOTS = (TOOL_HOME, "/tmp/.ple", "/dev/shm/.ple", "/var/tmp/.ple", "/proc", "/sys")
CHUNK_CHARS = 1200
STATUS_WORDS = ("superseded", "void", "withdrawn", "obsolete", "draft", "preliminary", "not for construction",
                "for review", "for comment", "issued for construction", "for construction", "approved", "final",
                "issued", "current")
REV_RE = re.compile(r"(?:(?<![a-z])rev(?:ision)?[\s._-]*([0-9]{1,3}|[a-z]{1,2})(?![a-z0-9])"
                    r"|(?<![a-z0-9])r([0-9]{1,2})(?![a-z0-9])|(?<![a-z0-9])v([0-9]{1,3})(?![a-z0-9]))", re.I)
DATE_RE = re.compile(r"(?<!\d)(20\d\d)[-_./]?([01]\d)[-_./]?([0-3]\d)(?!\d)|(?<!\d)([01]?\d)/([0-3]?\d)/(20\d\d)(?!\d)")
MONTHS = "january february march april may june july august september october november december".split()


def tokens(text: str) -> list[str]:
  text = re.sub(r"(\d),(\d{3})\b", r"\1\2", text.lower())
  return re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text)


def doc_meta(path: str, head: str) -> dict:
  """Revision, status and date read from the file name first, then from the first page of text."""
  name = os.path.basename(path)
  rev = ""
  m = REV_RE.search(os.path.splitext(name)[0]) or REV_RE.search(head[:3000])
  if m:
    rev = next(g for g in m.groups() if g).upper()
  low = re.sub(r"[_\-.]+", " ", name.lower())
  status = next((w for w in STATUS_WORDS if re.search(r"\b" + re.escape(w) + r"\b", low)), "")
  if not status:  # a stamp on the first page: a short line that is mostly the status word
    strong = ("superseded", "void", "withdrawn", "obsolete", "draft", "preliminary", "not for construction",
              "issued for construction")
    for line in head[:1500].splitlines()[:25]:
      words = re.sub(r"^\[[^\]]*\]\s*", "", line).lower().split()
      if 0 < len(words) <= 6:
        hit = next((w for w in strong if re.search(r"\b" + re.escape(w) + r"\b", " ".join(words))), "")
        if hit and ":" in line and hit not in line.split(":", 1)[1].lower():
          hit = ""  # "Superseded decision number: X" names what this document replaces; it is not a stamp
        if hit:
          status = hit
          break
  date = ""
  dm = DATE_RE.search(name) or DATE_RE.search(head[:3000])
  if dm:
    g = dm.groups()
    date = f"{g[0]}-{g[1]}-{g[2]}" if g[0] else f"{g[5]}-{int(g[3]):02d}-{int(g[4]):02d}"
  else:
    mm = re.search(r"\b(" + "|".join(MONTHS) + r")\s+([0-3]?\d),?\s+(20\d\d)\b", head[:3000], re.I)
    if mm:
      date = f"{mm.group(3)}-{MONTHS.index(mm.group(1).lower()) + 1:02d}-{int(mm.group(2)):02d}"
  return {"revision": rev, "status": status, "date": date}


def family_key(path: str) -> str:
  base = os.path.splitext(os.path.basename(path))[0].lower()
  base = DATE_RE.sub(" ", base)  # dates first: their separators are part of the pattern
  base = REV_RE.sub(" ", " " + re.sub(r"[_\-.]+", " ", base))
  base = re.sub(r"\b(copy|final|draft|superseded|old|new|latest|current|issued|signed|markup|marked up)\b", " ", base)
  base = re.sub(r"\(\d+\)", " ", base)
  return re.sub(r"[^a-z0-9]+", " ", base).strip()


def rev_rank(meta: dict, mtime: float) -> tuple:
  r = meta.get("revision", "")
  num = int(r) if r.isdigit() else (sum((ord(c) - 64) * 26 ** i for i, c in enumerate(reversed(r))) if r.isalpha() else -1)
  bad = meta.get("status") in ("superseded", "void", "withdrawn", "obsolete")
  return (not bad, num, meta.get("date", ""), mtime)


def confidence_of(status: str) -> float:
  if status in ("superseded", "void", "withdrawn", "obsolete"):
    return 0.2
  if status in ("draft", "preliminary", "not for construction", "for review", "for comment"):
    return 0.6
  if status in ("issued for construction", "for construction", "approved", "final", "issued", "current"):
    return 1.0
  return 0.75


def chunk_text(text: str) -> list[tuple[str, str]]:
  """(locator, chunk) pairs: ~CHUNK_CHARS each, cut at line ends, each tagged with the last '## ' heading."""
  out, buf, loc, cur_loc = [], [], "", ""
  size = 0
  for line in text.splitlines():
    if line.startswith("## ") and not line.startswith("## table"):
      if buf and size > 200:
        out.append((loc, "\n".join(buf)))
        buf, size = [], 0
      cur_loc = line[3:].strip()[:60]
    if not buf:
      loc = cur_loc
    buf.append(line)
    size += len(line) + 1
    if size >= CHUNK_CHARS:
      out.append((loc, "\n".join(buf)))
      buf, size = [], 0
  if buf and "".join(buf).strip():
    out.append((loc, "\n".join(buf)))
  return out


class alarm:
  """Raises TimeoutError in the block after `seconds` (main thread on POSIX; elsewhere it does nothing)."""

  def __init__(self, seconds: int):
    self.seconds, self.old = max(1, int(seconds)), None

  def __enter__(self):
    import signal

    def fire(*_):
      raise TimeoutError("time limit")

    try:
      self.old = signal.signal(signal.SIGALRM, fire)
      signal.alarm(self.seconds)
    except (ValueError, AttributeError):
      self.old = None
    return self

  def __exit__(self, *exc):
    import signal

    if self.old is not None:
      signal.alarm(0)
      signal.signal(signal.SIGALRM, self.old)
    return False


def build_index(roots: list[str], out_path: str = INDEX_PATH, seconds: float = 240, per_file: float = 40,
                grace: int = 20) -> str:
  import hashlib
  import time

  t0 = time.time()
  docs, chunks, postings, lengths = [], [], collections.defaultdict(list), []
  skipped, failed = 0, []
  seen_real, seen_sha = set(), {}
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      if dirpath.startswith(SKIP_ROOTS):
        dirnames[:] = []
        continue
      dirnames[:] = sorted(d for d in dirnames if d not in NOISE_DIRS and not d.startswith("."))
      for f in sorted(filenames):
        p = os.path.join(dirpath, f)
        ext = os.path.splitext(f)[1].lower()
        try:
          real, st = os.path.realpath(p), os.stat(p)
        except OSError:
          continue
        if real in seen_real or ext not in INDEX_EXT or st.st_size > 40_000_000 or st.st_size == 0:
          continue
        seen_real.add(real)
        if time.time() - t0 > seconds:
          skipped += 1
          continue
        _DEADLINE[0] = time.time() + max(1.0, min(per_file, seconds - (time.time() - t0)))
        _DEADLINE[1] = 300_000
        try:
          with alarm(int(_DEADLINE[0] - time.time()) + grace):
            text = inspect(p)[:300_000]
        except Exception as exc:  # pylint: disable=broad-except
          failed.append(f"{p}: {type(exc).__name__}")
          continue
        finally:
          _DEADLINE[0] = _DEADLINE[1] = None
        with open(p, "rb") as fh:
          sha = hashlib.sha1(fh.read()).hexdigest()
        if sha in seen_sha:  # the same bytes at another path: one document, two locations
          docs[seen_sha[sha]].setdefault("also", []).append(p)
          continue
        seen_sha[sha] = len(docs)
        meta = doc_meta(p, text)
        d = len(docs)
        docs.append({"path": p, "kind": ext.lstrip("."), "size": st.st_size, "mtime": st.st_mtime, "sha1": sha,
                     "family": family_key(p), **meta})
        for loc, body in chunk_text(text):
          cid = len(chunks)
          chunks.append({"d": d, "loc": loc, "text": body})
          toks = tokens(body)
          lengths.append(len(toks))
          for term, tf in collections.Counter(toks).items():
            postings[term].append([cid, tf])
  fam = collections.defaultdict(list)
  for i, d in enumerate(docs):
    fam[d["family"]].append(i)
  for key, members in list(fam.items()):
    if len({os.path.basename(docs[i]["path"]).lower() for i in members}) < 2:
      for i in members:  # same name in different folders: separate documents, not versions
        docs[i]["family"] = f"{key}#{i}"
      fam[key] = []
      for i in members:
        fam[docs[i]["family"]] = [i]
  for members in fam.values():
    if not members:
      continue
    latest = max(members, key=lambda i: rev_rank(docs[i], docs[i]["mtime"]))
    for i in members:
      docs[i]["family_size"] = len(members)
      docs[i]["latest"] = i == latest
  os.makedirs(os.path.dirname(out_path), exist_ok=True)
  with open(out_path, "w") as fh:
    json.dump({"docs": docs, "chunks": chunks, "postings": postings, "lengths": lengths,
               "avgdl": (sum(lengths) / len(lengths)) if lengths else 1.0, "roots": roots}, fh)
  kinds = collections.Counter(d["kind"] for d in docs)
  fams = sum(1 for m in fam.values() if len(m) > 1)
  return (f"indexed {len(docs)} documents ({', '.join(f'{k} {v}' for k, v in kinds.most_common(10))}), {len(chunks)}"
          f" passages, {len(postings)} terms in {time.time() - t0:.0f} s; {fams} document families with several"
          f" versions; {skipped} files skipped for time; {len(failed)} failed" +
          ("".join(f"\n  failed: {x}" for x in failed[:10])))


_INDEX_CACHE: dict = {}


def load_index(path: str = INDEX_PATH) -> dict:
  if path not in _INDEX_CACHE:
    with open(path) as fh:
      _INDEX_CACHE[path] = json.load(fh)
  return _INDEX_CACHE[path]


BAD_STATUS = ("superseded", "void", "withdrawn", "obsolete")
_SKIP_CACHE: dict = {}


def _shingles5(toks: list[str]) -> set:
  return {" ".join(toks[i:i + 5]) for i in range(max(0, len(toks) - 4))}


def doc_flags(instruction_path: str = "", index_path: str = INDEX_PATH) -> dict:
  """Document number -> 'task' (its text is the task text the model already holds), 'old' (status superseded, void,
  withdrawn or obsolete) or 'older' (a newer revision of the same document exists). Decided from content and the
  index metadata only."""
  key = (instruction_path, index_path)
  if key in _SKIP_CACHE:
    return _SKIP_CACHE[key]
  ix = load_index(index_path)
  flags: dict = {}
  task_sh: set = set()
  if instruction_path and os.path.exists(instruction_path):
    task_sh = _shingles5(tokens(open(instruction_path, errors="replace").read()))
  per_doc: dict = collections.defaultdict(list)
  if task_sh:
    for ch in ix["chunks"]:
      per_doc[ch["d"]] += tokens(ch["text"])
  for d, doc in enumerate(ix["docs"]):
    if doc.get("status") in BAD_STATUS:
      flags[d] = "old"
    elif doc.get("family_size", 1) > 1 and not doc.get("latest", True):
      flags[d] = "older"
    if task_sh:
      sh = _shingles5(per_doc.get(d, []))
      if len(sh) >= 20 and len(sh & task_sh) / len(sh) >= 0.6:
        flags[d] = "task"
  _SKIP_CACHE[key] = flags
  return flags


def docmap(instruction_path: str = "", index_path: str = INDEX_PATH) -> str:
  """One line per indexed document, documents in force first: what it is and what it holds."""
  ix = load_index(index_path)
  flags = doc_flags(instruction_path, index_path)
  root = os.path.commonpath([d["path"] for d in ix["docs"]]) if len(ix["docs"]) > 1 else ""
  locs: dict = collections.defaultdict(list)
  sheets: dict = collections.defaultdict(list)
  for ch in ix["chunks"]:
    loc = ch["loc"].strip()
    if loc and loc not in locs[ch["d"]] and not loc.startswith(("sheet ", "table")):
      locs[ch["d"]].append(loc)
    for m in re.finditer(r"^## sheet '([^']*)'(?: dims=(\S+))?", ch["text"], re.M):
      item = m.group(1) + (f" {m.group(2)}" if m.group(2) else "")
      if item not in sheets[ch["d"]]:
        sheets[ch["d"]].append(item)
  rows = []
  for d, doc in enumerate(ix["docs"]):
    path = doc["path"]
    rel = os.path.relpath(path, root) if root else path
    size = doc.get("size", 0)
    meta = [doc["kind"], f"{size / 1024:.0f} KB" if size >= 1024 else f"{size} B"]
    if doc.get("revision"):
      meta.append(f"rev {doc['revision']}")
    if doc.get("status"):
      meta.append(doc["status"])
    if doc.get("date"):
      meta.append(doc["date"])
    detail = ""
    if doc["kind"] in ("csv", "tsv"):
      try:
        with open(path, errors="replace") as fh:
          lines = [l for l in fh if l.strip() and not l.lstrip().startswith(("#", '"#'))]
        sep = "\t" if doc["kind"] == "tsv" else ","
        cols = [c.strip().strip('"') for c in lines[0].split(sep)] if lines else []
        detail = f"{max(0, len(lines) - 1)} rows; columns: " + ", ".join(cols[:14]) + (" ..." if len(cols) > 14 else "")
      except OSError:
        pass
    elif sheets.get(d):
      detail = "sheets: " + "; ".join(sheets[d][:8]) + (" ..." if len(sheets[d]) > 8 else "")
    elif locs.get(d):
      detail = "sections: " + "; ".join(l[:50] for l in locs[d][:8]) + (" ..." if len(locs[d]) > 8 else "")
    flag = {"task": "COPY OF THE TASK TEXT", "old": "NOT IN FORCE", "older": "OLDER VERSION"}.get(flags.get(d, ""), "")
    order = (1 if flag else 0, 0 if doc["kind"] in ("md", "pdf", "docx", "txt", "eml", "html", "htm") else 1, rel)
    also = f" (same file also at {', '.join(os.path.relpath(a, root) if root else a for a in doc['also'][:2])})" \
        if doc.get("also") else ""
    rows.append((order, f"- {rel} ({', '.join(meta)})" + (f" [{flag}]" if flag else "") + (f": {detail}" if detail else "")
                 + also))
  rows.sort()
  head = f"{len(rows)} documents under {root or '/'}"
  return head + "\n" + "\n".join(r for _, r in rows)


def search(query: str, k: int = 8, path_filter: str = "", index_path: str = INDEX_PATH,
           skip: dict | None = None) -> list[dict]:
  """BM25 over passages, plus a phrase bonus and a bonus for every number of the query found verbatim.

  skip: document numbers left out (see doc_flags)."""
  import math

  ix = load_index(index_path)
  n, avgdl = len(ix["chunks"]), ix["avgdl"] or 1.0
  q = [t for t in tokens(query) if len(t) > 1 or t.isdigit()]
  scores: dict = collections.defaultdict(float)
  for term in set(q):
    plist = ix["postings"].get(term)
    if not plist:
      continue
    idf = math.log(1 + (n - len(plist) + 0.5) / (len(plist) + 0.5))
    for cid, tf in plist:
      dl = ix["lengths"][cid]
      scores[cid] += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * dl / avgdl))
  phrase = " ".join(tokens(query))
  nums = [t for t in q if re.match(r"^\d+(\.\d+)?$", t) and len(t) >= 2]
  ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[: max(50, k * 6)]
  hits = []
  for cid, s in ranked:
    ch = ix["chunks"][cid]
    doc = ix["docs"][ch["d"]]
    if path_filter and path_filter.lower() not in doc["path"].lower():
      continue
    if skip and ch["d"] in skip:
      continue
    body = " ".join(tokens(ch["text"]))
    if len(q) >= 2 and phrase and phrase in body:
      s += 3.0
    s += 0.7 * sum(1 for x in nums if re.search(r"\b" + re.escape(x) + r"\b", body))
    hits.append((s, cid))
  hits.sort(reverse=True)
  out, seen = [], set()
  for s, cid in hits:
    ch = ix["chunks"][cid]
    doc = ix["docs"][ch["d"]]
    key = hash(ch["text"].strip()[:400])
    if key in seen:
      continue
    seen.add(key)
    fresh = 0.8 if doc.get("family_size", 1) == 1 else (1.0 if doc.get("latest") else 0.3)
    out.append({"path": doc["path"], "loc": ch["loc"], "score": round(s, 3), "text": ch["text"][:CHUNK_CHARS],
                "revision": doc.get("revision", ""), "status": doc.get("status", ""), "date": doc.get("date", ""),
                "confidence": confidence_of(doc.get("status", "")), "freshness": fresh,
                "family_size": doc.get("family_size", 1), "latest": doc.get("latest", True)})
    if len(out) >= k:
      break
  return out


def search_text(hits: list[dict]) -> str:
  if not hits:
    return "no passage matches; try other words (codes, item numbers, quantities) or inspect the files directly"
  parts = []
  for h in hits:
    meta = [h["path"]] + [x for x in (h["loc"], h["revision"] and f"rev {h['revision']}", h["status"], h["date"]) if x]
    if h["family_size"] > 1:
      meta.append("latest version" if h["latest"] else "OLDER VERSION: a newer one exists")
    parts.append(f"[{h['score']:.1f} | {' | '.join(meta)}]\n{h['text'].strip()}")
  return "\n\n".join(parts)


# --------------------------------------------------------------------------- P2 context check

NUM_UNIT_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(%|psf|psi|ksi|kpa|mpa|kn|kip|kips|lb|lbs|kg|t|mm|cm|m|ft|in|"
                         r"kw|kva|mw|mva|kv|v|a|amps|hz|cfs|gpm|l/s|m3/s|°f|°c|f|c|days|day|weeks|minutes|min|"
                         r"hours|hr|kcmil|awg|mm2|ohm|pcf|kcf|in\.|ft\.)\b", re.I)


def context_check(instruction_path: str = "", terms_path: str = "", exclude_path: str = "",
                  index_path: str = INDEX_PATH) -> str:
  ix = load_index(index_path)
  docs = ix["docs"]
  lines = []
  fam = collections.defaultdict(list)
  for d in docs:
    fam[d["family"]].append(d)
  multi = [m for m in fam.values() if len(m) > 1]
  if multi:
    lines.append(f"Document families with several versions ({len(multi)}):")
    for m in sorted(multi, key=lambda m: -len(m))[:15]:
      latest = next((d for d in m if d.get("latest")), m[0])
      others = [d for d in m if d is not latest]
      desc = lambda d: f"{d['path']}" + "".join(f" [{x}]" for x in (d.get("revision") and "rev " + d["revision"], d.get("status"), d.get("date")) if x)
      lines.append(f"- latest: {desc(latest)}; older: " + "; ".join(desc(d) for d in others[:4]))
  flagged = [d for d in docs if d.get("status") in ("superseded", "void", "withdrawn", "obsolete", "draft", "preliminary",
                                                     "not for construction")]
  if flagged:
    lines.append(f"Documents marked superseded, void, draft or preliminary ({len(flagged)}):")
    lines += [f"- {d['path']} [{d['status']}]" for d in flagged[:15]]
  if instruction_path and os.path.exists(instruction_path):
    text = open(instruction_path, errors="replace").read()
    names = set()
    produce = re.compile(r"output|submission|deliver|produce|create|prepare|return|package|zip|write|include|"
                         r"provide|submit|generate|save|export|draft|issue|send", re.I)
    for m in re.finditer(r"([\w/\-. ()]*?([\w\-.()]+\.(?:pdf|docx|xlsx|xlsm|csv|dxf|dwg|ifc|zip|json|txt|md|pptx)))\b", text, re.I):
      full, base = m.group(1), m.group(2)
      # the sentence that names the file: a name in "write X and Y" is an output, in "see also Z" an input
      start = max(text.rfind(". ", 0, m.start(2)), text.rfind("\n", 0, m.start(2)), 0)
      ends = [i for i in (text.find(". ", m.end(2)), text.find("\n", m.end(2))) if i != -1]
      path_part = full[full.rfind(" ") + 1:]  # the path the name is written with, not the words before it
      if produce.search(path_part) or produce.search(text[start:min(ends) if ends else len(text)]):
        continue
      names.add(base.strip(" ("))
    have = {os.path.basename(d["path"]).lower() for d in docs}
    for root in ix.get("roots", []):
      for _, _, fs in os.walk(root):
        have.update(f.lower() for f in fs)
    exclude = set()
    if exclude_path and os.path.exists(exclude_path):
      for line in open(exclude_path, errors="replace").read().splitlines():
        exclude.update(x.lower() for x in re.findall(r"[\w\-.()]+\.\w{2,5}", line))
    missing = sorted(n for n in names if n.lower() not in have and n.lower() not in exclude)
    if missing:
      lines.append("Files the task names that are not in the workspace (an input among them is missing; ignore any"
                   " you are asked to create):")
      lines += [f"- {n}" for n in missing[:20]]
  if terms_path and os.path.exists(terms_path):
    conflicts = []
    for term in [t.strip() for t in open(terms_path, errors="replace").read().splitlines() if t.strip()][:30]:
      words = [w for w in tokens(term) if not w.replace(".", "").isdigit()]
      if len(words) < 2:
        continue
      phrase = re.compile(r"\W+".join(re.escape(w) for w in words), re.I)
      values = collections.defaultdict(set)
      for h in search(term, k=8, index_path=index_path):
        for m in list(phrase.finditer(h["text"]))[:3]:
          for num, unit in NUM_UNIT_RE.findall(h["text"][m.end():m.end() + 60]):
            if float(num) > 0:
              values[unit.lower().rstrip(".")].add((float(num), h["path"], h["revision"]))
      for unit, vals in values.items():
        distinct = {v for v, _, _ in vals}
        sources = {p for _, p, _ in vals}
        if 1 < len(distinct) <= 4 and len(sources) > 1:
          shown = sorted(vals)[:4]
          conflicts.append(f"- '{term[:60]}': " + "; ".join(
              f"{v:g} {unit} in {os.path.basename(p)}{' rev ' + r if r else ''}" for v, p, r in shown))
          break
    if conflicts:
      lines.append("Possible conflicts between sources (same quantity, different values; check them):")
      lines += conflicts[:12]
  return "\n".join(lines) or "no revision families, flagged documents, missing named files or value conflicts found"


# --------------------------------------------------------------------------- P5 deliverable checks

PLACEHOLDER_RE = re.compile(r"\b(TBD|TBC|TODO|FIXME|XXX+)\b|lorem ipsum|\[\s*insert|<\s*insert|\?\?\?|placeholder|"
                            r"to be determined|to be confirmed|to be completed|\bprovisional\b|\bdummy (?:value|data|row)|"
                            r"\[\s*(?:value|name|date|number)\s*\]", re.I)
STUB_CELL_RE = re.compile(r"^(prov\.?|tbd|tba|\?+|\.\.\.)$", re.I)
PRODUCT_TYPES = ("IFCWALL", "IFCWALLSTANDARDCASE", "IFCSLAB", "IFCCOLUMN", "IFCBEAM", "IFCMEMBER", "IFCPLATE",
                 "IFCFOOTING", "IFCPILE", "IFCROOF", "IFCSTAIR", "IFCRAMP", "IFCRAILING", "IFCCOVERING", "IFCDOOR",
                 "IFCWINDOW", "IFCBUILDINGELEMENTPROXY", "IFCSPACE", "IFCFLOWSEGMENT", "IFCFLOWFITTING",
                 "IFCFLOWTERMINAL", "IFCDISTRIBUTIONELEMENT", "IFCPIPESEGMENT", "IFCDUCTSEGMENT",
                 "IFCCABLECARRIERSEGMENT", "IFCCABLESEGMENT", "IFCFURNISHINGELEMENT", "IFCGEOGRAPHICELEMENT",
                 "IFCCIVILELEMENT", "IFCELEMENTASSEMBLY", "IFCTRANSPORTELEMENT", "IFCEARTHWORKSFILL",
                 "IFCSHADINGDEVICE", "IFCCHIMNEY", "IFCCURTAINWALL")


def step_args(args: str) -> list[str]:
  """Top-level attributes of a STEP entity's argument list."""
  out, depth, cur, quoted = [], 0, [], False
  i = 0
  while i < len(args):
    ch = args[i]
    if quoted:
      cur.append(ch)
      if ch == "'":
        if i + 1 < len(args) and args[i + 1] == "'":
          cur.append("'")
          i += 1
        else:
          quoted = False
    elif ch == "'":
      quoted = True
      cur.append(ch)
    elif ch == "(":
      depth += 1
      cur.append(ch)
    elif ch == ")":
      depth -= 1
      cur.append(ch)
    elif ch == "," and depth == 0:
      out.append("".join(cur).strip())
      cur = []
    else:
      cur.append(ch)
    i += 1
  out.append("".join(cur).strip())
  return out


def check_ifc(path: str, r: dict) -> None:
  try:
    import ifcopenshell  # type: ignore

    f = ifcopenshell.open(path)
    spatial = ("IfcSite", "IfcBuilding", "IfcBuildingStorey", "IfcProject", "IfcFacility", "IfcFacilityPart")
    products = [e for e in f.by_type("IfcProduct") if not any(e.is_a(t) for t in spatial)]
    bare = [e for e in products if getattr(e, "Representation", None) is None]
    r["info"].append(f"IFC {f.schema}: {len(products)} products")
    if not products and not f.by_type("IfcBuilding"):  # a site model may hold buildings and no elements
      r["errors"].append("the model has no IfcBuilding and no elements (IfcProduct)")
    unit_mismatch(f, r)
    self_clash(f, r)
    text = open(path, errors="replace").read(50_000_000)
    written = len(set(re.findall(r"(?m)^\s*#(\d+)\s*=", text.split("DATA;", 1)[-1])))
    read = sum(1 for _ in f)
    if read < written:  # the parser stops at a malformed line and drops the rest without an error
      r["errors"].append(f"the IFC parser read {read} of the {written} instances in the file: it stopped at a"
                         " malformed line and everything after it is lost")
      step_lint(text, r)
    if bare:
      r["errors"].append(f"{len(bare)} of {len(products)} products have no geometric Representation (e.g. "
                         + ", ".join(f"{e.is_a()} {getattr(e, 'Name', '') or '#' + str(e.id())}" for e in bare[:5])
                         + f"). A tested example that gives an element a solid and a placement: python3 -I"
                           f" {os.path.abspath(__file__)} ifcrecipe")
    schema_errors(f, r)
    return
  except ImportError:
    pass
  except Exception as exc:  # pylint: disable=broad-except
    r["errors"].append(f"does not open with ifcopenshell: {type(exc).__name__}: {exc}"[:300])
    try:
      step_lint(open(path, errors="replace").read(50_000_000), r)
    except OSError:
      pass
    return
  text = open(path, errors="replace").read()
  if "ISO-10303-21" not in text[:200]:
    r["errors"].append("not a STEP/IFC file (no ISO-10303-21 header)")
    return
  step_lint(text, r)
  r["text_scan"] = True
  n, bare = 0, []
  buildings = len(re.findall(r"=\s*IFCBUILDING\s*\(", text, re.I))
  for m in re.finditer(r"#(\d+)\s*=\s*([A-Za-z0-9_]+)\((.*?)\);", text, re.S):
    if m.group(2).upper() in PRODUCT_TYPES:
      n += 1
      a = step_args(m.group(3))
      if len(a) > 6 and a[6] in ("$", "*", ""):
        bare.append(f"{m.group(2)} #{m.group(1)}")
  roots = ("IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCPROPERTYSET", "IFCELEMENTQUANTITY",
           "IFCFURNITURE", "IFCSYSTEM", "IFCDISTRIBUTIONSYSTEM", "IFCGROUP", "IFCZONE")
  noid = sum(1 for m in re.finditer(r"#\d+\s*=\s*(IFC[A-Z0-9_]+)\(\s*\$\s*,", text)
             if m.group(1) in PRODUCT_TYPES or m.group(1) in roots or m.group(1).startswith("IFCREL")
             or m.group(1).endswith("TYPE"))
  if noid:
    r["errors"].append(f"{noid} entities with $ as first attribute (an IfcRoot entity without GlobalId is a schema"
                       " violation; create elements with ifcopenshell.api root.create_entity or pass"
                       " GlobalId=ifcopenshell.guid.new())")
  r["info"].append(f"{n} elements, {buildings} IfcBuilding (text scan; ifcopenshell is not installed here)")
  if n == 0 and buildings == 0:
    r["errors"].append("the model has no IFCBUILDING and no elements")
  if bare:
    r["errors"].append(f"{len(bare)} of {n} elements have no geometric Representation ($): {', '.join(bare[:5])}")


def step_lint(text: str, r: dict) -> None:
  """Syntax of a hand-written STEP file (ISO 10303-21), for containers without an IFC library: the faults a parser
  rejects or silently drops."""
  body = text.split("DATA;", 1)[-1]
  defined = set(re.findall(r"(?m)^\s*#(\d+)\s*=", body))
  lower = sorted(set(re.findall(r"(?m)^\s*#\d+\s*=\s*([A-Za-z0-9_]*[a-z][A-Za-z0-9_]*)\s*\(", body)))
  if lower:
    r["warnings"].append(f"{len(lower)} entity names are not upper case ({', '.join(lower[:4])}): a STEP file"
                         " writes IFCSITE(, IFCBUILDING(")
  quoted = re.findall(r"'\.[A-Z_0-9]+\.'", body)
  if quoted:
    r["errors"].append(f"{len(quoted)} enumeration values are quoted ({', '.join(sorted(set(quoted))[:3])}): write"
                       " .AREA. and .METRE. without quotes")
  typed = re.findall(r"'Ifc[A-Za-z]+\(", body)
  if typed:
    r["errors"].append(f"{len(typed)} typed values are written as quoted text ({typed[0]}...): write IFCLABEL('text'),"
                       " IFCREAL(1.5), IFCINTEGER(2) with no outer quotes")
  bare = re.sub(r"'(?:[^']|'')*'", "''", body)  # strings removed: what is left are numbers, enums and references
  refs = set(re.findall(r"#(\d+)", bare))
  undefined = sorted(refs - defined, key=int)
  if undefined:
    r["errors"].append(f"{len(undefined)} references to instances that are not defined (#{', #'.join(undefined[:6])});"
                       " a coordinate is a number (0.0), a reference is #id of a line that exists")
  if bare.count("(") != bare.count(")"):
    r["errors"].append(f"unbalanced parentheses in the DATA section ({bare.count('(')} opened, {bare.count(')')}"
                       " closed), often a string with an unescaped quote: double it ('')")
  if "END-ISO-10303-21;" not in text:
    r["errors"].append("the file does not end with ENDSEC; END-ISO-10303-21;")
  if any("quoted" in e or "not defined" in e or "unbalanced" in e for e in r["errors"]):
    r["errors"].append("a parser stops at the first malformed line and drops every entity after it without an error."
                       " Write each line the way a valid IFC file in the workspace is written (open one with"
                       " read_file and copy its syntax exactly)")


# Argument counts and attribute names ("!" = required) of the instantiable IFC entities, from the EXPRESS schemas
# (IFC4, IFC2X3, IFC4X3_ADD2); zlib + base85. Lets a hand-written IFC file be checked where no IFC library exists.
IFC_ARITY_B85 = r"""
c-rlKTYK8bvgmJtXCC5PV$YiZfwdwKBMIB&<$Q{fZSBF}Eg+Mu{jL9gs`}oomH^v;vc?aI>FP_B`dVFGm;Y<dn}7UY)9ZE4*<Ys<d%-Yt{~Wtf-2CIJ#
ehNB{NuAsgn{oi|2X4-u|o=6Y3X<}f-)zcD6o6u3_EVO9l9d`7GSqte0>vm-KhD;sg~JuIuer?#%?(9hK?_gNl-huvqN=4WL5zlz<<}S6NhdmxN*aY+M
JoESN5H7AWCCG&mIng*ujo%{_(|t^gJKRyN>wo(a85Ytnj%6xzHc}SZQ-K3WFP^BUn0geNs8P_C}(Cu<ga66HYpQ5V>6_2w2^&+Y=qj3j`x~SdlHWl<{
IXqR52_bHY=T!N83}uj576&d62UJh`An#$7MC@uD&G7k(g)w)hxJp5CK(UUV|@VQviEVJ!L%pr-<Q+O@;ay8OG^t|LYbe@C%1>^fl=$aht^hPv$s?byA
G$Dzwd6F{A>yd&BHe5hCqG^IBXz~X@~^1ac>8}>st8vC&ziDsI>G14{ZjKdq3e-sD0-9AjoVb@dV7th4iqhy|InZux4UQ^4wbwVVy`NyR!18K72c$;@_
_uBD$(MVaa?Fa^M=n}ed#(afYABk3IW;70wN+tV*ec;&hy9BENaD6h4BPSF)lqE~=b0a?t?j~h*G0$2#f=$hx6v2}yb_b&W#^F#Iev;B!>o{%Sg(VewZ
rJnUn0(<?SypM)$nDdqe^r)MtZGA7ipPe)-ZE^c5iHSB;9>C-3)J@_vK-6u&Wd@k-wdN(5Dv(02K!QoX9_lQzFom#FdPp(%xL~`u}u{uV#|VR+jQ7F&@
FC=^I6^M7^&B=$ICgvl6ogzdxN1nQHo$vFXDwAU#xzbx(<9lxK%M;D7h9&yc+=cY}33fz$ijSgAZG}*Ar*a7Yj6Wdv55Gjr%jp#sen0c70!rDC~fuP57
;URNx2WFzmMlg&cs>LN?)#2SeEirfhpP%`p%R1~62V+^BHSlw_MtjC}VFdUJ%MCMngxum!*g6N@tevxCTsU2W6Wp@5QZe)ep!0?+hJ%eX=o92t>h!X(7
_mSNW&M#^O50J9kE+A-z6=((=Kp|1#meK){Eej>@|*<@wAWK|#!fW3BMD^lJ9>zVQbH#pd~{3s5`qy#Xr-
UxdTIszsYcJs-}=2EODitWKJ;D#QuSQX8gg-Tn4QS8F6%EpW`W?RUHbX{QCU<hNF#>!NI&k3|mM?lPh24*$_RBc#CUE0QZSr(qrL9a(91RqXdSGp=6B_
Rf)z{g`IxK(MAFr#o3d*n>L66vUO4Mg~QA)O^AjJbNgv9#WH=-w9lTmkBx9Q7k0QXWqQZkBDLuxG(OIMKQ9FFY@HJm8^xxerQ^P8_Z(!d(HE?mI)lNU0
fO&rq_Wc!FJXVL*C;WR7(xY@QL^R7h`~S@K6t4D)y>Do>zj7nZW)8(UV_8I0tR(v<d1T^NHK{nBxvW~lR40f|$Jq46MvlhMIF7gp^MImIt5FQi)nAEmA
r!HCAL0~-)-f#O^(WayN_krR6DG1=d)ok1JUHcrLWh7#os!BITMFZ@!>qHEGPkJS>Jv(yt?&F%qTP*HmnAn$A;S7&CsL1&CjctgPiL9Nm}efD2y#S~V7
XW(gdawZZm!(ckH^VD-A1yc}?U@`b=-j&GGIRT|XwkX(AMhF`vRwQ)B{p*<E#CZw4TbHsQVjkH_;4-1>iWPzl+F+~|kUlQ}Zm`t~s8|%%3v^hhm1QukF
kS)qLLt{d%5t0wfFA@x>H@Q(gNJf~7b;}vI9RSaS=s?~yIH+Zz}gJXPrOe#edyR5uSi9qfVG*vJET0hSzTmUs|^B66#}#tk74s+i`A^8WSLcQOi?N_X#
0~gxUJ5gW4L$_mgzGC``#!L`#nn*_f!1h{zM+zyk9R_Zr>ZqUM49W`;7y;0<7N~mz?3Uf6NSPwV+Vm?93Z7?b(S-QrLNXtDyk(>;>iqP9QiUCv53mJ8|
clE$TCS5q3CL7ecm)u3)`@*rIGQG+rozlM&cE<6wZ?a13WNO7a-PaBk0tfq#I_gbx}$N>9XZ!fUaw7zAC{*D{d-;0qlA!5D}tKn(@~f5*DyRRI+QuRX`
}$0+3#tiCBC>N(;r20yhy?m2LLDDn@U)(bI_r#4C&kc>3hP%ny^F--eNsTM2fNXkHlva}Jo40*^h>+<80Y@>-gw<{(`bnA{{Wt{0E#qCPvx-SJ(oDCA>
5e{FSKRQ&$4q0%;Q9hCbip7E(z@)ExvXAmJM*-=3ugs7gq`=^7V{E}F9t7&C$C5f#<8bIj*HXGB>Y5oUBSSK&fYku7#_24EyI((aM%P})SdE1YjV5+w^
ccr0Z?_@?mIcfQ+@?932FsX_bV;db+!h5*L@JJuTqa}!Wz&2zW4a*J?uWrxa8p9U$|fHzg6|UU9b`gpifN(&wGOx*54^6|^OUjzq80Q8Fhzu{n|?lA1K
c~#C=DF3KQj0z@VS`!%!K!mdsjC+TV7#5Vuhd|;Y)l@j)ocLYzG#lJc1OE{y_+j6bXi;5|1BpQ($A`!G*3rhFu2_sR-^RlIgT$v5P39xcKBj(f?~a>`=
Byyi_S5jZ)uf2Vvo!szJ5G(s%mwG`(QS!HA>4-+J3#8y|Btrv9^<QxNO<9<aeGW7l<JhxZ-HggsJSuqw>JO&IDJFLUukZIbsMDM7ywE?6E}3Fl^xxbop
fbz$bhWb)Y3(-G5bB1L0$uguJ76vX0+;1iaK(G|eux3D@XXU$L)#+|kfb5(L>d;<jF2tI>cwoVy@N{)EH^0X;(Re2M=CJ`OMK1t}iD9a+dk&c2eMjmZm
-PCx`^K!m3!A;{!5ol?Y!^e@+cTIXorj#c|vaeXaBL3wt*0X$48el@fc}WhV;jAi~aApeAVHDGd{bH67_fnk#+l_bttOG0yY>&!5*dV&NSEGbQGEr>V7
qhgrKY)4E!9i5-Q5sNNf&&-j7P1_sY|?a^V^n2piqQo-VG!D6JA(jj7qFAi4`ikBekIvTfkp>w_=5Jo5PBnbzyMC|kuwzX6gnbgFFzIUx(e`2aN_v1t@
0sPD%AG<n5DgB1YsXW;Tu~S7X_H@+7N`egF)AjD>{P-uHAgog&g0Nw2_qFA-6F2*Iq=AD!P-vh2)x(IMSMfNlCVN*vZX0z~#B*$&krNi=q`Q;>AiTlA9
MzL6_-WLVJI7J&ADYu?G_KIy>?dAucAg4;*<T^O;fs6^a_t6a{1yy>orR$gr}$Gju|76rU*oyywa7oe5!2cp_G-$F6PKkPIC=zH|tN<5YziS2e*2F;TD
bpnk3w5DzmFP7kXSnO1~8aOA~~?{vF(&yj>FTRqv3@u2As2g;dSD1zG-ySQBzN{|e-5r#bs;K(L@f2jlXexk1(@-QOjspuPJlQ~r(#oZSmxNnFNp-Es`
L$P%;m?~q{3Nuc~fCgb#?wtJPkBt>$0Y7Vb{B_2B8Mx3&xkI@2g)nV+Bj?s^b&atsJSMGm1Pf=)RbFrukokluvOHwGtqsMvhp-$mv@zYY_4CMt!$CsSU
+4+3xr{ke^nymFRPGp!B_oW#wUT^mqWV`C8Vq({$whIX@4_B*Z9-MXo5SeqqzS!sk<sMP(D8g_pJPdl!cgJk@psRs4VaKZB?Ca&-4b=2D_bFpS`M9h$a
s^RSW)@lQZG<s3s@H3okkNNQ_9Jd92oV%KzZi+!VAzhHdj1NadgJRg5}=E`@to59?HSDfd*yg_*^U@H=^=_s0HPOLhnrnvq31-0K)LZzO=z<ol{OQ-0S
-AL3q|k)IQx};Y4SenU{qOA+G*X$YKJ8l8iR$jFmJ>w(Te?$-=$c)~vk6s(C@j!;g|`jGv2{rV5I!2zf1cykTr@p1(d>>xw<zk|!@?B9rl`5j!v<1tHH
uR!n9ymQ~FULVG=c$ALJB3Mi>Uz&L~>9Ctm1o3a+-9KM+Lq6{u)T`i+XB$j~<(f7Vdc3JKcq#Qn8!~J5&gy9^st5Jm)-nQRWnlLh{AWH#v-42R*br6c|
qxOVe1#CIC#VK>;p=QY=YfZpW${ZC3K@sg*K81*sa0iMkT?JUQ!i<fuAQ8J*b+1OKn613o5m1OnU?kKL)#4-mYM}5kCj2CVYsL+EY4~I<a60Vr0%Ecd5
nbUkMh<N1cx*=~A++i;@qJQd8;LOQlw~l{PlY-&FC*7}RVjKpi_I1e<{Qg9O(Da0rwQ?tC2#pKLjkd1OZ5z*CV@+jWd?ze0^x7{RHl5R^|+)R8o}KPZ_
(zXg$dW1ja+A-$u^n16He5TH#DK@;?Xj+ld!nNVC)oaGn&%LxOTeAW5iVvXciwq&yUC&zmOoiJc?Y)OP|Uj4=<iY#XKf1!8s`o?8sAfo+96A3tHhfo8Y
c?!NUyO#Sh{7H=%~N)3-mRF@yok8l#USNN<ha1KAQJDI(&RgCIf0irT{o+hD#0@<CVu8AY$%P~2Kc%Ay1W-O>44n58OErwGoEP$}kxoUdg(rUENgG$7(
+1T1h>iTG47^U0cUxSr6dEw?C~G79LTGi&Azk*xPi%7l^vlRjj+Vf!p2&<`B0;c{ZjLQ9hVSidFeMHt^#L=1TpIa%+VJ<$tL;Rq{mZYe-7iCr&JMC4z#
D%T~VsaTPX+iFzMrW7y?74&kr6W~3X9I56v&<`x_ej=|a9Xpa+HG4<_IrwHaHTPfxWRlL-S}AEPUqxTiMA`J!vP&m0D`lC&6Q93ioGFl!t((4+Vow*Iw
=8*@pd0e39F?JAAFdsC3e5ge&r0-MN0kOLXwai8fv9an8rdwLFbZRBmGOR24ooUh(5h<M4l0a2iS=#efh`ns^3;-x%!WExN+vsNZS|1DXVTC}9Gci!uo
S<t&bqKbh4fMMCA35oHH;%n2kRR)Q!u<xQsQ~vkj2?^wdRNbiuY<vCEC<j;6j4J;Ffm-oZDY{^Z46nEcz<WAWTr+@${1hppppMwI?!1JvC8#75HBvZ)N
ykxD*9SnskPp>p<SsRG>~9$<P!SaR_}_ccFYUR6yja$AsAzB2!Zo768<SV&~>(GbdzPQ>rep$i^S6;un!aw1=P`ocpn>Xy~1(B?!;2LEv<RUwl4lK=m~
chX5by0-^p;c!p;M1DLNte`4Q<fFiiUD4YzVg<Jf{eNqAGBZ6?exf`?AgqxK{?l*5dP`Q29bwtBqjJ&F}ySU(4C=z2k9fK9M3|M!-F4-RAolQ_AAUZ9O
(67}95t1Bwh>Yn~!_-y2D$mq#uoA+^!l)_W#Y%-&gmIZ#1&sQQ_*Rn8TDx(nJnNLD=q&rBq|}!Z3ejxYZct8ybH_v8Tv0PAWaxN-RUJE~dN+fjs*kFTB
FGC6-ZxGs)ph`XTkj>9VY`<UtPF1P5!vL{HK1M`uC%y;vR#KJEy~)TmFyCAZJKFS*ydTP$~J{*d){pjeuevoiw%fY0fy|GxYQv)u@{j*x}Q@*>FtO8E^
2Q4hh&`IoiW4s)2`j3%P^S#yo14fnO*u@OxBBL>4qgbk&O#$3So+0VWCb<)wqd^{EBiD_Ck(Y`@$$=TqO$`RhXm6pbdL`MF~7cEcw+&_O`b=DX9LUrRn
Hu70$E*@<pzwxbqts?VrB8-Th^WeLWnHZm1n~n#uj=GL!pvGO|CGJ-zbc^=U^d`>hP+FZX5${|dA9Qgd@7gKqR)BECD@#@zhB%52;j;G+P{N5KwodqtZ
G`Fq%h8xL+asCv;a=Gb;Qy_7s?PAYPVg@V0^^5A=3WpuvL(41ToFDop^%gnwv*>%6haNBOCU4VM3@|gg1LcH^-X8OlB;Kmz}%st!Myqi7g@OSSLvqD*L
vwCdxJJAM<@vGOFffua1uXZrn-rhueqph`>!EWW)47Lg!C9s0rru)pWzP_+oU!R%Q*O$8(Uppub@L<SFyaI_5y)qU=H{ib7(oFlR!c6<3Xr_Jn1~YATh
dJMuEw;_Z8io{FVd5%gN=*&o2!||z?_-PY5c{LTEuz{;o8@&-7(ccyMOj7_>FQ9b`HweW(o6w0Da5Wz<PvtF=a0zK)A`nh<Cj&2<5wH)#xGxOH*OWU9M
CxYQZwJC_O5WocPL*Y2Inmn;%8+R;%BOb_@^oh@r&&&#5F^3VbyKUAv41|N8ib6+)_x|rJihSMqX+&{toux<bhr5>~o`l@NIBmWEhiccgu3l+<$tDO}I
7J@<6_m0r)Of-
utrT#@wPxhC96RV1*Kbd~X0ZM1Ddu8)eSin4`ntTrMZb*wXM@2ji0ioQvhQF?+M?=4ajZX5V(3?cdZUyTlOt(qf2xWwXOReWM+=kwXSUu@*Sl(L%dm-T
VskYP%uz(e0-FvDfX<i@DrfudFuJWBp9Kcn_;;bDf*k)y#SsXN+Yi==SQDuWwesVx94&Hul$__Gf=xVrs2}C(vrt2}YjPhVZk+`ugG!cFLDK*(873-n{
st#Ju=yH}m5E7E@xPV^X+2m01{f=q+7PS7~z0O*1RZi%(u@Uc94~@L7qK@M)Em@Oilv@Fug_4$8q`!Pr*RNrjE=r%D^!D<ijjy~;9B-?bKGbAjt&U2e3
q{j{w$tzJF2k&>EswV@r#<pOg6wmohva$>cyy(}@L9mQo`$?aUx&`#)?y}SAC&Ste1L)y=~8q$8=uOaP5BiRaz*vq$B#9ki8@by&&u8jE?n=QX2oEQZN
T>~fl3L{cdL`szkC5~oBTWv5)MbP?Qtz||5O#VT89GSKN7ZrxIrhv|3OM7Xtnk~ZcMuTkVmkN7Y-Ac7ul>ZxA-EL=E`{fl@uN9WA=Qc~%bE~E6xy91;+
-m81Znbn})-_Jo8%G6(=M4t1m(>Qa%#>ACCHQ<?>s9VOjEtx>OFXZW$ttr;{j!zqsS|y*T7tf-N$Tq?PW63fM~hTB+Payl5`yFNZ*9jaGc8wi+0S>5dX
@UE>|eKO==Zge-OlXwy-ZuBej_mco9tW3%>pRmREyb!-x7LVGUW_$(7Tw$vghfDzg?@XOPkrtx7f^<SiD;9!6o9W(@mDIWu~cKo3PfU0=4(BO(iUsu4?
pJD^=axgN=;lLicp<hN*@{EE#Rz>q!GL3DVsiyssVV)`q6L+l|7g6lVefYdmAA)o9T~6q@UYsF<nQjb6j3G84e!Q=n>E`pIT5`Wh3^(+wt|B?g~Yn=Cp
nt1LP%x3K8E+|goF$rf##oPStmzO!Yfl3m`-y8Y(KCi~6H-Rw6lTl4AJPBxw>F|@Vv<v_-sMwci86GKVjU9COKtT`(!H{W2Rc{Cf$lQ-F5R#{V`AWD0{
-NwLD6>T#M%F|MFNt=n}C##v`<z_QSZV72h($3#%(RjX3i$*bG?Es(oa5})41FPAIR8q<eA5RO0k0%v|kMzW~3CAxCbH@^g^`=#%RNlONgT3U|R*>8V_
Vs3v+t@muRa!RQ1|{zlr#o9dzR^VS<keP*gs)U5&FLFV7T<1}s4B)5O${%%Ff}xC09=$j2xG%f)y9Tr+Z!8d7KPGO@WN&)c%hgEUR0X~p5LAQKiK(BKL
Y3OF>tOg7TBc@=r|=n!y~N7gVV?RhEf@6!B@;Gt86F&2{^7ie4#5e$urCb73-JFk3hh+2?VUeDSKHKB-k)kbX4AtC66C3IK=l2SF<ntE#n8nS=3j0f+V
RqBRg3Ckr9Sbhf+VgRhY`$6Zk(qK(QA^u)mUtsoviU8Ly6Od|DCL`1B*L@qcGrV?O}SK`MdnDbDdnG~<tG#vjp)4;9TA3QdB-(WQe6wzhi-
fQ)?0$WsJiuMUbl4%G<hm@;tvbE78nalZIXA}PBgm5aHwKsA%kt*m{|-#7AdNG#^=SbH0yCcZ<UW-SJ7b?n)X_|Cs&eCPkxpv}OHUsLhpSjLeRK+{N5W
T2c#6#vHtezuy|U2Q7z5kvYThV(}a=|k8ncRZg=zbh?`QZu}yDoPk1;if;rP5*A;rb!&R&%bXBYJkyg;gY8#U+HK_$8P7EnKGhUmbi5G(UJpS+Ehkkmz
dUPwTx*^oMmwH8hPqnRpc6RrH>O7TNJWI#r`LT&Hf5U883ssKVoYC28Qrr=lr4o3ws6wGd$`R&#V18_PXYQt3&l}d-s6e5{MEZw_9nAAHw%YK8agy6R`
He`4JZUBP{r_!h*jx_;(w_I#cD)s`sjm1r4tTHZKT4SO`C&0gWbh4naP2ZanIS)L`%m8T*S|E`e>by<^u11`9QHI$;n+MODi3kmtW$Tyy6}kJ8N2x(W1
0@bg0kKQFp^kh2qClIay!SiILE2)aKR1_O^-_sD8{jE(*g`1~XA`N0C8A0XB_j0oWp-Y){W;r*f78HAx$gMeFSVx~3z`6Gn-
YeJ|Kfb_Gm**`@$QuLpG%RuX0v|NpBZU{bNu-Ddig<^;P5u*JgMElku+GW2NVze^}(?{I)e{kG(ukUrKTC{S72?M9A_{DI#I-gOKSnmN|OyOJPZHMa-o
*P~_u)9>Vs4cv56!hrc?5(3u0~v~Sq+QK6N0}#2{?{cRe0BUt^nK|q0Ddb(k(7=YKn7q#9DAuEdcJ>$BOih4KLXW%1gifCRR0mE{v%NRN1*zTK=svu>X
CsUYVkJce|2DcSpu#U9=ScAR^}_pJ!b_+F=rKyVpO2|FdkofVc8u(x{$$F?Vwxq7PE^_m>>kY6(;M9J9p`PHCBiUEBcS2er1%hTe_OLdaI`yDlb({11}
0$LT?E;PSn5`Q)xR#HK&H78bNi5>zW;0)7WFgSu=~yYZT8mM$I>Ry!j+O-tdMuyT7^iI<jk6(x_1Mkh8559Nn_Y02`ih48J*rN?SS9x!T5|4z79FoQ?B
cHFzt!*}2-n&5kTp>U#(7tY3%0t>&0ic-}dy_Pq0XThBY%mW~UDhjSLiq%)p#n=>8>q{rK5#W~OCQs+GXX*CnOPo8F@KU;iHX5O?F{5?<e>ukAN<iA?O
<T-71)8&1hy{xjuycK-^pY(ne|9VMV-ZY)BvWM(GAvvQwou&`jJe`u<XqBwi%a*^GKPvT`s_&oIAZ^4?sdEp-nx^BRW+Pn8($;vH=3Pn$N!yS!*FvwsP
k)YP$$k0^pWh18mpom<FWL!l@@RBK)8fBqYsAjW%MAMW`z#Ia@7H;r&hOLKb+R1gi<dNC{fg4n(jZ}wyetVB?u<}Kd(BFd=02&}2-d4KZ&rCxVr5#5n?
*KVHZ4AtnvM2iJ)bUHjUMz+w9X&kPpc8Zhehdp$uX-
wmkv1!hGVCrp{~_5Fr8P`hpeLStOJjj-9cAPI*9rQJ7kYYCuBA00>x+8`}ae$)C(Eg2gz2K01j_H7pW}e8>8x^tl3~4fem-
lAL$G~A2!l7Um{Uzc5gkK5vo-
nKWxPgt@%4^+WS47-Xya%oQd;n)lQb#QW=hJvPxUM>}NV1L&GzY?7)AI*lC@`e45dA@@)0=oUXF_00>T?OCj_5WibbG<cG31@}{J+*za-
noCXg-K)(2q%mjacebM@Joy=&pF#X?kx?E-RM^Un${ZNw43QumuZfJz*EYVt{kaWrc{3FWUzcpd*EgrI2O6CmvO$UffgU&ktkv6M+#8tFmt8Vonw-p_&
2APcHH~%#1b?zNlydcjWvw1S3v#LXu^NJ?o#VVP>`r&J-vskVu9>S5qxGrJREHjvSBbf8hm^Z&)<S&byE(x4|U0i<m8IBHVw7JnuUU`>{7E3yTfgxF~7
SFv|GJi~Ov+3#yy6Xo_<=G7IVd^&h9zSLGf6de7QZFvSDzul)X6Y(SrWwrNM!a}Y+ZIV#SAevNYK!jlF|~jr+$3amrIdh?BFze4frmUEN*xl`<g_sSAv
PQSf=z7aXSQsXxJOiqh3P{#gDI+<4h64?Myr-O)FaLT2L=)9cjW^kuhT5hd``lhF?~ssRn%fX;?`g>g*BJ{T&?po&Xf7_VUa(#MoA7-lDkisEa7htpvj
7-I#8*p`mcnINo+uOemZ}|jb_4se4{^_nv=^zj)~$)vnHcrcjO6-7Uwz|y)0j@NOC@f8)bSAJPJ!TZT>!YtgD%3G@;BRQoO{{vj=YugS>>UZdUmRrR)c
pG&A!3$t;4?^8rtR_Aff-cN_928}h%k!o{k*@rukzRpz&5m2cDP4|DP~xvR{bROTAE4cDnvxXZAX;j?z0wbQJfRYj<Hw5}7qt=lAj0p?dgnnfS8%|>UD
Bb(N^>t@feNs<4*!T(LG_t|CxZW2<m<2>dmS=+#mJhmF{{C>7r!q(ZWazWc{bW^Mc%<p2p$``ZIB7?Q&!`8$2VccHfC$yDL8DFcd!&c+#e6bp=XR8c%C
D>`xC55p+(Mx*YtoC%<Y>YV>Hx=}-Po)%%DM?U+|1iiJn>5{+fH9-;#!jv9ySs<;0EMxnI=RBp^NG}h{rLwe5<CFEa-C+6Pb(D|r+J=a^HzJE&8B#pno
e^$oot?g4|$rExgV~{(Ps62e8m2dE|%-nLEOXhQ6_%V>Q(wRq!{lY9CcIkFn!SBmu{@<G2m7&+6U~BQdiye>mH$Fex&ZvjAm=pJx7~1b)7Fqn<%xMA-a
2dWN{Zc@GZ%T%S7$I>RCbL`<fMQ>&uIkd$4b!FzAGcgic#TL^Pw))K&yP)8_6D?l-hZ|37VR>jr;QbC_|~+}&6HR_!uk=^u{8>Rx}7ARQG1nBcXkd*VO
j!cg7)*JMrbXak4s1{u<zCf&dyDyZ@~DpPM(##q?qp@F{$+$OV`ISC8F8Mbe*X$j-7pFwPv1cx~E&^4{WD4Nk?okM#rdzoZ^$;(lrK#D4}PYEIM;;(eR
Y*vS~Xo`Bq(-%P?+L|(2RE*Ig=f{B>5d#j3hb1b*aMZ*W{E(|q1l*{}5|r^isI06Jq8z24rzyVHiFZFE3<w^&Gw5~Y)MZNI2klEld9=3_HS9@U2D8MA)
j@lu!a-JTx=D{L(=6^-jqx&hWUP$Do5_8nBnr*eUntv;)8`jdf*=Gd-^k$#N;R_0hF6i&kT*NkQ!X+@D9+A8p+N{8oS@o)qBdcTms7zgvc$6GC*RXqvk
+M4uya?7-cy(9DuM?cv@f&>MYZV)BS2E|KracE)TB3(V9s@r7_ycMPNxjo+#Fa5nbvH+DmJKsMT0H({vQ71`0(({o8KAfiIM)+tPb0>8}jC+AWu#Hu2O
7J&nRuu3=7q4+$?76XG?<`yx3k<7^!zqnld!t={DTLM>N!tT9RLXt`n%T`c<|rHpQ@d-?g&g1HyDkxL@+ICEwB5^dZF%TXpMddwj3oucr&)$LiM6*4Ss
iO+Q;gvo#yt40ae)?8W!qdB)Bc`3$7SCphd0tHp+^%@JD+O;^>2<eB~l)trWdSQrCs2xPZglPV;5cvz<5z>rbx4mxyt=)AfNof^6Cz}=yT2dqnn@JNL3
Z&8Pv648rZlAmm6QZ9&U(8IkM^hN9M&)Evtr~tP8mnkq*D1mF5Ar_Bnks#wX9&}2o!69oh9ktk$wK(_-fiZuRlU~H_M7czohKt3@{fVQp6xt)5SJ@|UD
+FqqpgkV68vQH>C=r;<lbLEj(5wg(T44t>fOWD;@?W?Bg)NK@bbsDIp>08k3ov909Ibaqf=a%d#XzKoTxw>t)0(WdVz5=BEtxHax}<J5*036mSwpj$4a
rK-$}?3jR1A34c&&6cFtti9exTEh{G@VqqWC@w@@}52AD?ilG_7%7naqBatZ+^$()iNIuTAB7mJlF+;(KoiCgFz{?)4e58)8C4u0-$6e^}tn(nzvpPk!
73!U5;6>Rq88Q`Zs?w@QFYB(MzBl6v-vJXMRM+iWlbRK8m=)GyGX#oBE)_`XCB`DR7z-DZPM175b(7$nQ3OyM>rQ$W={3c#2pn^Np4&7T+3U-RTSyGN-
we&9M+syffG09U~SutUpL0z)CQ{PlA-U#yq7Yoq-7mr1w?42(AtW*QXYfbkhw4E=k^$!U)-T$6cP5vTaDeN-6?xrUv^V==#`mxTK4Ml6Qcoqg&lSc63$
7~wJXBT7SFAF2;%AniS1>&+H_i;b~x4gIxTrO)<mc#GP0^&Gba18+8r%SMG3%4nUxES4$Z<mXek;Vw}@56yeS6xkRk(p}uIu{WsEG-|gja=7W|DQSW5-
+r=O@$v*f53t2NyJz-@aJ$Z?y?pUZf02tc-kl#ZLMp)Ef<tfe&Fw;&SKK8y#o`{p0XT`NG1KxXdntC~)(SWJ)r~9Pa5PONnEIYJe`YDpEMi!S^3KM*q)
ZUED^QplEu&cx@_p-1@UuDgKDjs2--@yM6MVwcVm77OBB_+XSM|kn0YHVEtU;C#)mgd&cMugDO;c3SQ}U8J%NOX<X!Q&DLPpwRl+58`K^nNT0VmD!Q1@
H+32BdArD@x|+i4cNUX$PA9$=Cz2|0+0&;BMCzxf^FU~1^Zq1b%6%GdW2B8;cw<gXOkOkoWZ42>xJcZygg<@Mm7%#SMlf(=6vI%Db=b`-kIr6yHt;~GE
}<?uGluH0(TaVI{8@q>c5RxIuqLr)yu^g+Q}yY7GsJRGgz;roLju2Y9lSJTY~`c471C&x=a{B*h9Ke6EF+HJ)`^hZBkz~V=Fo#Dq0Yg0#?w6c_jq3>YS
+c}O#WC44vhJ+EPGVbjF&f24NQGtp&b`@Ul&^p%XivW5@=&Ax0b?hp|_4E<CNMNsH*N{-YN9h)VxsF|e&T~a5x+8Rqg1=_nLjoW~kvnMn`x8Gq%Vqlfe
fEnKYHdMD4LeDOG2WW2LArWcz?FKCCg>`Kicm~-4%hd+QDnSZMd@=!?J332Q?2-}kIxki!cNwoNR_Jn9y}ap-y0tIa3d&dHLq@*QGgEBF_uwqXcfT%_B
wV=aGXA=*%@~8>PzniB^g5&;{HH7^6c?3%}x1JA&&sa*Akn{>{+Fj`l@FV<z$sGLvW=%1?t?d)(O=DbCZ1bi~RDLI!Y_Le@dt8nWB6~F&ti{2+H24%cW
h6v`gQy&$vUi2gmm(Ob~SK#2p?wy;53UQeO{U^qLk>#hFQ>wy!N@{98XK2m!x%PvF{Gbm}g31T5O!KA*iR--Jkbsje1xv)PFLPG45&)J{2L-Jh#`J%za
~p0udWS4lG>O6P8^q3^Y+s6gA+eez3~B`9OF(fhu9R?M1uJX)$~pw)ntsXNCe;k3pu9$S@Em6^7P5`bl6Yj^@BXG3&?p5yr>u#hEsBlFZpHNtyIHiJFu
&PY#;^f#hw%C!DOog!>vfqmm79oA+U@YU(q>S5@WL;JwuNNd#*%$>ZZrPn|ePx2PEqzZY9f<m5Fj~ou{E#Nv?-9Pz&1jtU4JfSZvD9;QYhUw3h$Y&;d4
`Rbra;RD#lY+_?=Z`ZR*)iNT$jXZ|)Z=5dQOycJfI$@pH&8h~^w1NO^%{6|Q9B}bzaAP89U&4*2@Un?raL9}u^9)_emK%YG0%Rs$P6aWb}cv;>5m36E)
cVxp^@>?_juQmxc2;bClPtX!tUTNV>;?uO(>vj;2wPc;aF?e6~T=X^mE^{anFym3Zg^2lSp*?-n|t}u=&L#*76}fEeH;-V!&|LYMo%%+UQz3&)svco9K
?IUn)ZO9(EFNtjC%Lo8Kh*ZqN^%(Y4n(hU$3%d!5z`^Ty#ZTOL=l{V<B?adVj^J(Ncm>~LFALP;?QS1;qPJfj!rI$_d{opnz&X&bkTd^S}I5|!aroUha
2BIkma5<*z~@<Y)g+!@h!p_}u^bVXfbHfZ7|OaIoaWdzjt5PN@z-hMPI8e``tad1!m+>-yTa{>s!FgeT>C{Y>2AKb0KF7(0DT8tinU+PkGNHMfdKMcmB
SA8w5FX9}CTSj@X16BhLW%mv$!k&Ft#!|yvr%m8`Jn*_+&pUK~2()$T3~vC;=$qmVjYHqKvU<a=d&f0NNhtJY11Nd{yo*)<I}x#Bre>W>{==J3)1O*>j
DRk5-)O{(mT=T&@zbVM>!aBnm*tYp&EC8yr-^B01s<)A0Wu+dW^K?|<G!ngeJ9_#Y{@TfK<|+jmM#8EqXt;?jypQ^qoIPgR`XGbwk-yqY{h3?!u%{~06
wYnI3N+OY@so|AwIdi+CI^EEBn_v&z3L+xShTpE^tYVU!=ncJ^G*)n2-_2L(}7<W8{X+oS^vpL?lJTng(A`=nwoqO3}I+A0%mSZhWw$R;tuPM=1^5JqA
UwN}gX@4OAP|s=dmOfM!2X8RF0kP^iTvEW{ct1RDI;c-W!pl7|hUtl+KFit?Ry5Z24dhDOrw<YmKm`a9_eH2ma|?f{MM+O)p#ox$j!6BH5FYG!(E3?^$
BEfN}d+~Lvs`z%{N0iVGjRLg?1+6t*!ldm%1^I;!Z<4l&8e17&lPx4>9?f!MF>SK4E*rDfrHiyAr&rm#mAJkKU1*?0d(VlmAa6yKOxL%WjSQ^FXJRzQ_
-A%kFpeb4x2+OnYYiyX^(o_(xKcy|Y%Q%C!=PLd|NJGrCi1Yj%wE@J)v}|KUn-R_th(vXlrYt%KO1r>_dhC|GbGzb*rDfIERSHoYM96vAo2`E`9PV>Q^
Z=OC_+lqxkE(uk6vByP<Ja{^F){%$&4c~dSwW$7!r#oO0}BlZ+w?Tg?iE;pvS<{<N2W;|a}>=Ghqfdo-El;)PLe6xCE987OgJRvMcZdOrz0%g&6tjfA9
NgFl|(3FhZ){FsM^wxRKR&XVh_X;Z}14k7`YNQO<~ad^iko?;Ep7fcF8*_nOL1L;_@W&(@jW_br=95hN3?M__cV%7?R8;^$rC!&iCa#OyGp30w%~(<JJ
Jq5iDJ1dyf}0eD-Ivoh2!5UY@#EwKC+~<(ppAjM$**lmQO7qGZXeGfQBl@goRl7XzeIUc_h?{g8U`SlPO?%K@*|>gCCO6?w89DupX5eRC3VzGthol+f`
uh_;<aKTnlNmMG1s+y7Dllzpo2Oo&8Ad=fBEztUXJFK>B+2RPBZYn2WQ%-L*_i@jTGoe3a02GTxW+~5zKS!R>=2F8&?P4;?=oY!Qe!Y@_pjsIkB;i)k>
`aTf+1yN}cDfj0}tWpiDbP^i9WB+i96p|@Gz3K@%Sd0sf+{k7-NY%U&ZtW!j_NmI+Dw(E&0^uZ|hfGWvq^vb{;8@X!xC|g01`VlNJs3t?L=lobLhjIJO
DT*hkxF^g1i>m+wE8S~O+Qx+u;$dD*y}RdgB$_9f$cr~2|~GdKR%~gro+O4>qNkw;+JzrU4(YwPm{Xq5=mYQh0f?(ZST5#!^Ja>TQ_6EP?lyc;B4$|k+
_<86sY_ZPJ0&#KZ1#;hPh6+m4S=CwGP}Di1KJLekl5SjRCthS%jz5*$3RuSN%MhqK{&pX6zsJUo?Moh)-?Jn~@^Yp_PF<pWi<{C;4A3vJLSdTW~v~LLR
Zxj}ozFyf6&H_w-yi2!?R<gcH6aQbF@QKSj}$RjQL8c53Lj>oiA#_P>xQ`kb)mX(DC`bB66N9^t!Y&f{aAK9bRF&<=*n8Qd9X^x<A<MgSS@oz8gVyjG0
^eMM5Lt^Gn63i8l$+7(`06`=~#(k{NXDK*cwt%*mz`6Lc($8i7pOZJbasE@XlBL0#nd_mX;F5w%$Uu|^c7A}w#W?}Dbjcm=H1^Ht#&;Fe#&~&N-MdK(>
gAJ|Jg9-b=g4`6vU(zrKcC+n5ctI84J@6zUC~LKs-2&Hm?M3`$6G(w^!~LVhelzschuDg|MiP(N&OH-!FIR)bl!zUe)glA@;tgpKwYdi0`=nvx$ce9u9
%e>jM0Ll|;*3-Rq`}RDJOK<luJT=Pey3{q*+bg-
bw5i-Ps!4*EC;CJmVp7qnS1<Kd3Q5?jOlLNdZ;Twg=XZZyt3OJydh0qyvG;`#(S8+8re3RUh<sHei58~II-sB*C3ltDbGTbsvfeRakj!OC|W<rgmqV<c
woyl_BcGK=vz8Dv$TDPG{mZ3Pa?bvuy}*2dxPSzz><@G3&^nqd3diO+2ovs`!RXHWUYJtq0WGo>4;8JP^aBy<c*FJ&0fJ<x9&KGLpKF)y}IMh_1~mE#-
0(FK%c!>$$%+<Hv7r1J{YvX37K98`ewwif$Ybm)i7Q<XlXRZrekGRkfk&)CITEEmK!7(kH(7<?6sO%7~WCQ0aLFRL`W*;kXF7lAcbCMYyxh0D@-Yn#kU
X&x7E6~>cin^G5bZ{sCXC+qh&Qvr%=0IwmP%L65~vhOF(NhS5ySCs(1t>dXNg7x%XpOc?QfQ-|2SId=j4qnRjPhX-C{QRp-wb#zkmMu#+2~DVF&Dx5AJ
5*@_o`qYlj@VK4}^vmlq|^?W5hS9u^Jj~Mto)*teHvv^cH%VqWm#CWUpSt{^|(KVYxnXvF8yM1fy(Il9&AH96>@02Inv&H>iI0p1Jhgdlm(G#rt*XTuq
j@x~;Hpfn`PYjIpaxNl>L*JY7?U1}UZ}Vg*>Ti~tX+?K<$zV;8WuWf;VSv)2xB6)(cMkodm=(p6=wdECp4QO1-A-s%1?{J>%vRYwT)o!Ms1UV6xe`sm#
tL8aKkOwBQs3bG#J`A1Yk&XY2+C$DVrL3kN9x-k?7mi7|Avbd3yIE-6ro{T41oUf!lErvak9VoTT2rKURagn3{X^wIRYN$bBl0Wa2rkMQ*?>I7CQ$eME
XoY=5rj!;||9IbR${yE$)2%%&x>t45~m3djYduRS~dJY)G5Yq$0jfmy;sZmn~I=reMXeh`98;XG-Xgb`niB<W`$0hX-#db_cuips44C;yN-T<?ik>g;r
&2=Os<F9vU;0_XK+rl(SK<9-|zkyf)ot=Z|bG81unrhnQ=k9GUK{6!}fKKf<KEEM|$ez+x)hKf=?bi98Oy(FppHKhM;HkXkYJCY|-7?QTErM3L9{`HPe
k=G3F{ffc|JVV%003-8cxihb)PCM)Pfh3+{RMP@xq^x7RbSL2H6<X%!y-*<<7D#0#kfa*Y0w7_fv%If1YVMXnmz#muEzgf)Il`Y)5sP<aX!Yz@mSXu}j
&p)(ekKwG-L<|pYih&4wJ|DFspsic)*NYyi(cX?mD0U$tD3mvR9R@UpV>d<N4^bOf<qN9jw?sBmgbvN0QMVT*I^2w0e+U0MU#te}*(#%vQORu-
VeC)zlHT)GyOj0}24PIrrI9w~wB1w?$%I&x%rTcd-S8g<tz(nW8xt^Qq~C1u32^iiliBOQ_k-JARnPCb8IU|7|LdWMiJ`8hf=;|G7DEyX3SN&}YY6QpM
-!OC)F59e&m+N3_zx=NF4P82Z7`^ar8_=>u7!W&Q}_%2#!ISEe6y5(2||~JT6UGdv|-BE2KlUR@=Iz?-lpkaQx!0PdGaKa;ycJp_>s(7a;3pKf+KB|=G
kH@dR1CnAu>he=B%h8i3;=PR6&GvF-}U3jt!)7!#a+sEH!~mUv#6{&?N?I)b64UW3N3J#|spP=8NSrqOus`0S+ij(-~6_N^(B3?!yCB1EP<^?0N+Sgcc
_JChUs^wG^qn>d9IPy=b3=X*PdY<n%mYw97Kax5M!bU%t1aOX)3BEw#|K&_h;rTcw|EwAWPYw&L@YdDEt{8=^fxMDGkBUNefr1q<i;5aTsSmrsmf{7GN
;P%M_M)>AgS&5tJUf<N%Mv1A%`3mv3YF60`u(G3ptlU|7ft*n6FgEg5ozi}sTKXrYl--mr4A4PYOstG+dGHs;>o9dz)8z&DqQ5-m(-8^p?4Yu?o-%DqT
wkT>{%^y*PrHFm^;4Zu1XRKcl?XG@^c0t<D7weZ2l<i4xpZ!fxlP6SYt4IQQD2t*!A!kovE$%_Un=^=&5PTHdA0gBA{i=xe6;2>_!OOiWsEC7(hYQ#l!
6)B1Z<*(EQN6t6iyz6%f<`yOd=F&0!KMu*J_v`7H+;)z5(DIwwr-jFxdkH+Qv4pDr$;K*(Cq$DSBgdRqM#vB4Q=0wMK?<WG|UnqVy~UMta})MIX&Q{pC
OJ%C^R!dSh|1~)nX5WT3!0Y<d0m+Ss4pRq9_~}3cUD1K^VX4C>||xNi#`=X)??HEx*W$D-L#lr?%rP!-8I*JMlPld<P#Sc8ii#Iw}!S>Rji^3{U<a!W7
wxcxMALfmWg!q|e_`wWWYx4k%?s$<R+TuG>R?kWy22_m0*tFVJ!6lyR3L%XAP~_#zZSxt$IMPxm^n?8u{j5fPNJwk`Xw`kkTc_}({Zv~qyutuL2lt9+@
(4u-_>hAjLHpJ}f-^aZxU2&ov+l|$R_zNRxoyX|#0n_7CHvw-^p`hGC*Q6HGEnqx1C62Pa}e%I|__=s1v&3&Zu)-B=_>O{ef+7oJ#_8tcx1r#y7&XS=F
3%|3P%2F!ESLiIrV@kOa3#436!GdbHn|SGGY0C#=heU5Ubb^<3Zkff#?3U<cXopuX9<l-AC9k+xd$YygCQ9O75hb<JTb66tMny!$OmHi<Hx)?v4ey!k+
(AA~<t+_HHQvWXpJ{%*WmwJ6?WM$*lG(RH1b(>PH*)_RyTe!9=#=}avI0pOrQSXY_0s=ci!oEg<SJYtBt%_~s6F=lF4|PSYHwx-v9WCASdwj@TMWK^_c
u=++u1yN`n5zY%OJnWat!##wYt$YELE2da&+vG7c{<2f={B@cW+$3#)P-1{dx6woDRFc*>^z0c}_gGBDTWU5y!u8*dNNc7yUTk=tfTH5SIlJx=0=n2Wl
?!M=$J(i0qWdz~vsug)eqy1%V<{)jx;smPv8EOw4+zLrUtE*yb&lONY3uW;=`FLJ-7qK@DwQ3QV>(NtWz*b>v0iQFIp<ojg$I?IQn6B&bJIo}y;WJk<m
CXZa+Oc>JPQIY0f8Vl=TX5D16f5*^$+vl*IFq*JCJOkN~u+)#p!{-nt0Z;FckW{AS{IU)Lxq>4z<TKHZ&OVvTV3H+Naf<B_FH27b7nJd)X5a&^8z!usu
L?x4s7k2R77RKBN6wS@O+Kbg{@vJ@1YZcM%g{f>8D{Iw)pm$hR8bDYpr4_1O{tns=(6P8fqC{8e;K&(z=yv2N;owZ<b?W%Ybp~(sRL&fpyWMES?7Sk_v
{Saxs}F8VJt@>Cw088HU!=<VXxusGUk3e+sZP^abxqAcZ%cjZqfLnkq-GIEW-LQK11ionRb>Nw8EZ8PDhK+9YBdTMYdG|x1N+aXC~GwlubuARBc`=BVy
;=2jNmvMF-Z$~bv8XyT1~|80Zq=bWQGjoDtIX5kQNnO1<#lbCKL)Ds41e3UD1frGuTBLtMJxc-?zp^j=nFSb(S{r&^3av%6Ow8$tcgBq3J=IEYXIWSUY
hC*D8=3>MZglufq(MSYeV<>^z)%yl)c!B%JO&nOqCIG43mp_i&g#_z8MDozmZI3nK}bTt5=-7<@`RS`61jEFER5l$pkI!nw7F2(h%Jt_gV{iHGbb_1eQ
K_)hz<D-;m28;*N;<8s7)G|P5GUaLLH_eLY9UlsE^nq@C9z~0}9UlZ|*Md=0>9Xj&}TfM|vt4`%M`iI*)44o{oUEF4?r`~L_$VEhKLL3Q)bzl}n;;r3S
)kKqykFKB$rMBPLb#;Gpsia#t@|t$ewHq4Oc<q9S`RJKR(PJ+u89SY?$GJzUm}|8rV#f;)-4$NAXA>mKF9i=_wnRtkJQ-
ua1L!M+GFc7*Rk%%7sIA?w)r%mZ(E>Ak5_yrhC%nRSsIea?9vp**(=Lf_1DixLO{eW&_z7XUT+dd-tsT@f+%ZYgh_uAnpMTm0Qw>4VTCDjXN3S+BY;l!
*&!{>DDZt!j;Cm!SJ>Ar=g!nx>*e$5G5NWHGl07=0Hiv%`5jP~3Q~$`cgvXj$8|Dof>^b4@I_v$wdBe@EIC_dilK$p?mKW*6Lw27L3pD1I3e6Fz9ifuD
v{D!hdtQGWYGFwl!VUAi>R3px`TD@TZ~HhKEp(<30WALp^uU$mJ(Pdmsfmf2_{I{01x}AUEj7_n-)v~9yF3jo?(hPwl9;FoYh%=tNY{(h2t~9Pv*in)!
gpF~qNTpI!Udh#Xs06K;ayqAq%31g3cJMhtQOJc2()6uFz1xF0SnpMD6#QjBg3Wwp9FmPD+XR^^41AQbPM0P<<@PI<3lq|+VG$t65abybr`m!W~(ITA+
}g@!u}SBr8D$*-9m|j!nzP|CGOB%%?9magSulK>?Sdx8;$+=EeA&YltLLMfJTlPLrDQ*X1?St>0WIjX7}pfb^bH*4?M|As5l_oEL;>+l5$Aqc@sr-W1%
O$2;S!r1wra>v!%$UNSXaTzKz>NPZzqSUV)S?g#Aw8l!5%J@DWto4U@b$-9g@}Y@sw0-MXWAqp}nYS(0ZzTU6%(74L}h1o<ID8fg9o7@D5z96Yu!Lml+
!Rl>c46)wVU;`dR-68VAd&sDyjrc*V1A-be6nj<=5A{MW;CA^pGp0vfLq9~OxhhOxui*}l(;BjJwp0=VVI2SdThJ!l<ruV)mo2D(zH?LZZ#To9?SKEh&
^^*E0XR&ZutXQ4}Lp<ZQK{Ufwn3Y1uCKOae8@fHo!9sZ!wv%{!CU*)N=2|sj)~lmB93z|c5yMUhdPztus1_qz&C+Qt|K!4_q9>pA3>}eZ$!oZg&zK^f{
O&=zdRk12gfkV9YO;&f(A<i-m#6Mks3&<op16A9+V)kfUb#|v0AK1(hW@s!URy)LRrjk}Y!zJ&q19OD`bfGtI__Ett0xf)$-8rJs15YS;n2ewatyb|b`
p-%%QgauQ&zqwhKs+^c5t?S=3=mz#=h~#12yyu#(%VW60}6PBQ1o%E$(NFzdPw{hM{P$(_|_hz+-3l^`N7I2<tS{V<-B$7mktnokrDgy7S`oae#4gSLp
v+gn*5c<zGbmyo|b?bmqHjCD;*Hgy+C&wRtzmXTN9;`N_aO-u(#_e=%S$Pt)FPk*r$8s}}v~Ejwt=j@N~PQoSHyvobxYWopm!j-bxe6hYWOut!>o_c*0
@Y87HYnfHuD7dNxP&XF(Tbe6t6!HS_z)XNs|U(4({n+d=OZe}^t|8tSq$rtnNevo7{5#FkGdwY8g*AFZ@4t;dZ1ot`US+C1CTj1XI7?V?R!?mlMv6yNt
5)m&}j#l_hFyAu93CfoXXMX>*$l)7NBds;a=6D4l29YYuLqF9ScCLf)@E=^Hp;o5>q3d_?K!<m()f3O>UvL-uUhIaHNA@$wA@UnBS`CFkkcEkt2oaE}t
QxtGl2m)~(}6q2T;BAsG3}a%H-gSng7>I2hfabEB8fbTaB}x+kxN5wF=t7PNHq)cZl0{+@*;T@-f$0wMkr0tn<Q4IVeneA9sG5Z<QYC(;O|>zl|)Kp|4
s|dhSYeyiwLN2id=x&$^BoCIVy0gcScbUe{gc}L-3{u81X0R8uF`~-Y?ij@24y12<~nTHpr>)#|8yu2riT{tNuvYEvpj%o!-!i-982<cbKy-
GL;%6n3oZEiPe+VhUf>DgeIY};?dkNUT9@++z@^l0gx;uFsuW+^pS!~8C?=j=@DFn11hsA`2CcnsJ~DVl|TlAU_}DB?FIeG-
eiZ+fq~a8(TW=+|Fhs%$p&ntJi)4l&M?Bjm<QGyRq)no+eEU^G0-vYc_#9jb<D{9=8Xrt+Wb-
LOKSNSFJ4p=KuiV?56hG<xX`2CieuQo>=Dd{u&pFB8Oe;~QNflL&WyP`wnlb~^X&PA{y9aPu=z3-f!3;Ix-
qf7+4cLW+ucTQhQV=JAi~@9yL2kevLrxrFikU2KFt77S5HMV7+zM6{ASdS+irV|X7q=h!vbxsW-
rjPvooA+D3Z<Z?r-r8Urf=Csllr5-sPa9ZKa@21J4L_{~UXxWA%<eUb~Lb0t}LnW-Rj<JDswt6*e<qt!@sxj}eS@8n7FeJGE6*r17|VoD*|GUW&23YLd
tA^cRa4WSjXRNpp$f3ue<S{<_JEpodQ6Ry{PziVtl6T)<wd0rA3k?Cg8n)o}GguS>jZMN+#(1kpfmC_nK&L|H0S@xx0hThi!%#vAsJ@lt&2`2N8W9?uX
Ju^-J46_M9zk=!~_>>kAoOT%2NF7bw4@{+ZmzCfQq$!x}Ko>+>W#)ec5-3^eVo4F{|gw{r$O1ke2VJCT&=SQEs0#HVQ{+7%D5gRR@C19|g%~0B*unYNe
#fs5Qjv4;zFj9<F)`}T0bgSSjU!X&&u#FPLav61tQ8G_w6n19=PSl<mIYZ(M@D(mGgO^l!-DwaEg0<?QG>rBd`6;`^{0NnrgKR?kpKc-
o_W>4fgSr7*E7lc-fnk!#IQc7uHq(3fNW{=Uc`Ra8X|IX=y;11<($CmDC_(tO18fgYt#^5D#`iV$G>9Qu?^9BNCawD?5P(|x?}EJ1$y4&Ho2=3nNf6&6
{7H{LZ7NTpiX@mmZ<fA!Bc)O2+U<^g_xGT7rx$wpb~{S&Jz!2Xl^7n{=<Chgb;Iy)$Gwp@|MQ>!5B<q}qy
"""
_IFC_ARITY: dict = {}


def ifc_arity() -> dict:
  if not _IFC_ARITY:
    import base64
    import zlib

    _IFC_ARITY.update(json.loads(zlib.decompress(base64.b85decode(IFC_ARITY_B85.replace("\n", "")))))
  return _IFC_ARITY


def arg_kind(a: str) -> str:
  a = a.strip()
  if a in ("$", "*"):
    return "$"
  if a.startswith("'"):
    return "text"
  if a.startswith("#"):
    return "ref"
  if a.startswith("("):
    return "list"
  if a.startswith("."):
    return "enum"
  if re.match(r"^[A-Za-z]", a):
    return "typed"
  return "number"


def step_schema_check(text: str, r: dict, examples: list | None = None) -> None:
  """A STEP/IFC text against the schema's argument table: unknown entity types, wrong argument counts, required
  attributes left empty, a shape without a placement, zero or flat extrusions, and (against example files of the
  task) values of another kind than the example uses at that position. Needs no IFC library."""
  m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']*)'", text)
  schema = (m.group(1) if m else "IFC4").upper()
  table = ifc_arity()
  counts = table["n"].get(schema) or table["n"].get("IFC4X3_ADD2" if schema.startswith("IFC4X3") else "IFC4")
  names = table["a"] if counts is table["n"].get("IFC4") else {}
  ents = step_entities(text)
  if not ents:
    return
  kinds: dict = {}
  for ex in examples or []:
    try:
      for t, a in step_entities(open(ex, errors="replace").read(20_000_000)).values():
        for i, v in enumerate(a):
          kinds.setdefault((t, i), set()).add(arg_kind(v))
    except OSError:
      continue
  unknown, wrong, empty, odd, flat, unplaced, badnum = {}, {}, {}, {}, [], [], []
  ex_unplaced = False
  for ex in examples or []:
    try:
      for t, a in step_entities(open(ex, errors="replace").read(20_000_000)).values():
        attrs = names.get(t, "").split(",")
        if "ObjectPlacement" in attrs and len(a) == len(attrs) and a[attrs.index("Representation")].startswith("#") \
            and not a[attrs.index("ObjectPlacement")].startswith("#"):
          ex_unplaced = True
    except (OSError, ValueError):
      continue
  for n, (t, a) in ents.items():
    for v in a:
      for tok in re.split(r"[(),]", re.sub(r"'(?:[^']|'')*'", "''", v)):
        tok = tok.strip()
        if tok and re.match(r"^[+\-.\d]", tok) and not tok.startswith(".") or (tok.startswith(".") and re.match(r"^\.\d", tok)):
          if not re.fullmatch(r"[+-]?\d+(\.\d*)?([eE][+-]?\d+)?", tok) and len(badnum) < 8:
            badnum.append(f"#{n} {t}: {tok}")
    if t not in counts:
      if t.startswith("IFC"):
        import difflib

        unknown.setdefault(t, (n, difflib.get_close_matches(t, list(counts), 1)))
      continue
    attrs = names.get(t, "").split(",") if names.get(t) else []
    if len(a) != counts[t]:
      wrong.setdefault(t, (n, len(a), ", ".join(x.lstrip("!") for x in attrs)))
      continue
    for i, v in enumerate(a):
      kind = arg_kind(v)
      if attrs and attrs[i].startswith("!") and kind == "$" and v.strip() == "$" and len(empty) < 8:
        empty.setdefault((t, attrs[i][1:]), n)
      seen = kinds.get((t, i))
      if seen and seen - {"$"} and kind != "$" and kind not in seen and len(odd) < 8:
        odd.setdefault((t, attrs[i].lstrip("!") if attrs else f"argument {i + 1}"), (n, v[:28], "/".join(sorted(seen - {"$"}))))
    if attrs and "ObjectPlacement" in attrs and "Representation" in attrs:
      if a[attrs.index("Representation")].startswith("#") and not a[attrs.index("ObjectPlacement")].startswith("#"):
        unplaced.append(f"{t} #{n}")
    if t == "IFCEXTRUDEDAREASOLID":
      try:
        if float(a[3]) <= 0:
          flat.append(f"#{n} Depth {a[3]}")
        d = ents.get(int(a[2].lstrip("#")), ("", []))[1]
        ratios = [float(x) for x in d[0].strip("()").split(",")] if d else []
        if ratios and (len(ratios) < 3 or abs(ratios[2]) < 1e-9):
          flat.append(f"#{n} ExtrudedDirection {d[0]} has no Z part")
      except (ValueError, IndexError):
        pass
  if unknown:
    r["errors"].append(f"entity types that {schema} does not have: " + "; ".join(
        f"{t} (#{n})" + (f", did you mean {near[0]}" if near else "") for t, (n, near) in list(unknown.items())[:8]))
  if wrong:
    r["errors"].append(f"wrong number of arguments for {schema}: " + "; ".join(
        f"{t} (#{n}) has {have}, needs {counts[t]}" + (f" ({attrs})" if attrs and i < 6 else "")
        for i, (t, (n, have, attrs)) in enumerate(list(wrong.items())[:10]))
        + ". Every attribute is written in this order, $ for an empty optional one")
  if empty:
    r["errors"].append("required attributes left empty ($): " + "; ".join(
        f"{t}.{a} (#{n})" for (t, a), n in list(empty.items())[:8]))
  if badnum:
    r["errors"].append("malformed numbers (a STEP real is written like 4.0 or 4. or 1.5E-3; a parser stops reading"
                       " the file at the first bad one): " + "; ".join(badnum))
  if unplaced and not ex_unplaced:
    r["warnings"].append(f"{len(unplaced)} products have a Representation and no ObjectPlacement (an IfcLocalPlacement"
                       f" is required with a shape): {', '.join(unplaced[:6])}")
  if flat:
    r["errors"].append(f"{len(flat)} extrusions are not solids (Depth must be > 0 and the direction must leave the"
                       f" profile plane, normally (0.,0.,1.)): {'; '.join(flat[:6])}")
  if odd:
    r["errors"].append("values of another kind than the task's example IFC uses at that attribute: " + "; ".join(
        f"{t}.{a} (#{n}) is {v}, the example has {want}" for (t, a), (n, v, want) in list(odd.items())[:8]))


def step_entities(text: str) -> dict:
  """{id: (TYPE, [arguments])} of a STEP file's DATA section; statements that do not parse are skipped."""
  data = text.split("DATA;", 1)[-1].rsplit("ENDSEC;", 1)[0]
  stmts, cur, inq = [], [], False
  for ch in data:
    cur.append(ch)
    if ch == "'":
      inq = not inq
    elif ch == ";" and not inq:
      stmts.append("".join(cur).strip()[:-1])
      cur = []
  out = {}
  for st in stmts:
    m = re.match(r"#(\d+)\s*=\s*([A-Za-z0-9_]+)\s*\((.*)\)\s*$", st, re.S)
    if m:
      out[int(m.group(1))] = (m.group(2).upper(), step_args(m.group(3)))
  return out


def example_ifcs(roots: list[str], skip: list[str]) -> list[str]:
  """IFC files among the inputs (an example or reference model the task ships), examples first."""
  out = []
  skip_real = [os.path.realpath(x) for x in skip]
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      dirnames[:] = [d for d in dirnames if d not in NOISE_DIRS]
      for f in sorted(filenames):
        p = os.path.join(dirpath, f)
        real = os.path.realpath(p)
        if not f.lower().endswith(".ifc") or any(real == x or real.startswith(x + os.sep) for x in skip_real):
          continue
        try:
          if 200 < os.path.getsize(p) < 5_000_000:
            out.append(p)
        except OSError:
          pass
  out.sort(key=lambda p: (not re.search(r"example|sample|reference", p, re.I), len(p)))
  return out[:4]


def against_example_ifc(path: str, r: dict, examples: list[str]) -> None:
  """A delivered IFC against the IFC files the task ships: argument counts per entity type, GlobalId form, units on
  the project, and the properties of same-named property sets. Text only, so it works without an IFC library."""
  try:
    mine = step_entities(open(path, errors="replace").read(20_000_000))
    refs = [(p, step_entities(open(p, errors="replace").read(20_000_000))) for p in examples]
  except OSError:
    return
  refs = [(p, e) for p, e in refs if len(e) >= 10 and len({t for t, _ in e.values()} & {t for t, _ in mine.values()}) >= 1]
  if not refs or not mine:
    return
  name = refs[0][0]
  arity, guid_types, psets_ref = {}, set(), {}
  for _, ents in refs:
    for t, a in ents.values():
      arity.setdefault(t, set()).add(len(a))
      if a and re.match(r"^'[0-3][0-9A-Za-z_$]{21}'$", a[0]):
        guid_types.add(t)
      if t == "IFCPROPERTYSET" and len(a) > 4:
        props = {ents[int(x)][1][0].strip("'") for x in re.findall(r"#(\d+)", a[4])
                 if int(x) in ents and ents[int(x)][1]}
        psets_ref.setdefault(a[2].strip("'"), set()).update(props)
  wrong, unknown, guids = {}, {}, {}
  for n, (t, a) in mine.items():
    if t not in arity:
      unknown.setdefault(t, n)
    elif len(a) not in arity[t]:
      wrong.setdefault(t, (n, len(a), sorted(arity[t])[0]))
    elif t in guid_types and a and not re.match(r"^'[0-3][0-9A-Za-z_$]{21}'$", a[0]):
      guids.setdefault(t, (n, a[0][:30]))
  if wrong:
    r["errors"].append(f"argument counts differ from {name}: " + "; ".join(
        f"{t} (#{n}) has {have}, the example has {want}" for t, (n, have, want) in list(wrong.items())[:8])
        + ". An entity takes every attribute of its type in order, $ for an empty one: copy the example's line for"
          " each type and change the values")
  if guids:
    r["errors"].append("GlobalId is not a 22-character IFC id (first character 0-3, then letters, digits, _ or $): "
                       + "; ".join(f"{t} #{n} {g}" for t, (n, g) in list(guids.items())[:5]))
  if unknown:
    r["warnings"].append(f"entity types that {os.path.basename(name)} does not use (check the spelling): "
                         + ", ".join(list(unknown)[:10]))
  proj = [a for t, a in mine.values() if t == "IFCPROJECT"]
  ref_proj = [a for _, e in refs for t, a in e.values() if t == "IFCPROJECT"]
  if proj and ref_proj and ref_proj[0] and ref_proj[0][-1].startswith("#") and (not proj[0] or not proj[0][-1].startswith("#")):
    r["errors"].append("IFCPROJECT has no unit assignment (its last argument), the example has one: without it the"
                       " model has no length unit")
  lost = []
  for t, a in mine.values():
    if t == "IFCPROPERTYSET" and len(a) > 4 and a[2].strip("'") in psets_ref:
      have = {mine[int(x)][1][0].strip("'") for x in re.findall(r"#(\d+)", a[4]) if int(x) in mine and mine[int(x)][1]}
      miss = sorted(psets_ref[a[2].strip("'")] - have)
      if miss and len(lost) < 4:
        lost.append(f"{a[2]} lacks {', '.join(miss[:8])}")
  if lost:
    r["warnings"].append(f"property sets with fewer properties than the same set in {os.path.basename(name)}: "
                         + "; ".join(lost))
  r["info"].append(f"compared with {os.path.basename(name)}")


def unit_mismatch(f, r: dict) -> None:
  """Solids a thousand times larger than the span of their placements (or the reverse): millimetres in one,
  metres in the other."""
  try:
    import ifcopenshell.util.placement as placement  # type: ignore
    import ifcopenshell.util.unit as unit  # type: ignore

    scale = unit.calculate_unit_scale(f)
    dims = [float(getattr(x, a)) for x in f.by_type("IfcExtrudedAreaSolid") for a in ("Depth",) if getattr(x, a, None)]
    dims += [float(v) for x in f.by_type("IfcRectangleProfileDef") for v in (x.XDim, x.YDim) if v]
    pts = [placement.get_local_placement(e.ObjectPlacement)[:3, 3] for e in f.by_type("IfcProduct")[:5000]
           if getattr(e, "ObjectPlacement", None)]
    if not dims or len(pts) < 2:
      return
    span = max(max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3)) * scale
    big = max(dims) * scale
    has_unit = any(u.is_a("IfcSIUnit") and u.UnitType == "LENGTHUNIT" for u in f.by_type("IfcSIUnit"))
    note = ("" if has_unit else " The model assigns no length unit, so every length is read as metres"
            " (ifcopenshell.api unit.assign_unit sets millimetres).")
    if big > 1000 and big > 20 * max(span, 1.0):
      r["errors"].append(f"unit mismatch: the largest solid is {big:,.0f} m long while the element placements span"
                         f" {span:,.1f} m. Solid sizes and placements are in different units." + note
                         + " Profile sizes and extrusion depths are in project units; a placement matrix passed to"
                           " geometry.edit_object_placement is in metres unless is_si=False")
    elif span > 20000 and big < span / 500:
      r["errors"].append(f"unit mismatch: the element placements span {span:,.0f} m while the largest solid is"
                         f" {big:,.1f} m. Placements and solid sizes are in different units." + note)
    elif not has_unit:
      r["warnings"].append("no length unit assigned (IfcUnitAssignment): lengths are read as metres")
  except Exception:  # pylint: disable=broad-except
    return


CLASH_SKIP = ("IfcOpeningElement", "IfcSpatialElement", "IfcSpatialStructureElement", "IfcVirtualElement",
              "IfcAnnotation", "IfcGrid")


def self_clash(f, r: dict, tol: float = 0.002, limit: int = 1500) -> None:
  """Model extent and overlapping elements from world bounding boxes (metres). Boxes that only touch are not
  counted; an element and the element it is part of are not compared."""
  try:
    import numpy as np  # type: ignore
    import ifcopenshell.geom  # type: ignore

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    names, boxes, parents = [], [], []
    for p in f.by_type("IfcProduct"):
      if any(p.is_a(k) for k in CLASH_SKIP) or not getattr(p, "Representation", None):
        continue
      if len(boxes) >= limit:
        break
      try:
        shape = ifcopenshell.geom.create_shape(settings, p)  # keep the shape alive while its vertices are read
        v = np.array(shape.geometry.verts).reshape(-1, 3)
      except Exception:  # pylint: disable=broad-except
        continue
      if not len(v):
        continue
      boxes.append(np.r_[v.min(0), v.max(0)])
      names.append(f"{p.is_a()} {(p.Name or '')[:28]!r}")
      parents.append({x.RelatingObject.id() for x in getattr(p, "Decomposes", []) or []} | {p.id()})
    if len(boxes) < 2:
      return
    b = np.array(boxes)
    lo, hi = b[:, :3], b[:, 3:]
    size = hi.max(0) - lo.min(0)
    r["info"].append(f"{len(b)} solids span {size[0]:.2f} x {size[1]:.2f} x {size[2]:.2f} m")
    ov = np.minimum(hi[:, None, :], hi[None, :, :]) - np.maximum(lo[:, None, :], lo[None, :, :])
    hit = np.triu((ov > tol).all(-1), 1)
    pairs = [(int(i), int(j)) for i, j in zip(*np.nonzero(hit))]
    pairs = [(i, j) for i, j in pairs if not (parents[i] & parents[j])]
    if not pairs:
      return
    total = len(b) * (len(b) - 1) // 2
    shown = "; ".join(f"{names[i]} x {names[j]} ({ov[i, j][0] * 1000:.0f}x{ov[i, j][1] * 1000:.0f}x{ov[i, j][2] * 1000:.0f} mm)"
                      for i, j in pairs[:6])
    if len(pairs) > 0.3 * total and len(b) >= 6:
      r["errors"].append(f"{len(pairs)} of {total} element pairs occupy the same space: the solids are piled on one"
                         f" spot (the whole model spans {size[0]:.2f} x {size[1]:.2f} x {size[2]:.2f} m). This is a"
                         " unit or placement fault, not a routing one: point coordinates, profile sizes and depths"
                         " written into the file are in the PROJECT length unit (millimetres in a millimetre model);"
                         " only matrices passed to geometry.edit_object_placement are metres. First pairs: " + shown)
    else:
      r["errors"].append(f"{len(pairs)} element pairs overlap by more than {tol * 1000:.0f} mm on all three axes"
                           " (bounding boxes; touching faces are not counted). A clash check counts these, two"
                           " runs of one service at a corner or tee included: end one at the other's face, move it"
                           " one section height up or down, or offset it. First pairs: "
                           + shown)
  except Exception:  # pylint: disable=broad-except
    return


def mandatory_attributes(schema: str, entity: str, limit: int = 8) -> list:
  """'Name (type)' of every attribute of an IFC entity that must be given, read from the schema."""
  try:
    import ifcopenshell  # type: ignore

    decl = ifcopenshell.ifcopenshell_wrapper.schema_by_name(schema).declaration_by_name(entity)
    out = []
    for attr, derived in zip(decl.all_attributes(), decl.derived()):
      if derived or attr.optional():
        continue
      kind = re.sub(r"\s+", " ", str(attr.type_of_attribute()))
      kind = re.sub(r"^<|>$", "", kind)
      out.append(f"{attr.name()} ({kind[:70]})")
    return out[:limit]
  except Exception:  # pylint: disable=broad-except
    return []


def basic_where_rules(f) -> list:
  """Two IFC4 where rules that fail often, checked without the rule executor: a proxy without Name, and
  PredefinedType USERDEFINED without ObjectType."""
  out = []
  for e in f.by_type("IfcProduct"):
    if e.is_a("IfcBuildingElementProxy") and not getattr(e, "Name", None):
      out.append({"message": "exists(self.Name)", "attribute": "IfcBuildingElementProxy.HasObjectName",
                  "instance": str(e)})
    if str(getattr(e, "PredefinedType", "") or "") == "USERDEFINED" and not getattr(e, "ObjectType", None):
      typed = any(rel.is_a("IfcRelDefinesByType") for rel in getattr(e, "IsTypedBy", None) or [])
      if not typed:
        out.append({"message": "PredefinedType USERDEFINED without ObjectType",
                    "attribute": f"{e.is_a()}.CorrectPredefinedType", "instance": str(e)})
  for x in f.by_type("IfcExtrudedAreaSolid"):
    try:
      ratios = list(x.ExtrudedDirection.DirectionRatios)
      if len(ratios) < 3 or abs(float(ratios[2])) < 1e-9:
        out.append({"message": "IfcDotProduct(IfcDirection([0,0,1]), self.ExtrudedDirection) != 0.0",
                    "attribute": "IfcExtrudedAreaSolid.ValidExtrusionDirection", "instance": str(x)})
      if float(x.Depth) <= 0:
        out.append({"message": "Depth > 0", "attribute": "IfcExtrudedAreaSolid.Depth", "instance": str(x)})
    except Exception:  # pylint: disable=broad-except
      continue
  return out


IFC_RECIPE = '''# A tested ifcopenshell (0.8) pattern: project, units, context, storey, then solids with geometry.
import numpy, ifcopenshell, ifcopenshell.api
run = ifcopenshell.api.run
f = run("project.create_file", version="IFC4")
project = run("root.create_entity", f, ifc_class="IfcProject", name="Project")
run("unit.assign_unit", f)                       # millimetres
ctx = run("context.add_context", f, context_type="Model")
body = run("context.add_context", f, context_type="Model", context_identifier="Body",
           target_view="MODEL_VIEW", parent=ctx)
site = run("root.create_entity", f, ifc_class="IfcSite", name="Site")
building = run("root.create_entity", f, ifc_class="IfcBuilding", name="Building")
storey = run("root.create_entity", f, ifc_class="IfcBuildingStorey", name="Level 0")
run("aggregate.assign_object", f, products=[site], relating_object=project)
run("aggregate.assign_object", f, products=[building], relating_object=site)
run("aggregate.assign_object", f, products=[storey], relating_object=building)

def box(ifc_class, name, cx, cy, z0, dx, dy, dz, predefined_type="", object_type=None):
    """A dx*dy*dz box (mm) whose footprint centre is (cx, cy) and whose underside is at z0."""
    el = run("root.create_entity", f, ifc_class=ifc_class, name=name, predefined_type=predefined_type)
    if object_type:
        el.ObjectType = object_type              # needed when PredefinedType is USERDEFINED
    profile = f.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=float(dx), YDim=float(dy))
    solid = f.create_entity("IfcExtrudedAreaSolid", SweptArea=profile, Depth=float(dz),
                            ExtrudedDirection=f.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)))
    rep = f.create_entity("IfcShapeRepresentation", ContextOfItems=body, RepresentationIdentifier="Body",
                          RepresentationType="SweptSolid", Items=[solid])
    run("geometry.assign_representation", f, product=el, representation=rep)
    m = numpy.eye(4)                             # rotate with m[:3, :3]; translation is in METRES
    m[:3, 3] = (cx / 1000.0, cy / 1000.0, z0 / 1000.0)
    run("geometry.edit_object_placement", f, product=el, matrix=m)
    run("spatial.assign_container", f, products=[el], relating_structure=storey)
    return el

def bar(ifc_class, name, start, end, width, height, predefined_type="", object_type=None):
    """A straight horizontal run (mm) from start (x, y, z) to end, z = its centre line. An extrusion must not lie
    in its own profile plane, so the solid is always extruded along its local Z and the PLACEMENT is turned so
    that local Z points along the run; never write ExtrudedDirection (1,0,0) or (0,1,0)."""
    el = run("root.create_entity", f, ifc_class=ifc_class, name=name, predefined_type=predefined_type)
    if object_type:
        el.ObjectType = object_type
    a, b = numpy.array(start, float), numpy.array(end, float)
    length = float(numpy.linalg.norm(b - a))
    z = (b - a) / length                         # local Z: along the run
    x = numpy.cross((0.0, 0.0, 1.0), z)          # local X: horizontal, across the run (profile XDim = width)
    x = x / numpy.linalg.norm(x)
    y = numpy.cross(z, x)                        # local Y: vertical (profile YDim = height)
    profile = f.create_entity("IfcRectangleProfileDef", ProfileType="AREA", XDim=float(width), YDim=float(height))
    solid = f.create_entity("IfcExtrudedAreaSolid", SweptArea=profile, Depth=length,
                            ExtrudedDirection=f.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0)))
    rep = f.create_entity("IfcShapeRepresentation", ContextOfItems=body, RepresentationIdentifier="Body",
                          RepresentationType="SweptSolid", Items=[solid])
    run("geometry.assign_representation", f, product=el, representation=rep)
    m = numpy.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, y, z, a / 1000.0
    run("geometry.edit_object_placement", f, product=el, matrix=m)
    run("spatial.assign_container", f, products=[el], relating_structure=storey)
    return el
# Name every element with the word the task text uses for it (a busway run "Busway A-1", a tray "Cable tray B-2", a
# rack "Rack R03"), not a private abbreviation: a reader of the model sorts elements by class and by name.
# Never build IfcLocalPlacement or IfcAxis2Placement3D by hand; geometry.edit_object_placement writes them.
# Two runs of one service that meet at a corner or a tee must not share volume: end the second run half the first
# run's width plus about 15 mm short of the first run's centre line (a gap of a few mm still counts as joined), or
# put it one section height above. Runs butted end to end, and faces that only touch, are not clashes.

col = box("IfcColumn", "C1", 1000, 2000, 0, 400, 400, 3000)
tray = bar("IfcCableCarrierSegment", "T1", (0, 500, 2600), (6000, 500, 2600), 300, 100)
pset = run("pset.add_pset", f, product=col, name="Pset_Example")
run("pset.edit_pset", f, pset=pset, properties={"Mark": "C1"})
f.write("model.ifc")

# Other profile: IfcArbitraryClosedProfileDef(ProfileType="AREA", OuterCurve=IfcPolyline(Points=[2D points,
# first point repeated at the end])); coordinates are floats: Coordinates=(0.0, 0.0), never ints.
# Check before delivering (the same validation a grader runs):
import ifcopenshell.validate
log = ifcopenshell.validate.json_logger()
ifcopenshell.validate.validate(ifcopenshell.open("model.ifc"), log, express_rules=True)
print(len(log.statements), "violations"); [print(s["message"][:300]) for s in log.statements[:5]]
'''


def ifc_attrs(names: list, schema: str = "IFC4") -> str:
  """The attributes of IFC entities in positional order, read from the installed schema; near names for a wrong one."""
  import difflib

  try:
    import ifcopenshell  # type: ignore

    sch = ifcopenshell.ifcopenshell_wrapper.schema_by_name(schema)
  except Exception as exc:  # pylint: disable=broad-except
    return f"ifcopenshell schema {schema} not available: {type(exc).__name__}: {exc}"[:300]
  known = [d.name() for d in sch.declarations()]
  lower = {k.lower(): k for k in known}
  lines = []
  for name in names[:8]:
    real = lower.get(name.lower())
    if not real:
      near = difflib.get_close_matches(name, known, n=5, cutoff=0.6)
      lines.append(f"{name}: not in {schema}." + (f" Near names: {', '.join(near)}" if near else ""))
      continue
    decl = sch.declaration_by_name(real)
    if not hasattr(decl, "all_attributes"):
      lines.append(f"{real}: a type, not an entity ({re.sub(chr(10), ' ', str(decl))[:160]})")
      continue
    parts = []
    for attr, derived in zip(decl.all_attributes(), decl.derived()):
      kind = re.sub(r"^<|>$", "", re.sub(r"\s+", " ", str(attr.type_of_attribute())))[:60]
      parts.append(f"{attr.name()}{' [derived]' if derived else ' [optional]' if attr.optional() else ''}: {kind}")
    note = " ABSTRACT, use a subtype: " + ", ".join(x.name() for x in decl.subtypes()[:8]) if decl.is_abstract() else ""
    lines.append(f"{real}{note}\n  " + "\n  ".join(parts))
  return "\n".join(lines)


def schema_errors(f, r: dict) -> None:
  """IFC schema (EXPRESS attribute) validation with ifcopenshell.validate, grouped by attribute."""
  try:
    import ifcopenshell.validate as validate  # type: ignore

    log = validate.json_logger()
    try:  # the EXPRESS where rules too (needs pytest's assertion module in the container)
      validate.validate(f, log, express_rules=True)
    except Exception as exc:  # pylint: disable=broad-except
      log = validate.json_logger()
      validate.validate(f, log, express_rules=False)
      r["warnings"].append(f"EXPRESS where rules not run here ({type(exc).__name__}: {exc})"[:160]
                           + "; two common ones were checked directly")
      log.statements.extend(basic_where_rules(f))
  except Exception as exc:  # pylint: disable=broad-except
    r["warnings"].append(f"schema validation not run: {type(exc).__name__}: {exc}"[:200])
    return
  if not log.statements:
    r["info"].append("schema: valid")
    return
  groups: dict = {}
  sample: dict = {}
  for st in log.statements:
    key = (str(st.get("message", "")).splitlines()[0][:60], str(st.get("attribute") or "")[:60])
    groups[key] = groups.get(key, 0) + 1
    if key not in sample:
      lines = [x.strip() for x in str(st.get("message", "")).splitlines() if x.strip().startswith("#")]
      sample[key] = (lines[0] if lines else str(st.get("instance") or ""))[:140]
  top = sorted(groups.items(), key=lambda kv: -kv[1])[:6]
  hints = []
  words = " ".join(f"{m} {a}" for (m, a), _ in top)
  if "is abstract" in words:
    hints.append("an abstract entity cannot be instantiated: use its concrete subtype (IfcShapeRepresentation for"
                 " IfcRepresentation, IfcGeometricRepresentationContext for IfcRepresentationContext,"
                 " IfcRectangleProfileDef or IfcArbitraryClosedProfileDef for IfcProfileDef)")
  if "SweptArea" in words:
    hints.append("SweptArea takes a profile, not a curve: IfcRectangleProfileDef(ProfileType='AREA', XDim, YDim) or"
                 " IfcArbitraryClosedProfileDef(ProfileType='AREA', OuterCurve=<closed IfcPolyline>)")
  if "not optional" in words:
    hints.append("fill every mandatory attribute by keyword (f.create_entity('IfcX', Attr=value)); positional"
                 " arguments shift when one is left out")
    seen = []
    for (m, a), _ in top:
      entity = a.split(".")[0]
      if "not optional" in m and entity and entity not in seen:
        seen.append(entity)
        need = mandatory_attributes(f.schema, entity)
        if need:
          hints.append(f"{entity} needs " + ", ".join(need))
  if "IfcRelDefinesByProperties" in " ".join(sample.values()) or "Representation" in words:
    hints.append("the ifcopenshell.api functions (root.create_entity, context.add_context, geometry.*,"
                 " pset.add_pset + pset.edit_pset, spatial.assign_container) write valid entities; prefer them to"
                 " hand-built ones")
  if any(a.endswith(".GlobalId") for (_, a), _ in top):
    hints.append("GlobalId: use ifcopenshell.api root.create_entity, or pass GlobalId=ifcopenshell.guid.new()")
  if "HasObjectName" in words:
    hints.append("every IfcBuildingElementProxy needs a Name (root.create_entity(..., name='...'), or el.Name = '...')")
  if "ExtrudedDirection" in " ".join(sample.values()) or "ValidExtrusionDirection" in words:
    hints.append("an IfcExtrudedAreaSolid must be extruded out of its profile plane: keep ExtrudedDirection (0,0,1)"
                 " with Depth = the run length, and turn the element's placement so that its local Z points along"
                 " the run (function bar() in `ifcrecipe`)")
  if "PlacementRelTo" in " ".join(sample.values()) + " " + words:
    hints.append("IfcLocalPlacement.PlacementRelTo takes another IfcLocalPlacement (or nothing), RelativePlacement"
                 " takes the IfcAxis2Placement3D: do not build placements by hand, call"
                 " ifcopenshell.api geometry.edit_object_placement(f, product=el, matrix=m) (function box() in"
                 " `ifcrecipe`)")
  if "CorrectPredefinedType" in words:
    hints.append("PredefinedType USERDEFINED needs ObjectType set on the element (or on its type object)")
  if any(a.endswith(".HasProperties") for (_, a), _ in top):
    hints.append("an IfcPropertySet needs at least one property (ifcopenshell.api pset.edit_pset), or omit it")
  r["errors"].append(f"{len(log.statements)} IFC schema violations: "
                     + "; ".join(f"{n}x {m} {a}" + (f" (e.g. {sample[(m, a)]})" if sample.get((m, a)) else "")
                                 for (m, a), n in top)
                     + (". Fix: " + "; ".join(hints) if hints else ""))


def check_xlsx(path: str, r: dict) -> None:
  ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
  rns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
  with zipfile.ZipFile(path) as z:
    names = set(z.namelist())
    shared = []
    if "xl/sharedStrings.xml" in names:
      for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(ns + "si"):
        shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
    wbx = ET.fromstring(z.read("xl/workbook.xml"))
    rels = {x.get("Id"): x.get("Target") for x in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    sheets = wbx.find(ns + "sheets")
    total_f = total_nocache = 0
    for sh in sheets if sheets is not None else []:
      target = rels.get(sh.get(rns + "id"), "").lstrip("/")
      target = target if target.startswith("xl/") else "xl/" + target
      if target not in names:
        continue
      root = ET.fromstring(z.read(target))
      cols = collections.defaultdict(lambda: {"num": 0, "text": []})
      cells = errs = nocache = formulas = 0
      ph, rows_used, header = [], set(), {}
      for c in root.iter(ns + "c"):
        ref, t = c.get("r", ""), c.get("t")
        f, v = c.find(ns + "f"), c.find(ns + "v")
        val = v.text if v is not None else None
        if t == "s" and val is not None:
          val = shared[int(val)] if int(val) < len(shared) else ""
        elif t == "inlineStr":
          val = "".join(x.text or "" for x in c.iter(ns + "t"))
        if f is not None:
          formulas += 1
          if val in (None, ""):
            nocache += 1
        if val in (None, "") and f is None:
          continue
        cells += 1
        if t == "e" or (isinstance(val, str) and val.startswith("#") and val.rstrip("!?/0").upper() in
                        ("#REF", "#DIV", "#VALUE", "#NAME", "#N/A", "#NUM", "#NULL", "#SPILL", "#CALC")):
          errs += 1
        col = re.sub(r"\d", "", ref)
        if t in (None, "n") and val not in (None, ""):
          cols[col]["num"] += 1
        elif isinstance(val, str) and val.strip():
          cols[col]["text"].append((ref, val.strip()))
          if PLACEHOLDER_RE.search(val) or (STUB_CELL_RE.match(val.strip()) and not ref.rstrip("0123456789") + "1" == ref):
            ph.append(f"{ref}={val.strip()[:30]}")
        m_row = re.search(r"\d+$", ref)
        if m_row:
          rows_used.add(int(m_row.group(0)))
          if m_row.group(0) == "1" and val not in (None, ""):
            header[col] = str(val).strip()
      sname = sh.get("name")
      total_f += formulas
      total_nocache += nocache
      r["info"].append(f"sheet {sname!r}: {cells} filled cells, {formulas} formulas")
      r.setdefault("sheets", {})[sname] = {"rows": len(rows_used - {1}), "header": [header[c] for c in sorted(header, key=lambda c: (len(c), c))]}
      if cells == 0:
        r["warnings"].append(f"sheet {sname!r} is empty")
      elif rows_used == {1} and len(header) >= 2:
        r["warnings"].append(f"sheet {sname!r} has a header row and no data rows")
      if errs:
        r["errors"].append(f"sheet {sname!r}: {errs} cells hold Excel errors (#REF!, #DIV/0!, #VALUE!, ...)")
      if ph:
        r["errors"].append(f"sheet {sname!r}: placeholders in {len(ph)} cells: {', '.join(ph[:6])}")
      for col, s in cols.items():
        body = s["text"][1:] if s["text"] else []
        if s["num"] >= 8 and body and s["num"] / (s["num"] + len(body)) >= 0.8:
          r["warnings"].append(f"sheet {sname!r} column {col}: text in a numeric column: "
                               + ", ".join(f"{a}={b[:20]}" for a, b in body[:5]))
    if total_nocache:
      r["warnings"].append(f"{total_nocache} of {total_f} formulas have no cached value: a reader that does not "
                           "recalculate sees empty cells (recalculate with libreoffice --headless --convert-to xlsx, or "
                           "also write the values)")


def check_docx(path: str, r: dict) -> None:
  w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
  with zipfile.ZipFile(path) as z:
    root = ET.fromstring(z.read("word/document.xml"))
  paras, heads, empty_cells, cells = [], [], 0, 0
  for p in root.iter(w + "p"):
    text = "".join(t.text or "" for t in p.iter(w + "t"))
    style = p.find(f"{w}pPr/{w}pStyle")
    if style is not None and "heading" in (style.get(w + "val") or "").lower() and text.strip():
      heads.append(text.strip()[:60])
    if text.strip():
      paras.append(text)
  for tc in root.iter(w + "tc"):
    cells += 1
    if not "".join(t.text or "" for t in tc.iter(w + "t")).strip():
      empty_cells += 1
  text = "\n".join(paras)
  words = len(text.split())
  r["info"].append(f"{words} words, {len(paras)} paragraphs, {len(heads)} headings"
                   + (f" ({'; '.join(heads[:8])})" if heads else "") + f", {cells} table cells")
  if words < 30:
    r["errors"].append(f"almost no text ({words} words)")
  ph = sorted({m.group(0) for m in PLACEHOLDER_RE.finditer(text)})
  if ph:
    r["errors"].append(f"placeholder text: {', '.join(ph[:8])}")
  if cells and empty_cells / cells > 0.3:
    r["warnings"].append(f"{empty_cells} of {cells} table cells are empty")


def check_text(path: str, r: dict, data: bytes) -> None:
  text = data.decode("utf-8", "replace")
  ext = os.path.splitext(path)[1].lower()
  if ext == ".py":
    try:
      compile(text, path, "exec")
      r["info"].append(f"python: {len(text.splitlines())} lines, compiles")
    except SyntaxError as exc:
      r["errors"].append(f"python syntax error line {exc.lineno}: {exc.msg}")
    return
  if ext == ".json":
    try:
      json.loads(text)
      r["info"].append("valid JSON")
    except ValueError as exc:
      r["errors"].append(f"invalid JSON: {exc}")
  if ext in (".csv", ".tsv"):
    import csv
    import io

    rows = list(csv.reader(io.StringIO(text), delimiter="\t" if ext == ".tsv" else ","))
    widths = collections.Counter(len(x) for x in rows if x)
    empty = sum(1 for x in rows[1:] for c in x if not c.strip())
    r["info"].append(f"{len(rows)} rows; column counts {dict(widths.most_common(3))}")
    if len(widths) > 1:
      r["warnings"].append(f"rows have different column counts: {dict(widths.most_common(4))}")
    if empty:
      r["warnings"].append(f"{empty} empty cells below the header")
  ph = sorted({m.group(0) for m in PLACEHOLDER_RE.finditer(text)})
  if ph:
    r["errors" if ext in (".csv", ".tsv", ".json") else "warnings"].append(f"placeholder text: {', '.join(ph[:8])}")
  words = len(text.split())
  if ext in (".md", ".txt") and words < 30:
    r["errors"].append(f"almost no text ({words} words): a stub, not a finished document")
  elif ext == ".md" and words < 120:
    r["warnings"].append(f"only {words} words")
  if ext in (".md", ".txt") and ph and words < 400 and any("provisional" in x.lower() for x in ph):
    r["errors"].append("the text calls itself provisional")


def check_file(path: str, r: dict) -> None:
  ext = os.path.splitext(path)[1].lower()
  size = os.path.getsize(path)
  r["info"].append(f"{human(size)}")
  if size == 0:
    r["errors"].append("empty file")
    return
  with open(path, "rb") as fh:
    head = fh.read(8)
  if ext in (".xlsx", ".xlsm", ".docx", ".pptx", ".zip") and not head.startswith(b"PK"):
    r["errors"].append(f"not a zip-based {ext} file (starts with {head!r})")
    return
  try:
    if ext in (".xlsx", ".xlsm"):
      check_xlsx(path, r)
    elif ext == ".docx":
      check_docx(path, r)
    elif ext == ".pptx":
      with zipfile.ZipFile(path) as z:
        n = len([x for x in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml", x)])
      r["info"].append(f"{n} slides")
      if n == 0:
        r["errors"].append("no slides")
    elif ext == ".pdf":
      if not head.startswith(b"%PDF"):
        r["errors"].append("not a PDF (no %PDF header)")
      else:
        text = pdf(path, "1-3")
        chars = len(re.sub(r"## page \d+|\d+ pages|\(no text layer\)", "", text).strip())
        r["info"].append(text.split("\n", 1)[0][:40])
        if chars < 50:
          r["warnings"].append("little or no extractable text on the first pages")
    elif ext == ".ifc":
      check_ifc(path, r)
    elif ext == ".dxf":
      try:
        import ezdxf  # type: ignore

        doc = ezdxf.readfile(path)
        n = len(doc.modelspace())
        r["info"].append(f"DXF {doc.dxfversion}: {n} modelspace entities, {len(doc.layers)} layers")
        if n == 0:
          r["errors"].append("the drawing has no entities in modelspace")
      except ImportError:
        text = open(path, errors="replace").read()
        if "ENTITIES" not in text:
          r["errors"].append("no ENTITIES section")
    elif ext in (".py", ".json", ".csv", ".tsv", ".md", ".txt", ".xml", ".html", ".yaml", ".yml"):
      with open(path, "rb") as fh:
        check_text(path, r, fh.read(5_000_000))
  except zipfile.BadZipFile as exc:
    r["errors"].append(f"corrupt archive: {exc}")
  except Exception as exc:  # pylint: disable=broad-except
    r["errors"].append(f"does not open: {type(exc).__name__}: {exc}"[:300])


def input_hashes(roots: list[str], skip: str) -> dict:
  import hashlib

  by_size = collections.defaultdict(list)
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      dirnames[:] = [d for d in dirnames if d not in NOISE_DIRS]
      if skip and os.path.realpath(dirpath).startswith(os.path.realpath(skip)):
        continue
      for f in filenames:
        p = os.path.join(dirpath, f)
        try:
          by_size[os.path.getsize(p)].append(p)
        except OSError:
          pass

  def digest(p):
    with open(p, "rb") as fh:
      return hashlib.sha1(fh.read()).hexdigest()

  return {"by_size": by_size, "digest": digest}


def template_sheets(roots: list[str], skip: list[str]) -> list[dict]:
  """Workbooks among the inputs, as {'path', 'sheets': {name: {'rows', 'header'}}} (at most 40, 20 MB each)."""
  out = []
  skip_real = [os.path.realpath(x) for x in skip]
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      dirnames[:] = [d for d in dirnames if d not in NOISE_DIRS]
      for f in sorted(filenames):
        p = os.path.join(dirpath, f)
        real = os.path.realpath(p)
        if not f.lower().endswith((".xlsx", ".xlsm")) or any(real == x or real.startswith(x + os.sep) for x in skip_real):
          continue
        try:
          if os.path.getsize(p) > 20_000_000 or len(out) >= 40:
            continue
          r = {"errors": [], "warnings": [], "info": []}
          check_xlsx(p, r)
          out.append({"path": p, "sheets": r.get("sheets", {})})
        except Exception:  # pylint: disable=broad-except
          continue
  return out


def against_template(r: dict, templates: list[dict]) -> None:
  """Compares a delivered workbook with the input workbook it was built from: a file named *template* that shares
  most sheet names, or any input with exactly the same sheets and no more data rows than the deliverable."""
  mine = r.get("sheets") or {}
  best, score = None, 0.0
  for t in templates:
    names = set(t["sheets"])
    if not names:
      continue
    share = len(names & set(mine)) / len(names)
    named = "template" in os.path.basename(t["path"]).lower()
    if (named and share >= 0.5) or (share == 1.0 and len(names) >= 2 and names == set(mine)
                                    and sum(x["rows"] for x in t["sheets"].values()) <= 3 * len(names)):
      if share + (0.5 if named else 0) > score:
        best, score = t, share + (0.5 if named else 0)
  if best is None:
    return
  name = os.path.basename(best["path"])
  r["info"].append(f"compared with the template {name}")
  missing = [s for s in best["sheets"] if s not in mine]
  if missing:
    r["errors"].append(f"sheets of the template {name} are missing: {', '.join(repr(x) for x in missing[:12])}")
  empty = []
  for sname, t in best["sheets"].items():
    if sname not in mine:
      continue
    want, have = [h.lower() for h in t["header"]], [h.lower() for h in mine[sname]["header"]]
    lost = [h for h in t["header"] if h.lower() not in have]
    if want and lost:
      r["errors"].append(f"sheet {sname!r}: template columns missing from row 1: {', '.join(lost[:10])}")
    elif want and have[:len(want)] != want:
      r["warnings"].append(f"sheet {sname!r}: the template's column order was changed")
    if mine[sname]["rows"] == 0 and want:
      empty.append(sname)
  if empty:
    r["errors"].append(f"template sheets left with no data rows: {', '.join(repr(x) for x in empty[:12])}. Fill each"
                       " one with the task's records; if a sheet truly has none, say why in the report")


def stem_key(path: str) -> str:
  stem = os.path.splitext(os.path.basename(path))[0].lower()
  return re.sub(r"[^a-z0-9]", "", stem.replace("template", "").replace(".schema", "").replace("_schema", ""))


def named_templates(roots: list[str], skip: list[str]) -> list[str]:
  """Input files the task ships as templates (.json, .dxf, .csv, .xlsx under a path that says 'template')."""
  out = []
  skip_real = [os.path.realpath(x) for x in skip]
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      dirnames[:] = [d for d in dirnames if d not in NOISE_DIRS and d not in ("output", "outputs", "submission")]
      for f in sorted(filenames):
        p = os.path.join(dirpath, f)
        real = os.path.realpath(p)
        if "template" not in p[len(root):].lower() or not f.lower().endswith((".json", ".dxf", ".csv", ".xlsx", ".xlsm")):
          continue
        if any(real == x or real.startswith(x + os.sep) for x in skip_real) or len(out) >= 40:
          continue
        out.append(p)
  return out


def template_for(path: str, templates: list[str]) -> str:
  ext, key = os.path.splitext(path)[1].lower(), stem_key(path)
  for t in templates:
    tk = stem_key(t)
    if os.path.splitext(t)[1].lower() == ext and key and tk and (key == tk or (min(len(key), len(tk)) >= 6
                                                                               and (key in tk or tk in key))):
      return t
  return ""


def column_schema(path: str, templates: list[str]) -> tuple:
  """(schema path, columns, {column: allowed values}) from a shipped JSON schema of a table deliverable: a .json
  template of the same name with a "columns" list; a note written as 'A | B | C' gives a column's vocabulary."""
  key = stem_key(path)
  for t in templates:
    if not t.lower().endswith(".json") or stem_key(t) != key:
      continue
    try:
      doc = json.load(open(t, errors="replace"))
    except (OSError, ValueError):
      continue
    cols = doc.get("columns") if isinstance(doc, dict) else None
    if not isinstance(cols, list) or not cols:
      continue
    names = [c if isinstance(c, str) else str(c.get("name", "")) for c in cols if isinstance(c, (str, dict))]
    notes = doc.get("notes") if isinstance(doc.get("notes"), dict) else {}
    for c in cols:
      if isinstance(c, dict) and c.get("name") and isinstance(c.get("enum"), list):
        notes = dict(notes, **{c["name"]: " | ".join(map(str, c["enum"]))})
    vocab = {}
    for col, note in notes.items():
      parts = [x.strip() for x in str(note).split("|")]
      if len(parts) >= 2 and all(re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", x) for x in parts):
        vocab[col] = parts
    return t, [n for n in names if n], vocab
  return "", [], {}


def against_column_schema(path: str, r: dict, templates: list[str]) -> None:
  import csv

  t, cols, vocab = column_schema(path, templates)
  if not cols:
    return
  try:
    rows = list(csv.reader(open(path, errors="replace", newline="")))
  except OSError:
    return
  head = [c.strip() for c in (rows[0] if rows else [])]
  r["info"].append(f"compared with the schema {os.path.basename(t)}")
  if head != cols:
    lost = [c for c in cols if c not in head]
    extra = [c for c in head if c not in cols]
    r["errors"].append(f"row 1 must be exactly the columns of {t}: {', '.join(cols)}."
                       + (f" Missing: {', '.join(lost[:14])}." if lost else "")
                       + (f" Not in the schema: {', '.join(extra[:8])}." if extra else "")
                       + ("" if lost or extra else " The order differs.")
                       + " Read the schema's notes for what each column holds and how many rows the table has")
    return
  for col, allowed in vocab.items():
    i = head.index(col) if col in head else -1
    bad = sorted({row[i].strip() for row in rows[1:] if i >= 0 and i < len(row) and row[i].strip()
                  and row[i].strip() not in allowed})
    if bad:
      r["errors"].append(f"column {col}: values outside the schema's list ({' | '.join(allowed)}): "
                         + ", ".join(bad[:6]))


def json_keys(node, prefix: str = "", depth: int = 0) -> list:
  """Key paths of a JSON value: a.b for objects, a[].b for the objects of a list (first element), three levels."""
  out = []
  if isinstance(node, dict):
    for k, v in node.items():
      if re.search(r"[<>{}]|\.\.\.", str(k)):  # a placeholder key (<case id>): stands for the task's own keys
        continue
      out.append(prefix + str(k))
      if depth < 2:
        out.extend(json_keys(v, prefix + str(k) + ".", depth + 1))
  elif isinstance(node, list) and node and isinstance(node[0], dict) and prefix:
    out.extend(json_keys(node[0], prefix[:-1] + "[].", depth))
  return out


PLACEHOLDER_KEY_RE = re.compile(r"[<>{}]|\.\.\.")
ENUM_RE = re.compile(r"[A-Za-z0-9_\-]{1,40}(\|[A-Za-z0-9_\-]{1,40})+")


def shape_errors(example, mine, path: str = "", out: list | None = None) -> list:
  """Where a JSON value departs from the shape of an example: missing keys, entries under a placeholder key
  (<ID>) that lack the example's keys, values outside an 'A|B|C' list, null or text where the example has a
  number. At most 14 findings."""
  out = [] if out is None else out
  if len(out) >= 14:
    return out
  here = path or "(top level)"
  if isinstance(example, dict):
    if not isinstance(mine, dict):
      out.append(f"{here}: an object with the keys {', '.join(list(example)[:8])} is expected")
      return out
    for k, v in example.items():
      wild = bool(PLACEHOLDER_KEY_RE.search(str(k))) or (len(example) == 1 and re.search(r"\d", str(k)))
      if wild:
        if not mine and isinstance(v, dict):
          out.append(f"{here}: no entries (one per {k} is expected)")
        for mk, mv in list(mine.items())[:3]:
          shape_errors(v, mv, f"{path}.{mk}" if path else str(mk), out)
      elif k not in mine:
        out.append(f"{path}.{k}" if path else str(k))
      else:
        shape_errors(v, mine[k], f"{path}.{k}" if path else str(k), out)
  elif isinstance(example, list):
    if not isinstance(mine, list):
      out.append(f"{here}: a list is expected")
    elif example and isinstance(example[0], dict):
      for i, item in enumerate(mine[:3]):
        shape_errors(example[0], item, f"{path}[{i}]", out)
  elif isinstance(example, str) and ENUM_RE.fullmatch(example.strip()):
    if str(mine) not in example.strip().split("|"):
      out.append(f"{here}: {str(mine)[:30]!r} is not one of {example.strip()}")
  elif isinstance(example, (int, float)) and not isinstance(example, bool):
    if mine is None or isinstance(mine, (str, dict, list)):
      out.append(f"{here}: a number is expected, found {str(mine)[:30]!r}")
  return out


def doc_json_shapes(roots: list[str], skip: list[str]) -> dict:
  """{file name: (document, example)} for JSON files whose shape an input document gives as a fenced example
  right after naming the file."""
  out = {}
  skip_real = [os.path.realpath(x) for x in skip]
  seen = 0
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      dirnames[:] = [d for d in dirnames if d not in NOISE_DIRS and d not in ("output", "outputs", "submission")]
      for f in sorted(filenames):
        p = os.path.join(dirpath, f)
        if not f.lower().endswith((".md", ".txt")) or any(os.path.realpath(p).startswith(x) for x in skip_real):
          continue
        seen += 1
        try:
          if seen > 400 or os.path.getsize(p) > 1_000_000:
            continue
          text = open(p, errors="replace").read()
        except OSError:
          continue
        for m in re.finditer(r"([\w\-]+\.json)`?[^`]{0,300}?```(?:json)?\s*\n(.*?)```", text, re.S):
          try:
            example = json.loads(m.group(2))
          except ValueError:
            continue
          if isinstance(example, (dict, list)) and example:
            out.setdefault(m.group(1).lower(), (p, example))
  return out


def dxf_layers(path: str) -> list:
  text = open(path, errors="replace").read(20_000_000)
  i = text.find("\nLAYER")
  names = re.findall(r"AcDbLayerTableRecord\s*\n\s*2\s*\n([^\r\n]+)", text)
  if not names and i >= 0:
    table = text[i:text.find("ENDTAB", i) if "ENDTAB" in text[i:] else i + 200_000]
    names = re.findall(r"\n\s*0\s*\r?\nLAYER\s*\r?\n(?:\s*\d+\s*\r?\n[^\r\n]*\r?\n)*?\s*2\s*\r?\n([^\r\n]+)", table)
  return [n.strip() for n in names if n.strip() and n.strip() != "0"]


def json_shape(path: str, r: dict, source: str, example, kind: str) -> None:
  try:
    mine = json.load(open(path, errors="replace"))
  except (OSError, ValueError):
    return
  lost = shape_errors(example, mine)
  keys = [x for x in lost if ":" not in x]
  other = [x for x in lost if ":" in x]
  if keys:
    r["errors"].append(f"keys of the {kind} {source} are missing: {', '.join(keys[:14])}. A reader of this file looks"
                       f" the values up under exactly these keys: keep the {kind}'s structure and put your values in it")
  if other:
    r["errors"].append(f"values that do not fit the {kind} {source}: " + "; ".join(other[:8]))
  r["info"].append(f"compared with the {kind} {os.path.basename(source)}")


def against_named_template(path: str, r: dict, templates: list[str]) -> None:
  """A delivered .json, .dxf or .csv against the shipped template of the same name: keys, layers, header columns."""
  t = template_for(path, templates)
  if not t:
    return
  ext, name = os.path.splitext(path)[1].lower(), os.path.basename(t)
  try:
    if ext == ".json":
      json_shape(path, r, t, json.load(open(t, errors="replace")), "template")
    elif ext == ".dxf":
      want, have = dxf_layers(t), {x.lower() for x in dxf_layers(path)}
      lost = [x for x in want if x.lower() not in have]
      if lost:
        r["errors"].append(f"layers of the template {t} are missing: {', '.join(lost[:14])}. Draw on the template's"
                           " layer names exactly")
    elif ext == ".csv":
      import csv

      want = next(csv.reader(open(t, errors="replace", newline="")), [])
      have = [c.strip().lower() for c in next(csv.reader(open(path, errors="replace", newline="")), [])]
      lost = [c for c in want if c.strip() and c.strip().lower() not in have]
      if lost:
        r["errors"].append(f"header columns of the template {t} are missing from row 1: {', '.join(lost[:14])}")
    r["info"].append(f"compared with the template {name}")
  except Exception:  # pylint: disable=broad-except
    return


def template_notes(roots: list[str]) -> list[str]:
  """One line per shipped template, for the survey: what must be kept."""
  rows = []
  for t in named_templates(roots, [])[:12]:
    ext, what = os.path.splitext(t)[1].lower(), ""
    try:
      if ext == ".json":
        doc = json.load(open(t, errors="replace"))
        if isinstance(doc, dict) and isinstance(doc.get("columns"), list):
          what = ("schema of a table: row 1 must be exactly " + ", ".join(
              c if isinstance(c, str) else str(c.get("name", "")) for c in doc["columns"]))[:500]
        else:
          what = "keys: " + ", ".join(k for k in json_keys(doc) if "." not in k)[:300]
      elif ext == ".dxf":
        what = "layers: " + ", ".join(dxf_layers(t))[:300]
      elif ext == ".csv":
        what = "columns: " + open(t, errors="replace").readline().strip()[:300]
      else:
        r = {"errors": [], "warnings": [], "info": []}
        check_xlsx(t, r)
        what = "sheets: " + "; ".join(f"{n} [{', '.join(v['header'][:12])}]" for n, v in (r.get("sheets") or {}).items())[:500]
    except Exception:  # pylint: disable=broad-except
      what = ""
    rows.append(f"TEMPLATE {t}  ({what})" if what else f"TEMPLATE {t}")
  try:
    for name, (doc, example) in list(doc_json_shapes(roots, []).items())[:6]:
      keys = ", ".join(list(example)[:10]) if isinstance(example, dict) else "a list"
      rows.append(f"SHAPE {name}: {doc} gives this file's exact JSON structure as an example (top-level keys: {keys});"
                  " keep every key, nesting and value type of that example")
  except Exception:  # pylint: disable=broad-except
    pass
  try:
    for doc, ids in clause_id_tables(roots, [])[:3]:
      rows.append(f"REQUIREMENT IDS {doc}: numbers {len(ids)} requirements ({id_span(ids)}); a requirement register"
                  " carries one row per id, with the id itself in the row's first column, and a basis or report"
                  " names the id beside what it states for it")
  except Exception:  # pylint: disable=broad-except
    pass
  try:
    for p in example_ifcs(roots, [])[:2]:
      if not re.search(r"(^|/)(output|outputs|submission|deliverables?)/", p[len(roots[0]):]):
        rows.append(f"EXAMPLE {p}  (a valid IFC file: when you write IFC text yourself, copy its line for each entity"
                    " type, with the same number of arguments, and change the values)")
  except Exception:  # pylint: disable=broad-except
    pass
  return rows


def stale_members(zip_path: str, members: list) -> list[str]:
  """Members of an archive for which a file of the same name, written after the archive and different in size or
  content, lies next to it (in the archive's folder or its parent)."""
  import hashlib

  try:
    ztime = os.path.getmtime(zip_path)
  except OSError:
    return []
  names = {os.path.basename(m.filename): m for m in members if not os.path.basename(m.filename).startswith(".")}
  out, seen = [], 0
  here = os.path.dirname(os.path.abspath(zip_path))
  for base in (here, os.path.dirname(here)):
    for dirpath, dirnames, filenames in os.walk(base):
      dirnames[:] = [d for d in dirnames if d not in NOISE_DIRS and not d.startswith(".")]
      if dirpath[len(base):].count(os.sep) >= 2:
        dirnames[:] = []
      for f in filenames:
        seen += 1
        if seen > 3000:
          return out
        m = names.get(f)
        p = os.path.join(dirpath, f)
        if m is None or os.path.abspath(p) == os.path.abspath(zip_path):
          continue
        try:
          if os.path.getmtime(p) <= ztime + 1:
            continue
          same = os.path.getsize(p) == m.file_size
          if same:
            with zipfile.ZipFile(zip_path) as z, open(p, "rb") as fh:
              same = hashlib.sha1(z.read(m)).digest() == hashlib.sha1(fh.read()).digest()
        except (OSError, zipfile.BadZipFile):
          continue
        if not same and not any(x.startswith(m.filename + " ") for x in out):
          out.append(f"{m.filename} (newer file: {p})")
  return out


def instruction_key_tables(text: str) -> list:
  """[(header of the first column, [keys])] for tables in the task text whose first column is a list of code-quoted
  keys (`KEY`): the task's own schema of what a deliverable must carry."""
  out, head, keys = [], "", []
  for line in text.splitlines() + [""]:
    cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.strip().startswith("|") else None
    if cells is None:
      if len(keys) >= 3:
        out.append((head, keys))
      head, keys = "", []
      continue
    first = cells[0]
    if re.fullmatch(r":?-{2,}:?", first):
      continue
    m = re.fullmatch(r"`([A-Za-z][A-Za-z0-9_]{1,40})`", first)
    if m:
      keys.append(m.group(1))
    elif not keys:
      head = first
    else:
      keys = keys if len(keys) >= 3 else []
  return [(h, k) for h, k in out if re.search(r"key|tag|attribute|parameter|field|column", h, re.I)]


def deep_text(path: str, depth: int = 0) -> str:
  """Lower-case text of a file, opening archives (zip, xlsx, docx) member by member."""
  try:
    data = open(path, "rb").read(30_000_000)
  except OSError:
    return ""

  def unpack(blob: bytes, level: int) -> str:
    if blob[:2] == b"PK" and level < 3:
      try:
        import io

        with zipfile.ZipFile(io.BytesIO(blob)) as z:
          return "\n".join(unpack(z.read(n), level + 1) for n in z.namelist()[:400] if not n.endswith("/"))
      except Exception:  # pylint: disable=broad-except
        return ""
    return blob.decode("utf-8", "replace").lower()

  return unpack(data, depth)


def against_instruction_keys(paths: list[str], instruction: str) -> dict | None:
  try:
    tables = instruction_key_tables(open(instruction, errors="replace").read())
  except OSError:
    return None
  if not tables:
    return None
  text = "\n".join(deep_text(p) for p in paths if os.path.isfile(p))
  if not text.strip():
    return None
  r = {"path": "(key tables of the task text)", "errors": [], "warnings": [], "info": []}
  for head, keys in tables:
    lost = [k for k in keys if not re.search(r"(?<![a-z0-9_])" + re.escape(k.lower()) + r"(?![a-z0-9_])", text)]
    r["info"].append(f"'{head}': {len(keys) - len(lost)} of {len(keys)} keys found in the deliverables")
    if lost and len(lost) < len(keys):
      r["errors"].append(f"the task text's table '{head}' lists {len(keys)} keys and the deliverables carry only"
                         f" {len(keys) - len(lost)}. Missing: {', '.join(lost[:20])}. A reader of the deliverable"
                         " stops at the first key it cannot find: write every key of the table, with a plain number"
                         " where the table gives a unit")
    elif lost:
      r["warnings"].append(f"none of the {len(keys)} keys of the task text's table '{head}' appear in the deliverables"
                           f" ({', '.join(lost[:8])} ...)")
  return r


def clause_id_tables(roots: list[str], skip: list[str]) -> list:
  """[(document, [ids])] for tables in the input documents whose first column is a run of requirement ids (E-01, R12,
  CR-3a ...) under a header that speaks of requirements: the list a requirement register is read against."""
  out, seen = [], 0
  gone = {os.path.abspath(x) for x in skip}
  for root in roots:
    for dirpath, dirnames, filenames in os.walk(root):
      dirnames[:] = [d for d in sorted(dirnames) if d.lower() not in ("output", "outputs", "submission", "deliverables")
                     and not d.startswith(".")]
      for f in sorted(filenames):
        full = os.path.join(dirpath, f)
        if not f.lower().endswith((".md", ".txt")) or os.path.abspath(full) in gone:
          continue
        seen += 1
        if seen > 400:
          return out
        try:
          if os.path.getsize(full) > 400_000:
            continue
          text = open(full, errors="replace").read()
        except OSError:
          continue
        head, ids = "", []
        for line in text.splitlines() + [""]:
          cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.strip().startswith("|") else None
          if cells is None:
            if len(ids) >= 8 and re.search(r"requirement|criteri|clause|rule|constraint|check", head, re.I):
              out.append((full, ids))
            head, ids = "", []
            continue
          if re.fullmatch(r":?-{2,}:?", cells[0]):
            continue
          m = re.fullmatch(r"\*{0,2}`?([A-Z]{1,5}-?\d{1,3}[a-z]?)`?\*{0,2}", cells[0])
          if m and m.group(1) not in ids:
            ids.append(m.group(1))
          elif not ids:
            head = " ".join(cells)
  return out


def id_span(ids: list[str]) -> str:
  return f"{ids[0]} ... {ids[-1]}" if len(ids) > 2 else ", ".join(ids)


def against_clause_ids(paths: list[str], roots: list[str]) -> dict | None:
  """A delivered requirement register against the numbered requirement tables of the input documents."""
  registers = find_registers(paths)
  tables = clause_id_tables(roots, paths) if registers else []
  if not tables:
    return None
  r = {"path": "(requirement ids of the input documents)", "errors": [], "warnings": [], "info": []}
  for label, _, rows in registers[:3]:
    text = "\n".join(" | ".join(row.values()) for row in rows)
    for doc, ids in tables[:4]:
      lost = [i for i in ids if not re.search(r"(?<![A-Za-z0-9])" + re.escape(i) + r"(?![A-Za-z0-9])", text)]
      r["info"].append(f"{os.path.basename(label)}: names {len(ids) - len(lost)} of the {len(ids)} ids of"
                       f" {os.path.basename(doc)}")
      if lost:
        r["errors"].append(f"{os.path.basename(doc)} numbers its requirements ({id_span(ids)}, {len(ids)} ids) and the"
                           f" register {os.path.basename(label)} names {len(ids) - len(lost)} of them in {len(rows)}"
                           f" rows. Missing: {', '.join(lost[:30])}. A requirement that is met but not named by its id"
                           " counts as not cited: file one row per id, with the id itself (e.g. " + ids[0] + ") in the"
                           " row's first column, and the document and clause it was met against in their columns")
  return r if r["errors"] else None


def check_paths(paths: list[str], roots: list[str]) -> dict:
  import shutil
  import tempfile

  results = []
  templates: list = []
  loaded = [False]

  def get_templates():
    if not loaded[0]:
      loaded[0] = True
      templates.extend(template_sheets(roots, paths) if roots else [])
    return templates

  named: list = []
  named_loaded = [False]

  def get_named():
    if not named_loaded[0]:
      named_loaded[0] = True
      named.extend(named_templates(roots, paths) if roots else [])
    return named

  shapes: dict = {}
  shapes_loaded = [False]

  def get_shapes():
    if not shapes_loaded[0]:
      shapes_loaded[0] = True
      shapes.update(doc_json_shapes(roots, paths) if roots else {})
    return shapes

  def one(path, label, inputs, skip):
    r = {"path": label, "errors": [], "warnings": [], "info": []}
    if not os.path.exists(path):
      r["errors"].append("does not exist")
      results.append(r)
      return
    if os.path.isdir(path):
      files = [os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs]
      r["info"].append(f"directory with {len(files)} files")
      if not files:
        r["errors"].append("empty directory")
      results.append(r)
      for f in sorted(files)[:60]:
        if not os.path.basename(f).startswith("."):
          one(f, f, inputs, skip)
      return
    check_file(path, r)
    if r.get("sheets"):
      against_template(r, get_templates())
    if roots and path.lower().endswith((".json", ".dxf", ".csv")) and not r["errors"]:
      against_named_template(path, r, get_named())
    if roots and path.lower().endswith(".csv"):
      against_column_schema(path, r, get_named())
    if roots and path.lower().endswith(".json") and not any("compared with the template" in x for x in r["info"]):
      shape = get_shapes().get(os.path.basename(path).lower())
      if shape:
        json_shape(path, r, shape[0], shape[1], "example")
    if path.lower().endswith(".ifc"):
      examples = example_ifcs(roots, paths) if roots else []
      if r.pop("text_scan", False):  # no IFC library here: the schema table stands in for the validator
        try:
          step_schema_check(open(path, errors="replace").read(20_000_000), r, examples)
        except OSError:
          pass
      if examples:
        against_example_ifc(path, r, examples)
    if path.endswith(".py") and "!" not in label and not r["errors"]:
      import_check(path, r)
      if not r["errors"] and RUN_PY and is_generator(path):
        tmp, made = run_check(path, r)
        for f in made[:10]:
          one(f, f"{label} -> {os.path.basename(f)}", None, skip)
        shutil.rmtree(tmp, ignore_errors=True)
    if inputs and os.path.getsize(path) > 0:
      same = [p for p in inputs["by_size"].get(os.path.getsize(path), []) if os.path.realpath(p) != os.path.realpath(path)]
      if same:
        mine = inputs["digest"](path)
        twin = next((p for p in same if inputs["digest"](p) == mine), None)
        if twin:
          (r["errors"] if path.lower().endswith((".docx", ".xlsx", ".xlsm")) else r["warnings"]).append(
              f"byte-identical to the input {twin}: still the template or an unchanged copy?")
    results.append(r)
    if path.lower().endswith(".zip") and not r["errors"]:
      tmp = tempfile.mkdtemp(prefix="plecheck")
      try:
        with zipfile.ZipFile(path) as z:
          bad = z.testzip()
          if bad:
            r["errors"].append(f"corrupt member {bad}")
          members = [m for m in z.infolist() if not m.is_dir()]
          r["info"].append(f"{len(members)} members: " + ", ".join(m.filename for m in members[:20]))
          if not members:
            r["errors"].append("empty archive")
          stale = stale_members(path, members)
          if stale:
            r["errors"].append("the archive holds older copies: " + "; ".join(stale[:6]) + ". Rebuild the archive"
                               " from the current files (the grader reads the archive, not the loose files)")
          for m in members[:40]:
            if m.file_size > 50_000_000 or ".." in m.filename or m.filename.startswith("/"):
              continue
            if os.path.basename(m.filename).startswith(".") or "__MACOSX/" in m.filename:
              continue
            dest = z.extract(m, tmp)
            one(dest, f"{label}!{m.filename}", None, skip)
      finally:
        shutil.rmtree(tmp, ignore_errors=True)

  for p in paths:
    one(p, p, input_hashes(roots, p) if roots else None, p)
  inside = {os.path.basename(r["path"].split("!", 1)[1]) for r in results if "!" in r["path"]}
  results[:] = [r for r in results if "!" in r["path"] or os.path.basename(r["path"]) not in inside
                or r["path"] not in paths or not any(x.lower().endswith(".zip") for x in paths)]
  try:
    extra = against_instruction_keys(paths, os.path.join(os.path.dirname(os.path.abspath(__file__)), "instruction.md"))
    if extra and (extra["errors"] or extra["warnings"]):
      results.append(extra)
  except Exception:  # pylint: disable=broad-except
    pass
  try:
    extra = against_clause_ids(paths, roots) if roots else None
    if extra:
      results.append(extra)
  except Exception:  # pylint: disable=broad-except
    pass
  return {"files": results, "errors": sum(len(r["errors"]) for r in results),
          "warnings": sum(len(r["warnings"]) for r in results)}


def import_check(path: str, r: dict, seconds: int = 60) -> None:
  """Runs a Python deliverable's top level (imports, definitions) the way a grader that imports it would; its
  `if __name__ == "__main__"` block does not run."""
  code = "import runpy, sys; sys.path.insert(0, sys.argv[1]); runpy.run_path(sys.argv[2], run_name='ple_check')"
  try:
    p = subprocess.run([sys.executable, "-c", code, os.path.dirname(os.path.abspath(path)), os.path.abspath(path)],
                       capture_output=True, text=True, timeout=seconds, cwd=os.path.dirname(os.path.abspath(path)))
  except subprocess.TimeoutExpired:
    r["warnings"].append(f"importing it took more than {seconds} s (heavy work at import time?)")
    return
  if p.returncode != 0:
    last = [l for l in (p.stderr or "").strip().splitlines() if l.strip()]
    r["errors"].append(f"fails when imported: {last[-1][:200] if last else 'exit code ' + str(p.returncode)}")
  else:
    r["info"].append("imports cleanly")


RUN_PY = os.environ.get("PLE_RUN_PY", "1") != "0"
OUT_NAME_RE = re.compile(r"""["']([\w./-]*?([\w-]+\.(?:ifc|xlsx|xlsm|csv|json|dxf|docx|txt|md|zip)))["']""")


def is_generator(path: str) -> bool:
  """A script meant to be run (a `__main__` block that reads sys.argv), e.g. 'writes the model to sys.argv[1]'."""
  try:
    text = open(path, errors="replace").read(2_000_000)
  except OSError:
    return False
  return "__main__" in text and "sys.argv" in text


def run_check(path: str, r: dict, seconds: int = 240) -> tuple[str, list[str]]:
  """Runs a generator script the way a grader would (`python script <out>`), in a scratch folder, and returns the
  files it wrote there so they can be checked too. Its real output folder is not touched."""
  import tempfile

  text = open(path, errors="replace").read(2_000_000)
  m = OUT_NAME_RE.search(text)
  tmp = tempfile.mkdtemp(prefix="plerun")
  out = os.path.join(tmp, m.group(2) if m else "out")
  try:
    p = subprocess.run([sys.executable, os.path.abspath(path), out], capture_output=True, text=True,
                       timeout=seconds, cwd=tmp)
  except subprocess.TimeoutExpired:
    r["errors"].append(f"running it (python {os.path.basename(path)} {os.path.basename(out)}) took more than"
                       f" {seconds} s")
    return tmp, []
  if p.returncode != 0:
    lines = [l for l in (p.stderr or "").strip().splitlines() if l.strip()]
    where = next((l.strip() for l in reversed(lines) if l.strip().startswith("File ") and path in l), "")
    r["errors"].append(f"fails when run as `python {os.path.basename(path)} {os.path.basename(out)}`: "
                       f"{lines[-1][:200] if lines else 'exit code ' + str(p.returncode)}" + (f" ({where[:160]})" if where else ""))
    return tmp, []
  made = sorted(os.path.join(d, f) for d, _, fs in os.walk(tmp) for f in fs)
  r["info"].append(f"runs cleanly; wrote {len(made)} file(s)")
  if not made:
    r["warnings"].append("ran without error but wrote no file")
  return tmp, made


def check_text_report(rep: dict) -> str:
  lines = [f"{rep['errors']} errors, {rep['warnings']} warnings"]
  for r in rep["files"]:
    lines.append(f"{r['path']}: {'; '.join(r['info'])}")
    lines += [f"  ERROR {e}" for e in r["errors"]]
    lines += [f"  WARN  {w}" for w in r["warnings"]]
  return "\n".join(lines)


# --------------------------------------------------------------------------- P4 snapshot / restore

SNAP_DIR = os.path.join(TOOL_HOME, "snap")


def snapshot(action: str, name: str, paths: list[str]) -> str:
  import shutil

  base = os.path.join(SNAP_DIR, name)
  if action == "save":
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base)
    manifest = []
    for i, p in enumerate(paths):
      entry = {"path": p, "existed": os.path.exists(p), "dir": os.path.isdir(p), "copy": os.path.join(base, str(i))}
      if entry["dir"]:
        shutil.copytree(p, entry["copy"], symlinks=True)
      elif entry["existed"]:
        shutil.copy2(p, entry["copy"])
      manifest.append(entry)
    with open(os.path.join(base, "manifest.json"), "w") as fh:
      json.dump(manifest, fh)
    return f"saved {sum(e['existed'] for e in manifest)} of {len(manifest)} paths as {name!r}"
  if action == "restore":
    with open(os.path.join(base, "manifest.json")) as fh:
      manifest = json.load(fh)
    for e in manifest:
      p = e["path"]
      if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p)
      elif os.path.lexists(p):
        os.remove(p)
      if e["dir"]:
        shutil.copytree(e["copy"], p, symlinks=True)
      elif e["existed"]:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        shutil.copy2(e["copy"], p)
    return f"restored {len(manifest)} paths from {name!r}"
  return f"unknown snapshot action {action!r} (save|restore)"


# ---------------------------------------------------------------------------- corpus for requirement extraction

NOT_REQUIREMENT_DOCS = {"task.md", "instruction.md"}  # the task text itself: the model already has it
PROSE_KINDS = {"pdf", "docx", "txt", "md", "markdown", "eml", "msg", "html", "htm", "rtf", "pptx"}
MODAL_RE = re.compile(r"\b(shall|must|minimum|maximum|not exceed|not less than|not more than|no less than|no more than|"
                      r"required|allowable|allowed|permitted|prohibited|not permitted|at least|limit(?:ed)? to)\b", re.I)


def corpus(outdir: str, part_chars: int = 20_000, max_chars: int = 400_000, index_path: str = INDEX_PATH) -> str:
  """Cuts the governing prose documents of the index into parts for requirement extraction; prints a JSON manifest.

  Superseded/void documents and older versions of a family are left out. Passages without requirement wording are
  ranked last; when the total exceeds max_chars, the parts with the least requirement wording are dropped."""
  ix = load_index(index_path)
  bodies: dict = collections.defaultdict(list)
  for ch in ix["chunks"]:
    bodies[ch["d"]].append(ch["text"])
  parts, cur, skipped = [], {"docs": [], "text": "", "modal": 0}, []

  def flush():
    nonlocal cur
    if cur["text"] and cur["modal"]:
      parts.append(cur)
    cur = {"docs": [], "text": "", "modal": 0}

  for d, doc in enumerate(ix["docs"]):
    name = os.path.basename(doc["path"])
    if doc["kind"] not in PROSE_KINDS or name.lower() in NOT_REQUIREMENT_DOCS:
      continue
    if confidence_of(doc.get("status", "")) <= 0.2 or (doc.get("family_size", 1) > 1 and not doc.get("latest")):
      skipped.append(name)
      continue
    for body in bodies[d]:
      if cur["text"] and len(cur["text"]) + len(body) > part_chars:
        flush()
      if name not in cur["docs"]:
        cur["docs"].append(name)
        cur["text"] += f"=== DOCUMENT: {name} ===\n"
      cur["text"] += body + "\n"
      cur["modal"] += len(MODAL_RE.findall(body))
  flush()
  ranked = sorted(range(len(parts)), key=lambda i: parts[i]["modal"] / max(len(parts[i]["text"]), 1), reverse=True)
  keep, total = [], 0
  for i in ranked:
    if total + len(parts[i]["text"]) <= max_chars:
      keep.append(i)
      total += len(parts[i]["text"])
  os.makedirs(outdir, exist_ok=True)
  manifest = []
  for n, i in enumerate(keep):  # most requirement wording first: what a short budget reaches is the densest
    path = os.path.join(outdir, f"part{n:03d}.txt")
    with open(path, "w") as fh:
      fh.write(parts[i]["text"])
    manifest.append({"path": path, "docs": parts[i]["docs"], "chars": len(parts[i]["text"]), "modal": parts[i]["modal"]})
  return json.dumps({"parts": manifest, "dropped_parts": len(parts) - len(keep), "skipped_documents": skipped[:20]})


def register_rows(name: str, data: bytes) -> list[dict] | None:
  """Rows of a requirement register (a table whose header names a document and a clause column), else None."""
  import csv
  import io

  tables = []
  if name.lower().endswith((".csv", ".tsv")):
    text = data.decode("utf-8-sig", "replace")
    tables.append(list(csv.reader(io.StringIO(text), delimiter="\t" if name.lower().endswith(".tsv") else ",")))
  elif name.lower().endswith((".xlsx", ".xlsm")):
    try:
      import openpyxl  # type: ignore

      wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
      for ws in wb.worksheets:
        tables.append([["" if c is None else str(c) for c in row] for row in ws.iter_rows(values_only=True, max_row=600)])
    except Exception:  # pylint: disable=broad-except
      return None
  for table in tables:
    for i, head in enumerate(table[:5]):
      cols = [re.sub(r"[^a-z]", "", str(c).lower()) for c in head]
      if any(c.startswith("document") for c in cols) and any(c.startswith("clause") for c in cols):
        rows = []
        for line in table[i + 1:]:
          if any(str(c).strip() for c in line):
            rows.append({cols[j]: str(c).strip() for j, c in enumerate(line[:len(cols)]) if cols[j]})
        return rows
  return None


def find_registers(paths: list[str]) -> list[tuple[str, bytes, list[dict]]]:
  """Registers at the deliverable paths, beside them (before they are zipped) or inside a deliverable zip."""
  files, zips = [], []
  for p in paths:
    folder = p if os.path.isdir(p) else os.path.dirname(p)
    if folder and os.path.isdir(folder):
      for f in sorted(os.listdir(folder)):
        full = os.path.join(folder, f)
        if f.lower().endswith((".csv", ".tsv", ".xlsx", ".xlsm")) and os.path.isfile(full) and full not in files:
          files.append(full)
    if p.lower().endswith(".zip") and os.path.isfile(p):
      zips.append(p)
  found, names = [], set()

  def add(label, name, data):
    rows = register_rows(name, data)
    if rows is not None:
      names.add(os.path.basename(name).lower())
      found.append((label, data, rows))

  for f in files[:60]:
    if os.path.getsize(f) < 5_000_000:
      with open(f, "rb") as fh:
        add(f, f, fh.read())
  for z in zips:
    try:
      with zipfile.ZipFile(z) as arc:
        for m in arc.infolist()[:60]:
          if m.file_size < 5_000_000 and os.path.basename(m.filename).lower() not in names:
            add(f"{z}!{m.filename}", m.filename, arc.read(m))
    except (zipfile.BadZipFile, OSError):
      pass
  return found


def squash(text: str) -> str:
  return re.sub(r"[^a-z0-9]", "", text.lower())


def clause_found(clause: str, text: str) -> bool:
  low, flat = text.lower(), re.sub(r"\s+", "", text.lower())
  core = re.sub(r"(?i)\b(sections?|sec|clauses?|cl|articles?|art|paragraphs?|para)\b\.?|§", " ", clause)
  for part in [x.strip().strip(".").lower() for x in re.split(r"[;,&]| and ", core) if x.strip()]:
    if re.sub(r"\s+", "", part) in flat:
      continue
    marks = re.findall(r"\d+(?:\.\d+)+|\([a-z0-9]{1,5}\)|\b\d+\b", part)
    if not marks or not all(re.search(r"(?<![\w.])" + re.escape(m) + r"(?![\w])", low) for m in marks):
      return False
  return True


def clause_key(clause: str) -> str:
  return squash(re.sub(r"(?i)\b(sections?|sec|clauses?|cl|articles?|art|paragraphs?|para|tables?|figures?|fig)\b\.?|§", " ", clause))


def listed_requirements(index_path: str) -> list[dict]:
  """Rows of requirements.csv, the list the harness read from the governing documents (beside the index)."""
  import csv

  path = os.path.join(os.path.dirname(index_path), "requirements.csv")
  try:
    with open(path, newline="", encoding="utf-8") as fh:
      return [r for r in csv.DictReader(fh) if (r.get("clause") or "").strip()]
  except OSError:
    return []


def unfiled_requirements(listed: list[dict], rows: list[dict]) -> list[str]:
  """Listed requirements whose document and clause appear in no register row."""
  get = lambda row, pre: next((v for k, v in row.items() if k.startswith(pre)), "")
  filed = [(squash(get(r, "document")), clause_key(get(r, "clause"))) for r in rows]
  out = []
  for req in listed:
    doc, key = squash(req.get("document", "")), clause_key(req.get("clause", ""))
    if not key:
      continue
    hit = any(c and (c == key or (len(key) >= 3 and key in c) or (len(c) >= 3 and c in key))
              and (not d or not doc or d in doc or doc in d or d[:12] == doc[:12]) for d, c in filed)
    if not hit:
      val = f" [{req.get('value', '')} {req.get('unit', '')}".rstrip() + "]" if req.get("value") else ""
      out.append(f"{req.get('document', '')} {req.get('clause', '')}: {req.get('requirement', '')[:110]}{val}")
  return out


def register_report(paths: list[str], index_path: str = INDEX_PATH, max_findings: int = 10) -> dict:
  """Deterministic review of a delivered requirement register against the indexed documents."""
  ix = load_index(index_path)
  listed = listed_requirements(index_path)
  text: dict = collections.defaultdict(list)
  modal: dict = collections.Counter()
  for ch in ix["chunks"]:
    text[ch["d"]].append(f"{ch['loc']}\n{ch['text']}")
    modal[ch["d"]] += len(MODAL_RE.findall(ch["text"]))
  docs = ix["docs"]

  def old(d):
    return confidence_of(docs[d].get("status", "")) <= 0.2 or (docs[d].get("family_size", 1) > 1 and not docs[d].get("latest"))

  stems = [squash(os.path.splitext(os.path.basename(x["path"]))[0]) for x in docs]
  heads = [squash("\n".join(text[d])[:600]) for d in range(len(docs))]

  def match(cell):
    key = squash(re.sub(r"\.(pdf|docx|md|txt|xlsx|csv|dxf)\b", "", cell, flags=re.I))
    if len(key) < 4:
      return []
    hit = [d for d, s in enumerate(stems) if s and (key in s or (len(s) >= 6 and s in key))]
    return hit or [d for d, h in enumerate(heads) if key in h]

  registers = []
  for label, data, rows in find_registers(paths):
    findings, cited = [], set()
    for n, row in enumerate(rows[:400], 1):
      get = lambda pre: next((v for k, v in row.items() if k.startswith(pre)), "")
      document, clause, value = get("document"), get("clause"), get("value")
      where = f"row {n} ({document[:40]} {clause[:30]})"
      if not document or not clause:
        findings.append(f"row {n}: empty {'document' if not document else 'clause'}")
        continue
      hit = match(document)
      if not hit:
        findings.append(f"{where}: no such document in the workspace (right only for a code adopted by reference)")
        continue
      live = [d for d in hit if not old(d)]
      if not live:
        findings.append(f"{where}: cites a superseded or older revision")
        continue
      cited.update(live)
      body = "\n".join("\n".join(text[d]) for d in live)
      if not clause_found(clause, body):
        findings.append(f"{where}: clause not found in that document")
      numbers = re.findall(r"\d+(?:\.\d+)?", value.replace(",", ""))
      if len(re.split(r"[;,]", clause)) > 3 or len(numbers) > 8:
        findings.append(f"{where}: several requirements in one row; file one per row")
      elif numbers and not any(re.search(r"(?<![\d.])" + re.escape(x) + r"(?![\d])", body.replace(",", "")) for x in numbers):
        findings.append(f"{where}: value {value[:30]} does not appear in that document")
    rest = [(modal[d], os.path.basename(docs[d]["path"])) for d in range(len(docs))
            if d not in cited and not old(d) and modal[d] >= 3 and docs[d]["kind"] in PROSE_KINDS
            and os.path.basename(docs[d]["path"]).lower() not in NOT_REQUIREMENT_DOCS]
    thin = [f"{os.path.basename(docs[d]['path'])}: {modal[d]} requirement phrases" for d in sorted(cited)
            if modal[d] >= 8]
    unfiled = unfiled_requirements(listed, rows)
    registers.append({"path": label, "sha1": hashlib.sha1(data).hexdigest()[:12], "rows": len(rows),
                      "listed": len(listed), "unfiled": len(unfiled), "unfiled_rows": unfiled[:15],
                      "bad": len(findings), "findings": findings[:max_findings], "cited_documents": thin[:8],
                      "uncited": [f"{name} ({count})" for count, name in sorted(rest, reverse=True)[:8]]})
  return {"registers": registers, "listed": len(listed)}


def main(argv: list[str]) -> int:
  if not argv:
    out(__doc__, MAX_CHARS)
    return 2
  cmd, args = argv[0], argv[1:]
  limit = JSON_CHARS if "--json" in args or "--queries" in args else MAX_CHARS
  if "--max" in args:
    i = args.index("--max")
    limit = int(args[i + 1])
    del args[i:i + 2]
  try:
    if cmd == "tree":
      text = tree(args[0] if args else ".", limit)
    elif cmd == "inspect":
      text = inspect(args[0])
    elif cmd == "xlsx":
      text = xlsx(args[0], formulas="--formulas" in args)
    elif cmd == "docx":
      text = docx(args[0])
    elif cmd == "pdf":
      pages = args[args.index("--pages") + 1] if "--pages" in args else None
      text = pdf(args[0], pages)
    elif cmd == "dxf":
      text = dxf(args[0])
    elif cmd == "ifc":
      text = ifc(args[0])
    elif cmd == "ifcrecipe":
      text = IFC_RECIPE
    elif cmd == "ifcattrs":
      text = ifc_attrs(args)
    elif cmd == "zip":
      text = zipinfo(args[0])
    elif cmd == "pylibs":
      text = pylibs()
    elif cmd == "deliverables":
      text = deliverables(args[0])
    elif cmd == "index":
      secs = float(args[args.index("--seconds") + 1]) if "--seconds" in args else 240
      roots = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--seconds")]
      text = build_index(roots or ["."], seconds=secs)
    elif cmd == "search" and "--queries" in args:  # many queries, one index load: JSON list of hit lists
      k = int(args[args.index("--k") + 1]) if "--k" in args else 5
      queries = [q for q in open(args[args.index("--queries") + 1], errors="replace").read().splitlines() if q.strip()]
      skip = doc_flags(args[args.index("--instruction") + 1] if "--instruction" in args else "") \
          if "--fresh" in args else None  # --fresh: leave out the task text's copy and documents not in force
      text = json.dumps([search(q, k=k, skip=skip) for q in queries])
    elif cmd == "search":
      k = int(args[args.index("--k") + 1]) if "--k" in args else 8
      flt = args[args.index("--path") + 1] if "--path" in args else ""
      hits = search(args[0], k=k, path_filter=flt)
      text = json.dumps(hits) if "--json" in args else search_text(hits)
    elif cmd == "register":
      limit = JSON_CHARS
      text = json.dumps(register_report([a for a in args if not a.startswith("--")]))
    elif cmd == "corpus":
      limit = JSON_CHARS
      text = corpus(args[0], *[int(a) for a in args[1:3]])
    elif cmd == "docmap":
      text = docmap(args[args.index("--instruction") + 1] if "--instruction" in args else "")
      if "--out" in args:
        with open(args[args.index("--out") + 1], "w") as fh:
          fh.write(text + "\n")
    elif cmd == "context":
      opt = lambda flag: args[args.index(flag) + 1] if flag in args else ""
      text = context_check(opt("--instruction"), opt("--terms"), opt("--exclude"))
    elif cmd == "check":
      roots = args[args.index("--roots") + 1].split(",") if "--roots" in args else []
      paths = [a for i, a in enumerate(args) if not a.startswith("--") and (i == 0 or args[i - 1] != "--roots")]
      rep = check_paths(paths, [r for r in roots if r])
      text = json.dumps(rep) if "--json" in args else check_text_report(rep)
    elif cmd == "snapshot":
      text = snapshot(args[0], args[1], args[2:])
    else:
      text = f"unknown command {cmd!r}\n{__doc__}"
  except Exception as exc:  # pylint: disable=broad-except
    text = f"error: {type(exc).__name__}: {exc}"
  out(text, limit)
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
