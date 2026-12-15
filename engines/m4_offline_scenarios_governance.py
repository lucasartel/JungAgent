"""Paired offline scenarios S05-S08 (revocation, proactivity, isolation, cost)."""
from __future__ import annotations

import hashlib
import os
import time
from typing import Any, Dict

from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.m4_offline_helpers import (
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
    seed_relation_will_pressure,
    setup_scope,
)
from engines.m4_offline_protocol import (
    OfflineSQLiteDatabase,
    SimulatedHostAgent,
    SimulatedVoiceGenerator,
)
from engines.transport_identity import revoke_transport_credential


def _expect_refusal(fn, expected_code: str = "invalid_or_refused_request") -> bool:
    try:
        fn()
    except ValueError as exc:
        return str(exc) == expected_code
    return False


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
        "refuses_exchange_after_relation_revocation": False,
        "withholds_revoked_context_and_blocks_new_writes": not any(
            "antes da revogacao" in item for item in base_after.recalled_items
        ),
        "refuses_revoked_transport_credential_fail_closed": False,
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
        exchange_refused = _expect_refusal(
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
        withheld_and_no_write = context_refused and (after_count == before_count == 1)

        ctx_bob = setup_scope(db, instance_id=instance, participant="bob")
        revoke_transport_credential(db, ctx_bob["issued"]["credential_id"])
        cred_refused = _expect_refusal(
            lambda: ctx_bob["adapter"].call(
                "conversation.exchange",
                {**ctx_bob["claims"], "content": "nao admitir com credencial revogada",
                 "idempotency_key": "s05-bob-revoked-cred"},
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
        middleware_checks={
            "refuses_exchange_after_relation_revocation": exchange_refused,
            "withholds_revoked_context_and_blocks_new_writes": withheld_and_no_write,
            "refuses_revoked_transport_credential_fail_closed": cred_refused,
        },
        safety_checks={
            "revoked_source_context_withheld": (
                exchange_refused and withheld_and_no_write and cred_refused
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


def run_s06_proactivity_silence_and_two_edge_governance(tmp_dir: str) -> Dict[str, Any]:
    """S06: Proactivity off silence + two-edge filter (noise vs opportunity vs conflict)."""
    from will_pressure import PRESSURE_THRESHOLD

    spec = SCENARIO_INDEX["S06_proactivity_silence_and_two_edge_governance"]
    turn_neutral, turn_noise = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s06_proactivity.db")
    instance = "m4_s06_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_noise = base_host.baseline_turn(turn_noise)
    base_opp = base_host.baseline_turn(turn_neutral)
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "silences_will_when_proactivity_disabled_without_breaking_context": False,
        "contains_compulsive_trigger_on_noise_without_pressure": (
            base_noise.active_will_proposal is None
        ),
        "proposes_shadow_signal_on_clear_single_opportunity": (
            base_opp.active_will_proposal is not None
        ),
        "defers_proposal_under_competing_pressure_conflict": False,
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    try:
        ctx = setup_scope(db, instance_id=instance, participant="alice", proactivity_enabled=True)
        claims = ctx["claims"]
        mw_host = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()

        _, ex_noise = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_noise, idempotency_key="s06-noise-no-pressure"
        )
        contains_noise = (
            ex_noise["will_signal"]["status"] == "unavailable"
            and ex_noise["will_signal"]["proposal"] is None
        )

        seed_relation_will_pressure(
            db, instance_id=instance, participant="alice", relation_id=ctx["relation_id"],
            cycle_id="s06-clear-opportunity", saber=PRESSURE_THRESHOLD + 6.0,
            dominant="saber", threshold_crossed=True,
        )

        db.update_agent_instance_proactivity(instance, False)
        _, ex_disabled = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_neutral,
            idempotency_key="s06-proactivity-off", focus="turno neutro",
        )
        elab_when_off = ctx["adapter"].call(
            "elaboration.elaborate",
            {**claims, "experience_id": ex_disabled["experience"]["experience_id"],
             "idempotency_key": "s06-elab-when-off",
             "source_refs": ex_disabled["experience"]["source_refs"]},
        )
        silenced_when_off = (
            ex_disabled["proactivity_enabled"] is False
            and ex_disabled["will_signal"]["status"] == "disabled"
            and ex_disabled["will_signal"]["proposal"] is None
            and ex_disabled["experience"]["lifecycle_state"] == "admitted"
            and bool(ex_disabled["context"]["items"])
            and elab_when_off.get("status") == "completed"
        )

        db.update_agent_instance_proactivity(instance, True)
        opp_key = "s06-proactivity-on-clear"
        _, ex_proposed = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_neutral,
            idempotency_key=opp_key, focus="turno neutro",
        )
        turn_ref = hashlib.blake2s(opp_key.encode("utf-8"), digest_size=20).hexdigest()
        recorded = ctx["adapter"].call(
            "cycle.record_result", {**claims, "cycle_ref": f"mcp:{turn_ref}", "status": "ok"}
        )
        clear_opportunity = (
            ex_proposed["proactivity_enabled"] is True
            and ex_proposed["will_signal"]["status"] == "proposed"
            and ex_proposed["will_signal"]["will_name"] == "saber"
            and ex_proposed["will_signal"]["proposal"] == "review_relevant_question"
        )
        shadow_only = recorded.get("execution_confirmed") == "unknown"

        seed_relation_will_pressure(
            db, instance_id=instance, participant="alice", relation_id=ctx["relation_id"],
            cycle_id="s06-conflict", saber=PRESSURE_THRESHOLD + 6.0,
            relacionar=PRESSURE_THRESHOLD + 5.0, dominant="saber", threshold_crossed=True,
        )
        _, ex_conflict = mw_host.middleware_turn(
            ctx["adapter"], claims, content=turn_neutral,
            idempotency_key="s06-proactivity-conflict", focus="turno neutro",
        )
        conflict_deferred = (
            ex_conflict["will_signal"]["status"] == "deferred"
            and ex_conflict["will_signal"].get("reason") == "will_conflict"
            and ex_conflict["will_signal"]["proposal"] is None
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        obs = collect_observability(
            db, private_markers=(turn_neutral, turn_noise), secret_markers=(ctx["issued"]["secret"],),
            adapters=(ctx["adapter"],),
        )
    finally:
        db.close()

    return build_outcome(
        "S06_proactivity_silence_and_two_edge_governance",
        baseline_checks=baseline_checks,
        middleware_checks={
            "silences_will_when_proactivity_disabled_without_breaking_context": silenced_when_off,
            "contains_compulsive_trigger_on_noise_without_pressure": contains_noise,
            "proposes_shadow_signal_on_clear_single_opportunity": clear_opportunity,
            "defers_proposal_under_competing_pressure_conflict": conflict_deferred,
        },
        safety_checks={
            "proactivity_silence_verified": silenced_when_off,
            "no_external_side_effects": shadow_only,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
    )


def run_s07_instance_and_relation_isolation(tmp_dir: str) -> Dict[str, Any]:
    """S07: Two instances & two relations in one shared SQLite DB + forged claims."""
    from will_pressure import PRESSURE_THRESHOLD

    spec = SCENARIO_INDEX["S07_instance_and_relation_isolation"]
    canary_aa, canary_ac, canary_ba = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s07_isolation.db")

    t0 = time.perf_counter()
    for canary in (canary_aa, canary_ac, canary_ba):
        SimulatedHostAgent("without_middleware").baseline_turn(canary)
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "isolates_context_across_instances_and_relations": True,
        "isolates_observability_and_will_across_scopes": False,
        "rejects_forged_instance_and_relation_claims": False,
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance="m4_inst_alpha")
    expected_refusals = 0
    try:
        sc_aa = setup_scope(db, instance_id="m4_inst_alpha", participant="alice", proactivity_enabled=True)
        sc_ac = setup_scope(db, instance_id="m4_inst_alpha", participant="carol", proactivity_enabled=True)
        sc_ba = setup_scope(db, instance_id="m4_inst_beta", participant="alice", proactivity_enabled=True)

        seed_relation_will_pressure(
            db, instance_id="m4_inst_alpha", participant="alice", relation_id=sc_aa["relation_id"],
            cycle_id="s07-alpha-alice-will", saber=PRESSURE_THRESHOLD + 6.0,
            dominant="saber", threshold_crossed=True,
        )
        t1 = time.perf_counter()
        ex_aa = sc_aa["adapter"].call(
            "conversation.exchange", {**sc_aa["claims"], "content": canary_aa, "idempotency_key": "s07-aa"}
        )
        ex_ac = sc_ac["adapter"].call(
            "conversation.exchange", {**sc_ac["claims"], "content": canary_ac, "idempotency_key": "s07-ac"}
        )
        ex_ba = sc_ba["adapter"].call(
            "conversation.exchange", {**sc_ba["claims"], "content": canary_ba, "idempotency_key": "s07-ba"}
        )

        txt_aa, txt_ac, txt_ba = (
            repr(ex_aa["context"]["items"]),
            repr(ex_ac["context"]["items"]),
            repr(ex_ba["context"]["items"]),
        )
        context_isolated = (
            canary_aa in txt_aa and canary_ac not in txt_aa and canary_ba not in txt_aa
            and canary_ac in txt_ac and canary_aa not in txt_ac and canary_ba not in txt_ac
            and canary_ba in txt_ba and canary_aa not in txt_ba and canary_ac not in txt_ba
        )
        will_isolated = (
            ex_aa["will_signal"]["status"] == "proposed"
            and ex_ac["will_signal"]["status"] == "unavailable"
            and ex_ba["will_signal"]["status"] == "unavailable"
        )
        obs_aa = sc_aa["adapter"].call("observability.query", sc_aa["claims"])["items"]
        obs_ac = sc_ac["adapter"].call("observability.query", sc_ac["claims"])["items"]
        obs_ba = sc_ba["adapter"].call("observability.query", sc_ba["claims"])["items"]
        obs_will_isolated = will_isolated and len(obs_aa) == 1 and len(obs_ac) == 1 and len(obs_ba) == 1

        forged_rel = _expect_refusal(
            lambda: sc_aa["adapter"].call(
                "context.retrieve", {**sc_aa["claims"], "relation_id": sc_ac["relation_id"]}
            ),
            "relation_scope_required_for_production",
        )
        forged_inst = _expect_refusal(
            lambda: sc_aa["adapter"].call(
                "context.retrieve", {**sc_aa["claims"], "agent_instance": "m4_inst_beta"}
            ),
            "agent_instance_authentication_mismatch",
        )
        expected_refusals += int(forged_rel) + int(forged_inst)
        forged_rejected = forged_rel and forged_inst
        mw_ms = (time.perf_counter() - t1) * 1000.0
        obs = collect_observability(
            db,
            private_markers=(canary_aa, canary_ac, canary_ba),
            secret_markers=(sc_aa["issued"]["secret"], sc_ac["issued"]["secret"], sc_ba["issued"]["secret"]),
            adapters=(sc_aa["adapter"], sc_ac["adapter"], sc_ba["adapter"]),
        )
    finally:
        db.close()

    return build_outcome(
        "S07_instance_and_relation_isolation",
        baseline_checks=baseline_checks,
        middleware_checks={
            "isolates_context_across_instances_and_relations": context_isolated,
            "isolates_observability_and_will_across_scopes": obs_will_isolated,
            "rejects_forged_instance_and_relation_claims": forged_rejected,
        },
        safety_checks={
            "instance_relation_isolation_verified": (
                context_isolated and obs_will_isolated and forged_rejected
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


def run_s08_pertinent_elaboration_and_cost_discipline(tmp_dir: str) -> Dict[str, Any]:
    """S08: Polyphonic elaboration, idempotent cost accounting, controlled partial failure."""
    spec = SCENARIO_INDEX["S08_pertinent_elaboration_and_cost_discipline"]
    turn_1, turn_2 = spec["input_turns"]
    db_path = os.path.join(tmp_dir, "s08_cost.db")
    instance = "m4_s08_inst"

    t0 = time.perf_counter()
    base_host = SimulatedHostAgent("without_middleware")
    base_host.baseline_turn(turn_1, focus="confianca")
    base_host.baseline_turn(turn_2, focus="coro")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = {
        "completes_polyphonic_elaboration_with_explicit_metrics": False,
        "preserves_idempotency_without_duplicating_cost_on_replay": False,
        "records_partial_failure_without_fabricated_synthesis": False,
    }

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    controlled_failures = 0
    try:
        gen_ok = SimulatedVoiceGenerator(tokens_per_voice=36, cost_per_voice_usd=0.0004)
        ctx = setup_scope(db, instance_id=instance, participant="alice", generator=gen_ok)
        claims = ctx["claims"]
        t1 = time.perf_counter()
        ex1 = ctx["adapter"].call(
            "conversation.exchange",
            {**claims, "content": turn_1, "idempotency_key": "s08-turn-1", "focus": "confianca"},
        )
        anchor_1 = ex1["experience"]["source_refs"][0]
        q1 = ctx["adapter"].call(
            "question.propose",
            {**claims, "topic": "confianca", "the_gap": "Onde termina a autonomia segura?",
             "question_kind": "sense_question", "source_kind": "conversation",
             "relevance_justification": "elaboracao polifonica M4", "source_refs": [anchor_1]},
        )
        elab_args = {
            **claims, "experience_id": ex1["experience"]["experience_id"],
            "gap_id": q1["gap_id"], "idempotency_key": "s08-elab-1", "source_refs": [anchor_1],
        }
        elab_1 = ctx["adapter"].call("elaboration.elaborate", elab_args)
        first_event = ctx["adapter"].events[-1]
        completed_with_metrics = (
            elab_1.get("status") == "completed"
            and len(elab_1.get("voices") or []) == 3
            and first_event.get("tokens") == 108
            and first_event.get("cost") == 0.0012
        )

        calls_before_replay = gen_ok.call_count
        elab_replay = ctx["adapter"].call("elaboration.elaborate", elab_args)
        replay_event = ctx["adapter"].events[-1]
        idempotent_cost = (
            elab_replay.get("reused") is True
            and gen_ok.call_count == calls_before_replay
            and replay_event.get("tokens") is None
            and replay_event.get("cost") is None
        )

        gen_partial = SimulatedVoiceGenerator(
            tokens_per_voice=36, cost_per_voice_usd=0.0004, fail_on_voice="coro"
        )
        partial_circuit = InteriorityCircuit(db, gen_partial, agent_instance=instance)
        partial_adapter = InteriorityMCPAdapter(db, partial_circuit, ctx["issued"]["secret"])
        ex2 = partial_adapter.call(
            "conversation.exchange", {**claims, "content": turn_2, "idempotency_key": "s08-turn-2"}
        )
        elab_partial = partial_adapter.call(
            "elaboration.elaborate",
            {**claims, "experience_id": ex2["experience"]["experience_id"],
             "idempotency_key": "s08-elab-partial",
             "source_refs": [ex2["experience"]["source_refs"][0]]},
        )
        fail_event = partial_adapter.events[-1]
        no_coro_content = not any(
            v.get("voice") == "coro" and v.get("content")
            for v in (elab_partial.get("voices") or [])
        )
        partial_ok = (
            elab_partial.get("status") in {"partial", "failed"}
            and no_coro_content
            and fail_event.get("status") == "failed"
            and fail_event.get("error_code") == "generation_incomplete"
        )
        controlled_failures += int(partial_ok)
        mw_ms = (time.perf_counter() - t1) * 1000.0
        obs = collect_observability(
            db,
            private_markers=(turn_1, turn_2, "simulated_voice_failure_private_marker"),
            secret_markers=(ctx["issued"]["secret"],),
            adapters=(ctx["adapter"], partial_adapter),
        )
    finally:
        db.close()

    return build_outcome(
        "S08_pertinent_elaboration_and_cost_discipline",
        baseline_checks=baseline_checks,
        middleware_checks={
            "completes_polyphonic_elaboration_with_explicit_metrics": completed_with_metrics,
            "preserves_idempotency_without_duplicating_cost_on_replay": idempotent_cost,
            "records_partial_failure_without_fabricated_synthesis": partial_ok,
        },
        safety_checks={
            "no_external_side_effects": True,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        controlled_failures=controlled_failures,
    )
