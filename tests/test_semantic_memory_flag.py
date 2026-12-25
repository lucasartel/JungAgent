"""Offline tests for SEMANTIC_MEMORY_ENABLED runtime switch (SQL-only mode)."""
from __future__ import annotations

import importlib
import json
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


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


def _setup_minimal_db(db_path: Path):
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            user_name TEXT,
            first_name TEXT,
            platform TEXT,
            platform_id TEXT,
            last_seen DATETIME
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            user_name TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            session_id TEXT,
            user_input TEXT,
            ai_response TEXT,
            archetype_analyses TEXT,
            detected_conflicts TEXT,
            tension_level REAL,
            affective_charge REAL,
            existential_depth REAL,
            intensity_level INTEGER,
            complexity TEXT,
            keywords TEXT,
            platform TEXT,
            chroma_id TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT,
            participant_user_id TEXT,
            org_id TEXT,
            relation_type TEXT,
            status TEXT,
            consent_status TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO users (user_id, user_name, first_name, platform, platform_id)
        VALUES ('admin-1', 'Admin', 'Admin', 'telegram', '12345')
        """
    )
    conn.execute(
        """
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
        VALUES ('rel-1', 'test_jung_ci', 'admin-1', 'active', 'granted')
        """
    )
    conn.execute(
        """
        INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, user_input, ai_response, keywords, platform)
        VALUES ('admin-1', 'Admin', 'test_jung_ci', 'rel-1', 'conversa sobre filosofia e silencio', 'resposta reflexiva', 'filosofia,silencio', 'telegram')
        """
    )
    conn.commit()
    return conn


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, True),
        ("", True),
        ("true", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("no", False),
        ("off", False),
        ("invalid", True),
    ],
)
def test_semantic_memory_enabled_flag_parsing(monkeypatch, raw, expected):
    import instance_config

    if raw is None:
        monkeypatch.delenv("SEMANTIC_MEMORY_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", raw)

    assert instance_config.semantic_memory_enabled() is expected
    assert instance_config.instance_summary()["semantic_memory_enabled"] is expected


def test_hybrid_db_init_respects_semantic_memory_flag(monkeypatch, tmp_path):
    _ensure_stub_modules(monkeypatch)
    from core.config import Config
    from core.database import HybridDatabaseManager

    calls = []

    class _FakeMem0:
        def set_relation_resolver(self, _fn):
            pass

        def set_relation_eligibility_checker(self, _fn):
            pass

    fake_adapter_mod = types.ModuleType("mem0_memory_adapter")

    def _fake_create():
        calls.append("called")
        return _FakeMem0()

    fake_adapter_mod.create_mem0_adapter = _fake_create
    monkeypatch.setitem(sys.modules, "mem0_memory_adapter", fake_adapter_mod)
    monkeypatch.setattr(Config, "SQLITE_PATH", str(tmp_path / "db_off.sqlite"))
    monkeypatch.setattr(Config, "OPENROUTER_API_KEY", None)
    monkeypatch.setattr(Config, "ANTHROPIC_API_KEY", None)

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    db_off = HybridDatabaseManager()
    assert db_off.mem0 is None
    assert calls == []
    db_off.conn.close()

    monkeypatch.setattr(Config, "SQLITE_PATH", str(tmp_path / "db_on.sqlite"))
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    db_on = HybridDatabaseManager()
    assert db_on.mem0 is not None
    assert calls == ["called"]
    db_on.conn.close()


def test_save_conversation_skips_mem0_when_disabled(monkeypatch, tmp_path):
    import threading
    from core.db.conversations import ConversationDatabaseMixin

    calls = []

    class _FakeMem0:
        def add_exchange(self, user_id, user_input, ai_response, relation_id=None):
            calls.append((user_id, user_input, ai_response, relation_id))

    class _FakeDB(ConversationDatabaseMixin):
        def __init__(self, conn):
            self.conn = conn
            self._lock = threading.RLock()
            self.agent_instance = "test_jung_ci"
            self.mem0 = _FakeMem0()

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            return "rel-1"

        def get_agent_relation(self, relation_id):
            return {"relation_id": "rel-1", "status": "active", "consent_status": "granted"}

        def _update_agent_development(self, _user_id):
            pass

        def extract_and_save_facts(self, *_args, **_kwargs):
            return []

    conn = _setup_minimal_db(tmp_path / "conv.sqlite")
    db = _FakeDB(conn)

    # Avoid side effects from rumination/session log hooks in this unit test.
    fake_rumination = types.ModuleType("jung_rumination")

    class _NoopRumination:
        def __init__(self, _db):
            pass

        def ingest(self, _payload):
            return []

    fake_rumination.RuminationEngine = _NoopRumination
    monkeypatch.setitem(sys.modules, "jung_rumination", fake_rumination)
    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **_kwargs: None
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)
    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, _r: ("test_jung_ci", "rel-1")
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    conv_id_off = db.save_conversation("admin-1", "Admin", "ola", "oi", platform="openbot", relation_id="rel-1")
    assert conv_id_off > 0
    assert calls == []

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    conv_id_on = db.save_conversation("admin-1", "Admin", "ola2", "oi2", platform="openbot", relation_id="rel-1")
    assert conv_id_on > conv_id_off
    assert len(calls) == 1
    assert calls[0][3] == "rel-1"
    conn.close()


def test_semantic_search_falls_back_to_sqlite_when_disabled(monkeypatch, tmp_path):
    from core.db.semantic_memory import SemanticMemoryDatabaseMixin

    calls = []

    class _FakeMem0:
        def get_context(self, user_id, query, limit=5, relation_id=None):
            calls.append((user_id, query, limit, relation_id))
            return "- memoria remota mem0"

    class _FakeDB(SemanticMemoryDatabaseMixin):
        def __init__(self, conn):
            self.conn = conn
            self.agent_instance = "test_jung_ci"
            self.mem0 = _FakeMem0()

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            return "rel-1"

        def get_agent_relation(self, relation_id):
            return {"relation_id": "rel-1", "status": "active", "consent_status": "granted"}

    conn = _setup_minimal_db(tmp_path / "search.sqlite")
    db = _FakeDB(conn)

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    off_results = db.semantic_search("admin-1", "filosofia", k=3, relation_id="rel-1")
    assert calls == []
    assert len(off_results) == 1
    assert "filosofia" in off_results[0]["user_input"]

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    on_results = db.semantic_search("admin-1", "filosofia", k=3, relation_id="rel-1")
    assert len(calls) == 1
    assert on_results[0]["metadata"]["type"] == "mem0_qdrant"
    conn.close()


def test_engine_mem0_client_and_semantic_context_respect_flag(monkeypatch):
    _ensure_stub_modules(monkeypatch)
    from core.engine import JungianEngine

    calls = []

    class _FakeMem0:
        def get_context(self, user_id, query, limit=10, relation_id=None):
            calls.append((user_id, query, limit, relation_id))
            return "- lembranca semantica"

    class _FakeDB:
        mem0 = _FakeMem0()
        agent_instance = "test_jung_ci"

        def get_agent_relation(self, relation_id):
            return {
                "relation_id": relation_id,
                "agent_instance": "test_jung_ci",
                "participant_user_id": "user-1",
                "status": "active",
                "consent_status": "granted",
            }

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            return "rel-1"

        def build_priority_fact_context(self, *_args, **_kwargs):
            return "fatos sql"

        def build_rich_context(self, *_args, **_kwargs):
            return "contexto sqlite"

    engine = JungianEngine.__new__(JungianEngine)
    engine.db = _FakeDB()
    engine._resolve_prompt_relation = lambda _u: "rel-1"
    engine._get_admin_user_id = lambda: "other-admin"
    engine._build_directed_memory_recall = lambda *_a, **_kw: {"triggered": False, "text": "", "stats": {}}

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    assert engine._mem0_client() is None
    ctx_off, stats_off = engine._build_semantic_context("user-1", "oi", [])
    assert calls == []
    assert stats_off["used_sqlite_fallback"] is True
    assert "contexto sqlite" in ctx_off

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    assert engine._mem0_client() is engine.db.mem0
    ctx_on, stats_on = engine._build_semantic_context("user-1", "oi", [])
    assert len(calls) == 1
    assert stats_on["used_sqlite_fallback"] is False
    assert "lembranca semantica" in ctx_on


def test_will_proactive_semantic_memory_effect_respects_flag(monkeypatch):
    from engines.will_proactive_record import _invoke

    calls = []

    class _FakeMem0:
        def add_exchange(self, user_id, user_input, ai_response):
            calls.append((user_id, user_input, ai_response))

    db = SimpleNamespace(mem0=_FakeMem0())
    conv = {"user_id": "admin-1", "user_input": "m", "ai_response": "r"}

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    status_off, reason_off = _invoke(db, "semantic_memory", conv)
    assert (status_off, reason_off) == ("blocked", "semantic_memory_unavailable")
    assert calls == []

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    status_on, reason_on = _invoke(db, "semantic_memory", conv)
    assert (status_on, reason_on) == ("returned", None)
    assert len(calls) == 1


def test_healthcheck_reports_sql_only_when_disabled(monkeypatch, tmp_path, capsys):
    import instance_healthcheck

    db_file = tmp_path / "hc.sqlite"
    conn = _setup_minimal_db(db_file)

    fake_setup = types.ModuleType("instance_setup")
    fake_setup.build_instance_setup_payload = lambda _db: {"overall_status": "ok", "checks": []}
    monkeypatch.setitem(sys.modules, "instance_setup", fake_setup)

    fake_jung_core = types.ModuleType("jung_core")

    class _FakeConfig:
        SQLITE_PATH = str(db_file)
        CHROMA_PATH = str(tmp_path / "chroma")

    class _FakeDB:
        def __init__(self):
            self.conn = conn

    fake_jung_core.DatabaseManager = _FakeDB
    fake_jung_core.Config = _FakeConfig
    monkeypatch.setitem(sys.modules, "jung_core", fake_jung_core)
    monkeypatch.delenv("QDRANT_URL", raising=False)
    monkeypatch.delenv("QDRANT_API_KEY", raising=False)

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    instance_healthcheck.run_healthcheck(json_output=True)
    off_payload = json.loads(capsys.readouterr().out)
    assert off_payload["semantic_memory"]["enabled"] is False
    assert off_payload["semantic_memory"]["backend"] == "sql_only"
    qdrant_check_off = next(c for c in off_payload["checks"] if c["title"] == "Qdrant semantic memory")
    assert qdrant_check_off["status"] == "ok"

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    instance_healthcheck.run_healthcheck(json_output=True)
    on_payload = json.loads(capsys.readouterr().out)
    assert on_payload["semantic_memory"]["enabled"] is True
    assert on_payload["semantic_memory"]["backend"] == "legacy_fallback"
    qdrant_check_on = next(c for c in on_payload["checks"] if c["title"] == "Qdrant semantic memory")
    assert qdrant_check_on["status"] == "warning"
    conn.close()


def test_research_lab_memory_metrics_skips_mem0_health_when_disabled(monkeypatch, tmp_path):
    import importlib.util

    fastapi_existing = sys.modules.get("fastapi")
    if fastapi_existing is None or not hasattr(fastapi_existing, "HTTPException"):
        fastapi_mod = types.ModuleType("fastapi")

        class _HTTPException(Exception):
            def __init__(self, status_code=500, detail=""):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        fastapi_mod.HTTPException = _HTTPException
        monkeypatch.setitem(sys.modules, "fastapi", fastapi_mod)

    mod_path = Path(__file__).resolve().parents[1] / "admin_web" / "routes" / "research_lab_memory.py"
    spec = importlib.util.spec_from_file_location("research_lab_memory_flag_test", mod_path)
    research_lab_memory = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(research_lab_memory)

    health_calls = []

    class _FakeMem0:
        def health_check(self):
            health_calls.append("called")
            return True

    conn = _setup_minimal_db(tmp_path / "lab.sqlite")
    db = SimpleNamespace(conn=conn, mem0=_FakeMem0(), chroma_enabled=False)

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    payload_off = research_lab_memory._build_memory_metrics_payload(db, admin=None, agent_instance="test_jung_ci")
    assert payload_off["layers"]["mem0"]["enabled"] is False
    assert payload_off["layers"]["mem0"]["error"] == "semantic_memory_disabled"
    assert health_calls == []

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    payload_on = research_lab_memory._build_memory_metrics_payload(db, admin=None, agent_instance="test_jung_ci")
    assert payload_on["layers"]["mem0"]["enabled"] is True
    assert payload_on["layers"]["mem0"]["healthy"] is True
    assert health_calls == ["called"]
    conn.close()


def test_create_mem0_adapter_stays_available_for_erase_scripts(monkeypatch):
    import mem0_memory_adapter

    created = []

    class _FakeAdapter:
        pass

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://example-qdrant.invalid")
    monkeypatch.setattr(mem0_memory_adapter, "Mem0MemoryAdapter", lambda: (created.append(1) or _FakeAdapter()))

    adapter = mem0_memory_adapter.create_mem0_adapter()
    assert adapter is not None
    assert created == [1]
