"""Regression tests for required history-source presence and schema contracts (PR #211)."""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Optional

import pytest

if not hasattr(sys.modules.get("openai"), "OpenAI"):
    _openai = types.ModuleType("openai")
    _openai.OpenAI = object
    sys.modules["openai"] = _openai
if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
    _anthropic = types.ModuleType("anthropic")
    _anthropic.Anthropic = object
    sys.modules["anthropic"] = _anthropic

import instance_config
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_attest import find_pre_cutoff_foreign_activity, parse_utc_timestamp
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.legacy_diary_history_specs import (
    IDENTITY_NUCLEAR_HISTORY_TABLES,
    IDENTITY_NUCLEAR_MIGRATION_FILE,
    REQUIRED_HISTORY_SPECS,
)
from scripts.migrate_legacy_agent_diary import (
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)
from tests.diary_attest_schema_helper import create_required_history_tables


class _ContractDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.agent_instance = "jung_v1"
        self._init_relations_schema()

    def resolve_relation_id(
        self,
        *,
        agent_instance: Optional[str] = None,
        participant_user_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> Optional[str]:
        if relation_id:
            rel = self.get_agent_relation(relation_id)
            if not rel:
                return None
            if participant_user_id and str(rel["participant_user_id"]) != str(participant_user_id):
                raise ValueError("relation_participant_mismatch")
            if agent_instance and str(rel["agent_instance"]) != str(agent_instance):
                return None
            return str(relation_id)
        return None


def _setup(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = sqlite3.connect(str(tmp_path / "contract.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', is_default INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        INSERT INTO agent_instances VALUES ('jung_v1', 'Jung v1', 'active', 1, '2026-10-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00');
        INSERT INTO agent_instances VALUES ('jung_openbot', 'Jung OpenBot', 'active', 0, '2026-12-15T14:59:04+00:00', '2026-12-15T14:59:04+00:00');
        """
    )
    create_required_history_tables(conn)
    # Add columns used by _verify_source_provenance for dream#1.
    conn.execute("DROP TABLE agent_dreams")
    conn.execute(
        "CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, "
        "agent_instance TEXT, origin_relation_id TEXT, created_at DATETIME, dream_content TEXT)"
    )
    conn.execute(
        "INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, '2026-12-10T08:00:00+00:00', 'legit')"
    )
    db = _ContractDB(conn)
    conn.executemany(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, "
        "relation_type, status, consent_status, created_at, updated_at) "
        "VALUES (?, ?, 'admin-main', 'operator', 'active', 'granted', ?, ?)",
        [
            ("rel-owner", "jung_v1", "2026-11-01T10:00:00+00:00", "2026-11-01T10:00:00+00:00"),
            ("rel-v2", "jung_openbot", "2026-12-15T14:59:04+00:00", "2026-12-15T14:59:04+00:00"),
        ],
    )
    conn.commit()
    root = tmp_path / "agent"
    root.mkdir()
    (root / "timeline.json").write_text(json.dumps([{"source": "dream#1"}]), encoding="utf-8")
    return conn, db, root


def _migrate(db, root: Path, *, apply: bool):
    return migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=apply, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )


def _verify(db, root: Path):
    return verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
    )


def _assert_blocked_all_modes(conn, db, root: Path, schema_sql: str, expected_finding: str) -> None:
    assert _migrate(db, root, apply=True)["status"] == "complete"
    manifest_complete = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.executescript(schema_sql)
    conn.commit()

    # dry-run and fresh --apply abort without writing manifest.
    (root / MANIFEST_FILENAME).unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _migrate(db, root, apply=apply_flag)
        msg = str(exc_info.value)
        assert "legacy_diary_attestation_foreign_pre_cutoff" in msg
        assert expected_finding in msg
    assert not (root / MANIFEST_FILENAME).exists()

    # Resume aborts without rewriting manifest.
    (root / MANIFEST_FILENAME).write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    assert expected_finding in str(exc_info.value)
    assert (root / MANIFEST_FILENAME).read_text(encoding="utf-8") == interrupted_text

    # --verify fails closed.
    (root / MANIFEST_FILENAME).write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    assert any(expected_finding in g for g in ver["provenance_gaps"])


@pytest.mark.parametrize(
    "schema_sql,expected_finding",
    [
        # Exact reviewer repro: dropped conversations table.
        ("DROP TABLE conversations", "conversations:table_missing"),
        # Missing or incompatible identification columns on conversations (empty table).
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, relation_id TEXT, timestamp DATETIME)",
            "conversations:instance_column_missing",
        ),
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance INTEGER, relation_id TEXT, timestamp DATETIME)",
            "conversations:instance_column_type_incompatible",
        ),
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, timestamp DATETIME)",
            "conversations:relation_column_missing",
        ),
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id BLOB, timestamp DATETIME)",
            "conversations:relation_column_type_incompatible",
        ),
        # Missing or incompatible date columns on conversations (empty table).
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT)",
            "conversations:timestamp_column_missing",
        ),
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, timestamp INTEGER)",
            "conversations:timestamp_column_type_incompatible",
        ),
        (
            "DROP TABLE conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, timestamp DATE)",
            "conversations:timestamp_column_type_incompatible",
        ),
        # Other required canonical history sources outside the original 7 tables.
        ("DROP TABLE agent_development", "agent_development:table_missing"),
        (
            "DROP TABLE agent_development; CREATE TABLE agent_development (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT)",
            "agent_development:timestamp_column_missing",
        ),
        ("DROP TABLE work_runs", "work_runs:table_missing"),
        ("DROP TABLE user_facts", "user_facts:table_missing"),
        ("DROP TABLE agent_will_states", "agent_will_states:table_missing"),
        ("DROP TABLE agent_hobby_artifacts", "agent_hobby_artifacts:table_missing"),
        ("DROP TABLE unesco_pilot_data", "unesco_pilot_data:table_missing"),
        (
            "DROP TABLE unesco_pilot_data; CREATE TABLE unesco_pilot_data (id INTEGER PRIMARY KEY, created_at DATETIME)",
            "unesco_pilot_data:relation_column_missing",
        ),
        # Co-required optional group: rumination_* partially dropped or scope columns stripped.
        (
            "CREATE TABLE rumination_log (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, timestamp DATETIME)",
            "rumination_insights:table_missing",
        ),
        (
            "CREATE TABLE rumination_fragments (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, created_at DATETIME);"
            "CREATE TABLE rumination_tensions (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, first_detected_at DATETIME);"
            "CREATE TABLE rumination_insights (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, crystallized_at DATETIME);"
            "CREATE TABLE rumination_log (id INTEGER PRIMARY KEY, user_id TEXT, timestamp DATETIME)",
            "rumination_log:instance_column_missing",
        ),
        # Migration-gated optional group: schema_migrations proves 006 ran, then table dropped.
        (
            "CREATE TABLE schema_migrations (id INTEGER PRIMARY KEY, migration_file TEXT, success INTEGER);"
            f"INSERT INTO schema_migrations VALUES (1, '{IDENTITY_NUCLEAR_MIGRATION_FILE}', 1);",
            "agent_identity_core:table_missing",
        ),
        (
            "CREATE TABLE schema_migrations (id INTEGER PRIMARY KEY, migration_file TEXT)",
            "schema_migrations:column_missing",
        ),
        # Present optional table with ALL scope columns dropped.
        (
            "CREATE TABLE user_facts_v2 (id INTEGER PRIMARY KEY, user_id TEXT, created_at DATETIME)",
            "user_facts_v2:instance_column_missing",
        ),
        # Incompatible agent_relations scope column type.
        (
            "DROP TABLE agent_relations; CREATE TABLE agent_relations (relation_id INTEGER, agent_instance TEXT, participant_user_id TEXT, relation_type TEXT, status TEXT, consent_status TEXT, created_at TEXT, updated_at TEXT);"
            "INSERT INTO agent_relations VALUES (1, 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-11-01T10:00:00+00:00', '2026-11-01T10:00:00+00:00');"
            "INSERT INTO agent_relations VALUES (2, 'jung_openbot', 'admin-main', 'operator', 'active', 'granted', '2026-12-15T14:59:04+00:00', '2026-12-15T14:59:04+00:00');",
            "agent_relations:column_type_incompatible",
        ),
    ],
)
def test_missing_or_incompatible_required_history_blocks_all_modes(
    monkeypatch, tmp_path: Path, schema_sql: str, expected_finding: str
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    if "DROP TABLE agent_relations" in schema_sql:
        # Run helper directly because _validate_target_binding queries agent_relations.
        conn.executescript(schema_sql)
        conn.commit()
        cutoff_dt = parse_utc_timestamp("2026-12-15T14:59:04+00:00")
        assert cutoff_dt is not None
        assert expected_finding in find_pre_cutoff_foreign_activity(
            conn, canonical_instance="jung_v1", cutoff_dt=cutoff_dt
        )
        return
    _assert_blocked_all_modes(conn, db, root, schema_sql, expected_finding)


def test_complete_identity_nuclear_group_passes_and_missing_member_fails(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(
        "CREATE TABLE schema_migrations (id INTEGER PRIMARY KEY, migration_file TEXT, success INTEGER)"
    )
    conn.execute(
        "INSERT INTO schema_migrations VALUES (1, ?, 1)",
        (IDENTITY_NUCLEAR_MIGRATION_FILE,),
    )
    for tbl in IDENTITY_NUCLEAR_HISTORY_TABLES:
        conn.execute(
            f'CREATE TABLE "{tbl}" (id INTEGER PRIMARY KEY, agent_instance TEXT, '
            f'origin_relation_id TEXT, created_at TIMESTAMP)'
        )
    conn.commit()
    assert _migrate(db, root, apply=False)["status"] == "dry_run"
    assert _migrate(db, root, apply=True)["status"] == "complete"
    assert _verify(db, root)["ok"] is True

    _assert_blocked_all_modes(
        conn, db, root, "DROP TABLE agent_agency_memory", "agent_agency_memory:table_missing"
    )


def test_required_history_specs_match_real_hybrid_database_manager(monkeypatch, tmp_path: Path):
    """Prevent drift between REQUIRED_HISTORY_SPECS and HybridDatabaseManager."""
    from core import config
    from core.database import HybridDatabaseManager

    db_path = tmp_path / "real_schema.sqlite"
    monkeypatch.setattr(config.Config, "SQLITE_PATH", str(db_path))
    monkeypatch.setenv("SQLITE_PATH", str(db_path))
    db = HybridDatabaseManager()
    conn = db.conn
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        scoped_tables = set()
        for (raw_name,) in rows:
            name = str(raw_name)
            if name in ("agent_instances", "agent_relations"):
                continue
            cols = {
                str(r[1])
                for r in conn.execute(f'PRAGMA table_info("{name}")').fetchall()
            }
            if cols & {"agent_instance", "relation_id", "origin_relation_id"}:
                scoped_tables.add(name)
        assert scoped_tables == set(REQUIRED_HISTORY_SPECS)

        cutoff_dt = parse_utc_timestamp("2026-12-15T14:59:04+00:00")
        assert cutoff_dt is not None
        assert find_pre_cutoff_foreign_activity(
            conn, canonical_instance="jung_v1", cutoff_dt=cutoff_dt
        ) == []

        conn.execute("DROP TABLE conversations")
        conn.commit()
        assert "conversations:table_missing" in find_pre_cutoff_foreign_activity(
            conn, canonical_instance="jung_v1", cutoff_dt=cutoff_dt
        )
    finally:
        conn.close()
