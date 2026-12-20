"""Tests for F1.2 OpenBot WILL outbox adapter, MCP tools, and receipt validation."""
from __future__ import annotations

import json
import logging

import pytest

from engines.adapters.openbot_will_adapter import confirm_delivery, poll_outbox
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.will_delivery_receipt import (
    delivery_confirmation_recipient_matches,
    validate_delivery_confirmation_shape,
)
from tests.m2_transport_identity_support import _db, _generator, _issued, _register
from will_pressure import WillPressureEngine

CYCLE = "2026-12-20"
ADMIN_USER = "lucas-admin"
OTHER_USER = "other-participant"


def _seed_instance_and_relation(db, instance_id: str, user_id: str, *, proactivity: bool):
    db.register_agent_instance(
        instance_id=instance_id,
        display_name=instance_id,
        host_kind="openbot",
    )
    db.update_agent_instance_proactivity(instance_id, proactivity)
    relation_id = _register(db, user_id, instance=instance_id)
    issued = _issued(db, user_id, relation_id, instance=instance_id)
    circuit = InteriorityCircuit(db, _generator, agent_instance=instance_id)
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    return relation_id, issued, adapter


def _seed_triggered_pulse(db, monkeypatch, *, instance_id: str, user_id: str, relation_id: str, text: str):
    import will_engine
    from engines.adapters.openbot_will_adapter import _BoundWillDatabase

    db.conn.execute(
        "INSERT OR IGNORE INTO users (user_id, user_name) VALUES (?, ?)",
        (user_id, user_id),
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
    scoped_db = _BoundWillDatabase(db, instance_id)
    engine = WillPressureEngine(scoped_db, threshold=51, agent_instance=instance_id)
    engine._refractory_hours = lambda: 6
    scope = {
        "agent_instance": instance_id,
        "relation_id": relation_id,
        "scope_kind": "relation",
    }
    state = engine._get_or_create_state(user_id, CYCLE, **scope)
    engine._update_state(state["id"], relacionar_pressure=70)
    prepared = engine._expression_engine().prepare(
        user_id=user_id,
        cycle_id=CYCLE,
        will_name="relacionar",
        scope=scope,
        proactive_system=object(),
        prepare_capability=lambda _: {
            "success": True,
            "pending_delivery": {
                "relation_id": relation_id,
                "cycle_id": CYCLE,
                "text": text,
                "delivery_type": "pressure_relational",
            },
        },
    )
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        engine,
        "recalculate_pressure",
        lambda **kwargs: {
            **dict(
                db.conn.execute(
                    "SELECT * FROM agent_will_pressure_state WHERE id = ?", (state["id"],)
                ).fetchone()
            ),
            "relacionar_pressure": 70,
        },
    )
    monkeypatch.setattr(engine, "_prepare_expression_release", lambda **kwargs: prepared)
    pulse = engine.run_pulse(
        user_id,
        "test_f12",
        relation_id=relation_id,
        agent_instance=instance_id,
        scope_kind="relation",
    )
    assert pulse["status"] == "triggered"
    return pulse, prepared["expression"]["id"], state["id"]


def test_receipt_validation_generalizes_to_openbot_without_weakening_telegram():
    # Valid Telegram and OpenBot confirmations pass.
    assert validate_delivery_confirmation_shape(
        {"transport": "telegram", "chat_id": 42, "message_ids": [123]}
    )
    assert delivery_confirmation_recipient_matches(
        {"transport": "telegram", "chat_id": 42, "message_ids": [123]},
        {"platform_id": 42},
    )
    assert validate_delivery_confirmation_shape(
        {"transport": "openbot", "chat_id": "rel-openbot", "message_ids": ["ob-1"]}
    )
    assert validate_delivery_confirmation_shape(
        {"transport": "openbot", "recipient_id": "rel-openbot", "message_ids": ["ob-1"]}
    )
    assert delivery_confirmation_recipient_matches(
        {"transport": "openbot", "recipient_id": "rel-openbot", "message_ids": ["ob-1"]},
        {"relation_id": "rel-openbot"},
    )

    # Telegram remains strict.
    assert not validate_delivery_confirmation_shape(
        {"transport": "telegram", "chat_id": None, "message_ids": [123]}
    )
    assert not delivery_confirmation_recipient_matches(
        {"transport": "telegram", "chat_id": 99, "message_ids": [123]},
        {"platform_id": 42},
    )

    # Unknown transports, empty IDs, missing recipient, and mismatched recipient fail closed.
    assert not validate_delivery_confirmation_shape(
        {"transport": "unknown", "chat_id": "rel-openbot", "message_ids": ["m1"]}
    )
    assert not validate_delivery_confirmation_shape(
        {"transport": "openbot", "chat_id": "rel-openbot", "message_ids": []}
    )
    assert not validate_delivery_confirmation_shape(
        {"transport": "openbot", "recipient_id": "   ", "message_ids": ["m1"]}
    )
    assert not validate_delivery_confirmation_shape(
        {"transport": "openbot", "chat_id": "rel-openbot", "message_ids": [True]}
    )
    assert not delivery_confirmation_recipient_matches(
        {"transport": "openbot", "recipient_id": "wrong-rel", "message_ids": ["m1"]},
        {"relation_id": "rel-openbot"},
    )
    assert not delivery_confirmation_recipient_matches(
        {"transport": "openbot", "recipient_id": "rel-openbot", "message_ids": ["m1"]},
        {},
        relation_id=None,
    )


def test_mcp_e2e_pulse_to_poll_to_ack_and_instance_isolation(tmp_path, monkeypatch, caplog):
    db = _db(tmp_path)
    rel_openbot, _, adapter_openbot = _seed_instance_and_relation(
        db, "jung_openbot", ADMIN_USER, proactivity=True
    )
    rel_v1, _, adapter_v1 = _seed_instance_and_relation(
        db, "jung_v1", ADMIN_USER, proactivity=True
    )
    sentinel_text = "INTIMATE_MESSAGE_SENTINEL_4242"

    pulse, expr_id, state_id = _seed_triggered_pulse(
        db,
        monkeypatch,
        instance_id="jung_openbot",
        user_id=ADMIN_USER,
        relation_id=rel_openbot,
        text=sentinel_text,
    )
    outbox_id = pulse["outbox_id"]

    # Outbox starts pending.
    row = dict(
        db.conn.execute("SELECT * FROM will_delivery_outbox WHERE id = ?", (outbox_id,)).fetchone()
    )
    assert row["status"] == "pending"
    assert row["agent_instance"] == "jung_openbot"

    # jung_v1 cannot see jung_openbot's delivery.
    v1_poll = adapter_v1.call("will.outbox.poll", {"limit": 10})
    assert v1_poll["status"] == "ok"
    assert v1_poll["count"] == 0
    assert v1_poll["items"] == []

    # Spoofed instance claim is refused by transport auth.
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        adapter_v1.call("will.outbox.poll", {"agent_instance": "jung_openbot"})

    # jung_openbot claims and acknowledges via MCP.
    with caplog.at_level(logging.INFO):
        polled = adapter_openbot.call("will.outbox.poll", {"limit": 10})
        assert polled["status"] == "ok"
        assert polled["count"] == 1
        assert polled["items"][0]["outbox_id"] == outbox_id
        assert polled["items"][0]["relation_id"] == rel_openbot
        assert polled["items"][0]["text"] == sentinel_text

        # Ack with invalid recipient fails closed.
        with pytest.raises(ValueError, match="will_delivery_recipient_mismatch"):
            adapter_openbot.call(
                "will.outbox.ack",
                {
                    "outbox_id": outbox_id,
                    "outcome": "delivered",
                    "message_ids": ["ob-msg-1"],
                    "recipient_id": rel_v1,
                },
            )

        acked = adapter_openbot.call(
            "will.outbox.ack",
            {
                "outbox_id": outbox_id,
                "outcome": "delivered",
                "message_ids": ["ob-msg-1"],
            },
        )

    assert acked["status"] == "delivered"
    assert acked["outbox_id"] == outbox_id
    assert acked["delivered_at"] is not None

    # Outbox, expression receipt, and pressure state all updated consistently.
    updated_outbox = dict(
        db.conn.execute("SELECT * FROM will_delivery_outbox WHERE id = ?", (outbox_id,)).fetchone()
    )
    assert updated_outbox["status"] == "delivered"
    assert json.loads(updated_outbox["receipt_json"])["transport"] == "openbot"
    receipt = db.conn.execute(
        "SELECT status, result_code, evidence_json FROM will_expression_receipts "
        "WHERE expression_id = ? AND status = 'completed'",
        (expr_id,),
    ).fetchone()
    assert receipt is not None
    assert receipt["result_code"] == "delivery_confirmed"
    assert json.loads(receipt["evidence_json"])["transport"] == "openbot"
    pressure = dict(
        db.conn.execute("SELECT * FROM agent_will_pressure_state WHERE id = ?", (state_id,)).fetchone()
    )
    assert pressure["relacionar_pressure"] == 8.0
    assert pressure["last_action_status"] == "completed"

    # Subsequent poll sees nothing left.
    assert adapter_openbot.call("will.outbox.poll", {"limit": 10})["count"] == 0

    # No intimate text leaked to logs.
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert sentinel_text not in logs


def test_poll_respects_proactivity_disabled_and_missing_relation_fail_closed(tmp_path, monkeypatch):
    db = _db(tmp_path)
    rel_disabled, _, adapter_disabled = _seed_instance_and_relation(
        db, "jung_openbot", ADMIN_USER, proactivity=False
    )
    pulse, _, _ = _seed_triggered_pulse(
        db,
        monkeypatch,
        instance_id="jung_openbot",
        user_id=ADMIN_USER,
        relation_id=rel_disabled,
        text="should stay pending",
    )

    # proactivity_enabled=0 -> nothing claimed or delivered.
    disabled_poll = adapter_disabled.call("will.outbox.poll", {"limit": 10})
    assert disabled_poll["status"] == "disabled"
    assert disabled_poll["reason"] == "proactivity_disabled"
    assert disabled_poll["items"] == []
    assert db.conn.execute(
        "SELECT status FROM will_delivery_outbox WHERE id = ?", (pulse["outbox_id"],)
    ).fetchone()[0] == "pending"

    # Direct call without Relation (even if proactivity is ON) fails closed, never uses global admin.
    db.update_agent_instance_proactivity("jung_openbot", True)
    refused = poll_outbox(
        db,
        agent_instance="jung_openbot",
        participant_user_id=ADMIN_USER,
        relation_id=None,
    )
    assert refused["status"] == "refused"
    assert refused["reason"] == "relation_scope_required_for_production"
    assert refused["items"] == []
    assert db.conn.execute(
        "SELECT status FROM will_delivery_outbox WHERE id = ?", (pulse["outbox_id"],)
    ).fetchone()[0] == "pending"

    # Revoking consent also fails closed.
    db.conn.execute(
        "UPDATE agent_relations SET consent_status = 'revoked' WHERE relation_id = ?",
        (rel_disabled,),
    )
    db.conn.commit()
    revoked = poll_outbox(
        db,
        agent_instance="jung_openbot",
        participant_user_id=ADMIN_USER,
        relation_id=rel_disabled,
    )
    assert revoked["status"] == "refused"
    assert revoked["items"] == []


def test_same_instance_other_relation_is_released_and_not_leaked(tmp_path, monkeypatch, caplog):
    db = _db(tmp_path)
    rel_admin, _, adapter_admin = _seed_instance_and_relation(
        db, "jung_openbot", ADMIN_USER, proactivity=True
    )
    rel_other = _register(db, OTHER_USER, instance="jung_openbot")
    secret_reason = "SECRET_FAILURE_REASON_999"

    pulse_other, _, _ = _seed_triggered_pulse(
        db,
        monkeypatch,
        instance_id="jung_openbot",
        user_id=OTHER_USER,
        relation_id=rel_other,
        text="other relation private text",
    )

    polled = adapter_admin.call("will.outbox.poll", {"limit": 10})
    assert polled["count"] == 0
    assert polled["items"] == []

    # Item belonging to rel_other was released back to pending, not leaked or destroyed.
    assert db.conn.execute(
        "SELECT status FROM will_delivery_outbox WHERE id = ?", (pulse_other["outbox_id"],)
    ).fetchone()[0] == "pending"

    # Admin cannot ack rel_other's outbox item.
    with pytest.raises(ValueError, match="will_outbox_scope_mismatch"):
        confirm_delivery(
            db,
            agent_instance="jung_openbot",
            participant_user_id=ADMIN_USER,
            relation_id=rel_admin,
            outbox_id=pulse_other["outbox_id"],
            message_ids=["ob-spoof"],
        )

    # Owner of rel_other can report failure without leaking reason to logs.
    issued_other = _issued(db, OTHER_USER, rel_other, instance="jung_openbot")
    adapter_other = InteriorityMCPAdapter(
        db, InteriorityCircuit(db, _generator, agent_instance="jung_openbot"), issued_other["secret"]
    )
    with caplog.at_level(logging.INFO):
        failed = adapter_other.call(
            "will.outbox.ack",
            {
                "outbox_id": pulse_other["outbox_id"],
                "outcome": "failed",
                "reason": secret_reason,
            },
        )
    assert failed["status"] == "failed"
    assert secret_reason not in "\n".join(r.getMessage() for r in caplog.records)
    assert db.conn.execute(
        "SELECT failure_reason FROM will_delivery_outbox WHERE id = ?",
        (pulse_other["outbox_id"],),
    ).fetchone()[0] == secret_reason


def test_tools_list_exposes_will_outbox_tools(tmp_path):
    db = _db(tmp_path)
    _, _, adapter = _seed_instance_and_relation(db, "jung_openbot", ADMIN_USER, proactivity=False)
    tools = adapter.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert "will.outbox.poll" in names
    assert "will.outbox.ack" in names


def test_bound_will_database_rejects_conflicting_bound_instance(tmp_path):
    from engines.adapters.openbot_will_adapter import _BoundWillDatabase

    db = _db(tmp_path)
    bound = _BoundWillDatabase(db, "jung_openbot")
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        bound.resolve_will_scope(
            agent_instance="jung_openbot",
            bound_instance="jung_v1",
        )
