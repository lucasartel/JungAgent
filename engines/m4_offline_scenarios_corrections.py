"""Paired offline scenarios S03-S04 (correction withholding and unavailable source)."""
from __future__ import annotations

import os
import time
from typing import Any, Dict

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from engines.m4_offline_helpers import (
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
    seed_identity_belief,
    setup_scope,
)
from engines.m4_offline_protocol import OfflineSQLiteDatabase, SimulatedHostAgent
from engines.m4_offline_scenarios import _recovers_prior_text, _withholds_text


def run_s03_objection_and_correction(tmp_dir: str) -> Dict[str, Any]:
    """S03: Formal correction withholding + source polarity reversal (MV-12)."""
    spec = SCENARIO_INDEX["S03_objection_and_correction"]
    turn_claim, turn_check_before, turn_objection = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s03_correction.db")
    instance = "m4_s03_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_claim, focus="contrato")
    base_before = base_host.baseline_turn(turn_check_before, focus="contrato")
    base_visible_before = _recovers_prior_text(base_before, turn_claim)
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
        _, ex1 = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_claim,
            idempotency_key="s03-turn-1", focus="contrato",
        )
        exp_id = ex1["experience"]["experience_id"]
        anchor_ref = ex1["experience"]["source_refs"][0]
        mw_before, ex_before = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_check_before,
            idempotency_key="s03-turn-check-before", focus="contrato",
        )
        before_items = (ex_before.get("context") or {}).get("items", [])
        visible_before_objection = (
            _recovers_prior_text(mw_before, turn_claim)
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
            db, private_markers=(turn_claim, turn_check_before, turn_objection, "Aluguel ja quitado"),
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
                "baseline_visible_before_objection": base_visible_before,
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
    base_host.baseline_turn(turn_2, focus="ancora")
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
