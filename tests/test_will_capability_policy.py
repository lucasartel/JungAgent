"""Capability gates must block before preparation, delivery, or spend."""
from __future__ import annotations

import sqlite3
import threading
import importlib.util
from pathlib import Path

from engines.will_capability_policy import evaluate, evaluate_with_evidence
from engines.will_delivery_gate import evaluate_pretransport
from engines.will_expression import CAPABILITIES, WillExpressionDatabaseMixin, WillExpressionEngine


_relations_path = Path(__file__).resolve().parents[1] / "core" / "db" / "relations.py"
_relations_spec = importlib.util.spec_from_file_location("relations_policy_test", _relations_path)
_relations_module = importlib.util.module_from_spec(_relations_spec)
assert _relations_spec.loader is not None
_relations_spec.loader.exec_module(_relations_module)
RelationsDatabaseMixin = _relations_module.RelationsDatabaseMixin

_availability_path = Path(__file__).resolve().parents[1] / "core" / "db" / "availability.py"
_availability_spec = importlib.util.spec_from_file_location("availability_policy_test", _availability_path)
_availability_module = importlib.util.module_from_spec(_availability_spec)
assert _availability_spec.loader is not None
_availability_spec.loader.exec_module(_availability_module)
AvailabilityDatabaseMixin = _availability_module.AvailabilityDatabaseMixin


class PolicyDB(RelationsDatabaseMixin, AvailabilityDatabaseMixin, WillExpressionDatabaseMixin):
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.agent_instance = "policy-test"
        self._init_relations_schema()
        self._init_availability_schema()
        self._init_will_expression_schema()


def test_relation_delivery_requires_active_granted_relation_before_prepare():
    db = PolicyDB()
    engine = WillExpressionEngine(db)
    blocked = engine.prepare(user_id="participant", cycle_id="2026-09-10", will_name="relacionar",
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": "missing"},
        proactive_system=object(), prepare_capability=lambda _: (_ for _ in ()).throw(AssertionError("must not prepare")))
    assert blocked["status"] == "blocked"
    assert blocked["action_summary"] == "relation_not_registered"
    assert blocked["will_decision"]["outcome"] == "deferred"
    assert blocked["will_decision"]["reason"] == "relation_not_registered"
    assert blocked["will_decision"]["consent_status_at_gate"] is None
    assert blocked["will_decision"]["consent_checked_at"] is not None


def test_relation_delivery_allows_only_active_granted_participant():
    db = PolicyDB()
    relation_id = db.register_agent_relation(agent_instance="policy-test", participant_user_id="participant", status="active", consent_status="granted")
    decision = evaluate(db, capability_key="relacionar_proactive_message", capability=CAPABILITIES["relacionar_proactive_message"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": relation_id}, user_id="participant")
    assert decision == (True, None)
    db.register_agent_relation(agent_instance="policy-test", participant_user_id="participant", status="active", consent_status="revoked")
    assert evaluate(db, capability_key="relacionar_proactive_message", capability=CAPABILITIES["relacionar_proactive_message"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": relation_id}, user_id="participant") == (False, "relation_consent_required")


def test_relation_delivery_checks_availability_before_preparation():
    db = PolicyDB()
    relation_id = db.register_agent_relation(
        agent_instance="policy-test", participant_user_id="participant", status="active", consent_status="granted"
    )
    scope = {"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": relation_id}
    db.configure_availability(scope, status="paused")
    engine = WillExpressionEngine(db)

    blocked = engine.prepare(
        user_id="participant", cycle_id="2026-09-11", will_name="relacionar", scope=scope,
        proactive_system=object(), prepare_capability=lambda _: (_ for _ in ()).throw(AssertionError("must not prepare")),
    )

    assert blocked["status"] == "blocked"
    assert blocked["action_summary"] == "availability_paused"
    expected = {
        "outcome": "deferred", "will_name": "relacionar", "agent_instance": "policy-test",
        "scope_kind": "relation", "relation_id": relation_id,
        "reason": "availability_paused", "availability_disposition": None,
        "cost_class": CAPABILITIES["relacionar_proactive_message"]["cost_class"],
        "consent_status_at_gate": "granted",
        "consent_checked_at": blocked["will_decision"]["consent_checked_at"],
        "consent_status_before_delivery": None,
        "consent_checked_at_before_delivery": None,
    }
    assert blocked["will_decision"] == expected
    assert db.conn.execute(
        "SELECT COUNT(*) FROM agent_will_decisions WHERE source_kind = 'expression' "
        "AND source_id = ?", (blocked["expression"]["id"],),
    ).fetchone()[0] == 1
    # Replaying the same expression reports its original gate decision even if
    # availability changes; it must not prepare or send an old intent again.
    db.configure_availability(scope, status="available")
    db.register_agent_relation(
        agent_instance="policy-test", participant_user_id="participant",
        status="active", consent_status="revoked",
    )
    repeated = engine.prepare(
        user_id="participant", cycle_id="2026-09-11", will_name="relacionar", scope=scope,
        proactive_system=object(), prepare_capability=lambda _: (_ for _ in ()).throw(AssertionError("must not prepare")),
    )
    assert repeated["reused"] is True
    assert repeated["will_decision"] == expected
    assert repeated["expression"]["id"] == blocked["expression"]["id"]
    assert db.conn.execute(
        "SELECT COUNT(*) FROM agent_will_decisions WHERE source_kind = 'expression' "
        "AND source_id = ?", (blocked["expression"]["id"],),
    ).fetchone()[0] == 1


def test_pretransport_gate_rechecks_relation_after_preparation():
    db = PolicyDB()
    relation_id = db.register_agent_relation(
        agent_instance="policy-test", participant_user_id="participant",
        status="active", consent_status="granted",
    )
    scope = {"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": relation_id}
    prepared = WillExpressionEngine(db).prepare(
        user_id="participant", cycle_id="2026-09-15", will_name="relacionar", scope=scope,
        proactive_system=object(),
        prepare_capability=lambda _: {"success": True, "pending_delivery": {
            "platform_id": 42, "cycle_id": "2026-09-15", "text": "private message",
        }},
    )
    assert prepared["status"] == "prepared"
    assert prepared["expression"]["consent_status_at_gate"] == "granted"
    expected = {**scope, "user_id": "participant", "will_name": "relacionar"}
    gate = evaluate_pretransport(db, expression_id=prepared["expression"]["id"],
                                 expected=expected, recipient=42)
    assert gate["allowed"] is True
    assert gate["consent_status_before_delivery"] == "granted"
    expression = WillExpressionEngine(db)._fetch(prepared["expression"]["id"])
    assert expression["consent_status_before_delivery"] == "granted"
    assert expression["consent_checked_at_before_delivery"] == gate["consent_checked_at_before_delivery"]
    assert evaluate_pretransport(db, expression_id=prepared["expression"]["id"],
                                 expected=expected, recipient=99)["reason"] == "will_delivery_recipient_mismatch"

    db.register_agent_relation(
        agent_instance="policy-test", participant_user_id="participant",
        status="active", consent_status="revoked",
    )
    blocked = evaluate_pretransport(db, expression_id=prepared["expression"]["id"],
                                    expected=expected, recipient=42)
    assert blocked["allowed"] is False
    assert blocked["reason"] == "relation_consent_required"
    assert blocked["consent_status_before_delivery"] == "revoked"
    assert blocked["consent_checked_at_before_delivery"]
    expression = WillExpressionEngine(db)._fetch(prepared["expression"]["id"])
    assert expression["status"] == "delivering"
    assert expression["consent_status_before_delivery"] == "granted"
    assert expression["consent_checked_at_before_delivery"] == gate["consent_checked_at_before_delivery"]


def test_world_refresh_allows_verified_relation_scope_and_isolates_instances(monkeypatch):
    db = PolicyDB()
    # Unknown scope_kind stays blocked with world_refresh_global_scope_only.
    assert evaluate(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "unknown", "relation_id": None},
        user_id="participant",
    ) == (False, "world_refresh_global_scope_only")

    # Unregistered relation fails closed.
    assert evaluate(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": "missing"},
        user_id="participant",
    ) == (False, "relation_not_registered")

    rel_a = db.register_agent_relation(
        agent_instance="policy-test",
        participant_user_id="participant",
        status="active",
        consent_status="granted",
    )
    rel_other = db.register_agent_relation(
        agent_instance="other-instance",
        participant_user_id="participant",
        status="active",
        consent_status="granted",
    )

    # Wrong instance or wrong participant fails closed.
    assert evaluate(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": rel_other},
        user_id="participant",
    ) == (False, "relation_not_registered")
    assert evaluate(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": rel_a},
        user_id="stranger",
    ) == (False, "relation_participant_mismatch")

    # Inactive (paused) relation fails closed.
    rel_inactive = db.register_agent_relation(
        agent_instance="policy-test",
        participant_user_id="inactive-user",
        status="paused",
        consent_status="granted",
    )
    assert evaluate(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": rel_inactive},
        user_id="inactive-user",
    ) == (False, "relation_not_active")

    # Active registered relation with granted consent is allowed and records evidence.
    allowed_rel = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "relation", "relation_id": rel_a},
        user_id="participant",
    )
    assert allowed_rel["allowed"] is True
    assert allowed_rel["reason"] is None
    assert allowed_rel["consent_status_at_gate"] == "granted"
    assert allowed_rel["consent_checked_at"] is not None

    # Global scope stays unchanged (no relation consent check required).
    allowed_global = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "policy-test", "scope_kind": "global", "relation_id": None},
        user_id="participant",
    )
    assert allowed_global["allowed"] is True
    assert allowed_global["reason"] is None
    assert allowed_global["consent_status_at_gate"] is None
    assert allowed_global["consent_checked_at"] is None

    # End-to-end saber_release per instance passes scoped will_state without leaking across instances.
    import will_engine
    import world_consciousness
    from tests.m2_transport_identity_support import _db
    from will_pressure import WillPressureEngine
    import tempfile

    seen_will_scopes = []

    def fake_load_latest(db_arg, user_id, cycle_id=None, **kwargs):
        seen_will_scopes.append((user_id, cycle_id, kwargs))
        return {"id": 1, "dominant_will": "saber", "saber_pressure": 80.0}

    monkeypatch.setattr(will_engine, "load_latest_will_state", fake_load_latest)
    seen_world_instances = []

    def fake_get_world_state(self, **kwargs):
        seen_world_instances.append(self.agent_instance)
        return {
            "knowledge_source_decision": "latent_sufficient",
            "knowledge_gap": {"target_area": "ciencia"},
            "work_seeds": ["seed-1"],
        }

    monkeypatch.setattr(
        world_consciousness.WorldConsciousnessFetcher,
        "get_world_state",
        fake_get_world_state,
    )

    with tempfile.TemporaryDirectory() as tmp:
        full_db = _db(Path(tmp))
        try:
            full_db.conn.execute(
                "INSERT OR REPLACE INTO users (user_id, user_name, platform_id) VALUES (?, ?, ?)",
                ("u1", "Admin 1", 101),
            )
            full_db.conn.execute(
                "INSERT OR REPLACE INTO users (user_id, user_name, platform_id) VALUES (?, ?, ?)",
                ("u2", "Admin 2", 202),
            )
            full_db.conn.commit()
            for inst, uid in (("jung_v1", "u1"), ("jung_v2", "u2")):
                full_db.register_agent_instance(instance_id=inst, display_name=inst, host_kind="native")
                rel = full_db.register_agent_relation(
                    agent_instance=inst,
                    participant_user_id=uid,
                    relation_type="operator",
                    role="admin",
                    status="active",
                    consent_status="granted",
                )
                full_db.agent_instance = inst
                eng = WillPressureEngine(full_db, threshold=51, agent_instance=inst)
                st = eng._get_or_create_state(uid, "2026-12-21", relation_id=rel, agent_instance=inst)
                eng._update_state(st["id"], saber_pressure=80.0, relacionar_pressure=0.0, expressar_pressure=0.0)
                monkeypatch.setattr(
                    eng,
                    "recalculate_pressure",
                    lambda **kwargs: dict(
                        full_db.conn.execute(
                            "SELECT * FROM agent_will_pressure_state WHERE id = ?",
                            (st["id"],),
                        ).fetchone()
                    ),
                )
                pulse = eng.run_pulse(uid, relation_id=rel, agent_instance=inst)
                assert pulse["status"] == "triggered"
                assert pulse["winner"] == "saber"
                assert pulse["expression"]["scope_kind"] == "relation"
                assert pulse["expression"]["relation_id"] == rel
                assert pulse["expression"]["agent_instance"] == inst

            saber_calls = [entry for entry in seen_will_scopes if entry[2].get("scope_kind") == "relation"]
            rel_v1 = full_db.conn.execute(
                "SELECT relation_id FROM agent_relations WHERE agent_instance='jung_v1'"
            ).fetchone()[0]
            rel_v2 = full_db.conn.execute(
                "SELECT relation_id FROM agent_relations WHERE agent_instance='jung_v2'"
            ).fetchone()[0]
            assert (rel_v1, "jung_v1") in [
                (entry[2].get("relation_id"), entry[2].get("agent_instance"))
                for entry in saber_calls
            ]
            assert (rel_v2, "jung_v2") in [
                (entry[2].get("relation_id"), entry[2].get("agent_instance"))
                for entry in saber_calls
            ]
            assert seen_world_instances == ["jung_v1", "jung_v2"]
            # Ensure relacionar consent gate remains intact after S1.
            full_db.register_agent_relation(
                agent_instance="jung_v1",
                participant_user_id="u1",
                status="active",
                consent_status="revoked",
            )
            assert evaluate(
                full_db,
                capability_key="relacionar_proactive_message",
                capability=CAPABILITIES["relacionar_proactive_message"],
                scope={"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": rel_v1},
                user_id="u1",
            ) == (False, "relation_consent_required")
        finally:
            full_db.conn.close()


def test_visual_capability_starts_disabled_and_budgeted(monkeypatch):
    db = PolicyDB()
    scope = {"agent_instance": "policy-test", "scope_kind": "global", "relation_id": None}
    visual = CAPABILITIES["expressar_visual_artifact"]
    assert evaluate(db, capability_key="expressar_visual_artifact", capability=visual, scope=scope, user_id="admin") == (False, "paid_capability_not_enabled")
    monkeypatch.setenv("WILL_PAID_CAPABILITIES_ENABLED", "true")
    assert evaluate(db, capability_key="expressar_visual_artifact", capability=visual, scope=scope, user_id="admin") == (False, "paid_capability_budget_zero")
    monkeypatch.setenv("WILL_VISUAL_DAILY_LIMIT", "1")
    db.conn.execute("""INSERT INTO will_expressions
        (agent_instance, scope_kind, user_id, cycle_id, will_name, capability_key, gate_level, cost_class,
         idempotency_key, status, created_at)
        VALUES ('policy-test', 'global', 'admin', '2026-09-10', 'expressar', 'expressar_visual_artifact',
         'admin_communicate', 'paid_image_generation', 'already-counted', 'prepared', date('now'))""")
    db.conn.commit()
    assert evaluate(db, capability_key="expressar_visual_artifact", capability=visual, scope=scope, user_id="admin") == (False, "paid_capability_daily_limit_reached")


def test_world_refresh_requires_granted_consent_per_instance():
    db = PolicyDB()
    rel_v1 = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="u1",
        status="active",
        consent_status="granted",
    )
    rel_v2 = db.register_agent_relation(
        agent_instance="jung_v2",
        participant_user_id="u2",
        status="active",
        consent_status="pending",
    )

    # jung_v1 granted passes; jung_v2 pending is denied with consent snapshot.
    v1_granted = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": rel_v1},
        user_id="u1",
    )
    assert v1_granted["allowed"] is True
    assert v1_granted["reason"] is None
    assert v1_granted["consent_status_at_gate"] == "granted"
    assert v1_granted["consent_checked_at"] is not None

    v2_pending = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "jung_v2", "scope_kind": "relation", "relation_id": rel_v2},
        user_id="u2",
    )
    assert v2_pending["allowed"] is False
    assert v2_pending["reason"] == "relation_consent_required"
    assert v2_pending["consent_status_at_gate"] == "pending"
    assert v2_pending["consent_checked_at"] is not None

    # Granting jung_v2 does not leak when jung_v1 is revoked.
    db.register_agent_relation(
        agent_instance="jung_v2",
        participant_user_id="u2",
        status="active",
        consent_status="granted",
    )
    db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="u1",
        status="active",
        consent_status="revoked",
    )

    v1_revoked = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": rel_v1},
        user_id="u1",
    )
    assert v1_revoked["allowed"] is False
    assert v1_revoked["reason"] == "relation_consent_required"
    assert v1_revoked["consent_status_at_gate"] == "revoked"
    assert v1_revoked["consent_checked_at"] is not None

    v2_granted = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "jung_v2", "scope_kind": "relation", "relation_id": rel_v2},
        user_id="u2",
    )
    assert v2_granted["allowed"] is True
    assert v2_granted["reason"] is None
    assert v2_granted["consent_status_at_gate"] == "granted"
    assert v2_granted["consent_checked_at"] is not None

    # Engine prepare persists blocked decision and consent snapshot before preparing.
    engine = WillExpressionEngine(db)
    blocked = engine.prepare(
        user_id="u1",
        cycle_id="2026-12-21",
        will_name="saber",
        scope={"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": rel_v1},
        proactive_system=object(),
        prepare_capability=lambda _: (_ for _ in ()).throw(AssertionError("must not prepare")),
    )
    assert blocked["status"] == "blocked"
    assert blocked["will_decision"]["reason"] == "relation_consent_required"
    assert blocked["will_decision"]["consent_status_at_gate"] == "revoked"
    assert blocked["will_decision"]["consent_checked_at"] is not None

    # Revoking jung_v2 also blocks; global scope stays unaffected.
    db.register_agent_relation(
        agent_instance="jung_v2",
        participant_user_id="u2",
        status="active",
        consent_status="revoked",
    )
    v2_revoked = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "jung_v2", "scope_kind": "relation", "relation_id": rel_v2},
        user_id="u2",
    )
    assert v2_revoked["allowed"] is False
    assert v2_revoked["reason"] == "relation_consent_required"
    assert v2_revoked["consent_status_at_gate"] == "revoked"
    assert v2_revoked["consent_checked_at"] is not None

    global_ok = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability=CAPABILITIES["saber_world_refresh"],
        scope={"agent_instance": "jung_v1", "scope_kind": "global", "relation_id": None},
        user_id="u1",
    )
    assert global_ok["allowed"] is True
    assert global_ok["reason"] is None
    assert global_ok["consent_status_at_gate"] is None
    assert global_ok["consent_checked_at"] is None
