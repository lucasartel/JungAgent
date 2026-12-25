"""Shared test helpers for PR #207 semantic-memory flag review tests."""
from __future__ import annotations

import sqlite3
import sys
import threading
import types
from contextlib import contextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _ensure_stub_modules(monkeypatch):
    openai_existing = sys.modules.get("openai")
    if openai_existing is None or not hasattr(openai_existing, "OpenAI"):
        openai_mod = types.ModuleType("openai")

        class _OpenAI:
            def __init__(self, *args, **kwargs):
                pass

        openai_mod.OpenAI = _OpenAI
        monkeypatch.setitem(sys.modules, "openai", openai_mod)
    anthropic_existing = sys.modules.get("anthropic")
    if anthropic_existing is None or not hasattr(anthropic_existing, "Anthropic"):
        anthropic_mod = types.ModuleType("anthropic")

        class _Anthropic:
            def __init__(self, *args, **kwargs):
                pass

        anthropic_mod.Anthropic = _Anthropic
        monkeypatch.setitem(sys.modules, "anthropic", anthropic_mod)


class _EraseDB:
    def __init__(self, conn, *, agent_instance="jung_v1", mem0=None):
        self.conn = conn
        self._lock = threading.RLock()
        self.agent_instance = agent_instance
        self.mem0 = mem0

    @contextmanager
    def transaction(self):
        with self._lock:
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    # Reuse canonical mixin methods
    from core.db.users import UserDatabaseMixin as _U

    _relation_registry_present = _U._relation_registry_present
    _user_relation_scope_for_erase = _U._user_relation_scope_for_erase
    _erase_inventory_tables = staticmethod(_U._erase_inventory_tables)
    _table_exists_and_columns = staticmethod(_U._table_exists_and_columns)
    _table_relation_column = staticmethod(_U._table_relation_column)
    _scan_other_instance_rows = _U._scan_other_instance_rows
    _scan_inventory_survivors = _U._scan_inventory_survivors
    _legacy_file_candidates_blocking = staticmethod(_U._legacy_file_candidates_blocking)
    _scan_legacy_files_without_relation = staticmethod(_U._scan_legacy_files_without_relation)
    _erase_user_vectors = _U._erase_user_vectors
    delete_user_with_report = _U.delete_user_with_report
    delete_user_completely = _U.delete_user_completely
    get_user = _U.get_user



def _make_erase_conn(db_path: Path):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            user_name TEXT,
            platform TEXT
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            user_input TEXT,
            ai_response TEXT
        );
        CREATE TABLE user_organization_mapping (
            user_id TEXT,
            org_id TEXT,
            status TEXT
        );
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            consent_status TEXT NOT NULL
        );
        INSERT INTO users (user_id, user_name, platform) VALUES ('u1', 'Alice', 'telegram');
        INSERT INTO users (user_id, user_name, platform) VALUES ('u2', 'Bob', 'telegram');
        INSERT INTO conversations (user_id, agent_instance, relation_id, user_input, ai_response) VALUES ('u1', 'jung_v1', 'rel-u1-v1', 'oi', 'ola');
        INSERT INTO user_organization_mapping (user_id, org_id, status) VALUES ('u1', 'org-1', 'active');
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u1-v1', 'jung_v1', 'u1', 'active', 'granted');
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u2-v1', 'jung_v1', 'u2', 'active', 'granted');
        """
    )
    conn.commit()
    return conn


class _FakeVectorAdapter:
    def __init__(self, store: dict[str, int]):
        self.store = store
        self.deleted_relations: list[str] = []

    def namespace_state(self, namespace: str):
        return {
            "count": int(self.store.get(namespace, 0)),
            "truncated": False,
            "limit": 1000,
        }

    def relation_state(self, relation_id: str):
        return self.namespace_state(f"relation:{relation_id}")

    def delete_relation(self, relation_id: str):
        self.deleted_relations.append(relation_id)
        self.store[f"relation:{relation_id}"] = 0



def _make_full_scoped_erase_conn(db_path: Path):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            user_name TEXT,
            platform TEXT
        );
        CREATE TABLE user_organization_mapping (
            user_id TEXT,
            org_id TEXT,
            status TEXT
        );
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            consent_status TEXT NOT NULL
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            user_input TEXT,
            ai_response TEXT
        );
        CREATE TABLE user_facts_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            fact_category TEXT,
            fact_type TEXT,
            fact_attribute TEXT,
            fact_value TEXT,
            confidence REAL,
            context TEXT,
            is_current INTEGER DEFAULT 1
        );
        CREATE TABLE knowledge_gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            topic TEXT,
            the_gap TEXT
        );
        INSERT INTO users (user_id, user_name, platform) VALUES ('u1', 'Alice', 'telegram');
        INSERT INTO user_organization_mapping (user_id, org_id, status) VALUES ('u1', 'org-1', 'active');
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u1-v1', 'jung_v1', 'u1', 'active', 'granted');
        INSERT INTO conversations (user_id, agent_instance, relation_id, user_input, ai_response)
            VALUES ('u1', 'jung_v1', 'rel-u1-v1', 'msg v1', 'resp v1');
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
            VALUES ('u1', 'jung_v1', 'rel-u1-v1', 'vida', 'profissao', 'cargo', 'medica', 0.9, 'ctx v1');
        INSERT INTO knowledge_gaps (user_id, agent_instance, relation_id, topic, the_gap)
            VALUES ('u1', 'jung_v1', 'rel-u1-v1', 'tema v1', 'duvida v1');
        """
    )
    conn.commit()
    return conn
