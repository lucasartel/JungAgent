"""Vector erasure and dashboard warning tests for PR #207."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

from tests.semantic_memory_flag_review_support import (
    REPO_ROOT,
    _EraseDB,
    _FakeVectorAdapter,
    _ensure_stub_modules,
    _make_erase_conn,
    _make_full_scoped_erase_conn,
)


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
