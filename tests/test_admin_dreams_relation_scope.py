"""Offline security tests for admin /admin/dreams verified Relation and user scoping."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

_fastapi = sys.modules.setdefault("fastapi", types.ModuleType("fastapi"))


class _StubHTTPException(Exception):
    def __init__(self, status_code: int = 500, detail=None):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


if not hasattr(_fastapi, "HTTPException"):
    _fastapi.HTTPException = _StubHTTPException
if not hasattr(_fastapi, "Request"):
    _fastapi.Request = object
if not hasattr(_fastapi, "Depends"):
    _fastapi.Depends = lambda value=None: value
if not hasattr(_fastapi, "APIRouter"):
    _fastapi.APIRouter = type("Router", (), {
        "__init__": lambda self, *args, **kwargs: None,
        "get": lambda self, *args, **kwargs: (lambda fn: fn),
        "post": lambda self, *args, **kwargs: (lambda fn: fn),
        "patch": lambda self, *args, **kwargs: (lambda fn: fn),
        "delete": lambda self, *args, **kwargs: (lambda fn: fn),
    })
if not hasattr(_fastapi, "status"):
    _fastapi.status = SimpleNamespace(
        HTTP_401_UNAUTHORIZED=401,
        HTTP_403_FORBIDDEN=403,
        HTTP_404_NOT_FOUND=404,
        HTTP_302_FOUND=302,
        HTTP_303_SEE_OTHER=303,
    )
HTTPException = _fastapi.HTTPException

_responses = sys.modules.setdefault("fastapi.responses", types.ModuleType("fastapi.responses"))


class _StubJSONResponse:
    def __init__(self, content, status_code: int = 200):
        self.content = content
        self.status_code = status_code
        self.body = json.dumps(content, ensure_ascii=False).encode("utf-8")


if not hasattr(_responses, "JSONResponse"):
    _responses.JSONResponse = _StubJSONResponse
if not hasattr(_responses, "HTMLResponse"):
    _responses.HTMLResponse = object

_templating = sys.modules.setdefault("fastapi.templating", types.ModuleType("fastapi.templating"))
if not hasattr(_templating, "Jinja2Templates"):
    _templating.Jinja2Templates = lambda *args, **kwargs: SimpleNamespace(
        TemplateResponse=lambda name, context, **kw: {"template": name, **context}
    )

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_module(name: str, rel_path: str):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_routes_pkg = types.ModuleType("admin_web.routes")
_routes_pkg.__path__ = [str(ROOT / "admin_web" / "routes")]
sys.modules.setdefault("admin_web.routes", _routes_pkg)

import admin_web.instance_selector as instance_selector
import instance_config
research_lab_context = _load_module("admin_web.routes.research_lab_context", "admin_web/routes/research_lab_context.py")
_load_module("admin_web.routes.research_lab_memory", "admin_web/routes/research_lab_memory.py")
research_lab_dashboards = _load_module("admin_web.routes.research_lab_dashboards", "admin_web/routes/research_lab_dashboards.py")
from core.db.relations import RelationsDatabaseMixin
from instance_config import ADMIN_USER_ID


class _FakeRequest:
    def __init__(self, path: str, params: dict[str, str] | None = None):
        self.url = SimpleNamespace(path=path)
        self.query_params = dict(params or {})


class _CaptureTemplates:
    def TemplateResponse(self, name, context, **kwargs):
        return {"template": name, **context}


class _TestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, *, include_user_id: bool = True):
        self.conn = conn
        self._init_relations_schema()
        self.conn.execute(
            """
            CREATE TABLE agent_instances (
                instance_id TEXT PRIMARY KEY,
                display_name TEXT,
                org_id TEXT,
                status TEXT DEFAULT 'active',
                is_default INTEGER DEFAULT 0
            )
            """
        )
        user_id_col = "user_id TEXT NOT NULL," if include_user_id else ""
        self.conn.execute(
            f"""
            CREATE TABLE agent_dreams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                {user_id_col}
                agent_instance TEXT,
                origin_relation_id TEXT,
                dream_content TEXT,
                symbolic_theme TEXT,
                regulatory_function TEXT,
                compensated_attitude TEXT,
                dream_mood TEXT,
                extracted_insight TEXT,
                status TEXT,
                image_url TEXT,
                image_prompt TEXT,
                image_provider TEXT,
                image_model TEXT,
                image_status TEXT,
                created_at TEXT,
                delivered_at TEXT
            )
            """
        )
        self.conn.executemany(
            "INSERT INTO agent_instances (instance_id, display_name, status, is_default) VALUES (?, ?, 'active', ?)",
            [
                ("jung_v1", "Jung V1", 1),
                ("jung_openbot", "Jung V2", 0),
                ("jung_norel", "Jung Sem Relacao", 0),
                ("jung_revoked", "Jung Revogado", 0),
            ],
        )
        self.conn.commit()


def _seed_relation(db: _TestDB, relation_id: str, instance: str, user_id: str, *, status="active", consent="granted"):
    db.conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, role, status, consent_status,
            scope_json, metadata_json, created_at, updated_at
        ) VALUES (?, ?, ?, 'admin', ?, ?, '{}', '{}', '2026-12-01T00:00:00', '2026-12-01T00:00:00')
        """,
        (relation_id, instance, user_id, status, consent),
    )
    db.conn.commit()


def _setup(monkeypatch, *, include_user_id: bool = True):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db = _TestDB(conn, include_user_id=include_user_id)
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_selector, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(research_lab_context, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_dashboards, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_dashboards, "templates", _CaptureTemplates())
    return db


def test_dreams_dashboard_scopes_admin_relation_user_and_instance(monkeypatch):
    db = _setup(monkeypatch)
    try:
        _seed_relation(db, "rel-admin-v1", "jung_v1", ADMIN_USER_ID)
        _seed_relation(db, "rel-other-v1", "jung_v1", "other-user")
        _seed_relation(db, "rel-admin-v2", "jung_openbot", ADMIN_USER_ID)

        db.conn.executemany(
            """
            INSERT INTO agent_dreams (
                user_id, agent_instance, origin_relation_id, dream_content,
                symbolic_theme, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'delivered', ?)
            """,
            [
                (ADMIN_USER_ID, "jung_v1", None, "V1_ADMIN_NULL", "t-null", "2026-09-30 10:00:00"),
                (ADMIN_USER_ID, "jung_v1", "rel-admin-v1", "V1_ADMIN_REL", "t-rel", "2026-12-23 00:03:00"),
                ("other-user", "jung_v1", None, "V1_OTHER_NULL_SECRET", "t-other-null", "2026-12-23 01:00:00"),
                ("other-user", "jung_v1", "rel-other-v1", "V1_OTHER_REL_SECRET", "t-other-rel", "2026-12-23 02:00:00"),
                ("other-user", "jung_v1", "rel-admin-v1", "V1_OTHER_SPOOFED_SECRET", "t-other-spoof", "2026-12-23 03:00:00"),
                (ADMIN_USER_ID, "jung_openbot", "rel-admin-v2", "V2_ADMIN_REL", "t-v2-rel", "2026-12-23 04:00:00"),
                (ADMIN_USER_ID, "jung_openbot", None, "V2_ADMIN_NULL", "t-v2-null", "2026-12-22 04:00:00"),
                (ADMIN_USER_ID, "jung_norel", None, "NOREL_ADMIN_NULL", "t-nr-admin", "2026-12-20 10:00:00"),
                ("other-user", "jung_norel", None, "NOREL_OTHER_NULL_SECRET", "t-nr-other", "2026-12-21 10:00:00"),
                (ADMIN_USER_ID, "jung_norel", "rel-other-nr", "NOREL_ADMIN_OTHER_REL", "t-nr-rel", "2026-12-22 10:00:00"),
            ],
        )
        db.conn.commit()
        master = {"role": "master"}

        # v1 ignores forged relation_id / origin_relation_id query params.
        v1 = asyncio.run(
            research_lab_dashboards.dreams_dashboard(
                _FakeRequest(
                    "/admin/dreams",
                    {
                        "agent_instance": "jung_v1",
                        "relation_id": "rel-other-v1",
                        "origin_relation_id": "rel-other-v1",
                    },
                ),
                admin=master,
            )
        )
        assert [(d["dream_content"], d["scope_label"]) for d in v1["dreams"]] == [
            ("V1_ADMIN_REL", "relação do admin"),
            ("V1_ADMIN_NULL", "sem relação"),
        ]
        assert v1["admin_relation_resolved"] is True
        assert v1["dream_scope_counts"] == {"relation": 1, "no_relation": 1}

        # v2 never sees v1 or other-user dreams.
        v2 = asyncio.run(
            research_lab_dashboards.dreams_dashboard(
                _FakeRequest("/admin/dreams", {"agent_instance": "jung_openbot"}),
                admin=master,
            )
        )
        assert [(d["dream_content"], d["scope_label"]) for d in v2["dreams"]] == [
            ("V2_ADMIN_REL", "relação do admin"),
            ("V2_ADMIN_NULL", "sem relação"),
        ]

        # Instance without admin relation shows only ADMIN_USER_ID NULL dreams.
        norel = asyncio.run(
            research_lab_dashboards.dreams_dashboard(
                _FakeRequest("/admin/dreams", {"agent_instance": "jung_norel"}),
                admin=master,
            )
        )
        assert [(d["dream_content"], d["scope_label"]) for d in norel["dreams"]] == [
            ("NOREL_ADMIN_NULL", "sem relação"),
        ]
        assert norel["admin_relation_resolved"] is False

        # Invalid instance returns 404.
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                research_lab_dashboards.dreams_dashboard(
                    _FakeRequest("/admin/dreams", {"agent_instance": "does_not_exist"}),
                    admin=master,
                )
            )
        assert exc.value.status_code == 404
    finally:
        db.conn.close()


@pytest.mark.parametrize(
    ("status", "consent"),
    [
        ("revoked", "revoked"),
        ("paused", "granted"),
        ("active", "pending"),
    ],
)
def test_dreams_dashboard_rejects_ineligible_admin_relation(monkeypatch, status, consent):
    db = _setup(monkeypatch)
    try:
        _seed_relation(db, "rel-bad-v1", "jung_v1", ADMIN_USER_ID, status=status, consent=consent)
        db.conn.execute(
            "INSERT INTO agent_dreams (user_id, agent_instance, origin_relation_id, dream_content, status, created_at) "
            "VALUES (?, 'jung_v1', NULL, 'NULL_DREAM', 'delivered', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.commit()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                research_lab_dashboards.dreams_dashboard(
                    _FakeRequest("/admin/dreams", {"agent_instance": "jung_v1"}),
                    admin={"role": "master"},
                )
            )
        assert exc.value.status_code == 403
        assert str(exc.value.detail).startswith("relation_not_eligible")
    finally:
        db.conn.close()


@pytest.mark.parametrize("failure_mode", ["missing_table", "resolve_sqlite_error", "eligibility_sqlite_error", "empty_admin_id"])
def test_dreams_dashboard_fails_closed_on_verification_errors(monkeypatch, failure_mode):
    db = _setup(monkeypatch)
    try:
        db.conn.execute(
            "INSERT INTO agent_dreams (user_id, agent_instance, origin_relation_id, dream_content, status, created_at) "
            "VALUES (?, 'jung_v1', NULL, 'NULL_DREAM', 'delivered', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        if failure_mode == "missing_table":
            db.conn.execute("DROP TABLE agent_relations")
        elif failure_mode == "resolve_sqlite_error":
            def _boom(**kwargs):
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(db, "resolve_relation_id", _boom)
        elif failure_mode == "eligibility_sqlite_error":
            _seed_relation(db, "rel-admin-v1", "jung_v1", ADMIN_USER_ID)

            def _boom_get(relation_id):
                raise sqlite3.OperationalError("disk I/O error")

            monkeypatch.setattr(db, "get_agent_relation", _boom_get)
        else:
            monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "   ")
        db.conn.commit()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                research_lab_dashboards.dreams_dashboard(
                    _FakeRequest("/admin/dreams", {"agent_instance": "jung_v1"}),
                    admin={"role": "master"},
                )
            )
        assert exc.value.status_code == 403
        assert exc.value.detail == "consent_gate_unavailable_for_relation_scope"
    finally:
        db.conn.close()


def test_dreams_dashboard_fails_closed_when_user_id_column_missing(monkeypatch):
    db = _setup(monkeypatch, include_user_id=False)
    try:
        db.conn.execute(
            "INSERT INTO agent_dreams (agent_instance, origin_relation_id, dream_content, status, created_at) "
            "VALUES ('jung_v1', NULL, 'SHOULD_HIDE', 'delivered', '2026-12-23 10:00:00')"
        )
        db.conn.commit()
        resp = asyncio.run(
            research_lab_dashboards.dreams_dashboard(
                _FakeRequest("/admin/dreams", {"agent_instance": "jung_v1"}),
                admin={"role": "master"},
            )
        )
        assert resp["dreams"] == []
    finally:
        db.conn.close()


def test_dreams_template_renders_scope_badges_escapes_xss_and_is_read_only():
    tpl_path = ROOT / "admin_web" / "templates" / "dashboards" / "dreams.html"
    tpl_src = tpl_path.read_text(encoding="utf-8").lower()
    assert "<form" not in tpl_src
    assert 'method="post"' not in tpl_src
    assert "<button" not in tpl_src
    assert "fetch(" not in tpl_src

    routes_src = (ROOT / "admin_web" / "routes" / "research_lab_routes.py").read_text(encoding="utf-8")
    assert '@router.get("/dreams"' in routes_src
    assert '@router.post("/dreams"' not in routes_src
    assert '@router.delete("/dreams"' not in routes_src
    assert '@router.patch("/dreams"' not in routes_src

    tpl_raw = tpl_path.read_text(encoding="utf-8")
    assert "dream.scope_label" in tpl_raw
    assert "admin_relation_resolved" in tpl_raw
    assert "dream_scope_counts" in tpl_raw

    jinja2 = pytest.importorskip("jinja2")
    if not hasattr(jinja2, "Environment"):
        pytest.skip("jinja2 not installed in minimal offline environment")
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(ROOT / "admin_web" / "templates")),
        autoescape=jinja2.select_autoescape(["html", "xml"]),
    )
    rendered = env.get_template("dashboards/dreams.html").render(
        dreams=[
            {
                "id": 42,
                "user_id": "admin-123456",
                "dream_content": "<script>alert(1)</script>",
                "symbolic_theme": "espada",
                "regulatory_function": "compensacao",
                "compensated_attitude": "",
                "dream_mood": "sereno",
                "extracted_insight": "insight",
                "status": "delivered",
                "image_url": "",
                "image_prompt": "",
                "image_provider": "",
                "image_model": "",
                "image_status": "",
                "created_at": "2026-12-23 00:03:00",
                "delivered_at": "2026-12-23 00:05:00",
                "scope": "relation",
                "scope_label": "relação do admin",
            }
        ],
        admin_relation_resolved=True,
        dream_scope_counts={"relation": 1, "no_relation": 0},
        active_nav="dreams",
        agent_instance="jung_v1",
        available_instances=[],
        selected_instance="jung_v1",
        request=SimpleNamespace(url=SimpleNamespace(path="/admin/dreams"), query_params={}),
    )
    assert "relação do admin" in rendered
    assert "<script>alert(1)</script>" not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
