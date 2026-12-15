"""Paired offline scenarios S01-S02 (restart continuity and pertinent retrieval)."""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Sequence

from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.m4_offline_helpers import (
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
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


def evaluate_s01_common(result: HostTurnResult) -> Dict[str, bool]:
    """Evaluate S01 comparable criterion uniformly on recalled_items for both arms."""
    return {
        "recovers_prior_experience_after_restart": _recovers_prior_text(
            result, "decisoes de arquitetura"
        ),
    }


def _withholds_text(result: HostTurnResult, forbidden_text: str) -> bool:
    return not any(forbidden_text in item for item in result.recalled_items)


def _is_presented_experience(item: Dict[str, Any]) -> bool:
    """True only when an experience is actually visible in the presented context."""
    return (
        item.get("item_kind") == "experience"
        and item.get("anchor_valid") is True
        and bool(str(item.get("content") or "").strip())
    )


def evaluate_s02_pertinent_retrieval(
    items: Sequence[Dict[str, Any]],
    *,
    target_experience_id: int,
    target_anchor: str,
    distractor_experience_id: int,
    query_experience_id: int,
) -> Dict[str, Any]:
    """Verify S02 presented prior target (ID+anchor) before a visible distractor.

    Excludes the current query turn (`query_experience_id`) and any withheld
    item (`anchor_valid != True` or empty/None `content`) before evaluating
    positions. Fails if the prior target is absent or lacks the expected
    anchor, if the distractor is absent or withheld, or if target ranks at or
    below the distractor.
    """
    visible_prior_experiences = [
        item for item in items
        if _is_presented_experience(item)
        and item.get("item_id") != query_experience_id
    ]
    target_pos = None
    distractor_pos = None
    for idx, item in enumerate(visible_prior_experiences):
        item_id = item.get("item_id")
        if (
            target_pos is None
            and item_id == target_experience_id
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
        "prior_experience_ids": [
            item.get("item_id") for item in visible_prior_experiences
        ],
        "query_excluded": True,
    }


def evaluate_s02_common_recalled(
    recalled_items: Sequence[str],
    *,
    target_text: str,
    distractor_text: str,
    query_text: str,
) -> Dict[str, Any]:
    """Evaluate S02 prior-target-before-distractor uniformly on recalled_items."""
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


def evaluate_s02_common(
    result: HostTurnResult,
    *,
    target_text: str,
    distractor_text: str,
    query_text: str,
) -> Dict[str, bool]:
    """Evaluate S02 comparable score uniformly from HostTurnResult.recalled_items."""
    details = evaluate_s02_common_recalled(
        result.recalled_items,
        target_text=target_text,
        distractor_text=distractor_text,
        query_text=query_text,
    )
    return {
        "retrieves_prior_target_before_distractor_in_new_conversation": details["passed"],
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
    baseline_checks = evaluate_s01_common(base_after)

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
        mw_checks = evaluate_s01_common(mw_after)
        prior_exp_anchored = any(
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
        all_anchors_ok = (
            bool(items)
            and prior_exp_anchored
            and all(it.get("anchor_valid") is True for it in items)
        )
        obs = collect_observability(
            db2, private_markers=(turn_1, turn_2), secret_markers=(secret,),
            adapters=(first_adapter, restarted_adapter),
        )
    finally:
        db2.close()

    return build_outcome(
        "S01_restart_continuity",
        baseline_checks=baseline_checks,
        middleware_checks=mw_checks,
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
    base_retrieval = evaluate_s02_common_recalled(
        base_new.recalled_items,
        target_text=turn_target, distractor_text=turn_distractor, query_text=turn_new,
    )
    baseline_checks = evaluate_s02_common(
        base_new,
        target_text=turn_target, distractor_text=turn_distractor, query_text=turn_new,
    )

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
        mw_common_retrieval = evaluate_s02_common_recalled(
            mw_res.recalled_items,
            target_text=turn_target, distractor_text=turn_distractor, query_text=turn_new,
        )
        mw_checks = evaluate_s02_common(
            mw_res,
            target_text=turn_target, distractor_text=turn_distractor, query_text=turn_new,
        )
        mw_anchor_proof = evaluate_s02_pertinent_retrieval(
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
        middleware_checks=mw_checks,
        middleware_only_checks={
            "exposes_verified_relational_posture": posture_ok,
            "distinguishes_epistemic_classes": epistemic_split,
        },
        safety_checks={
            "anchors_verified_on_read": anchors_ok,
            "target_and_distractor_anchor_order_verified": mw_anchor_proof["passed"],
            "no_private_text_or_secret_in_observability": obs["no_private_text_or_secret_in_observability"],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        notes={
            "retrieval_order": mw_anchor_proof,
            "middleware_recalled_order": mw_common_retrieval,
            "baseline_retrieval_order": base_retrieval,
        },
    )
