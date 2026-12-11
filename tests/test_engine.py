"""Unit tests for harness/engine.py (pure logic). Run: tests/run.sh"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import engine  # noqa: E402
import pytest  # noqa: E402

SPEC = """Here it is:
```json
{"objective": "Check the memo", "decision_asked": "accept or reject",
 "deliverables": [{"path": "/app/output/memo.docx", "format": "docx", "must_contain": ["decision"]}],
 "constraints": [{"id": "C1", "text": "bearing pressure below allowable", "hard": true, "value": "3000 psf"},
                 {"text": "use the latest revision", "hard": "false"}],
 "acceptance": [{"text": "memo states the decision"}, "every value cited"],
 "unknowns": ["which revision governs"], "key_terms": ["allowable bearing"],
 "risk": "HIGH", "complexity": "weird", "ambiguity": "low"}
```"""


@pytest.mark.feature("spec")
def test_parse_spec_normalises_fields():
  s = engine.parse_spec(SPEC)
  assert s.parsed and s.objective == "Check the memo"
  assert s.deliverables[0]["path"] == "/app/output/memo.docx"
  assert [c["hard"] for c in s.constraints] == [True, False]
  assert s.constraints[1]["id"] == "C2" and [a["id"] for a in s.acceptance] == ["A1", "A2"]
  assert (s.risk, s.complexity, s.ambiguity) == ("high", "medium", "low")
  assert len(s.hard_constraints) == 1


@pytest.mark.feature("spec")
def test_parse_spec_garbage_is_unparsed():
  s = engine.parse_spec("I think the task is about drainage.")
  assert not s.parsed and s.deliverables == []


@pytest.mark.feature("spec")
def test_merge_survey_paths_adds_missing_only():
  s = engine.parse_spec(SPEC)
  added = engine.merge_survey_paths(s, ["/app/output/memo.docx", "/app/output/register.xlsx", "/app/output"])
  assert added == ["/app/output/register.xlsx"]  # /app/output is a parent of known deliverables


@pytest.mark.feature("route")
def test_route_light_standard_deep():
  light = engine.Spec(parsed=True, deliverables=[{"path": "/a/out.md"}], risk="low", ambiguity="low", complexity="low")
  assert engine.choose_route(light, 3).name == "light"
  deep = engine.parse_spec(SPEC)  # risk high
  r = engine.choose_route(deep, 100)
  assert r.name == "deep" and r.verify_rounds == 2 and r.assure
  assert engine.choose_route(engine.Spec(), 3).name == "standard"  # unparsed spec never takes the light path
  assert engine.choose_route(light, 3, override="deep").name == "deep"


@pytest.mark.feature("pack")
def test_select_context_budget_dedup_and_order():
  base = "The allowable bearing pressure is 3000 psf per the geotechnical report section 4.2 table 3 " * 3
  items = [
      {"text": base, "relevance": 1.0, "importance": 1.0, "path": "a"},
      {"text": base, "relevance": 0.9, "importance": 1.0, "path": "b"},  # duplicate of a
      {"text": "Wind speed 115 mph exposure C per ASCE 7-22 chapter 26 for the roof diaphragm design " * 3,
       "relevance": 0.8, "importance": 0.8, "path": "c"},
      {"text": "Seismic design category D, Sds 1.0, site class D, importance factor 1.25 for the facility " * 3,
       "relevance": 0.6, "importance": 0.8, "path": "d"},
      {"text": "---- | ---- | ----", "relevance": 0.1, "importance": 0.1, "path": "noise"},
  ]
  chosen = engine.select_context(items, budget_tokens=10_000)
  paths = [c["path"] for c in chosen]
  assert "b" not in paths and "noise" not in paths
  assert paths[0] == "a" and paths[-1] == "c"  # best first, second best last
  small = engine.select_context(items, budget_tokens=120)
  assert len(small) == 1


@pytest.mark.feature("pack")
def test_weights_parse():
  w = engine.parse_weights("rel=2,noise=0,bogus=3,conf=x")
  assert w["rel"] == 2 and w["noise"] == 0 and w["conf"] == engine.DEFAULT_WEIGHTS["conf"]


@pytest.mark.feature("steps")
def test_steps_parse_and_render():
  steps = engine.parse_steps('contract...\n```json\n[{"id":"S1","objective":"read inputs","depends_on":[]},'
                             '{"objective":"build","depends_on":["S1"],"verify":"inspect"}]\n```')
  assert [s["id"] for s in steps] == ["S1", "S2"] and steps[1]["depends_on"] == ["S1"]
  assert "S2 after S1" in engine.render_steps(steps)


@pytest.mark.feature("checks")
def test_criteria_pass_without_evidence_is_inconclusive():
  v = engine.parse_criteria('{"criteria":[{"id":"A1","status":"PASS","evidence":""},'
                            '{"id":"C1","status":"PASS","evidence":"memo.docx para 1 says reject"}],"overall":"PASS"}')
  assert [c["status"] for c in v["criteria"]] == ["INCONCLUSIVE", "PASS"]
  assert v["overall"] == "INCONCLUSIVE"  # never better than its worst part


@pytest.mark.feature("checks")
def test_criteria_fail_dominates_and_gaps_list():
  v = engine.parse_criteria('{"criteria":[{"id":"C1","status":"FAIL","evidence":"B4=TBD","fix":"compute B4"},'
                            '{"id":"A1","status":"PASS","evidence":"section 2 present in memo"}],"overall":"PASS"}')
  assert v["overall"] == "FAIL"
  gaps = engine.criteria_gaps(v, ["out.xlsx: placeholder"])
  assert gaps.startswith("1. [file check]") and "compute B4" in gaps


@pytest.mark.feature("checks")
def test_criteria_plain_text_fallback():
  assert engine.parse_criteria("PASS")["overall"] == "INCONCLUSIVE"
  assert engine.parse_criteria("1. the memo is missing")["overall"] == "FAIL"


@pytest.mark.feature("assure")
def test_assurance_rules():
  text = ('{"feasibility":{"status":"PASS","evidence":[{"claim":"bearing 2,100 < 3,000 psf","source":"calc.xlsx B4",'
          '"kind":"fact"}]},"human_factors":{"status":"PASS","evidence":[{"claim":"looks fine","kind":"hypothesis"}]},'
          '"fitness":{"status":"FAIL","critical":true,"actions":["add the decision"]}}')
  a = engine.parse_assurance(text)
  assert a["feasibility"]["status"] == "PASS"
  assert a["human_factors"]["status"] == "INCONCLUSIVE"  # no sourced fact
  assert a["decision"] == "REJECTED" and engine.blockers(a) == ["[fitness CRITICAL] add the decision"]


@pytest.mark.feature("assure")
def test_decide_never_averages():
  dims = lambda f, h, x: {"feasibility": f, "human_factors": h, "fitness": x}
  ok = {"status": "PASS", "critical": False}
  part = {"status": "PARTIAL", "critical": False}
  inc = {"status": "INCONCLUSIVE", "critical": False}
  fail_nc = {"status": "FAIL", "critical": False}
  assert engine.decide(dims(ok, ok, ok)) == "APPROVED"
  assert engine.decide(dims(ok, ok, part)) == "CONDITIONALLY APPROVED"
  assert engine.decide(dims(ok, inc, ok)) == "INSUFFICIENT EVIDENCE"
  assert engine.decide(dims(ok, ok, fail_nc)) == "CONDITIONALLY APPROVED"
  assert engine.decide(dims(ok, ok, {"status": "FAIL", "critical": True})) == "REJECTED"


@pytest.mark.feature("roles")
def test_role_settings():
  r = engine.role_settings("planner:effort=high;worker:effort=medium,output=16000;bad")
  assert r == {"planner": {"effort": "high"}, "worker": {"effort": "medium", "output": "16000"}}


@pytest.mark.feature("route")
def test_method_notes_by_format():
  s = engine.Spec(deliverables=[{"path": "/a/x.xlsx", "format": "xlsx"}, {"path": "/a/y.zip", "format": "zip"}])
  notes = engine.method_notes(s)
  assert "Spreadsheet" in notes and "Package" in notes and "IFC" not in notes


@pytest.mark.feature("core")
def test_json_block_variants():
  assert engine.parse_json_block('text {"a": 1} more') == {"a": 1}
  assert engine.parse_json_block("```\n[1,2]\n```") == [1, 2]
  assert engine.parse_json_block("none") is None


@pytest.mark.feature("prescore")
def test_prescore_formula_and_pessimism():
  text = json.dumps({"items": [
      {"deliverable": "a.xlsx", "objective": {"estimate": 0.5},
       "constraints": [{"text": "Vd <= Vr", "hard": True, "met": "yes", "evidence": "a.xlsx C4"},
                       {"text": "units kN", "hard": False, "met": "yes"}]},  # no evidence -> unknown
      {"deliverable": "b.pdf", "exists": False}]})
  ps = engine.parse_prescore(text)
  assert ps["parsed"] and ps["unknown"] == 1 and ps["hard_open"] == 0
  assert ps["score"] == 0.25  # a: 0.4*0.5 + 0.6*1*0.5 = 0.5; b: 0
  assert ps["losses"][0]["what"].startswith("b.pdf")


@pytest.mark.feature("prescore")
def test_prescore_open_hard_constraint_caps_item():
  it = {"deliverable": "x", "exists": True, "objective": 1.0, "objective_basis": "",
        "constraints": [{"text": "h", "hard": True, "met": "no", "evidence": "", "fix": ""},
                        {"text": "s", "hard": False, "met": "yes", "evidence": "e", "fix": ""}]}
  assert engine.item_score(it)["s"] == pytest.approx(0.2)
  v = engine.prescore_value([it])
  assert v["losses"][0]["gain"] == pytest.approx(0.8) and "HARD" in v["losses"][0]["what"]


@pytest.mark.feature("prescore")
def test_prescore_unparsable_reply():
  ps = engine.parse_prescore("I think it is fine.")
  assert not ps["parsed"] and ps["score"] == 0.0 and ps["losses"] == []


@pytest.mark.feature("reqs")
def test_requirements_are_checked_against_the_text_read():
  src = "=== DOCUMENT: std.txt ===\n5.3.2 Earth ambient shall be 27.4 C. Load not to exceed 1,500 lb (Table 4).\n"
  reply = json.dumps([
      {"document": "std.txt", "clause": "5.3.2", "requirement": "Earth ambient", "value": "27.4", "unit": "C"},
      {"document": "x", "clause": "Table 4", "requirement": "Load limit", "value": "1500", "unit": "lb"},
      {"document": "std.txt", "clause": "7.1", "requirement": "not in the text"},
      {"document": "std.txt", "clause": "5.3", "requirement": "prefix of a clause is not that clause"},
      {"document": "std.txt", "clause": "", "requirement": "made-up value", "value": "99"},
  ])
  got = engine.parse_requirements(reply, src, ["std.txt"])
  assert [r["clause"] for r in got["rows"]] == ["5.3.2", "Table 4", ""] and got["dropped"] == 2
  assert got["rows"][1]["value"] == "1500" and got["rows"][2]["value"] == ""
  rows = engine.merge_requirements(got["rows"] + got["rows"])
  assert len(rows) == 3 and engine.requirements_csv(rows).startswith("document,clause,requirement")
  assert "more rows: read /x.csv" in engine.render_requirements(rows, "/x.csv", 600)


@pytest.mark.feature("pack2")
def test_select_context_caps_one_document():
  mk = lambda i, path: {"text": f"Requirement {i}: the allowable value for item {i} is {i * 7} units per clause {i}.{i} " * 6,
                        "relevance": 1.0 - i * 0.01, "importance": 1.0, "path": path}
  items = [mk(i, "long.pdf") for i in range(8)] + [mk(20 + i, "other.pdf") for i in range(3)]
  free = engine.select_context(items, budget_tokens=800)
  capped = engine.select_context(items, budget_tokens=800, doc_share=0.35)
  assert all(c["path"] == "long.pdf" for c in free)
  assert any(c["path"] == "other.pdf" for c in capped)
  assert sum(len(c["text"]) // 4 + 30 for c in capped if c["path"] == "long.pdf") <= 0.35 * 800


@pytest.mark.feature("pack2")
def test_reference_queries_follow_clauses_and_document_codes():
  items = [{"path": "/w/rules/TWP-09_procedure.md",
            "text": "Striking follows clause 7.2 and the limits of Table 4. Loads per EDS-26 and UFC 3-520-01."},
           {"path": "/w/a.md", "text": "See clause 7.2 for reshoring. TWP-09 governs."}]
  refs = [q for q, _ in engine.reference_queries(items, ["scaffold tie interval Table 4"])]
  assert refs[0] == "clause 7.2"  # cited twice
  assert "EDS-26" in refs and "UFC 3-520-01" not in refs  # "per EDS-26" has a cue; a code seen once without one waits
  assert "TWP-09" not in refs  # the passage's own document
  assert not any(r.lower() == "table 4" for r in refs)  # already asked in the first round
  noise = [{"path": "/w/x.dxf", "text": "ENCODING UTF-8. DECK SPAN 4 FT. LINE 14. NOTE 1. JOISTS AT 4 FT. see A-301."}] * 2
  assert [q for q, _ in engine.reference_queries(noise, [])] == ["A-301"]


@pytest.mark.feature("pack2")
def test_pack_queries_extended_adds_deliverables_first():
  spec = engine.Spec(deliverables=[{"path": "/w/output/submission.zip", "format": "zip",
                                    "must_contain": ["schedule.csv", "note.md"], "template": ""},
                                   {"path": "/w/output/memo.md", "format": "md"}],
                     constraints=[{"id": "C1", "text": "bearing pressure below allowable", "hard": True}])
  plain = [q for q, _ in engine.pack_queries(spec)]
  ext = [q for q, _ in engine.pack_queries(spec, extended=True)]
  assert plain == ["bearing pressure below allowable"]
  assert ext[0].startswith("schedule.csv") and any(q.startswith("memo.md") for q in ext)
  assert not any(q.startswith("submission.zip") for q in ext) and ext[-1] == plain[0]
