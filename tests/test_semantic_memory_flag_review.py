"""Regression tests for PR #207 review findings (erasure & flush privacy)."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import sqlite3
import sys
import threading
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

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

    _user_relation_scope_for_erase = _U._user_relation_scope_for_erase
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
        INSERT INTO conversations (user_id, user_input, ai_response) VALUES ('u1', 'oi', 'ola');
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


def test_delete_user_erases_historical_vectors_with_flag_off(monkeypatch, tmp_path):
    """When SEMANTIC_MEMORY_ENABLED=false and QDRANT_URL is set, erasure still
    deletes and verifies ONLY this instance's Relation namespace lazily."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    store = {"relation:rel-u1-v1": 3, "relation:rel-u2-v1": 5, "u1": 0}
    adapter = _FakeVectorAdapter(store)
    created = []
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter,
        "create_mem0_adapter",
        lambda: (created.append(1) or adapter),
    )

    conn = _make_erase_conn(tmp_path / "erase_ok.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1")
    assert report["sqlite_deleted"] is True
    assert report["vectors_clean"] is True
    assert report["clean"] is True
    assert db.mem0 is None
    assert created == [1]
    assert adapter.deleted_relations == ["rel-u1-v1"]
    assert store["relation:rel-u1-v1"] == 0
    assert store["relation:rel-u2-v1"] == 5
    assert db.get_user("u1") is None
    assert db.get_user("u2") is not None
    conn.close()


def test_delete_user_refuses_false_clean_for_legacy_vectors_and_other_instance(
    monkeypatch, tmp_path
):
    """Legacy pre-Relation vectors and other-instance Relations are never deleted
    by inference and prevent claiming complete erasure."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    store = {"relation:rel-u1-v1": 2, "relation:rel-u1-v2": 4, "u1": 7}
    adapter = _FakeVectorAdapter(store)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(mem0_memory_adapter, "create_mem0_adapter", lambda: adapter)

    conn = _make_erase_conn(tmp_path / "erase_multi.sqlite")
    conn.execute(
        """
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
        VALUES ('rel-u1-v2', 'jung_v2', 'u1', 'active', 'granted')
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1")
    assert report["sqlite_deleted"] is True
    assert report["vectors_clean"] is False
    assert report["vectors_reason"] == "other_instance_relations_present"
    assert adapter.deleted_relations == ["rel-u1-v1"]
    assert store["relation:rel-u1-v2"] == 4
    assert store["u1"] == 7
    conn.close()


def test_delete_user_reports_legacy_remaining_when_no_other_instance(
    monkeypatch, tmp_path
):
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    store = {"relation:rel-u1-v1": 1, "u1": 3}
    adapter = _FakeVectorAdapter(store)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(mem0_memory_adapter, "create_mem0_adapter", lambda: adapter)

    conn = _make_erase_conn(tmp_path / "erase_legacy.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1")
    assert report["sqlite_deleted"] is True
    assert report["vectors_clean"] is False
    assert report["vectors_reason"] == "legacy_vectors_remaining"
    assert store["u1"] == 3
    conn.close()


def test_delete_user_reports_unknown_when_qdrant_url_absent(monkeypatch, tmp_path):
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.delenv("QDRANT_URL", raising=False)

    conn = _make_erase_conn(tmp_path / "erase_no_qdrant.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    assert db.delete_user_completely("u1") is False
    assert db.get_user("u1") is None
    conn.close()


def test_dashboard_delete_route_warns_instead_of_full_success_when_unverified(
    monkeypatch, tmp_path
):
    """admin_web/routes/dashboard_routes.py must NOT emit ?success=... claiming
    complete erasure when remote vectors could not be verified."""
    fastapi_mod = types.ModuleType("fastapi")

    class _HTTPException(Exception):
        def __init__(self, status_code=500, detail=""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class _DummyRouter:
        def get(self, *_a, **_kw):
            return lambda fn: fn

        def post(self, *_a, **_kw):
            return lambda fn: fn

    fastapi_mod.APIRouter = lambda **_kw: _DummyRouter()
    fastapi_mod.Request = object
    fastapi_mod.Depends = lambda x: x
    fastapi_mod.HTTPException = _HTTPException
    fastapi_mod.Query = lambda default=None, **_kw: default
    monkeypatch.setitem(sys.modules, "fastapi", fastapi_mod)

    responses_mod = types.ModuleType("fastapi.responses")

    class _RedirectResponse:
        def __init__(self, url, status_code=303):
            self.url = url
            self.status_code = status_code

    responses_mod.HTMLResponse = object
    responses_mod.RedirectResponse = _RedirectResponse
    responses_mod.JSONResponse = object
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses_mod)

    templating_mod = types.ModuleType("fastapi.templating")
    templating_mod.Jinja2Templates = lambda **_kw: SimpleNamespace(TemplateResponse=lambda *a, **kw: None)
    monkeypatch.setitem(sys.modules, "fastapi.templating", templating_mod)

    auth_mod = types.ModuleType("admin_web.auth.middleware")
    auth_mod.require_master = lambda: None
    auth_mod.require_master_admin = lambda: None
    auth_mod.require_org_admin = lambda: None
    auth_mod.require_any_admin = lambda: None
    monkeypatch.setitem(sys.modules, "admin_web.auth.middleware", auth_mod)

    org_mod = types.ModuleType("admin_web.database.org_manager")
    org_mod.OrgManager = object
    monkeypatch.setitem(sys.modules, "admin_web.database.org_manager", org_mod)

    spec = importlib.util.spec_from_file_location(
        "dashboard_routes_review_test",
        REPO_ROOT / "admin_web" / "routes" / "dashboard_routes.py",
    )
    dashboard_routes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dashboard_routes)

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.delenv("QDRANT_URL", raising=False)

    conn = _make_erase_conn(tmp_path / "route_warn.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)
    dashboard_routes._db_manager = db

    resp_warn = asyncio.run(
        dashboard_routes.delete_telegram_user(
            request=object(),
            user_id="u1",
            admin={"role": "master", "email": "admin@example.invalid"},
        )
    )
    assert resp_warn.status_code == 303
    assert "success=" not in resp_warn.url
    assert "warning=" in resp_warn.url
    assert "qdrant_url_absent" in unquote(resp_warn.url)

    # Now with verified clean remote erasure -> full success message allowed.
    import mem0_memory_adapter

    store = {"relation:rel-u2-v1": 1, "u2": 0}
    adapter = _FakeVectorAdapter(store)
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(mem0_memory_adapter, "create_mem0_adapter", lambda: adapter)

    resp_ok = asyncio.run(
        dashboard_routes.delete_telegram_user(
            request=object(),
            user_id="u2",
            admin={"role": "master", "email": "admin@example.invalid"},
        )
    )
    assert resp_ok.status_code == 303
    assert "success=" in resp_ok.url
    assert "warning=" not in resp_ok.url
    conn.close()


def test_engine_long_history_sql_mode_skips_flush_and_logs_no_intimate_content(
    monkeypatch, caplog
):
    """In SQL-only mode (SEMANTIC_MEMORY_ENABLED=false), a long chat_history
    must NOT trigger memory_flush, must NOT call Anthropic, and must NOT log
    intimate conversation excerpts."""
    _ensure_stub_modules(monkeypatch)
    from core.engine import JungianEngine

    secret_excerpt = "SEGREDO_INTIMO_XYZ_987"
    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i} {secret_excerpt}"}
        for i in range(25)
    ]

    anthropic_calls = []

    class _FakeAnthropicMessages:
        def create(self, **kwargs):
            anthropic_calls.append(kwargs)
            return SimpleNamespace(content=[SimpleNamespace(text=secret_excerpt)])

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT)")
    conn.execute("INSERT INTO users (user_id, user_name) VALUES ('u1', 'Alice')")
    conn.commit()

    engine = JungianEngine.__new__(JungianEngine)
    engine.db = SimpleNamespace(conn=conn, mem0=None, agent_instance="jung_v1")
    engine.anthropic_client = SimpleNamespace(messages=_FakeAnthropicMessages())
    engine._active_consciousness_enabled_for_user = lambda _u: False
    engine._get_development_policy = lambda *_a, **_kw: {"policy": {}}
    engine._build_agent_identity_text = lambda **_kw: "id"
    engine._call_conversation_llm = lambda *_a, **_kw: "ok"
    engine._resolve_prompt_relation = lambda _u: "rel-u1-v1"

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    with caplog.at_level(logging.INFO):
        engine._generate_response("u1", "oi", "ctx", long_history)

    assert anthropic_calls == []
    assert secret_excerpt not in caplog.text
    conn.close()


def test_memory_flush_blocks_ineligible_and_redacts_logs(monkeypatch, caplog):
    """Direct memory_flush calls fail closed BEFORE contacting Anthropic when
    the Relation is revoked/pending/missing, and never log intimate fragments."""
    import memory_flush

    secret_fragment = "CONFISSAO_PRIVADA_12345"
    llm_calls = []
    file_writes = []

    class _FakeMessages:
        def create(self, **kwargs):
            llm_calls.append(kwargs)
            return SimpleNamespace(content=[SimpleNamespace(text=secret_fragment)])

    fake_client = SimpleNamespace(messages=_FakeMessages())

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **kw: file_writes.append(kw)
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)

    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i or "jung_v1", r or "rel-1")
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    for status, consent in [("active", "revoked"), ("active", "pending"), ("paused", "granted")]:
        db_ineligible = SimpleNamespace(
            agent_instance="jung_v1",
            resolve_relation_id=lambda agent_instance=None, participant_user_id=None, relation_id=None: "rel-1",
            get_agent_relation=lambda _r, s=status, c=consent: {
                "relation_id": "rel-1",
                "agent_instance": "jung_v1",
                "participant_user_id": "u1",
                "status": s,
                "consent_status": c,
            },
        )
        memory_flush._extract_and_persist(
            db=db_ineligible,
            anthropic_client=fake_client,
            user_id="u1",
            user_name="Alice",
            messages=[{"role": "user", "content": secret_fragment}],
            agent_instance="jung_v1",
            relation_id="rel-1",
        )

    assert llm_calls == []
    assert file_writes == []

    # Eligible relation calls LLM once, writes scoped session entry, and NEVER logs fragment text.
    db_ok = SimpleNamespace(
        agent_instance="jung_v1",
        resolve_relation_id=lambda agent_instance=None, participant_user_id=None, relation_id=None: "rel-1",
        get_agent_relation=lambda _r: {
            "relation_id": "rel-1",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        },
    )
    with caplog.at_level(logging.INFO, logger="memory_flush"):
        memory_flush._extract_and_persist(
            db=db_ok,
            anthropic_client=fake_client,
            user_id="u1",
            user_name="Alice",
            messages=[{"role": "user", "content": secret_fragment}],
            agent_instance="jung_v1",
            relation_id="rel-1",
        )

    assert len(llm_calls) == 1
    assert len(file_writes) == 1
    assert file_writes[0]["agent_instance"] == "jung_v1"
    assert file_writes[0]["relation_id"] == "rel-1"
    assert secret_fragment not in caplog.text
