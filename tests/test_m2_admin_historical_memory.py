"""Regression coverage for quarantined historical admin memory (M2)."""
import sqlite3
import threading
import sys
import types

if "openai" not in sys.modules:
    _openai = types.ModuleType("openai")
    _openai.OpenAI = object
    sys.modules["openai"] = _openai
elif not hasattr(sys.modules["openai"], "OpenAI"):
    sys.modules["openai"].OpenAI = object

from core.database import HybridDatabaseManager
from core.db.admin_historical_memory import (
    historical_memory_inventory,
    internal_historical_memory_inventory,
)


def _db(instance="test_jung_ci"):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:")
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = instance
    db._init_sqlite_schema()
    return db


def test_relation_registration_only_binds_rows_already_stamped_for_instance():
    db = _db()
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES (?, 'User', ?, NULL, '2026-01-01', 'same', 'same')",
        ("same-user", "test_jung_ci"),
    )
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES (?, 'Admin', NULL, NULL, '2026-01-01', 'legacy', 'legacy')",
        ("admin-user",),
    )
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES (?, 'Admin', ?, NULL, '2026-01-01', 'other', 'other')",
        ("admin-user", "other_instance"),
    )
    db.conn.commit()
    relation = db.register_agent_relation(
        agent_instance="test_jung_ci", participant_user_id="same-user",
        consent_status="granted",
    )
    rows = db.conn.execute(
        "SELECT user_id, agent_instance, relation_id FROM conversations ORDER BY user_id, agent_instance"
    ).fetchall()
    by_user = {(row[0], row[1]): row[2] for row in rows}
    assert by_user[("same-user", "test_jung_ci")] == relation
    assert by_user[("admin-user", None)] is None
    assert by_user[("admin-user", "other_instance")] is None


def test_participant_inventory_masks_global_legacy_and_checks_instance_claim():
    db = _db()
    db.register_agent_relation(agent_instance="test_jung_ci", participant_user_id="p1", consent_status="granted")
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES ('p1', 'P1', 'test_jung_ci', NULL, '2026-01-01', 'private marker', 'private marker')"
    )
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES ('admin-old', 'Admin', NULL, NULL, '2026-01-01', 'legacy marker', 'legacy marker')"
    )
    db.conn.commit()
    report = historical_memory_inventory(db, participant_user_id="p1")
    assert report["available"] is True
    assert report["no_silent_migration"] is True
    assert report["legacy_unscoped"] is None
    assert report["unscoped_without_instance_quarantined"] is None
    assert "private marker" not in repr(report)
    assert "legacy marker" not in repr(report)
    refused = historical_memory_inventory(db, participant_user_id="p1", agent_instance="other_instance")
    assert refused["available"] is False
    assert refused["reason"] == "agent_instance_authentication_mismatch"


def test_internal_inventory_reports_text_free_quarantine_counts():
    db = _db()
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES ('admin-old', 'Admin', NULL, NULL, '2026-01-01', 'private marker', 'private marker')"
    )
    db.conn.commit()
    report = internal_historical_memory_inventory(db)
    assert report["available"] is True
    assert report["no_silent_migration"] is True
    assert report["unscoped_without_instance_quarantined"]
    assert "private marker" not in repr(report)


def test_internal_inventory_counts_relation_null_rows_as_legacy():
    db = _db()
    relation_id = db.register_agent_relation(
        agent_instance="test_jung_ci", participant_user_id="bound-user",
        consent_status="granted",
    )
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES ('bound-user', 'Bound', 'test_jung_ci', NULL, '2026-01-01', 'legacy', 'legacy')"
    )
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES ('bound-user', 'Bound', 'test_jung_ci', ?, '2026-01-02', 'scoped', 'scoped')",
        (relation_id,),
    )
    db.conn.commit()

    internal = internal_historical_memory_inventory(db)
    counts = internal["domains"]["conversations"]["conversations"]
    assert counts["instance_scoped"] == 1
    assert counts["instance_legacy_unscoped"] == 1
    participant = historical_memory_inventory(db, participant_user_id="bound-user")
    participant_counts = participant["domains"]["conversations"]["conversations"]
    assert participant_counts["instance_scoped"] == 1
    assert participant_counts["instance_legacy_unscoped"] is None
    assert participant["legacy_unscoped"] is None


def test_legacy_table_schema_fails_closed_with_stable_reason():
    db = _db()
    db.conn.execute("ALTER TABLE conversations RENAME TO conversations_scoped")
    db.conn.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, message TEXT)")
    db.conn.commit()
    report = internal_historical_memory_inventory(db)
    assert report["available"] is False
    assert report["reason"] == "admin_historical_memory_schema_unavailable"
