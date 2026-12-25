"""Regression tests for AgentDiaryWriter._fetch_development_state scoping (PR #209).

Verifies that the diary uses the canonical cognitive scope filter from
``core/db/agent_development.py`` so rows for the same user across different
instances or Relations never leak into ``_fetch_development_state`` or the
generated daily diary entry.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Dict, Optional

# Stub heavy optional imports before pulling core/agent modules.
if not hasattr(sys.modules.get("openai"), "OpenAI"):
    _openai = types.ModuleType("openai")
    _openai.OpenAI = object
    sys.modules["openai"] = _openai
if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
    _anthropic = types.ModuleType("anthropic")
    _anthropic.Anthropic = object
    sys.modules["anthropic"] = _anthropic

import pytest

from agent_diary import AgentDiaryWriter


class _ScopedDiaryDB:
    """Minimal DB with canonical Relations API and real SQLite agent_development."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        relations: Dict[str, dict],
        *,
        db_instance: str = "jung_v1",
        resolved_by_scope: Optional[Dict[tuple[str, str], str]] = None,
    ) -> None:
        self.conn = conn
        self.agent_instance = db_instance
        self._relations = relations
        self._resolved_by_scope = resolved_by_scope or {}

    def get_agent_relation(self, relation_id: str):
        return self._relations.get(str(relation_id))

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
        key = (str(agent_instance or self.agent_instance), str(participant_user_id or ""))
        if key in self._resolved_by_scope:
            return self._resolved_by_scope[key]
        for rid, rel in self._relations.items():
            if (
                str(rel["agent_instance"]) == str(agent_instance or self.agent_instance)
                and str(rel["participant_user_id"]) == str(participant_user_id or "")
            ):
                return rid
        return None


def _make_dev_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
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
        );
        """
    )
    conn.commit()
    return conn


def _insert_dev(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    agent_instance: Optional[str],
    relation_id: Optional[str],
    phase: int,
    interactions: int,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO agent_development
            (user_id, agent_instance, relation_id, phase, total_interactions,
             self_awareness_score, moral_complexity_score, emotional_depth_score,
             autonomy_score, depth_level, autonomy_level)
        VALUES (?, ?, ?, ?, ?, 0.2, 0.2, 0.2, 0.2, 0.2, 0.2)
        """,
        (user_id, agent_instance, relation_id, phase, interactions),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_diary_isolates_development_state_across_instances_and_writes_own_diary(tmp_path: Path):
    """Same user in two instances on a shared DB sees only its own row in both
    _fetch_development_state and the generated daily diary markdown/timeline."""
    conn = _make_dev_conn()
    id_v1 = _insert_dev(
        conn, user_id="admin-1", agent_instance="jung_v1",
        relation_id="rel-v1", phase=2, interactions=111,
    )
    id_openbot = _insert_dev(
        conn, user_id="admin-1", agent_instance="jung_openbot",
        relation_id="rel-openbot", phase=5, interactions=222,
    )
    # Legacy unscoped row must not leak into scoped Relation views.
    _insert_dev(
        conn, user_id="admin-1", agent_instance=None,
        relation_id=None, phase=9, interactions=999,
    )
    relations = {
        "rel-v1": {
            "relation_id": "rel-v1",
            "agent_instance": "jung_v1",
            "participant_user_id": "admin-1",
            "status": "active",
            "consent_status": "granted",
        },
        "rel-openbot": {
            "relation_id": "rel-openbot",
            "agent_instance": "jung_openbot",
            "participant_user_id": "admin-1",
            "status": "active",
            "consent_status": "granted",
        },
    }
    shared_db = _ScopedDiaryDB(conn, relations, db_instance="jung_v1")

    writer_v1 = AgentDiaryWriter(
        shared_db, tmp_path / "agent", user_id="admin-1", agent_instance="jung_v1"
    )
    writer_openbot = AgentDiaryWriter(
        shared_db, tmp_path / "agent", user_id="admin-1", agent_instance="jung_openbot"
    )

    state_v1 = writer_v1._fetch_development_state()
    state_openbot = writer_openbot._fetch_development_state()
    assert state_v1 is not None and state_v1["id"] == id_v1 and state_v1["total_interactions"] == 111
    assert state_openbot is not None and state_openbot["id"] == id_openbot and state_openbot["total_interactions"] == 222

    writer_v1.write_daily_entry(
        "2026-12-25",
        regenerate_profile=False,
        profile_use_llm=False,
        evaluate_development=False,
        development_use_llm=False,
    )
    writer_openbot.write_daily_entry(
        "2026-12-25",
        regenerate_profile=False,
        profile_use_llm=False,
        evaluate_development=False,
        development_use_llm=False,
    )

    v1_md = (writer_v1.sessions_dir / "2026-12-25.md").read_text(encoding="utf-8")
    openbot_md = (writer_openbot.sessions_dir / "2026-12-25.md").read_text(encoding="utf-8")
    v1_tl = json.loads(writer_v1.timeline_path.read_text(encoding="utf-8"))
    openbot_tl = json.loads(writer_openbot.timeline_path.read_text(encoding="utf-8"))

    assert f"agent_development#{id_v1}" in v1_md
    assert f"agent_development#{id_openbot}" not in v1_md
    assert "999" not in v1_md
    assert f"agent_development#{id_openbot}" in openbot_md
    assert f"agent_development#{id_v1}" not in openbot_md
    assert "999" not in openbot_md
    assert f"agent_development#{id_v1}" in json.dumps(v1_tl)
    assert f"agent_development#{id_openbot}" not in json.dumps(v1_tl)
    assert f"agent_development#{id_openbot}" in json.dumps(openbot_tl)
    assert f"agent_development#{id_v1}" not in json.dumps(openbot_tl)
    conn.close()


def test_diary_isolates_development_state_across_two_relations_same_instance(tmp_path: Path):
    """Same user with two Relations in the same instance must see only the
    active resolved Relation's development row and diary source."""
    conn = _make_dev_conn()
    id_a = _insert_dev(
        conn, user_id="u1", agent_instance="jung_v1",
        relation_id="rel-a", phase=1, interactions=10,
    )
    id_b = _insert_dev(
        conn, user_id="u1", agent_instance="jung_v1",
        relation_id="rel-b", phase=4, interactions=40,
    )
    relations = {
        "rel-a": {
            "relation_id": "rel-a",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        },
        "rel-b": {
            "relation_id": "rel-b",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        },
    }
    db_a = _ScopedDiaryDB(
        conn, relations, db_instance="jung_v1",
        resolved_by_scope={("jung_v1", "u1"): "rel-a"},
    )
    db_b = _ScopedDiaryDB(
        conn, relations, db_instance="jung_v1",
        resolved_by_scope={("jung_v1", "u1"): "rel-b"},
    )

    shared_root = tmp_path / "agent"
    writer_a = AgentDiaryWriter(db_a, shared_root, user_id="u1", agent_instance="jung_v1")
    writer_b = AgentDiaryWriter(db_b, shared_root, user_id="u1", agent_instance="jung_v1")

    assert writer_a.base_dir == shared_root / "instances" / "jung_v1" / "relations" / "rel-a"
    assert writer_b.base_dir == shared_root / "instances" / "jung_v1" / "relations" / "rel-b"
    assert writer_a.base_dir != writer_b.base_dir

    state_a = writer_a._fetch_development_state()
    state_b = writer_b._fetch_development_state()
    assert state_a is not None and state_a["id"] == id_a and state_a["total_interactions"] == 10
    assert state_b is not None and state_b["id"] == id_b and state_b["total_interactions"] == 40

    writer_a.write_daily_entry(
        "2026-12-25",
        regenerate_profile=False,
        profile_use_llm=False,
        evaluate_development=False,
        development_use_llm=False,
    )
    writer_b.write_daily_entry(
        "2026-12-25",
        regenerate_profile=False,
        profile_use_llm=False,
        evaluate_development=False,
        development_use_llm=False,
    )

    assert not (shared_root / "sessions" / "2026-12-25.md").exists()
    assert not (shared_root / "timeline.json").exists()
    md_a = (writer_a.sessions_dir / "2026-12-25.md").read_text(encoding="utf-8")
    md_b = (writer_b.sessions_dir / "2026-12-25.md").read_text(encoding="utf-8")
    tl_a = writer_a.timeline_path.read_text(encoding="utf-8")
    tl_b = writer_b.timeline_path.read_text(encoding="utf-8")
    assert f"agent_development#{id_a}" in md_a
    assert f"agent_development#{id_b}" not in md_a
    assert f"agent_development#{id_b}" in md_b
    assert f"agent_development#{id_a}" not in md_b
    assert f"agent_development#{id_a}" in tl_a
    assert f"agent_development#{id_b}" not in tl_a
    assert f"agent_development#{id_b}" in tl_b
    assert f"agent_development#{id_a}" not in tl_b
    conn.close()


def test_diary_development_state_returns_none_for_missing_or_revoked_scope(tmp_path: Path):
    """When no row matches the current scope or the Relation is revoked,
    _fetch_development_state returns None instead of leaking other rows."""
    conn = _make_dev_conn()
    _insert_dev(
        conn, user_id="u1", agent_instance="jung_v1",
        relation_id="rel-other", phase=3, interactions=30,
    )
    _insert_dev(
        conn, user_id="u1", agent_instance=None,
        relation_id=None, phase=7, interactions=70,
    )
    relations = {
        "rel-empty": {
            "relation_id": "rel-empty",
            "agent_instance": "jung_openbot",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        },
        "rel-revoked": {
            "relation_id": "rel-revoked",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "revoked",
        },
    }
    db_empty = _ScopedDiaryDB(
        conn, relations, db_instance="jung_v1",
        resolved_by_scope={("jung_openbot", "u1"): "rel-empty"},
    )
    db_revoked = _ScopedDiaryDB(
        conn, relations, db_instance="jung_v1",
        resolved_by_scope={("jung_v1", "u1"): "rel-revoked"},
    )

    writer_empty = AgentDiaryWriter(
        db_empty, tmp_path / "empty", user_id="u1", agent_instance="jung_openbot"
    )
    writer_revoked = AgentDiaryWriter(
        db_revoked, tmp_path / "revoked", user_id="u1", agent_instance="jung_v1"
    )

    assert writer_empty._fetch_development_state() is None
    with pytest.raises(ValueError, match="relation_not_eligible"):
        writer_revoked._fetch_development_state()
    conn.close()


def test_diary_development_state_returns_none_when_scope_denied(tmp_path: Path):
    """Non-admin participant without a resolved Relation gets denied scope -> None."""
    conn = _make_dev_conn()
    _insert_dev(
        conn, user_id="u-no-rel", agent_instance=None,
        relation_id=None, phase=8, interactions=80,
    )
    db_none = _ScopedDiaryDB(conn, {}, db_instance="jung_v1")
    writer = AgentDiaryWriter(
        db_none, tmp_path / "denied", user_id="u-no-rel", agent_instance="jung_v1"
    )
    assert writer._fetch_development_state() is None
    conn.close()


def test_diary_development_state_prefers_exact_instance_over_null_instance(tmp_path: Path):
    """If both an instance-scoped row and a NULL-instance row share the same
    relation_id, the writer deterministically picks its own instance row."""
    conn = _make_dev_conn()
    _insert_dev(
        conn, user_id="u1", agent_instance=None,
        relation_id="rel-v1", phase=1, interactions=5,
    )
    id_exact = _insert_dev(
        conn, user_id="u1", agent_instance="jung_v1",
        relation_id="rel-v1", phase=6, interactions=60,
    )
    relations = {
        "rel-v1": {
            "relation_id": "rel-v1",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        },
    }
    db = _ScopedDiaryDB(conn, relations, db_instance="jung_v1")
    writer = AgentDiaryWriter(db, tmp_path / "exact", user_id="u1", agent_instance="jung_v1")
    state = writer._fetch_development_state()
    assert state is not None and state["id"] == id_exact and state["total_interactions"] == 60
    conn.close()


@pytest.mark.parametrize(
    "extra_cols",
    ["", ", agent_instance TEXT", ", relation_id TEXT"],
)
def test_diary_development_state_fails_closed_without_scope_columns(tmp_path: Path, extra_cols: str):
    """Legacy agent_development schemas missing agent_instance and/or relation_id
    must NOT allow unscoped reads through _fetch_development_state."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        f"""
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL
            {extra_cols},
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
    conn.execute(
        "INSERT INTO agent_development (user_id, phase, total_interactions) VALUES ('u1', 4, 42)"
    )
    conn.commit()
    relations = {
        "rel-v1": {
            "relation_id": "rel-v1",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        }
    }
    db = _ScopedDiaryDB(conn, relations, db_instance="jung_v1")
    writer = AgentDiaryWriter(db, tmp_path / "agent", user_id="u1", agent_instance="jung_v1")
    assert writer._fetch_development_state() is None
    conn.close()
