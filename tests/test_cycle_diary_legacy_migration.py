"""Regression tests for explicit, proven-link legacy jung_v1 diary migration (PR #209)."""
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
from agent_diary import AgentDiaryWriter
from core.db.relations import RelationsDatabaseMixin
from scripts.migrate_legacy_agent_diary import (
    MANIFEST_FILENAME,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _MigrationTestDB(RelationsDatabaseMixin):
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
        if self._resolved_relation is not None:
            return self._resolved_relation
        return super().resolve_relation_id(
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
        )


def _setup_db(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / "migration.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT, agent_instance TEXT, relation_id TEXT,
            timestamp TEXT, user_input TEXT, ai_response TEXT,
            tension_level REAL, affective_charge REAL, existential_depth REAL,
            platform TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL, agent_instance TEXT, relation_id TEXT,
            phase INTEGER DEFAULT 0, total_interactions INTEGER DEFAULT 0,
            self_awareness_score REAL DEFAULT 0.0,
            moral_complexity_score REAL DEFAULT 0.0,
            emotional_depth_score REAL DEFAULT 0.0,
            autonomy_score REAL DEFAULT 0.0,
            depth_level REAL DEFAULT 0.0, autonomy_level REAL DEFAULT 0.0,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE work_artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT, title TEXT, excerpt TEXT, body TEXT,
            content_type TEXT, voice_mode TEXT, editorial_note TEXT,
            org_id TEXT, agent_instance TEXT, origin_class TEXT,
            origin_relation_id TEXT, created_at DATETIME, updated_at DATETIME
        );
        """
    )
    conn.commit()
    return conn


def _register(db: _MigrationTestDB, rel_id: str, *, instance: str, user_id: str, consent: str = "granted") -> None:
    db.conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', ?, '2026-12-01', '2026-12-01')
        """,
        (rel_id, instance, user_id, consent),
    )
    db.conn.commit()


def _seed_legacy_root(root: Path) -> None:
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "profile.md").write_text(
        "## Quem eu era\n"
        "HIST-OWNER-PROFILE memoria autobiografica consolidada com fonte conversation#1 e agent_development#1.\n",
        encoding="utf-8",
    )
    (root / "profile_meta.json").write_text(
        json.dumps({"cycle_id": "2026-12-20", "mode": "legacy", "event_count": 1, "source_count": 2}),
        encoding="utf-8",
    )
    (root / "timeline.json").write_text(
        json.dumps(
            [
                {
                    "event_id": "legacy:conv:1",
                    "date": "2026-12-20",
                    "timestamp": "2026-12-20T10:00:00",
                    "kind": "conversation",
                    "title": "HIST-OWNER-TIMELINE",
                    "summary": "Marco historico do admin",
                    "source": "conversation#1",
                }
            ]
        ),
        encoding="utf-8",
    )
    (root / "sessions" / "2026-12-20.md").write_text(
        "# Diario 2026-12-20\nHIST-OWNER-SESSION referencia conversation#1.\n",
        encoding="utf-8",
    )


def test_proven_legacy_migration_keeps_owner_continuity_and_blocks_other_relation(
    monkeypatch, tmp_path: Path
):
    from core.engine import JungianEngine
    from engines.expressive_action import handle_compose_essay_draft

    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")
    monkeypatch.setenv("AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    monkeypatch.setenv("AGENT_DIARY_DIR", str(root))

    conn = _setup_db(tmp_path)
    base_db = _MigrationTestDB(conn, agent_instance="jung_v1")
    _register(base_db, "rel-owner", instance="jung_v1", user_id="admin-main")
    _register(base_db, "rel-other", instance="jung_v1", user_id="other-user")

    conn.execute(
        """
        INSERT INTO conversations
            (id, user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (1, 'admin-main', 'jung_v1', NULL, '2026-12-20T10:00:00',
                'HIST-CONV', 'HIST-RESP', 'telegram')
        """
    )
    conn.execute(
        """
        INSERT INTO agent_development
            (id, user_id, agent_instance, relation_id, phase, total_interactions)
        VALUES (1, 'admin-main', 'jung_v1', NULL, 2, 10)
        """
    )
    conn.commit()
    _seed_legacy_root(root)

    owner_db = _MigrationTestDB(conn, agent_instance="jung_v1", resolved_relation="rel-owner")
    other_db = _MigrationTestDB(conn, agent_instance="jung_v1", resolved_relation="rel-other")

    # 1. Before explicit migration, neither Relation reads unscoped legacy root.
    engine_owner = JungianEngine.__new__(JungianEngine)
    engine_owner.db = owner_db
    engine_other = JungianEngine.__new__(JungianEngine)
    engine_other.db = other_db
    assert (
        engine_owner._build_autobiographical_profile_block(
            agent_instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        == ""
    )
    assert (
        engine_other._build_autobiographical_profile_block(
            agent_instance="jung_v1", relation_id="rel-other", user_id="other-user"
        )
        == ""
    )

    # 2. Dry-run writes nothing; apply without confirmation refuses.
    dry = migrate_legacy_agent_diary(
        owner_db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert dry["mode"] == "dry-run"
    assert dry["totals"]["would_copy"] == 4
    assert not (root / MANIFEST_FILENAME).exists()
    assert not (root / "instances" / "jung_v1" / "relations" / "rel-owner").exists()

    with pytest.raises(ValueError, match="legacy_diary_confirmation_required"):
        migrate_legacy_agent_diary(
            owner_db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main", apply=True
        )

    # 3. Confirmed migration copies to rel-owner and leaves legacy root untouched.
    applied = migrate_legacy_agent_diary(
        owner_db,
        root,
        instance="jung_v1",
        relation_id="rel-owner",
        user_id="admin-main",
        apply=True,
        confirm_legacy_owner=True,
    )
    assert applied["totals"]["copied"] == 4
    assert applied["manifest_written"] is True
    assert applied["db_provenance"]["matched"] == 2
    assert (root / "profile.md").exists()
    assert verify_legacy_agent_diary(
        owner_db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True

    # Idempotent re-run reports identical files.
    rerun = migrate_legacy_agent_diary(
        owner_db,
        root,
        instance="jung_v1",
        relation_id="rel-owner",
        user_id="admin-main",
        apply=True,
        confirm_legacy_owner=True,
    )
    assert rerun["totals"]["identical"] == 4
    assert rerun["totals"]["copied"] == 0

    # 4. Authorized owner preserves profile, timeline, and session continuity.
    owner_block = engine_owner._build_autobiographical_profile_block(
        agent_instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert "HIST-OWNER-PROFILE" in owner_block

    writer_owner = AgentDiaryWriter(owner_db, root, user_id="admin-main", agent_instance="jung_v1")
    writer_owner.write_daily_entry("2026-12-25", regenerate_profile=False, evaluate_development=False)
    merged_tl = json.loads(writer_owner.timeline_path.read_text(encoding="utf-8"))
    assert any(item.get("event_id") == "legacy:conv:1" for item in merged_tl)

    prompts = {}
    llm_stub = types.ModuleType("llm_providers")
    llm_stub.get_llm_response = lambda prompt, temperature=0.6, max_tokens=1500: (
        prompts.__setitem__("last", prompt) or "Ensaio."
    )
    monkeypatch.setitem(sys.modules, "llm_providers", llm_stub)
    res_owner = handle_compose_essay_draft(owner_db, {}, "admin-main")
    assert res_owner["status"] == "composed"
    for marker in ("HIST-OWNER-PROFILE", "HIST-OWNER-TIMELINE", "HIST-OWNER-SESSION"):
        assert marker in prompts["last"]

    # 5. Another Relation stays strictly blocked from reading or claiming legacy data.
    assert (
        engine_other._build_autobiographical_profile_block(
            agent_instance="jung_v1", relation_id="rel-other", user_id="other-user"
        )
        == ""
    )
    res_other = handle_compose_essay_draft(other_db, {}, "other-user")
    assert res_other["status"] == "composed"
    for marker in ("HIST-OWNER-PROFILE", "HIST-OWNER-TIMELINE", "HIST-OWNER-SESSION"):
        assert marker not in prompts["last"]

    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        migrate_legacy_agent_diary(
            other_db,
            root,
            instance="jung_v1",
            relation_id="rel-other",
            user_id="other-user",
            apply=True,
            confirm_legacy_owner=True,
        )

    # 6. Revoking owner immediately closes profile access.
    conn.execute("UPDATE agent_relations SET consent_status = 'revoked' WHERE relation_id = 'rel-owner'")
    conn.commit()
    assert (
        engine_owner._build_autobiographical_profile_block(
            agent_instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        == ""
    )
    conn.close()


def test_migration_refuses_cross_relation_provenance_and_invalid_targets(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    conn = _setup_db(tmp_path)
    db = _MigrationTestDB(conn, agent_instance="jung_v1")
    _register(db, "rel-owner", instance="jung_v1", user_id="admin-main")
    _register(db, "rel-other", instance="jung_v1", user_id="other-user")
    _register(db, "rel-revoked", instance="jung_v1", user_id="revoked-user", consent="revoked")
    _register(db, "rel-openbot", instance="jung_openbot", user_id="admin-main")

    # Conversation#1 actually belongs to rel-other -> must fail closed.
    conn.execute(
        """
        INSERT INTO conversations
            (id, user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (1, 'other-user', 'jung_v1', 'rel-other', '2026-12-20T10:00:00', 'X', 'Y', 'openbot')
        """
    )
    conn.commit()
    _seed_legacy_root(root)

    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:conversation#1"):
        migrate_legacy_agent_diary(
            db,
            root,
            instance="jung_v1",
            relation_id="rel-owner",
            user_id="admin-main",
            apply=True,
            confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not (root / "instances" / "jung_v1" / "relations" / "rel-owner").exists()

    with pytest.raises(ValueError, match="legacy_diary_only_canonical_root_instance_allowed"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_openbot", relation_id="rel-openbot", user_id="admin-main"
        )
    with pytest.raises(ValueError, match="legacy_diary_relation_participant_mismatch"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="wrong-user"
        )
    with pytest.raises(ValueError, match="relation_not_eligible"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-revoked", user_id="revoked-user"
        )
    conn.close()


def test_migration_rejects_symlinks_and_preserves_destination_conflicts(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    dest = root / "instances" / "jung_v1" / "relations" / "rel-owner"
    conn = _setup_db(tmp_path)
    db = _MigrationTestDB(conn, agent_instance="jung_v1")
    _register(db, "rel-owner", instance="jung_v1", user_id="admin-main")
    _seed_legacy_root(root)

    # Pre-existing differing destination file must never be overwritten.
    dest.mkdir(parents=True)
    (dest / "profile.md").write_text("EXISTING-DEST-CONTENT", encoding="utf-8")
    report = migrate_legacy_agent_diary(
        db,
        root,
        instance="jung_v1",
        relation_id="rel-owner",
        user_id="admin-main",
        apply=True,
        confirm_legacy_owner=True,
    )
    assert report["totals"]["conflict"] == 1
    assert (dest / "profile.md").read_text(encoding="utf-8") == "EXISTING-DEST-CONTENT"
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is False

    # Symlink inside sessions/ must fail closed.
    outside = tmp_path / "secret.md"
    outside.write_text("SECRET", encoding="utf-8")
    (root / "sessions" / "2026-12-21.md").symlink_to(outside)
    with pytest.raises(ValueError, match="legacy_diary_symlink_rejected"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
    conn.close()


@pytest.mark.parametrize(
    "bad_user,bad_instance,bad_rel",
    [
        ("other-user", "jung_v1", None),
        ("admin-main", "jung_openbot", None),
        ("admin-main", "jung_v1", "rel-other"),
    ],
)
def test_migration_refuses_cross_user_and_cross_instance_source_handles(
    monkeypatch, tmp_path: Path, bad_user: str, bad_instance: str, bad_rel: Optional[str]
):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    conn = _setup_db(tmp_path)
    db = _MigrationTestDB(conn, agent_instance="jung_v1")
    _register(db, "rel-owner", instance="jung_v1", user_id="admin-main")
    conn.execute(
        """
        INSERT INTO conversations
            (id, user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (1, ?, ?, ?, '2026-12-20T10:00:00', 'X', 'Y', 'telegram')
        """,
        (bad_user, bad_instance, bad_rel),
    )
    conn.commit()
    _seed_legacy_root(root)

    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:conversation#1"):
        migrate_legacy_agent_diary(
            db,
            root,
            instance="jung_v1",
            relation_id="rel-owner",
            user_id="admin-main",
            apply=True,
            confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    conn.close()


def test_migration_two_relations_same_instance_single_claim_lock(monkeypatch, tmp_path: Path):
    """Even when a second Relation exists in the same instance, claiming the
    legacy root for rel-a permanently prevents rel-b from claiming it."""
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    conn = _setup_db(tmp_path)
    db = _MigrationTestDB(conn, agent_instance="jung_v1")
    _register(db, "rel-a", instance="jung_v1", user_id="admin-main")
    _register(db, "rel-b", instance="jung_v1", user_id="second-admin")
    conn.execute(
        """
        INSERT INTO conversations
            (id, user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (1, 'admin-main', 'jung_v1', NULL, '2026-12-20T10:00:00', 'X', 'Y', 'telegram')
        """
    )
    conn.commit()
    _seed_legacy_root(root)

    res = migrate_legacy_agent_diary(
        db,
        root,
        instance="jung_v1",
        relation_id="rel-a",
        user_id="admin-main",
        apply=True,
        confirm_legacy_owner=True,
    )
    assert res["manifest_written"] is True

    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-b", user_id="second-admin"
        )
    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        migrate_legacy_agent_diary(
            db,
            root,
            instance="jung_v1",
            relation_id="rel-b",
            user_id="second-admin",
            apply=True,
            confirm_legacy_owner=True,
        )
    conn.close()
