"""Tests for the container-side helpers in harness/ple_tools.py (index, search, context, check, snapshot)."""
import json
import pathlib
import os
import subprocess
import sys
import zipfile

import pytest

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ple_tools.py")


def tool(*args, home=None):
  # a private copy per test, so the index and snapshots live in the test's own folder
  return subprocess.run([sys.executable, "-I", home or TOOLS, *map(str, args)], capture_output=True, text=True,
                        timeout=120).stdout


@pytest.fixture()
def ws(tmp_path):
  home = tmp_path / "tools"
  home.mkdir()
  (home / "ple_tools.py").write_text(open(TOOLS).read())
  w = tmp_path / "work"
  (w / "inputs" / "archive").mkdir(parents=True)
  (w / "inputs" / "Design_Criteria_Rev1.txt").write_text("DESIGN CRITERIA Rev 1\nAllowable bearing pressure 2500 psf.\n")
  (w / "inputs" / "Design_Criteria_Rev2.txt").write_text("DESIGN CRITERIA Rev 2\nAllowable bearing pressure 3000 psf.\n")
  (w / "inputs" / "archive" / "Geotech_SUPERSEDED.txt").write_text("Allowable bearing pressure 2000 psf.\n")
  (w / "inputs" / "copy_a" ).mkdir()
  (w / "inputs" / "copy_a" / "README.txt").write_text("templates readme")
  (w / "inputs" / "README.txt").write_text("library readme, different")
  (w / "template.csv").write_text("item,value\nA,1\nB,2\n")
  return {"home": str(home / "ple_tools.py"), "work": w, "tmp": tmp_path}


@pytest.mark.feature("index")
def test_index_dedups_and_finds_families(ws):
  (ws["work"] / "inputs" / "dup.txt").write_text("DESIGN CRITERIA Rev 2\nAllowable bearing pressure 3000 psf.\n")
  out = tool("index", ws["work"], home=ws["home"])
  assert out.startswith("indexed") and "1 document families" in out  # README in two folders is not a family


@pytest.mark.feature("index")
def test_search_ranks_latest_revision_and_marks_older(ws):
  tool("index", ws["work"], home=ws["home"])
  hits = json.loads(tool("search", "allowable bearing pressure 3000", "--json", "--k", "5", home=ws["home"]))
  assert hits[0]["path"].endswith("Rev2.txt") and hits[0]["latest"] is True
  older = [h for h in hits if h["path"].endswith("Rev1.txt")]
  assert older and older[0]["latest"] is False and older[0]["freshness"] < hits[0]["freshness"]
  sup = [h for h in hits if "SUPERSEDED" in h["path"]]
  assert sup and sup[0]["confidence"] < 0.5


@pytest.mark.feature("validate")
def test_context_reports_family_flag_missing_and_conflict(ws):
  tool("index", ws["work"], home=ws["home"])
  instr = ws["tmp"] / "instruction.md"
  instr.write_text(f"Write {ws['work']}/output/memo.md. See also Field_Notes_2026.pdf.\nUse template.csv.")
  terms = ws["tmp"] / "terms.txt"
  terms.write_text("allowable bearing pressure\n")
  out = tool("context", "--instruction", instr, "--terms", terms, home=ws["home"])
  assert "Document families with several versions (1)" in out and "Rev2.txt" in out.split("; older:")[0]
  assert "Geotech_SUPERSEDED.txt [superseded]" in out
  assert "- Field_Notes_2026.pdf" in out and "memo.md" not in out.split("not in the workspace")[-1]
  assert "Possible conflicts" in out and "psf" in out


@pytest.mark.feature("checks")
def test_check_catches_broken_deliverables(ws):
  o = ws["tmp"] / "out"
  o.mkdir()
  (o / "copy.csv").write_text((ws["work"] / "template.csv").read_text())
  (o / "data.csv").write_text("item,value\nA,1\nB,TBD\n")
  (o / "bad.py").write_text("def f(:\n  pass\n")
  (o / "imp.py").write_text("import module_that_is_not_there\n")
  (o / "model.ifc").write_text("ISO-10303-21;\nDATA;\n#10=IFCWALL('g',#2,'W1',$,$,#20,$,'t');\nENDSEC;\n")
  (o / "empty.md").write_text("")
  with zipfile.ZipFile(o / "pkg.zip", "w") as z:
    z.writestr("notes.md", "TODO write this")
  rep = json.loads(tool("check", o, "--roots", ws["work"], "--json", home=ws["home"]))
  errs = {os.path.basename(f["path"].split("!")[-1]): " ".join(f["errors"]) for f in rep["files"]}
  warns = {os.path.basename(f["path"].split("!")[-1]): " ".join(f["warnings"]) for f in rep["files"]}
  assert "byte-identical" in warns["copy.csv"]
  assert "placeholder" in errs["data.csv"]
  assert "syntax error" in errs["bad.py"]
  assert "fails when imported" in errs["imp.py"]
  assert "no geometric Representation" in errs["model.ifc"]
  assert "empty file" in errs["empty.md"]
  assert "placeholder" in warns["notes.md"]


@pytest.mark.feature("checks")
def test_check_passes_clean_files(ws):
  o = ws["tmp"] / "clean"
  o.mkdir()
  (o / "data.csv").write_text("item,value\nA,1\nB,2\n")
  (o / "solution.py").write_text("import json\n\ndef solve():\n  return 1\n\nif __name__ == '__main__':\n  raise SystemExit(3)\n")
  rep = json.loads(tool("check", o, "--json", home=ws["home"]))
  assert rep["errors"] == 0


GEN_CRASH = "import sys\n\ndef build(p):\n  [][1]\n\nif __name__ == '__main__':\n  build(sys.argv[1] if len(sys.argv) > 1 else 'output/model.csv')\n"
GEN_BAD = ("import sys\n\nif __name__ == '__main__':\n  p = sys.argv[1] if len(sys.argv) > 1 else 'output/table.csv'\n"
           "  open(p, 'w').write('item,value\\nA,TBD\\n')\n")
GEN_OK = ("import sys\n\nif __name__ == '__main__':\n  p = sys.argv[1] if len(sys.argv) > 1 else 'output/table.csv'\n"
          "  open(p, 'w').write('item,value\\nA,1\\n')\n")


@pytest.mark.feature("checks")
def test_check_runs_generator_scripts_and_checks_their_output(ws):
  o = ws["tmp"] / "gen"
  o.mkdir()
  (o / "crash.py").write_text(GEN_CRASH)
  (o / "bad.py").write_text(GEN_BAD)
  (o / "ok.py").write_text(GEN_OK)
  rep = json.loads(tool("check", o, "--json", home=ws["home"]))
  by = {os.path.basename(f["path"]): f for f in rep["files"]}
  assert "fails when run as `python crash.py model.csv`" in " ".join(by["crash.py"]["errors"])
  assert "IndexError" in " ".join(by["crash.py"]["errors"])
  made = [f for f in rep["files"] if "bad.py -> table.csv" in f["path"]]
  assert made and "placeholder" in " ".join(made[0]["errors"])  # the file the script writes is checked too
  assert any("runs cleanly" in i for i in by["ok.py"]["info"]) and not by["ok.py"]["errors"]
  assert sorted(os.listdir(o)) == ["bad.py", "crash.py", "ok.py"]  # its real output folder is not touched


@pytest.mark.feature("checks")
def test_check_run_off_only_imports(ws, monkeypatch):
  monkeypatch.setenv("PLE_RUN_PY", "0")
  o = ws["tmp"] / "gen"
  o.mkdir()
  (o / "crash.py").write_text(GEN_CRASH)
  rep = json.loads(tool("check", o, "--json", home=ws["home"]))
  assert rep["errors"] == 0 and "imports cleanly" in " ".join(rep["files"][-1]["info"])


@pytest.mark.feature("checks")
def test_check_office_formats(ws):
  openpyxl = pytest.importorskip("openpyxl")
  docx = pytest.importorskip("docx")
  o = ws["tmp"] / "office"
  o.mkdir()
  wb = openpyxl.Workbook()
  sh = wb.active
  sh.append(["item", "kN"])
  for i in range(10):
    sh.append([f"L{i}", i * 1.5])
  sh.append(["L10", "TBD"])
  sh["C2"] = "=B2*2"
  wb.save(o / "calc.xlsx")
  d = docx.Document()
  d.add_paragraph("The value is TBD pending review. " * 10)
  d.save(o / "memo.docx")
  rep = json.loads(tool("check", o, "--json", home=ws["home"]))
  text = json.dumps(rep)
  assert "placeholders in 1 cells" in text and "text in a numeric column" in text
  assert "no cached value" in text and "placeholder text: TBD" in text


@pytest.mark.feature("snapshot")
def test_snapshot_restores_files_and_removes_new_ones(ws):
  o = ws["tmp"] / "deliv"
  o.mkdir()
  (o / "a.csv").write_text("keep")
  assert "saved" in tool("snapshot", "save", "r1", o, home=ws["home"])
  (o / "a.csv").unlink()
  (o / "new.txt").write_text("junk")
  assert "restored" in tool("snapshot", "restore", "r1", home=ws["home"])
  assert (o / "a.csv").read_text() == "keep" and not (o / "new.txt").exists()


@pytest.mark.feature("guard")
def test_deliverables_resolves_relative_paths_and_skips_optional(ws):
  text = ws["tmp"] / "instruction.md"
  text.write_text("## Expected output\nOne script at `output/solution.py` that writes `output/model.ifc`.\n"
                  "6. **Log (optional side file)** - You may write `output/notes.json` next to the model.\n"
                  "Also write /app/x/output/report.md and see output/report.md.\n")
  out = subprocess.run([sys.executable, "-I", ws["home"], "deliverables", str(text)], capture_output=True, text=True,
                       cwd=ws["work"], timeout=60).stdout
  assert f"MISSING {ws['work']}/output/solution.py" in out and f"{ws['work']}/output/model.ifc" in out
  assert "notes.json" not in out and out.count("report.md") == 1


@pytest.mark.feature("checks")
def test_check_ifc_flags_missing_globalid_but_not_placements(ws):
  p = ws["work"] / "model.ifc"
  p.write_text("ISO-10303-21;\nDATA;\n#1=IFCCARTESIANPOINT((0.,0.,0.));\n#2=IFCAXIS2PLACEMENT3D(#1,$,$);\n"
               "#3=IFCLOCALPLACEMENT($,#2);\n#4=IFCCOLUMN($,$,'C',$,$,#3,$,$,$);\n"
               "#5=IFCCOLUMN('2O2Fr$t4X7Zf8NOew3FLOH',$,'D',$,$,#3,$,$,$);\nENDSEC;\nEND-ISO-10303-21;\n")
  out = subprocess.run([sys.executable, "-I", ws["home"], "check", str(p)], capture_output=True, text=True,
                       timeout=60).stdout
  if "IFC IFC4" in out:  # ifcopenshell installed: the schema validator reports it
    assert "schema violations" in out and "GlobalId" in out
  else:
    assert "1 entities with $ as first attribute" in out


@pytest.mark.feature("pack")
def test_search_many_queries_stay_parseable(ws):
  for i in range(12):
    (ws["work"] / "inputs" / f"spec_{i}.txt").write_text(f"bearing pressure clause {i}\n" + f"footing soil {i} " * 90)
  tool("index", ws["work"], home=ws["home"])
  q = ws["tmp"] / "q.txt"
  q.write_text("bearing pressure footing soil\n" * 6)
  out = tool("search", "-", "--queries", q, "--k", "5", home=ws["home"])
  assert len(out) > 20000 and len(json.loads(out)) == 6  # past the text cap and still one JSON document


@pytest.mark.feature("reqs")
def test_corpus_takes_governing_prose_only(ws):
  inp = ws["work"] / "inputs"
  (inp / "Standard_Rev1.txt").write_text("The cover shall be 2 in.\n")
  (inp / "Standard_Rev2.txt").write_text("The cover shall be 3 in.\n")
  (inp / "task.md").write_text("You must deliver a report.\n")
  tool("index", ws["work"], home=ws["home"])
  man = json.loads(tool("corpus", ws["tmp"] / "corpus", home=ws["home"]))
  text = "".join(open(p["path"]).read() for p in man["parts"])
  assert "3 in" in text and "2 in" not in text and "2000 psf" not in text and "deliver a report" not in text


@pytest.mark.feature("register")
def test_register_report_reads_xlsx_inside_a_zip(ws):
  openpyxl = pytest.importorskip("openpyxl")
  inp = ws["work"] / "inputs"
  (inp / "XYZ-12_procedure.txt").write_text("Section 3.3 The completion date shall be 250 days. Minimum width must be 18 in.\n"
                                            "Section 4 The load shall not exceed 40 psf.\n")
  tool("index", ws["work"], home=ws["home"])
  out = ws["work"] / "output"
  out.mkdir(exist_ok=True)
  wb = openpyxl.Workbook()
  wb.active.append(["document", "clause", "requirement", "value", "units"])
  wb.active.append(["XYZ-12", "Section 3.3", "completion", "250", "days"])
  wb.active.append(["XYZ-12", "Section 3.3", "completion", "999", "days"])
  wb.save(ws["tmp"] / "r.xlsx")
  with zipfile.ZipFile(out / "submission.zip", "w") as z:
    z.write(ws["tmp"] / "r.xlsx", "constraint_register.xlsx")
  reg = json.loads(tool("register", out / "submission.zip", home=ws["home"]))["registers"]
  assert len(reg) == 1 and reg[0]["rows"] == 2 and reg[0]["bad"] == 1 and "999" in reg[0]["findings"][0]


@pytest.mark.feature("pack2")
def test_fresh_search_leaves_out_task_copy_and_documents_not_in_force(ws):
  task = ("Check the footing loads against the governing allowable bearing pressure and write the results table and a "
          "memo that states accept or reject in its first paragraph, with every assumption listed at the end. ") * 3
  (ws["work"] / "task.md").write_text(task)
  instr = ws["tmp"] / "instruction.md"
  instr.write_text(task)
  q = ws["tmp"] / "q.txt"
  q.write_text("allowable bearing pressure\n")
  tool("index", ws["work"], home=ws["home"])
  plain = json.loads(tool("search", "-", "--queries", q, "--k", "8", home=ws["home"]))[0]
  fresh = json.loads(tool("search", "-", "--queries", q, "--k", "8", "--fresh", "--instruction", instr, home=ws["home"]))[0]
  names = lambda hits: {os.path.basename(h["path"]) for h in hits}
  assert {"task.md", "Geotech_SUPERSEDED.txt", "Design_Criteria_Rev1.txt"} <= names(plain)
  assert names(fresh) == {"Design_Criteria_Rev2.txt"}


@pytest.mark.feature("docmap")
def test_docmap_lists_every_document_with_flags_and_columns(ws):
  tool("index", ws["work"], home=ws["home"])
  out = tool("docmap", "--out", ws["tmp"] / "map.md", home=ws["home"])
  line = lambda name: next(l for l in out.splitlines() if name in l)
  assert "[NOT IN FORCE]" in line("Geotech_SUPERSEDED.txt") and "[OLDER VERSION]" in line("Rev1.txt")
  assert "[" not in line("Rev2.txt").split(")", 1)[1]
  assert "2 rows; columns: item, value" in line("template.csv")
  assert out.index("Rev2.txt") < out.index("Geotech_SUPERSEDED.txt")  # documents in force first
  assert (ws["tmp"] / "map.md").read_text().strip() == out.strip()


@pytest.mark.feature("index")
def test_a_line_naming_the_replaced_document_is_not_a_superseded_stamp(ws):
  (ws["work"] / "inputs" / "Wage_Decision.txt").write_text("General Decision Number: CA2026\n\nSuperseded General Decision Number: CA2025\n\nRates follow.\n")
  (ws["work"] / "inputs" / "Old_Memo.txt").write_text("Status: SUPERSEDED\n\nAllowable bearing pressure 1500 psf.\n")
  tool("index", ws["work"], home=ws["home"])
  out = tool("docmap", home=ws["home"])
  line = lambda name: next(l for l in out.splitlines() if name in l)
  assert "NOT IN FORCE" not in line("Wage_Decision.txt") and "NOT IN FORCE" in line("Old_Memo.txt")


def load_tools():
  import importlib.util

  spec = importlib.util.spec_from_file_location("ple_tools_under_test", os.path.join(os.path.dirname(__file__), "..", "ple_tools.py"))
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


@pytest.mark.feature("gate")
def test_check_compares_workbook_with_the_input_template(ws):
  openpyxl = pytest.importorskip("openpyxl")
  T = load_tools()
  tdir = ws["tmp"] / "tpl_in" / "templates"
  tdir.mkdir(parents=True)
  t = openpyxl.Workbook()
  t.active.title = "Items"
  t["Items"].append(["item_id", "method", "cost"])
  t.create_sheet("Register").append(["rule", "source", "value"])
  t.save(tdir / "study_TEMPLATE.xlsx")
  out = ws["tmp"] / "tpl_out"
  out.mkdir()
  d = openpyxl.Workbook()
  d.active.title = "Items"
  d["Items"].append(["item_id", "method", "cost"])
  d["Items"].append(["C01", "Prov", 100])
  d.create_sheet("Register").append(["rule", "source", "value"])
  d.save(out / "study.xlsx")
  (out / "report.md").write_text("# Report\n\nProvisional Version.")
  with zipfile.ZipFile(out / "submission.zip", "w") as z:
    z.write(out / "study.xlsx", "study.xlsx")
    z.write(out / "report.md", "report.md")
  rep = T.check_paths([str(out / "submission.zip")], [str(ws["tmp"] / "tpl_in")])
  errors = " | ".join(e for f in rep["files"] for e in f["errors"])
  assert "left with no data rows: 'Register'" in errors and "B2=Prov" in errors
  assert "a stub, not a finished document" in errors
  good = openpyxl.Workbook()
  good.active.title = "Items"
  good["Items"].append(["item_id", "method"])
  good["Items"].append(["C01", "duct bank"])
  good.create_sheet("Register").append(["rule", "source", "value"])
  good["Register"].append(["R1", "Spec 3.1", 30])
  good.save(out / "study.xlsx")
  rep = T.check_paths([str(out / "study.xlsx")], [str(ws["tmp"] / "tpl_in")])
  errors = " | ".join(e for f in rep["files"] for e in f["errors"])
  assert "template columns missing from row 1: cost" in errors and "no data rows" not in errors and "Prov" not in errors


@pytest.mark.feature("index")
def test_index_gives_up_on_a_slow_file_and_keeps_the_rest(ws):
  import time

  T = load_tools()
  slow = ws["tmp"] / "slowdocs"
  slow.mkdir()
  (slow / "a.txt").write_text("allowable bearing pressure 3000 psf")
  (slow / "b.txt").write_text("wind speed 90 mph")
  real = T.inspect

  def lazy(path):
    if path.endswith("a.txt"):
      time.sleep(60)
    return real(path)

  T.inspect = lazy
  t0 = time.time()
  out = T.build_index([str(slow)], str(ws["tmp"] / "slow_index.json"), seconds=240, per_file=1, grace=1)
  assert time.time() - t0 < 20 and "indexed 1 documents" in out and "1 failed" in out


@pytest.mark.feature("gate")
def test_check_archive_stale_member_hidden_file_and_member_path(ws):
  import time

  T = load_tools()
  out = ws["tmp"] / "stale_out"
  out.mkdir()
  (out / "results.csv").write_text("item,v\nA,1\n")
  with zipfile.ZipFile(out / "submission.zip", "w") as z:
    z.write(out / "results.csv", "results.csv")
    z.writestr(".keep", "")
  rep = T.check_paths([str(out / "submission.zip"), str(ws["tmp"] / "results.csv")], [])
  assert rep["errors"] == 0 and not any(".keep" in f["path"] for f in rep["files"])
  assert not any(f["path"] == str(ws["tmp"] / "results.csv") for f in rep["files"])
  later = time.time() + 30
  (out / "results.csv").write_text("item,v\nA,1\nB,2\n")
  os.utime(out / "results.csv", (later, later))
  rep = T.check_paths([str(out / "submission.zip")], [])
  errors = " | ".join(e for f in rep["files"] for e in f["errors"])
  assert "older copies: results.csv" in errors and "Rebuild the archive" in errors


@pytest.mark.feature("gate")
def test_ifc_report_names_the_mandatory_attributes_of_an_incomplete_entity():
  ifcopenshell = pytest.importorskip("ifcopenshell")
  T = load_tools()
  f = ifcopenshell.file(schema="IFC4")
  f.create_entity("IfcRectangleProfileDef", XDim=1.0, YDim=2.0)
  r = {"errors": [], "warnings": [], "info": []}
  T.schema_errors(f, r)
  assert "IfcRectangleProfileDef needs ProfileType (enumeration IfcProfileTypeEnum: (CURVE, AREA))" in r["errors"][0]


@pytest.mark.feature("register")
def test_register_report_counts_listed_requirements_without_a_row(ws):
  inp = ws["work"] / "inputs"
  (inp / "XYZ-12_procedure.txt").write_text("Section 3.3 The completion date shall be 250 days.\n"
                                            "Section 4 The load shall not exceed 40 psf.\n")
  tool("index", ws["work"], home=ws["home"])
  (pathlib.Path(ws["home"]).parent / "requirements.csv").write_text(
      "document,clause,requirement,value,unit,applies_to\n"
      "XYZ-12_procedure,3.3,completion date,250,days,all\n"
      "XYZ-12_procedure,Section 4,load limit,40,psf,all\n")
  out = ws["work"] / "output"
  out.mkdir(exist_ok=True)
  (out / "register.csv").write_text("req_id,document,clause,requirement,value\nR1,XYZ-12,Section 3.3,completion,250\n")
  reg = json.loads(tool("register", out / "register.csv", home=ws["home"]))["registers"][0]
  assert reg["listed"] == 2 and reg["unfiled"] == 1 and "load limit" in reg["unfiled_rows"][0]


@pytest.mark.feature("gate")
def test_ifc_recipe_runs_and_where_rules_are_reported(tmp_path):
  pytest.importorskip("ifcopenshell")
  pytest.importorskip("numpy")
  import ifcopenshell
  recipe = tool("ifcrecipe")
  (tmp_path / "recipe.py").write_text(recipe)
  done = subprocess.run([sys.executable, "recipe.py"], cwd=tmp_path, capture_output=True, text=True, timeout=300)
  assert done.returncode == 0 and done.stdout.startswith("0 violations"), done.stdout + done.stderr
  f = ifcopenshell.open(str(tmp_path / "model.ifc"))
  f.create_entity("IfcBuildingElementProxy", GlobalId=ifcopenshell.guid.new())
  f.write(str(tmp_path / "bad.ifc"))
  out = tool("check", str(tmp_path / "bad.ifc"))
  assert "HasObjectName" in out and "ifcrecipe" in out
  attrs = tool("ifcattrs", "IfcExtrudedAreaSolid", "IfcRectangularProfileDef")
  assert "SweptArea" in attrs and "IfcRectangleProfileDef" in attrs


@pytest.mark.feature("checks")
def test_check_compares_json_and_dxf_with_the_shipped_templates(ws):
  work = ws["work"]
  (work / "templates").mkdir()
  (work / "out").mkdir()
  (work / "templates" / "design_record.json").write_text(
      json.dumps({"sfrs": "<x>", "basis": {"sds": None, "R": None}, "zones": [{"id": "", "gage": None}],
                  "reported": {"<case id>": None}}))
  (work / "out" / "design_record.json").write_text(json.dumps({"system": "A", "basis": {"sds": 1.0}, "zones": [{"id": "Z1"}], "reported": {"C1": 2}}))
  layer = "0\nLAYER\n2\n{}\n70\n0\n"
  head = "0\nSECTION\n2\nTABLES\n0\nTABLE\n2\nLAYER\n"
  tail = "0\nENDTAB\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nS-DECK\n0\nENDSEC\n0\nEOF\n"
  (work / "templates" / "plan_template.dxf").write_text(head + layer.format("S-DECK") + layer.format("S-CHORD") + tail)
  (work / "out" / "plan.dxf").write_text(head + layer.format("S-DECK") + tail)
  out = tool("check", work / "out" / "design_record.json", work / "out" / "plan.dxf", "--roots", work, home=ws["home"])
  assert "keys of the template" in out and "sfrs, basis.R, zones[0].gage" in out and "case id" not in out
  assert "layers of the template" in out and "S-CHORD" in out
  (work / "out" / "design_record.json").write_text(
      json.dumps({"sfrs": "A", "basis": {"sds": 1.0, "R": 5}, "zones": [{"id": "Z1", "gage": 20}], "extra": 1,
                  "reported": {"C1": 2}}))
  out = tool("check", work / "out" / "design_record.json", "--roots", work, home=ws["home"])
  assert "keys of the template" not in out and "compared with the template" in out


@pytest.mark.feature("checks")
def test_check_ifc_text_scan_reports_step_syntax_and_accepts_a_model_of_buildings(ws):
  p = ws["work"] / "site.ifc"
  good = ("ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n#1=IFCPROJECT('2O2Fr$t4X7Zf8NOew3FLOH',$,'P',$,$,$,$,$,$);\n"
          "#2=IFCBUILDING('2O2Fr$t4X7Zf8NOew3FLOI',$,'B1',$,$,$,$,$,$,$,$,$);\nENDSEC;\nEND-ISO-10303-21;\n")
  p.write_text(good)
  out = tool("check", p, home=ws["home"])
  if "ifcopenshell is not installed" not in out:  # the library is there: the text scan is not used
    return
  assert "0 errors" in out and "1 IfcBuilding" in out
  p.write_text(good.replace("#2=IFCBUILDING(", "#3=IFCPROPERTYSINGLEVALUE('n',$,'IfcLabel('x')',$);\n#4=IFCSIUNIT(*,'.LENGTHUNIT.',$,'.METRE.');\n"
                                               "#5=IFCCARTESIANPOINTLIST2D(((#130,#18)));\n#2=IFCBUILDING("))
  out = tool("check", p, home=ws["home"])
  assert "typed values are written as quoted text" in out and "enumeration values are quoted" in out
  assert "not defined (#18, #130)" in out and "drops every entity after it" in out


@pytest.mark.feature("checks")
def test_check_uses_schemas_examples_and_example_models_the_task_ships(ws):
  work = ws["work"]
  (work / "templates").mkdir(exist_ok=True)
  (work / "docs").mkdir()
  (work / "out").mkdir(exist_ok=True)
  (work / "templates" / "log.schema.json").write_text(json.dumps(
      {"columns": ["PACKAGE", "SHEET", "ACTION"], "notes": {"ACTION": "ADD | REVISE | NONE"}}))
  (work / "out" / "log.csv").write_text("SHEET,STATUS\nS-101,ok\n")
  (work / "docs" / "standard.md").write_text(
      "The parameter file is named `geometry.json` with this shape:\n\n```json\n"
      '{"project": {"cost": 0.0}, "pads": {"<PAD-ID>": {"depth_in": 0, "stratum": "I|II|III"}}}\n```\n')
  (work / "out" / "geometry.json").write_text(json.dumps({"project": {}, "pads": {"P1": {"depth_in": None, "stratum": "Stratum I"}}}))
  line = ("ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n#1=IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.);\n"
          "#2=IFCUNITASSIGNMENT((#1));\n#3=IFCPROJECT('2O2Fr$t4X7Zf8NOew3FLOH',$,'P',$,$,$,$,$,#2);\n"
          "#4=IFCBUILDING('2O2Fr$t4X7Zf8NOew3FLOI',$,'B',$,$,$,$,$,$,$,$,$);\n{}ENDSEC;\nEND-ISO-10303-21;\n")
  (work / "docs" / "example.ifc").write_text(line.format("".join(f"#{i}=IFCBUILDING('2O2Fr$t4X7Zf8NOew3FLO{i}',$,'C',$,$,$,$,$,$,$,$,$);\n" for i in range(5, 12))))
  (work / "out" / "model.ifc").write_text(line.replace("$,$,$,$,$,#2", "$,$,$,$,$").replace("$,'B',$,$,$,$,$,$,$,$,$", "$,'B',$").format(""))
  out = tool("check", work / "out" / "log.csv", work / "out" / "geometry.json", work / "out" / "model.ifc", "--roots", work,
             home=ws["home"])
  assert "row 1 must be exactly the columns" in out and "Missing: PACKAGE, ACTION" in out
  assert "keys of the example" in out and "project.cost" in out
  assert "is not one of I|II|III" in out and "a number is expected" in out
  assert "IFCPROJECT (#3) has 8, the example has 9" in out and "IFCBUILDING (#4) has 4, the example has 12" in out
  (work / "out" / "log.csv").write_text("PACKAGE,SHEET,ACTION\nA,S-101,DELETE\n")
  out = tool("check", work / "out" / "log.csv", "--roots", work, home=ws["home"])
  assert "column ACTION: values outside the schema's list" in out and "DELETE" in out


@pytest.mark.feature("checks")
def test_keys_of_the_task_text_tables_must_appear_in_the_deliverables(tmp_path):
  import ple_tools

  (tmp_path / "instruction.md").write_text(
      "Schedule:\n\n| plant row key | meaning | unit |\n|---|---|---|\n| `CELLS` | cells | - |\n| `GPMTOTAL` | flow | gpm |\n"
      "| `COC` | cycles | - |\n\nOther:\n\n| file | note |\n|---|---|\n| `a.csv` | x |\n")
  (tmp_path / "plan.dxf").write_text("0\nTEXT\n1\nCELLS=4\n1\nGPMTOTAL=900\n")
  r = ple_tools.against_instruction_keys([str(tmp_path / "plan.dxf")], str(tmp_path / "instruction.md"))
  assert len(r["errors"]) == 1 and "Missing: COC" in r["errors"][0]
  (tmp_path / "plan.dxf").write_text("CELLS=4 GPMTOTAL=900 COC=5")
  assert not ple_tools.against_instruction_keys([str(tmp_path / "plan.dxf")], str(tmp_path / "instruction.md"))["errors"]


@pytest.mark.feature("checks")
def test_a_register_must_name_the_numbered_requirements_of_the_input_documents(tmp_path):
  import ple_tools

  root = tmp_path / "in"
  (root / "criteria").mkdir(parents=True)
  ids = [f"E-{n:02d}" for n in range(1, 10)]
  (root / "criteria" / "manual.md").write_text(
      "| | convention | source |\n|---|---|---|\n" + "".join(f"| **C{n}** | x | y |\n" for n in range(1, 10))
      + "\n| id | | requirement | source |\n|---|---|---|---|\n" + "".join(f"| **{i}** | HARD | shall | doc |\n" for i in ids))
  tables = ple_tools.clause_id_tables([str(root)], [])
  assert [t[1] for t in tables] == [ids]
  out = tmp_path / "out"
  out.mkdir()
  reg = out / "register.csv"
  reg.write_text("family,document,clause,value,how\nCounting,manual.md,C1,1,x\nE-01,manual.md,5,1,x\n")
  r = ple_tools.against_clause_ids([str(reg)], [str(root)])
  assert len(r["errors"]) == 1 and "names 1 of them" in r["errors"][0] and "E-02" in r["errors"][0]
  reg.write_text("family,document,clause,value,how\n" + "".join(f"{i},manual.md,5,1,x\n" for i in ids))
  assert ple_tools.against_clause_ids([str(reg)], [str(root)]) is None
  (out / "notes.csv").write_text("a,b\n1,2\n")
  assert ple_tools.against_clause_ids([str(out / "notes.csv")], [str(tmp_path / "none")]) is None


@pytest.mark.feature("checks")
def test_ifc_text_is_checked_against_the_schema_table_without_a_library():
  import ple_tools

  head = "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n"
  body = ("#1=IFCDIRECTION((0.,0.,1.));\n#2=IFCRECTANGLEPROFILEDEF(.AREA.,$,$,2.,3.);\n"
          "#3=IFCEXTRUDEDAREASOLID(#2,$,#1,0.0);\n#4=IFCBUILDINGSTOREY('2O2Fr$t4X7Zf8NOew3FLOH',$,'S',$,$,$,$,$,$,4.0.);\n"
          "#5=IFCBUILDING('2O2Fr$t4X7Zf8NOew3FLOI',$,'B',$);\n#6=IFCOUNITASSIGNMENT((#1));\n")
  r = {"errors": [], "warnings": [], "info": []}
  ple_tools.step_schema_check(head + body + "ENDSEC;\nEND-ISO-10303-21;\n", r)
  text = " | ".join(r["errors"])
  assert "malformed numbers" in text and "4.0." in text
  assert "IFCBUILDING (#5) has 4, needs 12" in text
  assert "did you mean IFCUNITASSIGNMENT" in text
  assert "Depth 0.0" in text
  r = {"errors": [], "warnings": [], "info": []}
  good = body.replace("0.0);", "3.5);").replace("4.0.", "4.0").replace("$,'B',$", "$,'B',$,$,$,$,$,$,$,$,$").replace("IFCOUNIT", "IFCUNIT")
  ple_tools.step_schema_check(head + good + "ENDSEC;\nEND-ISO-10303-21;\n", r)
  assert not r["errors"], r["errors"]
