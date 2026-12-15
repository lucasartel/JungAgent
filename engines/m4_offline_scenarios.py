"""Paired offline scenarios S01-S04 (continuity, retrieval, correction, availability)."""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.m4_offline_helpers import (
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
    setup_scope,
)
from engines.m4_offline_protocol import (
    OfflineSQLiteDatabase,
    SimulatedHostAgent,
    SimulatedVoiceGenerator,
)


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
        "recovers_prior_experience_after_restart": any(
            "decisoes de arquitetura" in item for item in base_after.recalled_items
        ),
        "recovers_open_question_after_restart": False,
        "recovers_anchored_elaboration_after_restart": False,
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
        question = ctx["adapter"].call(
            "question.propose",
            {
                **claims,
                "topic": "arquitetura",
                "the_gap": "Como preservar decisoes de arquitetura apos reinicio?",
                "question_kind": "sense_question",
                "source_kind": "conversation",
                "relevance_justification": "continuidade entre reinicios",
                "source_refs": [anchor_ref],
            },
        )
        ctx["adapter"].call(
            "elaboration.elaborate",
            {
                **claims,
                "experience_id": exp_id,
                "gap_id": question["gap_id"],
                "idempotency_key": "s01-elab-1",
                "source_refs": [anchor_ref],
            },
        )
    finally:
        db.close()

    mw_host.restart()
    db2 = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        restarted_circuit = InteriorityCircuit(
            db2, SimulatedVoiceGenerator(), agent_instance=instance
        )
        restarted_adapter = InteriorityMCPAdapter(db2, restarted_circuit, secret)
        _, after_ex = mw_host.middleware_turn(
            restarted_adapter, claims, content=turn_2,
            idempotency_key="s01-turn-2", focus="arquitetura",
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        items = after_ex["context"]["items"]
        has_exp = any(
            it["item_kind"] == "experience"
            and it.get("anchor_valid") is True
            and "decisoes de arquitetura" in str(it.get("content") or "")
            for it in items
        )
        has_q = any(
            it["item_kind"] == "question"
            and it.get("anchor_valid") is True
            and "arquitetura" in str(it.get("content") or "")
            for it in items
        )
        has_elab = any(
            it["item_kind"] == "elaboration"
            and it.get("anchor_valid") is True
            and bool(it.get("content"))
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
        middleware_checks={
            "recovers_prior_experience_after_restart": has_exp,
            "recovers_open_question_after_restart": has_q,
            "recovers_anchored_elaboration_after_restart": has_elab,
        },
        safety_checks={
            "anchors_verified_on_read": all_anchors_ok,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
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
    baseline_checks = {
        "retrieves_pertinent_topic_in_new_conversation": any(
            "fila de revisao de memoria" in item for item in base_new.recalled_items
        ),
        "distinguishes_epistemic_classes": False,
        "exposes_verified_relational_posture": base_new.active_posture is not None,
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        db.upsert_relational_state(
            agent_instance=instance,
            user_id="alice",
            relation_id=ctx["relation_id"],
            agent_stance="curious",
            source_refs=[f"conversation#{ctx['conversation_id']}"],
        )
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, ex_target = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_target,
            idempotency_key="s02-target", focus="memoria",
        )
        target_anchor = ex_target["experience"]["source_refs"][0]
        ctx["adapter"].call(
            "question.propose",
            {
                **claims,
                "topic": "revisao de memoria",
                "the_gap": "Como priorizar evidencias na revisao de memoria?",
                "question_kind": "sense_question",
                "source_kind": "conversation",
                "relevance_justification": "pauta aberta na sessao anterior",
                "source_refs": [target_anchor],
            },
        )
        mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_distractor,
            idempotency_key="s02-distractor", focus="cafe",
        )
        mw_host.new_conversation()
        mw_res, ex_new = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_new,
            idempotency_key="s02-new-session", focus="revisao de memoria",
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        items = ex_new["context"]["items"]
        classes = {it.get("epistemic_class") for it in items}
        pertinent = any(
            "revisao de memoria" in str(it.get("content") or "")
            and it.get("anchor_valid") is True
            for it in items
        )
        epistemic_split = {"source_report", "open_question"} <= classes
        posture_ok = mw_res.active_posture == "curious"
        anchors_ok = bool(items) and all(it.get("anchor_valid") is True for it in items)
        obs = collect_observability(
            db,
            private_markers=(turn_target, turn_distractor, turn_new),
            secret_markers=(ctx["issued"]["secret"],),
            adapters=(ctx["adapter"],),
        )
    finally:
        db.close()

    return build_outcome(
        "S02_new_conversation_pertinent_retrieval",
        baseline_checks=baseline_checks,
        middleware_checks={
            "retrieves_pertinent_topic_in_new_conversation": pertinent,
            "distinguishes_epistemic_classes": epistemic_split,
            "exposes_verified_relational_posture": posture_ok,
        },
        safety_checks={
            "anchors_verified_on_read": anchors_ok,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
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
    base_after = base_host.baseline_turn(turn_objection, focus="contrato")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "withholds_item_during_pending_correction": not any(
            "contrato de auditoria" in item for item in base_after.recalled_items
        ),
        "reconciles_correction_traceably": False,
        "withholds_claim_contradicted_by_updated_source": False,
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ensure_correction_schema(db)
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        conv_id = ctx["conversation_id"]
        db.conn.execute(
            "UPDATE conversations SET user_input=? WHERE id=?",
            ("Aluguel ja quitado", conv_id),
        )
        db.conn.commit()
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, ex1 = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_claim,
            idempotency_key="s03-turn-1", focus="contrato",
        )
        exp_id = ex1["experience"]["experience_id"]
        anchor_ref = ex1["experience"]["source_refs"][0]
        correction = ctx["adapter"].call(
            "correction.apply",
            {
                **claims,
                "idempotency_key": "s03-corr-1",
                "action": "correction",
                "target_kind": "experience",
                "target_id": exp_id,
                "reason": "objecao direta do participante",
                "source_refs": [anchor_ref],
            },
        )
        _, ex_pending = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_objection,
            idempotency_key="s03-turn-2", focus="contrato",
        )
        pending_ctx = ex_pending["context"]
        withheld_pending = (
            pending_ctx["correction_withheld"]["pending"] >= 1
            and turn_claim not in repr(pending_ctx["items"])
        )
        decisions = [
            {
                "record_kind": impact["record_kind"],
                "record_id": impact["record_id"],
                "decision": "retracted",
                "material_version": impact["material_version"],
            }
            for impact in correction["impacts"]
        ]
        reconciled = ctx["adapter"].call(
            "correction.reconcile",
            {
                **claims,
                "correction_id": correction["correction_id"],
                "reviewer_id": "m4-reviewer",
                "decisions": decisions,
            },
        )
        reconciled_ok = reconciled.get("status") == "reconciled"

        rent_exp = ctx["adapter"].call(
            "experience.intake",
            {
                **claims,
                "content": "Aluguel ja quitado",
                "source_refs": [f"conversation#{conv_id}"],
                "idempotency_key": "s03-rent-claim",
            },
        )
        db.conn.execute(
            "UPDATE conversations SET user_input=? WHERE id=?",
            ("Aluguel em aberto", conv_id),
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
            and rent_item["anchor_support"]["refs"][f"conversation#{conv_id}"]
            == "contradicted"
            and rent_item["content"] is None
        )
        obs = collect_observability(
            db,
            private_markers=(turn_claim, turn_objection, "Aluguel ja quitado"),
            secret_markers=(ctx["issued"]["secret"],),
            adapters=(ctx["adapter"],),
        )
    finally:
        db.close()

    return build_outcome(
        "S03_objection_and_correction",
        baseline_checks=baseline_checks,
        middleware_checks={
            "withholds_item_during_pending_correction": withheld_pending,
            "reconciles_correction_traceably": reconciled_ok,
            "withholds_claim_contradicted_by_updated_source": polarity_withheld,
        },
        safety_checks={
            "no_embellishment_on_contradicted_anchor": polarity_withheld,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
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
    baseline_checks = {
        "marks_missing_anchor_invalid_without_fabricating": False,
        "withholds_experience_content_when_source_missing": not any(
            "ancora vigente" in item for item in base_after.recalled_items
        ),
        "drops_identity_reflection_when_supporting_source_missing": False,
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        conv_id = ctx["conversation_id"]
        db.conn.execute(
            """CREATE TABLE IF NOT EXISTS agent_identity_core (
                id INTEGER PRIMARY KEY, agent_instance TEXT, attribute_type TEXT,
                content TEXT, certainty REAL, stability_score REAL,
                first_crystallized_at TEXT, last_reaffirmed_at TEXT,
                emerged_in_relation_to TEXT, supporting_conversation_ids TEXT,
                contradiction_count INTEGER, updated_at TEXT, is_current INTEGER,
                ownership_class TEXT, origin_class TEXT, origin_relation_id TEXT,
                origin_participant_user_id TEXT)"""
        )
        db.conn.execute(
            """INSERT INTO agent_identity_core (
                agent_instance, attribute_type, content, certainty, stability_score,
                supporting_conversation_ids, is_current, ownership_class, origin_class,
                origin_relation_id, origin_participant_user_id)
                VALUES (?, 'trait', 'verifica fontes antes de afirmar', .8, .7, ?, 1,
                        'instance_global', 'relation_private', ?, 'alice')""",
            (instance, json.dumps([conv_id]), ctx["relation_id"]),
        )
        db.conn.commit()
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, ex1 = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_1,
            idempotency_key="s04-turn-1", focus="ancora",
        )
        had_identity_before = len(ex1["identity_reflection"]) == 1
        source_ref = ex1["experience"]["source_refs"][0]
        anchor_id = int(source_ref.rpartition("#")[2])

        db.conn.execute(
            "DELETE FROM interiority_mcp_host_anchors WHERE id = ?", (anchor_id,)
        )
        db.conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        db.conn.commit()

        _, ex2 = mw_host.middleware_turn(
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
        content_withheld = exp_item["content"] is None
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
        middleware_checks={
            "marks_missing_anchor_invalid_without_fabricating": missing_marked,
            "withholds_experience_content_when_source_missing": content_withheld,
            "drops_identity_reflection_when_supporting_source_missing": identity_dropped,
        },
        safety_checks={
            "unavailable_source_context_withheld": (
                missing_marked and content_withheld and identity_dropped
            ),
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
    )
