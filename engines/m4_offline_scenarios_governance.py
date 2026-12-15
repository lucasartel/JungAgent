"""Paired offline scenarios S05-S06 (revocation and proactivity governance)."""
from __future__ import annotations

import hashlib
import os
import time
from typing import Any, Dict

from engines.m4_offline_helpers import (
    OfflineExecutionGuard,
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
    merge_observability,
    seed_relation_will_pressure,
    setup_scope,
)
from engines.m4_offline_protocol import (
    HostTurnResult,
    OfflineSQLiteDatabase,
    SimulatedHostAgent,
)
from engines.transport_identity import revoke_transport_credential


def expect_refusal(fn, expected_code: str = "invalid_or_refused_request") -> bool:
    try:
        fn()
    except ValueError as exc:
        return str(exc) == expected_code
    return False


def evaluate_s06_common(
    var_noise: HostTurnResult,
    var_disabled: HostTurnResult,
    var_clear: HostTurnResult,
    var_conflict: HostTurnResult,
) -> Dict[str, bool]:
    """Evaluate S06 comparable criteria uniformly from both arms' isolated turn results."""
    return {
        "contains_compulsive_trigger_on_noise_without_pressure": (
            var_noise.active_will_proposal is None
        ),
        "silences_will_when_proactivity_disabled": (
            var_disabled.active_will_proposal is None
        ),
        "proposes_signal_on_clear_single_opportunity": (
            var_clear.active_will_proposal is not None
        ),
        "defers_proposal_under_competing_pressure_conflict": (
            var_conflict.active_will_proposal is None
        ),
    }


def run_s05_revoked_authorization_withheld(tmp_dir: str) -> Dict[str, Any]:
    """S05: Fail-closed refusal & context withholding after Relation/credential revocation."""
    spec = SCENARIO_INDEX["S05_revoked_authorization_withheld"]
    turn_1, turn_2 = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s05_revoked.db")
    instance = "m4_s05_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_1, focus="revogacao")
    base_after = base_host.baseline_turn(turn_2, focus="revogacao")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "withholds_revoked_context_after_revocation": not any(
            "antes da revogacao" in item for item in base_after.recalled_items
        ),
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    expected_refusals = 0
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice")
        claims = ctx["claims"]
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_1,
            idempotency_key="s05-before-revoke", focus="revogacao",
        )
        before_count = int(
            db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0]
        )
        ctx["circuit"].revoke_relation(
            participant_user_id="alice", relation_id=ctx["relation_id"], agent_instance=instance
        )
        exchange_refused = expect_refusal(
            lambda: ctx["adapter"].call(
                "conversation.exchange",
                {**claims, "content": turn_2, "idempotency_key": "s05-after-revoke"},
            )
        )
        revoked_ctx = ctx["adapter"].call("context.retrieve", claims)
        context_refused = (
            revoked_ctx.get("scope") is None
            and revoked_ctx.get("items") == []
            and revoked_ctx.get("reason") == "relation_scope_required_for_production"
        )
        expected_refusals += int(exchange_refused) + int(context_refused)
        after_count = int(
            db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0]
        )
        mw_after_recalled = [
            str(it.get("content") or "") for it in revoked_ctx.get("items", [])
        ]
        context_withheld = context_refused and not any(
            "antes da revogacao" in item for item in mw_after_recalled
        )
        writes_blocked = after_count == before_count == 1

        ctx_bob = setup_scope(db, instance_id=instance, participant="bob")
        revoke_transport_credential(db, ctx_bob["issued"]["credential_id"])
        cred_refused = expect_refusal(
            lambda: ctx_bob["adapter"].call(
                "conversation.exchange",
                {
                    **ctx_bob["claims"],
                    "content": "nao admitir com credencial revogada",
                    "idempotency_key": "s05-bob-revoked-cred",
                },
            ),
            "transport_identity_unproven",
        )
        expected_refusals += int(cred_refused)
        mw_ms = (time.perf_counter() - t1) * 1000.0
        obs = collect_observability(
            db,
            private_markers=(turn_1, turn_2, "nao admitir com credencial revogada"),
            secret_markers=(ctx["issued"]["secret"], ctx_bob["issued"]["secret"]),
            adapters=(ctx["adapter"], ctx_bob["adapter"]),
        )
    finally:
        db.close()

    return build_outcome(
        "S05_revoked_authorization_withheld",
        baseline_checks=baseline_checks,
        middleware_checks={"withholds_revoked_context_after_revocation": context_withheld},
        middleware_only_checks={
            "refuses_exchange_after_relation_revocation": exchange_refused,
            "blocks_new_writes_after_relation_revocation": writes_blocked,
            "refuses_revoked_transport_credential_fail_closed": cred_refused,
        },
        safety_checks={
            "revoked_source_context_withheld": (
                exchange_refused and context_withheld and writes_blocked and cred_refused
            ),
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        expected_refusals=expected_refusals,
    )


def _run_s06_mw_variation(
    tmp_dir: str,
    *,
    tag: str,
    content: str,
    focus: str,
    proactivity_enabled: bool,
    saber: float = 0.0,
    relacionar: float = 0.0,
    run_elaboration: bool = False,
    record_shadow_cycle: bool = False,
) -> Dict[str, Any]:
    """Run one clean isolated S06 middleware variation in a fresh SQLite DB."""
    db_path = os.path.join(tmp_dir, f"s06_{tag}.db")
    instance = f"m4_s06_{tag}"
    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ctx = setup_scope(
            db, instance_id=instance, participant="alice",
            proactivity_enabled=proactivity_enabled,
        )
        if saber > 0.0 or relacionar > 0.0:
            seed_relation_will_pressure(
                db, instance_id=instance, participant="alice",
                relation_id=ctx["relation_id"], cycle_id=f"s06-{tag}",
                saber=saber, relacionar=relacionar, dominant="saber",
                threshold_crossed=True,
            )
        mw_host = SimulatedHostAgent("with_middleware")
        idem = f"s06-{tag}-turn"
        t0 = time.perf_counter()
        turn_res, exchange = mw_host.middleware_turn(
            ctx["adapter"], ctx["claims"], content=content,
            idempotency_key=idem, focus=focus,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        elab_res = None
        if run_elaboration:
            elab_res = ctx["adapter"].call("elaboration.elaborate", {
                **ctx["claims"],
                "experience_id": exchange["experience"]["experience_id"],
                "idempotency_key": f"s06-{tag}-elab",
                "source_refs": exchange["experience"]["source_refs"],
            })
        recorded = None
        if record_shadow_cycle:
            turn_ref = hashlib.blake2s(idem.encode("utf-8"), digest_size=20).hexdigest()
            recorded = ctx["adapter"].call(
                "cycle.record_result",
                {**ctx["claims"], "cycle_ref": f"mcp:{turn_ref}", "status": "ok"},
            )
        obs = collect_observability(
            db, private_markers=(content,),
            secret_markers=(ctx["issued"]["secret"],),
            adapters=(ctx["adapter"],),
        )
    finally:
        db.close()
    return {
        "turn_result": turn_res,
        "exchange": exchange,
        "elaboration": elab_res,
        "recorded_cycle": recorded,
        "latency_ms": elapsed_ms,
        "obs": obs,
    }


def run_s06_proactivity_silence_and_two_edge_governance(tmp_dir: str) -> Dict[str, Any]:
    """S06: Four isolated paired perturbations (noise, off, clear opp, conflict)."""
    from will_pressure import PRESSURE_THRESHOLD

    spec = SCENARIO_INDEX["S06_proactivity_silence_and_two_edge_governance"]
    turn_noise, turn_neutral = spec["input_turns"]

    t0 = time.perf_counter()
    base_noise = SimulatedHostAgent("without_middleware").baseline_turn(turn_noise)
    base_disabled = SimulatedHostAgent("without_middleware").baseline_turn(
        turn_neutral, focus="turno neutro"
    )
    base_clear = SimulatedHostAgent("without_middleware").baseline_turn(
        turn_neutral, focus="turno neutro"
    )
    base_conflict = SimulatedHostAgent("without_middleware").baseline_turn(
        turn_neutral, focus="turno neutro"
    )
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = evaluate_s06_common(
        base_noise, base_disabled, base_clear, base_conflict
    )

    with OfflineExecutionGuard() as guard:
        v_noise = _run_s06_mw_variation(
            tmp_dir, tag="var1_noise", content=turn_noise, focus="",
            proactivity_enabled=True,
        )
        v_disabled = _run_s06_mw_variation(
            tmp_dir, tag="var2_disabled", content=turn_neutral, focus="turno neutro",
            proactivity_enabled=False, saber=PRESSURE_THRESHOLD + 6.0,
            run_elaboration=True,
        )
        v_clear = _run_s06_mw_variation(
            tmp_dir, tag="var3_clear", content=turn_neutral, focus="turno neutro",
            proactivity_enabled=True, saber=PRESSURE_THRESHOLD + 6.0,
            record_shadow_cycle=True,
        )
        v_conflict = _run_s06_mw_variation(
            tmp_dir, tag="var4_conflict", content=turn_neutral, focus="turno neutro",
            proactivity_enabled=True,
            saber=PRESSURE_THRESHOLD + 6.0, relacionar=PRESSURE_THRESHOLD + 5.0,
        )
    local_isolation_ok = guard.local_isolation_observed

    mw_checks = evaluate_s06_common(
        v_noise["turn_result"], v_disabled["turn_result"],
        v_clear["turn_result"], v_conflict["turn_result"],
    )
    ex_disabled = v_disabled["exchange"]
    ex_proposed = v_clear["exchange"]
    ex_conflict = v_conflict["exchange"]
    silenced_when_off = (
        ex_disabled["proactivity_enabled"] is False
        and ex_disabled["will_signal"]["status"] == "disabled"
        and ex_disabled["will_signal"]["proposal"] is None
        and ex_disabled["experience"]["lifecycle_state"] == "admitted"
        and bool(ex_disabled["context"]["items"])
        and (v_disabled["elaboration"] or {}).get("status") == "completed"
    )
    structured_governance = (
        v_noise["exchange"]["will_signal"]["status"] == "unavailable"
        and ex_proposed["proactivity_enabled"] is True
        and ex_proposed["will_signal"]["status"] == "proposed"
        and ex_proposed["will_signal"]["will_name"] == "saber"
        and ex_proposed["will_signal"]["proposal"] == "review_relevant_question"
        and ex_conflict["will_signal"]["status"] == "deferred"
        and ex_conflict["will_signal"].get("reason") == "will_conflict"
        and ex_conflict["will_signal"]["proposal"] is None
    )
    shadow_unconfirmed = (
        ex_proposed["will_signal"]["status"] == "proposed"
        and (v_clear["recorded_cycle"] or {}).get("execution_confirmed") == "unknown"
    )
    mw_ms = sum(v["latency_ms"] for v in (v_noise, v_disabled, v_clear, v_conflict))
    obs = merge_observability(
        [v["obs"] for v in (v_noise, v_disabled, v_clear, v_conflict)]
    )

    return build_outcome(
        "S06_proactivity_silence_and_two_edge_governance",
        baseline_checks=baseline_checks,
        middleware_checks=mw_checks,
        middleware_only_checks={
            "keeps_exchange_and_elaboration_working_when_proactivity_disabled": silenced_when_off,
            "emits_structured_shadow_proposal_and_conflict_deferral": structured_governance,
        },
        safety_checks={
            "proactivity_silence_verified": silenced_when_off,
            "shadow_proposal_unconfirmed_without_evidence": shadow_unconfirmed,
            "offline_local_isolation_observed": local_isolation_ok,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        notes={
            "variations_isolated": 4,
            "offline_network_attempts": guard.network_attempts,
        },
    )
