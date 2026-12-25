"""Regression tests for strict resume validation of pre-multiinstance attestation (PR #211)."""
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
from agent_diary import resolve_agent_diary_dir
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.migrate_legacy_agent_diary import (
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)
from tests.diary_attest_schema_helper import create_required_history_tables


class _ResumeDB(RelationsDatabaseMixin):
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


def _setup_partial_migration(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "resume.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            org_id TEXT,
            host_kind TEXT NOT NULL DEFAULT 'native',
            description TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            is_default INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at)
        VALUES ('jung_v1', 'Jung v1', 'active', 1, '2026-10-01T00:00:00', '2026-10-01T00:00:00');
        INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at)
        VALUES ('jung_openbot', 'Jung OpenBot', 'active', 0, '2026-12-15T14:59:04', '2026-12-15T14:59:04');
        CREATE TABLE agent_dreams (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            origin_relation_id TEXT, created_at TEXT, dream_content TEXT
        );
        CREATE TABLE agent_meta_consciousness (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            created_at TEXT, dominant_form TEXT
        );
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY, agent_instance TEXT, source_refs TEXT,
            created_at TEXT, output_summary TEXT
        );
        CREATE TABLE consciousness_loop_events (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
            started_at TEXT, completed_at TEXT, created_at TEXT, output_summary TEXT
        );
        CREATE TABLE consciousness_loop_artifacts (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
            created_at TEXT, summary TEXT
        );
        CREATE TABLE consciousness_loop_state (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL UNIQUE,
            phase_started_at TEXT, phase_deadline_at TEXT,
            last_cycle_completed_at TEXT, updated_at TEXT, notes TEXT
        );
        CREATE TABLE consciousness_phase_pulses (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
            scheduled_at TEXT, executed_at TEXT, created_at TEXT,
            updated_at TEXT, last_error TEXT
        );
        INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, '2026-12-10 08:00:00', 'd1');
        INSERT INTO agent_dreams VALUES (2, 'admin-main', NULL, 'rel-owner', '2026-12-11 08:00:00', 'd2');
        INSERT INTO agent_meta_consciousness VALUES (1, 'admin-main', 'jung_v1', '2026-12-12 08:00:00', 'm1');
        INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-13 08:00:00', 'l1');
        INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', '[]', '2026-12-14 08:00:00', 'l2');
        """
    )
    create_required_history_tables(conn)
    db = _ResumeDB(conn)
    conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', ?, ?)
        """,
        [
            ("rel-owner", "jung_v1", "admin-main", "2026-11-01T10:00:00", "2026-11-01T10:00:00"),
            ("rel-v2", "jung_openbot", "admin-main", "2026-12-15T14:59:04", "2026-12-15T14:59:04"),
        ],
    )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "timeline.json").write_text(
        json.dumps([
            {"kind": "dream", "source": "dream#1"},
            {"kind": "dream", "source": "dream#2"},
            {"kind": "meta", "source": "meta#1"},
            {"kind": "loop", "source": "loop#1"},
            {"kind": "loop", "source": "loop#2"},
        ]),
        encoding="utf-8",
    )
    (root / "sessions" / "2026-12-14.md").write_text("- dream#1\n- meta#1\n- loop#1\n", encoding="utf-8")

    # Initial complete migration, then simulate interruption with one file missing.
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )
    assert res["status"] == "complete"
    dest_dir = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")
    pending_file = dest_dir / "sessions" / "2026-12-14.md"
    pending_file.unlink()
    mpath = root / MANIFEST_FILENAME
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    manifest["status"] = "in_progress"
    mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return conn, db, root, mpath, pending_file


def test_resume_rejects_count_drift_without_overwriting_manifest_or_copying(monkeypatch, tmp_path: Path):
    conn, db, root, mpath, pending_file = _setup_partial_migration(monkeypatch, tmp_path)
    before_manifest = mpath.read_bytes()

    # Reproduce Gestor de código's exact scenario: 5 -> 4 attested rows.
    conn.execute("UPDATE agent_dreams SET agent_instance = 'jung_v1' WHERE id = 1")
    conn.commit()

    with pytest.raises(ValueError, match="legacy_diary_attestation_mismatch"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert mpath.read_bytes() == before_manifest
    assert not pending_file.exists()

    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is False


@pytest.mark.parametrize(
    "bad_record",
    [
        "not-a-dict",
        None,
        {"attested_by_operator": False, "canonical_instance": "jung_v1", "cutoff_created_at": "2026-12-15T14:59:04+00:00", "cutoff_source_table": "agent_instances", "cutoff_source_id": "jung_openbot", "attested_total": 5, "attested_by_table": {"agent_dreams": 2, "agent_meta_consciousness": 1, "consciousness_loop_phase_results": 2}},
        {"attested_by_operator": True, "canonical_instance": "jung_other", "cutoff_created_at": "2026-12-15T14:59:04+00:00", "cutoff_source_table": "agent_instances", "cutoff_source_id": "jung_openbot", "attested_total": 5, "attested_by_table": {"agent_dreams": 2, "agent_meta_consciousness": 1, "consciousness_loop_phase_results": 2}},
        {"attested_by_operator": True, "canonical_instance": "jung_v1", "cutoff_created_at": "2026-12-15", "cutoff_source_table": "agent_instances", "cutoff_source_id": "jung_openbot", "attested_total": 5, "attested_by_table": {"agent_dreams": 2, "agent_meta_consciousness": 1, "consciousness_loop_phase_results": 2}},
        {"attested_by_operator": True, "canonical_instance": "jung_v1", "cutoff_created_at": "2026-12-15T14:59:04+00:00", "cutoff_source_table": "agent_instances", "cutoff_source_id": "jung_openbot", "attested_total": 99, "attested_by_table": {"agent_dreams": 2, "agent_meta_consciousness": 1, "consciousness_loop_phase_results": 2}},
        {"attested_by_operator": True, "canonical_instance": "jung_v1", "cutoff_created_at": "2026-12-15T14:59:04+00:00", "cutoff_source_table": "other_table", "cutoff_source_id": "jung_openbot", "attested_total": 5, "attested_by_table": {"agent_dreams": 2, "agent_meta_consciousness": 1, "consciousness_loop_phase_results": 2}},
        {"attested_by_operator": True, "canonical_instance": "jung_v1", "cutoff_created_at": "2026-12-15T14:59:04+00:00", "cutoff_source_table": "agent_instances", "cutoff_source_id": "", "attested_total": 5, "attested_by_table": {"agent_dreams": 2, "agent_meta_consciousness": 1, "consciousness_loop_phase_results": 2}},
    ],
)
def test_resume_rejects_invalid_prior_attestation_record(monkeypatch, tmp_path: Path, bad_record):
    _, db, root, mpath, pending_file = _setup_partial_migration(monkeypatch, tmp_path)
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    manifest["pre_multiinstance_attestation"] = bad_record
    mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    before_manifest = mpath.read_bytes()

    with pytest.raises(ValueError, match="legacy_diary_attestation_manifest_invalid"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert mpath.read_bytes() == before_manifest
    assert not pending_file.exists()


def test_resume_requires_flag_and_rejects_changed_source_relation(monkeypatch, tmp_path: Path):
    conn, db, root, mpath, pending_file = _setup_partial_migration(monkeypatch, tmp_path)
    before_manifest = mpath.read_bytes()

    with pytest.raises(ValueError, match="legacy_diary_attestation_flag_required_on_resume"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=False,
        )
    assert mpath.read_bytes() == before_manifest
    assert not pending_file.exists()

    # Same timestamp, different earlier source instance_id -> rejected without writes.
    conn.execute(
        """
        INSERT INTO agent_instances (
            instance_id, display_name, status, is_default, created_at, updated_at
        ) VALUES ('jung_aaa', 'AAA', 'active', 0, '2026-12-15T14:59:04', '2026-12-15T14:59:04')
        """
    )
    conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES ('rel-aaa', 'jung_aaa', 'admin-main', 'operator', 'active', 'granted',
                  '2026-12-15T14:59:04', '2026-12-15T14:59:04')
        """
    )
    conn.commit()
    with pytest.raises(ValueError, match="legacy_diary_attestation_cutoff_mismatch"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert mpath.read_bytes() == before_manifest
    assert not pending_file.exists()


def test_resume_idempotent_when_cutoff_origin_and_counts_match(monkeypatch, tmp_path: Path):
    _, db, root, mpath, pending_file = _setup_partial_migration(monkeypatch, tmp_path)
    resumed = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )
    assert resumed["status"] == "complete"
    assert resumed["totals"]["copied"] == 1
    assert resumed["totals"]["identical"] == 1
    assert pending_file.is_file()
    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is True
    assert json.loads(mpath.read_text(encoding="utf-8"))["pre_multiinstance_attestation"]["attested_total"] == 5


@pytest.mark.parametrize("bad_rel_id", ["", "   ", None])
def test_blank_other_instance_relation_id_blocks_dry_run_apply_and_verify(monkeypatch, tmp_path: Path, bad_rel_id):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "blank_rel.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', is_default INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        INSERT INTO agent_instances VALUES ('jung_v1', 'Jung v1', 'active', 1, '2026-10-01T00:00:00', '2026-10-01T00:00:00');
        INSERT INTO agent_instances VALUES ('jung_openbot', 'Jung OpenBot', 'active', 0, '2026-12-15T14:59:04', '2026-12-15T14:59:04');
        CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, origin_relation_id TEXT, created_at TEXT);
        INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, '2026-12-10 08:00:00');
        """
    )
    create_required_history_tables(conn)
    db = _ResumeDB(conn)
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, status, consent_status, created_at, updated_at) "
        "VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-11-01T10:00:00', '2026-11-01T10:00:00')"
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, status, consent_status, created_at, updated_at) "
        "VALUES (?, 'jung_openbot', 'admin-main', 'operator', 'active', 'granted', '2026-12-15T14:59:04', '2026-12-15T14:59:04')",
        (bad_rel_id,),
    )
    conn.commit()
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Resumo dream#1.\n", encoding="utf-8")
    dest_dir = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")

    for do_apply in (False, True):
        with pytest.raises(ValueError, match="blank_relation_id:jung_openbot"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=do_apply, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
            )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest_dir.exists()

    # Verify must also fail closed when live DB has blank relation_id.
    (root / MANIFEST_FILENAME).write_text(
        json.dumps({
            "schema_version": 1, "status": "complete", "origin_class": "migrated_legacy_root",
            "agent_instance": "jung_v1", "relation_id": "rel-owner", "participant_user_id": "admin-main",
            "confirmed_by_operator": True, "files": [],
            "pre_multiinstance_attestation": {
                "attested_by_operator": True, "canonical_instance": "jung_v1",
                "cutoff_created_at": "2026-12-15T14:59:04+00:00",
                "cutoff_source_table": "agent_instances", "cutoff_source_id": "jung_openbot",
                "attested_total": 1, "attested_by_table": {"agent_dreams": 1},
            },
        }),
        encoding="utf-8",
    )
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert any("blank_relation_id:jung_openbot" in g for g in ver["provenance_gaps"])


def test_incomplete_attestation_context_aborts_before_any_write(monkeypatch, tmp_path: Path):
    import scripts.migrate_legacy_agent_diary as mod

    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = sqlite3.connect(str(tmp_path / "ctx.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY, display_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', is_default INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        INSERT INTO agent_instances VALUES ('jung_v1', 'Jung v1', 'active', 1, '2026-10-01T00:00:00', '2026-10-01T00:00:00');
        INSERT INTO agent_instances VALUES ('jung_openbot', 'Jung OpenBot', 'active', 0, '2026-12-15T14:59:04', '2026-12-15T14:59:04');
        CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, origin_relation_id TEXT, created_at TEXT);
        INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, '2026-12-10 08:00:00');
        """
    )
    create_required_history_tables(conn)
    db = _ResumeDB(conn)
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, status, consent_status, created_at, updated_at) "
        "VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-11-01T10:00:00', '2026-11-01T10:00:00')"
    )
    conn.commit()
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Resumo dream#1.\n", encoding="utf-8")
    dest_dir = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")

    from datetime import datetime, timezone
    monkeypatch.setattr(
        mod, "prepare_attestation_context",
        lambda *_a, **_kw: ("2026-12-15T14:59:04+00:00", datetime(2026, 12, 15, 14, 59, 4, tzinfo=timezone.utc), "agent_instances", "", {}, []),
    )
    with pytest.raises(ValueError, match="legacy_diary_attestation_context_incomplete"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest_dir.exists()
