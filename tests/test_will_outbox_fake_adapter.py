"""Platform-neutral outbox and fake-adapter tests for WILL deliveries (F1.1)."""
from __future__ import annotations

import ast
import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from engines.will_delivery_receipt import bind_event
from engines.will_outbox import (
    claim_pending,
    enqueue_pending,
    ensure_outbox_schema,
    mark_delivered,
    mark_failed,
)
from test_will_relation_scope import ScopedWillDB
from will_pressure import WillPressureEngine

ROOT = Path(__file__).resolve().parents[1]
USER = "outbox-user"
CYCLE = "2026-12-20"


class FakeAdapter:
    """Simulated second platform with zero OpenBot or Telegram knowledge."""

    def __init__(self) -> None:
        self.received = []

    def poll_and_deliver(self, db, agent_instance: str):
        for item in claim_pending(db, agent_instance=agent_instance, adapter_id="fake", limit=10):
            self.received.append(item)
            mark_delivered(db, outbox_id=item["id"], receipt={"via": "fake"})


def _make_delivery_env(instance_id: str, *, db_path: Path | None = None):
    if db_path is not None:
        conn = sqlite3.connect(str(db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return SimpleNamespace(db=SimpleNamespace(conn=conn, agent_instance=instance_id))
    db = ScopedWillDB()
    db.agent_instance = instance_id
    db.conn.execute("CREATE TABLE IF NOT EXISTS users (user_id TEXT PRIMARY KEY, user_name TEXT)")
    db.conn.execute("INSERT OR IGNORE INTO users (user_id, user_name) VALUES (?, ?)", (USER, "Outbox User"))
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY, user_id TEXT, user_name TEXT, session_id TEXT,
            user_input TEXT, ai_response TEXT, platform TEXT, keywords TEXT,
            complexity TEXT, tension_level REAL, affective_charge REAL,
            timestamp TEXT, chroma_id TEXT
        )"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS proactive_approaches (
            id INTEGER PRIMARY KEY, user_id TEXT, archetype_primary TEXT,
            archetype_secondary TEXT, knowledge_domain TEXT, topic_extracted TEXT,
            autonomous_insight TEXT, complexity_score REAL, facts_used TEXT,
            timestamp TEXT
        )"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS rumination_log (
            id INTEGER PRIMARY KEY, user_id TEXT, phase TEXT, operation TEXT,
            input_summary TEXT, output_summary TEXT, relation_id TEXT,
            agent_instance TEXT, scope_kind TEXT
        )"""
    )
    db.conn.commit()
    pressure = WillPressureEngine(db, threshold=51, agent_instance=instance_id)
    pressure._refractory_hours = lambda: 6
    state = pressure._get_or_create_state(USER, CYCLE)
    pressure._update_state(state["id"], relacionar_pressure=70)
    return SimpleNamespace(db=db, pressure=pressure, state_id=state["id"])


def _seed_expression_and_event(env, *, text: str = "synthetic relational message"):
    engine = env.pressure._expression_engine()
    result = engine.prepare(
        user_id=USER,
        cycle_id=CYCLE,
        will_name="relacionar",
        proactive_system=object(),
        prepare_capability=lambda _: {
            "success": True,
            "pending_delivery": {
                "platform_id": 42,
                "cycle_id": CYCLE,
                "text": text,
                "delivery_type": "pressure_relational",
            },
        },
    )
    expression_id = result["expression"]["id"]
    event_id = env.pressure._register_event(
        USER,
        CYCLE,
        {"saber": 0, "relacionar": 70, "expressar": 0},
        "test",
        "relacionar",
        "test",
        "relacionar_release",
        "prepared",
        "triggered",
    )
    bind_event(env.db, expression_id, event_id)
    return result, expression_id, event_id


def test_fake_adapter_delivers_triggered_pulse_without_platform_coupling(monkeypatch):
    import will_engine

    env = _make_delivery_env("jung_openbot")
    try:
        prepared = env.pressure._expression_engine().prepare(
            user_id=USER,
            cycle_id=CYCLE,
            will_name="relacionar",
            proactive_system=object(),
            prepare_capability=lambda _: {
                "success": True,
                "pending_delivery": {
                    "cycle_id": CYCLE,
                    "text": "synthetic relational message",
                    "delivery_type": "pressure_relational",
                },
            },
        )
        expression_id = prepared["expression"]["id"]
        monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *args, **kwargs: {})
        monkeypatch.setattr(
            env.pressure,
            "recalculate_pressure",
            lambda **kwargs: {
                **dict(
                    env.db.conn.execute(
                        "SELECT * FROM agent_will_pressure_state WHERE id = ?",
                        (env.state_id,),
                    ).fetchone()
                ),
                "relacionar_pressure": 70,
            },
        )
        monkeypatch.setattr(env.pressure, "_prepare_expression_release", lambda **kwargs: prepared)

        pulse = env.pressure.run_pulse(USER, agent_instance="jung_openbot")
        assert pulse["status"] == "triggered"
        assert isinstance(pulse["outbox_id"], int)

        row = dict(
            env.db.conn.execute(
                "SELECT * FROM will_delivery_outbox WHERE id = ?", (pulse["outbox_id"],)
            ).fetchone()
        )
        assert row["agent_instance"] == "jung_openbot"
        assert row["will_expression_id"] == expression_id
        assert row["will_name"] == "relacionar"
        assert row["cycle_id"] == CYCLE
        assert row["status"] == "pending"
        assert json.loads(row["payload_json"])["text"] == "synthetic relational message"

        # Another instance never sees this outbox item.
        assert claim_pending(env.db, agent_instance="jung_v1", adapter_id="fake", limit=10) == []

        adapter = FakeAdapter()
        adapter.poll_and_deliver(env.db, "jung_openbot")
        assert len(adapter.received) == 1
        assert adapter.received[0]["id"] == pulse["outbox_id"]
        assert adapter.received[0]["status"] == "claimed"
        assert adapter.received[0]["claimed_by"] == "fake"
        assert adapter.received[0]["payload"]["text"] == "synthetic relational message"

        delivered = dict(
            env.db.conn.execute(
                "SELECT * FROM will_delivery_outbox WHERE id = ?", (pulse["outbox_id"],)
            ).fetchone()
        )
        assert delivered["status"] == "delivered"
        assert delivered["delivered_at"] is not None
        assert json.loads(delivered["receipt_json"]) == {"via": "fake"}

        # Subsequent poll finds nothing pending.
        assert claim_pending(env.db, agent_instance="jung_openbot", adapter_id="fake", limit=10) == []
    finally:
        env.db.conn.close()


def test_core_outbox_has_no_platform_imports_or_names():
    forbidden_modules = {"telegram", "telegram_bot", "openbot", "codex", "antigravity"}
    forbidden_tokens = ("telegram", "openbot", "codex", "antigravity")
    for rel_path in ("will_pressure.py", "engines/will_outbox.py"):
        source = (ROOT / rel_path).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel_path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0].lower() not in forbidden_modules, (
                        f"{rel_path} imports forbidden platform module {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0].lower() not in forbidden_modules, (
                    f"{rel_path} imports from forbidden platform module {node.module}"
                )
        lowered = source.lower()
        for token in forbidden_tokens:
            assert token not in lowered, f"{rel_path} mentions platform token {token!r}"


def test_outbox_idempotency_transitions_and_validation():
    env = _make_delivery_env("jung_v1")
    try:
        first = enqueue_pending(
            env.db,
            agent_instance="jung_v1",
            will_expression_id=11,
            will_name="saber",
            cycle_id=CYCLE,
            payload={"text": "first"},
        )
        second = enqueue_pending(
            env.db,
            agent_instance="jung_v1",
            will_expression_id=11,
            will_name="saber",
            cycle_id=CYCLE,
            payload={"text": "ignored duplicate"},
        )
        assert second["id"] == first["id"]
        assert env.db.conn.execute("SELECT COUNT(*) FROM will_delivery_outbox").fetchone()[0] == 1

        delivered = mark_delivered(env.db, outbox_id=first["id"], receipt={"via": "fake"})
        assert delivered["status"] == "delivered"
        assert mark_delivered(env.db, outbox_id=first["id"], receipt={"via": "replay"})["status"] == "delivered"
        with pytest.raises(ValueError, match="will_outbox_invalid_transition"):
            mark_failed(env.db, outbox_id=first["id"], reason="late failure")

        failing = enqueue_pending(
            env.db,
            agent_instance="jung_v1",
            will_expression_id=12,
            will_name="expressar",
            cycle_id=CYCLE,
            payload={"text": "second"},
        )
        failed = mark_failed(env.db, outbox_id=failing["id"], reason="network_error")
        assert failed["status"] == "failed"
        assert failed["failure_reason"] == "network_error"
        assert mark_failed(env.db, outbox_id=failing["id"], reason="replay")["status"] == "failed"
        with pytest.raises(ValueError, match="will_outbox_invalid_transition"):
            mark_delivered(env.db, outbox_id=failing["id"], receipt={"via": "late"})

        with pytest.raises(ValueError, match="will_outbox_invalid_will"):
            enqueue_pending(
                env.db,
                agent_instance="jung_v1",
                will_expression_id=13,
                will_name="invalid",
                payload={"text": "x"},
            )
        with pytest.raises(ValueError, match="will_outbox_payload_invalid"):
            enqueue_pending(
                env.db,
                agent_instance="jung_v1",
                will_expression_id=13,
                will_name="saber",
                payload="not-a-dict",
            )
        with pytest.raises(ValueError, match="will_outbox_limit_invalid"):
            claim_pending(env.db, agent_instance="jung_v1", adapter_id="fake", limit=0)
        with pytest.raises(ValueError, match="will_outbox_item_not_found"):
            mark_delivered(env.db, outbox_id=999999, receipt={})
    finally:
        env.db.conn.close()


def test_outbox_concurrent_claims_return_each_item_once(tmp_path):
    db_path = tmp_path / "outbox.db"
    env = _make_delivery_env("jung_openbot", db_path=db_path)
    try:
        for expr_id in range(1, 6):
            enqueue_pending(
                env.db,
                agent_instance="jung_openbot",
                will_expression_id=expr_id,
                will_name="relacionar",
                cycle_id=CYCLE,
                payload={"text": f"msg-{expr_id}"},
            )

        def _claim(adapter_id: str):
            return [
                item["id"]
                for item in claim_pending(
                    env.db, agent_instance="jung_openbot", adapter_id=adapter_id, limit=10
                )
            ]

        with ThreadPoolExecutor(max_workers=2) as pool:
            res_a = pool.submit(_claim, "adapter-a")
            res_b = pool.submit(_claim, "adapter-b")
            claimed_a = res_a.result()
            claimed_b = res_b.result()

        assert set(claimed_a).isdisjoint(set(claimed_b))
        assert sorted(claimed_a + claimed_b) == [1, 2, 3, 4, 5]
    finally:
        env.db.conn.close()


def test_finalize_pending_delivery_syncs_existing_outbox_without_creating_rows():
    env = _make_delivery_env("jung_openbot")
    try:
        # 1. Existing pending outbox item synced to delivered when finalize succeeds.
        _, expr_ok, event_ok = _seed_expression_and_event(env, text="ok msg")
        item_ok = enqueue_pending(
            env.db,
            agent_instance="jung_openbot",
            will_expression_id=expr_ok,
            will_name="relacionar",
            cycle_id=CYCLE,
            payload={"text": "ok msg"},
        )
        env.pressure.finalize_pending_delivery(
            event_ok,
            USER,
            CYCLE,
            "relacionar",
            True,
            "confirmed",
            expression_id=expr_ok,
            delivery_evidence={"transport": "telegram", "chat_id": 42, "message_ids": [123]},
        )
        assert dict(
            env.db.conn.execute(
                "SELECT * FROM will_delivery_outbox WHERE id = ?", (item_ok["id"],)
            ).fetchone()
        )["status"] == "delivered"

        # 2. Uncertain delivery leaves outbox item untouched.
        env_unc = _make_delivery_env("jung_openbot")
        try:
            _, expr_unc, event_unc = _seed_expression_and_event(env_unc, text="uncertain msg")
            item_uncertain = enqueue_pending(
                env_unc.db,
                agent_instance="jung_openbot",
                will_expression_id=expr_unc,
                will_name="relacionar",
                cycle_id=CYCLE,
                payload={"text": "uncertain msg"},
            )
            env_unc.pressure.finalize_pending_delivery(
                event_unc,
                USER,
                CYCLE,
                "relacionar",
                False,
                "transport uncertain",
                expression_id=expr_unc,
                delivery_evidence={},
                delivery_uncertain=True,
            )
            assert dict(
                env_unc.db.conn.execute(
                    "SELECT * FROM will_delivery_outbox WHERE id = ?", (item_uncertain["id"],)
                ).fetchone()
            )["status"] == "pending"
        finally:
            env_unc.db.conn.close()

        # 3. Confirmed failure syncs existing pending outbox item to failed.
        env_fail = _make_delivery_env("jung_openbot")
        try:
            _, expr_fail, event_fail = _seed_expression_and_event(env_fail, text="blocked msg")
            item_fail = enqueue_pending(
                env_fail.db,
                agent_instance="jung_openbot",
                will_expression_id=expr_fail,
                will_name="relacionar",
                cycle_id=CYCLE,
                payload={"text": "blocked msg"},
            )
            env_fail.pressure.finalize_pending_delivery(
                event_fail,
                USER,
                CYCLE,
                "relacionar",
                False,
                "blocked_by_gate",
                expression_id=expr_fail,
                delivery_evidence={},
            )
            failed_row = dict(
                env_fail.db.conn.execute(
                    "SELECT * FROM will_delivery_outbox WHERE id = ?", (item_fail["id"],)
                ).fetchone()
            )
            assert failed_row["status"] == "failed"
            assert failed_row["failure_reason"] == "blocked_by_gate"
        finally:
            env_fail.db.conn.close()

        # 4. Legacy expression without an outbox row never creates a new row.
        env_legacy = _make_delivery_env("jung_v1")
        try:
            _, expr_legacy, event_legacy = _seed_expression_and_event(env_legacy, text="legacy msg")
            ensure_outbox_schema(env_legacy.db)
            before = env_legacy.db.conn.execute("SELECT COUNT(*) FROM will_delivery_outbox").fetchone()[0]
            env_legacy.pressure.finalize_pending_delivery(
                event_legacy,
                USER,
                CYCLE,
                "relacionar",
                True,
                "confirmed",
                expression_id=expr_legacy,
                delivery_evidence={"transport": "telegram", "chat_id": 42, "message_ids": [124]},
            )
            after = env_legacy.db.conn.execute("SELECT COUNT(*) FROM will_delivery_outbox").fetchone()[0]
            assert after == before == 0
        finally:
            env_legacy.db.conn.close()
    finally:
        env.db.conn.close()


def test_outbox_logs_omit_sensitive_content(caplog):
    env = _make_delivery_env("jung_openbot")
    sentinel_payload = "TOP_SECRET_PAYLOAD_98765"
    sentinel_receipt = "TOP_SECRET_RECEIPT_54321"
    sentinel_reason = "TOP_SECRET_REASON_13579"
    try:
        with caplog.at_level(logging.INFO, logger="engines.will_outbox"):
            item = enqueue_pending(
                env.db,
                agent_instance="jung_openbot",
                will_expression_id=41,
                will_name="relacionar",
                cycle_id=CYCLE,
                payload={"text": sentinel_payload},
            )
            claim_pending(env.db, agent_instance="jung_openbot", adapter_id="fake", limit=5)
            mark_delivered(env.db, outbox_id=item["id"], receipt={"note": sentinel_receipt})
            item_fail = enqueue_pending(
                env.db,
                agent_instance="jung_openbot",
                will_expression_id=42,
                will_name="saber",
                cycle_id=CYCLE,
                payload={"text": sentinel_payload},
            )
            mark_failed(env.db, outbox_id=item_fail["id"], reason=sentinel_reason)

        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert sentinel_payload not in combined
        assert sentinel_receipt not in combined
        assert sentinel_reason not in combined
        assert "WILL OUTBOX" in combined
    finally:
        env.db.conn.close()


def test_outbox_schema_migration_adds_missing_columns_idempotently():
    env = _make_delivery_env("jung_openbot")
    try:
        env.db.conn.execute(
            """CREATE TABLE will_delivery_outbox (
                id INTEGER PRIMARY KEY,
                agent_instance TEXT NOT NULL,
                will_expression_id INTEGER NOT NULL,
                will_name TEXT NOT NULL,
                cycle_id TEXT,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                claimed_by TEXT,
                claimed_at DATETIME,
                delivered_at DATETIME,
                created_at DATETIME NOT NULL
            )"""
        )
        env.db.conn.execute(
            """INSERT INTO will_delivery_outbox (
                agent_instance, will_expression_id, will_name, cycle_id,
                payload_json, status, created_at
            ) VALUES ('jung_openbot', 7, 'saber', '2026-12-20', '{}', 'pending', '2026-12-20T00:00:00+00:00')"""
        )
        env.db.conn.commit()
        ensure_outbox_schema(env.db)
        ensure_outbox_schema(env.db)
        columns = {
            row[1]
            for row in env.db.conn.execute("PRAGMA table_info(will_delivery_outbox)").fetchall()
        }
        assert {"receipt_json", "failure_reason"}.issubset(columns)
        count = env.db.conn.execute("SELECT COUNT(*) FROM will_delivery_outbox").fetchone()[0]
        assert count == 1
    finally:
        env.db.conn.close()
