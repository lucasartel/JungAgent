"""Regression tests proving multi-instance cutoff uses agent_instances and fails closed (PR #211)."""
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


class _HistoryDB(RelationsDatabaseMixin):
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


def _base_env(
    monkeypatch,
    tmp_path: Path,
    *,
    dream_ts: str = "2026-12-10T08:00:00",
    instance_created_at: Optional[str] = "2026-12-01T00:00:00+00:00",
    relation_created_at: Optional[str] = "2026-12-15T14:59:04+00:00",
    include_instances_table: bool = True,
    instance_status: str = "active",
):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = sqlite3.connect(str(tmp_path / "history.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT,
            agent_instance TEXT, origin_relation_id TEXT, created_at TEXT);
        CREATE TABLE agent_meta_consciousness (id INTEGER PRIMARY KEY, user_id TEXT,
            agent_instance TEXT, created_at TEXT);
        CREATE TABLE consciousness_loop_phase_results (id INTEGER PRIMARY KEY,
            agent_instance TEXT, source_refs TEXT, created_at TEXT);
        CREATE TABLE consciousness_loop_events (id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL, started_at TEXT, completed_at TEXT, created_at TEXT);
        CREATE TABLE consciousness_loop_artifacts (id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL, created_at TEXT);
        CREATE TABLE consciousness_loop_state (id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL UNIQUE, phase_started_at TEXT,
            phase_deadline_at TEXT, last_cycle_completed_at TEXT, updated_at TEXT);
        CREATE TABLE consciousness_phase_pulses (id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL, scheduled_at TEXT, executed_at TEXT,
            created_at TEXT, updated_at TEXT);
        """
    )
    create_required_history_tables(conn)
    conn.execute(
        "INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, ?)", (dream_ts,)
    )
    if include_instances_table:
        conn.execute(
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
            )
            """
        )
        conn.execute(
            "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
            "VALUES ('jung_v1', 'Jung v1', 'active', 1, '2026-10-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00')"
        )
        if instance_created_at is not None:
            conn.execute(
                "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
                "VALUES ('jung_openbot', 'Jung OpenBot', ?, 0, ?, ?)",
                (instance_status, instance_created_at, instance_created_at),
            )
    db = _HistoryDB(conn)
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, "
        "relation_type, status, consent_status, created_at, updated_at) "
        "VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', "
        "'2026-11-01T10:00:00+00:00', '2026-11-01T10:00:00+00:00')"
    )
    if relation_created_at is not None:
        conn.execute(
            "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, "
            "relation_type, status, consent_status, created_at, updated_at) "
            "VALUES ('rel-v2', 'jung_openbot', 'admin-main', 'operator', 'active', 'granted', ?, ?)",
            (relation_created_at, relation_created_at),
        )
    conn.commit()
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Resumo dream#1.\n", encoding="utf-8")
    dest_dir = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")
    return conn, db, root, dest_dir


def _write_in_progress_manifest(root: Path, att: dict, status: str = "in_progress") -> Path:
    mpath = root / MANIFEST_FILENAME
    mpath.write_text(
        json.dumps({
            "schema_version": 1,
            "status": status,
            "origin_class": "migrated_legacy_root",
            "agent_instance": "jung_v1",
            "relation_id": "rel-owner",
            "participant_user_id": "admin-main",
            "confirmed_by_operator": True,
            "files": [],
            "pre_multiinstance_attestation": att,
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    return mpath


def test_instance_created_before_first_relation_blocks_row_between_dates(monkeypatch, tmp_path: Path):
    """Exact blocker repro: instance Dec 1, row Dec 10, first Relation Dec 15."""
    conn, db, root, dest_dir = _base_env(
        monkeypatch, tmp_path,
        dream_ts="2026-12-10T08:00:00+00:00",
        instance_created_at="2026-12-01T00:00:00+00:00",
        relation_created_at="2026-12-15T14:59:04+00:00",
    )
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:instance_empty:dream#1"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest_dir.exists()

    # Verify against a forged/stale manifest anchored on the Dec 15 Relation must fail.
    _write_in_progress_manifest(root, {
        "attested_by_operator": True,
        "canonical_instance": "jung_v1",
        "cutoff_created_at": "2026-12-15T14:59:04+00:00",
        "cutoff_source_table": "agent_relations",
        "cutoff_source_id": "rel-v2",
        "attested_total": 1,
        "attested_by_table": {"agent_dreams": 1},
    }, status="complete")
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert any("attestation_cutoff_mismatch" in g for g in ver["provenance_gaps"])
    assert any("instance_empty:dream#1" in g for g in ver["provenance_gaps"])
    conn.close()


def test_row_strictly_before_instance_creation_succeeds_and_records_source(monkeypatch, tmp_path: Path):
    conn, db, root, _ = _base_env(
        monkeypatch, tmp_path,
        dream_ts="2026-11-30T23:59:59+00:00",
        instance_created_at="2026-12-01T00:00:00+00:00",
        relation_created_at="2026-12-15T14:59:04+00:00",
    )
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )
    assert res["status"] == "complete"
    att = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))["pre_multiinstance_attestation"]
    assert att["cutoff_created_at"] == "2026-12-01T00:00:00+00:00"
    assert att["cutoff_source_table"] == "agent_instances"
    assert att["cutoff_source_id"] == "jung_openbot"
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is True
    conn.close()


def test_archived_instance_without_any_relation_still_sets_cutoff(monkeypatch, tmp_path: Path):
    conn, db, root, dest_dir = _base_env(
        monkeypatch, tmp_path,
        dream_ts="2026-12-01T00:00:00+00:00",  # equal to cutoff -> rejected
        instance_created_at="2026-12-01T00:00:00+00:00",
        relation_created_at=None,
        instance_status="archived",
    )
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:instance_empty:dream#1"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest_dir.exists()
    conn.close()


def test_resume_rejects_earlier_instance_creation_without_writes(monkeypatch, tmp_path: Path):
    conn, db, root, dest_dir = _base_env(
        monkeypatch, tmp_path,
        dream_ts="2026-11-20T00:00:00+00:00",
        instance_created_at="2026-12-15T14:59:04+00:00",
        relation_created_at="2026-12-15T14:59:04+00:00",
    )
    mpath = _write_in_progress_manifest(root, {
        "attested_by_operator": True,
        "canonical_instance": "jung_v1",
        "cutoff_created_at": "2026-12-15T14:59:04+00:00",
        "cutoff_source_table": "agent_instances",
        "cutoff_source_id": "jung_openbot",
        "attested_total": 1,
        "attested_by_table": {"agent_dreams": 1},
    })
    before = mpath.read_bytes()

    # Backdated/earlier instance creation makes prior cutoff unsafe -> fail closed.
    conn.execute(
        "UPDATE agent_instances SET created_at = '2026-12-01T00:00:00+00:00' WHERE instance_id = 'jung_openbot'"
    )
    conn.commit()
    with pytest.raises(ValueError, match="legacy_diary_attestation_cutoff_mismatch"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert mpath.read_bytes() == before
    assert not dest_dir.exists()
    conn.close()


@pytest.mark.parametrize(
    ("setup_mode", "expected_err"),
    [
        ("drop_table", "agent_instances_table_missing"),
        ("missing_created_at_col", "agent_instances_column_missing"),
        ("missing_instance_record", "missing_instance_record:jung_openbot"),
        ("invalid_ts", "invalid_instance_created_at:jung_openbot"),
        ("date_only_ts", "invalid_instance_created_at:jung_openbot"),
        ("blank_instance_id", "blank_agent_instance"),
    ],
)
def test_missing_or_incomplete_instance_history_fails_apply_resume_and_verify(
    monkeypatch, tmp_path: Path, setup_mode: str, expected_err: str
):
    include_table = setup_mode != "drop_table"
    inst_ts = None if setup_mode == "missing_instance_record" else "2026-12-15T14:59:04+00:00"
    conn, db, root, dest_dir = _base_env(
        monkeypatch, tmp_path,
        dream_ts="2026-12-10T08:00:00+00:00",
        instance_created_at=inst_ts,
        relation_created_at="2026-12-15T14:59:04+00:00",
        include_instances_table=include_table,
    )
    if setup_mode == "missing_created_at_col":
        conn.execute("DROP TABLE agent_instances")
        conn.execute("CREATE TABLE agent_instances (instance_id TEXT PRIMARY KEY, display_name TEXT)")
        conn.execute("INSERT INTO agent_instances VALUES ('jung_openbot', 'OpenBot')")
    elif setup_mode == "invalid_ts":
        conn.execute("UPDATE agent_instances SET created_at = 'not-a-date' WHERE instance_id = 'jung_openbot'")
    elif setup_mode == "date_only_ts":
        conn.execute("UPDATE agent_instances SET created_at = '2026-12-01' WHERE instance_id = 'jung_openbot'")
    elif setup_mode == "blank_instance_id":
        conn.execute("DROP TABLE agent_instances")
        conn.execute("CREATE TABLE agent_instances (instance_id TEXT, created_at TEXT)")
        conn.execute("INSERT INTO agent_instances VALUES ('   ', '2026-12-01T00:00:00+00:00')")
    conn.commit()

    # 1. Fresh apply fails closed without creating manifest or copying files.
    with pytest.raises(ValueError, match=expected_err):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest_dir.exists()

    # 2. Resume fails closed without modifying manifest or copying files.
    mpath = _write_in_progress_manifest(root, {
        "attested_by_operator": True,
        "canonical_instance": "jung_v1",
        "cutoff_created_at": "2026-12-15T14:59:04+00:00",
        "cutoff_source_table": "agent_instances",
        "cutoff_source_id": "jung_openbot",
        "attested_total": 1,
        "attested_by_table": {"agent_dreams": 1},
    })
    before = mpath.read_bytes()
    with pytest.raises(ValueError, match=expected_err):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert mpath.read_bytes() == before
    assert not dest_dir.exists()

    # 3. Verify fails closed and reports the provenance error.
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert any(expected_err in g for g in ver["provenance_gaps"])
    conn.close()


def test_legacy_manifest_without_source_table_rejected_on_resume_and_verify(monkeypatch, tmp_path: Path):
    conn, db, root, dest_dir = _base_env(
        monkeypatch, tmp_path,
        dream_ts="2026-11-30T00:00:00+00:00",
        instance_created_at="2026-12-01T00:00:00+00:00",
        relation_created_at="2026-12-15T14:59:04+00:00",
    )
    mpath = _write_in_progress_manifest(root, {
        "attested_by_operator": True,
        "canonical_instance": "jung_v1",
        "cutoff_created_at": "2026-12-15T14:59:04+00:00",
        "cutoff_source_relation_id": "rel-v2",
        "attested_total": 1,
        "attested_by_table": {"agent_dreams": 1},
    })
    before = mpath.read_bytes()
    with pytest.raises(ValueError, match="manifest_attestation_source_table_invalid"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert mpath.read_bytes() == before
    assert not dest_dir.exists()
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert "manifest_attestation_source_table_invalid" in ver["manifest_errors"]
    conn.close()
