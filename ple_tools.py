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
  zip <file>                  member list with sizes
  pylibs                      which engineering libraries import in this container
  deliverables <text-file>    absolute output paths mentioned in a task text, and whether they exist
"""

from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET

MAX_CHARS = 20_000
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
        parts.append(f"## page {i}")
        parts.append(page.extract_text() or "(no text layer)")
        for t in page.extract_tables() or []:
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
          "networkx", "trimesh", "pint"]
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


def main(argv: list[str]) -> int:
  if not argv:
    out(__doc__, MAX_CHARS)
    return 2
  cmd, args = argv[0], argv[1:]
  limit = MAX_CHARS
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
    elif cmd == "zip":
      text = zipinfo(args[0])
    elif cmd == "pylibs":
      text = pylibs()
    elif cmd == "deliverables":
      text = deliverables(args[0])
    else:
      text = f"unknown command {cmd!r}\n{__doc__}"
  except Exception as exc:  # pylint: disable=broad-except
    text = f"error: {type(exc).__name__}: {exc}"
  out(text, limit)
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
