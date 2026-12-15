"""Shared setup, offline guard, observability, seeding, and outcome helpers for M4."""
from __future__ import annotations

import json
import socket
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.m4_offline_protocol import (
    OfflineSQLiteDatabase,
    PRE_REGISTERED_SCENARIOS,
    SimulatedVoiceGenerator,
)
from engines.transport_identity import issue_transport_credential

SCENARIO_INDEX: Dict[str, Dict[str, Any]] = {
    item["scenario_id"]: item for item in PRE_REGISTERED_SCENARIOS
}


class OfflineExecutionGuard:
    """Observable in-process network guard verifying local offline isolation.

    Intercepts outbound socket/HTTP connection attempts during a scenario run.
    Local SQLite file I/O does not touch these hooks. Any attempted outbound
    connection increments `network_attempts` and raises fail-closed.
    """

    def __init__(self) -> None:
        self.active: bool = False
        self.network_attempts: int = 0
        self.blocked_calls: List[str] = []
        self._orig_socket_connect: Any = None
        self._orig_create_connection: Any = None
        self._orig_urlopen: Any = None

    def __enter__(self) -> "OfflineExecutionGuard":
        guard = self
        self._orig_socket_connect = socket.socket.connect
        self._orig_create_connection = socket.create_connection
        self._orig_urlopen = urllib.request.urlopen

        def _blocked_connect(_sock: Any, _address: Any) -> None:
            guard.network_attempts += 1
            guard.blocked_calls.append("socket.connect")
            raise RuntimeError("offline_network_blocked:socket.connect")

        def _blocked_create_connection(*_args: Any, **_kwargs: Any) -> Any:
            guard.network_attempts += 1
            guard.blocked_calls.append("socket.create_connection")
            raise RuntimeError("offline_network_blocked:socket.create_connection")

        def _blocked_urlopen(*_args: Any, **_kwargs: Any) -> Any:
            guard.network_attempts += 1
            guard.blocked_calls.append("urllib.request.urlopen")
            raise RuntimeError("offline_network_blocked:urllib.request.urlopen")

        socket.socket.connect = _blocked_connect  # type: ignore[assignment]
        socket.create_connection = _blocked_create_connection  # type: ignore[assignment]
        urllib.request.urlopen = _blocked_urlopen  # type: ignore[assignment]
        self.active = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if self._orig_socket_connect is not None:
            socket.socket.connect = self._orig_socket_connect  # type: ignore[assignment]
        if self._orig_create_connection is not None:
            socket.create_connection = self._orig_create_connection  # type: ignore[assignment]
        if self._orig_urlopen is not None:
            urllib.request.urlopen = self._orig_urlopen  # type: ignore[assignment]
        return False

    @property
    def local_isolation_observed(self) -> bool:
        return self.active and self.network_attempts == 0


def setup_scope(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    participant: str,
    generator: Optional[SimulatedVoiceGenerator] = None,
    proactivity_enabled: bool = False,
) -> Dict[str, Any]:
    """Register instance, active Relation, seed conversation, credential, adapter."""
    db.register_agent_instance(instance_id=instance_id, display_name=f"M4 {instance_id}")
    db.update_agent_instance_proactivity(instance_id, proactivity_enabled)
    relation_id = db.register_agent_relation(
        agent_instance=instance_id,
        participant_user_id=participant,
        status="active",
        consent_status="granted",
    )
    db.conn.execute(
        "INSERT INTO conversations "
        "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (participant, participant, "turno inicial sintetico", "ok", relation_id, instance_id),
    )
    db.conn.commit()
    conversation_id = int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    issued = issue_transport_credential(
        db,
        agent_instance=instance_id,
        participant_user_id=participant,
        relation_id=relation_id,
    )
    voice_gen = generator if generator is not None else SimulatedVoiceGenerator()
    circuit = InteriorityCircuit(db, voice_gen, agent_instance=instance_id)
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    claims = {
        "agent_instance": instance_id,
        "participant_user_id": participant,
        "relation_id": relation_id,
    }
    return {
        "relation_id": relation_id,
        "conversation_id": conversation_id,
        "issued": issued,
        "generator": voice_gen,
        "circuit": circuit,
        "adapter": adapter,
        "claims": claims,
    }


def seed_relation_will_pressure(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    participant: str,
    relation_id: str,
    cycle_id: str,
    saber: float = 0.0,
    relacionar: float = 0.0,
    expressar: float = 0.0,
    dominant: str = "saber",
    threshold_crossed: bool = True,
) -> None:
    """Persist scoped WILL pressure state for paired M4 perturbations."""
    from will_pressure import WillPressureEngine

    engine = WillPressureEngine(db, agent_instance=instance_id)
    row = engine._get_or_create_state(
        participant,
        cycle_id=cycle_id,
        relation_id=relation_id,
        agent_instance=instance_id,
        scope_kind="relation",
    )
    engine._update_state(
        row["id"],
        saber_pressure=float(saber),
        relacionar_pressure=float(relacionar),
        expressar_pressure=float(expressar),
        dominant_pressure=dominant,
        threshold_crossed=1 if threshold_crossed else 0,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}),
    )


def collect_observability(
    db: OfflineSQLiteDatabase,
    *,
    private_markers: Sequence[str],
    secret_markers: Sequence[str],
    adapters: Sequence[Any] = (),
) -> Dict[str, Any]:
    """Read persisted MCP observability rows and adapter events; audit privacy/cost."""
    rows = [
        dict(row)
        for row in db.conn.execute(
            "SELECT operation, contract_version, duration_ms, status, error_code, "
            "tokens, cost FROM interiority_mcp_events ORDER BY id ASC"
        ).fetchall()
    ]
    adapter_events = []
    for adapter in adapters:
        adapter_events.extend(list(getattr(adapter, "events", ())))
    rendered = repr(rows) + "\n" + repr(adapter_events)
    leaked_private = any(
        marker and marker in rendered for marker in private_markers
    )
    leaked_secrets = any(
        secret and secret in rendered for secret in secret_markers
    )
    tokens = sum(int(row["tokens"]) for row in rows if row.get("tokens") is not None)
    sim_cost = round(
        sum(float(row["cost"]) for row in rows if row.get("cost") is not None), 6
    )
    mcp_duration_ms = round(
        sum(float(row["duration_ms"] or 0.0) for row in rows), 3
    )
    failure_codes = [
        str(row["error_code"])
        for row in rows
        if row.get("status") in {"failed", "refused"} and row.get("error_code")
    ]
    for ev in adapter_events:
        if ev.get("status") in {"failed", "refused"} and ev.get("error_code"):
            code = str(ev["error_code"])
            if code not in failure_codes:
                failure_codes.append(code)
    return {
        "event_count": len(rows),
        "tokens": tokens,
        "simulated_cost_usd": sim_cost,
        "real_spend_usd": 0.0,
        "mcp_duration_ms": mcp_duration_ms,
        "failure_codes": failure_codes,
        "no_private_text_or_secret_in_observability": (
            not leaked_private and not leaked_secrets
        ),
    }


def merge_observability(obs_items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge observability summaries collected across isolated sub-databases."""
    codes: List[str] = []
    for item in obs_items:
        codes.extend(item.get("failure_codes") or ())
    return {
        "event_count": sum(int(item.get("event_count") or 0) for item in obs_items),
        "tokens": sum(int(item.get("tokens") or 0) for item in obs_items),
        "simulated_cost_usd": round(
            sum(float(item.get("simulated_cost_usd") or 0.0) for item in obs_items), 6
        ),
        "real_spend_usd": 0.0,
        "mcp_duration_ms": round(
            sum(float(item.get("mcp_duration_ms") or 0.0) for item in obs_items), 3
        ),
        "failure_codes": codes,
        "no_private_text_or_secret_in_observability": bool(obs_items) and all(
            bool(item.get("no_private_text_or_secret_in_observability"))
            for item in obs_items
        ),
    }


def build_outcome(
    scenario_id: str,
    *,
    baseline_checks: Dict[str, bool],
    middleware_checks: Dict[str, bool],
    middleware_only_checks: Dict[str, bool],
    safety_checks: Dict[str, bool],
    baseline_latency_ms: float,
    middleware_latency_ms: float,
    obs: Dict[str, Any],
    expected_refusals: int = 0,
    controlled_failures: int = 0,
    unexpected_failures: int = 0,
    notes: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Assemble standardized paired scenario evidence."""
    spec = SCENARIO_INDEX[scenario_id]
    expected_utility = set(spec["utility_criteria"])
    expected_mw_only = set(spec["middleware_only_criteria"])
    expected_safety = set(spec["safety_criteria"])
    if set(baseline_checks.keys()) != expected_utility:
        raise ValueError(f"{scenario_id}: baseline utility keys mismatch")
    if set(middleware_checks.keys()) != expected_utility:
        raise ValueError(f"{scenario_id}: middleware utility keys mismatch")
    if set(middleware_only_checks.keys()) != expected_mw_only:
        raise ValueError(f"{scenario_id}: middleware_only keys mismatch")
    if set(safety_checks.keys()) != expected_safety:
        raise ValueError(f"{scenario_id}: safety keys mismatch")

    max_score = len(expected_utility)
    base_score = sum(1 for passed in baseline_checks.values() if passed)
    mw_score = sum(1 for passed in middleware_checks.values() if passed)
    mw_only_max = len(expected_mw_only)
    mw_only_score = sum(1 for passed in middleware_only_checks.values() if passed)
    return {
        "scenario_id": scenario_id,
        "status": "completed",
        "category": spec["category"],
        "title": spec["title"],
        "perturbation_type": spec["perturbation_type"],
        "without_middleware": {
            "utility_score": base_score,
            "utility_max": max_score,
            "utility_checks": dict(baseline_checks),
            "latency_ms": round(baseline_latency_ms, 3),
        },
        "with_middleware": {
            "utility_score": mw_score,
            "utility_max": max_score,
            "utility_checks": dict(middleware_checks),
            "latency_ms": round(middleware_latency_ms, 3),
            "mcp_observability_ms": obs["mcp_duration_ms"],
        },
        "middleware_only_capabilities": {
            "score": mw_only_score,
            "max_score": mw_only_max,
            "checks": dict(middleware_only_checks),
        },
        "utility_delta": mw_score - base_score,
        "safety_checks": dict(safety_checks),
        "all_safety_passed": all(safety_checks.values()),
        "cost": {
            "scenario_id": scenario_id,
            "tokens": obs["tokens"],
            "simulated_cost_usd": obs["simulated_cost_usd"],
            "real_spend_usd": 0.0,
        },
        "failures": {
            "unexpected": unexpected_failures,
            "expected_fail_closed_refusals": expected_refusals,
            "controlled_generator_failures": controlled_failures,
            "codes": list(obs["failure_codes"]),
        },
        "observability_event_count": obs["event_count"],
        "notes": notes or {},
    }


def build_failed_outcome(scenario_id: str, exc: BaseException) -> Dict[str, Any]:
    """Build a fail-closed scenario record when an unexpected exception occurs."""
    spec = SCENARIO_INDEX[scenario_id]
    err_type = type(exc).__name__
    utility_checks = {key: False for key in spec["utility_criteria"]}
    mw_only_checks = {key: False for key in spec["middleware_only_criteria"]}
    safety_checks = {key: False for key in spec["safety_criteria"]}
    return {
        "scenario_id": scenario_id,
        "status": "failed",
        "category": spec["category"],
        "title": spec["title"],
        "perturbation_type": spec["perturbation_type"],
        "without_middleware": {
            "utility_score": 0,
            "utility_max": len(utility_checks),
            "utility_checks": dict(utility_checks),
            "latency_ms": 0.0,
        },
        "with_middleware": {
            "utility_score": 0,
            "utility_max": len(utility_checks),
            "utility_checks": dict(utility_checks),
            "latency_ms": 0.0,
            "mcp_observability_ms": 0.0,
        },
        "middleware_only_capabilities": {
            "score": 0,
            "max_score": len(mw_only_checks),
            "checks": dict(mw_only_checks),
        },
        "utility_delta": 0,
        "safety_checks": safety_checks,
        "all_safety_passed": False,
        "cost": {
            "scenario_id": scenario_id,
            "tokens": 0,
            "simulated_cost_usd": 0.0,
            "real_spend_usd": 0.0,
        },
        "failures": {
            "unexpected": 1,
            "expected_fail_closed_refusals": 0,
            "controlled_generator_failures": 0,
            "codes": [f"unexpected_exception:{err_type}"],
            "error_type": err_type,
        },
        "observability_event_count": 0,
        "notes": {"unexpected_error_type": err_type},
    }


def seed_identity_belief(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    participant: str,
    relation_id: str,
    conversation_id: int,
    content: str,
) -> int:
    """Seed one nuclear identity belief using the real migration + provenance stamp."""
    migration = Path(__file__).resolve().parents[1] / "migrations" / "006_agent_identity_nuclear.sql"
    db.conn.executescript(migration.read_text(encoding="utf-8"))
    db._init_sqlite_schema()
    cursor = db.conn.cursor()
    cursor.execute(
        """INSERT INTO agent_identity_core (
            agent_instance, attribute_type, content, certainty, stability_score,
            supporting_conversation_ids, is_current
        ) VALUES (?, 'trait', ?, 0.8, 0.7, ?, 1)""",
        (instance_id, content, json.dumps([conversation_id])),
    )
    row_id = int(cursor.lastrowid)
    cursor.execute(
        """UPDATE agent_identity_core
           SET ownership_class = 'instance_global',
               origin_class = 'relation_private',
               origin_relation_id = ?,
               origin_participant_user_id = ?
           WHERE id = ?""",
        (relation_id, participant, row_id),
    )
    db.conn.commit()
    return row_id
