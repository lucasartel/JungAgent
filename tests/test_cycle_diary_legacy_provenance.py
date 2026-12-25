"""Regression tests for fail-closed legacy provenance and diary development scope (PR #209)."""
from __future__ import annotations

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
from agent_development import evaluate_agent_development
from agent_diary import AgentDiaryWriter
from core.db.relations import RelationsDatabaseMixin
from scripts.migrate_legacy_agent_diary import (
    MANIFEST_FILENAME,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _ProvTestDB(RelationsDatabaseMixin):
    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        agent_instance: str = "jung_v1",
        resolved_relation: Optional[str] = None,
    ) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._resolved_relation = resolved_relation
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
        return self._resolved_relation


def _register_owner(db: _ProvTestDB, rel_id: str = "rel-owner", user_id: str = "admin-main") -> None:
    db.conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, 'jung_v1', ?, 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """,
        (rel_id, user_id),
    )
    db.conn.commit()


def _new_conn(tmp_path: Path, name: str = "prov.sqlite") -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / name))
    conn.row_factory = sqlite3.Row
    return conn


def test_migration_fails_closed_on_missing_row(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Memória com referência ausente conversation#99.\n", encoding="utf-8")

    conn = _new_conn(tmp_path)
    conn.execute("CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT)")
    db = _ProvTestDB(conn)
    _register_owner(db)

    dry = migrate_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert dry["status"] == "unverified"
    assert dry["db_provenance"]["missing_rows"] == ["conversation#99"]

    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:row_missing:conversation#99"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not (root / "instances").exists()
    conn.close()


def test_migration_fails_closed_on_missing_table(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Memória com tabela ausente dream#7.\n", encoding="utf-8")

    conn = _new_conn(tmp_path)
    db = _ProvTestDB(conn)
    _register_owner(db)

    dry = migrate_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert dry["status"] == "unverified"
    assert dry["db_provenance"]["skipped_tables"] == ["agent_dreams"]

    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:table_missing:agent_dreams"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not (root / "instances").exists()
    conn.close()


@pytest.mark.parametrize(
    "ddl,insert_sql,expected_reason",
    [
        (
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT)",
            "INSERT INTO conversations (id, agent_instance, relation_id) VALUES (1, 'jung_v1', NULL)",
            "user_column_missing:conversation#1",
        ),
        (
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT)",
            "INSERT INTO conversations (id, user_id, agent_instance, relation_id) VALUES (1, NULL, 'jung_v1', NULL)",
            "user_id_empty:conversation#1",
        ),
    ],
)
def test_migration_fails_closed_on_unverifiable_owner_column(
    monkeypatch, tmp_path: Path, ddl: str, insert_sql: str, expected_reason: str
):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Memória sem dono comprovável conversation#1.\n", encoding="utf-8")

    conn = _new_conn(tmp_path)
    conn.execute(ddl)
    conn.execute(insert_sql)
    conn.commit()
    db = _ProvTestDB(conn)
    _register_owner(db)

    with pytest.raises(ValueError, match=f"legacy_diary_source_provenance_unverified:{expected_reason}"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not (root / "instances").exists()
    conn.close()


def test_verify_rejects_symlink_root_before_manifest_read(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_root = tmp_path / "link_agent"
    link_root.symlink_to(real_dir)

    conn = _new_conn(tmp_path)
    db = _ProvTestDB(conn)
    _register_owner(db)

    with pytest.raises(ValueError, match="legacy_diary_symlink_rejected"):
        verify_legacy_agent_diary(db, link_root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    conn.close()


def test_diary_writer_forwards_user_and_relation_to_development_eval(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-default")

    conn = _new_conn(tmp_path)
    db = _ProvTestDB(conn, agent_instance="jung_v1", resolved_relation="rel-part")
    _register_owner(db, rel_id="rel-part", user_id="participant-2")

    captured = {}

    def _fake_eval(db_conn, cycle_id=None, base_dir=None, **kwargs):
        captured.update(kwargs)
        captured["base_dir"] = Path(base_dir)
        return {"success": True}

    import agent_development

    monkeypatch.setattr(agent_development, "evaluate_agent_development", _fake_eval)

    writer = AgentDiaryWriter(db, tmp_path / "agent", user_id="participant-2", agent_instance="jung_v1")
    writer.write_daily_entry("2026-12-25", regenerate_profile=False, evaluate_development=True, development_use_llm=False)

    assert captured["user_id"] == "participant-2"
    assert captured["relation_id"] == "rel-part"
    assert captured["base_dir"] == tmp_path / "agent" / "instances" / "jung_v1" / "relations" / "rel-part"
    conn.close()


def test_evaluate_agent_development_scopes_row_by_user_and_relation(tmp_path: Path):
    conn = _new_conn(tmp_path)
    conn.execute(
        """
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            agent_instance TEXT,
            relation_id TEXT,
            phase INTEGER DEFAULT 0,
            total_interactions INTEGER DEFAULT 0,
            self_awareness_score REAL DEFAULT 0.0,
            moral_complexity_score REAL DEFAULT 0.0,
            emotional_depth_score REAL DEFAULT 0.0,
            autonomy_score REAL DEFAULT 0.0,
            depth_level REAL DEFAULT 0.0,
            autonomy_level REAL DEFAULT 0.0,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    db = _ProvTestDB(conn, agent_instance="jung_openbot", resolved_relation="rel-a")
    result = evaluate_agent_development(
        db, cycle_id="2026-12-25", base_dir=tmp_path / "empty",
        user_id="user-b", relation_id="rel-b", use_llm=False,
    )
    assert result["skipped"] is True
    rows = conn.execute("SELECT user_id, agent_instance, relation_id FROM agent_development").fetchall()
    assert [(r["user_id"], r["agent_instance"], r["relation_id"]) for r in rows] == [
        ("user-b", "jung_openbot", "rel-b")
    ]
    conn.close()
