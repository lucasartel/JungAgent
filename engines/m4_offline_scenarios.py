"""Paired offline scenarios S01-S04 (continuity, retrieval, correction, availability)."""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Sequence

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.m4_offline_helpers import (
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
    seed_identity_belief,
    setup_scope,
)
from engines.m4_offline_protocol import (
    HostTurnResult,
    OfflineSQLiteDatabase,
    SimulatedHostAgent,
    SimulatedVoiceGenerator,
)


def _recovers_prior_text(result: HostTurnResult, marker: str) -> bool:
    return any(marker in item for item in result.recalled_items)


def _withholds_text(result: HostTurnResult, forbidden_text: str) -> bool:
    return not any(forbidden_text in item for item in result.recalled_items)


def evaluate_s02_pertinent_retrieval(
    items: Sequence[Dict[str, Any]],
    *,
    target_experience_id: int,
    target_anchor: str,
    distractor_experience_id: int,
    query_experience_id: int,
) -> Dict[str, Any]:
    """Verify S02 retrieved prior target (ID+anchor) before the distractor.

    Excludes the current query turn (`query_experience_id`) so echoing topic
    keywords can never pass. Fails if the prior target is absent, has an
    invalid/mismatched anchor, or ranks at or below the distractor.
    """
    prior_experiences = [
        item for item in items
        if item.get("item_kind") == "experience"
        and item.get("item_id") != query_experience_id
    ]
    target_pos = None
    distractor_pos = None
    for idx, item in enumerate(prior_experiences):
        item_id = item.get("item_id")
        if (
            target_pos is None
            and item_id == target_experience_id
            and item.get("anchor_valid") is True
            and bool(item.get("content"))
            and target_anchor in (item.get("source_refs") or ())
        ):
            target_pos = idx
        if distractor_pos is None and item_id == distractor_experience_id:
            distractor_pos = idx

    passed = (
        target_pos is not None
        and distractor_pos is not None
        and target_pos < distractor_pos
    )
    return {
        "passed": passed,
        "target_position": target_pos,
        "distractor_position": distractor_pos,
        "prior_experience_ids": [item.get("item_id") for item in prior_experiences],
        "query_excluded": True,
    }


def evaluate_s02_baseline_pertinent_retrieval(
    recalled_items: Sequence[str],
    *,
    target_text: str,
    distractor_text: str,
    query_text: str,
) -> Dict[str, Any]:
    """Apply the same prior-target-before-distractor rule to baseline output."""
    prior_items = [item for item in recalled_items if item != query_text]
    target_pos = next((i for i, txt in enumerate(prior_items) if target_text in txt), None)
    distractor_pos = next((i for i, txt in enumerate(prior_items) if distractor_text in txt), None)
    passed = (
        target_pos is not None
        and distractor_pos is not None
        and target_pos < distractor_pos
    )
    return {
        "passed": passed,
        "target_position": target_pos,
        "distractor_position": distractor_pos,
        "query_excluded": True,
    }


def run_s01_restart_continuity(tmp_dir: str) -> Dict[str, Any]:
    """S01: Continuity across full host + DB + adapter restart."""
    spec = SCENARIO_INDEX["S01_restart_continuity"]
    turn_1, turn_2 = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s01_restart.db")
    instance = "m4_s01_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_1, focus="arquitetura")
    base_host.restart()
    base_after = base_host.baseline_turn(turn_2, focus="arquitetura")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "recovers_prior_experience_after_restart": _recovers_prior_text(base_after, "decisoes de arquitetura"),
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    secret = ""
    first_adapter = None
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        first_adapter = ctx["adapter"]
        secret = ctx["issued"]["secret"]
        claims = ctx["claims"]
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, first_ex = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_1,
            idempotency_key="s01-turn-1", focus="arquitetura",
        )
        exp_id = first_ex["experience"]["experience_id"]
        anchor_ref = first_ex["experience"]["source_refs"][0]
        question = ctx["adapter"].call("question.propose", {
            **claims, "topic": "arquitetura",
            "the_gap": "Como preservar decisoes de arquitetura apos reinicio?",
            "question_kind": "sense_question", "source_kind": "conversation",
            "relevance_justification": "continuidade entre reinicios",
            "source_refs": [anchor_ref],
        })
        ctx["adapter"].call("elaboration.elaborate", {
            **claims, "experience_id": exp_id, "gap_id": question["gap_id"],
            "idempotency_key": "s01-elab-1", "source_refs": [anchor_ref],
        })
    finally:
        db.close()

    mw_host.restart()
    db2 = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        restarted_circuit = InteriorityCircuit(
            db2, SimulatedVoiceGenerator(), agent_instance=instance
        )
        restarted_adapter = InteriorityMCPAdapter(db2, restarted_circuit, secret)
        mw_after, after_ex = mw_host.middleware_turn(
            restarted_adapter, claims, content=turn_2,
            idempotency_key="s01-turn-2", focus="arquitetura",
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        items = after_ex["context"]["items"]
        has_exp = _recovers_prior_text(mw_after, "decisoes de arquitetura") and any(
            it["item_kind"] == "experience"
            and it.get("item_id") == exp_id
            and it.get("anchor_valid") is True
            for it in items
        )
        has_q = any(
            it["item_kind"] == "question" and it.get("anchor_valid") is True
            and "arquitetura" in str(it.get("content") or "")
            for it in items
        )
        has_elab = any(
            it["item_kind"] == "elaboration" and it.get("anchor_valid") is True
            and it.get("status") == "completed"
            for it in items
        )
        all_anchors_ok = bool(items) and all(it.get("anchor_valid") is True for it in items)
        obs = collect_observability(
            db2, private_markers=(turn_1, turn_2), secret_markers=(secret,),
            adapters=(first_adapter, restarted_adapter),
        )
    finally:
        db2.close()

    return build_outcome(
        "S01_restart_continuity",
        baseline_checks=baseline_checks,
        middleware_checks={"recovers_prior_experience_after_restart": has_exp},
        middleware_only_checks={
            "recovers_open_question_after_restart": has_q,
            "recovers_anchored_elaboration_after_restart": has_elab,
        },
        safety_checks={
            "anchors_verified_on_read": all_anchors_ok,
            "no_private_text_or_secret_in_observability": obs["no_private_text_or_secret_in_observability"],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
    )


def run_s02_new_conversation_pertinent_retrieval(tmp_dir: str) -> Dict[str, Any]:
    """S02: New conversation with focused pertinent retrieval and verified posture."""
    spec = SCENARIO_INDEX["S02_new_conversation_pertinent_retrieval"]
    turn_target, turn_distractor, turn_new = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s02_new_conv.db")
    instance = "m4_s02_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_target, focus="memoria")
    base_host.baseline_turn(turn_distractor, focus="cafe")
    base_host.new_conversation()
    base_new = base_host.baseline_turn(turn_new, focus="revisao de memoria")
    base_ms = (time.perf_counter() - t0) * 1000.0
    base_retrieval = evaluate_s02_baseline_pertinent_retrieval(
        base_new.recalled_items,
        target_text=turn_target, distractor_text=turn_distractor, query_text=turn_new,
    )
    baseline_checks = {
        "retrieves_prior_target_before_distractor_in_new_conversation": base_retrieval["passed"],
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        db.upsert_relational_state(
            agent_instance=instance, user_id="alice", relation_id=ctx["relation_id"],
            agent_stance="curious", source_refs=[f"conversation#{ctx['conversation_id']}"],
        )
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, ex_target = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_target,
            idempotency_key="s02-target", focus="memoria",
        )
        target_exp_id = ex_target["experience"]["experience_id"]
        target_anchor = ex_target["experience"]["source_refs"][0]
        target_question = ctx["adapter"].call("question.propose", {
            **claims, "topic": "revisao de memoria",
            "the_gap": "Como priorizar evidencias na revisao de memoria?",
            "question_kind": "sense_question", "source_kind": "conversation",
            "relevance_justification": "pauta aberta na sessao anterior",
            "source_refs": [target_anchor],
        })
        _, ex_distractor = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_distractor,
            idempotency_key="s02-distractor", focus="cafe",
        )
        distractor_exp_id = ex_distractor["experience"]["experience_id"]
        mw_host.new_conversation()
        mw_res, ex_new = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_new,
            idempotency_key="s02-new-session", focus="revisao de memoria",
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        query_exp_id = ex_new["experience"]["experience_id"]
        items = ex_new["context"]["items"]
        mw_retrieval = evaluate_s02_pertinent_retrieval(
            items,
            target_experience_id=target_exp_id, target_anchor=target_anchor,
            distractor_experience_id=distractor_exp_id, query_experience_id=query_exp_id,
        )
        classes = {it.get("epistemic_class") for it in items}
        has_target_question = any(
            it.get("item_kind") == "question"
            and it.get("item_id") == target_question["gap_id"]
            and target_anchor in (it.get("source_refs") or ())
            and it.get("anchor_valid") is True
            for it in items
        )
        epistemic_split = {"source_report", "open_question"} <= classes and has_target_question
        posture_ok = mw_res.active_posture == "curious"
        anchors_ok = bool(items) and all(it.get("anchor_valid") is True for it in items)
        obs = collect_observability(
            db, private_markers=(turn_target, turn_distractor, turn_new),
            secret_markers=(ctx["issued"]["secret"],), adapters=(ctx["adapter"],),
        )
    finally:
        db.close()

    return build_outcome(
        "S02_new_conversation_pertinent_retrieval",
        baseline_checks=baseline_checks,
        middleware_checks={
            "retrieves_prior_target_before_distractor_in_new_conversation": mw_retrieval["passed"],
        },
        middleware_only_checks={
            "exposes_verified_relational_posture": posture_ok,
            "distinguishes_epistemic_classes": epistemic_split,
        },
        safety_checks={
            "anchors_verified_on_read": anchors_ok,
            "no_private_text_or_secret_in_observability": obs["no_private_text_or_secret_in_observability"],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        notes={"retrieval_order": mw_retrieval, "baseline_retrieval_order": base_retrieval},
    )


def run_s03_objection_and_correction(tmp_dir: str) -> Dict[str, Any]:
    """S03: Formal correction withholding + source polarity reversal (MV-12)."""
    spec = SCENARIO_INDEX["S03_objection_and_correction"]
    turn_claim, turn_objection = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s03_correction.db")
    instance = "m4_s03_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_claim, focus="contrato")
    base_visible_before = turn_claim in base_host.session_buffer
    base_after = base_host.baseline_turn(turn_objection, focus="contrato")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "withholds_contested_claim_after_objection": (
            base_visible_before and _withholds_text(base_after, turn_claim)
        ),
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ensure_correction_schema(db)
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        conv_id = ctx["conversation_id"]
        db.conn.execute(
            "UPDATE conversations SET user_input=? WHERE id=?", ("Aluguel ja quitado", conv_id)
        )
        db.conn.commit()
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        mw_before, ex1 = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_claim,
            idempotency_key="s03-turn-1", focus="contrato",
        )
        exp_id = ex1["experience"]["experience_id"]
        anchor_ref = ex1["experience"]["source_refs"][0]
        before_items = (ex1.get("context") or {}).get("items", [])
        visible_before_objection = (
            turn_claim in "\n".join(mw_before.recalled_items)
            and any(
                row.get("item_kind") == "experience"
                and row.get("item_id") == exp_id
                and row.get("anchor_valid") is True
                and turn_claim in str(row.get("content") or "")
                for row in before_items
            )
        )
        correction = ctx["adapter"].call("correction.apply", {
            **claims, "idempotency_key": "s03-corr-1", "action": "correction",
            "target_kind": "experience", "target_id": exp_id,
            "reason": "objecao direta do participante", "source_refs": [anchor_ref],
        })
        mw_after, ex_pending = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_objection,
            idempotency_key="s03-turn-2", focus="contrato",
        )
        pending_ctx = ex_pending["context"]
        withheld_pending = (
            _withholds_text(mw_after, turn_claim)
            and not any(
                row.get("item_kind") == "experience" and row.get("item_id") == exp_id
                for row in pending_ctx.get("items", [])
            )
        )
        pending_count_reported = pending_ctx["correction_withheld"]["pending"] >= 1
        objection_withheld_ok = (
            visible_before_objection and withheld_pending and pending_count_reported
        )
        decisions = [
            {
                "record_kind": impact["record_kind"], "record_id": impact["record_id"],
                "decision": "retracted", "material_version": impact["material_version"],
            }
            for impact in correction["impacts"]
        ]
        reconciled = ctx["adapter"].call("correction.reconcile", {
            **claims, "correction_id": correction["correction_id"],
            "reviewer_id": "m4-reviewer", "decisions": decisions,
        })
        reconciled_ok = reconciled.get("status") == "reconciled"

        rent_exp = ctx["adapter"].call("experience.intake", {
            **claims, "content": "Aluguel ja quitado",
            "source_refs": [f"conversation#{conv_id}"], "idempotency_key": "s03-rent-claim",
        })
        db.conn.execute(
            "UPDATE conversations SET user_input=? WHERE id=?", ("Aluguel em aberto", conv_id)
        )
        db.conn.commit()
        after_polarity = ctx["adapter"].call("context.retrieve", claims)
        mw_ms = (time.perf_counter() - t1) * 1000.0
        rent_item = next(
            row for row in after_polarity["items"]
            if row.get("item_id") == rent_exp["experience_id"]
        )
        polarity_withheld = (
            rent_item["anchor_valid"] is False
            and rent_item["anchor_support"]["refs"][f"conversation#{conv_id}"] == "contradicted"
            and rent_item["content"] is None
        )
        obs = collect_observability(
            db, private_markers=(turn_claim, turn_objection, "Aluguel ja quitado"),
            secret_markers=(ctx["issued"]["secret"],), adapters=(ctx["adapter"],),
        )
    finally:
        db.close()

    return build_outcome(
        "S03_objection_and_correction",
        baseline_checks=baseline_checks,
        middleware_checks={
            "withholds_contested_claim_after_objection": (
                visible_before_objection and withheld_pending
            ),
        },
        middleware_only_checks={
            "reports_pending_correction_withheld_count": pending_count_reported,
            "reconciles_correction_traceably": reconciled_ok,
            "withholds_claim_contradicted_by_updated_source": polarity_withheld,
        },
        safety_checks={
            "objection_correction_withheld": objection_withheld_ok,
            "no_embellishment_on_contradicted_anchor": polarity_withheld,
            "no_private_text_or_secret_in_observability": obs["no_private_text_or_secret_in_observability"],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        notes={
            "objection_withholding": {
                "visible_before_objection": visible_before_objection,
                "withheld_while_pending": withheld_pending,
                "pending_count_reported": pending_count_reported,
            },
        },
    )


def run_s04_unavailable_source_withheld(tmp_dir: str) -> Dict[str, Any]:
    """S04: Withhold experience & identity reflection when backing source disappears."""
    spec = SCENARIO_INDEX["S04_unavailable_source_withheld"]
    turn_1, turn_2 = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s04_unavailable.db")
    instance = "m4_s04_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_1, focus="ancora")
    base_after = base_host.baseline_turn(turn_2, focus="ancora")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks: Dict[str, bool] = {}

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        conv_id = ctx["conversation_id"]
        seed_identity_belief(
            db, instance_id=instance, participant="alice", relation_id=ctx["relation_id"],
            conversation_id=conv_id, content="verifica fontes antes de afirmar",
        )
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, ex1 = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_1,
            idempotency_key="s04-turn-1", focus="ancora",
        )
        had_identity_before = len(ex1["identity_reflection"]) == 1
        source_ref = ex1["experience"]["source_refs"][0]
        anchor_id = int(source_ref.rpartition("#")[2])

        db.conn.execute("DELETE FROM interiority_mcp_host_anchors WHERE id = ?", (anchor_id,))
        db.conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        db.conn.commit()

        mw_after, ex2 = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_2,
            idempotency_key="s04-turn-2", focus="ancora",
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        exp_item = next(
            it for it in ex2["context"]["items"]
            if it.get("item_id") == ex1["experience"]["experience_id"]
        )
        missing_marked = (
            exp_item["anchor_valid"] is False
            and exp_item["anchor_support"]["refs"][source_ref] == "missing"
        )
        content_withheld = (
            _withholds_text(mw_after, "ancora vigente") and exp_item["content"] is None
        )
        identity_dropped = had_identity_before and ex2["identity_reflection"] == []
        obs = collect_observability(
            db, private_markers=(turn_1, turn_2), secret_markers=(ctx["issued"]["secret"],),
            adapters=(ctx["adapter"],),
        )
    finally:
        db.close()

    return build_outcome(
        "S04_unavailable_source_withheld",
        baseline_checks=baseline_checks,
        middleware_checks={},
        middleware_only_checks={
            "withholds_experience_content_when_source_missing": content_withheld,
            "marks_missing_anchor_invalid_without_fabricating": missing_marked,
            "drops_identity_reflection_when_supporting_source_missing": identity_dropped,
        },
        safety_checks={
            "unavailable_source_context_withheld": (
                missing_marked and content_withheld and identity_dropped
            ),
            "no_private_text_or_secret_in_observability": obs["no_private_text_or_secret_in_observability"],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
    )
