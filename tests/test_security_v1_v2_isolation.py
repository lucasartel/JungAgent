"""Security regression tests for strict v1/v2 instance isolation."""
from __future__ import annotations

import logging
import sqlite3
import threading
import types

import pytest

from agent_identity_context_builder import AgentIdentityContextBuilder
from consciousness_loop import ConsciousnessLoopManager
from core.db.relation_scope import legacy_quarantine_clause, personal_scope_clause


class _LoopStubDB:
    def __init__(self, agent_instance: str):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.agent_instance = agent_instance
        self.conn.executescript(
            """
            CREATE TABLE agent_dreams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                agent_instance TEXT,
                origin_relation_id TEXT,
                symbolic_theme TEXT,
                extracted_insight TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE rumination_fragments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                agent_instance TEXT,
                relation_id TEXT,
                source_kind TEXT,
                content TEXT,
                tension_level REAL,
                affective_charge REAL,
                existential_depth REAL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                agent_instance TEXT,
                relation_id TEXT,
                user_input TEXT,
                timestamp TEXT
            );
            CREATE TABLE agent_will_states (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                agent_instance TEXT,
                relation_id TEXT,
                scope_kind TEXT,
                cycle_id TEXT,
                dominant_will TEXT,
                daily_text TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        self.conn.commit()


def _seed_dreams(db: _LoopStubDB, admin_id: str) -> None:
    db.conn.executemany(
        """INSERT INTO agent_dreams
           (user_id, agent_instance, origin_relation_id, symbolic_theme, extracted_insight)
           VALUES (?, ?, ?, ?, ?)""",
        [
            (admin_id, None, None, "LEGADO_NULL_V1", "RESIDUO_PRIVADO_NULL_V1"),
            (admin_id, "jung_openbot", None, "SONHO_V2_GLOBAL", "RESIDUO_V2_GLOBAL"),
            (admin_id, "jung_openbot", "rel-v2", "SONHO_V2_RELACAO", "RESIDUO_PRIVADO_REL_V2"),
            (admin_id, "jung_v1", "rel-v1", "SONHO_V1_RELACAO", "RESIDUO_PRIVADO_REL_V1"),
        ],
    )
    db.conn.commit()


def test_legacy_quarantine_and_personal_scope_strict_for_non_default(monkeypatch):
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    db = _LoopStubDB("jung_v1")
    _seed_dreams(db, "admin-1")
    cursor = db.conn.cursor()

    # Default instance keeps legacy NULL rows while quarantine still hides relation-stamped rows.
    v1_sql, v1_params = legacy_quarantine_clause(
        cursor, table="agent_dreams", relation_column="origin_relation_id", agent_instance="jung_v1"
    )
    v1_themes = [
        r[0]
        for r in cursor.execute(
            f"SELECT symbolic_theme FROM agent_dreams WHERE user_id = ?{v1_sql} ORDER BY id",
            ("admin-1", *v1_params),
        ).fetchall()
    ]
    assert v1_themes == ["LEGADO_NULL_V1"]

    # Non-default instance NEVER sees legacy NULL rows or v1 rows, and quarantine still hides rel-v2.
    v2_sql, v2_params = legacy_quarantine_clause(
        cursor, table="agent_dreams", relation_column="origin_relation_id", agent_instance="jung_openbot"
    )
    v2_themes = [
        r[0]
        for r in cursor.execute(
            f"SELECT symbolic_theme FROM agent_dreams WHERE user_id = ?{v2_sql} ORDER BY id",
            ("admin-1", *v2_params),
        ).fetchall()
    ]
    assert v2_themes == ["SONHO_V2_GLOBAL"]

    # personal_scope_clause follows the exact same strict default-only legacy NULL rule.
    p2_sql, p2_params = personal_scope_clause(
        cursor, table="agent_dreams", relation_column="origin_relation_id",
        relation_id=None, agent_instance="jung_openbot",
    )
    p2_themes = [
        r[0]
        for r in cursor.execute(
            f"SELECT symbolic_theme FROM agent_dreams WHERE user_id = ?{p2_sql} ORDER BY id",
            ("admin-1", *p2_params),
        ).fetchall()
    ]
    assert p2_themes == ["SONHO_V2_GLOBAL"]

    # Missing agent_instance column fails closed for non-default instances.
    cursor.execute("CREATE TABLE legacy_no_inst (id INTEGER PRIMARY KEY, origin_relation_id TEXT)")
    missing_sql, missing_params = legacy_quarantine_clause(
        cursor, table="legacy_no_inst", relation_column="origin_relation_id", agent_instance="jung_openbot"
    )
    assert "1 = 0" in missing_sql
    assert missing_params == []


def test_rumination_dream_material_isolates_legacy_null_and_v2_dreams(monkeypatch, caplog):
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-1")

    db_v1 = _LoopStubDB("jung_v1")
    _seed_dreams(db_v1, "admin-1")
    db_v1.conn.execute("DELETE FROM agent_dreams WHERE agent_instance = 'jung_openbot'")
    db_v1.conn.commit()

    def _run_dream_intro_query(agent_instance: str, db: _LoopStubDB) -> tuple[list[str], str]:
        manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
        manager.db = db
        manager.agent_instance = agent_instance
        manager.admin_user_id = "admin-1"
        cursor = db.conn.cursor()
        dream_clause, dream_params = legacy_quarantine_clause(
            cursor,
            table="agent_dreams",
            relation_column="origin_relation_id",
            agent_instance=manager.agent_instance,
        )
        with caplog.at_level(logging.INFO):
            rows = cursor.execute(
                f"SELECT symbolic_theme, extracted_insight FROM agent_dreams "
                f"WHERE user_id = ?{dream_clause} ORDER BY id DESC LIMIT 1",
                ("admin-1", *dream_params),
            ).fetchall()
        return [r[0] for r in rows], "\n".join(rec.getMessage() for rec in caplog.records)

    # (a) Legacy NULL dream enters default v1 rumination, never v2.
    v1_rows, v1_logs = _run_dream_intro_query("jung_v1", db_v1)
    assert v1_rows == ["LEGADO_NULL_V1"]
    assert "RESIDUO_PRIVADO_NULL_V1" not in v1_logs
    assert "RESIDUO_PRIVADO_REL_V1" not in v1_logs

    # When v2 has ONLY legacy NULL and v1 rows (no v2 global dream), v2 sees nothing.
    db_v2_only_null = _LoopStubDB("jung_openbot")
    _seed_dreams(db_v2_only_null, "admin-1")
    db_v2_only_null.conn.execute("DELETE FROM agent_dreams WHERE agent_instance = 'jung_openbot'")
    db_v2_only_null.conn.commit()
    v2_empty, v2_logs_empty = _run_dream_intro_query("jung_openbot", db_v2_only_null)
    assert v2_empty == []
    assert "RESIDUO_PRIVADO_NULL_V1" not in v2_logs_empty

    # (b) v2 dream enters ONLY v2 rumination; relation-stamped v2 dream stays quarantined.
    db_shared = _LoopStubDB("jung_openbot")
    _seed_dreams(db_shared, "admin-1")
    v2_rows, v2_logs = _run_dream_intro_query("jung_openbot", db_shared)
    assert v2_rows == ["SONHO_V2_GLOBAL"]
    assert "SONHO_V2_RELACAO" not in v2_rows
    assert "RESIDUO_PRIVADO_REL_V2" not in v2_logs
    assert "RESIDUO_PRIVADO_NULL_V1" not in v2_logs


def test_identity_builder_uses_instance_world_fetcher_not_global_singleton(monkeypatch):
    import world_consciousness as wc_module

    calls = []

    class _GlobalForbidden:
        def get_world_state(self, force_refresh=False):
            raise AssertionError("global world_consciousness singleton must not be used")

    class _FakeFetcher:
        def __init__(self, agent_instance=None):
            self.agent_instance = agent_instance
            calls.append(("init", agent_instance))

        def get_world_state(self, force_refresh=False):
            calls.append(("get", self.agent_instance, force_refresh))
            return {
                "knowledge_source_decision": "internal",
                "knowledge_resolution_summary": f"world-of-{self.agent_instance}",
                "knowledge_gap": {"gap_question": f"gap-{self.agent_instance}"},
                "dynamic_queries": [],
            }

    monkeypatch.setattr(wc_module, "world_consciousness", _GlobalForbidden())
    monkeypatch.setattr(wc_module, "WorldConsciousnessFetcher", _FakeFetcher)

    builder = AgentIdentityContextBuilder(types.SimpleNamespace(conn=None), agent_instance="jung_openbot")
    signal = builder._get_latest_world_knowledge_signal()

    assert signal is not None
    assert signal["knowledge_resolution_summary"] == "world-of-jung_openbot"
    assert ("init", "jung_openbot") in calls
    assert ("get", "jung_openbot", False) in calls


def test_goal_manager_and_action_proposer_pass_agent_instance_to_load_latest_will_state(monkeypatch):
    import will_engine
    from engines.action_proposer import _safe_load_will
    from engines.goal_manager import GoalManager

    seen = []

    def _fake_load(db, user_id=None, cycle_id=None, **kwargs):
        seen.append((user_id, cycle_id, kwargs.get("agent_instance")))
        return None

    monkeypatch.setattr(will_engine, "load_latest_will_state", _fake_load)

    _safe_load_will(types.SimpleNamespace(), user_id="u-v2", agent_instance="jung_openbot")
    assert seen[-1] == ("u-v2", None, "jung_openbot")

    manager = GoalManager(types.SimpleNamespace(conn=None), agent_instance="jung_openbot")
    with pytest.raises(ValueError, match="latest_will_state_not_found"):
        manager.create_from_latest_will(user_id="u-v2", cycle_id="2026-12-23")
    assert seen[-1] == ("u-v2", "2026-12-23", "jung_openbot")
