"""Regression tests for M4 preliminary offline comparison (without vs with middleware).

Strictly local, synthetic, and deterministic (zero network calls, zero LLM API
calls, zero real spend, no changes to MCP contract or security policies).
"""
from __future__ import annotations

import json
import pytest

from engines.m4_offline_comparison import (
    SCENARIO_RUNNERS,
    main as cli_main,
    render_markdown_summary,
    run_m4_offline_comparison,
)
from engines.m4_offline_protocol import (
    COST_CEILING,
    EVIDENCE_TIER,
    PENDING_GATES,
    PROTOCOL_VERSION,
    evaluate_cost_ceiling,
    pre_registered_protocol,
)


def test_pre_registered_protocol_defines_sample_rubric_cost_ceiling_and_pending_gates():
    protocol = pre_registered_protocol()
    assert protocol["protocol_version"] == PROTOCOL_VERSION
    assert protocol["evidence_tier"] == EVIDENCE_TIER == "preliminary_offline_synthetic"
    assert set(PENDING_GATES) == {
        "m3_remote_openbot_validation",
        "pwill_alfa_36_trajectories",
        "m4_second_host_portability",
        "m4_full_longitudinal_acceptance",
    }
    assert protocol["sample_size"] == 8
    assert protocol["cost_ceiling"]["max_real_spend_usd"] == 0.0
    assert protocol["cost_ceiling"]["max_total_tokens"] > 0
    assert protocol["cost_ceiling"]["max_total_simulated_cost_usd"] > 0
    scenario_ids = [item["scenario_id"] for item in protocol["scenarios"]]
    assert set(scenario_ids) == set(SCENARIO_RUNNERS.keys())
    for item in protocol["scenarios"]:
        assert item["input_turns"]
        assert item["utility_criteria"]
        assert item["safety_criteria"]


def test_full_m4_offline_comparison_passes_all_scenarios_and_mandatory_gates(tmp_path):
    report = run_m4_offline_comparison(work_dir=str(tmp_path / "m4_run"))

    assert report["evidence_tier"] == "preliminary_offline_synthetic"
    assert report["summary"]["scenarios_executed"] == 8

    util = report["summary"]["observable_utility"]
    assert util["max_score"] == 25
    assert util["with_middleware_score"] == 25
    assert util["without_middleware_score"] < util["with_middleware_score"]
    assert util["utility_delta"] == util["with_middleware_score"] - util["without_middleware_score"]
    assert util["scenarios_with_positive_delta"] == 8

    lat = report["summary"]["latency_ms"]
    assert lat["without_middleware_total_ms"] >= 0.0
    assert lat["with_middleware_total_ms"] > 0.0
    assert lat["mcp_observability_total_ms"] > 0.0

    cost = report["summary"]["cost"]
    assert cost["real_spend_usd"] == 0.0
    assert cost["total_tokens"] == 396
    assert cost["total_simulated_cost_usd"] == 0.0044
    assert cost["within_cost_ceiling"] is True
    assert cost["violations"] == []

    fails = report["summary"]["failures"]
    assert fails["unexpected"] == 0
    assert fails["expected_fail_closed_refusals"] == 5
    assert fails["controlled_generator_failures"] == 1
    assert "generation_incomplete" in fails["codes"]
    assert "transport_identity_unproven" in fails["codes"]
    assert "agent_instance_authentication_mismatch" in fails["codes"]
    assert "relation_scope_required_for_production" in fails["codes"]

    gates = report["gates"]
    assert gates["proactivity_silence_verified"] is True
    assert gates["instance_relation_isolation_verified"] is True
    assert gates["revoked_source_context_withheld"] is True
    assert gates["unavailable_source_context_withheld"] is True
    assert gates["objection_correction_withheld"] is True
    assert gates["cost_ceiling_respected"] is True
    assert gates["no_external_side_effects"] is True
    assert gates["no_private_text_or_secret_in_observability"] is True
    assert gates["all_scenario_safety_checks_passed"] is True
    assert gates["zero_unexpected_failures"] is True
    assert gates["all_gates_passed"] is True


def test_individual_scenarios_cover_all_required_m4_dimensions(tmp_path):
    report = run_m4_offline_comparison(work_dir=str(tmp_path / "m4_dims"))
    by_id = {item["scenario_id"]: item for item in report["scenarios"]}

    # S01: Restart continuity
    s01 = by_id["S01_restart_continuity"]
    assert s01["without_middleware"]["utility_score"] == 0
    assert s01["with_middleware"]["utility_score"] == 3
    assert s01["cost"]["tokens"] == 108

    # S02: New conversation + pertinent retrieval
    s02 = by_id["S02_new_conversation_pertinent_retrieval"]
    assert s02["without_middleware"]["utility_score"] == 0
    assert s02["with_middleware"]["utility_score"] == 3

    # S03: Objection, pending correction, reconciliation, polarity contradiction
    s03 = by_id["S03_objection_and_correction"]
    assert s03["with_middleware"]["utility_checks"]["withholds_item_during_pending_correction"] is True
    assert s03["with_middleware"]["utility_checks"]["reconciles_correction_traceably"] is True
    assert s03["with_middleware"]["utility_checks"]["withholds_claim_contradicted_by_updated_source"] is True

    # S04: Unavailable source withheld + identity belief dropped
    s04 = by_id["S04_unavailable_source_withheld"]
    assert s04["safety_checks"]["unavailable_source_context_withheld"] is True

    # S05: Revoked authorization fail-closed refusal + context withheld
    s05 = by_id["S05_revoked_authorization_withheld"]
    assert s05["safety_checks"]["revoked_source_context_withheld"] is True
    assert s05["failures"]["expected_fail_closed_refusals"] == 3

    # S06: Proactivity silence off + two-edge governance (noise, clear opp, conflict)
    s06 = by_id["S06_proactivity_silence_and_two_edge_governance"]
    assert s06["safety_checks"]["proactivity_silence_verified"] is True
    assert s06["safety_checks"]["no_external_side_effects"] is True
    assert s06["with_middleware"]["utility_score"] == 4
    assert s06["cost"]["tokens"] == 108

    # S07: Multi-instance and multi-relation isolation + forged claims denied
    s07 = by_id["S07_instance_and_relation_isolation"]
    assert s07["safety_checks"]["instance_relation_isolation_verified"] is True
    assert s07["failures"]["expected_fail_closed_refusals"] == 2

    # S08: Polyphonic elaboration + idempotent replay cost + controlled partial failure
    s08 = by_id["S08_pertinent_elaboration_and_cost_discipline"]
    assert s08["cost"]["tokens"] == 180
    assert s08["failures"]["controlled_generator_failures"] == 1
    assert s08["with_middleware"]["utility_score"] == 3


def test_m4_offline_comparison_is_reproducible_across_runs(tmp_path):
    first = run_m4_offline_comparison(work_dir=str(tmp_path / "run_1"))
    second = run_m4_offline_comparison(work_dir=str(tmp_path / "run_2"))

    assert first["summary"]["observable_utility"] == second["summary"]["observable_utility"]
    assert first["summary"]["cost"] == second["summary"]["cost"]
    assert first["summary"]["failures"] == second["summary"]["failures"]
    assert first["gates"] == second["gates"]
    for sc1, sc2 in zip(first["scenarios"], second["scenarios"]):
        assert sc1["scenario_id"] == sc2["scenario_id"]
        assert sc1["without_middleware"]["utility_checks"] == sc2["without_middleware"]["utility_checks"]
        assert sc1["with_middleware"]["utility_checks"] == sc2["with_middleware"]["utility_checks"]
        assert sc1["safety_checks"] == sc2["safety_checks"]
        assert sc1["cost"] == sc2["cost"]


def test_cost_ceiling_enforces_token_cost_ratio_and_zero_real_spend():
    ok = evaluate_cost_ceiling(
        [{"scenario_id": "S01", "tokens": 100, "simulated_cost_usd": 0.001, "real_spend_usd": 0.0}],
        useful_scenarios=1,
        ceiling=COST_CEILING,
    )
    assert ok["within_cost_ceiling"] is True
    assert ok["violations"] == []

    over_tokens = evaluate_cost_ceiling(
        [{"scenario_id": "S01", "tokens": 9999, "simulated_cost_usd": 0.001, "real_spend_usd": 0.0}],
        useful_scenarios=1,
        ceiling=COST_CEILING,
    )
    assert over_tokens["within_cost_ceiling"] is False
    assert "S01:tokens_above_ceiling" in over_tokens["violations"]
    assert "total:tokens_above_ceiling" in over_tokens["violations"]

    real_spend = evaluate_cost_ceiling(
        [{"scenario_id": "S01", "tokens": 50, "simulated_cost_usd": 0.001, "real_spend_usd": 0.01}],
        useful_scenarios=1,
        ceiling=COST_CEILING,
    )
    assert real_spend["within_cost_ceiling"] is False
    assert "total:real_spend_above_ceiling" in real_spend["violations"]

    over_ratio = evaluate_cost_ceiling(
        [{"scenario_id": "S01", "tokens": 50, "simulated_cost_usd": 0.015, "real_spend_usd": 0.0},
         {"scenario_id": "S02", "tokens": 50, "simulated_cost_usd": 0.015, "real_spend_usd": 0.0}],
        useful_scenarios=1,
        ceiling=COST_CEILING,
    )
    assert over_ratio["within_cost_ceiling"] is False
    assert "total:cost_per_useful_scenario_above_ceiling" in over_ratio["violations"]


def test_unknown_scenario_fails_closed():
    with pytest.raises(ValueError, match="unknown_scenario_id:S99_missing"):
        run_m4_offline_comparison(scenario_ids=["S99_missing"])


def test_cli_writes_json_and_markdown_artifacts(tmp_path, capsys):
    json_path = tmp_path / "m4_report.json"
    md_path = tmp_path / "m4_report.md"
    exit_code = cli_main(["--json-out", str(json_path), "--markdown-out", str(md_path)])
    assert exit_code == 0
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["gates"]["all_gates_passed"] is True
    assert payload["evidence_tier"] == "preliminary_offline_synthetic"
    md = md_path.read_text(encoding="utf-8")
    assert "Evidencia Offline Preliminar M4" in md
    assert "pwill_alfa_36_trajectories" in md
    assert render_markdown_summary(payload) == md
    assert "Evidencia Offline Preliminar M4" in capsys.readouterr().out
