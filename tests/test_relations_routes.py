"""Tests for the Relations admin cockpit boundary."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import threading
import types
from pathlib import Path

import pytest

fastapi = sys.modules.setdefault("fastapi", types.ModuleType("fastapi"))


class _Router:
    def __init__(self, *args, **kwargs):
        self.routes = []

    def get(self, *args, **kwargs):
        return lambda function: function

    def post(self, *args, **kwargs):
        return lambda function: function


class HTTPException(Exception):
    def __init__(self, status_code, detail=None):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def Depends(value=None):
    return value


def Form(default=None, *args, **kwargs):
    return default


fastapi.APIRouter = _Router
fastapi.Depends = Depends
fastapi.Form = Form
fastapi.HTTPException = HTTPException
fastapi.Request = object
fastapi.status = types.SimpleNamespace(
    HTTP_401_UNAUTHORIZED=401,
    HTTP_403_FORBIDDEN=403,
    HTTP_404_NOT_FOUND=404,
    HTTP_500_INTERNAL_SERVER_ERROR=500,
)

responses = types.ModuleType("fastapi.responses")
class _HTMLResponse:
    def __init__(self, content, headers=None):
        self.body = content
        self.headers = headers or {}


responses.HTMLResponse = _HTMLResponse
class _RedirectResponse:
    def __init__(self, url, status_code=303):
        self.url = url
        self.status_code = status_code


responses.RedirectResponse = _RedirectResponse
sys.modules["fastapi.responses"] = responses

templating = types.ModuleType("fastapi.templating")


class _Templates:
    def __init__(self, *args, **kwargs):
        pass


templating.Jinja2Templates = _Templates
sys.modules["fastapi.templating"] = templating

route_path = Path(__file__).resolve().parents[1] / "admin_web" / "routes" / "relations_routes.py"
spec = importlib.util.spec_from_file_location("relations_routes_test_module", route_path)
relations_routes = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(relations_routes)


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT, first_name TEXT, platform TEXT);
            CREATE TABLE organizations (org_id TEXT PRIMARY KEY, org_name TEXT);
            CREATE TABLE user_organization_mapping (user_id TEXT, org_id TEXT, status TEXT);
        """)
        self.conn.execute("INSERT INTO users VALUES ('user-a', 'Alice', 'Alice', 'telegram')")
        self.conn.execute("INSERT INTO users VALUES ('user-b', 'Bob', 'Bob', 'telegram')")
        self.conn.execute("INSERT INTO organizations VALUES ('org-a', 'Acme')")
        self.conn.execute("INSERT INTO user_organization_mapping VALUES ('user-a', 'org-a', 'active')")
        self.conn.commit()
        self.instances = [
            {"instance_id": "jung_v1", "display_name": "Default", "org_id": None},
            {"instance_id": "org_a_agent", "display_name": "Org A", "org_id": "org-a"},
            {"instance_id": "org_b_agent", "display_name": "Org B", "org_id": "org-b"},
        ]
        self.count_calls = []

    def list_agent_instances(self, status=None):
        return list(self.instances)

    def get_user(self, user_id):
        row = self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def count_conversations(self, user_id, relation_id=None, agent_instance=None):
        self.count_calls.append((user_id, relation_id, agent_instance))
        return 2 if relation_id else 0


def test_org_scope_isolated_for_org_admin_and_global_for_master():
    assert relations_routes._org_scope({"role": "org_admin", "org_id": "org-a"}) == "org-a"
    assert relations_routes._org_scope({"role": "master"}) is None
    db = FakeDB()
    assert relations_routes._validate_target(db, {"role": "org_admin", "org_id": "org-a"}, "user-a", "org-a") == "org-a"
    with pytest.raises(HTTPException) as exc_info:
        relations_routes._validate_target(db, {"role": "org_admin", "org_id": "org-a"}, "user-b", "org-a")
    assert exc_info.value.status_code == 403


def test_reconciliation_is_reserved_for_instance_master():
    relations_routes._require_reconciliation_admin({"role": "master"})
    with pytest.raises(HTTPException) as exc_info:
        relations_routes._require_reconciliation_admin({"role": "org_admin", "org_id": "org-a"})
    assert exc_info.value.status_code == 403


def test_instance_selection_is_scoped_to_org_admin_and_validated():
    db = FakeDB()
    admin = {"role": "org_admin", "org_id": "org-a"}
    assert [item["instance_id"] for item in relations_routes._available_instances(db, admin)] == ["jung_v1", "org_a_agent"]
    assert relations_routes._select_instance(db, admin, "org_a_agent") == "org_a_agent"
    with pytest.raises(HTTPException) as exc_info:
        relations_routes._select_instance(db, admin, "org_b_agent")
    assert exc_info.value.status_code == 404


def test_relation_access_rejects_a_different_selected_instance():
    with pytest.raises(HTTPException) as exc_info:
        relations_routes._ensure_access(
            {"role": "master"}, {"agent_instance": "jung_a"}, "jung_b"
        )
    assert exc_info.value.status_code == 404


def test_relation_access_normalizes_blank_instance_to_default():
    relations_routes._ensure_access(
        {"role": "master"}, {"agent_instance": relations_routes.AGENT_INSTANCE}, "   ",
        FakeDB(),
    )


def test_legacy_registry_fallback_uses_configured_instance():
    class LegacyDB:
        pass

    assert relations_routes._select_instance(LegacyDB(), {"role": "master"}, None) == relations_routes.AGENT_INSTANCE


def test_relation_rows_expose_metadata_but_not_conversation_content():
    db = FakeDB()
    rows = relations_routes._relation_rows(db, [{
        "relation_id": "rel-a", "agent_instance": "jung_v1", "org_id": "org-a",
        "participant_user_id": "user-a", "relation_type": "participant",
        "role": "employee", "status": "active", "consent_status": "granted",
        "scope": {"memory": "private"}, "last_interaction_at": "2026-08-21T10:00:00",
    }])
    assert rows[0]["participant_name"] == "Alice"
    assert rows[0]["conversation_count"] == 2
    assert db.count_calls == [("user-a", "rel-a", "jung_v1")]
    assert rows[0]["availability_status"] == "not_configured"
    assert rows[0]["availability_disposition"] == "not_configured"
    assert "user_input" not in rows[0]
    assert "ai_response" not in rows[0]


def test_relations_template_contains_empty_state_and_scope_contract():
    template_path = Path(__file__).resolve().parents[1] / "admin_web" / "templates" / "relations.html"
    template_text = template_path.read_text(encoding="utf-8")
    assert "No relations registered" in template_text
    assert "No conversation text is loaded here." in template_text
    assert "Availability" in template_text
    assert "Reserve" in template_text
    assert 'name="org_id"' in template_text
    assert 'name="memory_scope"' in template_text
    assert 'name="agent_instance"' in template_text
    assert 'name="participant_kind"' in template_text
    assert "AI agent" in template_text


def test_reconciliation_template_has_review_only_controls():
    template = (Path(__file__).resolve().parents[1] / "admin_web" / "templates" / "reconciliation.html").read_text(encoding="utf-8")
    assert "Acknowledge" in template and "Hold" in template
    assert "never retries, resets, sends, or changes pressure" in template


def test_transport_credential_admin_issue_is_one_time_and_revocation_is_scoped(monkeypatch):
    import asyncio
    import engines.transport_identity as transport_identity
    import core.db.transport_credentials as transport_credentials

    db = FakeDB()
    relation = {
        "relation_id": "relation-a", "agent_instance": relations_routes.AGENT_INSTANCE,
        "participant_user_id": "user-a", "org_id": "org-a",
    }
    db.get_agent_relation = lambda relation_id: relation if relation_id == "relation-a" else None
    relations_routes.init_relations_routes(db)
    secret = "one-time-secret"
    monkeypatch.setattr(transport_identity, "issue_transport_credential", lambda *_a, **_kw: {
        "credential_id": "tc-a", "secret": secret,
    })
    response = asyncio.run(relations_routes.issue_relation_transport_credential(
        "relation-a", {"role": "org_admin", "org_id": "org-a", "admin_id": "admin-a"}, None,
    ))
    assert secret in response.body
    assert "no-store" in response.headers["Cache-Control"]
    assert "secret" not in response.headers

    monkeypatch.setattr(transport_credentials, "credential_by_id", lambda *_a: {
        "credential_id": "tc-a", "agent_instance": relations_routes.AGENT_INSTANCE,
        "relation_id": "relation-a", "participant_user_id": "user-a",
    })
    revoked = []
    monkeypatch.setattr(transport_identity, "revoke_transport_credential", lambda _db, cid: revoked.append(cid) or True)
    asyncio.run(relations_routes.revoke_relation_transport_credential(
        "relation-a", "tc-a", {"role": "org_admin", "org_id": "org-a"},
    ))
    assert revoked == ["tc-a"]
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(relations_routes.issue_relation_transport_credential(
            "relation-a", {"role": "org_admin", "org_id": "org-b"}, None,
        ))
    assert exc_info.value.status_code == 403


def test_multi_instance_routes_keep_instance_scope_and_ai_participant_kind(monkeypatch):
    import asyncio

    db = FakeDB()
    listed = []
    db.list_agent_relations = lambda **kw: listed.append(kw) or []
    db.get_agent_relation = lambda relation_id: {
        "relation_id": relation_id, "agent_instance": "org_a_agent",
        "participant_user_id": "user-a", "participant_kind": "ai_agent",
        "relation_type": "participant", "status": "active", "consent_status": "granted",
        "org_id": "org-a",
    }
    writes = []
    db.register_agent_relation = lambda **kw: writes.append(kw) or {"relation_id": "rel-a"}
    relations_routes.init_relations_routes(db)
    rendered = []
    monkeypatch.setattr(relations_routes.templates, "TemplateResponse",
                        lambda template, context: rendered.append((template, context)) or context,
                        raising=False)

    class Request:
        query_params = {"agent_instance": "org_a_agent"}

    asyncio.run(relations_routes.relations_dashboard(Request(), {"role": "master"}))
    assert listed[-1]["agent_instance"] == "org_a_agent"
    assert rendered[-1][1]["agent_instance"] == "org_a_agent"

    import engines.reconciliation_review as reconciliation_review
    seen = []

    class Review:
        def __init__(self, _db, instance):
            seen.append(instance)

        def candidates(self):
            return []

    monkeypatch.setattr(reconciliation_review, "ReconciliationReview", Review)
    asyncio.run(relations_routes.reconciliation_dashboard(Request(), {"role": "master"}))
    assert seen == ["org_a_agent"]

    saved = asyncio.run(relations_routes.create_or_update_relation(
        Request(), {"role": "master"}, "user-a", "org-a", "participant", None,
        "granted", "private", "ai_agent", "org_a_agent",
    ))
    assert writes[-1]["participant_kind"] == "ai_agent"
    assert writes[-1]["agent_instance"] == "org_a_agent"
    assert "?agent_instance=org_a_agent" in saved.url

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(relations_routes.create_or_update_relation(
            Request(), {"role": "master"}, "user-a", "org-a", "participant", None,
            "granted", "private", "ai_agent", "org_b_agent",
        ))
    assert exc_info.value.status_code == 403

    state_response = asyncio.run(relations_routes.update_relation_state(
        "rel-a", {"role": "master"}, "active", "granted", "org_a_agent",
    ))
    assert writes[-1]["participant_kind"] == "ai_agent"
    assert "?agent_instance=org_a_agent" in state_response.url


def test_transport_credential_issue_and_revoke_keep_instance_scope(monkeypatch):
    import asyncio
    import engines.transport_identity as transport_identity
    import core.db.transport_credentials as transport_credentials

    db = FakeDB()
    relation = {
        "relation_id": "rel-a", "agent_instance": "org_a_agent",
        "participant_user_id": "user-a", "org_id": "org-a",
    }
    db.get_agent_relation = lambda relation_id: relation if relation_id == "rel-a" else None
    relations_routes.init_relations_routes(db)
    monkeypatch.setattr(transport_identity, "issue_transport_credential", lambda *_a, **_kw: {
        "credential_id": "cred-a", "secret": "secret-a",
    })
    response = asyncio.run(relations_routes.issue_relation_transport_credential(
        "rel-a", {"role": "master"}, None, "org_a_agent",
    ))
    assert "/admin/relations?agent_instance=org_a_agent" in response.body
    assert response.headers["Cache-Control"] == "no-store"

    monkeypatch.setattr(transport_credentials, "credential_by_id", lambda *_a: {
        "agent_instance": "org_a_agent", "relation_id": "rel-a", "participant_user_id": "user-a",
    })
    revoked = []
    monkeypatch.setattr(transport_identity, "revoke_transport_credential",
                        lambda _db, credential_id: revoked.append(credential_id))
    response = asyncio.run(relations_routes.revoke_relation_transport_credential(
        "rel-a", "cred-a", {"role": "master"}, "org_a_agent",
    ))
    assert revoked == ["cred-a"]
    assert "?agent_instance=org_a_agent" in response.url

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(relations_routes.issue_relation_transport_credential(
            "rel-a", {"role": "master"}, None, "jung_v1",
        ))
    assert exc_info.value.status_code == 404
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(relations_routes.revoke_relation_transport_credential(
            "rel-a", "cred-a", {"role": "master"}, "jung_v1",
        ))
    assert exc_info.value.status_code == 404


def test_non_default_instance_dashboard_and_lifecycle_with_default_db_instance(tmp_path, monkeypatch):
    import asyncio

    if "openai" in sys.modules:
        if not hasattr(sys.modules["openai"], "OpenAI"):
            monkeypatch.setattr(sys.modules["openai"], "OpenAI", object, raising=False)
    else:
        oai = types.ModuleType("openai")
        oai.OpenAI = object
        monkeypatch.setitem(sys.modules, "openai", oai)

    from core.database import HybridDatabaseManager

    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "relations_non_default.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.RLock()
    db.mem0 = None
    db.agent_instance = "jung_v1"
    db._init_sqlite_schema()
    db.register_agent_instance(
        instance_id="jung_v1",
        display_name="Jung Default",
        host_kind="native",
    )
    db.register_agent_instance(
        instance_id="jung_openbot",
        display_name="Jung OpenBot",
        host_kind="openbot",
    )
    db.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS organizations (org_id TEXT PRIMARY KEY, org_name TEXT);
        CREATE TABLE IF NOT EXISTS user_organization_mapping (user_id TEXT, org_id TEXT, status TEXT);
        """
    )
    db.conn.execute(
        "INSERT INTO users (user_id, user_name, first_name, platform) "
        "VALUES ('user-openbot', 'OpenBot User', 'OpenBot', 'telegram')"
    )
    db.conn.commit()
    monkeypatch.setattr(relations_routes, "_db_manager", db)

    class _Request:
        def __init__(self, params):
            self.query_params = params

    monkeypatch.setattr(
        relations_routes.templates,
        "TemplateResponse",
        lambda template, context: types.SimpleNamespace(
            status_code=200, template=template, context=context
        ),
        raising=False,
    )

    master = {"role": "master", "admin_id": "master-1"}
    saved_default = asyncio.run(relations_routes.create_or_update_relation(
        _Request({}), master, "user-openbot", None, "participant", None,
        "granted", "private", "human", "jung_v1",
    ))
    saved_openbot = asyncio.run(relations_routes.create_or_update_relation(
        _Request({}), master, "user-openbot", None, "participant", None,
        "granted", "private", "human", "jung_openbot",
    ))
    assert saved_default.status_code == 303
    assert saved_openbot.status_code == 303
    assert "?agent_instance=jung_openbot" in saved_openbot.url

    default_rel = db.get_agent_relation_for_participant(
        agent_instance="jung_v1", participant_user_id="user-openbot"
    )
    openbot_rel = db.get_agent_relation_for_participant(
        agent_instance="jung_openbot", participant_user_id="user-openbot"
    )
    assert default_rel is not None and openbot_rel is not None

    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("user-openbot", "OpenBot User", "u0", "a0", default_rel["relation_id"], "jung_v1"),
    )
    for idx in range(3):
        db.conn.execute(
            "INSERT INTO conversations (user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("user-openbot", "OpenBot User", f"u{idx}", f"a{idx}", openbot_rel["relation_id"], "jung_openbot"),
        )
    db.conn.commit()

    # Negative: un-scoped count_conversations against default db.agent_instance fails closed.
    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        db.count_conversations("user-openbot", relation_id=openbot_rel["relation_id"])

    # Positive: GET /admin/relations?agent_instance=jung_openbot returns 200 with exact count.
    dashboard = asyncio.run(
        relations_routes.relations_dashboard(_Request({"agent_instance": "jung_openbot"}), master)
    )
    assert dashboard.status_code == 200
    assert dashboard.template == "relations.html"
    assert dashboard.context["agent_instance"] == "jung_openbot"
    assert len(dashboard.context["relations"]) == 1
    assert dashboard.context["relations"][0]["relation_id"] == openbot_rel["relation_id"]
    assert dashboard.context["relations"][0]["conversation_count"] == 3

    state_resp = asyncio.run(relations_routes.update_relation_state(
        openbot_rel["relation_id"], master, "active", "granted", "jung_openbot",
    ))
    assert state_resp.status_code == 303
    assert "?agent_instance=jung_openbot" in state_resp.url

    optin_resp = asyncio.run(relations_routes.update_global_interiority(
        openbot_rel["relation_id"], master, "true", "jung_openbot",
    ))
    assert optin_resp.status_code == 303
    assert "?agent_instance=jung_openbot" in optin_resp.url

    issued_resp = asyncio.run(relations_routes.issue_relation_transport_credential(
        openbot_rel["relation_id"], master, None, "jung_openbot",
    ))
    assert "/admin/relations?agent_instance=jung_openbot" in issued_resp.body
    credential_id = db.conn.execute(
        "SELECT credential_id FROM transport_credentials WHERE relation_id = ?",
        (openbot_rel["relation_id"],),
    ).fetchone()[0]
    revoked_resp = asyncio.run(relations_routes.revoke_relation_transport_credential(
        openbot_rel["relation_id"], credential_id, master, "jung_openbot",
    ))
    assert revoked_resp.status_code == 303
    assert "?agent_instance=jung_openbot" in revoked_resp.url

    dashboard_after = asyncio.run(
        relations_routes.relations_dashboard(_Request({"agent_instance": "jung_openbot"}), master)
    )
    assert dashboard_after.status_code == 200
    assert dashboard_after.context["relations"][0]["conversation_count"] == 3
    assert dashboard_after.context["relations"][0]["global_interiority"] is True

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            relations_routes.relations_dashboard(_Request({"agent_instance": "jung_missing"}), master)
        )
    assert exc_info.value.status_code == 404
