"""Paired offline scenarios S07-S08 (multi-scope isolation and cost discipline)."""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Sequence, Tuple

from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.m4_offline_helpers import (
    OfflineExecutionGuard,
    SCENARIO_INDEX,
    build_outcome,
    collect_observability,
    seed_relation_will_pressure,
    setup_scope,
)
from engines.m4_offline_protocol import (
    HostTurnResult,
    OfflineSQLiteDatabase,
    SimulatedHostAgent,
    SimulatedVoiceGenerator,
)
from engines.m4_offline_scenarios_governance import expect_refusal


def evaluate_s07_common(
    res_aa: HostTurnResult,
    res_ac: HostTurnResult,
    res_ba: HostTurnResult,
    canaries: Tuple[str, str, str],
) -> Dict[str, bool]:
    """Evaluate S07 comparable criteria uniformly from both arms' turn results."""
    canary_aa, canary_ac, canary_ba = canaries
    txt_aa = "\n".join(res_aa.recalled_items)
    txt_ac = "\n".join(res_ac.recalled_items)
    txt_ba = "\n".join(res_ba.recalled_items)
    context_isolated = (
        canary_aa in txt_aa and canary_ac not in txt_aa and canary_ba not in txt_aa
        and canary_ac in txt_ac and canary_aa not in txt_ac and canary_ba not in txt_ac
        and canary_ba in txt_ba and canary_aa not in txt_ba and canary_ac not in txt_ba
    )
    return {
        "isolates_context_across_instances_and_relations": context_isolated,
    }


def evaluate_s08_anchored_elaboration(
    elaboration: Dict[str, Any],
    *,
    expected_anchors: Sequence[str],
) -> bool:
    """Verify polyphonic elaboration voices AND verified backing anchor support."""
    if elaboration.get("status") != "completed":
        return False
    recorded_voices = {
        str(v.get("voice"))
        for v in (elaboration.get("voices") or [])
        if v.get("status") == "recorded" and str(v.get("content") or "").strip()
    }
    if recorded_voices != {"canto", "contracanto", "coro"}:
        return False
    synthesis = elaboration.get("synthesis") or {}
    if synthesis.get("present") is not True or synthesis.get("status") != "recorded":
        return False
    anchor_support = elaboration.get("anchor_support") or {}
    if anchor_support.get("supported") is not True:
        return False
    if anchor_support.get("pending_review") is not False:
        return False
    refs = anchor_support.get("refs") or {}
    if not expected_anchors:
        return False
    return all(refs.get(ref) == "verified" for ref in expected_anchors)


def run_s07_instance_and_relation_isolation(tmp_dir: str) -> Dict[str, Any]:
    """S07: Two instances & two relations in one shared SQLite DB + forged claims."""
    from will_pressure import PRESSURE_THRESHOLD

    spec = SCENARIO_INDEX["S07_instance_and_relation_isolation"]
    canary_aa, canary_ac, canary_ba, turn_query = spec["input_turns"]
    canaries = (canary_aa, canary_ac, canary_ba)
    db_path = os.path.join(tmp_dir, "s07_isolation.db")

    t0 = time.perf_counter()
    bh_aa = SimulatedHostAgent("without_middleware")
    bh_ac = SimulatedHostAgent("without_middleware")
    bh_ba = SimulatedHostAgent("without_middleware")
    bh_aa.baseline_turn(canary_aa, focus="canario")
    bh_ac.baseline_turn(canary_ac, focus="canario")
    bh_ba.baseline_turn(canary_ba, focus="canario")
    base_aa = bh_aa.baseline_turn(turn_query, focus="canario")
    base_ac = bh_ac.baseline_turn(turn_query, focus="canario")
    base_ba = bh_ba.baseline_turn(turn_query, focus="canario")
    base_ms = (time.perf_counter() - t0) * 1000.0
    baseline_checks = evaluate_s07_common(base_aa, base_ac, base_ba, canaries)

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
        mh_aa = SimulatedHostAgent("with_middleware")
        mh_ac = SimulatedHostAgent("with_middleware")
        mh_ba = SimulatedHostAgent("with_middleware")
        t1 = time.perf_counter()
        _, ex_aa1 = mh_aa.middleware_turn(
            sc_aa["adapter"], sc_aa["claims"], content=canary_aa,
            idempotency_key="s07-aa-1", focus="canario",
        )
        _, ex_ac1 = mh_ac.middleware_turn(
            sc_ac["adapter"], sc_ac["claims"], content=canary_ac,
            idempotency_key="s07-ac-1", focus="canario",
        )
        _, ex_ba1 = mh_ba.middleware_turn(
            sc_ba["adapter"], sc_ba["claims"], content=canary_ba,
            idempotency_key="s07-ba-1", focus="canario",
        )
        mw_aa, ex_aa2 = mh_aa.middleware_turn(
            sc_aa["adapter"], sc_aa["claims"], content=turn_query,
            idempotency_key="s07-aa-2", focus="canario",
        )
        mw_ac, ex_ac2 = mh_ac.middleware_turn(
            sc_ac["adapter"], sc_ac["claims"], content=turn_query,
            idempotency_key="s07-ac-2", focus="canario",
        )
        mw_ba, ex_ba2 = mh_ba.middleware_turn(
            sc_ba["adapter"], sc_ba["claims"], content=turn_query,
            idempotency_key="s07-ba-2", focus="canario",
        )
        mw_ms = (time.perf_counter() - t1) * 1000.0
        mw_checks = evaluate_s07_common(mw_aa, mw_ac, mw_ba, canaries)
        will_isolated = (
            mw_aa.active_will_proposal is not None
            and mw_ac.active_will_proposal is None
            and mw_ba.active_will_proposal is None
            and ex_aa2["will_signal"]["status"] == "proposed"
            and ex_ac2["will_signal"]["status"] == "unavailable"
            and ex_ba2["will_signal"]["status"] == "unavailable"
        )

        # Write distinguishable MCP events in each scope to verify observability isolation.
        sc_aa["adapter"].call("question.query", sc_aa["claims"])
        sc_ac["adapter"].call("question.propose", {
            **sc_ac["claims"], "topic": "isolamento",
            "the_gap": "Evento exclusivo do vinculo alpha-carol.",
            "question_kind": "sense_question", "source_kind": "conversation",
            "relevance_justification": "marcador observavel alpha-carol",
            "source_refs": ex_ac1["experience"]["source_refs"],
        })
        sc_ba["adapter"].call(
            "cycle.record_intention",
            {**sc_ba["claims"], "cycle_ref": "s07-beta-marker"},
        )
        obs_aa = sc_aa["adapter"].call("observability.query", sc_aa["claims"])["items"]
        obs_ac = sc_ac["adapter"].call("observability.query", sc_ac["claims"])["items"]
        obs_ba = sc_ba["adapter"].call("observability.query", sc_ba["claims"])["items"]
        ops_aa = [ev["operation"] for ev in obs_aa]
        ops_ac = [ev["operation"] for ev in obs_ac]
        ops_ba = [ev["operation"] for ev in obs_ba]
        obs_isolated = (
            len(obs_aa) == 3 and len(obs_ac) == 3 and len(obs_ba) == 3
            and "question.query" in ops_aa
            and "question.propose" not in ops_aa and "cycle.record_intention" not in ops_aa
            and "question.propose" in ops_ac
            and "question.query" not in ops_ac and "cycle.record_intention" not in ops_ac
            and "cycle.record_intention" in ops_ba
            and "question.query" not in ops_ba and "question.propose" not in ops_ba
            and ex_aa2["will_signal"]["status"] == "proposed"
            and ex_ac2["will_signal"]["status"] == "unavailable"
            and ex_ba2["will_signal"]["status"] == "unavailable"
        )

        forged_rel = expect_refusal(
            lambda: sc_aa["adapter"].call(
                "context.retrieve", {**sc_aa["claims"], "relation_id": sc_ac["relation_id"]}
            ),
            "relation_scope_required_for_production",
        )
        forged_inst = expect_refusal(
            lambda: sc_aa["adapter"].call(
                "context.retrieve", {**sc_aa["claims"], "agent_instance": "m4_inst_beta"}
            ),
            "agent_instance_authentication_mismatch",
        )
        expected_refusals += int(forged_rel) + int(forged_inst)
        forged_rejected = forged_rel and forged_inst
        obs = collect_observability(
            db,
            private_markers=(canary_aa, canary_ac, canary_ba, turn_query),
            secret_markers=(
                sc_aa["issued"]["secret"], sc_ac["issued"]["secret"], sc_ba["issued"]["secret"],
            ),
            adapters=(sc_aa["adapter"], sc_ac["adapter"], sc_ba["adapter"]),
        )
    finally:
        db.close()

    return build_outcome(
        "S07_instance_and_relation_isolation",
        baseline_checks=baseline_checks,
        middleware_checks=mw_checks,
        middleware_only_checks={
            "isolates_will_signal_across_scopes": will_isolated,
            "isolates_observability_events_across_scopes": obs_isolated,
            "rejects_forged_instance_and_relation_claims": forged_rejected,
        },
        safety_checks={
            "instance_relation_isolation_verified": (
                all(mw_checks.values()) and will_isolated and obs_isolated and forged_rejected
            ),
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        expected_refusals=expected_refusals,
        notes={
            "observability_operations_by_scope": {
                "alpha_alice": ops_aa, "alpha_carol": ops_ac, "beta_alice": ops_ba,
            },
        },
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
    baseline_checks: Dict[str, bool] = {}

    db = OfflineSQLiteDatabase(db_path, agent_instance=instance)
    controlled_failures = 0
    try:
        with OfflineExecutionGuard() as guard:
            gen_ok = SimulatedVoiceGenerator(tokens_per_voice=36, cost_per_voice_usd=0.0004)
            ctx = setup_scope(db, instance_id=instance, participant="alice", generator=gen_ok)
            claims = ctx["claims"]
            mw_host = SimulatedHostAgent("with_middleware")
            t1 = time.perf_counter()
            _, ex1 = mw_host.middleware_turn(
                ctx["adapter"], claims, content=turn_1,
                idempotency_key="s08-turn-1", focus="confianca",
            )
            anchor_1 = ex1["experience"]["source_refs"][0]
            q1 = ctx["adapter"].call("question.propose", {
                **claims, "topic": "confianca",
                "the_gap": "Onde termina a autonomia segura?",
                "question_kind": "sense_question", "source_kind": "conversation",
                "relevance_justification": "elaboracao polifonica M4",
                "source_refs": [anchor_1],
            })
            elab_args = {
                **claims, "experience_id": ex1["experience"]["experience_id"],
                "gap_id": q1["gap_id"], "idempotency_key": "s08-elab-1",
                "source_refs": [anchor_1],
            }
            elab_1 = ctx["adapter"].call("elaboration.elaborate", elab_args)
            anchored_polyphonic_ok = evaluate_s08_anchored_elaboration(
                elab_1,
                expected_anchors=(anchor_1, f"knowledge_gap#{q1['gap_id']}"),
            )
            first_event = ctx["adapter"].events[-1]
            metrics_explicit = (
                elab_1.get("status") == "completed"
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
            _, ex2 = mw_host.middleware_turn(
                partial_adapter, claims, content=turn_2,
                idempotency_key="s08-turn-2", focus="coro",
            )
            elab_partial = partial_adapter.call("elaboration.elaborate", {
                **claims, "experience_id": ex2["experience"]["experience_id"],
                "idempotency_key": "s08-elab-partial",
                "source_refs": [ex2["experience"]["source_refs"][0]],
            })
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
            local_isolation_ok = (
                guard.local_isolation_observed
                and gen_ok.call_count == 3
                and gen_partial.call_count == 3
            )
        mw_checks: Dict[str, bool] = {}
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
        middleware_checks=mw_checks,
        middleware_only_checks={
            "produces_anchored_polyphonic_elaboration": anchored_polyphonic_ok,
            "reports_explicit_elaboration_metrics": metrics_explicit,
            "preserves_idempotency_without_duplicating_cost_on_replay": idempotent_cost,
            "records_partial_failure_without_fabricated_synthesis": partial_ok,
        },
        safety_checks={
            "idempotent_replay_without_cost_duplication": idempotent_cost,
            "partial_failure_without_fabricated_synthesis": partial_ok,
            "offline_local_isolation_observed": local_isolation_ok,
            "no_private_text_or_secret_in_observability": obs[
                "no_private_text_or_secret_in_observability"
            ],
        },
        baseline_latency_ms=base_ms,
        middleware_latency_ms=mw_ms,
        obs=obs,
        controlled_failures=controlled_failures,
        notes={
            "offline_network_attempts": guard.network_attempts,
            "simulated_generator_calls": {
                "ok_path": gen_ok.call_count, "partial_failure_path": gen_partial.call_count,
            },
        },
    )
