"""Tests for instance-scoped WILL pulse scheduler (F1.3)."""
from __future__ import annotations

import ast
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from engines.will_pulse_scheduler_instances import (
    _claim_lease,
    _release_lease,
    ensure_will_pulse_scheduler_schema,
    resolve_primary_relation,
    scheduled_instance_ids,
    sync_scheduled_will_pulses,
)
from tests.m2_transport_identity_support import _db
from will_pressure import WillPressureEngine

ROOT = Path(__file__).resolve().parents[1]
CYCLE = "2026-12-20"


def _seed_instance(db, instance_id: str, *, proactivity: bool = False, status: str = "active"):
    db.register_agent_instance(
        instance_id=instance_id,
        display_name=instance_id,
        host_kind="openbot" if "openbot" in instance_id else "native",
    )
    if proactivity:
        db.update_agent_instance_proactivity(instance_id, True)
    if status != "active":
        db.update_agent_instance_status(instance_id, status)


def _seed_user(db, user_id: str, platform_id: str):
    db.conn.execute(
        """INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id)
           VALUES (?, ?, 'openbot', ?)""",
        (user_id, user_id, platform_id),
    )
    db.conn.commit()


def _seed_relation(
    db,
    instance_id: str,
    participant: str,
    *,
    relation_type: str = "operator",
    role: str | None = "admin",
    status: str = "active",
    consent_status: str = "granted",
):
    return db.register_agent_relation(
        agent_instance=instance_id,
        participant_user_id=participant,
        relation_type=relation_type,
        role=role,
        status=status,
        consent_status=consent_status,
    )


def _seed_high_pressure(
    db, *, instance_id: str, user_id: str, relation_id: str, will_name: str = "relacionar"
):
    from engines.instance_consciousness_scheduler import _InstanceDatabaseView

    engine = WillPressureEngine(_InstanceDatabaseView(db, instance_id), agent_instance=instance_id)
    state = engine._get_or_create_state(
        user_id=user_id,
        cycle_id=CYCLE,
        relation_id=relation_id,
        agent_instance=instance_id,
        scope_kind="relation",
    )
    pressures = {"saber": 10.0, "relacionar": 10.0, "expressar": 10.0}
    pressures[will_name] = 90.0
    engine._update_state(
        state["id"],
        saber_pressure=pressures["saber"],
        relacionar_pressure=pressures["relacionar"],
        expressar_pressure=pressures["expressar"],
        dominant_pressure=will_name,
        threshold_crossed=1,
    )


def test_scheduled_instance_ids_requires_active_and_proactivity_opt_in(tmp_path):
    db = _db(tmp_path)
    _seed_instance(db, "jung_v1", proactivity=False)
    _seed_instance(db, "jung_openbot", proactivity=True)
    _seed_instance(db, "paused_inst", proactivity=True, status="paused")
    assert scheduled_instance_ids(db) == ["jung_openbot"]


def test_master_switch_off_skips_everything_without_leases_or_outbox(tmp_path):
    db = _db(tmp_path)
    _seed_instance(db, "jung_v1", proactivity=True)
    _seed_relation(db, "jung_v1", "lucas-v1", relation_type="operator", role="admin")
    called = []

    outcomes = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: False,
        engine_factory=lambda scoped_db, inst: called.append(inst),
    )
    assert outcomes == []
    assert called == []
    tables = {
        row[0]
        for row in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert "will_pulse_scheduler_leases" not in tables
    assert "will_delivery_outbox" not in tables


def test_resolve_primary_relation_is_fail_closed_and_deterministic(tmp_path):
    db = _db(tmp_path)
    _seed_instance(db, "inst_empty", proactivity=True)
    _seed_instance(db, "inst_participant_only", proactivity=True)
    _seed_instance(db, "inst_revoked", proactivity=True)
    _seed_instance(db, "inst_owner", proactivity=True)
    _seed_instance(db, "inst_operator", proactivity=True)
    _seed_instance(db, "inst_admin_wins", proactivity=True)
    _seed_instance(db, "inst_ambiguous", proactivity=True)

    assert resolve_primary_relation(db, "inst_empty") == (None, "primary_relation_missing")

    _seed_relation(db, "inst_participant_only", "regular-user", relation_type="participant", role=None)
    assert resolve_primary_relation(db, "inst_participant_only") == (None, "primary_relation_missing")

    _seed_relation(
        db, "inst_revoked", "lucas", relation_type="operator", role="admin",
        status="active", consent_status="revoked",
    )
    assert resolve_primary_relation(db, "inst_revoked") == (None, "primary_relation_missing")

    rel_owner = _seed_relation(db, "inst_owner", "owner-user", relation_type="owner", role=None)
    resolved_owner, err = resolve_primary_relation(db, "inst_owner")
    assert err is None and resolved_owner["relation_id"] == rel_owner

    rel_op = _seed_relation(db, "inst_operator", "op-user", relation_type="operator", role=None)
    resolved_op, err = resolve_primary_relation(db, "inst_operator")
    assert err is None and resolved_op["relation_id"] == rel_op

    _seed_relation(db, "inst_admin_wins", "regular", relation_type="participant", role=None)
    _seed_relation(db, "inst_admin_wins", "owner-u", relation_type="owner", role=None)
    rel_admin = _seed_relation(db, "inst_admin_wins", "admin-u", relation_type="participant", role="admin")
    resolved_admin, err = resolve_primary_relation(db, "inst_admin_wins")
    assert err is None and resolved_admin["relation_id"] == rel_admin

    _seed_relation(db, "inst_ambiguous", "admin-1", relation_type="operator", role="admin")
    _seed_relation(db, "inst_ambiguous", "admin-2", relation_type="operator", role="admin")
    assert resolve_primary_relation(db, "inst_ambiguous") == (None, "primary_relation_ambiguous")


def test_lease_is_exclusive_and_expired_lease_recovers(tmp_path):
    db = _db(tmp_path)
    ensure_will_pulse_scheduler_schema(db)
    assert _claim_lease(db, "jung_openbot", "owner-a")
    assert not _claim_lease(db, "jung_openbot", "owner-b")
    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db.conn.execute(
        "UPDATE will_pulse_scheduler_leases SET lease_until=? WHERE agent_instance=?",
        (expired, "jung_openbot"),
    )
    db.conn.commit()
    assert _claim_lease(db, "jung_openbot", "owner-b")
    _release_lease(db, "jung_openbot", "owner-b")
    assert _claim_lease(db, "jung_openbot", "owner-c")


def test_two_instances_enqueue_isolated_outbox_rows_and_skip_without_relation(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    db.agent_instance = "jung_v1"
    _seed_instance(db, "jung_v1", proactivity=True)
    _seed_instance(db, "jung_openbot", proactivity=True)
    _seed_instance(db, "jung_no_rel", proactivity=True)

    _seed_user(db, "lucas-v1", "dest-v1")
    _seed_user(db, "lucas-openbot", "dest-openbot")
    rel_v1 = _seed_relation(db, "jung_v1", "lucas-v1")
    rel_openbot = _seed_relation(db, "jung_openbot", "lucas-openbot")

    # Also ensure an opted-out instance is never touched.
    _seed_instance(db, "jung_off", proactivity=False)
    _seed_user(db, "lucas-off", "dest-off")
    rel_off = _seed_relation(db, "jung_off", "lucas-off")

    _seed_high_pressure(db, instance_id="jung_v1", user_id="lucas-v1", relation_id=rel_v1)
    _seed_high_pressure(db, instance_id="jung_openbot", user_id="lucas-openbot", relation_id=rel_openbot)
    _seed_high_pressure(db, instance_id="jung_off", user_id="lucas-off", relation_id=rel_off)

    class _FakeProactive:
        def __init__(self, instance_id: str):
            self.instance_id = instance_id

        def generate_pressure_based_message_with_diagnostics(self, **kwargs):
            marker = f"PRIVATE_INTIMATE_CONTENT_{self.instance_id}"
            return (
                {
                    "text": marker,
                    "message_type": "pressure_relational",
                    "relation_id": kwargs["scope"]["relation_id"],
                },
                None,
            )

    monkeypatch.setattr(
        WillPressureEngine,
        "recalculate_pressure",
        lambda self, **kwargs: self._get_or_create_state(
            user_id=kwargs["user_id"],
            cycle_id=CYCLE,
            relation_id=kwargs.get("relation_id"),
            agent_instance=kwargs.get("agent_instance"),
            scope_kind=kwargs.get("scope_kind"),
        ),
    )

    with caplog.at_level(logging.INFO):
        outcomes = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _scoped_db, inst: _FakeProactive(inst),
        )

    by_instance = {item["instance_id"]: item for item in outcomes}
    assert set(by_instance) == {"jung_v1", "jung_openbot", "jung_no_rel"}
    assert by_instance["jung_v1"]["status"] == "triggered"
    assert by_instance["jung_openbot"]["status"] == "triggered"
    assert by_instance["jung_no_rel"]["status"] == "skipped"
    assert by_instance["jung_no_rel"]["reason"] == "primary_relation_missing"
    assert "jung_off" not in by_instance

    rows = db.conn.execute(
        """SELECT o.agent_instance, o.status, e.relation_id, e.user_id
           FROM will_delivery_outbox o
           JOIN will_expressions e ON e.id = o.will_expression_id
           ORDER BY o.agent_instance"""
    ).fetchall()
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("jung_openbot", "pending", rel_openbot, "lucas-openbot"),
        ("jung_v1", "pending", rel_v1, "lucas-v1"),
    ]

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "PRIVATE_INTIMATE_CONTENT_jung_v1" not in log_text
    assert "PRIVATE_INTIMATE_CONTENT_jung_openbot" not in log_text


def test_failure_in_one_instance_does_not_block_next(tmp_path):
    db = _db(tmp_path)
    _seed_instance(db, "alpha", proactivity=True)
    _seed_instance(db, "beta", proactivity=True)
    _seed_relation(db, "alpha", "u-alpha")
    _seed_relation(db, "beta", "u-beta")

    class _Engine:
        def __init__(self, scoped_db, instance_id):
            assert scoped_db.agent_instance == instance_id
            self.instance_id = instance_id

        def reconcile_pending_deliveries(self, *_args, **_kwargs):
            return {"quarantined": 0, "recovered": 0, "deferred": 0}

        def run_pulse(self, _user_id, _trigger, proactive_executor, **_kwargs):
            assert proactive_executor is None
            if self.instance_id == "alpha":
                raise RuntimeError("PRIVATE_ERROR_DETAIL")
            return {"status": "no_action", "event_id": 7}

    outcomes = sync_scheduled_will_pulses(
        db,
        engine_factory=lambda scoped_db, inst: _Engine(scoped_db, inst),
        master_enabled_fn=lambda: True,
    )
    assert [o["status"] for o in outcomes] == ["failed", "no_action"]
    assert outcomes[0]["error_type"] == "RuntimeError"
    assert "PRIVATE_ERROR_DETAIL" not in str(outcomes[0])
    assert outcomes[1]["instance_id"] == "beta"


def test_scheduler_module_is_platform_neutral():
    source = (ROOT / "engines" / "will_pulse_scheduler_instances.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
    for forbidden in ("telegram_bot", "telegram", "openbot", "instance_config"):
        assert all(forbidden not in mod for mod in imports), f"forbidden import matched {forbidden}"
    referenced_names = {
        node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
    } | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    } | {
        alias.name for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert "ADMIN_USER_ID" not in referenced_names
