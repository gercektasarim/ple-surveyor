"""ON/OFF tests for every harness switch, on the simulated task (tests/simkit.py). Run: tests/run.sh (from the harness folder)

Each group checks that its switch, when on, produces its behaviour, and when off, leaves no trace of it.
Simulation results are cached per configuration, so groups that share a configuration share one run.
"""
import functools
import json
import os
import subprocess
import sys

import pytest

import simkit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALL = "survey,index,spec,validate,pack,route,steps,plan,work,verify,checks,snapshot,audit,assure,research,guard"
LEGACY = "survey,plan,work,verify,audit"


@functools.lru_cache(maxsize=None)
def sim(phases, env=(), worker="normal", badfix=False):
  return simkit.run(phases, dict(env), worker, badfix)


def phases_of(r):
  return {m["phase"]: m for m in r["metrics"]}


def full():
  return sim(ALL, (("ROUTE", "deep"), ("TOKEN_BUDGET", "3000000"), ("ASSURE_REPORT", "final"),
                   ("ROLE_SETTINGS", "planner:effort=high")), badfix=True)


def plain():
  return sim("work")


def legacy():
  return sim(LEGACY, badfix=True)


def worker_prompt(r):
  return r["seen"]["worker"]["user"]


# ---------------------------------------------------------------- core and budget

@pytest.mark.feature("core")
def test_plain_tool_loop_delivers():
  r = plain()
  assert r["files"]["results.csv"] and r["files"]["memo.md"]
  assert set(r["roles"]) <= {"worker", "wrote", "fixed"}


@pytest.mark.feature("core")
def test_everything_on_runs_end_to_end():
  r = full()
  assert phases_of(r)["end"]["rounds"] >= 1 and r["files"]["results.csv"]


@pytest.mark.feature("budget")
def test_budget_on_is_respected_and_logged():
  r = sim("work", (("TOKEN_BUDGET", "60000"),), worker="explorer")
  end = phases_of(r)["end"]
  assert end["tokens"] <= 60000
  assert any(l.startswith("tokens: ") and "budgeted" in l for l in r["logs"])


@pytest.mark.feature("budget")
def test_budget_off_has_no_budget_log():
  assert not any("budgeted" in l for l in plain()["logs"])


# ---------------------------------------------------------------- survey

@pytest.mark.feature("survey")
def test_survey_on_adds_workspace_inventory():
  assert "## Workspace survey" in worker_prompt(legacy())


@pytest.mark.feature("survey")
def test_survey_off_no_inventory():
  assert "## Workspace survey" not in worker_prompt(plain())


# ---------------------------------------------------------------- P1 index and spec

@pytest.mark.feature("index")
def test_index_on_builds_and_offers_search():
  r = sim("index,work")
  assert phases_of(r)["index"]["ok"] is True
  assert "search_docs" in r["seen"]["worker"]["tools"]


@pytest.mark.feature("index")
def test_index_off_no_search_tool():
  assert "search_docs" not in plain()["seen"]["worker"]["tools"]


@pytest.mark.feature("spec")
def test_spec_on_parsed_without_tools_and_shown_to_worker():
  r = sim("spec,work")
  s = phases_of(r)["spec"]
  assert s["parsed"] and s["deliverables"] == 2 and s["hard"] == 1
  assert r["seen"]["spec"]["tools"] == []
  assert any(c["role"] == "spec" and not c["has_tools"] for c in r["calls"])
  assert "## Task specification" in worker_prompt(r)


@pytest.mark.feature("spec")
def test_spec_off_no_spec_call():
  r = plain()
  assert "spec" not in r["roles"] and "## Task specification" not in worker_prompt(r)


# ---------------------------------------------------------------- P2 validate and pack

@pytest.mark.feature("validate")
def test_validate_on_finds_family_superseded_and_missing_input():
  r = sim("index,spec,validate,work")
  v = phases_of(r)["validate"]
  assert v["families"] == 1 and v["flagged"] >= 1 and v["missing"] == 1
  assert "## Context check" in worker_prompt(r) and "Field_Notes_2026.pdf" in worker_prompt(r)


@pytest.mark.feature("validate")
def test_validate_off_no_context_check():
  r = sim("index,spec,work")
  assert "validate" not in phases_of(r) and "## Context check" not in worker_prompt(r)


@pytest.mark.feature("pack")
def test_pack_on_selects_sourced_passages():
  r = sim("index,spec,pack,work")
  p = phases_of(r)["pack"]
  assert p["chosen"] >= 1 and p["tokens"] <= 6000
  assert "## Context pack" in worker_prompt(r) and "Design_Criteria_Rev2.txt" in worker_prompt(r)


@pytest.mark.feature("pack")
def test_pack_off_no_pack():
  r = sim("index,spec,work")
  assert "pack" not in phases_of(r) and "## Context pack" not in worker_prompt(r)


@pytest.mark.feature("pack")
def test_pack_respects_its_token_size():
  r = sim("index,spec,pack,work", (("PACK_TOKENS", "120"),))
  assert phases_of(r)["pack"]["tokens"] <= 160


def pack_part(r):
  return worker_prompt(r).split("## Context pack", 1)[1]


@pytest.mark.feature("pack2")
def test_pack2_on_keeps_only_documents_in_force():
  r = sim("index,spec,pack,pack2,work")
  assert "Design_Criteria_Rev2.txt" in pack_part(r)
  assert "SUPERSEDED" not in pack_part(r) and "Rev1.txt" not in pack_part(r)
  assert "documents" in phases_of(r)["pack"]


@pytest.mark.feature("pack2")
def test_pack2_off_keeps_the_old_retrieval():
  r = sim("index,spec,pack,work")
  assert phases_of(r)["pack"]["refs"] == 0
  assert "SUPERSEDED" in pack_part(r) or "Rev1.txt" in pack_part(r)


@pytest.mark.feature("docmap")
def test_docmap_on_puts_the_map_in_the_prompt():
  r = sim("index,spec,docmap,work")
  assert phases_of(r)["docmap"]["documents"] >= 4
  prompt = worker_prompt(r)
  assert "## Document map" in prompt and "[NOT IN FORCE]" in prompt and "columns: item, load_kN" in prompt


@pytest.mark.feature("docmap")
def test_docmap_off_no_map():
  r = sim("index,spec,work")
  assert "docmap" not in phases_of(r) and "## Document map" not in worker_prompt(r)


# ---------------------------------------------------------------- P3 route, steps, plan

@pytest.mark.feature("route")
def test_route_light_skips_planner_and_assurance():
  r = sim("spec,route,plan,work,verify,assure", (("ROUTE", "light"),))
  ro = phases_of(r)["route"]
  assert ro["route"] == "light" and ro["plan"] is False and ro["assure"] is False
  assert "planner" not in r["roles"] and "design" not in r["roles"]


@pytest.mark.feature("route")
def test_route_auto_reads_the_spec_and_adds_method_notes():
  r = sim("spec,route,plan,work")
  assert phases_of(r)["route"]["route"] in ("standard", "deep")  # risk high in the spec: never light
  assert "## Method notes" in worker_prompt(r)


@pytest.mark.feature("route")
def test_route_off_planner_still_runs():
  r = sim("spec,plan,work")
  assert "route" not in phases_of(r) and r["roles"].get("planner", 0) >= 1


@pytest.mark.feature("steps")
def test_steps_on_parses_plan_and_offers_progress_tool():
  r = sim("plan,steps,work")
  assert phases_of(r)["steps"]["steps"] == 2
  assert "plan_status" in r["seen"]["worker"]["tools"]
  assert "## Execution plan" in worker_prompt(r) and "```json" not in worker_prompt(r)


@pytest.mark.feature("steps")
def test_steps_off_no_progress_tool():
  r = sim("plan,work")
  assert "plan_status" not in r["seen"]["worker"]["tools"] and "steps" not in phases_of(r)


@pytest.mark.feature("plan")
def test_plan_on_contract_reaches_worker():
  assert "## Deliverable contract (from the planner)" in worker_prompt(sim("plan,work"))


@pytest.mark.feature("plan")
def test_plan_off_no_planner():
  r = plain()
  assert "planner" not in r["roles"] and "Deliverable contract" not in worker_prompt(r)


# ---------------------------------------------------------------- P4 role settings and snapshot

@pytest.mark.feature("roles")
def test_role_settings_on_reach_the_request():
  r = sim("plan,work", (("ROLE_SETTINGS", "planner:effort=low;worker:output=3000"),))
  assert r["seen"]["planner"]["effort"] == "low"
  assert r["seen"]["worker"]["max_tokens"] <= 3000


@pytest.mark.feature("roles")
def test_role_settings_off_defaults():
  r = sim("plan,work")
  assert r["seen"]["planner"]["effort"] != "low" and r["seen"]["worker"]["max_tokens"] > 3000


@pytest.mark.feature("snapshot")
def test_snapshot_on_rolls_back_a_harmful_fix():
  r = sim("work,verify,checks,snapshot", badfix=True)
  fix1 = phases_of(r)["fix1"]
  assert fix1["rolled_back"] is True and fix1["lost"] == 1
  assert r["files"]["memo.md"]  # restored


@pytest.mark.feature("snapshot")
def test_snapshot_off_harmful_fix_stays():
  r = sim("work,verify,checks", badfix=True)
  assert "fix1" not in phases_of(r) and r["files"]["memo.md"] is None


# ---------------------------------------------------------------- P5 verify, checks, audit

@pytest.mark.feature("verify")
def test_verify_on_reviewer_gaps_get_fixed():
  r = sim("work,verify")
  assert r["roles"].get("verifier", 0) >= 1 and r["roles"].get("fixed", 0) >= 1
  assert "TBD" not in r["files"]["results.csv"]


@pytest.mark.feature("verify")
def test_verify_off_no_reviewer():
  r = plain()
  assert "verifier" not in r["roles"] and "TBD" in r["files"]["results.csv"]


@pytest.mark.feature("checks")
def test_checks_on_file_check_and_evidence_verdicts():
  r = sim("work,verify,checks")
  v1 = phases_of(r)["verify1"]
  assert v1["check_errors"] >= 1 and v1["INCONCLUSIVE"] == 1 and v1["parsed"]
  assert '"criteria"' in r["seen"]["verifier"]["system"]
  assert "Deterministic file checks" in r["seen"]["verifier"]["user"]


@pytest.mark.feature("checks")
def test_checks_off_legacy_reviewer_prompt():
  r = sim("work,verify")
  assert '"criteria"' not in r["seen"]["verifier"]["system"]
  assert "PASS" in r["seen"]["verifier"]["system"] and "check_errors" not in phases_of(r)["verify1"]


@pytest.mark.feature("audit")
def test_audit_on_logs_and_checks_paths():
  assert "audit" in phases_of(sim("work,audit"))


@pytest.mark.feature("audit")
def test_audit_off_no_audit():
  assert "audit" not in phases_of(plain())


# ---------------------------------------------------------------- P5b assurance

@pytest.mark.feature("assure")
def test_assure_on_design_gate_revises_plan_and_final_gate_corrects():
  r = full()
  ph = phases_of(r)
  assert ph["assure_design1"]["decision"] == "REJECTED"
  assert ph["assure_design2"]["decision"] in ("CONDITIONALLY APPROVED", "APPROVED")
  assert r["roles"]["planner_answers"] == 2
  assert ph["assure_final"]["decision"] == "REJECTED" and "assure_fix" in ph
  assert "Engineering assurance" in r["summary"]


@pytest.mark.feature("assure")
def test_assure_off_no_assurance():
  r = legacy()
  assert not any(k.startswith("assure") for k in phases_of(r))
  assert "design" not in r["roles"] and "final" not in r["roles"]


# ---------------------------------------------------------------- P8 researcher

@pytest.mark.feature("research")
def test_research_on_worker_asks_and_gets_an_answer():
  r = sim("index,work,research")
  assert "ask_researcher" in r["seen"]["worker"]["tools"]
  assert r["roles"].get("researcher", 0) >= 2 and "researcher" in phases_of(r)
  assert "ask_researcher" not in r["seen"]["researcher"]["tools"]  # no recursion


@pytest.mark.feature("research")
def test_research_off_not_offered():
  assert "ask_researcher" not in plain()["seen"]["worker"]["tools"]


# ---------------------------------------------------------------- guard

@pytest.mark.feature("guard")
def test_guard_on_explorer_writes_after_checkpoint():
  r = sim("work,guard", (("TOKEN_BUDGET", "400000"),), worker="explorer")
  guards = [m for m in r["metrics"] if m["phase"] == "guard"]
  assert guards and guards[0]["missing"] == 2
  assert r["files"]["results.csv"] and r["files"]["memo.md"]
  assert phases_of(r)["guard_end"]["missing"] == 0


@pytest.mark.feature("draft")
def test_draft_on_stubborn_writes_once_output_is_shortened():
  r = sim("work,guard,draft", (("TOKEN_BUDGET", "800000"),), worker="stubborn")
  assert phases_of(r)["draft"]["missing"] == 2 and "draft_end" in phases_of(r)
  assert r["files"]["results.csv"] and r["files"]["memo.md"]


@pytest.mark.feature("draft")
def test_draft_off_stubborn_delivers_nothing():
  r = sim("work,guard", (("TOKEN_BUDGET", "800000"),), worker="stubborn")
  assert r["files"]["results.csv"] is None and "draft" not in phases_of(r)


@pytest.mark.feature("draft")
def test_draft_never_starts_when_files_exist_at_first_checkpoint():
  r = sim("work,guard,draft", (("TOKEN_BUDGET", "400000"),), worker="explorer")
  assert "draft" not in phases_of(r) and r["files"]["results.csv"]


@pytest.mark.feature("guard")
def test_guard_off_explorer_delivers_nothing():
  r = sim("work", (("TOKEN_BUDGET", "400000"),), worker="explorer")
  assert r["files"]["results.csv"] is None and "guard" not in phases_of(r)


@pytest.mark.feature("guard")
def test_guard_on_refuses_final_answer_without_files():
  r = sim("work,guard", worker="quitter")
  assert phases_of(r)["guard_stop"]["missing"] == 2
  assert r["files"]["results.csv"] and r["files"]["memo.md"] and phases_of(r)["guard_end"]["missing"] == 0


@pytest.mark.feature("guard")
def test_guard_off_final_answer_without_files_is_accepted():
  r = sim("work", worker="quitter")
  assert r["files"]["results.csv"] is None and "guard_stop" not in phases_of(r)


@pytest.mark.feature("guard")
def test_guard_on_unchanged_starter_file_counts_as_missing():
  r = sim("work,guard", worker="stub")
  assert phases_of(r)["guard_stop"]["missing"] == 2 and "F1,120" in r["files"]["results.csv"]
  r = sim("work,guard", (("GUARD_STOP", "0"),), worker="stub")
  assert "guard_stop" not in phases_of(r) and "Not delivered:" in r["final_message"]
  assert phases_of(r)["guard_end"]["missing"] == 2


@pytest.mark.feature("guard")
def test_guard_off_unchanged_starter_file_passes_silently():
  r = sim("work", worker="stub")
  assert r["files"]["results.csv"] == "item,load_kN,pressure_psf,ok\n" and "Not delivered:" not in r["final_message"]


@pytest.mark.feature("core")
def test_write_file_without_path_keeps_the_text():
  r = sim("work", worker="pathless")
  assert r["files"]["results.csv"].startswith("item,") and "F1,120" in r["files"]["results.csv"]
  assert any("write_file failed (arguments ['content'])" in line for line in r["logs"])


@pytest.mark.feature("autopath")
def test_autopath_on_table_without_path_goes_to_the_one_missing_table():
  r = sim("work,autopath", worker="pathless")
  assert "F1,120" in r["files"]["results.csv"] and phases_of(r)["autopath"]["kind"] == "table"
  assert phases_of(r)["autopath"]["deliverable"] is True
  assert not any("write_file failed" in line for line in r["logs"])


@pytest.mark.feature("autopath")
def test_autopath_on_script_without_path_becomes_a_build_script():
  r = sim("work,autopath", worker="pyless")
  assert phases_of(r)["autopath"]["kind"] == "python" and phases_of(r)["autopath"]["deliverable"] is False
  assert "F1,120" in r["files"]["results.csv"] and r["files"]["memo.md"]


@pytest.mark.feature("autopath")
def test_autopath_off_script_without_path_is_kept_aside():
  r = sim("work", worker="pyless")
  assert "autopath" not in phases_of(r) and r["files"]["results.csv"] is None
  assert any("write_file failed" in line for line in r["logs"])


@pytest.mark.feature("autopack")
def test_autopack_on_missing_archive_is_packed_from_the_written_files():
  r = sim("work,guard,autopack", (("GUARD_STOP", "0"),), worker="zipper")
  assert phases_of(r)["autopack"]["zips"] == 1 and phases_of(r)["guard_end"]["missing"] == 0
  assert sorted(r["zip_members"]) == ["memo.md", "results.csv"]


@pytest.mark.feature("autopack")
def test_autopack_on_late_in_the_step_packs_and_tells_the_worker():
  r = sim("work,guard,autopack", (("GUARD_STOP", "0"), ("TOKEN_BUDGET", "400000"), ("AUTOPACK_AT", "0")),
          worker="zipper")
  assert r["roles"]["pack_note"] == 1 and sorted(r["zip_members"]) == ["memo.md", "results.csv"]
  assert [m["at"] for m in r["metrics"] if m.get("phase") == "autopack"][-1] == "end"  # repacked: nobody rebuilt it


@pytest.mark.feature("autopack")
def test_autopack_off_missing_archive_stays_missing():
  r = sim("work,guard", (("GUARD_STOP", "0"),), worker="zipper")
  assert "autopack" not in phases_of(r) and r["zip_members"] is None
  assert phases_of(r)["guard_end"]["missing"] == 1


@pytest.mark.feature("register")
def test_register_on_reviews_the_delivered_register():
  r = sim("index,work,register", worker="registrar")
  assert phases_of(r)["register"]["rows"] == 3 and phases_of(r)["register"]["bad"] == 3
  assert r["roles"]["review_ok"] == 1 and "requirement register is graded" in r["seen"]["worker"]["user"]


@pytest.mark.feature("register")
def test_register_off_says_nothing():
  r = sim("index,work", worker="registrar")
  assert "register" not in phases_of(r) and not r["roles"].get("review")
  assert "requirement register is graded" not in r["seen"]["worker"]["user"]


@pytest.mark.feature("computed")
def test_computed_switch_adds_the_rule_only_when_on():
  assert "comes from code you ran" in sim("work,computed")["seen"]["worker"]["system"]
  assert "comes from code you ran" not in plain()["seen"]["worker"]["system"]


@pytest.mark.feature("guard")
def test_guard_on_header_only_table_is_pointed_out_and_counts_as_missing():
  r = sim("work,guard", worker="hollow")
  assert phases_of(r)["guard_hollow"]["files"] == 1 and r["roles"]["hollow_note"] >= 1
  assert "F1,120" in r["files"]["results.csv"] and phases_of(r)["guard_end"]["missing"] == 0


@pytest.mark.feature("guard")
def test_guard_off_header_only_table_passes_silently():
  r = sim("work", worker="hollow")
  assert "F1,120" not in r["files"]["results.csv"] and "guard_hollow" not in phases_of(r)


@pytest.mark.feature("guard")
def test_guard_on_repeated_script_errors_redirect_once_per_pair():
  r = sim("work,guard", (("GUARD_STOP", "0"),), worker="crasher")
  assert phases_of(r)["guard_script"]["fails"] == 2 and r["roles"]["redirected"] == 1


@pytest.mark.feature("guard")
def test_guard_off_repeated_script_errors_get_no_note():
  r = sim("work", worker="crasher")
  assert "guard_script" not in phases_of(r) and r["roles"]["redirected"] == 0


@pytest.mark.feature("guard")
def test_guard_on_misplaced_files_are_pointed_out_and_placed():
  r = sim("work,guard", worker="misplacer")
  assert r["roles"]["misplaced_hint"] >= 1 and phases_of(r)["guard_moved"]["moved"] == 2
  assert "F1,120" in r["files"]["results.csv"] and r["files"]["memo.md"] and phases_of(r)["guard_end"]["missing"] == 0


@pytest.mark.feature("guard")
def test_guard_off_misplaced_files_stay_misplaced():
  r = sim("work", worker="misplacer")
  assert r["files"]["results.csv"] is None and "guard_moved" not in phases_of(r)


@pytest.mark.feature("guard")
def test_guard_on_final_answer_admits_missing_files():
  r = sim("work,guard", (("TOKEN_BUDGET", "400000"), ("GUARD_AT", "0.99")), worker="explorer")
  assert r["files"]["results.csv"] is None
  assert "Not delivered:" in r["final_message"] and phases_of(r)["guard_end"]["missing"] == 2


# ---------------------------------------------------------------- prescore

@pytest.mark.feature("prescore")
def test_prescore_on_estimates_fixes_and_rescores():
  r = sim("work,prescore")
  m = phases_of(r)
  assert m["prescore_1"]["score"] == 0.5 and m["prescore_1"]["hard_open"] == 1
  assert m["prescore_2"]["score"] == 1.0
  assert m["prescore_fix"]["before"] == 0.5 and m["prescore_fix"]["after"] == 1.0 and not m["prescore_fix"]["rolled_back"]
  assert "TBD" not in r["files"]["results.csv"]
  prompt = r["seen"]["prescore"]
  assert "0.4 * p + 0.6 * G * O'" in prompt["system"] and "write_file" not in prompt["tools"]


@pytest.mark.feature("prescore")
def test_prescore_off_leaves_tbd_and_no_estimator():
  r = sim("work")
  assert "prescore" not in r["roles"] and not any(k.startswith("prescore") for k in phases_of(r))
  assert "TBD" in r["files"]["results.csv"]


@pytest.mark.feature("prescore")
def test_prescore_above_target_skips_fix():
  r = sim("work,prescore", (("PRESCORE_TARGET", "0.4"),))
  m = phases_of(r)
  assert "prescore_1" in m and "prescore_fix" not in m and "prescore_2" not in m
  assert r["roles"].get("ps_fix", 0) == 0


@pytest.mark.feature("prescore")
def test_prescore_without_rescore_runs_one_estimate():
  r = sim("work,prescore", (("PRESCORE_RESCORE", "0"),))
  m = phases_of(r)
  assert "prescore_2" not in m and m["prescore_fix"]["after"] is None
  assert "TBD" not in r["files"]["results.csv"]


@pytest.mark.feature("prescore")
def test_prescore_with_snapshot_rolls_back_a_harmful_round():
  r = sim("work,prescore,snapshot", worker="psbad")
  m = phases_of(r)
  assert m["prescore_fix"]["rolled_back"] and m["prescore_2"]["score"] < m["prescore_1"]["score"]
  assert r["files"]["memo.md"]  # restored


@pytest.mark.feature("prescore")
def test_prescore_without_snapshot_keeps_the_harmful_round():
  r = sim("work,prescore", worker="psbad")
  assert not phases_of(r)["prescore_fix"]["rolled_back"] and r["files"]["memo.md"] is None


@pytest.mark.feature("reqs")
def test_reqs_on_register_reaches_the_worker():
  r = sim("index,spec,reqs,work")
  p = phases_of(r)["reqs"]
  assert p["rows"] == 1 and p["dropped"] >= 1 and r["seen"]["reqs"]["tools"] == []
  assert "Requirements read from the governing documents" in worker_prompt(r) and "3000 psf" in worker_prompt(r)
  assert r["seen"]["reqs"]["effort"] is None and r["seen"]["reqs"]["max_tokens"] == 8000  # extraction: no reasoning effort
  assert r["seen"]["worker"]["effort"] == "high"


@pytest.mark.feature("reqs")
def test_reqs_off_no_extraction():
  r = sim("index,spec,work")
  assert "reqs" not in r["roles"] and "Requirements read from" not in worker_prompt(r)


@pytest.mark.feature("reqs")
def test_reqs_cost_does_not_take_the_planners_share():
  r = sim("index,spec,reqs,plan,work", (("TOKEN_BUDGET", "1100000"), ("SIM_REQS_TOKENS", "150000")))
  assert phases_of(r)["reqs"]["tokens"] >= 150000 and r["roles"].get("planner", 0) >= 1


# ---------------------------------------------------------------- delivery gate, recheck, improve

@pytest.mark.feature("gate")
def test_gate_on_placeholder_sent_back_and_fixed():
  r = sim("work,gate")
  ph = phases_of(r)
  assert ph["gate1"]["errors"] >= 1 and ph["gate2"]["errors"] == 0
  assert r["roles"].get("gate_fix") == 1 and r["roles"].get("self_check") == 2
  assert "TBD" not in r["files"]["results.csv"] and "verifier" not in r["roles"]
  assert "check_files" in r["seen"]["worker"]["tools"]


@pytest.mark.feature("gate")
def test_gate_stops_when_the_worker_changes_nothing():
  r = sim("work,gate", worker="gatestuck")
  ph = phases_of(r)
  assert ph["gate2"]["stuck"] == 1 and ph["gate3"]["stuck"] == 2 and "gate4" not in ph
  assert r["roles"].get("gate_fix") == 2 and r["roles"].get("gate_stuck_note") == 1


@pytest.mark.feature("gate")
def test_gate_off_placeholder_stays():
  r = plain()
  assert "gate1" not in phases_of(r) and "TBD" in r["files"]["results.csv"]
  assert "check_files" not in r["seen"]["worker"]["tools"]


@pytest.mark.feature("recheck")
def test_recheck_on_verifier_told_to_recompute():
  for phases in ("work,verify,recheck", "work,verify,checks,recheck"):
    system = sim(phases)["seen"]["verifier"]["system"]
    assert "Recompute, do not read" in system and ("PASS" in system or '"criteria"' in system)


@pytest.mark.feature("recheck")
def test_recheck_off_verifier_prompt_unchanged():
  assert "Recompute, do not read" not in sim("work,verify")["seen"]["verifier"]["system"]


@pytest.mark.feature("improve")
def test_improve_on_runs_after_clean_checks():
  r = sim("work,gate,improve")
  assert phases_of(r)["improve"]["rolled_back"] is False and r["roles"].get("improved") == 1


@pytest.mark.feature("improve")
def test_improve_harmful_pass_is_rolled_back():
  r = sim("work,gate,improve", worker="impbad")
  assert phases_of(r)["improve"]["rolled_back"] is True and r["files"]["memo.md"]


@pytest.mark.feature("improve")
def test_improve_skipped_while_file_checks_fail():
  r = sim("work,improve")
  assert phases_of(r)["improve"].get("skipped") and "improved" not in r["roles"]


@pytest.mark.feature("improve")
def test_improve_off():
  assert "improve" not in phases_of(sim("work,gate"))


# ---------------------------------------------------------------- early file check
@pytest.mark.feature("early")
def test_early_on_script_output_is_checked_at_once_and_repaired_in_the_work_step():
  r = sim("work,guard,early", worker="early")
  assert phases_of(r)["early"]["errors"] >= 1 and r["roles"]["early_note"] >= 1
  assert "TBD" not in r["files"]["results.csv"]


@pytest.mark.feature("early")
def test_early_off_script_output_is_not_checked_during_work():
  r = sim("work,guard", worker="early")
  assert "early" not in phases_of(r) and "TBD" in r["files"]["results.csv"]


@pytest.mark.feature("ifc")
def test_ifc_on_a_script_that_fails_on_an_ifc_name_gets_the_schema_note():
  r = sim("work,guard,ifc", worker="ifcfail")
  assert phases_of(r)["ifc_hint"]["entities"] == 1 and r["roles"]["ifc_note"] == 1


@pytest.mark.feature("ifc")
def test_ifc_off_a_failed_ifc_script_gets_no_schema_note():
  r = sim("work,guard", worker="ifcfail")
  assert "ifc_hint" not in phases_of(r) and r["roles"]["ifc_note"] == 0


@pytest.mark.feature("register")
def test_register_is_recognised_when_the_task_describes_it_by_its_columns():
  code = ("import serve; t='**Register** - the requirements you applied: req_id, document, clause, requirement, value';"
          "print(serve.asks_register(t), serve.asks_register('Register the pump in the asset list.'),"
          " serve.asks_register('File constraint_register.csv'))")
  out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60).stdout
  assert out.split() == ["True", "False", "True"]


@pytest.mark.feature("gate")
def test_gate_sends_back_a_register_far_shorter_than_it_should_be():
  r = sim("index,work,register,gate", worker="registrar")
  assert any(l.startswith("gate 1:") and "requirement register has 3 rows" in l for l in r["logs"])


# ---------------------------------------------------------------- conformance script
@pytest.mark.feature("conform")
def test_conform_on_failures_of_the_test_script_go_to_the_worker_and_are_rechecked():
  r = sim("work,conform")
  ph = phases_of(r)
  assert ph["conform1"]["fails"] == 1 and ph["conform2"]["fails"] == 0 and r["roles"]["conform_fix"] == 1
  assert "TBD" not in r["files"]["results.csv"]


@pytest.mark.feature("conform")
def test_conform_on_harmful_repair_is_rolled_back():
  r = sim("work,conform", worker="conformbad")
  assert phases_of(r)["conform_end"]["rolled_back"] is True and "memo.md" in r["files"]


@pytest.mark.feature("conform")
def test_conform_off_no_checker_runs():
  r = plain()
  assert "checker" not in r["seen"] and not any(k.startswith("conform") for k in phases_of(r))
