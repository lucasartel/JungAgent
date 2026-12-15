"""Conversation relation binding tests."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import threading
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
original_core = sys.modules.get("core")
original_models = sys.modules.get("core.models")
core_package = types.ModuleType("core")
core_package.__path__ = [str(REPO_ROOT / "core")]
sys.modules["core"] = core_package
try:
    models_spec = importlib.util.spec_from_file_location("core.models", REPO_ROOT / "core" / "models.py")
    models_module = importlib.util.module_from_spec(models_spec)
    assert models_spec.loader is not None
    models_spec.loader.exec_module(models_module)
    sys.modules["core.models"] = models_module
    conv_spec = importlib.util.spec_from_file_location(
        "core.db.conversations", REPO_ROOT / "core" / "db" / "conversations.py"
    )
    conv_module = importlib.util.module_from_spec(conv_spec)
    assert conv_spec.loader is not None
    conv_spec.loader.exec_module(conv_module)
    ConversationDatabaseMixin = conv_module.ConversationDatabaseMixin

    rel_spec = importlib.util.spec_from_file_location(
        "core.db.relations_for_conv_test", REPO_ROOT / "core" / "db" / "relations.py"
    )
    rel_module = importlib.util.module_from_spec(rel_spec)
    assert rel_spec.loader is not None
    rel_spec.loader.exec_module(rel_module)
    RelationsDatabaseMixin = rel_module.RelationsDatabaseMixin
finally:
    if original_core is None:
        sys.modules.pop("core", None)
    else:
        sys.modules["core"] = original_core
    if original_models is None:
        sys.modules.pop("core.models", None)
    else:
        sys.modules["core.models"] = original_models


class _ConversationRelationDB(ConversationDatabaseMixin):
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.mem0 = None
        self.agent_instance = "jung_a"
        self.development_updates = []
        self.fact_extractions = []
        self.conn.executescript(
            """
            CREATE TABLE conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                user_name TEXT NOT NULL,
                session_id TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                user_input TEXT NOT NULL,
                ai_response TEXT NOT NULL,
                archetype_analyses TEXT,
                detected_conflicts TEXT,
                tension_level REAL DEFAULT 0.0,
                affective_charge REAL DEFAULT 0.0,
                existential_depth REAL DEFAULT 0.0,
                intensity_level INTEGER DEFAULT 5,
                complexity TEXT DEFAULT 'medium',
                keywords TEXT,
                chroma_id TEXT UNIQUE,
                platform TEXT DEFAULT 'telegram',
                relation_id TEXT,
                agent_instance TEXT
            );
            CREATE TABLE archetype_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                conversation_id INTEGER,
                archetype1 TEXT,
                archetype2 TEXT,
                conflict_type TEXT,
                tension_level REAL,
                description TEXT
            );
            """
        )
        self.conn.commit()

    def get_agent_relation_for_participant(self, *, agent_instance: str, participant_user_id: str):
        if agent_instance == "jung_a" and participant_user_id == "user_a":
            return {"relation_id": "rel-a"}
        return None

    def get_agent_relation(self, relation_id: str):
        if relation_id == "rel-a":
            return {
                "relation_id": "rel-a",
                "status": "active",
                "consent_status": "granted",
            }
        return None

    def _update_agent_development(self, user_id: str):
        self.development_updates.append(user_id)

    def extract_and_save_facts_v2(
        self, user_id: str, user_input: str, conversation_id: int, relation_id=None
    ):
        self.fact_extractions.append((user_id, user_input, conversation_id, relation_id))


def test_save_binds_existing_relation_and_refuses_unbound_participant():
    db = _ConversationRelationDB()
    related_id = db.save_conversation("user_a", "A", "related", "ok")
    with pytest.raises(ValueError, match="relation_scope_required_for_conversation"):
        db.save_conversation("user_b", "B", "unbound", "ok")

    related = db.conn.execute(
        "SELECT relation_id, agent_instance FROM conversations WHERE id = ?", (related_id,)
    ).fetchone()
    assert related["relation_id"] == "rel-a"
    assert related["agent_instance"] == "jung_a"
    assert db.conn.execute("SELECT COUNT(*) FROM conversations WHERE user_id = 'user_b'").fetchone()[0] == 0
    assert [row["id"] for row in db.get_user_conversations("user_a", relation_id="rel-a")] == [related_id]
    assert db.count_conversations("user_a", relation_id="rel-a") == 1
    assert db.fact_extractions[0][-1] == "rel-a"


class _ScopedConversationRelationDB(RelationsDatabaseMixin, ConversationDatabaseMixin):
    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.mem0 = None
        self.agent_instance = "jung_v1"
        self.conn.executescript(
            """
            CREATE TABLE conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                user_name TEXT NOT NULL,
                session_id TEXT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                user_input TEXT NOT NULL,
                ai_response TEXT NOT NULL,
                archetype_analyses TEXT,
                detected_conflicts TEXT,
                tension_level REAL DEFAULT 0.0,
                affective_charge REAL DEFAULT 0.0,
                existential_depth REAL DEFAULT 0.0,
                intensity_level INTEGER DEFAULT 5,
                complexity TEXT DEFAULT 'medium',
                keywords TEXT,
                chroma_id TEXT UNIQUE,
                platform TEXT DEFAULT 'telegram',
                relation_id TEXT,
                agent_instance TEXT
            );
            CREATE TABLE archetype_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                conversation_id INTEGER,
                archetype1 TEXT,
                archetype2 TEXT,
                conflict_type TEXT,
                tension_level REAL,
                description TEXT
            );
            """
        )
        self._init_relations_schema()
        self.conn.commit()

    def _update_agent_development(self, user_id: str):
        return None

    def extract_and_save_facts_v2(
        self, user_id: str, user_input: str, conversation_id: int, relation_id=None
    ):
        return []


def test_count_conversations_scopes_explicit_agent_instance_while_writes_stay_isolated(monkeypatch):
    writer = types.ModuleType("user_profile_writer")
    writer.write_session_entry = lambda **kwargs: None
    monkeypatch.setitem(sys.modules, "user_profile_writer", writer)
    db = _ScopedConversationRelationDB()
    rel_default = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="user_a",
        status="active",
        consent_status="granted",
    )
    rel_openbot = db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id="user_a",
        status="active",
        consent_status="granted",
    )

    db.save_conversation("user_a", "A", "hello default", "hi")
    for idx in range(2):
        db.conn.execute(
            "INSERT INTO conversations "
            "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("user_a", "A", f"hello openbot {idx}", "hi", rel_openbot, "jung_openbot"),
        )
    db.conn.commit()

    assert db.count_conversations("user_a", relation_id=rel_default) == 1
    assert db.count_conversations("user_a", relation_id=rel_openbot, agent_instance="jung_openbot") == 2
    assert db.count_conversations("user_a", agent_instance="jung_openbot") == 2
    assert [row["user_input"] for row in db.get_user_conversations("user_a", relation_id=rel_default)] == ["hello default"]

    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        db.count_conversations("user_a", relation_id=rel_openbot)
    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        db.get_user_conversations("user_a", relation_id=rel_openbot)
    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        db.count_conversations("user_a", relation_id=rel_default, agent_instance="jung_openbot")
    with pytest.raises(TypeError):
        db.save_conversation("user_a", "A", "cross", "hi", agent_instance="jung_openbot")
    with pytest.raises(TypeError):
        db.get_user_conversations("user_a", agent_instance="jung_openbot")
