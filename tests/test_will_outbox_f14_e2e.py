"""End-to-end tests for F1.4: pulse -> outbox -> MCP poll -> OpenBot delivery -> ack + TTL."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from engines.adapters.openbot_will_adapter import confirm_delivery, report_failure
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.instance_consciousness_scheduler import _InstanceDatabaseView
from engines.will_outbox import (
    EXPIRED_REASON,
    claim_pending,
    expire_stale_pending,
    mark_delivered,
    mark_failed,
    resolve_pending_ttl_hours,
)
from engines.will_pulse_scheduler_instances import sync_scheduled_will_pulses
from instance_settings import SETTINGS_CATALOG, get_instance_settings_service
from tests.m2_transport_identity_support import _db, _generator, _issued
from will_pressure import WillPressureEngine

CYCLE = "2026-12-20"


def _seed_admin_instance(db, instance_id: str, user_id: str, *, proactivity: bool = False):
    db.register_agent_instance(
        instance_id=instance_id,
        display_name=instance_id,
        host_kind="openbot" if "openbot" in instance_id else "native",
    )
    if proactivity:
        db.update_agent_instance_proactivity(instance_id, True)
    db.conn.execute(
        """INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id)
           VALUES (?, ?, 'openbot', ?)""",
        (user_id, user_id, f"chat-{instance_id}"),
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS proactive_approaches (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT,
            archetype_primary TEXT, archetype_secondary TEXT, knowledge_domain TEXT,
            topic_extracted TEXT, autonomous_insight TEXT, complexity_score REAL,
            facts_used TEXT, timestamp TEXT
        )"""
    )
    db.conn.commit()
    relation_id = db.register_agent_relation(
        agent_instance=instance_id,
        participant_user_id=user_id,
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    issued = _issued(db, user_id, relation_id, instance=instance_id)
    adapter = InteriorityMCPAdapter(
        db, InteriorityCircuit(db, _generator, agent_instance=instance_id), issued["secret"]
    )
    return relation_id, adapter


def _force_pressure(db, *, instance_id: str, user_id: str, relation_id: str, will_name: str = "relacionar"):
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
    return state["id"]


def _fake_proactive_factory(markers: dict[str, str]):
    class _FakeProactive:
        def __init__(self, instance_id: str):
            self.instance_id = instance_id

        def generate_pressure_based_message_with_diagnostics(self, **kwargs):
            return (
                {
                    "text": markers[self.instance_id],
                    "message_type": "pressure_relational",
                    "relation_id": kwargs["scope"]["relation_id"],
                },
                None,
            )

    return lambda _scoped_db, inst: _FakeProactive(inst)


def test_f14_e2e_pulse_to_poll_to_openbot_ack_isolated_for_both_instances(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    db.agent_instance = "jung_v1"

    # Both instances start disabled (proactivity_enabled=0).
    rel_v1, adapter_v1 = _seed_admin_instance(db, "jung_v1", "lucas-v1", proactivity=False)
    rel_ob, adapter_ob = _seed_admin_instance(db, "jung_openbot", "lucas-openbot", proactivity=False)

    assert db.get_agent_instance("jung_v1")["proactivity_enabled"] == 0
    assert db.get_agent_instance("jung_openbot")["proactivity_enabled"] == 0
    assert sync_scheduled_will_pulses(db, master_enabled_fn=lambda: True) == []
    assert adapter_v1.call("will.outbox.poll", {"limit": 5})["status"] == "disabled"
    assert adapter_ob.call("will.outbox.poll", {"limit": 5})["status"] == "disabled"

    # Simulate Pr. Lucas turning both instances on in /admin/instances (test DB only).
    db.update_agent_instance_proactivity("jung_v1", True)
    db.update_agent_instance_proactivity("jung_openbot", True)

    _force_pressure(db, instance_id="jung_v1", user_id="lucas-v1", relation_id=rel_v1)
    _force_pressure(db, instance_id="jung_openbot", user_id="lucas-openbot", relation_id=rel_ob)

    markers = {
        "jung_v1": "PRIVATE_WILL_V1_F14_MARKER",
        "jung_openbot": "PRIVATE_WILL_OPENBOT_F14_MARKER",
    }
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
            proactive_system_factory=_fake_proactive_factory(markers),
        )
        assert {o["instance_id"]: o["status"] for o in outcomes} == {
            "jung_v1": "triggered",
            "jung_openbot": "triggered",
        }

        poll_v1 = adapter_v1.call("will.outbox.poll", {"limit": 10})
        poll_ob = adapter_ob.call("will.outbox.poll", {"limit": 10})

        assert poll_v1["status"] == "ok" and poll_v1["count"] == 1
        assert poll_ob["status"] == "ok" and poll_ob["count"] == 1
        item_v1 = poll_v1["items"][0]
        item_ob = poll_ob["items"][0]
        assert item_v1["agent_instance"] == "jung_v1"
        assert item_v1["relation_id"] == rel_v1
        assert item_v1["text"] == markers["jung_v1"]
        assert item_ob["agent_instance"] == "jung_openbot"
        assert item_ob["relation_id"] == rel_ob
        assert item_ob["text"] == markers["jung_openbot"]

        # Cross-instance ack must fail closed.
        with pytest.raises(ValueError, match="will_outbox_item_not_found"):
            confirm_delivery(
                db,
                agent_instance="jung_v1",
                participant_user_id="lucas-v1",
                relation_id=rel_v1,
                outbox_id=item_ob["outbox_id"],
                message_ids=["ob-cross"],
            )

        # Simulate OpenBot chat delivery and confirm each item strictly within its own scope.
        ack_v1 = adapter_v1.call(
            "will.outbox.ack",
            {
                "outbox_id": item_v1["outbox_id"],
                "outcome": "delivered",
                "message_ids": ["openbot-v1-msg-1"],
            },
        )
        ack_ob = adapter_ob.call(
            "will.outbox.ack",
            {
                "outbox_id": item_ob["outbox_id"],
                "outcome": "delivered",
                "message_ids": ["openbot-ob-msg-1"],
            },
        )

        assert ack_v1["status"] == "delivered"
        assert ack_ob["status"] == "delivered"

        # Second poll returns empty for both instances.
        assert adapter_v1.call("will.outbox.poll", {"limit": 10})["count"] == 0
        assert adapter_ob.call("will.outbox.poll", {"limit": 10})["count"] == 0

    for outbox_id, expected_rel, expected_msg_id, expected_inst in (
        (item_v1["outbox_id"], rel_v1, "openbot-v1-msg-1", "jung_v1"),
        (item_ob["outbox_id"], rel_ob, "openbot-ob-msg-1", "jung_openbot"),
    ):
        row = db.conn.execute(
            """SELECT o.status, o.receipt_json, e.status, e.pressure_effect_at
               FROM will_delivery_outbox o
               JOIN will_expressions e ON e.id = o.will_expression_id
               WHERE o.id = ?""",
            (outbox_id,),
        ).fetchone()
        assert row[0] == "delivered"
        receipt = json.loads(row[1])
        assert receipt["transport"] == "openbot"
        assert receipt["recipient_id"] == expected_rel
        assert receipt["message_ids"] == [expected_msg_id]
        assert row[2] == "completed"
        assert row[3] is not None
        pstate = db.conn.execute(
            "SELECT relacionar_pressure, refractory_until_relacionar FROM agent_will_pressure_state WHERE agent_instance = ?",
            (expected_inst,),
        ).fetchone()
        assert pstate[0] == 8.0
        assert pstate[1] is not None

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert markers["jung_v1"] not in log_text
    assert markers["jung_openbot"] not in log_text


def test_f14_outbox_ttl_expires_stale_pending_preserving_payload_and_blocking_ack(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    rel_ob, adapter_ob = _seed_admin_instance(db, "jung_openbot", "lucas-openbot", proactivity=True)
    assert SETTINGS_CATALOG["will_outbox_pending_ttl_hours"]["default"] == 24
    assert resolve_pending_ttl_hours(db) == 24.0

    # Configure shorter TTL through instance_settings (6h safe option).
    settings = get_instance_settings_service(db)
    settings.set_value("will_outbox_pending_ttl_hours", 6, updated_by="test")
    assert resolve_pending_ttl_hours(db) == 6.0

    with pytest.raises(ValueError, match="will_outbox_ttl_invalid"):
        resolve_pending_ttl_hours(db, ttl_hours=0)

    _force_pressure(db, instance_id="jung_openbot", user_id="lucas-openbot", relation_id=rel_ob)
    marker = "STALE_PENDING_PRIVATE_CONTENT"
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

    outcomes = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=_fake_proactive_factory({"jung_openbot": marker}),
    )
    outbox_id = outcomes[0]["outbox_id"]

    # Backdate created_at beyond the 6h configured TTL.
    stale_at = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat(timespec="seconds")
    db.conn.execute("UPDATE will_delivery_outbox SET created_at = ? WHERE id = ?", (stale_at, outbox_id))
    db.conn.commit()

    with caplog.at_level(logging.INFO):
        polled = adapter_ob.call("will.outbox.poll", {"limit": 10})
    assert polled["count"] == 0
    assert polled["items"] == []

    # Row and payload are preserved (no silent deletion); status is expired.
    row = db.conn.execute(
        "SELECT status, failure_reason, payload_json FROM will_delivery_outbox WHERE id = ?",
        (outbox_id,),
    ).fetchone()
    assert row[0] == "expired"
    assert row[1] == EXPIRED_REASON
    assert json.loads(row[2])["text"] == marker

    # Expired rows cannot transition to delivered or failed (core or adapter).
    with pytest.raises(ValueError, match="will_outbox_invalid_transition"):
        mark_delivered(db, outbox_id=outbox_id, receipt={"transport": "openbot"})
    with pytest.raises(ValueError, match="will_outbox_invalid_transition"):
        mark_failed(db, outbox_id=outbox_id, reason="too_late")
    with pytest.raises(ValueError, match="will_outbox_invalid_transition"):
        confirm_delivery(
            db,
            agent_instance="jung_openbot",
            participant_user_id="lucas-openbot",
            relation_id=rel_ob,
            outbox_id=outbox_id,
            message_ids=["late-msg"],
        )
    with pytest.raises(ValueError, match="will_outbox_invalid_transition"):
        report_failure(
            db,
            agent_instance="jung_openbot",
            participant_user_id="lucas-openbot",
            relation_id=rel_ob,
            outbox_id=outbox_id,
            reason="late-fail",
        )

    assert marker not in "\n".join(rec.getMessage() for rec in caplog.records)


def test_f14_scheduler_expires_stale_pending_and_has_no_daily_limit(tmp_path):
    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    rel_ob, _ = _seed_admin_instance(db, "jung_openbot", "lucas-openbot", proactivity=True)

    # Seed multiple fresh pending items (no daily limit) plus one stale pending item.
    from engines.will_outbox import enqueue_pending

    stale = enqueue_pending(
        db,
        agent_instance="jung_openbot",
        will_expression_id=101,
        will_name="relacionar",
        cycle_id=CYCLE,
        payload={"text": "stale"},
    )
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(timespec="seconds")
    db.conn.execute("UPDATE will_delivery_outbox SET created_at = ? WHERE id = ?", (old_ts, stale["id"]))
    db.conn.commit()

    fresh_ids = []
    for expr_id in range(201, 206):
        item = enqueue_pending(
            db,
            agent_instance="jung_openbot",
            will_expression_id=expr_id,
            will_name="relacionar",
            cycle_id=CYCLE,
            payload={"text": f"fresh-{expr_id}"},
        )
        fresh_ids.append(item["id"])

    expired_count = expire_stale_pending(db, agent_instance="jung_openbot")
    assert expired_count == 1

    # All 5 fresh items can still be claimed without any daily cap.
    claimed = claim_pending(db, agent_instance="jung_openbot", adapter_id="openbot", limit=10)
    assert [item["id"] for item in claimed] == fresh_ids

    # Scheduler also reports expired_outbox=1 cleanly when a stale item is present.
    stale_sched = enqueue_pending(
        db,
        agent_instance="jung_openbot",
        will_expression_id=301,
        will_name="relacionar",
        cycle_id=CYCLE,
        payload={"text": "stale-sched"},
    )
    db.conn.execute("UPDATE will_delivery_outbox SET created_at = ? WHERE id = ?", (old_ts, stale_sched["id"]))
    db.conn.commit()

    class _NoopEngine:
        def __init__(self, _db, _inst):
            pass

        def reconcile_pending_deliveries(self, *_args, **_kwargs):
            return {"quarantined": 0, "recovered": 0, "deferred": 0}

        def run_pulse(self, *_args, **_kwargs):
            return {"status": "no_action", "event_id": 1}

    outcomes = sync_scheduled_will_pulses(
        db,
        engine_factory=lambda scoped_db, inst: _NoopEngine(scoped_db, inst),
        master_enabled_fn=lambda: True,
    )
    assert outcomes[0]["expired_outbox"] == 1
    assert db.conn.execute(
        "SELECT status FROM will_delivery_outbox WHERE id = ?", (stale_sched["id"],)
    ).fetchone()[0] == "expired"


def test_f14_saber_policy_requires_verified_relation_scope(tmp_path):
    from engines.will_capability_policy import evaluate_with_evidence

    db = _db(tmp_path)
    unregistered = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability={},
        scope={"scope_kind": "relation", "agent_instance": "jung_openbot", "relation_id": "rel-1"},
        user_id="lucas-openbot",
    )
    assert unregistered["allowed"] is False
    assert unregistered["reason"] == "relation_not_registered"

    db.register_agent_instance(instance_id="jung_openbot", display_name="jung_openbot", host_kind="native")
    rel_id = db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id="lucas-openbot",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    verified = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability={},
        scope={"scope_kind": "relation", "agent_instance": "jung_openbot", "relation_id": rel_id},
        user_id="lucas-openbot",
    )
    assert verified["allowed"] is True
    assert verified["reason"] is None
    assert verified["consent_status_at_gate"] == "granted"
    assert verified["consent_checked_at"] is not None

    db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id="lucas-openbot",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="pending",
    )
    pending = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability={},
        scope={"scope_kind": "relation", "agent_instance": "jung_openbot", "relation_id": rel_id},
        user_id="lucas-openbot",
    )
    assert pending["allowed"] is False
    assert pending["reason"] == "relation_consent_required"
    assert pending["consent_status_at_gate"] == "pending"
    assert pending["consent_checked_at"] is not None

    db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id="lucas-openbot",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="revoked",
    )
    revoked = evaluate_with_evidence(
        db,
        capability_key="saber_world_refresh",
        capability={},
        scope={"scope_kind": "relation", "agent_instance": "jung_openbot", "relation_id": rel_id},
        user_id="lucas-openbot",
    )
    assert revoked["allowed"] is False
    assert revoked["reason"] == "relation_consent_required"
    assert revoked["consent_status_at_gate"] == "revoked"
    assert revoked["consent_checked_at"] is not None
