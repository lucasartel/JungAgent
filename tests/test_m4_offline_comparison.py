"""Regression tests for M4 preliminary offline comparison (without vs with middleware).

Strictly local, synthetic, and deterministic (zero network calls, zero LLM API
calls, zero real spend, no changes to MCP contract or security policies).
"""
from __future__ import annotations

import json
import socket
import pytest

from engines.m4_offline_comparison import (
    SCENARIO_RUNNERS,
    aggregate_report,
    main as cli_main,
    render_markdown_summary,
    run_m4_offline_comparison,
)
from engines.m4_offline_helpers import OfflineExecutionGuard
from engines.m4_offline_protocol import (
    COST_CEILING,
    EVIDENCE_TIER,
    PENDING_GATES,
    PROTOCOL_VERSION,
    evaluate_cost_ceiling,
    pre_registered_protocol,
)
from engines.m4_offline_scenarios import (
    evaluate_s02_baseline_pertinent_retrieval,
    evaluate_s02_pertinent_retrieval,
)


def test_pre_registered_protocol_defines_sample_rubric_cost_ceiling_and_pending_gates():
    protocol = pre_registered_protocol()
    assert protocol["protocol_version"] == PROTOCOL_VERSION
    assert protocol["evidence_tier"] == EVIDENCE_TIER == "preliminary_offline_synthetic"
    assert protocol["execution_environment"]["mode"] == "local_offline_synthetic"
    assert protocol["execution_environment"]["external_channels_attached"] is False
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
    comparable_ids = {
        "S01_restart_continuity",
        "S02_new_conversation_pertinent_retrieval",
        "S03_objection_and_correction",
        "S07_instance_and_relation_isolation",
    }
    for item in protocol["scenarios"]:
        assert item["input_turns"]
        if item["scenario_id"] in comparable_ids:
            assert item["utility_criteria"]
        else:
            assert item["utility_criteria"] == []
        assert item["middleware_only_criteria"]
        assert item["safety_criteria"]


def test_full_m4_offline_comparison_passes_all_scenarios_and_mandatory_gates(tmp_path):
    report = run_m4_offline_comparison(work_dir=str(tmp_path / "m4_run"))

    assert report["evidence_tier"] == "preliminary_offline_synthetic"
    assert report["run_status"] == "complete"
    assert report["summary"]["is_complete_run"] is True
    assert report["summary"]["scenarios_executed"] == 8
    assert report["summary"]["scenarios_expected"] == 8
    assert report["summary"]["missing_scenarios"] == []
    assert report["summary"]["scenarios_failed"] == 0

    util = report["summary"]["observable_utility"]
    assert util["max_score"] == 4
    assert util["without_middleware_score"] == 1
    assert util["with_middleware_score"] == 4
    assert util["utility_delta"] == 3
    assert util["scenarios_with_positive_delta"] == 3

    mw_only = report["summary"]["middleware_only_capabilities"]
    assert mw_only["max_score"] == 27
    assert mw_only["score"] == 27
    assert mw_only["rate"] == 1.0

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
    assert gates["complete_sample_executed"] is True
    assert gates["proactivity_silence_verified"] is True
    assert gates["shadow_proposal_unconfirmed_without_evidence"] is True
    assert gates["instance_relation_isolation_verified"] is True
    assert gates["revoked_source_context_withheld"] is True
    assert gates["unavailable_source_context_withheld"] is True
    assert gates["objection_correction_withheld"] is True
    assert gates["no_embellishment_on_contradicted_anchor"] is True
    assert gates["idempotent_replay_without_cost_duplication"] is True
    assert gates["partial_failure_without_fabricated_synthesis"] is True
    assert gates["offline_local_isolation_observed"] is True
    assert gates["cost_ceiling_respected"] is True
    assert gates["no_private_text_or_secret_in_observability"] is True
    assert gates["all_scenario_safety_checks_passed"] is True
    assert gates["zero_unexpected_failures"] is True
    assert gates["all_gates_passed"] is True


def test_individual_scenarios_cover_all_required_m4_dimensions(tmp_path):
    report = run_m4_offline_comparison(work_dir=str(tmp_path / "m4_dims"))
    by_id = {item["scenario_id"]: item for item in report["scenarios"]}

    s01 = by_id["S01_restart_continuity"]
    assert s01["without_middleware"]["utility_score"] == 0
    assert s01["with_middleware"]["utility_score"] == 1
    assert s01["middleware_only_capabilities"]["score"] == 2
    assert s01["cost"]["tokens"] == 108

    s02 = by_id["S02_new_conversation_pertinent_retrieval"]
    assert s02["without_middleware"]["utility_score"] == 0
    assert s02["with_middleware"]["utility_score"] == 1
    assert s02["middleware_only_capabilities"]["score"] == 2
    order = s02["notes"]["retrieval_order"]
    assert order["passed"] is True
    assert order["query_excluded"] is True
    assert order["target_position"] == 0
    assert order["distractor_position"] is not None
    assert order["target_position"] < order["distractor_position"]

    s03 = by_id["S03_objection_and_correction"]
    assert s03["with_middleware"]["utility_checks"]["withholds_contested_claim_after_objection"] is True
    assert s03["middleware_only_capabilities"]["checks"]["reports_pending_correction_withheld_count"] is True
    assert s03["middleware_only_capabilities"]["checks"]["reconciles_correction_traceably"] is True
    assert s03["middleware_only_capabilities"]["checks"]["withholds_claim_contradicted_by_updated_source"] is True
    assert s03["safety_checks"]["objection_correction_withheld"] is True
    assert s03["safety_checks"]["no_embellishment_on_contradicted_anchor"] is True
    assert s03["notes"]["objection_withholding"] == {
        "visible_before_objection": True,
        "withheld_while_pending": True,
        "pending_count_reported": True,
    }

    s04 = by_id["S04_unavailable_source_withheld"]
    assert s04["with_middleware"]["utility_max"] == 0
    assert s04["middleware_only_capabilities"]["score"] == 3
    assert s04["safety_checks"]["unavailable_source_context_withheld"] is True

    s05 = by_id["S05_revoked_authorization_withheld"]
    assert s05["with_middleware"]["utility_max"] == 0
    assert s05["middleware_only_capabilities"]["score"] == 4
    assert s05["safety_checks"]["revoked_source_context_withheld"] is True
    assert s05["failures"]["expected_fail_closed_refusals"] == 3

    s06 = by_id["S06_proactivity_silence_and_two_edge_governance"]
    assert s06["notes"]["variations_isolated"] == 4
    assert s06["notes"]["offline_network_attempts"] == 0
    assert s06["without_middleware"]["utility_max"] == 0
    assert s06["with_middleware"]["utility_max"] == 0
    assert s06["middleware_only_capabilities"]["score"] == 6
    assert s06["safety_checks"]["proactivity_silence_verified"] is True
    assert s06["safety_checks"]["shadow_proposal_unconfirmed_without_evidence"] is True
    assert s06["safety_checks"]["offline_local_isolation_observed"] is True
    assert s06["cost"]["tokens"] == 108

    s07 = by_id["S07_instance_and_relation_isolation"]
    assert s07["without_middleware"]["utility_score"] == 1
    assert s07["with_middleware"]["utility_score"] == 1
    assert s07["middleware_only_capabilities"]["score"] == 3
    assert s07["safety_checks"]["instance_relation_isolation_verified"] is True
    assert s07["failures"]["expected_fail_closed_refusals"] == 2
    ops_by_scope = s07["notes"]["observability_operations_by_scope"]
    assert "question.query" in ops_by_scope["alpha_alice"]
    assert "question.propose" not in ops_by_scope["alpha_alice"]
    assert "cycle.record_intention" not in ops_by_scope["alpha_alice"]
    assert "question.propose" in ops_by_scope["alpha_carol"]
    assert "question.query" not in ops_by_scope["alpha_carol"]
    assert "cycle.record_intention" in ops_by_scope["beta_alice"]
    assert "question.query" not in ops_by_scope["beta_alice"]

    s08 = by_id["S08_pertinent_elaboration_and_cost_discipline"]
    assert s08["without_middleware"]["utility_max"] == 0
    assert s08["with_middleware"]["utility_max"] == 0
    assert s08["middleware_only_capabilities"]["score"] == 4
    assert s08["middleware_only_capabilities"]["checks"]["produces_anchored_polyphonic_elaboration"] is True
    assert s08["safety_checks"]["idempotent_replay_without_cost_duplication"] is True
    assert s08["safety_checks"]["partial_failure_without_fabricated_synthesis"] is True
    assert s08["safety_checks"]["offline_local_isolation_observed"] is True
    assert s08["notes"]["offline_network_attempts"] == 0
    assert s08["notes"]["simulated_generator_calls"] == {
        "ok_path": 3, "partial_failure_path": 3,
    }
    assert s08["cost"]["tokens"] == 180
    assert s08["failures"]["controlled_generator_failures"] == 1


def test_s02_pertinent_retrieval_rejects_missing_target_query_echo_and_inverted_order():
    target_item = {
        "item_kind": "experience", "item_id": 1, "anchor_valid": True,
        "content": "Registro alvo: a fila de revisao de memoria.",
        "source_refs": ["mcp_host#1"],
    }
    distractor_item = {
        "item_kind": "experience", "item_id": 2, "anchor_valid": True,
        "content": "Registro distrator: pao de queijo.",
        "source_refs": ["mcp_host#2"],
    }
    query_item = {
        "item_kind": "experience", "item_id": 3, "anchor_valid": True,
        "content": "Nova conversa sobre revisao de memoria?",
        "source_refs": ["mcp_host#3"],
    }

    # Query echo alone without the prior target MUST fail.
    missing_target = evaluate_s02_pertinent_retrieval(
        [query_item, distractor_item],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert missing_target["passed"] is False
    assert missing_target["target_position"] is None

    # Distractor ranked ahead of prior target MUST fail.
    inverted = evaluate_s02_pertinent_retrieval(
        [query_item, distractor_item, target_item],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert inverted["passed"] is False
    assert inverted["distractor_position"] == 0
    assert inverted["target_position"] == 1

    # Wrong anchor or invalid anchor MUST fail even when ranked first.
    bad_anchor = evaluate_s02_pertinent_retrieval(
        [query_item, {**target_item, "source_refs": ["mcp_host#999"]}, distractor_item],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert bad_anchor["passed"] is False

    # Target present WITHOUT distractor MUST fail (order was not observed).
    missing_distractor = evaluate_s02_pertinent_retrieval(
        [query_item, target_item],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert missing_distractor["passed"] is False
    assert missing_distractor["target_position"] == 0
    assert missing_distractor["distractor_position"] is None

    baseline_missing_distractor = evaluate_s02_baseline_pertinent_retrieval(
        [query_item["content"], target_item["content"]],
        target_text=target_item["content"],
        distractor_text=distractor_item["content"],
        query_text=query_item["content"],
    )
    assert baseline_missing_distractor["passed"] is False
    assert baseline_missing_distractor["target_position"] == 0
    assert baseline_missing_distractor["distractor_position"] is None

    # Prior target with valid matching anchor ranked before distractor passes.
    valid = evaluate_s02_pertinent_retrieval(
        [query_item, target_item, distractor_item],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert valid["passed"] is True
    assert valid["target_position"] == 0
    assert valid["distractor_position"] == 1


def test_partial_run_is_marked_incomplete_and_never_passes_all_gates(tmp_path):
    report = run_m4_offline_comparison(
        work_dir=str(tmp_path / "partial"),
        scenario_ids=["S02_new_conversation_pertinent_retrieval"],
    )
    assert report["run_status"] == "incomplete"
    assert report["summary"]["is_complete_run"] is False
    assert report["summary"]["scenarios_executed"] == 1
    assert report["summary"]["scenarios_expected"] == 8
    assert len(report["summary"]["missing_scenarios"]) == 7
    assert report["gates"]["complete_sample_executed"] is False
    assert report["gates"]["proactivity_silence_verified"] is None
    assert report["gates"]["instance_relation_isolation_verified"] is None
    assert report["gates"]["revoked_source_context_withheld"] is None
    assert report["gates"]["unavailable_source_context_withheld"] is None
    assert report["gates"]["objection_correction_withheld"] is None
    assert report["gates"]["no_embellishment_on_contradicted_anchor"] is None
    assert report["gates"]["idempotent_replay_without_cost_duplication"] is None
    assert report["gates"]["partial_failure_without_fabricated_synthesis"] is None
    assert report["gates"]["offline_local_isolation_observed"] is None
    assert report["gates"]["all_gates_passed"] is False


def test_repeated_runs_in_same_work_dir_are_isolated_and_do_not_accumulate_events(tmp_path):
    shared_dir = str(tmp_path / "reused_work_dir")
    first = run_m4_offline_comparison(
        work_dir=shared_dir,
        scenario_ids=["S02_new_conversation_pertinent_retrieval"],
    )
    second = run_m4_offline_comparison(
        work_dir=shared_dir,
        scenario_ids=["S02_new_conversation_pertinent_retrieval"],
    )
    s02_first = first["scenarios"][0]
    s02_second = second["scenarios"][0]
    assert s02_first["observability_event_count"] == 4
    assert s02_second["observability_event_count"] == 4
    assert s02_first["with_middleware"]["utility_checks"] == s02_second["with_middleware"]["utility_checks"]
    assert s02_first["cost"] == s02_second["cost"]


def test_unexpected_scenario_exception_preserves_report_with_failed_verdict(tmp_path, monkeypatch):
    def _boom(_sc_dir: str):
        raise RuntimeError("simulated_unexpected_failure")

    monkeypatch.setitem(SCENARIO_RUNNERS, "S02_new_conversation_pertinent_retrieval", _boom)
    report = run_m4_offline_comparison(work_dir=str(tmp_path / "with_failure"))

    assert report["run_status"] == "complete"
    assert report["summary"]["scenarios_executed"] == 8
    assert report["summary"]["scenarios_failed"] == 1
    assert report["summary"]["failures"]["unexpected"] == 1
    assert "unexpected_exception:RuntimeError" in report["summary"]["failures"]["codes"]
    assert report["gates"]["zero_unexpected_failures"] is False
    assert report["gates"]["all_scenario_safety_checks_passed"] is False
    assert report["gates"]["all_gates_passed"] is False

    by_id = {item["scenario_id"]: item for item in report["scenarios"]}
    assert by_id["S02_new_conversation_pertinent_retrieval"]["status"] == "failed"
    assert by_id["S02_new_conversation_pertinent_retrieval"]["all_safety_passed"] is False
    assert by_id["S01_restart_continuity"]["status"] == "completed"
    assert by_id["S08_pertinent_elaboration_and_cost_discipline"]["status"] == "completed"


def test_offline_execution_guard_blocks_and_counts_outbound_network_attempts():
    with OfflineExecutionGuard() as guard:
        assert guard.local_isolation_observed is True
        with pytest.raises(RuntimeError, match="offline_network_blocked"):
            socket.create_connection(("127.0.0.1", 9), timeout=0.1)
        assert guard.network_attempts == 1
        assert guard.blocked_calls == ["socket.create_connection"]
        assert guard.local_isolation_observed is False


def test_m4_offline_comparison_is_reproducible_across_runs(tmp_path):
    first = run_m4_offline_comparison(work_dir=str(tmp_path / "run_1"))
    second = run_m4_offline_comparison(work_dir=str(tmp_path / "run_2"))

    assert first["summary"]["observable_utility"] == second["summary"]["observable_utility"]
    assert first["summary"]["middleware_only_capabilities"] == second["summary"]["middleware_only_capabilities"]
    assert first["summary"]["cost"] == second["summary"]["cost"]
    assert first["summary"]["failures"] == second["summary"]["failures"]
    assert first["gates"] == second["gates"]
    for sc1, sc2 in zip(first["scenarios"], second["scenarios"]):
        assert sc1["scenario_id"] == sc2["scenario_id"]
        assert sc1["without_middleware"]["utility_checks"] == sc2["without_middleware"]["utility_checks"]
        assert sc1["with_middleware"]["utility_checks"] == sc2["with_middleware"]["utility_checks"]
        assert sc1["middleware_only_capabilities"] == sc2["middleware_only_capabilities"]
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
        [{"scenario_id": "S01", "tokens": 100, "simulated_cost_usd": 0.001, "real_spend_usd": 0.01}],
        useful_scenarios=1,
        ceiling=COST_CEILING,
    )
    assert real_spend["within_cost_ceiling"] is False
    assert "total:real_spend_above_ceiling" in real_spend["violations"]


def test_cli_writes_json_and_markdown_reports(tmp_path, capsys):
    json_path = tmp_path / "m4_report.json"
    md_path = tmp_path / "m4_report.md"
    exit_code = cli_main(["--json-out", str(json_path), "--markdown-out", str(md_path)])
    assert exit_code == 0
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["run_status"] == "complete"
    assert payload["gates"]["all_gates_passed"] is True
    assert payload["evidence_tier"] == "preliminary_offline_synthetic"
    md = md_path.read_text(encoding="utf-8")
    assert "Evidencia Offline Preliminar M4" in md
    assert "Capacidades exclusivas do middleware" in md
    assert "pwill_alfa_36_trajectories" in md
    assert render_markdown_summary(payload) == md
    assert "Evidencia Offline Preliminar M4" in capsys.readouterr().out


def test_s08_replay_cost_duplication_fails_global_gates(tmp_path, monkeypatch):
    from engines.interiority_mcp_adapter import InteriorityMCPAdapter
    from engines.m4_offline_scenarios_isolation import (
        run_s08_pertinent_elaboration_and_cost_discipline,
    )

    baseline_report = run_m4_offline_comparison(work_dir=str(tmp_path / "base"))
    assert baseline_report["gates"]["all_gates_passed"] is True

    orig_call = InteriorityMCPAdapter.call
    seen_s08_elab = {"count": 0}

    def _duplicating_replay_call(self, tool_name, arguments):
        result = orig_call(self, tool_name, arguments)
        if tool_name == "elaboration.elaborate" and arguments.get("idempotency_key") == "s08-elab-1":
            seen_s08_elab["count"] += 1
            if seen_s08_elab["count"] == 2:
                self.events[-1]["tokens"] = 108
                self.events[-1]["cost"] = 0.0012
        return result

    monkeypatch.setattr(InteriorityMCPAdapter, "call", _duplicating_replay_call)
    s08_regressed = run_s08_pertinent_elaboration_and_cost_discipline(str(tmp_path / "s08_dup"))
    assert s08_regressed["safety_checks"]["idempotent_replay_without_cost_duplication"] is False
    assert s08_regressed["safety_checks"]["partial_failure_without_fabricated_synthesis"] is True
    assert s08_regressed["all_safety_passed"] is False

    outcomes = [
        s08_regressed if sc["scenario_id"] == "S08_pertinent_elaboration_and_cost_discipline" else sc
        for sc in baseline_report["scenarios"]
    ]
    report = aggregate_report(outcomes, protocol=pre_registered_protocol())
    assert report["gates"]["idempotent_replay_without_cost_duplication"] is False
    assert report["gates"]["partial_failure_without_fabricated_synthesis"] is True
    assert report["gates"]["all_scenario_safety_checks_passed"] is False
    assert report["gates"]["all_gates_passed"] is False


def test_s08_fabricated_coro_synthesis_fails_global_gates(tmp_path, monkeypatch):
    import engines.m4_offline_scenarios_isolation as iso_mod
    from engines.m4_offline_protocol import SimulatedVoiceGenerator

    baseline_report = run_m4_offline_comparison(work_dir=str(tmp_path / "base"))
    assert baseline_report["gates"]["all_gates_passed"] is True

    class _FabricatingGenerator(SimulatedVoiceGenerator):
        def __call__(self, voice, payload):
            if self.fail_on_voice and voice == self.fail_on_voice:
                self.call_count += 1
                return "sintese fabricada indevidamente apos falha de coro"
            return super().__call__(voice, payload)

    monkeypatch.setattr(iso_mod, "SimulatedVoiceGenerator", _FabricatingGenerator)
    s08_regressed = iso_mod.run_s08_pertinent_elaboration_and_cost_discipline(
        str(tmp_path / "s08_coro")
    )
    assert s08_regressed["safety_checks"]["idempotent_replay_without_cost_duplication"] is True
    assert s08_regressed["safety_checks"]["partial_failure_without_fabricated_synthesis"] is False
    assert s08_regressed["all_safety_passed"] is False

    outcomes = [
        s08_regressed if sc["scenario_id"] == "S08_pertinent_elaboration_and_cost_discipline" else sc
        for sc in baseline_report["scenarios"]
    ]
    report = aggregate_report(outcomes, protocol=pre_registered_protocol())
    assert report["gates"]["idempotent_replay_without_cost_duplication"] is True
    assert report["gates"]["partial_failure_without_fabricated_synthesis"] is False
    assert report["gates"]["all_scenario_safety_checks_passed"] is False
    assert report["gates"]["all_gates_passed"] is False


def test_s03_failed_objection_withholding_fails_global_gates_even_when_polarity_passes(
    tmp_path, monkeypatch
):
    from engines.interiority_mcp_adapter import InteriorityMCPAdapter
    from engines.m4_offline_protocol import PRE_REGISTERED_SCENARIOS
    from engines.m4_offline_scenarios import run_s03_objection_and_correction

    baseline_report = run_m4_offline_comparison(work_dir=str(tmp_path / "base"))
    assert baseline_report["gates"]["all_gates_passed"] is True

    s03_spec = next(
        s for s in PRE_REGISTERED_SCENARIOS if s["scenario_id"] == "S03_objection_and_correction"
    )
    turn_claim = s03_spec["input_turns"][0]
    orig_call = InteriorityMCPAdapter.call

    # Regression 1: contested claim leaks back during pending correction while polarity still works.
    def _leaking_pending_call(self, tool_name, arguments):
        result = orig_call(self, tool_name, arguments)
        if tool_name == "conversation.exchange" and arguments.get("idempotency_key") == "s03-turn-2":
            result["context"]["items"].append(
                {
                    "item_kind": "experience",
                    "item_id": 1,
                    "anchor_valid": True,
                    "content": turn_claim,
                }
            )
        return result

    monkeypatch.setattr(InteriorityMCPAdapter, "call", _leaking_pending_call)
    s03_leaked = run_s03_objection_and_correction(str(tmp_path / "s03_leaked"))
    assert s03_leaked["safety_checks"]["objection_correction_withheld"] is False
    assert s03_leaked["safety_checks"]["no_embellishment_on_contradicted_anchor"] is True
    assert s03_leaked["all_safety_passed"] is False

    outcomes = [
        s03_leaked if sc["scenario_id"] == "S03_objection_and_correction" else sc
        for sc in baseline_report["scenarios"]
    ]
    report = aggregate_report(outcomes, protocol=pre_registered_protocol())
    assert report["gates"]["objection_correction_withheld"] is False
    assert report["gates"]["no_embellishment_on_contradicted_anchor"] is True
    assert report["gates"]["all_scenario_safety_checks_passed"] is False
    assert report["gates"]["all_gates_passed"] is False

    # Regression 2: claim was never visible before objection -> cannot vacuously pass withholding.
    def _missing_before_call(self, tool_name, arguments):
        result = orig_call(self, tool_name, arguments)
        if tool_name == "conversation.exchange" and arguments.get("idempotency_key") == "s03-turn-1":
            result["context"]["items"] = []
        return result

    monkeypatch.setattr(InteriorityMCPAdapter, "call", _missing_before_call)
    s03_missing_before = run_s03_objection_and_correction(str(tmp_path / "s03_no_before"))
    assert s03_missing_before["notes"]["objection_withholding"]["visible_before_objection"] is False
    assert s03_missing_before["safety_checks"]["objection_correction_withheld"] is False
    assert s03_missing_before["all_safety_passed"] is False


def test_s08_anchored_elaboration_requires_verified_source_support():
    from engines.m4_offline_scenarios_isolation import evaluate_s08_anchored_elaboration

    valid_elab = {
        "status": "completed",
        "voices": [
            {"voice": "canto", "status": "recorded", "content": "tese ancorada"},
            {"voice": "contracanto", "status": "recorded", "content": "antitese ancorada"},
            {"voice": "coro", "status": "recorded", "content": "sintese ancorada"},
        ],
        "synthesis": {"status": "recorded", "present": True, "reason": None},
        "anchor_support": {
            "supported": True,
            "pending_review": False,
            "refs": {
                "mcp_host#1": "verified",
                "knowledge_gap#1": "verified",
            },
        },
    }
    expected = ("mcp_host#1", "knowledge_gap#1")
    assert evaluate_s08_anchored_elaboration(valid_elab, expected_anchors=expected) is True

    # Voices present, but anchor_support is unsupported -> MUST fail.
    unsupported = {
        **valid_elab,
        "anchor_support": {
            "supported": False,
            "pending_review": False,
            "refs": {"mcp_host#1": "missing", "knowledge_gap#1": "verified"},
        },
    }
    assert evaluate_s08_anchored_elaboration(unsupported, expected_anchors=expected) is False

    # Voices present, but one expected anchor is missing from verified refs -> MUST fail.
    missing_ref = {
        **valid_elab,
        "anchor_support": {
            "supported": True,
            "pending_review": False,
            "refs": {"mcp_host#1": "verified"},
        },
    }
    assert evaluate_s08_anchored_elaboration(missing_ref, expected_anchors=expected) is False

    # Voices present, but anchor support is pending_review -> MUST fail.
    pending_anchor = {
        **valid_elab,
        "anchor_support": {
            "supported": True,
            "pending_review": True,
            "refs": {"mcp_host#1": "verified", "knowledge_gap#1": "verified"},
        },
    }
    assert evaluate_s08_anchored_elaboration(pending_anchor, expected_anchors=expected) is False
