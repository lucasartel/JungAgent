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

    _relation_registry_present = _U._relation_registry_present
    _user_relation_scope_for_erase = _U._user_relation_scope_for_erase
    _erase_inventory_tables = staticmethod(_U._erase_inventory_tables)
    _table_exists_and_columns = staticmethod(_U._table_exists_and_columns)
    _table_relation_column = staticmethod(_U._table_relation_column)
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

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users")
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

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users")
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

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users")
    assert report["sqlite_deleted"] is True
    assert report["vectors_clean"] is False
    assert report["vectors_reason"] == "legacy_vectors_remaining"
    assert report["reason"] == "legacy_vectors_remaining"
    assert store["u1"] == 3
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn.close()


def test_delete_user_reports_unknown_when_qdrant_url_absent(monkeypatch, tmp_path):
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.delenv("QDRANT_URL", raising=False)
    import user_profile_writer

    monkeypatch.setattr(user_profile_writer, "DATA_DIR", str(tmp_path / "users"), raising=False)

    conn = _make_erase_conn(tmp_path / "erase_no_qdrant.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    assert db.delete_user_completely("u1") is False
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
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

    import user_profile_writer

    monkeypatch.setattr(user_profile_writer, "DATA_DIR", str(tmp_path / "users"), raising=False)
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


def test_delete_user_preserves_other_instance_sqlite_files_and_account(
    monkeypatch, tmp_path
):
    """Deleting u1 from jung_v1 when u1 also has a Relation in jung_v2 must
    ONLY erase jung_v1's scoped data and preserve jung_v2's rows, files,
    vectors, and the shared users/org account records."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    users_root = tmp_path / "users"
    v1_file = users_root / "instances" / "jung_v1" / "relations" / "rel-u1-v1" / "users" / "u1" / "sessions" / "s1.md"
    v2_file = users_root / "instances" / "jung_v2" / "relations" / "rel-u1-v2" / "users" / "u1" / "sessions" / "s2.md"
    v1_file.parent.mkdir(parents=True)
    v2_file.parent.mkdir(parents=True)
    v1_file.write_text("segredo v1", encoding="utf-8")
    v2_file.write_text("segredo v2", encoding="utf-8")

    store = {"relation:rel-u1-v1": 2, "relation:rel-u1-v2": 4, "u1": 0}
    adapter = _FakeVectorAdapter(store)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(mem0_memory_adapter, "create_mem0_adapter", lambda: adapter)

    conn = _make_full_scoped_erase_conn(tmp_path / "two_instances.sqlite")
    conn.executescript(
        """
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u1-v2', 'jung_v2', 'u1', 'active', 'granted');
        INSERT INTO conversations (user_id, agent_instance, relation_id, user_input, ai_response)
            VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'msg v2', 'resp v2');
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
            VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'vida', 'profissao', 'cargo', 'arquiteta', 0.9, 'ctx v2');
        INSERT INTO knowledge_gaps (user_id, agent_instance, relation_id, topic, the_gap)
            VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'tema v2', 'duvida v2');
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1", users_root=users_root)
    assert report["sqlite_deleted"] is True
    assert report["sqlite_clean"] is False
    assert report["vectors_clean"] is False
    assert report["clean"] is False
    assert report["reason"] == "other_instance_relations_present"
    assert report["vectors_reason"] == "other_instance_relations_present"

    # jung_v1 scoped content is erased
    v1_fact = conn.execute(
        "SELECT fact_value, context FROM user_facts_v2 WHERE relation_id = 'rel-u1-v1'"
    ).fetchone()
    assert v1_fact["fact_value"] in (None, "")
    assert v1_fact["context"] in (None, "")
    v1_conv = conn.execute(
        "SELECT user_input, ai_response FROM conversations WHERE relation_id = 'rel-u1-v1'"
    ).fetchone()
    assert v1_conv["user_input"] in (None, "")
    assert v1_conv["ai_response"] in (None, "")
    assert not v1_file.exists()
    assert store["relation:rel-u1-v1"] == 0

    # jung_v2 scoped content, files, vectors, and shared account records remain intact
    v2_fact = conn.execute(
        "SELECT fact_value, context FROM user_facts_v2 WHERE relation_id = 'rel-u1-v2'"
    ).fetchone()
    assert v2_fact["fact_value"] == "arquiteta"
    assert v2_fact["context"] == "ctx v2"
    v2_conv = conn.execute(
        "SELECT user_input, ai_response FROM conversations WHERE relation_id = 'rel-u1-v2'"
    ).fetchone()
    assert v2_conv["user_input"] == "msg v2"
    assert v2_conv["ai_response"] == "resp v2"
    v2_gap = conn.execute(
        "SELECT topic, the_gap FROM knowledge_gaps WHERE relation_id = 'rel-u1-v2'"
    ).fetchone()
    assert v2_gap["topic"] == "tema v2"
    assert v2_gap["the_gap"] == "duvida v2"
    assert v2_file.exists()
    assert v2_file.read_text(encoding="utf-8") == "segredo v2"
    assert store["relation:rel-u1-v2"] == 4
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn.close()


def test_delete_user_blocks_success_on_remote_failure_with_two_instances(
    monkeypatch, tmp_path
):
    """Remote vector failure combined with a second instance preserves the other
    instance and never claims clean or leaks raw exception text."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    class _FailingAdapter:
        def relation_state(self, _rel_id):
            raise RuntimeError("SECRET_QDRANT_TOKEN_DO_NOT_LEAK")

        def delete_relation(self, _rel_id):
            raise AssertionError("delete_relation must not run after failed preflight")

        def namespace_state(self, _ns):
            raise RuntimeError("SECRET_QDRANT_TOKEN_DO_NOT_LEAK")

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FailingAdapter()
    )

    conn = _make_full_scoped_erase_conn(tmp_path / "two_inst_fail.sqlite")
    conn.execute(
        """
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
        VALUES ('rel-u1-v2', 'jung_v2', 'u1', 'active', 'granted')
        """
    )
    conn.execute(
        """
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
        VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'vida', 'profissao', 'cargo', 'arquiteta', 0.9, 'ctx v2')
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users")
    assert report["clean"] is False
    assert report["sqlite_clean"] is False
    assert report["vectors_clean"] is False
    assert "SECRET_QDRANT_TOKEN_DO_NOT_LEAK" not in repr(report)
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT fact_value FROM user_facts_v2 WHERE relation_id = 'rel-u1-v2'"
        ).fetchone()[0]
        == "arquiteta"
    )
    conn.close()


def test_delete_user_covers_user_facts_v2_and_files_and_blocks_legacy_data(
    monkeypatch, tmp_path
):
    """Verify full erasure covers user_facts_v2, conversations, knowledge_gaps,
    and participant files; legacy unscoped SQLite rows and legacy files are
    never deleted by inference and prevent claiming clean=True."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    # Case A: Single instance, clean erasure leaves zero content in any covered surface
    users_root_a = tmp_path / "users_a"
    rel_file = users_root_a / "instances" / "jung_v1" / "relations" / "rel-u1-v1" / "users" / "u1" / "sessions" / "s1.md"
    rel_file.parent.mkdir(parents=True)
    rel_file.write_text("diario privado", encoding="utf-8")

    store_a = {"relation:rel-u1-v1": 2, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store_a)
    )

    conn_a = _make_full_scoped_erase_conn(tmp_path / "clean.sqlite")
    db_a = _EraseDB(conn_a, agent_instance="jung_v1", mem0=None)
    rep_a = db_a.delete_user_with_report("u1", users_root=users_root_a)
    assert rep_a["clean"] is True
    assert rep_a["sqlite_clean"] is True
    assert rep_a["files_clean"] is True
    assert rep_a["vectors_clean"] is True
    assert rep_a["reason"] is None
    assert not rel_file.exists()
    assert db_a.get_user("u1") is None
    assert (
        conn_a.execute(
            "SELECT COUNT(*) FROM user_facts_v2 WHERE fact_value IS NOT NULL AND fact_value <> ''"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn_a.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_input IS NOT NULL AND user_input <> ''"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn_a.execute(
            "SELECT COUNT(*) FROM knowledge_gaps WHERE the_gap IS NOT NULL AND the_gap <> ''"
        ).fetchone()[0]
        == 0
    )
    conn_a.close()

    # Case B: Legacy unscoped user_facts_v2 row (relation_id IS NULL) blocks clean=True
    users_root_b = tmp_path / "users_b"
    store_b = {"relation:rel-u1-v1": 0, "u1": 0}
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store_b)
    )
    conn_b = _make_full_scoped_erase_conn(tmp_path / "legacy_sql.sqlite")
    conn_b.execute(
        """
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
        VALUES ('u1', NULL, NULL, 'vida', 'cidade', 'atual', 'Curitiba', 0.8, 'legado')
        """
    )
    conn_b.commit()
    db_b = _EraseDB(conn_b, agent_instance="jung_v1", mem0=None)
    rep_b = db_b.delete_user_with_report("u1", users_root=users_root_b)
    assert rep_b["clean"] is False
    assert rep_b["sqlite_clean"] is False
    assert rep_b["reason"] == "legacy_sqlite_remaining"
    assert rep_b["legacy_sqlite_remaining"] == {"user_facts_v2": 1}
    # Legacy row and users row preserved (not deleted by inference)
    assert (
        conn_b.execute(
            "SELECT fact_value FROM user_facts_v2 WHERE relation_id IS NULL"
        ).fetchone()[0]
        == "Curitiba"
    )
    assert db_b.get_user("u1") is not None
    conn_b.close()

    # Case C: Legacy file in users_root/u1/profile.md blocks clean=True and stays intact
    users_root_c = tmp_path / "users_c"
    legacy_file = users_root_c / "u1" / "profile.md"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("perfil legado", encoding="utf-8")
    store_c = {"relation:rel-u1-v1": 0, "u1": 0}
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store_c)
    )
    conn_c = _make_full_scoped_erase_conn(tmp_path / "legacy_file.sqlite")
    db_c = _EraseDB(conn_c, agent_instance="jung_v1", mem0=None)
    rep_c = db_c.delete_user_with_report("u1", users_root=users_root_c)
    assert rep_c["clean"] is False
    assert rep_c["files_clean"] is False
    assert rep_c["reason"] == "legacy_files_present"
    assert legacy_file.exists()
    assert db_c.get_user("u1") is not None
    assert (
        conn_c.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn_c.close()


def test_delete_user_preserves_account_on_remote_failure_and_allows_retry(
    monkeypatch, tmp_path
):
    """Remote vector failure must preserve global account tables (users and
    user_organization_mapping) so the deletion can be retried cleanly once the
    remote service recovers."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    class _FailingAdapter:
        def relation_state(self, _rel_id):
            raise RuntimeError("SECRET_QDRANT_RETRY_TOKEN")

        def delete_relation(self, _rel_id):
            raise AssertionError("delete_relation must not run after failed preflight")

        def namespace_state(self, _ns):
            raise RuntimeError("SECRET_QDRANT_RETRY_TOKEN")

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FailingAdapter()
    )

    users_root = tmp_path / "users_retry_remote"
    conn = _make_full_scoped_erase_conn(tmp_path / "retry_remote.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    rep_fail = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_fail["clean"] is False
    assert rep_fail["sqlite_clean"] is False
    assert rep_fail["vectors_clean"] is False
    assert "SECRET_QDRANT_RETRY_TOKEN" not in repr(rep_fail)
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )

    # Retry once remote adapter is healthy.
    store = {"relation:rel-u1-v1": 2, "u1": 0}
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )
    rep_ok = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_ok["clean"] is True
    assert rep_ok["sqlite_clean"] is True
    assert rep_ok["files_clean"] is True
    assert rep_ok["vectors_clean"] is True
    assert rep_ok["reason"] is None
    assert store["relation:rel-u1-v1"] == 0
    assert db.get_user("u1") is None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_delete_user_preserves_account_on_legacy_files_and_allows_retry(
    monkeypatch, tmp_path
):
    """Pending legacy files must preserve global account tables (users and
    user_organization_mapping) and avoid deleting the account until the legacy
    files are resolved and a retry confirms all surfaces are clean."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    users_root = tmp_path / "users_retry_legacy"
    legacy_file = users_root / "u1" / "profile.md"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("perfil legado", encoding="utf-8")

    store = {"relation:rel-u1-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    conn = _make_full_scoped_erase_conn(tmp_path / "retry_legacy.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    rep_blocked = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_blocked["clean"] is False
    assert rep_blocked["sqlite_clean"] is False
    assert rep_blocked["files_clean"] is False
    assert rep_blocked["reason"] == "legacy_files_present"
    assert legacy_file.exists()
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )

    # Remove legacy file and retry deletion.
    legacy_file.unlink()
    rep_ok = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_ok["clean"] is True
    assert rep_ok["sqlite_clean"] is True
    assert rep_ok["files_clean"] is True
    assert rep_ok["vectors_clean"] is True
    assert rep_ok["reason"] is None
    assert db.get_user("u1") is None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_delete_user_preserves_unscoped_inventory_table_without_other_instance(
    monkeypatch, tmp_path
):
    """Inventory tables lacking relation_id/origin_relation_id and agent_instance
    must never be deleted by user_id even when no other instance exists; both
    their rows and global account tables must be preserved."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    store = {"relation:rel-u1-v1": 0, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    conn = sqlite3.connect(str(tmp_path / "unscoped_table.sqlite"))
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
            user_input TEXT,
            ai_response TEXT
        );
        INSERT INTO users (user_id, user_name, platform) VALUES ('u1', 'Alice', 'telegram');
        INSERT INTO users (user_id, user_name, platform) VALUES ('u2', 'Bob', 'telegram');
        INSERT INTO user_organization_mapping (user_id, org_id, status) VALUES ('u1', 'org-1', 'active');
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u1-v1', 'jung_v1', 'u1', 'active', 'granted');
        INSERT INTO conversations (user_id, user_input, ai_response) VALUES ('u1', 'legado u1', 'resp u1');
        INSERT INTO conversations (user_id, user_input, ai_response) VALUES ('u2', 'legado u2', 'resp u2');
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users_unscoped")
    assert report["clean"] is False
    assert report["sqlite_clean"] is False
    assert report["reason"] == "legacy_sqlite_remaining"
    assert report["legacy_sqlite_remaining"] == {"conversations": 1}

    # Unscoped rows and global account records are preserved.
    assert (
        conn.execute(
            "SELECT user_input FROM conversations WHERE user_id = 'u1'"
        ).fetchone()[0]
        == "legado u1"
    )
    assert (
        conn.execute(
            "SELECT user_input FROM conversations WHERE user_id = 'u2'"
        ).fetchone()[0]
        == "legado u2"
    )
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn.close()


def test_memory_flush_same_user_two_relations_isolated(monkeypatch):
    """Two distinct Relations of the SAME user_id must not read each other's
    facts or write facts/gaps/logs into the other Relation or instance."""
    import memory_flush
    from core.db.fact_extraction import FactExtractionDatabaseMixin
    from llm_fact_extractor import ExtractedFact, KnowledgeGap

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            consent_status TEXT NOT NULL
        );
        CREATE TABLE user_facts_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            fact_category TEXT,
            fact_type TEXT,
            fact_attribute TEXT,
            fact_value TEXT,
            confidence REAL DEFAULT 1.0,
            extraction_method TEXT,
            context TEXT,
            source_conversation_id INTEGER,
            relation_id TEXT,
            agent_instance TEXT,
            version INTEGER DEFAULT 1,
            is_current INTEGER DEFAULT 1,
            replaced_by INTEGER,
            updated_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO agent_relations VALUES ('rel-v1', 'jung_v1', 'u1', 'active', 'granted');
        INSERT INTO agent_relations VALUES ('rel-v2', 'jung_v2', 'u1', 'active', 'granted');
        INSERT INTO user_facts_v2
            (user_id, fact_category, fact_type, fact_attribute, fact_value, confidence, extraction_method, context, relation_id, agent_instance, is_current)
        VALUES
            ('u1', 'TRABALHO', 'profissao', 'cargo', 'engenheiro_v1', 0.9, 'llm', 'ctx1', 'rel-v1', 'jung_v1', 1);
        """
    )
    conn.commit()

    captured = {"existing_facts": None, "gaps": [], "files": []}

    class _ScopedDB(FactExtractionDatabaseMixin):
        def __init__(self):
            self.conn = conn
            self._lock = threading.RLock()
            # Intentionally point db.agent_instance at jung_v1 while flushing jung_v2
            self.agent_instance = "jung_v1"
            self.fact_extractor = SimpleNamespace(extract_facts=self._extract)

        def _extract(self, *, user_input, user_id, existing_facts):
            captured["existing_facts"] = existing_facts
            return (
                [ExtractedFact("TRABALHO", "profissao", "cargo", "musico_v2", 0.9, "ctx2")],
                [],
                [KnowledgeGap("musica", "qual instrumento", 0.7)],
            )

        def get_agent_relation(self, relation_id: str):
            row = self.conn.execute(
                "SELECT * FROM agent_relations WHERE relation_id = ?", (relation_id,)
            ).fetchone()
            return dict(row) if row else None

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            if relation_id:
                row = self.conn.execute(
                    "SELECT relation_id FROM agent_relations WHERE relation_id = ? AND agent_instance = ? AND participant_user_id = ?",
                    (relation_id, agent_instance, participant_user_id),
                ).fetchone()
                return row[0] if row else None
            row = self.conn.execute(
                "SELECT relation_id FROM agent_relations WHERE agent_instance = ? AND participant_user_id = ?",
                (agent_instance, participant_user_id),
            ).fetchone()
            return row[0] if row else None

        def add_knowledge_gap(
            self, user_id, topic, the_gap, importance=0.5, *, relation_id=None, agent_instance=None, source_kind=None
        ):
            captured["gaps"].append(
                {
                    "user_id": user_id,
                    "topic": topic,
                    "the_gap": the_gap,
                    "relation_id": relation_id,
                    "agent_instance": agent_instance,
                    "source_kind": source_kind,
                }
            )
            return 1

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **kw: captured["files"].append(kw)
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)

    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i, r)
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    fake_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=lambda **_kw: SimpleNamespace(
                content=[SimpleNamespace(text="toca violao")]
            )
        )
    )

    memory_flush._extract_and_persist(
        db=_ScopedDB(),
        anthropic_client=fake_client,
        user_id="u1",
        user_name="Alice",
        messages=[{"role": "user", "content": "toco violao"}],
        agent_instance="jung_v2",
        relation_id="rel-v2",
    )

    # Flush for rel-v2 must NOT read rel-v1's fact!
    assert captured["existing_facts"] == []
    # Saved fact must carry rel-v2 and jung_v2, leaving rel-v1 current and untouched
    rows = conn.execute(
        "SELECT relation_id, agent_instance, fact_value, is_current FROM user_facts_v2 ORDER BY id"
    ).fetchall()
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("rel-v1", "jung_v1", "engenheiro_v1", 1),
        ("rel-v2", "jung_v2", "musico_v2", 1),
    ]
    # Knowledge gap and session log must both carry verified rel-v2 + jung_v2
    assert captured["gaps"] == [
        {
            "user_id": "u1",
            "topic": "musica",
            "the_gap": "qual instrumento",
            "relation_id": "rel-v2",
            "agent_instance": "jung_v2",
            "source_kind": "conversation",
        }
    ]
    assert len(captured["files"]) == 1
    assert captured["files"][0]["agent_instance"] == "jung_v2"
    assert captured["files"][0]["relation_id"] == "rel-v2"
    conn.close()


def test_memory_flush_blocks_unscoped_read_and_write_methods(monkeypatch):
    """If DB read/write helpers do not accept relation_id, memory_flush refuses
    unscoped fact reads, fact writes, and knowledge-gap writes."""
    import memory_flush
    from llm_fact_extractor import ExtractedFact, KnowledgeGap

    calls = {"read": 0, "save": 0, "gap": 0, "existing_facts": None}

    class _UnscopedDB:
        agent_instance = "jung_v1"

        def __init__(self):
            self.fact_extractor = SimpleNamespace(
                extract_facts=lambda user_input, user_id, existing_facts: (
                    calls.__setitem__("existing_facts", existing_facts)
                    or (
                        [ExtractedFact("TRABALHO", "profissao", "cargo", "x", 0.9, "ctx")],
                        [],
                        [KnowledgeGap("t", "g", 0.5)],
                    )
                )
            )

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            return "rel-1"

        def get_agent_relation(self, _rid):
            return {
                "relation_id": "rel-1",
                "agent_instance": "jung_v1",
                "participant_user_id": "u1",
                "status": "active",
                "consent_status": "granted",
            }

        def _get_current_facts(self, user_id):
            calls["read"] += 1
            return [{"fact_value": "LEAKED_FROM_OTHER_RELATION"}]

        def _save_fact_v2(self, user_id, category, fact_type, attribute, value):
            calls["save"] += 1

        def add_knowledge_gap(self, user_id, topic, the_gap, importance=0.5):
            calls["gap"] += 1

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **_kw: None
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)
    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i, r)
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    fake_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=lambda **_kw: SimpleNamespace(
                content=[SimpleNamespace(text="algum fato")]
            )
        )
    )

    memory_flush._extract_and_persist(
        db=_UnscopedDB(),
        anthropic_client=fake_client,
        user_id="u1",
        user_name="Alice",
        messages=[{"role": "user", "content": "oi"}],
        agent_instance="jung_v1",
        relation_id="rel-1",
    )

    assert calls["read"] == 0
    assert calls["existing_facts"] == []
    assert calls["save"] == 0
    assert calls["gap"] == 0


def test_delete_user_exception_log_omits_message_and_traceback(
    monkeypatch, tmp_path, caplog
):
    """When delete_user_with_report catches an exception, it must log only the
    exception class name without exc_info/traceback or sensitive exception text."""
    _ensure_stub_modules(monkeypatch)
    secret_msg = "SUPER_SECRET_USER_PII_TOKEN_98765"

    conn = _make_full_scoped_erase_conn(tmp_path / "delete_exc_log.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    def _boom(*_args, **_kwargs):
        raise RuntimeError(secret_msg)

    monkeypatch.setattr(db, "_erase_user_vectors", _boom)

    with caplog.at_level(logging.ERROR):
        report = db.delete_user_with_report(
            "u1", users_root=tmp_path / "users_exc_log"
        )

    assert report["clean"] is False
    assert report["sqlite_deleted"] is False
    assert report["reason"] == "sqlite_delete_failed"

    assert secret_msg not in caplog.text
    assert "Traceback" not in caplog.text

    error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert error_records, "Expected at least one ERROR log record"
    for rec in error_records:
        assert rec.exc_info is None
        assert rec.exc_text is None
    assert any("RuntimeError" in r.getMessage() for r in error_records)
    conn.close()
