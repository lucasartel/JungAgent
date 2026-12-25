"""Regression tests for fail-closed pre-cutoff foreign-instance guard (PR #211)."""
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
from scripts.legacy_diary_attest import find_pre_cutoff_foreign_activity, parse_utc_timestamp
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.migrate_legacy_agent_diary import (
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)
from tests.diary_attest_schema_helper import create_required_history_tables


class _GuardDB(RelationsDatabaseMixin):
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
    conn = sqlite3.connect(str(tmp_path / "guard.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, org_id TEXT,
            host_kind TEXT NOT NULL DEFAULT 'native', description TEXT,
            status TEXT NOT NULL DEFAULT 'active', is_default INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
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
        """
    )
    create_required_history_tables(conn)
    db = _GuardDB(conn)
    conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', ?, ?)
        """,
        [
            ("rel-owner", "jung_v1", "admin-main", "2026-11-01T10:00:00", "2026-11-01T10:00:00"),
            ("rel-other", "jung_v1", "other-user", "2026-11-02T10:00:00", "2026-11-02T10:00:00"),
            ("rel-v2", "jung_openbot", "admin-main", "2026-12-15T14:59:04+00:00", "2026-12-15T14:59:04+00:00"),
        ],
    )
    conn.executemany(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?, ?)",
        [
            ("jung_v1", "Jung v1", 1, "2026-10-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"),
            ("jung_openbot", "Jung OpenBot", 0, "2026-12-15T14:59:04+00:00", "2026-12-15T14:59:04+00:00"),
        ],
    )
    # Valid pre-cutoff unlabeled rows (one per table)
    conn.execute(
        "INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, '2026-12-10T08:00:00+00:00', 'legit dream')"
    )
    conn.execute(
        "INSERT INTO agent_meta_consciousness VALUES (1, 'admin-main', 'jung_v1', '2026-12-11T08:00:00+00:00', 'legit meta')"
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-12T08:00:00+00:00', 'legit loop')"
    )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "timeline.json").write_text(
        json.dumps([{"source": "dream#1"}, {"source": "meta#1"}, {"source": "loop#1"}]),
        encoding="utf-8",
    )
    return conn, db, root


def _migrate(db, root: Path, *, apply: bool, attest: bool = True):
    return migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=apply, confirm_legacy_owner=(apply or attest), attest_pre_multiinstance_owner=attest,
    )


def _verify(db, root: Path):
    return verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
    )


@pytest.mark.parametrize(
    "insert_sql,expected_table",
    [
        (
            "INSERT INTO agent_dreams VALUES (99, 'admin-main', 'jung_openbot', NULL, '2026-12-10T09:00:00+00:00', 'SECRET_FOREIGN_CONTENT')",
            "agent_dreams",
        ),
        (
            "INSERT INTO agent_dreams VALUES (99, 'admin-main', NULL, 'rel-v2', '2026-12-10T09:00:00+00:00', 'SECRET_FOREIGN_CONTENT')",
            "agent_dreams",
        ),
        (
            "INSERT INTO agent_dreams VALUES (99, 'admin-main', NULL, 'rel-deleted', '2026-12-10T09:00:00+00:00', 'SECRET_FOREIGN_CONTENT')",
            "agent_dreams",
        ),
        (
            "INSERT INTO agent_meta_consciousness VALUES (99, 'admin-main', 'jung_openbot', '2026-12-10T09:00:00+00:00', 'SECRET_FOREIGN_CONTENT')",
            "agent_meta_consciousness",
        ),
        (
            "INSERT INTO consciousness_loop_phase_results VALUES (99, 'jung_openbot', NULL, '2026-12-10T09:00:00+00:00', 'SECRET_FOREIGN_CONTENT')",
            "consciousness_loop_phase_results",
        ),
    ],
)
def test_aborts_dry_run_and_apply_on_foreign_pre_cutoff_row(
    monkeypatch, tmp_path: Path, insert_sql: str, expected_table: str
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(insert_sql)
    conn.commit()
    dest = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")

    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _migrate(db, root, apply=apply_flag)
        msg = str(exc_info.value)
        assert "legacy_diary_attestation_foreign_pre_cutoff" in msg
        assert f"{expected_table}:pre_cutoff=1" in msg
        assert "SECRET_FOREIGN_CONTENT" not in msg
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest.exists()


@pytest.mark.parametrize("bad_ts", [None, "", "   ", "2026-12-10", "not-a-date"])
def test_aborts_on_missing_or_unreadable_foreign_timestamp(
    monkeypatch, tmp_path: Path, bad_ts: Optional[str]
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO agent_dreams VALUES (99, 'admin-main', 'jung_openbot', NULL, ?, 'SECRET_BAD_TS')",
        (bad_ts,),
    )
    conn.commit()

    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    msg = str(exc_info.value)
    assert "legacy_diary_attestation_foreign_pre_cutoff" in msg
    assert "agent_dreams:invalid_timestamp=1" in msg
    assert "SECRET_BAD_TS" not in msg
    assert not (root / MANIFEST_FILENAME).exists()


def test_passes_when_foreign_rows_are_only_at_or_after_cutoff(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO agent_dreams VALUES (99, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-15T14:59:04+00:00', 'post dream')"
    )
    conn.execute(
        "INSERT INTO agent_dreams VALUES (100, 'admin-main', 'jung_v1', 'rel-other', '2026-12-09T00:00:00+00:00', 'same instance other user')"
    )
    conn.execute(
        "INSERT INTO agent_meta_consciousness VALUES (99, 'admin-main', 'jung_openbot', '2026-12-16T00:00:00+00:00', 'post meta')"
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (99, 'jung_openbot', NULL, '2026-12-17T00:00:00+00:00', 'post loop')"
    )
    conn.commit()

    dry = _migrate(db, root, apply=False)
    assert dry["status"] == "dry_run"
    applied = _migrate(db, root, apply=True)
    assert applied["status"] == "complete"
    assert _verify(db, root)["ok"] is True


def test_resume_and_verify_abort_when_foreign_pre_cutoff_row_appears(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    assert _migrate(db, root, apply=True)["status"] == "complete"
    manifest_before = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")

    # Simulate interrupted manifest for resume check
    data = json.loads(manifest_before)
    data["status"] = "in_progress"
    (root / MANIFEST_FILENAME).write_text(json.dumps(data), encoding="utf-8")
    conn.execute(
        "INSERT INTO agent_meta_consciousness VALUES (99, 'admin-main', 'jung_openbot', '2026-12-10T01:00:00+00:00', 'SECRET_LATE')"
    )
    conn.commit()
    interrupted_text = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")

    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    assert "agent_meta_consciousness:pre_cutoff=1" in str(exc_info.value)
    assert "SECRET_LATE" not in str(exc_info.value)
    assert (root / MANIFEST_FILENAME).read_text(encoding="utf-8") == interrupted_text

    # Restore completed manifest and verify --verify catches it too
    (root / MANIFEST_FILENAME).write_text(manifest_before, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    joined = " ".join(ver["provenance_gaps"])
    assert "legacy_diary_attestation_foreign_pre_cutoff" in joined
    assert "agent_meta_consciousness:pre_cutoff=1" in joined
    assert "SECRET_LATE" not in joined


def test_behavior_without_attestation_flag_preserved(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO agent_dreams VALUES (99, 'admin-main', 'jung_openbot', NULL, '2026-12-10T09:00:00+00:00', 'foreign')"
    )
    conn.commit()

    dry = _migrate(db, root, apply=False, attest=False)
    assert dry["status"] == "unverified"
    assert dry["db_provenance"]["unverified_rows"]
    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True, attest=False)
    assert "legacy_diary_source_provenance_unverified" in str(exc_info.value)
    assert "foreign_pre_cutoff" not in str(exc_info.value)


def test_direct_helper_fails_closed_on_missing_schema():
    cutoff_dt = parse_utc_timestamp("2026-12-15T14:59:04+00:00")
    assert cutoff_dt is not None

    empty_conn = sqlite3.connect(":memory:")
    assert find_pre_cutoff_foreign_activity(
        empty_conn, canonical_instance="jung_v1", cutoff_dt=cutoff_dt, tables=["agent_dreams"]
    ) == ["agent_relations:table_missing"]

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE agent_relations (relation_id TEXT, agent_instance TEXT)")
    conn.execute("CREATE TABLE agent_dreams (id INTEGER, agent_instance TEXT)")
    conn.execute("INSERT INTO agent_dreams VALUES (1, 'jung_openbot')")
    assert find_pre_cutoff_foreign_activity(
        conn, canonical_instance="jung_v1", cutoff_dt=cutoff_dt, tables=["agent_dreams"]
    ) == ["agent_dreams:relation_column_missing", "agent_dreams:timestamp_column_missing=1"]

    conn2 = sqlite3.connect(":memory:")
    conn2.execute("CREATE TABLE agent_relations (relation_id TEXT, agent_instance TEXT)")
    conn2.execute("CREATE TABLE agent_meta_consciousness (id INTEGER, agent_instance TEXT)")
    assert find_pre_cutoff_foreign_activity(
        conn2, canonical_instance="jung_v1", cutoff_dt=cutoff_dt, tables=["agent_meta_consciousness"]
    ) == ["agent_meta_consciousness:timestamp_column_missing"]


def _setup_single_table_timeline(
    monkeypatch, tmp_path: Path, attested_source: str = "dream#1"
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    (root / "timeline.json").write_text(
        json.dumps([{"source": attested_source}]), encoding="utf-8"
    )
    return conn, db, root


@pytest.mark.parametrize(
    "attested_source,foreign_sql,expected_table",
    [
        (
            "dream#1",
            "INSERT INTO agent_meta_consciousness VALUES (99, 'admin-main', 'jung_openbot', '2026-12-10T09:00:00+00:00', 'SECRET_CROSS_META')",
            "agent_meta_consciousness",
        ),
        (
            "dream#1",
            "INSERT INTO consciousness_loop_phase_results VALUES (99, 'jung_openbot', NULL, '2026-12-10T09:00:00+00:00', 'SECRET_CROSS_LOOP')",
            "consciousness_loop_phase_results",
        ),
        (
            "meta#1",
            "INSERT INTO agent_dreams VALUES (99, 'admin-main', 'jung_openbot', NULL, '2026-12-10T09:00:00+00:00', 'SECRET_CROSS_DREAM')",
            "agent_dreams",
        ),
        (
            "meta#1",
            "INSERT INTO agent_dreams VALUES (99, 'admin-main', NULL, 'rel-v2', '2026-12-10T09:00:00+00:00', 'SECRET_CROSS_REL')",
            "agent_dreams",
        ),
    ],
)
def test_cross_table_foreign_pre_cutoff_blocks_all_modes(
    monkeypatch, tmp_path: Path, attested_source: str, foreign_sql: str, expected_table: str
):
    conn, db, root = _setup_single_table_timeline(monkeypatch, tmp_path, attested_source)
    dest = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")

    # First complete a valid migration so resume and verify can be exercised.
    assert _migrate(db, root, apply=True)["status"] == "complete"
    manifest_complete = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.execute(foreign_sql)
    conn.commit()

    # dry-run and fresh --apply (without manifest) abort before writing anything.
    (root / MANIFEST_FILENAME).unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _migrate(db, root, apply=apply_flag)
        msg = str(exc_info.value)
        assert "legacy_diary_attestation_foreign_pre_cutoff" in msg
        assert f"{expected_table}:pre_cutoff=1" in msg
        assert "SECRET_CROSS_" not in msg
    assert not (root / MANIFEST_FILENAME).exists()

    # Resume aborts without rewriting the manifest.
    (root / MANIFEST_FILENAME).write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    assert f"{expected_table}:pre_cutoff=1" in str(exc_info.value)
    assert "SECRET_CROSS_" not in str(exc_info.value)
    assert (root / MANIFEST_FILENAME).read_text(encoding="utf-8") == interrupted_text

    # --verify fails closed too.
    (root / MANIFEST_FILENAME).write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    joined = " ".join(ver["provenance_gaps"])
    assert f"{expected_table}:pre_cutoff=1" in joined
    assert "SECRET_CROSS_" not in joined
    assert dest.exists()


@pytest.mark.parametrize(
    "attested_source,schema_sql,expected_finding",
    [
        ("dream#1", "DROP TABLE agent_meta_consciousness", "agent_meta_consciousness:table_missing"),
        (
            "dream#1",
            "DROP TABLE agent_meta_consciousness; CREATE TABLE agent_meta_consciousness (id INTEGER PRIMARY KEY, created_at TEXT)",
            "agent_meta_consciousness:instance_column_missing",
        ),
        (
            "dream#1",
            "DROP TABLE agent_meta_consciousness; CREATE TABLE agent_meta_consciousness (id INTEGER PRIMARY KEY, agent_instance TEXT)",
            "agent_meta_consciousness:timestamp_column_missing",
        ),
        (
            "dream#1",
            "DROP TABLE consciousness_loop_phase_results",
            "consciousness_loop_phase_results:table_missing",
        ),
        (
            "meta#1",
            "DROP TABLE agent_dreams; CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, created_at TEXT)",
            "agent_dreams:relation_column_missing",
        ),
    ],
)
def test_unattested_table_missing_or_incompatible_schema_blocks_all_modes(
    monkeypatch, tmp_path: Path, attested_source: str, schema_sql: str, expected_finding: str
):
    conn, db, root = _setup_single_table_timeline(monkeypatch, tmp_path, attested_source)
    assert _migrate(db, root, apply=True)["status"] == "complete"
    manifest_complete = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.executescript(schema_sql)
    conn.commit()

    (root / MANIFEST_FILENAME).unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _migrate(db, root, apply=apply_flag)
        assert expected_finding in str(exc_info.value)
    assert not (root / MANIFEST_FILENAME).exists()

    (root / MANIFEST_FILENAME).write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    assert expected_finding in str(exc_info.value)
    assert (root / MANIFEST_FILENAME).read_text(encoding="utf-8") == interrupted_text

    (root / MANIFEST_FILENAME).write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    assert any(expected_finding in g for g in ver["provenance_gaps"])


@pytest.mark.parametrize(
    "setup_sql,expected_finding",
    [
        (
            "INSERT INTO consciousness_loop_events VALUES (10, 'jung_openbot', '2026-12-10T09:00:00+00:00', '2026-12-10T09:05:00+00:00', '2026-12-10T09:05:00+00:00', 'SECRET_EVT')",
            "consciousness_loop_events:pre_cutoff=1",
        ),
        (
            "INSERT INTO consciousness_loop_events VALUES (11, 'jung_openbot', '2026-12-10T09:00:00+00:00', '2026-12-20T09:05:00+00:00', '2026-12-20T09:05:00+00:00', 'SECRET_EVT_START')",
            "consciousness_loop_events:pre_cutoff=1",
        ),
        (
            "INSERT INTO consciousness_loop_events VALUES (12, 'jung_openbot', NULL, NULL, '2026-12-10', 'SECRET_EVT_BAD')",
            "consciousness_loop_events:invalid_timestamp=1",
        ),
        (
            "INSERT INTO consciousness_loop_events VALUES (13, '', '2026-12-20T09:00:00+00:00', '2026-12-20T09:05:00+00:00', '2026-12-20T09:05:00+00:00', 'SECRET_EVT_BLANK')",
            "consciousness_loop_events:blank_instance=1",
        ),
        (
            "INSERT INTO consciousness_loop_artifacts VALUES (20, 'jung_openbot', '2026-12-10T09:00:00+00:00', 'SECRET_ART')",
            "consciousness_loop_artifacts:pre_cutoff=1",
        ),
        (
            "INSERT INTO consciousness_loop_artifacts VALUES (21, 'jung_openbot', NULL, 'SECRET_ART_NULL')",
            "consciousness_loop_artifacts:invalid_timestamp=1",
        ),
        (
            "INSERT INTO consciousness_loop_artifacts VALUES (22, '   ', '2026-12-20T09:00:00+00:00', 'SECRET_ART_BLANK')",
            "consciousness_loop_artifacts:blank_instance=1",
        ),
        (
            "INSERT INTO consciousness_loop_state VALUES (30, 'jung_openbot', '2026-12-10T09:00:00+00:00', '2026-12-20T12:00:00+00:00', NULL, '2026-12-20T10:00:00+00:00', 'SECRET_STATE')",
            "consciousness_loop_state:pre_cutoff=1",
        ),
        (
            "INSERT INTO consciousness_loop_state VALUES (31, 'jung_openbot', NULL, NULL, NULL, '2026-12-10T09:00:00+00:00', 'SECRET_STATE_UPD')",
            "consciousness_loop_state:pre_cutoff=1",
        ),
        (
            "INSERT INTO consciousness_phase_pulses VALUES (40, 'jung_openbot', '2026-12-10T09:00:00+00:00', NULL, '2026-12-20T10:00:00+00:00', '2026-12-20T10:00:00+00:00', 'SECRET_PULSE')",
            "consciousness_phase_pulses:pre_cutoff=1",
        ),
        (
            "DROP TABLE IF EXISTS conversations; CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT, timestamp TEXT, content TEXT);"
            "INSERT INTO conversations VALUES (1, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-10T09:00:00+00:00', 'SECRET_CONV')",
            "conversations:pre_cutoff=1",
        ),
        (
            "DROP TABLE IF EXISTS agent_development; CREATE TABLE agent_development (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT, last_updated TEXT);"
            "INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-10 08:00:00')",
            "agent_development:pre_cutoff=1",
        ),
        (
            "CREATE TABLE rumination_fragments (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, created_at DATETIME);"
            "CREATE TABLE rumination_tensions (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, first_detected_at DATETIME);"
            "CREATE TABLE rumination_insights (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, crystallized_at DATETIME);"
            "CREATE TABLE rumination_log (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, timestamp TEXT, note TEXT);"
            "INSERT INTO rumination_log VALUES (1, 'jung_openbot', 'rel-v2', '2026-12-10T08:00:00+00:00', 'SECRET_RUM')",
            "rumination_log:pre_cutoff=1",
        ),
        (
            "DROP TABLE IF EXISTS unesco_pilot_data; CREATE TABLE unesco_pilot_data (user_id TEXT PRIMARY KEY, origin_relation_id TEXT, created_at TEXT, completed_at TEXT, qualitative_feedback TEXT);"
            "INSERT INTO unesco_pilot_data VALUES ('u1', 'rel-v2', '2026-12-10T08:00:00+00:00', NULL, 'SECRET_UNESCO')",
            "unesco_pilot_data:pre_cutoff=1",
        ),
        (
            "CREATE TABLE unlisted_timeless_foreign_events (id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL, relation_id TEXT NOT NULL, operation TEXT);"
            "INSERT INTO unlisted_timeless_foreign_events VALUES (1, 'jung_openbot', 'rel-v2', 'SECRET_NOTS')",
            "unlisted_timeless_foreign_events:timestamp_column_missing=1",
        ),
    ],
)
def test_cross_table_cycle_and_discovered_tables_block_all_modes(
    monkeypatch, tmp_path: Path, setup_sql: str, expected_finding: str
):
    conn, db, root = _setup_single_table_timeline(monkeypatch, tmp_path, "dream#1")
    assert _migrate(db, root, apply=True)["status"] == "complete"
    manifest_complete = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.executescript(setup_sql)
    conn.commit()

    # dry-run and fresh --apply abort without writing manifest.
    (root / MANIFEST_FILENAME).unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _migrate(db, root, apply=apply_flag)
        msg = str(exc_info.value)
        assert "legacy_diary_attestation_foreign_pre_cutoff" in msg
        assert expected_finding in msg
        assert "SECRET_" not in msg
    assert not (root / MANIFEST_FILENAME).exists()

    # Resume aborts without rewriting manifest.
    (root / MANIFEST_FILENAME).write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    msg = str(exc_info.value)
    assert expected_finding in msg
    assert "SECRET_" not in msg
    assert (root / MANIFEST_FILENAME).read_text(encoding="utf-8") == interrupted_text

    # --verify fails closed too.
    (root / MANIFEST_FILENAME).write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    joined = " ".join(ver["provenance_gaps"])
    assert expected_finding in joined
    assert "SECRET_" not in joined


@pytest.mark.parametrize(
    "schema_sql,expected_finding",
    [
        ("DROP TABLE consciousness_loop_events", "consciousness_loop_events:table_missing"),
        (
            "DROP TABLE consciousness_loop_events; CREATE TABLE consciousness_loop_events (id INTEGER PRIMARY KEY, created_at TEXT)",
            "consciousness_loop_events:instance_column_missing",
        ),
        (
            "DROP TABLE consciousness_loop_events; CREATE TABLE consciousness_loop_events (id INTEGER PRIMARY KEY, agent_instance TEXT)",
            "consciousness_loop_events:timestamp_column_missing",
        ),
        ("DROP TABLE consciousness_loop_artifacts", "consciousness_loop_artifacts:table_missing"),
        (
            "DROP TABLE consciousness_loop_artifacts; CREATE TABLE consciousness_loop_artifacts (id INTEGER PRIMARY KEY, agent_instance TEXT)",
            "consciousness_loop_artifacts:timestamp_column_missing",
        ),
        ("DROP TABLE consciousness_loop_state", "consciousness_loop_state:table_missing"),
        (
            "DROP TABLE consciousness_loop_state; CREATE TABLE consciousness_loop_state (id INTEGER PRIMARY KEY, agent_instance TEXT, phase_deadline_at TEXT)",
            "consciousness_loop_state:timestamp_column_missing",
        ),
        ("DROP TABLE consciousness_phase_pulses", "consciousness_phase_pulses:table_missing"),
        (
            "DROP TABLE consciousness_phase_pulses; CREATE TABLE consciousness_phase_pulses (id INTEGER PRIMARY KEY, created_at TEXT)",
            "consciousness_phase_pulses:instance_column_missing",
        ),
    ],
)
def test_missing_or_incompatible_loop_history_tables_block_all_modes(
    monkeypatch, tmp_path: Path, schema_sql: str, expected_finding: str
):
    conn, db, root = _setup_single_table_timeline(monkeypatch, tmp_path, "dream#1")
    assert _migrate(db, root, apply=True)["status"] == "complete"
    manifest_complete = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.executescript(schema_sql)
    conn.commit()

    (root / MANIFEST_FILENAME).unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _migrate(db, root, apply=apply_flag)
        assert expected_finding in str(exc_info.value)
    assert not (root / MANIFEST_FILENAME).exists()

    (root / MANIFEST_FILENAME).write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _migrate(db, root, apply=True)
    assert expected_finding in str(exc_info.value)
    assert (root / MANIFEST_FILENAME).read_text(encoding="utf-8") == interrupted_text

    (root / MANIFEST_FILENAME).write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    assert any(expected_finding in g for g in ver["provenance_gaps"])


def test_post_cutoff_loop_and_auxiliary_rows_and_empty_timeless_table_pass(
    monkeypatch, tmp_path: Path
):
    conn, db, root = _setup_single_table_timeline(monkeypatch, tmp_path, "dream#1")
    conn.executescript(
        """
        DROP TABLE IF EXISTS conversations;
        DROP TABLE IF EXISTS unesco_pilot_data;
        CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT, timestamp TEXT);
        CREATE TABLE unesco_pilot_data (user_id TEXT PRIMARY KEY, origin_relation_id TEXT, created_at TEXT, completed_at TEXT);
        CREATE TABLE interiority_mcp_events (id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL, relation_id TEXT NOT NULL, operation TEXT);
        CREATE TABLE "odd""table" (id INTEGER PRIMARY KEY, agent_instance TEXT, created_at TEXT);
        INSERT INTO consciousness_loop_events VALUES (1, 'jung_openbot', '2026-12-15T14:59:04+00:00', NULL, '2026-12-15T14:59:04+00:00', 'ok');
        INSERT INTO consciousness_loop_artifacts VALUES (1, 'jung_openbot', '2026-12-16T00:00:00+00:00', 'ok');
        INSERT INTO consciousness_loop_state VALUES (1, 'jung_openbot', NULL, '2026-12-20T00:00:00+00:00', NULL, '2026-12-16T00:00:00+00:00', 'idle');
        INSERT INTO consciousness_phase_pulses VALUES (1, 'jung_openbot', '2026-12-16T00:00:00+00:00', NULL, '2026-12-16T00:00:00+00:00', '2026-12-16T00:00:00+00:00', NULL);
        INSERT INTO conversations VALUES (1, 'other-user', 'jung_v1', 'rel-other', '2026-12-01T00:00:00+00:00');
        INSERT INTO conversations VALUES (2, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-16T00:00:00+00:00');
        INSERT INTO unesco_pilot_data VALUES ('u-canon', 'rel-other', '2026-12-01T00:00:00+00:00', NULL);
        INSERT INTO unesco_pilot_data VALUES ('u-foreign', 'rel-v2', '2026-12-16T00:00:00+00:00', NULL);
        INSERT INTO "odd""table" VALUES (1, 'jung_openbot', '2026-12-16T00:00:00+00:00');
        """
    )
    conn.commit()

    dry = _migrate(db, root, apply=False)
    assert dry["status"] == "dry_run"
    applied = _migrate(db, root, apply=True)
    assert applied["status"] == "complete"
    assert _verify(db, root)["ok"] is True

    # Adding a pre-cutoff row to a quoted table name is still detected safely.
    conn.execute("""INSERT INTO "odd""table" VALUES (2, 'jung_openbot', '2026-12-10T00:00:00+00:00')""")
    conn.commit()
    ver = _verify(db, root)
    assert ver["ok"] is False
    assert any('odd"table:pre_cutoff=1' in g for g in ver["provenance_gaps"])
