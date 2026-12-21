"""Regression tests for TTL expiration of stale claimed WILL outbox rows."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from engines.adapters.openbot_will_adapter import confirm_delivery, report_failure
from engines.will_outbox import (
    CLAIMED_EXPIRED_REASON,
    EXPIRED_REASON,
    claim_pending,
    enqueue_pending,
    expire_stale_pending,
    mark_delivered,
    mark_failed,
    resolve_pending_ttl_hours,
    sync_expression_outcome,
)
from tests.m2_transport_identity_support import _db
from tests.test_will_outbox_f14_e2e import CYCLE, _seed_admin_instance
from will_pressure import WillPressureEngine


def _seed_expression_and_outbox(
    db,
    *,
    instance_id: str,
    user_id: str,
    relation_id: str,
    text: str,
    cycle_id: str = CYCLE,
) -> tuple[int, int]:
    """Create a real scoped will_expression and matching pending outbox row."""
    engine = WillPressureEngine(db, agent_instance=instance_id)
    expression = engine._expression_engine().prepare(
        user_id=user_id,
        cycle_id=cycle_id,
        will_name="relacionar",
        scope={
            "scope_kind": "relation",
            "agent_instance": instance_id,
            "relation_id": relation_id,
        },
        proactive_system=object(),
        prepare_capability=lambda _: {
            "success": True,
            "pending_delivery": {
                "cycle_id": cycle_id,
                "text": text,
                "delivery_type": "pressure_relational",
                "relation_id": relation_id,
            },
        },
    )
    expression_id = expression["expression"]["id"]
    item = enqueue_pending(
        db,
        agent_instance=instance_id,
        will_expression_id=expression_id,
        will_name="relacionar",
        cycle_id=cycle_id,
        payload={
            "cycle_id": cycle_id,
            "text": text,
            "delivery_type": "pressure_relational",
            "relation_id": relation_id,
        },
    )
    return expression_id, item["id"]


def test_stale_claimed_expires_preserving_payload_and_blocking_redelivery_and_ack(
    tmp_path, caplog
):
    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    rel_ob, adapter_ob = _seed_admin_instance(
        db, "jung_openbot", "lucas-openbot", proactivity=True
    )
    assert resolve_pending_ttl_hours(db) == 24.0

    marker = "STALE_CLAIMED_PRIVATE_CONTENT_9911"
    _, outbox_id = _seed_expression_and_outbox(
        db,
        instance_id="jung_openbot",
        user_id="lucas-openbot",
        relation_id=rel_ob,
        text=marker,
    )

    polled = adapter_ob.call("will.outbox.poll", {"limit": 10})
    assert polled["count"] == 1
    assert polled["items"][0]["outbox_id"] == outbox_id

    stale_claimed_at = (
        datetime.now(timezone.utc) - timedelta(hours=25)
    ).isoformat(timespec="seconds")
    db.conn.execute(
        "UPDATE will_delivery_outbox SET claimed_at = ? WHERE id = ?",
        (stale_claimed_at, outbox_id),
    )
    db.conn.commit()

    with caplog.at_level(logging.INFO, logger="engines.will_outbox"):
        repolled = adapter_ob.call("will.outbox.poll", {"limit": 10})
    assert repolled["count"] == 0
    assert repolled["items"] == []

    row = db.conn.execute(
        """SELECT status, failure_reason, payload_json, delivered_at
           FROM will_delivery_outbox WHERE id = ?""",
        (outbox_id,),
    ).fetchone()
    assert row[0] == "expired"
    assert row[1] == CLAIMED_EXPIRED_REASON
    assert json.loads(row[2])["text"] == marker
    assert row[3] is None

    # Expired rows are never returned for redelivery and reject late transitions.
    assert (
        claim_pending(db, agent_instance="jung_openbot", adapter_id="openbot", limit=10)
        == []
    )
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

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "WILL OUTBOX expired" in log_text
    assert f"outbox_ids=[{outbox_id}]" in log_text
    assert "status=expired" in log_text
    assert marker not in log_text


def test_recent_claimed_survives_expiry_and_accepts_delayed_ack(tmp_path):
    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    rel_ob, adapter_ob = _seed_admin_instance(
        db, "jung_openbot", "lucas-openbot", proactivity=True
    )

    _, outbox_id = _seed_expression_and_outbox(
        db,
        instance_id="jung_openbot",
        user_id="lucas-openbot",
        relation_id=rel_ob,
        text="delayed ack within ttl",
    )

    # Backdate created_at beyond TTL while keeping claimed_at within TTL.
    old_created_at = (
        datetime.now(timezone.utc) - timedelta(hours=30)
    ).isoformat(timespec="seconds")
    recent_claimed_at = (
        datetime.now(timezone.utc) - timedelta(hours=2)
    ).isoformat(timespec="seconds")
    polled = adapter_ob.call("will.outbox.poll", {"limit": 10})
    assert polled["count"] == 1
    db.conn.execute(
        "UPDATE will_delivery_outbox SET created_at = ?, claimed_at = ? WHERE id = ?",
        (old_created_at, recent_claimed_at, outbox_id),
    )
    db.conn.commit()

    assert expire_stale_pending(db, agent_instance="jung_openbot") == 0
    assert adapter_ob.call("will.outbox.poll", {"limit": 10})["count"] == 0

    status_before_ack = db.conn.execute(
        "SELECT status, failure_reason FROM will_delivery_outbox WHERE id = ?",
        (outbox_id,),
    ).fetchone()
    assert status_before_ack[0] == "claimed"
    assert status_before_ack[1] is None

    ack = adapter_ob.call(
        "will.outbox.ack",
        {
            "outbox_id": outbox_id,
            "outcome": "delivered",
            "message_ids": ["openbot-delayed-msg-1"],
        },
    )
    assert ack["status"] == "delivered"

    row = db.conn.execute(
        "SELECT status, receipt_json FROM will_delivery_outbox WHERE id = ?",
        (outbox_id,),
    ).fetchone()
    assert row[0] == "delivered"
    assert json.loads(row[1])["message_ids"] == ["openbot-delayed-msg-1"]


def test_claimed_ttl_expiry_isolated_between_jung_v1_and_jung_openbot(tmp_path):
    db = _db(tmp_path)
    db.agent_instance = "jung_v1"
    rel_v1, _ = _seed_admin_instance(db, "jung_v1", "lucas-v1", proactivity=True)
    rel_ob, _ = _seed_admin_instance(
        db, "jung_openbot", "lucas-openbot", proactivity=True
    )

    _, outbox_v1 = _seed_expression_and_outbox(
        db,
        instance_id="jung_v1",
        user_id="lucas-v1",
        relation_id=rel_v1,
        text="v1 stale claimed",
    )
    _, outbox_ob = _seed_expression_and_outbox(
        db,
        instance_id="jung_openbot",
        user_id="lucas-openbot",
        relation_id=rel_ob,
        text="openbot stale claimed",
    )

    assert len(claim_pending(db, agent_instance="jung_v1", adapter_id="openbot")) == 1
    assert (
        len(claim_pending(db, agent_instance="jung_openbot", adapter_id="openbot")) == 1
    )

    stale_claimed_at = (
        datetime.now(timezone.utc) - timedelta(hours=26)
    ).isoformat(timespec="seconds")
    db.conn.execute(
        "UPDATE will_delivery_outbox SET claimed_at = ? WHERE id IN (?, ?)",
        (stale_claimed_at, outbox_v1, outbox_ob),
    )
    db.conn.commit()

    # Sweeping jung_v1 must expire only jung_v1 and leave jung_openbot claimed.
    assert expire_stale_pending(db, agent_instance="jung_v1") == 1
    row_v1 = db.conn.execute(
        "SELECT status, failure_reason FROM will_delivery_outbox WHERE id = ?",
        (outbox_v1,),
    ).fetchone()
    row_ob = db.conn.execute(
        "SELECT status, failure_reason FROM will_delivery_outbox WHERE id = ?",
        (outbox_ob,),
    ).fetchone()
    assert (row_v1[0], row_v1[1]) == ("expired", CLAIMED_EXPIRED_REASON)
    assert (row_ob[0], row_ob[1]) == ("claimed", None)

    # Sweeping jung_openbot expires only jung_openbot.
    assert expire_stale_pending(db, agent_instance="jung_openbot") == 1
    row_ob_after = db.conn.execute(
        "SELECT status, failure_reason FROM will_delivery_outbox WHERE id = ?",
        (outbox_ob,),
    ).fetchone()
    assert (row_ob_after[0], row_ob_after[1]) == ("expired", CLAIMED_EXPIRED_REASON)


def test_expiry_reasons_missing_claimed_at_and_delivery_uncertain_unchanged(tmp_path):
    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"

    pending_item = enqueue_pending(
        db,
        agent_instance="jung_openbot",
        will_expression_id=501,
        will_name="relacionar",
        cycle_id=CYCLE,
        payload={"text": "stale pending"},
    )
    claimed_item = enqueue_pending(
        db,
        agent_instance="jung_openbot",
        will_expression_id=502,
        will_name="relacionar",
        cycle_id=CYCLE,
        payload={"text": "stale claimed"},
    )
    null_claimed_item = enqueue_pending(
        db,
        agent_instance="jung_openbot",
        will_expression_id=503,
        will_name="relacionar",
        cycle_id=CYCLE,
        payload={"text": "null claimed_at"},
    )
    uncertain_item = enqueue_pending(
        db,
        agent_instance="jung_openbot",
        will_expression_id=504,
        will_name="relacionar",
        cycle_id=CYCLE,
        payload={"text": "uncertain claimed"},
    )
    claim_pending(db, agent_instance="jung_openbot", adapter_id="openbot", limit=10)

    old_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat(
        timespec="seconds"
    )
    recent_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(
        timespec="seconds"
    )
    db.conn.execute(
        "UPDATE will_delivery_outbox SET status = 'pending', created_at = ?, claimed_by = NULL, claimed_at = NULL WHERE id = ?",
        (old_ts, pending_item["id"]),
    )
    db.conn.execute(
        "UPDATE will_delivery_outbox SET claimed_at = ? WHERE id = ?",
        (old_ts, claimed_item["id"]),
    )
    db.conn.execute(
        "UPDATE will_delivery_outbox SET created_at = ?, claimed_at = NULL WHERE id = ?",
        (old_ts, null_claimed_item["id"]),
    )
    db.conn.execute(
        "UPDATE will_delivery_outbox SET claimed_at = ? WHERE id = ?",
        (recent_ts, uncertain_item["id"]),
    )
    db.conn.commit()

    assert (
        sync_expression_outcome(
            db,
            agent_instance="jung_openbot",
            will_expression_id=504,
            success=False,
            reason="timeout",
            delivery_uncertain=True,
        )
        is None
    )

    assert expire_stale_pending(db, agent_instance="jung_openbot") == 2

    statuses = {
        row[0]: (row[1], row[2])
        for row in db.conn.execute(
            "SELECT id, status, failure_reason FROM will_delivery_outbox"
        ).fetchall()
    }
    assert statuses[pending_item["id"]] == ("expired", EXPIRED_REASON)
    assert statuses[claimed_item["id"]] == ("expired", CLAIMED_EXPIRED_REASON)
    assert statuses[null_claimed_item["id"]] == ("claimed", None)
    assert statuses[uncertain_item["id"]] == ("claimed", None)
