"""Registry and master-cockpit coverage for agent_instance records."""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import types
import pytest
import importlib.util
from pathlib import Path
from types import SimpleNamespace

from tests.m2_transport_identity_support import _db, _register, _issued
from core.db.agent_instances import INSTANCE_STATUSES
from engines.transport_identity import revoke_transport_credential

def _install_route_test_stubs(monkeypatch):
    """Install private FastAPI stubs for the route test, then restore sys.modules."""
    fastapi = types.ModuleType("fastapi")

    class StubHTTPException(Exception):
        def __init__(self, status_code=500, detail=None, headers=None):
            self.status_code = status_code
            self.detail = detail
            self.headers = headers or {}
            super().__init__(detail)

    class StubRouter:
        def __init__(self, *args, **kwargs):
            self.routes = []
        def get(self, *args, **kwargs):
            return lambda function: function
        def post(self, *args, **kwargs):
            return lambda function: function

    fastapi.Request = object
    fastapi.HTTPException = StubHTTPException
    fastapi.status = types.SimpleNamespace(
        HTTP_401_UNAUTHORIZED=401, HTTP_403_FORBIDDEN=403,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
    )
    fastapi.Depends = lambda value=None: value
    fastapi.Form = lambda default=None, *args, **kwargs: default
    fastapi.APIRouter = StubRouter

    responses = types.ModuleType("fastapi.responses")

    class StubRedirectResponse:
        def __init__(self, url, status_code=303):
            self.url = url
            self.status_code = status_code

    responses.RedirectResponse = StubRedirectResponse
    responses.HTMLResponse = object
    templating = types.ModuleType("fastapi.templating")

    class StubTemplates:
        def __init__(self, *args, **kwargs):
            pass

    templating.Jinja2Templates = StubTemplates
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses)
    monkeypatch.setitem(sys.modules, "fastapi.templating", templating)
    return fastapi


def test_agent_instance_schema_seed_is_idempotent_and_preserves_manual_edits(tmp_path, monkeypatch):
    import instance_config

    db = _db(tmp_path)
    default_id = instance_config.AGENT_INSTANCE
    default = db.get_agent_instance(default_id)
    assert default["display_name"] == instance_config.INSTANCE_NAME
    assert default["host_kind"] == "native"
    assert default["status"] == "active"
    assert default["is_default"] == 1

    db.conn.execute(
        "UPDATE agent_instances SET display_name='Manual name' WHERE instance_id=?",
        (default_id,),
    )
    db.conn.commit()
    before = db.conn.execute("SELECT COUNT(*) FROM agent_instances").fetchone()[0]
    db._init_agent_instances_schema()
    after = db.conn.execute("SELECT COUNT(*) FROM agent_instances").fetchone()[0]
    assert after == before
    assert db.get_agent_instance(default_id)["display_name"] == "Manual name"
    assert db.conn.execute(
        "SELECT COUNT(*) FROM agent_instances WHERE is_default=1"
    ).fetchone()[0] == 1
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "INSTANCE_NAME", "JungAgent")
    db._init_agent_instances_schema()
    fallback = db.get_agent_instance("jung_v1")
    assert fallback["display_name"] == "JungAgent"
    assert fallback["host_kind"] == "native" and fallback["is_default"] == 1
    assert db.get_agent_instance(default_id)["display_name"] == "Manual name"
    with sqlite3.connect(str(tmp_path / "transport.db")) as observer:
        persisted = observer.execute(
            "SELECT display_name, is_default FROM agent_instances WHERE instance_id=?",
            ("jung_v1",),
        ).fetchone()
    assert persisted == ("JungAgent", 1)


def test_agent_instance_registration_validation_and_status_lifecycle(tmp_path):
    db = _db(tmp_path)
    original = db.register_agent_instance(
        instance_id="gerente_openbot", display_name="Gerente", host_kind="openbot",
        metadata={"purpose": "test"},
    )
    replay = db.register_agent_instance(
        instance_id="gerente_openbot", display_name="Changed", host_kind="codex",
    )
    assert replay["display_name"] == original["display_name"]
    assert replay["host_kind"] == "openbot"
    assert db.get_agent_instance("gerente_openbot")["instance_id"] == "gerente_openbot"
    assert "gerente_openbot" in [row["instance_id"] for row in db.list_agent_instances()]

    for invalid_id in ("x", "Upper", "two words", "has.dot"):
        with pytest.raises(ValueError, match="agent_instance_id_invalid"):
            db.register_agent_instance(instance_id=invalid_id, display_name="Bad")
    with pytest.raises(ValueError, match="agent_instance_status_invalid"):
        db.update_agent_instance_status("gerente_openbot", "deleted")
    from instance_config import AGENT_INSTANCE
    with pytest.raises(ValueError, match="agent_instance_default_cannot_be_archived"):
        db.update_agent_instance_status(AGENT_INSTANCE, "archived")

    assert db.update_agent_instance_status("gerente_openbot", "paused")["status"] == "paused"
    assert db.list_agent_instances(status="paused")[0]["instance_id"] == "gerente_openbot"
    assert set(INSTANCE_STATUSES) == {"active", "paused", "archived"}
    assert db.get_agent_instance("gerente_openbot")["proactivity_enabled"] == 0
    assert db.update_agent_instance_proactivity("gerente_openbot", True)["proactivity_enabled"] == 1
    assert db.update_agent_instance_proactivity("gerente_openbot", False)["proactivity_enabled"] == 0
    db.conn.execute("ALTER TABLE agent_instances DROP COLUMN proactivity_enabled")
    db.conn.commit()
    db._init_agent_instances_schema()
    assert db.get_agent_instance("gerente_openbot")["proactivity_enabled"] == 0


def test_core_context_and_engines_accept_explicit_instance_without_db_global(tmp_path):
    db = _db(tmp_path)
    from agent_identity_context_builder import AgentIdentityContextBuilder
    from consciousness_loop import ConsciousnessLoopManager
    from jung_memory_consolidation import MemoryConsolidator
    from jung_rumination import RuminationEngine

    instance = "isolated-agent-b"
    assert AgentIdentityContextBuilder(db, agent_instance=instance).agent_instance == instance
    assert RuminationEngine(db, agent_instance=instance)._agent_instance() == instance
    assert MemoryConsolidator(db, agent_instance=instance).agent_instance == instance
    assert ConsciousnessLoopManager(db, agent_instance=instance).agent_instance == instance


def test_explicit_instance_is_propagated_to_loop_child_engines():
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from identity_rumination_bridge import IdentityRuminationBridge
    from will_engine import WillEngine
    from will_pressure import WillPressureEngine

    class DB:
        agent_instance = "instance-a"

    db = DB()
    assert AgentMetaConsciousnessEngine(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert IdentityRuminationBridge(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert WillEngine(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert WillPressureEngine(db, threshold=50, agent_instance="instance-b").agent_instance == "instance-b"


def test_blank_instance_falls_back_to_database_instance():
    from agent_identity_context_builder import AgentIdentityContextBuilder

    class DB:
        agent_instance = "instance-a"

    assert AgentIdentityContextBuilder(DB(), agent_instance="   ").agent_instance == "instance-a"


def test_agent_profile_rebuild_is_scoped_to_instance(tmp_path, monkeypatch):
    import sqlite3
    import user_profile_writer

    monkeypatch.setattr(user_profile_writer, "AGENT_DIR", str(tmp_path))
    class DB:
        agent_instance = "instance-a"
        conn = sqlite3.connect(":memory:")

    db = DB()
    db.conn.execute("CREATE TABLE agent_identity_core (agent_instance TEXT, is_current INTEGER, attribute_type TEXT, content TEXT, certainty REAL)")
    db.conn.executemany(
        "INSERT INTO agent_identity_core VALUES (?, 1, 'belief', ?, 0.9)",
        [("instance-a", "private-a"), ("instance-b", "private-b")],
    )
    db.conn.commit()
    user_profile_writer.rebuild_agent_profile_md(db, agent_instance="instance-b")
    profile = (tmp_path / "instances" / "instance-b" / "self_profile.md").read_text()
    assert "private-b" in profile
    assert "private-a" not in profile


def test_instances_navigation_does_not_activate_legacy_link():
    template = Path(__file__).resolve().parents[1] / "admin_web" / "templates" / "base_v2.html"
    source = template.read_text(encoding="utf-8")
    assert "path.startswith('/admin/instance/')" in source
    assert "path.startswith('/admin/instance') %}" not in source


def test_agent_instance_aggregates_only_scoped_relation_and_live_credential_counts(tmp_path):
    db = _db(tmp_path)
    instance_id = "count-test-agent"
    db.register_agent_instance(instance_id=instance_id, display_name="Count test")
    relation = _register(db, "person-a", instance=instance_id)
    _register(db, "person-b", instance=instance_id)
    _register(db, "person-c", instance="other-count-agent")
    active = _issued(db, "person-a", relation, instance=instance_id)
    expired = _issued(db, "person-a", relation, instance=instance_id)
    db.conn.execute(
        "UPDATE transport_credentials SET expires_at='2000-01-01T00:00:00+00:00' "
        "WHERE credential_id=?", (expired["credential_id"],)
    )
    db.conn.commit()
    revoked_relation = _register(db, "person-d", instance=instance_id)
    revoked = _issued(db, "person-d", revoked_relation, instance=instance_id)
    assert revoke_transport_credential(db, revoked["credential_id"])

    item = next(row for row in db.list_agent_instances() if row["instance_id"] == instance_id)
    assert item["relation_count"] == 3
    assert item["active_transport_credentials"] == 1
    assert active["secret"] not in repr(item)
    assert "secret_hash" not in item
    assert "metadata_json" not in item


def test_agent_instances_admin_routes_require_master_and_support_create_status(tmp_path, monkeypatch):
    fastapi = _install_route_test_stubs(monkeypatch)

    middleware_name = "admin_web.auth.middleware"
    import importlib
    middleware_path = Path(__file__).resolve().parents[1] / "admin_web" / "auth" / "middleware.py"
    middleware_spec = importlib.util.spec_from_file_location(middleware_name, middleware_path)
    middleware = importlib.util.module_from_spec(middleware_spec)
    monkeypatch.setitem(sys.modules, middleware_name, middleware)
    auth_package = importlib.import_module("admin_web.auth")
    monkeypatch.setattr(auth_package, "middleware", middleware, raising=False)
    middleware_spec.loader.exec_module(middleware)

    route_path = Path(__file__).resolve().parents[1] / "admin_web" / "routes" / "agent_instances_routes.py"
    spec = importlib.util.spec_from_file_location("agent_instances_routes_test_module", route_path)
    agent_instances_routes = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(agent_instances_routes)

    db = _db(tmp_path)
    agent_instances_routes.init_agent_instances_routes(db)

    class Sessions:
        def validate(self, session_id):
            return {
                "master-session": {"role": "master", "email": "master@example.test"},
                "org-session": {"role": "org_admin", "email": "org@example.test"},
            }.get(session_id)

    monkeypatch.setattr(middleware, "session_manager", Sessions())

    RouteTestHTTPException = fastapi.HTTPException
    assert middleware.HTTPException is RouteTestHTTPException
    assert agent_instances_routes.list_agent_instances.__defaults__[0] is middleware.require_master
    assert agent_instances_routes.create_agent_instance.__defaults__[-1] is middleware.require_master
    assert agent_instances_routes.update_agent_instance_status.__defaults__[-1] is middleware.require_master
    assert agent_instances_routes.update_agent_instance_proactivity.__defaults__[-1] is middleware.require_master
    with pytest.raises(RouteTestHTTPException) as denied:
        middleware.require_master({"role": "org_admin", "email": "org@example.test"})
    assert denied.value.status_code == 403

    with pytest.raises(RouteTestHTTPException) as unauthenticated:
        asyncio.run(middleware.get_current_admin(SimpleNamespace(cookies={}, state=SimpleNamespace())))
    assert unauthenticated.value.status_code == 401

    agent_instances_routes.init_agent_instances_routes(db)
    monkeypatch.setattr(
        agent_instances_routes.templates, "TemplateResponse",
        lambda _template, context: context, raising=False,
    )
    page = asyncio.run(agent_instances_routes.list_agent_instances(
        request=SimpleNamespace(query_params={}), admin={"role": "master"},
    ))
    assert page["instances"]
    assert all("metadata_json" not in item and "description" not in item
               for item in page["instances"])
    created = asyncio.run(agent_instances_routes.create_agent_instance(
        instance_id="coder_openbot", display_name="Coder", host_kind="openbot",
        org_id="", description="", admin={"role": "master"},
    ))
    assert created.status_code == 303
    assert db.get_agent_instance("coder_openbot")["host_kind"] == "openbot"
    paused = asyncio.run(agent_instances_routes.update_agent_instance_status(
        instance_id="coder_openbot", status="paused", admin={"role": "master"},
    ))
    assert paused.status_code == 303
    assert db.get_agent_instance("coder_openbot")["status"] == "paused"
    toggled = asyncio.run(agent_instances_routes.update_agent_instance_proactivity(
        instance_id="coder_openbot", enabled="true", admin={"role": "master"},
    ))
    assert toggled.status_code == 303
    assert db.get_agent_instance("coder_openbot")["proactivity_enabled"] == 1
    with pytest.raises(RouteTestHTTPException) as denied_update:
        middleware.require_master({"role": "org_admin", "email": "org@example.test"})
        asyncio.run(agent_instances_routes.update_agent_instance_status(
            instance_id="coder_openbot", status="archived", admin={"role": "master"},
        ))
    assert denied_update.value.status_code == 403
