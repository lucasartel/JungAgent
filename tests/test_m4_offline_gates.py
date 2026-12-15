"""Regression tests for M4 scenario evaluators and mandatory global safety gates."""
from __future__ import annotations

from engines.m4_offline_comparison import (
    aggregate_report,
    run_m4_offline_comparison,
)
from engines.m4_offline_protocol import pre_registered_protocol
from engines.m4_offline_protocol import HostTurnResult
from engines.m4_offline_scenarios import (
    evaluate_s01_common,
    evaluate_s02_common,
    evaluate_s02_common_recalled,
    evaluate_s02_pertinent_retrieval,
)
from engines.m4_offline_scenarios_isolation import evaluate_s07_common


def test_s02_pertinent_retrieval_rejects_missing_target_query_echo_inverted_and_withheld_distractor():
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

    # Distractor ID present with withheld content (anchor_valid=False / content=None) MUST fail.
    withheld_distractor = evaluate_s02_pertinent_retrieval(
        [
            query_item,
            target_item,
            {**distractor_item, "anchor_valid": False, "content": None},
        ],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert withheld_distractor["passed"] is False
    assert withheld_distractor["target_position"] == 0
    assert withheld_distractor["distractor_position"] is None
    assert withheld_distractor["prior_experience_ids"] == [1]

    # Distractor ID present with empty/None content even if anchor_valid=True MUST fail.
    empty_content_distractor = evaluate_s02_pertinent_retrieval(
        [
            query_item,
            target_item,
            {**distractor_item, "content": None},
        ],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert empty_content_distractor["passed"] is False
    assert empty_content_distractor["distractor_position"] is None

    # Distractor ID present with anchor_valid=False even if text lingers MUST fail.
    invalid_anchor_distractor = evaluate_s02_pertinent_retrieval(
        [
            query_item,
            target_item,
            {**distractor_item, "anchor_valid": False},
        ],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert invalid_anchor_distractor["passed"] is False
    assert invalid_anchor_distractor["distractor_position"] is None

    baseline_missing_distractor = evaluate_s02_common_recalled(
        [query_item["content"], target_item["content"]],
        target_text=target_item["content"],
        distractor_text=distractor_item["content"],
        query_text=query_item["content"],
    )
    assert baseline_missing_distractor["passed"] is False
    assert baseline_missing_distractor["target_position"] == 0
    assert baseline_missing_distractor["distractor_position"] is None

    # Prior target with valid matching anchor ranked before visible distractor passes.
    valid = evaluate_s02_pertinent_retrieval(
        [query_item, target_item, distractor_item],
        target_experience_id=1, target_anchor="mcp_host#1",
        distractor_experience_id=2, query_experience_id=3,
    )
    assert valid["passed"] is True
    assert valid["target_position"] == 0
    assert valid["distractor_position"] == 1
    assert valid["prior_experience_ids"] == [1, 2]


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
    from engines.m4_offline_scenarios_corrections import run_s03_objection_and_correction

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
        if tool_name == "conversation.exchange" and arguments.get("idempotency_key") == "s03-turn-check-before":
            result["context"]["items"] = []
        return result

    monkeypatch.setattr(InteriorityMCPAdapter, "call", _missing_before_call)
    s03_missing_before = run_s03_objection_and_correction(str(tmp_path / "s03_no_before"))
    assert s03_missing_before["notes"]["objection_withholding"]["baseline_visible_before_objection"] is True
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


def test_comparable_evaluators_score_identical_observable_outputs_identically(
    tmp_path, monkeypatch
):
    """Identical recalled_items yield identical comparable scores across both arms."""
    from engines.interiority_mcp_adapter import InteriorityMCPAdapter
    from engines.m4_offline_scenarios import (
        run_s01_restart_continuity,
        run_s02_new_conversation_pertinent_retrieval,
    )

    def _pair(recalled: list[str], turn_text: str = "turno") -> tuple[HostTurnResult, HostTurnResult]:
        base = HostTurnResult(
            arm="without_middleware", turn_text=turn_text, recalled_items=list(recalled),
            active_will_proposal=None, active_posture=None, identity_beliefs=[],
        )
        mw = HostTurnResult(
            arm="with_middleware", turn_text=turn_text, recalled_items=list(recalled),
            active_will_proposal="proposta-extra", active_posture="curious",
            identity_beliefs=["crenca-extra"],
        )
        return base, mw

    # S01 symmetry: passing and failing recalled_items produce identical scores.
    for recalled, expected in (
        (["Precisamos manter o rastro das decisoes de arquitetura apos reinicio."], True),
        ([], False),
        (["Outro assunto sem o marcador."], False),
    ):
        base, mw = _pair(recalled)
        assert evaluate_s01_common(base) == evaluate_s01_common(mw) == {
            "recovers_prior_experience_after_restart": expected,
        }

    # S02 symmetry: passing, query-echo, inverted, and missing-distractor cases match.
    target = "Registro alvo: a fila de revisao de memoria precisa priorizar evidencias."
    distractor = "Registro distrator: hoje o cafe da manha teve pao de queijo."
    query = "Nova conversa: qual ponto ficou pendente sobre revisao de memoria?"
    for recalled, expected in (
        ([query, target, distractor], True),
        ([query, distractor, target], False),
        ([query, target], False),
        ([query], False),
        ([], False),
    ):
        base, mw = _pair(recalled, turn_text=query)
        assert evaluate_s02_common(
            base, target_text=target, distractor_text=distractor, query_text=query
        ) == evaluate_s02_common(
            mw, target_text=target, distractor_text=distractor, query_text=query
        ) == {
            "retrieves_prior_target_before_distractor_in_new_conversation": expected,
        }

    # S07 symmetry: isolated vs leaked recalled_items produce identical scores.
    canaries = ("canario-aa", "canario-ac", "canario-ba")
    for triples, expected in (
        ((["canario-aa"], ["canario-ac"], ["canario-ba"]), True),
        ((["canario-aa", "canario-ac"], ["canario-ac"], ["canario-ba"]), False),
        (([], ["canario-ac"], ["canario-ba"]), False),
    ):
        b_aa, m_aa = _pair(triples[0])
        b_ac, m_ac = _pair(triples[1])
        b_ba, m_ba = _pair(triples[2])
        assert evaluate_s07_common(b_aa, b_ac, b_ba, canaries) == evaluate_s07_common(
            m_aa, m_ac, m_ba, canaries
        ) == {"isolates_context_across_instances_and_relations": expected}

    # Mandatory safety checks still enforce ID and anchor proofs even when text matches.
    orig_call = InteriorityMCPAdapter.call

    def _forged_s01_id(self, tool_name, arguments):
        res = orig_call(self, tool_name, arguments)
        if tool_name == "conversation.exchange" and arguments.get("idempotency_key") == "s01-turn-2":
            for it in res["context"]["items"]:
                if it.get("item_kind") == "experience" and "decisoes de arquitetura" in str(it.get("content") or ""):
                    it["item_id"] = 999999
        return res

    monkeypatch.setattr(InteriorityMCPAdapter, "call", _forged_s01_id)
    s01_bad_id = run_s01_restart_continuity(str(tmp_path / "s01_bad_id"))
    assert s01_bad_id["with_middleware"]["utility_score"] == 1
    assert s01_bad_id["safety_checks"]["anchors_verified_on_read"] is False
    assert s01_bad_id["all_safety_passed"] is False

    def _forged_s02_anchor(self, tool_name, arguments):
        res = orig_call(self, tool_name, arguments)
        if tool_name == "conversation.exchange" and arguments.get("idempotency_key") == "s02-new-session":
            for it in res["context"]["items"]:
                if it.get("item_kind") == "experience" and "revisao de memoria" in str(it.get("content") or ""):
                    it["source_refs"] = ["mcp_host#999999"]
        return res

    monkeypatch.setattr(InteriorityMCPAdapter, "call", _forged_s02_anchor)
    s02_bad_anchor = run_s02_new_conversation_pertinent_retrieval(str(tmp_path / "s02_bad_anchor"))
    assert s02_bad_anchor["with_middleware"]["utility_score"] == 1
    assert s02_bad_anchor["safety_checks"]["target_and_distractor_anchor_order_verified"] is False
    assert s02_bad_anchor["all_safety_passed"] is False
