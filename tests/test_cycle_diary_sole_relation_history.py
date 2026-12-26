"""Cross-table historical evidence regression tests for --attest-sole-relation-owner."""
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
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.legacy_diary_sole_history import (
    EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP,
    SOLE_REQUIRED_USER_COLS,
)
from scripts.legacy_diary_sole_relation import prepare_sole_relation_context
from scripts.migrate_legacy_agent_diary import (
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)
from tests.diary_attest_schema_helper import create_required_history_tables


class _HistDB(RelationsDatabaseMixin):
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
    conn = sqlite3.connect(str(tmp_path / "hist.sqlite"))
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
            origin_relation_id TEXT, origin_participant_user_id TEXT,
            created_at TEXT, dream_content TEXT
        );
        CREATE TABLE agent_meta_consciousness (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            created_at TEXT, dominant_form TEXT
        );
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY, agent_instance TEXT, source_refs TEXT,
            created_at TEXT, output_summary TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            relation_id TEXT, last_updated TEXT
        );
        """
    )
    create_required_history_tables(conn)
    for tbl, user_cols in SOLE_REQUIRED_USER_COLS.items():
        existing_cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()}
        for col in user_cols:
            if col not in existing_cols:
                conn.execute(f'ALTER TABLE "{tbl}" ADD COLUMN "{col}" TEXT')
    db = _HistDB(conn)
    conn.executemany(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?, ?)",
        [
            ("jung_v1", "Jung v1", 1, "2026-10-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"),
            ("jung_openbot", "Jung OpenBot", 0, "2026-12-15T14:58:21+00:00", "2026-12-15T14:58:21+00:00"),
        ],
    )
    conn.executemany(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES (?, ?, ?, 'operator', 'active', 'granted', ?, ?)",
        [
            ("rel-owner", "jung_v1", "admin-main", "2026-11-01T10:00:00+00:00", "2026-11-01T10:00:00+00:00"),
            ("rel-v2", "jung_openbot", "admin-main", "2026-12-15T14:59:04+00:00", "2026-12-15T14:59:04+00:00"),
        ],
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-16 10:00:00', 'loop')"
    )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "timeline.json").write_text(json.dumps([{"source": "loop#1"}]), encoding="utf-8")
    return conn, db, root


def _run(db, root: Path, *, apply: bool, drop: bool = False):
    return migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=apply, confirm_legacy_owner=True, drop_conflicting_sources=drop,
        attest_pre_multiinstance_owner=True, attest_sole_relation_owner=True,
    )


def _verify(db, root: Path):
    return verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
    )


def _assert_blocked_all_modes(conn, db, root: Path, sql: str, expected_fragment: str) -> None:
    """Apply baseline cleanly, mutate SQLite, then verify dry-run/apply/resume/verify all fail."""
    assert _run(db, root, apply=True)["status"] == "complete"
    mpath = root / MANIFEST_FILENAME
    manifest_complete = mpath.read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.executescript(sql)
    conn.commit()

    # 1. Dry-run and fresh apply fail without writing manifest.
    mpath.unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _run(db, root, apply=apply_flag)
        msg = str(exc_info.value)
        assert expected_fragment in msg
        assert "SECRET_" not in msg
        assert "other-user" not in msg
        assert "rel-other" not in msg
    assert not mpath.exists()

    # 2. Resume fails without rewriting manifest.
    mpath.write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _run(db, root, apply=True)
    assert expected_fragment in str(exc_info.value)
    assert mpath.read_text(encoding="utf-8") == interrupted_text

    # 3. --verify fails closed without leaking row contents or IDs.
    mpath.write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    joined = " ".join(ver["provenance_gaps"])
    assert expected_fragment in joined
    assert "SECRET_" not in joined
    assert "other-user" not in joined
    assert "rel-other" not in joined


@pytest.mark.parametrize(
    "sql,expected_fragment",
    [
        # Exact reviewer repro: dream on jung_v1 with other user & relation before loop#1.
        (
            "INSERT INTO agent_dreams VALUES (10, 'other-user', 'jung_v1', 'rel-other', 'other-user', '2026-12-10 08:00:00', 'SECRET_DREAM')",
            "agent_dreams:unregistered_relation=1",
        ),
        # Same-instance unregistered relation even with matching user_id.
        (
            "INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_v1', 'rel-other', '2026-12-20 10:00:00')",
            "agent_development:unregistered_relation=1",
        ),
        # Same-instance divergent user_id with NULL relation_id.
        (
            "INSERT INTO agent_dreams VALUES (11, 'other-user', 'jung_v1', NULL, NULL, '2026-12-10 08:00:00', 'SECRET_DREAM')",
            "agent_dreams:unregistered_user=1",
        ),
        # Divergent origin_participant_user_id even when user_id & origin_relation_id match.
        (
            "INSERT INTO agent_dreams VALUES (12, 'admin-main', 'jung_v1', 'rel-owner', 'other-user', '2026-12-10 08:00:00', 'SECRET_DREAM')",
            "agent_dreams:relation_user_mismatch=1",
        ),
        # Blank agent_instance with contradictory relation/user.
        (
            "INSERT INTO agent_dreams VALUES (13, 'other-user', '', 'rel-other', 'other-user', '2026-12-10 08:00:00', 'SECRET_DREAM')",
            "agent_dreams:unregistered_relation=1",
        ),
        # Table without agent_instance column (unesco_pilot_data) with contradictory row.
        (
            "INSERT INTO unesco_pilot_data VALUES (1, 'rel-other', '2026-12-10 08:00:00', 'other-user')",
            "unesco_pilot_data:unregistered_relation=1",
        ),
        # Timeless exempt table (interiority_mcp_events) with contradictory row on jung_v1.
        (
            "CREATE TABLE interiority_mcp_events (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT);"
            "INSERT INTO interiority_mcp_events VALUES (1, 'jung_v1', 'rel-other');",
            "interiority_mcp_events:timestamp_column_missing=1",
        ),
        # Contradictory row with invalid (date-only) timestamp.
        (
            "INSERT INTO agent_dreams VALUES (14, 'other-user', 'jung_v1', 'rel-other', 'other-user', '2026-12-10', 'SECRET_DREAM')",
            "agent_dreams:invalid_timestamp=1",
        ),
        # Missing required history table.
        ("DROP TABLE conversations", "conversations:table_missing"),
        # Dropped user_id column on agent_dreams.
        (
            "DROP TABLE agent_dreams;"
            "CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, agent_instance TEXT, origin_relation_id TEXT, origin_participant_user_id TEXT, created_at TEXT);",
            "agent_dreams:user_column_missing:user_id",
        ),
        # Dropped origin_participant_user_id column on agent_dreams.
        (
            "DROP TABLE agent_dreams;"
            "CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, origin_relation_id TEXT, created_at TEXT);",
            "agent_dreams:user_column_missing:origin_participant_user_id",
        ),
        # Incompatible user_id declared type.
        (
            "DROP TABLE agent_dreams;"
            "CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id INTEGER, agent_instance TEXT, origin_relation_id TEXT, origin_participant_user_id TEXT, created_at TEXT);",
            "agent_dreams:user_column_type_incompatible:user_id",
        ),
        # Missing member of co-required rumination_* group.
        (
            "CREATE TABLE rumination_log (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, timestamp DATETIME);",
            "rumination_insights:table_missing",
        ),
    ],
)
def test_cross_table_contradiction_or_incomplete_history_blocks_all_modes(
    monkeypatch, tmp_path: Path, sql: str, expected_fragment: str
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    _assert_blocked_all_modes(conn, db, root, sql, expected_fragment)


def test_drop_conflicting_sources_does_not_bypass_canonical_history_conflict(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute("INSERT INTO agent_development VALUES (31, 'other-user', 'jung_v1', 'rel-other', '2026-12-20 10:00:00')")
    conn.commit()
    (root / "timeline.json").write_text(
        json.dumps([{"source": "loop#1"}, {"source": "agent_development#31"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="agent_development:unregistered_relation=1"):
        _run(db, root, apply=False, drop=True)
    with pytest.raises(ValueError, match="agent_development:unregistered_relation=1"):
        _run(db, root, apply=True, drop=True)


def test_registered_later_relation_consistent_vs_predating_dream(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-later', 'jung_v1', 'u2', 'participant', 'active', 'granted', '2026-12-20T00:00:00+00:00', '2026-12-20T00:00:00+00:00')"
    )
    # Consistent dream AFTER rel-later.created_at and AFTER loop#1 (2026-12-16).
    conn.execute(
        "INSERT INTO agent_dreams VALUES (20, 'u2', 'jung_v1', 'rel-later', 'u2', '2026-12-21T00:00:00+00:00', 'ok')"
    )
    # Foreign-instance post-cutoff row also does not block jung_v1.
    conn.execute(
        "INSERT INTO agent_dreams VALUES (21, 'other-user', 'jung_openbot', 'rel-v2', 'other-user', '2026-12-16T05:00:00+00:00', 'v2')"
    )
    conn.commit()
    assert _run(db, root, apply=False)["status"] == "dry_run"
    assert _run(db, root, apply=True)["status"] == "complete"
    assert _verify(db, root)["ok"] is True

    # Loop after rel-later/dream is blocked.
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', NULL, '2026-12-22 10:00:00', 'after')"
    )
    (root / "timeline.json").write_text(json.dumps([{"source": "loop#1"}, {"source": "loop#2"}]), encoding="utf-8")
    conn.commit()
    with pytest.raises(ValueError, match="sole_relation_history_conflict_before_row:loop#2:agent_dreams"):
        _run(db, root, apply=False)

    # Dream predating rel-later.created_at contradicts agent_relations -> blocks all modes even for loop#1.
    conn.execute("DELETE FROM consciousness_loop_phase_results WHERE id = 2")
    (root / "timeline.json").write_text(json.dumps([{"source": "loop#1"}]), encoding="utf-8")
    conn.commit()
    _assert_blocked_all_modes(
        conn,
        db,
        root,
        "INSERT INTO agent_dreams VALUES (22, 'u2', 'jung_v1', 'rel-later', 'u2', '2026-12-18T00:00:00+00:00', 'SECRET_EARLY')",
        "agent_dreams:predates_relation=1",
    )


@pytest.mark.parametrize(
    "sql,expected_code,secret_rel_id",
    [
        (
            "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
            "status, consent_status, created_at, updated_at) VALUES "
            "('rel-bad-ts', 'jung_v1', 'u2', 'participant', 'active', 'granted', '2026-12-20', '2026-12-20T00:00:00+00:00')",
            "legacy_diary_sole_relation_unavailable:invalid_relation_created_at",
            "rel-bad-ts",
        ),
        (
            # Blank participant_user_id on another canonical relation bypasses target binding
            # for rel-owner and must still abort in _load_canonical_relations_timeline.
            "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
            "status, consent_status, created_at, updated_at) VALUES "
            "('rel-blank', 'jung_v1', '', 'participant', 'active', 'granted', '2026-12-20T00:00:00+00:00', '2026-12-20T00:00:00+00:00')",
            "legacy_diary_sole_relation_unavailable:blank_participant_user_id",
            "rel-blank",
        ),
    ],
)
def test_agent_relations_invalid_ts_and_blank_participant_hide_relation_id(
    monkeypatch, tmp_path: Path, sql: str, expected_code: str, secret_rel_id: str
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    assert _run(db, root, apply=True)["status"] == "complete"
    mpath = root / MANIFEST_FILENAME
    manifest_complete = mpath.read_text(encoding="utf-8")
    interrupted = json.loads(manifest_complete)
    interrupted["status"] = "in_progress"
    interrupted_text = json.dumps(interrupted)

    conn.execute(sql)
    conn.commit()

    # Dry-run and fresh apply fail without exposing the historical relation ID.
    mpath.unlink()
    for apply_flag in (False, True):
        with pytest.raises(ValueError) as exc_info:
            _run(db, root, apply=apply_flag)
        msg = str(exc_info.value)
        assert msg == expected_code
        assert secret_rel_id not in msg
    assert not mpath.exists()

    # Resume fails without exposing the historical relation ID or rewriting manifest.
    mpath.write_text(interrupted_text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        _run(db, root, apply=True)
    msg = str(exc_info.value)
    assert msg == expected_code
    assert secret_rel_id not in msg
    assert mpath.read_text(encoding="utf-8") == interrupted_text

    # --verify fails closed and never exposes the historical relation ID.
    mpath.write_text(manifest_complete, encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    assert expected_code in ver["provenance_gaps"]
    assert secret_rel_id not in json.dumps(ver)


def test_agent_relations_bad_type_aborts():
    # Incompatible column type on agent_relations fails closed.
    mem = sqlite3.connect(":memory:")
    mem.execute(
        "CREATE TABLE agent_relations (relation_id TEXT, agent_instance TEXT, participant_user_id INTEGER, created_at DATETIME)"
    )
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_unavailable:column_type_incompatible"):
        prepare_sole_relation_context(
            mem, canonical_instance="jung_v1", relation_id="rel-owner",
            user_id="admin-main", require_valid=True,
        )


def test_sole_required_user_cols_match_real_hybrid_database_manager(monkeypatch, tmp_path: Path):
    from core import config
    from core.database import HybridDatabaseManager

    db_path = tmp_path / "real_sole_schema.sqlite"
    monkeypatch.setattr(config.Config, "SQLITE_PATH", str(db_path))
    monkeypatch.setenv("SQLITE_PATH", str(db_path))
    db = HybridDatabaseManager()
    conn = db.conn
    try:
        user_cols_map = {}
        for (raw_name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall():
            name = str(raw_name)
            if name in ("agent_instances", "agent_relations", "users"):
                continue
            cols = [str(r[1]) for r in conn.execute(f'PRAGMA table_info("{name}")').fetchall()]
            matched = tuple(
                c for c in ("user_id", "participant_user_id", "origin_participant_user_id") if c in cols
            )
            if matched:
                user_cols_map[name] = matched
        assert user_cols_map == SOLE_REQUIRED_USER_COLS
    finally:
        conn.close()


def test_pre_relation_rows_pass_while_at_or_after_relation_creation_abort(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    # rel-owner created at 2026-11-01T10:00:00+00:00; pre-Relation rows strictly before pass.
    # Use NULL relation_id for end-to-end migration (matching production, where
    # find_pre_cutoff_foreign_activity flags non-canonical relation_ids pre-cutoff).
    conn.execute("INSERT INTO agent_development VALUES (10, 'old-user', 'jung_v1', NULL, '2026-04-09 23:59:59')")
    conn.execute("INSERT INTO conversations (agent_instance, relation_id, timestamp, user_id) VALUES ('', NULL, '2026-11-01T09:59:59+00:00', 'old-user')")
    conn.execute("INSERT INTO unesco_pilot_data VALUES (1, NULL, '2026-04-09 10:00:00', 'old-user')")
    conn.commit()
    assert _run(db, root, apply=False)["status"] == "dry_run"
    assert _run(db, root, apply=True)["status"] == "complete"
    assert _verify(db, root)["ok"] is True

    # Sole-relation history scan itself also ignores unregistered relation_id strictly pre-Relation.
    conn.execute("INSERT INTO agent_development VALUES (11, 'old-user', 'jung_v1', 'old-rel', '2026-04-09 23:59:59')")
    conn.commit()
    _, errs = prepare_sole_relation_context(
        conn, canonical_instance="jung_v1", relation_id="rel-owner",
        user_id="admin-main", require_valid=True,
    )
    assert errs == []
    conn.execute("DELETE FROM agent_development WHERE id = 11")
    conn.commit()

    # Contradictory row claiming the canonical Relation with another user BEFORE created_at still blocks.
    _assert_blocked_all_modes(
        conn,
        db,
        root,
        "INSERT INTO agent_dreams VALUES (99, 'other-user', 'jung_v1', 'rel-owner', 'other-user', '2026-04-09 10:00:00', 'SECRET')",
        "agent_dreams:relation_user_mismatch=1",
    )


@pytest.mark.parametrize(
    "sql,expected_fragment",
    [
        # Exact boundary (== rel-owner.created_at) unregistered relation.
        (
            "INSERT INTO agent_development VALUES (50, 'admin-main', 'jung_v1', 'rel-other', '2026-11-01T10:00:00+00:00')",
            "agent_development:unregistered_relation=1",
        ),
        # Exact boundary (== rel-owner.created_at) unregistered user.
        (
            "INSERT INTO conversations (agent_instance, relation_id, timestamp, user_id) VALUES ('jung_v1', NULL, '2026-11-01T10:00:00+00:00', 'other-user')",
            "conversations:unregistered_user=1",
        ),
        # Blank agent_instance with contradictory user at exact boundary.
        (
            "INSERT INTO conversations (agent_instance, relation_id, timestamp, user_id) VALUES ('', NULL, '2026-11-01T10:00:00+00:00', 'other-user')",
            "conversations:unregistered_user=1",
        ),
        # Explicitly canonical instance carrying a foreign-instance Relation ID still blocks.
        (
            "INSERT INTO agent_development VALUES (51, 'admin-main', 'jung_v1', 'rel-v2', '2026-12-16T10:00:00+00:00')",
            "agent_development:unregistered_relation=1",
        ),
        # Pre-Relation created_at paired with post-Relation secondary activity timestamp blocks.
        (
            "CREATE TABLE legacy_dual_ts (id INTEGER PRIMARY KEY, user_id TEXT, created_at TEXT, updated_at TEXT);"
            "INSERT INTO legacy_dual_ts VALUES (1, 'other-user', '2026-04-09 10:00:00', '2026-11-01T10:00:00+00:00');",
            "legacy_dual_ts:unregistered_user=1",
        ),
        # Timeless table NOT in the explicit exemption list aborts.
        (
            "CREATE TABLE mystery_legacy_users (id INTEGER PRIMARY KEY, user_id TEXT);"
            "INSERT INTO mystery_legacy_users VALUES (1, 'other-user');",
            "mystery_legacy_users:timestamp_column_missing=1",
        ),
        # Foreign-instance relation referenced before that Relation's created_at aborts.
        (
            "CREATE TABLE interiority_experience_events (id INTEGER PRIMARY KEY, experience_id INTEGER, origin_relation_id TEXT, created_at DATETIME);"
            "INSERT INTO interiority_experience_events VALUES (1, 1, 'rel-v2', '2026-12-15T14:59:00+00:00');",
            "interiority_experience_events:predates_relation=1",
        ),
    ],
)
def test_boundary_foreign_and_timeless_contradictions_abort_all_modes(
    monkeypatch, tmp_path: Path, sql: str, expected_fragment: str
):
    conn, db, root = _setup(monkeypatch, tmp_path)
    _assert_blocked_all_modes(conn, db, root, sql, expected_fragment)


def test_registered_foreign_relation_and_user_pass_without_bounding(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-v2-user', 'jung_openbot', 'v2-only-user', 'participant', 'active', 'granted', "
        "'2026-12-15T15:00:00+00:00', '2026-12-15T15:00:00+00:00')"
    )
    conn.executescript(
        """
        CREATE TABLE interiority_experience_events (
            id INTEGER PRIMARY KEY, experience_id INTEGER, origin_relation_id TEXT,
            from_state TEXT, to_state TEXT, created_at DATETIME NOT NULL
        );
        INSERT INTO interiority_experience_events VALUES (1, 10, 'rel-v2', 'a', 'b', '2026-12-15T15:01:00+00:00');
        INSERT INTO interiority_experience_events VALUES (2, 10, 'rel-v2-user', 'b', 'c', '2026-12-15T16:00:00+00:00');
        CREATE TABLE unscoped_foreign_user_log (id INTEGER PRIMARY KEY, user_id TEXT, created_at TEXT);
        INSERT INTO unscoped_foreign_user_log VALUES (1, 'v2-only-user', '2026-12-15T16:00:00+00:00');
        """
    )
    conn.commit()
    dry = _run(db, root, apply=False)
    assert dry["status"] == "dry_run"
    assert dry["db_provenance"]["sole_relation_attested_total"] == 1
    assert _run(db, root, apply=True)["status"] == "complete"
    assert _verify(db, root)["ok"] is True

    # Mismatched user on a foreign relation still aborts.
    conn.execute("ALTER TABLE interiority_experience_events ADD COLUMN user_id TEXT")
    conn.execute(
        "INSERT INTO interiority_experience_events (id, experience_id, origin_relation_id, from_state, to_state, created_at, user_id) "
        "VALUES (3, 10, 'rel-v2-user', 'c', 'd', '2026-12-16T00:00:00+00:00', 'other-user')"
    )
    conn.commit()
    with pytest.raises(ValueError, match="interiority_experience_events:relation_user_mismatch=1"):
        _run(db, root, apply=False)


def test_exempt_timeless_tables_pass_only_via_exemption_list(monkeypatch, tmp_path: Path):
    from scripts import legacy_diary_sole_history as sole_history

    assert EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP == frozenset(
        {"extracted_topics", "user_organization_mapping"}
    )
    conn, db, root = _setup(monkeypatch, tmp_path)
    conn.executescript(
        """
        CREATE TABLE extracted_topics (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, topic TEXT NOT NULL,
            last_mentioned DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO extracted_topics VALUES (1, 'other-user', 'dream', '2026-12-20 10:00:00');
        CREATE TABLE user_organization_mapping (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, org_id TEXT NOT NULL
        );
        INSERT INTO user_organization_mapping VALUES (1, 'other-user', 'org-1');
        """
    )
    conn.commit()
    assert _run(db, root, apply=False)["status"] == "dry_run"

    # Removing the exemption list causes both tables to abort fail-closed.
    monkeypatch.setattr(sole_history, "EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP", frozenset())
    with pytest.raises(ValueError) as exc_info:
        _run(db, root, apply=False)
    msg = str(exc_info.value)
    assert "extracted_topics:timestamp_column_missing=1" in msg
    assert "user_organization_mapping:timestamp_column_missing=1" in msg

    # When user_organization_mapping carries added_at, post-Relation rows still abort.
    monkeypatch.setattr(
        sole_history,
        "EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP",
        frozenset({"extracted_topics", "user_organization_mapping"}),
    )
    conn.executescript(
        """
        DROP TABLE user_organization_mapping;
        CREATE TABLE user_organization_mapping (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, org_id TEXT NOT NULL, added_at TIMESTAMP
        );
        INSERT INTO user_organization_mapping VALUES (1, 'old-user', 'org-1', '2026-04-09 10:00:00');
        """
    )
    conn.commit()
    assert _run(db, root, apply=False)["status"] == "dry_run"
    conn.execute("INSERT INTO user_organization_mapping VALUES (2, 'new-user', 'org-1', '2026-12-01 10:00:00')")
    conn.commit()
    with pytest.raises(ValueError, match="user_organization_mapping:unregistered_user=1"):
        _run(db, root, apply=False)


def test_full_production_shape_history_yields_71_attested_and_zero_findings(monkeypatch, tmp_path: Path):
    conn, db, root = _setup(monkeypatch, tmp_path)
    # Replace rel-owner timestamp with production created_at (2026-09-24T18:29:39+00:00).
    conn.execute(
        "UPDATE agent_relations SET created_at = '2026-09-24T18:29:39+00:00', "
        "updated_at = '2026-09-24T18:29:39+00:00' WHERE relation_id = 'rel-owner'"
    )
    conn.execute("DELETE FROM consciousness_loop_phase_results")

    # Pre-Relation legacy rows ending 2026-04-09 across the production tables.
    conn.executescript(
        """
        INSERT INTO agent_development VALUES (1, 'pre-u1', 'jung_v1', NULL, '2026-04-09 10:00:00');
        INSERT INTO archetype_conflicts (agent_instance, relation_id, timestamp, user_id) VALUES ('jung_v1', NULL, '2026-04-09 10:00:00', 'pre-u1');
        INSERT INTO conversations (agent_instance, relation_id, timestamp, user_id) VALUES ('', NULL, '2026-04-09 10:00:00', 'pre-u2');
        INSERT INTO knowledge_gaps (agent_instance, origin_relation_id, created_at, user_id, origin_participant_user_id) VALUES ('jung_v1', NULL, '2026-04-09 10:00:00', 'pre-u1', NULL);
        INSERT INTO unesco_pilot_data VALUES (1, NULL, '2026-04-09 10:00:00', 'pre-u1');
        INSERT INTO user_facts (agent_instance, relation_id, first_mentioned_at, user_id) VALUES ('jung_v1', NULL, '2026-04-09 10:00:00', 'pre-u1');
        INSERT INTO user_patterns (agent_instance, relation_id, first_detected_at, user_id) VALUES ('jung_v1', NULL, '2026-04-09 10:00:00', 'pre-u1');
        INSERT INTO user_psychometrics (agent_instance, relation_id, last_updated, user_id) VALUES ('jung_v1', NULL, '2026-04-09 10:00:00', 'pre-u1');

        CREATE TABLE detected_fragments (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, detected_at TIMESTAMP);
        INSERT INTO detected_fragments VALUES (1, 'pre-u1', 'jung_v1', '2026-04-09 10:00:00');

        CREATE TABLE proactive_approaches (id INTEGER PRIMARY KEY, user_id TEXT, timestamp DATETIME);
        INSERT INTO proactive_approaches VALUES (1, 'pre-u1', '2026-04-09 10:00:00');

        CREATE TABLE user_daily_usage (id INTEGER PRIMARY KEY, user_id TEXT, created_at DATETIME, updated_at DATETIME);
        INSERT INTO user_daily_usage VALUES (1, 'pre-u1', '2026-04-09 09:00:00', '2026-04-09 10:00:00');

        CREATE TABLE user_facts_v2 (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT, user_id TEXT, created_at DATETIME);
        INSERT INTO user_facts_v2 VALUES (1, 'jung_v1', NULL, 'pre-u1', '2026-04-09 10:00:00');

        CREATE TABLE extracted_topics (id INTEGER PRIMARY KEY, user_id TEXT, topic TEXT, last_mentioned DATETIME);
        INSERT INTO extracted_topics VALUES (1, 'pre-u1', 'topic', '2026-04-09 10:00:00');

        CREATE TABLE user_organization_mapping (id INTEGER PRIMARY KEY, user_id TEXT, org_id TEXT);
        INSERT INTO user_organization_mapping VALUES (1, 'pre-u1', 'org-1');

        CREATE TABLE interiority_experience_events (
            id INTEGER PRIMARY KEY, experience_id INTEGER, origin_relation_id TEXT,
            from_state TEXT, to_state TEXT, reason TEXT, created_at DATETIME NOT NULL
        );
        INSERT INTO interiority_experience_events VALUES (1, 1, 'rel-v2', 'a', 'b', 'ok', '2026-12-15T15:00:00+00:00');
        INSERT INTO interiority_experience_events VALUES (2, 2, 'rel-v2', 'b', 'c', 'ok', '2026-12-25T10:00:00+00:00');
        """
    )

    handles = []
    # 62 loops: 2 on 2026-12-15 post-cutoff + 60 Dec 16-24.
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2239, 'jung_v1', NULL, '2026-12-15 15:30:00', 'l')")
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2240, 'jung_v1', NULL, '2026-12-15 19:10:00', 'l')")
    handles.extend(["loop#2239", "loop#2240"])
    for idx in range(60):
        lid = 2302 + idx
        day = 16 + (idx % 9)
        conn.execute(
            "INSERT INTO consciousness_loop_phase_results VALUES (?, 'jung_v1', NULL, ?, 'l')",
            (lid, f"2026-12-{day:02d} 10:00:00"),
        )
        handles.append(f"loop#{lid}")

    # 9 meta rows (Dec 16-24).
    for mid in (252, 253, 254, 255, 256, 260, 262, 264, 266):
        day = 16 + (mid % 9)
        conn.execute(
            "INSERT INTO agent_meta_consciousness VALUES (?, 'admin-main', 'jung_v1', ?, 'm')",
            (mid, f"2026-12-{day:02d} 11:00:00"),
        )
        handles.append(f"meta#{mid}")

    conn.commit()
    (root / "timeline.json").write_text(json.dumps([{"source": h} for h in handles]), encoding="utf-8")

    dry = _run(db, root, apply=False)
    assert dry["status"] == "dry_run"
    assert dry["db_provenance"]["unverified_rows"] == []
    assert dry["db_provenance"]["sole_relation_attested_total"] == 71
    assert dry["db_provenance"]["sole_relation_attested_by_table"] == {
        "agent_meta_consciousness": 9,
        "consciousness_loop_phase_results": 62,
    }
    assert _run(db, root, apply=True)["status"] == "complete"
    assert _verify(db, root)["ok"] is True

    # A second canonical Relation created AFTER the 71 rows keeps those 71 valid,
    # but any new row at/after that second Relation cannot be attested.
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-future', 'jung_v1', 'u-future', 'participant', 'active', 'granted', "
        "'2026-12-26T00:00:00+00:00', '2026-12-26T00:00:00+00:00')"
    )
    conn.commit()
    assert _verify(db, root)["ok"] is True

    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (3000, 'jung_v1', NULL, '2026-12-26 00:00:00', 'post-2nd')")
    handles.append("loop#3000")
    (root / "timeline.json").write_text(json.dumps([{"source": h} for h in handles]), encoding="utf-8")
    conn.commit()
    with pytest.raises(ValueError, match="sole_relation_count_invalid:loop#3000:count=2"):
        _run(db, root, apply=False)
