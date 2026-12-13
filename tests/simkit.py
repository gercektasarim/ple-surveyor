"""Simulation kit: runs harness/serve.py's solve() with a fake session and a scripted fake model, no Docker, no model.

One configuration per process (serve.py reads its switches at import), so tests call `run()` which starts
`python tests/simkit.py` with the configuration in the environment and reads one JSON result line:

  SIM_PHASES   the PHASES value under test
  SIM_ENV      JSON object of extra harness environment (TOKEN_BUDGET, ROUTE, ROLE_SETTINGS, ...)
  SIM_WORKER   normal | explorer (reads forever until a checkpoint tells it to write) | stubborn (until output is cut)
  SIM_BADFIX   1: the first fix round deletes a deliverable (to exercise rollback)

The fake workspace has a revision family (Rev1/Rev2), a superseded report, an input the task names but the
workspace lacks (Field_Notes_2026.pdf), and two deliverables (results.csv, memo.md). The scripted worker first writes
results.csv with a "TBD" cell; reviewers and checks are expected to catch it.
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.abspath(os.path.join(HERE, ".."))
PY_DEPS = ["openai==3.26.1", "websockets==15.0.1", "pillow==11.3.0"]


# ---------------------------------------------------------------------------- caller side


def run(phases: str, env: dict | None = None, worker: str = "normal", badfix: bool = False, timeout: int = 300) -> dict:
  """Runs one simulated task in a fresh process and returns its result dict."""
  base = tempfile.mkdtemp(prefix="plesim", dir="/tmp")  # /tmp so the survey's output-path pattern matches
  e = {**os.environ, "SIM_PHASES": phases, "SIM_ENV": json.dumps(env or {}), "SIM_WORKER": worker,
       "SIM_BADFIX": "1" if badfix else "0", "SIM_BASE": base}
  try:
    p = subprocess.run([sys.executable, os.path.abspath(__file__)], env=e, capture_output=True, text=True,
                       timeout=timeout)
    line = next((l for l in reversed(p.stdout.splitlines()) if l.startswith("SIMRESULT ")), None)
    if not line:
      raise RuntimeError(f"simulation failed (exit {p.returncode}):\n{p.stdout[-3000:]}\n{p.stderr[-3000:]}")
    return json.loads(line[len("SIMRESULT "):])
  finally:
    shutil.rmtree(base, ignore_errors=True)


# ---------------------------------------------------------------------------- simulated side

BASE = os.environ.get("SIM_BASE", "/tmp/plesim")
WORK = os.path.join(BASE, "app")
OUT = os.path.join(WORK, "output")
WORKER = os.environ.get("SIM_WORKER", "normal")
BADFIX = os.environ.get("SIM_BADFIX") == "1"

SPEC_JSON = {
    "objective": "Check footing bearing pressures", "decision_asked": "accept or reject",
    "deliverables": [{"path": f"{OUT}/results.csv", "format": "csv", "must_contain": ["item,load_kN,pressure_psf,ok"]},
                     {"path": f"{OUT}/memo.md", "format": "md", "must_contain": ["decision"]}],
    "constraints": [{"id": "C1", "text": "allowable bearing pressure", "hard": True, "value": "psf"}],
    "acceptance": [{"id": "A1", "text": "memo states accept or reject first"}, {"id": "A2", "text": "every row has a pressure"}],
    "unknowns": ["which design criteria revision governs"], "key_terms": ["allowable bearing pressure", "wind speed"],
    "risk": "high", "complexity": "medium", "ambiguity": "medium",
}
PLAN = ("1. results.csv and memo.md in output/.\n2. Governing: Design_Criteria_Rev2 (3000 psf).\n"
        "```json\n[{\"id\":\"S1\",\"objective\":\"read inputs\",\"expected\":\"loads known\",\"verify\":\"inspect\"},"
        "{\"id\":\"S2\",\"objective\":\"write deliverables\",\"depends_on\":[\"S1\"],\"verify\":\"check\"}]\n```")
GOOD_CSV = "item,load_kN,pressure_psf,ok\\nF1,120,1920,yes\\nF2,135,2160,yes\\nF3,150,2400,yes\\n"
TBD_CSV = "item,load_kN,pressure_psf,ok\\nF1,120,1920,yes\\nF2,135,2160,yes\\nF3,150,TBD,yes\\n"
MEMO = ("Accept. All footings pass with the governing 3000 psf (Design Criteria Rev 2). Pressures are 1920, 2160 and"
        " 2400 psf against 3000 psf allowable, so each footing has margin and the design is accepted as submitted.")


PY_BUILD = (f"import os\nos.makedirs({OUT!r}, exist_ok=True)\n"
            f"open(os.path.join({OUT!r}, 'results.csv'), 'w').write({GOOD_CSV.replace(chr(92) + 'n', chr(10))!r})\n"
            f"open(os.path.join({OUT!r}, 'memo.md'), 'w').write({MEMO!r} + '\\n')\n")


def make_workspace() -> str:
  os.makedirs(os.path.join(WORK, "inputs", "archive"), exist_ok=True)
  files = {
      "inputs/Design_Criteria_Rev1.txt": "DESIGN CRITERIA Rev 1\nAllowable bearing pressure 2500 psf.\nWind speed 110 mph.\n",
      "inputs/Design_Criteria_Rev2.txt": "DESIGN CRITERIA Rev 2\nAllowable bearing pressure 3000 psf.\nWind speed 115 mph.\n",
      "inputs/archive/Geotech_Report_SUPERSEDED.txt": "SUPERSEDED\nAllowable bearing pressure 2000 psf.\n",
      "inputs/loads.csv": "item,load_kN\nF1,120\nF2,135\nF3,150\n",
  }
  if WORKER == "registrar":
    os.makedirs(OUT, exist_ok=True)
  if WORKER == "stub":  # starter files the task ships in place of the deliverables
    files["output/results.csv"] = "item,load_kN,pressure_psf,ok\n"
    files["output/memo.md"] = "Stub: replace this file with the memo.\n"
    os.makedirs(OUT, exist_ok=True)
  for rel, text in files.items():
    with open(os.path.join(WORK, rel), "w") as fh:
      fh.write(text)
  extra = f" Also file {OUT}/constraint_register.csv." if WORKER == "registrar" else ""
  if WORKER == "zipper":
    extra = f"Package both files as {OUT}/submission.zip. "
  return extra + (f"Check the footing loads in {WORK}/inputs/loads.csv against the governing allowable bearing pressure, then"
          f" write {OUT}/results.csv (columns item,load_kN,pressure_psf,ok) and a memo {OUT}/memo.md that states"
          " accept or reject in its first paragraph. See also Field_Notes_2026.pdf.")


class FakeSession:
  def __init__(self, instruction: str):
    self.instruction, self.workdir = instruction, WORK
    self.limits = {"agent_timeout_sec": 3600, "exec_timeout_sec": 600}
    self.mcp_servers: list = []
    self.final_message = ""
    self.deadline = time.monotonic() + 3600
    self.logs: list[str] = []

  def time_left(self):
    return self.deadline - time.monotonic()

  async def exec(self, command: str, timeout_sec: int = 120):
    p = subprocess.run(["bash", "-c", command], cwd=self.workdir, capture_output=True, text=True, timeout=timeout_sec)
    return {"exit_code": p.returncode, "output": (p.stdout + p.stderr)[-60000:], "timed_out": False}

  async def read_file(self, path: str) -> bytes:
    with open(path, "rb") as fh:
      return fh.read()

  async def write_file(self, path: str, data, append: bool = False) -> int:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = data.encode() if isinstance(data, str) else data
    with open(path, "ab" if append else "wb") as fh:
      fh.write(data)
    return len(data)

  async def log(self, text: str) -> None:
    self.logs.append(text)

  async def usage(self, *args) -> None:
    pass


def assess(f, h, x, crit=False):
  ev = [{"claim": "results.csv rows computed", "source": "output/results.csv", "kind": "fact"}]
  return json.dumps({"feasibility": {"status": f, "critical": crit and f == "FAIL", "evidence": ev,
                                     "actions": ["use the governing 3000 psf"]},
                     "human_factors": {"status": h, "evidence": ev}, "fitness": {"status": x, "evidence": ev}})


def prescore_json():
  """The estimator's view, from the files on disk: F3 TBD fails the hard 'every row has a pressure'."""
  def read(name):
    p = os.path.join(OUT, name)
    return open(p).read() if os.path.exists(p) else None
  csv, memo = read("results.csv"), read("memo.md")
  return {"items": [
      {"deliverable": "output/results.csv", "exists": csv is not None, "objective": {"estimate": None},
       "constraints": [{"text": "every row has a pressure", "hard": True,
                        "met": "no" if (csv is None or "TBD" in csv) else "yes", "evidence": "results.csv row F3",
                        "fix": "compute F3 pressure"}]},
      {"deliverable": "output/memo.md", "exists": memo is not None, "objective": {"estimate": None},
       "constraints": [{"text": "decision stated first", "hard": False, "met": "yes" if memo else "no",
                        "evidence": "memo.md line 1"}]}]}


def role_of(system: str) -> str:
  for key, role in (("machine-readable specification", "spec"), ("list the requirements they impose", "reqs"), ("You plan an engineering task", "planner"),
                    ("Before any work starts", "design"), ("The work is finished", "final"),
                    ("research assistant", "researcher"), ("You review an engineer", "verifier"),
                    ("estimate, before delivery", "prescore"), ("independent compliance checker", "checker")):
    if key in system:
      return role
  return "worker"


class Script:
  """Answers by role (read from the system prompt) and by what the harness offers and says."""

  def __init__(self):
    self.n = collections.Counter()
    self.seen: dict[str, dict] = {}  # first request per role: tools, effort, system and user prompt heads

  def answer(self, kw):
    messages, tools = kw["messages"], kw.get("tools") or []
    system = messages[0]["content"]
    role = role_of(system)
    names = [t["function"]["name"] for t in tools]
    self.n[role] += 1
    k = self.n[role]
    if role not in self.seen:
      self.seen[role] = {"tools": names, "effort": kw.get("reasoning_effort"), "system": system[:6000],
                         "user": str(messages[1]["content"])[:20000], "max_tokens": kw.get("max_completion_tokens")}
    last = json.dumps(messages[-1].get("content", ""))
    if role == "spec":
      return "json:\n" + json.dumps(SPEC_JSON), None
    if role == "checker":  # writes a test script: a TBD cell in the results table fails
      path = re.search(r"script at (/\S+\.py)", system).group(1)
      if k == 1:
        return "", ("write_file", {"path": path, "content":
                    "import glob\nt = open(glob.glob('output/results.csv')[0]).read()\n"
                    "print('FAIL Criteria 2 | F3 | found TBD | required a number' if 'TBD' in t else 'PASS Criteria 2 | 3 items')\n"})
      return f"{path}: written.", None
    if role == "planner":
      if k == 1 and "search_docs" in names:
        return "", ("search_docs", {"query": "allowable bearing pressure"})
      return (PLAN if self.n["planner_answers"] == 0 else PLAN.replace("2. Governing", "2. Revised: governing")), \
          self._count("planner_answers")
    if role == "design":
      return (assess("FAIL", "PASS", "PASS", crit=True) if k == 1 else assess("PASS", "PASS", "PARTIAL")), None
    if role == "reqs":
      return ('[{"document":"Design_Criteria_Rev2.txt","clause":"","requirement":"Allowable bearing pressure",'
              '"value":"3000","unit":"psf","applies_to":"footings"},'
              '{"document":"Design_Criteria_Rev2.txt","clause":"9.9","requirement":"invented clause","value":""}]'), None
    if role == "researcher":
      if k == 1:
        return "", ("search_docs" if "search_docs" in names else "bash",
                    {"query": "design criteria revision"} if "search_docs" in names else {"command": "ls inputs"})
      return "Rev 2 governs: 3000 psf [inputs/Design_Criteria_Rev2.txt]", None
    if role == "verifier":
      if '"criteria"' in system:
        if k == 1:
          return ('{"criteria":[{"id":"A2","status":"FAIL","evidence":"F3 pressure TBD","fix":"compute F3"},'
                  '{"id":"A1","status":"PASS","evidence":""}],"overall":"FAIL"}'), None
        return '{"criteria":[{"id":"A2","status":"PASS","evidence":"results.csv F3 = 2400 psf"}],"overall":"PASS"}', None
      return ("1. results.csv F3 pressure is TBD: compute it." if k == 1 else "PASS"), None
    if role == "prescore":
      return "json:\n" + json.dumps(prescore_json()), None
    if role == "final":
      return (assess("FAIL", "PASS", "PASS", crit=True) if k == 1 else assess("PASS", "PASS", "PASS")), None
    return self.worker(k, names, last)

  def _count(self, key):
    self.n[key] += 1
    return None

  def worker(self, k, names, last):
    if WORKER == "misplacer":  # writes the deliverables, but under the wrong folder, and never notices
      if not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p misc && printf '{GOOD_CSV}' > misc/results.csv && printf"
                                        f" '{MEMO}\\n' > misc/memo.md"})
      self.n["misplaced_hint"] += "wrong place" in last
      return "Summary: wrote results.csv and memo.md.", None
    if WORKER in ("quitter", "stub"):  # answers with content pasted into the reply instead of writing files
      if "Delivery check" in last and not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && printf '{GOOD_CSV}' > output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md"})
      if self.n["wrote"]:
        return "Summary: wrote output/results.csv and output/memo.md.", None
      return "All deliverables are complete:\n```csv\nitem,load_kN,pressure_psf,ok\nF1,120,1920,yes\n```", None
    if WORKER == "registrar":  # files a thin register with wrong rows, then repairs it when reviewed
      self.n["review"] += "Register review" in last
      if not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("write_file", {"path": "output/constraint_register.csv", "content":
                    "requirement,document,clause,value,unit\n"
                    "Bearing,Design_Criteria_Rev1,1,2500,psf\n"
                    "Wind,No_Such_Standard,4.2,90,mph\n"
                    "Bearing,Design_Criteria_Rev2,9.9,3000,psf\n"})
      if self.n["review"] and self.n["wrote"] == 1:
        self.n["wrote"] += 1
        self.n["review_ok"] += all(w in last for w in ("superseded or older", "no such document", "clause not found"))
        return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv && printf '{MEMO}\\n' > output/memo.md"})
      return "Summary: delivered.", None
    if WORKER == "pathless":  # sends write_file without a path, then moves the kept text as told
      if not self.n["pathless"]:
        self.n["pathless"] += 1
        return "", ("write_file", {"content": GOOD_CSV.replace("\\n", "\n")})
      kept = re.search(r"kept in (\S+?):", last)
      if kept:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && mv {kept.group(1)} output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md"})
      return "Summary: wrote the files.", None
    if WORKER == "pyless":  # sends its build script to write_file without a path, then runs whatever it is told
      if not self.n["pathless"]:
        self.n["pathless"] += 1
        return "", ("write_file", {"content": PY_BUILD})
      told = re.search(r"Run it with: python3 (/[\w/.-]+\.py)", last)
      if told and not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"python3 {told.group(1)}"})
      return "Summary: wrote the files.", None
    if WORKER == "zipper":  # writes the member files but never builds the archive the task asks for
      if not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && printf '{GOOD_CSV}' > output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md"})
      self.n["pack_note"] += "harness packed" in last
      return "Summary: output/submission.zip holds results.csv and memo.md.", None
    if WORKER == "hollow":  # its script leaves a table with only the header, until told
      self.n["hollow_note"] += "only a header row" in last
      if self.n["hollow_note"] and self.n["wrote"] == 1:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv  # python"})
      if not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": "mkdir -p output && printf 'item,load_kN,pressure_psf,ok\\r\\n' >"
                                        f" output/results.csv && printf '{MEMO}\\n' > output/memo.md  # python"})
      return "Summary: wrote output/results.csv and output/memo.md.", None
    if WORKER == "early":  # its script writes a table with a placeholder cell, until the file check says so
      self.n["early_note"] += "File check of the deliverables" in last
      if self.n["early_note"] and self.n["wrote"] == 1:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv  # python"})
      if not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && printf '{TBD_CSV}' > output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md  # python"})
      return "Summary: wrote output/results.csv and output/memo.md.", None
    if WORKER == "ifcfail":  # a script that fails on an IFC attribute name, once
      self.n["ifc_note"] += "From the IFC schema installed here" in last
      self.n["runs"] += 1
      if self.n["runs"] == 1:
        err = "ifcopenshell: entity instance of type 'IFC4.IfcExtrudedAreaSolid' doesn't have the following attributes: Profile."
        return "", ("bash", {"command": f'python3 -c "raise ValueError(\\"{err}\\")"'})
      if not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && printf '{GOOD_CSV}' > output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md"})
      return "Summary: wrote output/results.csv and output/memo.md.", None
    if WORKER == "crasher":  # the same script error again and again
      self.n["redirected"] += "Python error" in last
      self.n["runs"] += 1
      if self.n["runs"] <= 3:
        return "", ("bash", {"command": f"python3 -c 'import nothing_{self.n['runs']}'"})
      return "Summary: the script fails.", None
    if WORKER == "stubborn":  # ignores every checkpoint; writes only once its tool output is cut short
      if "Output shortened" in last and not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && printf '{GOOD_CSV}' > output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md"})
      if self.n["wrote"]:
        return "Summary: wrote output/results.csv and output/memo.md.", None
      return "", ("bash", {"command": f"cat inputs/*.txt; echo {'x' * 6000}"})
    if WORKER == "explorer":
      if "Checkpoint" in last and not self.n["wrote"]:
        self.n["wrote"] += 1
        return "", ("bash", {"command": f"mkdir -p output && printf '{GOOD_CSV}' > output/results.csv && printf"
                                        f" '{MEMO}\\n' > output/memo.md"})
      if self.n["wrote"]:
        return "Summary: wrote output/results.csv and output/memo.md.", None
      return "", ("bash", {"command": f"cat inputs/*.txt; echo {'x' * 6000}"})
    if "independent reviewer" in last:
      if BADFIX and not self.n["bad_round"]:
        self.n["bad_round"] += 1
        return "", ("bash", {"command": "rm -f output/memo.md && printf 'x' > output/results.csv"})
      self.n["fixed"] += 1
      return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv"})
    if self.n["self_check"] == 1 and "ERROR" in last and "errors," in last:  # the result of its own check_files call
      self.n["self_check"] += 1
      return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv"})
    if "harness opened your deliverables" in last:
      self.n["gate_fix"] += 1
      self.n["gate_stuck_note"] += "did not reach the files" in last
      if WORKER == "gatestuck":  # says it fixed the files and changes nothing
        return "Summary: fixed.", None
      if "check_files" in names and not self.n["self_check"]:
        self.n["self_check"] += 1
        return "", ("check_files", {})
      return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv"})
    if "independent compliance check" in last:
      self.n["conform_fix"] += 1
      if WORKER == "conformbad":  # a harmful repair: the memo is deleted
        return "", ("bash", {"command": "rm -f output/memo.md"})
      return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv"})
    if "one improvement pass" in last:
      self.n["improved"] += 1
      if WORKER == "impbad" and self.n["improved"] == 1:  # a harmful improvement pass: the memo is deleted
        return "", ("bash", {"command": "rm -f output/memo.md"})
      return "Summary: objective unchanged; all constraints hold.", None
    if "pre-delivery estimate" in last:
      self.n["ps_fix"] += 1
      if WORKER == "psbad":  # a harmful improvement round: the memo is deleted
        return "", ("bash", {"command": "rm -f output/memo.md"})
      return "", ("bash", {"command": f"printf '{GOOD_CSV}' > output/results.csv"})
    if "restored the deliverables" in last:
      return "Understood; the files are as before the round.", None
    if any(w in last for w in ("rejected the work", "final automated check")) or last.endswith('summary."'):
      return "Final summary: results.csv and memo.md delivered; accept; governing 3000 psf (Rev 2).", None
    if self.n["wrote"]:
      return "Summary: delivered output/results.csv and output/memo.md; decision accept.", None
    if k == 1 and "plan_status" in names:
      return "", ("plan_status", {"step_id": "S1", "status": "in_progress"})
    if k <= 2 and "ask_researcher" in names and not self.n["asked"]:
      self.n["asked"] += 1
      return "", ("ask_researcher", {"question": "Which design criteria revision governs bearing?"})
    self.n["wrote"] += 1
    return "", ("bash", {"command": f"mkdir -p output && printf '{TBD_CSV}' > output/results.csv && printf '{MEMO}\\n'"
                                    " > output/memo.md"})


def chunk(content=None, call=None, finish=None, usage=None):
  tc = None
  if call:
    tc = [types.SimpleNamespace(index=0, id=f"c{time.time_ns()}", type="function",
                                function=types.SimpleNamespace(name=call[0], arguments=json.dumps(call[1])))]
  delta = types.SimpleNamespace(content=content, tool_calls=tc)
  return types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(delta=delta, finish_reason=finish)])


class FakeStream:
  def __init__(self, items):
    self.it = iter(items)

  def __aiter__(self):
    return self

  async def __anext__(self):
    try:
      return next(self.it)
    except StopIteration:
      raise StopAsyncIteration from None


class FakeCompletions:
  def __init__(self, script):
    self.script, self.calls = script, []

  async def create(self, **kw):
    self.calls.append({"role": role_of(kw["messages"][0]["content"]), "has_tools": "tools" in kw,
                       "effort": kw.get("reasoning_effort")})
    text, call = self.script.answer(kw)
    prompt = len(json.dumps(kw["messages"])) // 4
    if role_of(kw["messages"][0]["content"]) == "reqs":
      prompt = int(os.environ.get("SIM_REQS_TOKENS", prompt))  # a costly extraction, for the budget tests
    usage = types.SimpleNamespace(prompt_tokens=prompt, completion_tokens=len(text) // 4 + 20, prompt_tokens_details=None)
    items = ([chunk(content=text)] if text else []) + ([chunk(call=call)] if call else [])
    items.append(chunk(finish="tool_calls" if call else "stop"))
    items.append(types.SimpleNamespace(usage=usage, choices=[]))
    return FakeStream(items)


async def simulate() -> dict:
  shutil.rmtree(BASE, ignore_errors=True)
  instruction = make_workspace()
  os.environ.update({"PHASES": os.environ.get("SIM_PHASES", "work"), "MODEL_NAME": "fake",
                     "MODEL_BASE_URL": "http://fake.invalid/v1", **json.loads(os.environ.get("SIM_ENV") or "{}")})
  sys.path.insert(0, HARNESS)
  import serve  # pylint: disable=import-outside-toplevel

  serve.TOOLS_DIR = os.path.join(BASE, ".ple")
  script = Script()
  fake = FakeCompletions(script)
  serve.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=fake))
  session = FakeSession(instruction)
  summary = await serve.solve(session)
  metrics = []
  for line in session.logs:
    if line.startswith("metric "):
      metrics.append(json.loads(line[7:]))
  files = {}
  for name in ("results.csv", "memo.md"):
    p = os.path.join(OUT, name)
    files[name] = open(p).read() if os.path.exists(p) else None
  zpath = os.path.join(OUT, "submission.zip")
  members = None
  if os.path.exists(zpath):
    import zipfile
    members = zipfile.ZipFile(zpath).namelist()
  return {"summary": summary, "final_message": session.final_message, "metrics": metrics, "roles": dict(script.n),
          "seen": script.seen, "calls": fake.calls, "files": files, "zip_members": members,
          "logs": [l[:3000] for l in session.logs]}


if __name__ == "__main__":
  result = asyncio.run(simulate())
  print("SIMRESULT " + json.dumps(result, default=str))
