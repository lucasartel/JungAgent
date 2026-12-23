"""Offline security tests for admin Will relation scoping and read-only Expressions view."""

from __future__ import annotations

import asyncio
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

import importlib.util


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
    def __init__(self, conn: sqlite3.Connection):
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
        self.conn.execute(
            """
            CREATE TABLE agent_will_states (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                cycle_id TEXT,
                phase TEXT,
                trigger_source TEXT,
                status TEXT,
                saber_score REAL,
                relacionar_score REAL,
                expressar_score REAL,
                dominant_will TEXT,
                secondary_will TEXT,
                constrained_will TEXT,
                will_conflict TEXT,
                attention_bias_note TEXT,
                daily_text TEXT,
                source_summary_json TEXT,
                agent_instance TEXT,
                relation_id TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE agent_will_pressure_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                cycle_id TEXT,
                saber_pressure REAL,
                relacionar_pressure REAL,
                expressar_pressure REAL,
                dominant_pressure TEXT,
                threshold_crossed INTEGER,
                refractory_until_saber TEXT,
                refractory_until_relacionar TEXT,
                refractory_until_expressar TEXT,
                last_release_will TEXT,
                last_release_at TEXT,
                last_action_status TEXT,
                last_action_summary TEXT,
                source_markers_json TEXT,
                agent_instance TEXT,
                relation_id TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE agent_will_pulse_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                cycle_id TEXT,
                trigger_source TEXT,
                saber_pressure REAL,
                relacionar_pressure REAL,
                expressar_pressure REAL,
                winning_will TEXT,
                decision_reason TEXT,
                action_attempted TEXT,
                action_summary TEXT,
                status TEXT,
                agent_instance TEXT,
                relation_id TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE will_expressions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_instance TEXT NOT NULL,
                relation_id TEXT,
                scope_kind TEXT NOT NULL DEFAULT 'global',
                user_id TEXT NOT NULL,
                cycle_id TEXT NOT NULL,
                will_name TEXT NOT NULL,
                capability_key TEXT NOT NULL,
                gate_level TEXT NOT NULL,
                cost_class TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                reason TEXT,
                intent_json TEXT NOT NULL DEFAULT '{}',
                prepared_payload_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        self.conn.execute(
            """
            CREATE TABLE will_delivery_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_instance TEXT NOT NULL,
                will_expression_id INTEGER NOT NULL,
                will_name TEXT NOT NULL,
                cycle_id TEXT,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                claimed_by TEXT,
                claimed_at TEXT,
                delivered_at TEXT,
                created_at TEXT,
                receipt_json TEXT,
                failure_reason TEXT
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


def _setup(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db = _TestDB(conn)
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_selector, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(research_lab_context, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_dashboards, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_dashboards, "templates", _CaptureTemplates())
    return db


def test_will_dashboard_scopes_admin_relation_labels_and_isolates_instances(monkeypatch):
    db = _setup(monkeypatch)
    try:
        _seed_relation(db, "rel-admin-v1", "jung_v1", ADMIN_USER_ID)
        _seed_relation(db, "rel-other-v1", "jung_v1", "other-user")
        _seed_relation(db, "rel-admin-v2", "jung_openbot", ADMIN_USER_ID)
        _seed_relation(db, "rel-revoked", "jung_revoked", ADMIN_USER_ID, status="revoked", consent="revoked")

        db.conn.executemany(
            """
            INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, relation_id, created_at, updated_at)
            VALUES (?, ?, 'will', 'generated', ?, ?, ?, ?)
            """,
            [
                (ADMIN_USER_ID, "v1-null", "jung_v1", None, "2026-09-30 10:00:00", "2026-09-30 10:00:00"),
                (ADMIN_USER_ID, "v1-admin-rel", "jung_v1", "rel-admin-v1", "2026-12-23 10:00:00", "2026-12-23 10:00:00"),
                ("other-user", "v1-other-rel", "jung_v1", "rel-other-v1", "2026-12-23 11:00:00", "2026-12-23 11:00:00"),
                (ADMIN_USER_ID, "v2-admin-rel", "jung_openbot", "rel-admin-v2", "2026-12-23 12:00:00", "2026-12-23 12:00:00"),
                (ADMIN_USER_ID, "v2-null", "jung_openbot", None, "2026-12-22 12:00:00", "2026-12-22 12:00:00"),
                (ADMIN_USER_ID, "norel-null", "jung_norel", None, "2026-12-20 12:00:00", "2026-12-20 12:00:00"),
                (ADMIN_USER_ID, "norel-other", "jung_norel", "rel-other-norel", "2026-12-21 12:00:00", "2026-12-21 12:00:00"),
            ],
        )
        db.conn.executemany(
            """
            INSERT INTO agent_will_pressure_state (user_id, cycle_id, saber_pressure, dominant_pressure, agent_instance, relation_id, created_at, updated_at)
            VALUES (?, ?, ?, 'saber', ?, ?, ?, ?)
            """,
            [
                (ADMIN_USER_ID, "v1-null", 10, "jung_v1", None, "2026-09-30 10:00:00", "2026-09-30 10:00:00"),
                (ADMIN_USER_ID, "v1-admin-rel", 62, "jung_v1", "rel-admin-v1", "2026-12-23 10:00:00", "2026-12-23 10:00:00"),
                ("other-user", "v1-other-rel", 99, "jung_v1", "rel-other-v1", "2026-12-23 11:00:00", "2026-12-23 11:00:00"),
                (ADMIN_USER_ID, "v2-admin-rel", 44, "jung_openbot", "rel-admin-v2", "2026-12-23 12:00:00", "2026-12-23 12:00:00"),
            ],
        )
        db.conn.executemany(
            """
            INSERT INTO agent_will_pulse_events (user_id, cycle_id, winning_will, status, agent_instance, relation_id, created_at, updated_at)
            VALUES (?, ?, 'saber', 'completed', ?, ?, ?, ?)
            """,
            [
                (ADMIN_USER_ID, "v1-null", "jung_v1", None, "2026-12-21 10:00:00", "2026-12-21 10:00:00"),
                (ADMIN_USER_ID, "v1-admin-rel", "jung_v1", "rel-admin-v1", "2026-12-23 15:00:00", "2026-12-23 15:00:00"),
                ("other-user", "v1-other-rel", "jung_v1", "rel-other-v1", "2026-12-23 16:00:00", "2026-12-23 16:00:00"),
                (ADMIN_USER_ID, "v2-admin-rel", "jung_openbot", "rel-admin-v2", "2026-12-23 17:00:00", "2026-12-23 17:00:00"),
            ],
        )
        db.conn.commit()
        master = {"role": "master"}

        # v1 sees NULL + rel-admin-v1, ignores relation_id query param pointing to another user's relation.
        v1 = asyncio.run(
            research_lab_dashboards.research_dashboard(
                _FakeRequest("/admin/research", {"agent_instance": "jung_v1", "relation_id": "rel-other-v1"}),
                admin=master,
            )
        )
        v1_scopes = {s["cycle_id"]: s["scope_label"] for s in v1["will_states"]}
        assert v1_scopes == {"v1-null": "sem relação", "v1-admin-rel": "relação do admin"}
        assert v1["latest_will"]["cycle_id"] == "v1-admin-rel"
        assert v1["latest_will"]["scope_label"] == "relação do admin"
        assert v1["latest_pressure"]["cycle_id"] == "v1-admin-rel"
        assert v1["latest_pressure"]["scope_label"] == "relação do admin"
        assert {p["cycle_id"] for p in v1["pulse_events"]} == {"v1-null", "v1-admin-rel"}
        # Last pulse reflects the exact latest scoped pulse (2026-12-23 15:00:00 UTC -> localtime), not a +3h estimate.
        expected_last_pulse = db.conn.execute(
            "SELECT datetime('2026-12-23 15:00:00', 'localtime')"
        ).fetchone()[0]
        assert v1["pressure_stats"]["last_pulse_at"] == expected_last_pulse
        assert v1["pressure_stats"]["next_pulse_at"] is None
        assert v1["pressure_stats"]["next_pulse_overdue"] is False
        assert v1["admin_relation_resolved"] is True
        research_tpl = (
            Path(__file__).resolve().parents[1]
            / "admin_web"
            / "templates"
            / "dashboards"
            / "research.html"
        ).read_text(encoding="utf-8")
        assert "pulso a cada hora" not in research_tpl
        assert "Next pulse" not in research_tpl

        # v2 never sees v1 rows or rel-other-v1.
        v2 = asyncio.run(
            research_lab_dashboards.research_dashboard(
                _FakeRequest("/admin/research", {"agent_instance": "jung_openbot"}),
                admin=master,
            )
        )
        assert {s["cycle_id"] for s in v2["will_states"]} == {"v2-admin-rel", "v2-null"}
        assert v2["latest_pressure"]["cycle_id"] == "v2-admin-rel"
        assert {p["cycle_id"] for p in v2["pulse_events"]} == {"v2-admin-rel"}

        # Instance without admin relation falls back to relation_id IS NULL only.
        norel = asyncio.run(
            research_lab_dashboards.research_dashboard(
                _FakeRequest("/admin/research", {"agent_instance": "jung_norel"}),
                admin=master,
            )
        )
        assert {s["cycle_id"] for s in norel["will_states"]} == {"norel-null"}
        assert norel["admin_relation_resolved"] is False

        # Revoked admin relation fails closed with 403.
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                research_lab_dashboards.research_dashboard(
                    _FakeRequest("/admin/research", {"agent_instance": "jung_revoked"}),
                    admin=master,
                )
            )
        assert exc.value.status_code == 403

        # Invalid instance returns 404.
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                research_lab_dashboards.research_dashboard(
                    _FakeRequest("/admin/research", {"agent_instance": "does_not_exist"}),
                    admin=master,
                )
            )
        assert exc.value.status_code == 404
    finally:
        db.conn.close()


def test_will_expressions_dashboard_isolates_scopes_sanitizes_reasons_and_limits(monkeypatch, caplog):
    db = _setup(monkeypatch)
    try:
        _seed_relation(db, "rel-admin-v1", "jung_v1", ADMIN_USER_ID)
        _seed_relation(db, "rel-other-v1", "jung_v1", "other-user")
        _seed_relation(db, "rel-admin-v2", "jung_openbot", ADMIN_USER_ID)

        # Insert 52 valid v1 expressions to verify LIMIT 50 newest-first ordering.
        expr_rows = []
        for idx in range(1, 53):
            expr_rows.append((
                idx,
                "jung_v1",
                "rel-admin-v1" if idx % 2 == 0 else None,
                "relation" if idx % 2 == 0 else "global",
                ADMIN_USER_ID,
                f"c-{idx}",
                "saber" if idx % 3 == 0 else "expressar",
                "saber_world_refresh",
                "admin_communicate",
                "world_refresh",
                f"key-v1-{idx}",
                "blocked" if idx in (51, 52) else "delivered",
                "paid_capability_not_enabled" if idx == 52 else ("SEGREDO_CRU_DO_BLOQUEIO" if idx == 51 else "internal_reason"),
                json.dumps({"secret": "INTENT_NAO_EXPOR"}),
                json.dumps({"secret": "PAYLOAD_NAO_EXPOR"}),
                f"2026-12-23 {idx // 60:02d}:{idx % 60:02d}:00",
                f"2026-12-23 {idx // 60:02d}:{idx % 60:02d}:00",
            ))
        expr_rows.extend([
            (
                100, "jung_v1", "rel-other-v1", "relation", "other-user", "c-other",
                "relacionar", "relacionar_proactive_message", "admin_communicate", "proactive_message",
                "key-other", "blocked", "relation_not_active", "{}", "{}",
                "2026-12-23 23:00:00", "2026-12-23 23:00:00",
            ),
            (
                200, "jung_openbot", "rel-admin-v2", "relation", ADMIN_USER_ID, "c-v2",
                "saber", "saber_world_refresh", "admin_communicate", "world_refresh",
                "key-v2", "delivered", None, "{}", "{}",
                "2026-12-23 23:05:00", "2026-12-23 23:05:00",
            ),
            (
                300, "jung_norel", None, "global", ADMIN_USER_ID, "c-norel-null",
                "saber", "saber_world_refresh", "admin_communicate", "world_refresh",
                "key-norel-null", "delivered", None, "{}", "{}",
                "2026-12-23 22:00:00", "2026-12-23 22:00:00",
            ),
            (
                301, "jung_norel", "rel-norel-other", "relation", "other-user", "c-norel-other",
                "relacionar", "relacionar_proactive_message", "admin_communicate", "proactive_message",
                "key-norel-other", "delivered", None, "{}", "{}",
                "2026-12-23 22:05:00", "2026-12-23 22:05:00",
            ),
        ])
        db.conn.executemany(
            """
            INSERT INTO will_expressions (
                id, agent_instance, relation_id, scope_kind, user_id, cycle_id,
                will_name, capability_key, gate_level, cost_class, idempotency_key,
                status, reason, intent_json, prepared_payload_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            expr_rows,
        )
        secret_outbox_text = "TEXTO_ENVIADO_NAO_LOGAR_V1"
        db.conn.executemany(
            """
            INSERT INTO will_delivery_outbox (
                id, agent_instance, will_expression_id, will_name, cycle_id,
                payload_json, status, claimed_by, created_at, delivered_at, receipt_json, failure_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (1, "jung_v1", 52, "expressar", "c-52", json.dumps({"text": secret_outbox_text, "extra": "hidden"}), "delivered", "openbot-worker", "2026-12-23 18:00:00", "2026-12-23 18:01:00", json.dumps({"transport": "openbot"}), None),
                (2, "jung_v1", 100, "relacionar", "c-other", json.dumps({"text": "OTHER_RELATION_OUTBOX"}), "delivered", "openbot-worker", "2026-12-23 18:05:00", "2026-12-23 18:06:00", json.dumps({"transport": "openbot"}), None),
                (3, "jung_v1", 9999, "saber", "c-orphan", json.dumps({"text": "ORPHAN_OUTBOX"}), "pending", None, "2026-12-23 18:07:00", None, None, None),
                (4, "jung_openbot", 200, "saber", "c-v2", json.dumps({"text": "V2_OUTBOX_TEXT"}), "pending", None, "2026-12-23 18:10:00", None, None, "pending_ttl_expired"),
            ],
        )
        db.conn.commit()
        master = {"role": "master"}

        with caplog.at_level("DEBUG"):
            v1 = asyncio.run(
                research_lab_dashboards.will_expressions_dashboard(
                    _FakeRequest("/admin/will-expressions", {"agent_instance": "jung_v1", "relation_id": "rel-other-v1"}),
                    admin=master,
                )
            )
        assert secret_outbox_text not in caplog.text
        assert len(v1["expressions"]) == 50
        assert v1["expressions"][0]["id"] == 52
        assert v1["expressions"][0]["safe_reason"] == "paid_capability_not_enabled"
        assert v1["expressions"][0]["scope_label"] == "relação do admin"
        assert v1["expressions"][1]["id"] == 51
        assert v1["expressions"][1]["safe_reason"] == "capability_blocked"
        assert v1["expressions"][1]["scope_label"] == "sem relação"
        assert "SEGREDO_CRU_DO_BLOQUEIO" not in json.dumps(v1["expressions"])
        assert "INTENT_NAO_EXPOR" not in json.dumps(v1["expressions"])
        assert "PAYLOAD_NAO_EXPOR" not in json.dumps(v1["expressions"])
        assert all(e["id"] not in (100, 200) for e in v1["expressions"])

        # Outbox only shows expression 52 (hides other-relation #2, orphan #3, and v2 #4).
        assert [o["id"] for o in v1["outbox_items"]] == [1]
        assert v1["outbox_items"][0]["payload_text"] == secret_outbox_text
        assert v1["outbox_items"][0]["channel"] == "openbot"
        assert v1["outbox_items"][0]["scope_label"] == "relação do admin"

        # v2 never sees v1 expressions or outbox.
        v2 = asyncio.run(
            research_lab_dashboards.will_expressions_dashboard(
                _FakeRequest("/admin/will-expressions", {"agent_instance": "jung_openbot"}),
                admin=master,
            )
        )
        assert [e["id"] for e in v2["expressions"]] == [200]
        assert [o["id"] for o in v2["outbox_items"]] == [4]
        assert v2["outbox_items"][0]["payload_text"] == "V2_OUTBOX_TEXT"
        assert v2["outbox_items"][0]["failure_code"] == "pending_ttl_expired"

        # Without admin relation, falls back to relation_id IS NULL only.
        norel = asyncio.run(
            research_lab_dashboards.will_expressions_dashboard(
                _FakeRequest("/admin/will-expressions", {"agent_instance": "jung_norel"}),
                admin=master,
            )
        )
        assert [e["id"] for e in norel["expressions"]] == [300]
        assert norel["admin_relation_resolved"] is False

        # Invalid instance returns 404.
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                research_lab_dashboards.will_expressions_dashboard(
                    _FakeRequest("/admin/will-expressions", {"agent_instance": "invalid_instance"}),
                    admin=master,
                )
            )
        assert exc.value.status_code == 404
    finally:
        db.conn.close()


@pytest.mark.parametrize(
    ("handler_name", "path"),
    [
        ("research_dashboard", "/admin/research"),
        ("will_expressions_dashboard", "/admin/will-expressions"),
    ],
)
@pytest.mark.parametrize(
    ("status", "consent"),
    [
        ("revoked", "revoked"),
        ("paused", "granted"),
        ("active", "pending"),
    ],
)
def test_will_screens_reject_ineligible_admin_relation(monkeypatch, handler_name, path, status, consent):
    db = _setup(monkeypatch)
    try:
        _seed_relation(db, "rel-bad-v1", "jung_v1", ADMIN_USER_ID, status=status, consent=consent)
        db.conn.execute(
            "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, relation_id, created_at, updated_at) "
            "VALUES (?, 'v1-null', 'will', 'generated', 'jung_v1', NULL, '2026-12-23 10:00:00', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.execute(
            "INSERT INTO will_expressions (id, agent_instance, relation_id, scope_kind, user_id, cycle_id, will_name, capability_key, gate_level, cost_class, idempotency_key, status, created_at, updated_at) "
            "VALUES (1, 'jung_v1', NULL, 'global', ?, 'v1-null', 'saber', 'saber_world_refresh', 'admin_communicate', 'world_refresh', 'k-null', 'delivered', '2026-12-23 10:00:00', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.commit()
        handler = getattr(research_lab_dashboards, handler_name)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                handler(_FakeRequest(path, {"agent_instance": "jung_v1"}), admin={"role": "master"})
            )
        assert exc.value.status_code == 403
        assert str(exc.value.detail).startswith("relation_not_eligible")
    finally:
        db.conn.close()


@pytest.mark.parametrize(
    ("handler_name", "path"),
    [
        ("research_dashboard", "/admin/research"),
        ("will_expressions_dashboard", "/admin/will-expressions"),
    ],
)
@pytest.mark.parametrize("failure_mode", ["missing_table", "resolve_sqlite_error", "eligibility_sqlite_error"])
def test_will_screens_fail_closed_on_relation_db_errors(monkeypatch, handler_name, path, failure_mode):
    db = _setup(monkeypatch)
    try:
        db.conn.execute(
            "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, relation_id, created_at, updated_at) "
            "VALUES (?, 'v1-null', 'will', 'generated', 'jung_v1', NULL, '2026-12-23 10:00:00', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.execute(
            "INSERT INTO will_expressions (id, agent_instance, relation_id, scope_kind, user_id, cycle_id, will_name, capability_key, gate_level, cost_class, idempotency_key, status, created_at, updated_at) "
            "VALUES (1, 'jung_v1', NULL, 'global', ?, 'v1-null', 'saber', 'saber_world_refresh', 'admin_communicate', 'world_refresh', 'k-null', 'delivered', '2026-12-23 10:00:00', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        if failure_mode == "missing_table":
            db.conn.execute("DROP TABLE agent_relations")
        elif failure_mode == "resolve_sqlite_error":
            def _boom(**kwargs):
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(db, "resolve_relation_id", _boom)
        else:
            _seed_relation(db, "rel-admin-v1", "jung_v1", ADMIN_USER_ID)

            def _boom_get(relation_id):
                raise sqlite3.OperationalError("disk I/O error")

            monkeypatch.setattr(db, "get_agent_relation", _boom_get)
        db.conn.commit()
        handler = getattr(research_lab_dashboards, handler_name)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                handler(_FakeRequest(path, {"agent_instance": "jung_v1"}), admin={"role": "master"})
            )
        assert exc.value.status_code == 403
        assert exc.value.detail == "consent_gate_unavailable_for_relation_scope"
    finally:
        db.conn.close()


@pytest.mark.parametrize(
    ("handler_name", "path", "rows_key"),
    [
        ("research_dashboard", "/admin/research", "will_states"),
        ("will_expressions_dashboard", "/admin/will-expressions", "expressions"),
    ],
)
def test_will_screens_allow_no_relation_only_when_absent_confirmed(monkeypatch, handler_name, path, rows_key):
    db = _setup(monkeypatch)
    try:
        db.conn.execute(
            "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, relation_id, created_at, updated_at) "
            "VALUES (?, 'norel-null', 'will', 'generated', 'jung_norel', NULL, '2026-12-23 10:00:00', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.execute(
            "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, relation_id, created_at, updated_at) "
            "VALUES (?, 'norel-rel', 'will', 'generated', 'jung_norel', 'rel-other', '2026-12-23 11:00:00', '2026-12-23 11:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.execute(
            "INSERT INTO will_expressions (id, agent_instance, relation_id, scope_kind, user_id, cycle_id, will_name, capability_key, gate_level, cost_class, idempotency_key, status, created_at, updated_at) "
            "VALUES (10, 'jung_norel', NULL, 'global', ?, 'norel-null', 'saber', 'saber_world_refresh', 'admin_communicate', 'world_refresh', 'k-norel-null', 'delivered', '2026-12-23 10:00:00', '2026-12-23 10:00:00')",
            (ADMIN_USER_ID,),
        )
        db.conn.execute(
            "INSERT INTO will_expressions (id, agent_instance, relation_id, scope_kind, user_id, cycle_id, will_name, capability_key, gate_level, cost_class, idempotency_key, status, created_at, updated_at) "
            "VALUES (11, 'jung_norel', 'rel-other', 'relation', 'other-user', 'norel-rel', 'relacionar', 'relacionar_proactive_message', 'admin_communicate', 'proactive_message', 'k-norel-rel', 'delivered', '2026-12-23 11:00:00', '2026-12-23 11:00:00')",
            (),
        )
        db.conn.commit()
        handler = getattr(research_lab_dashboards, handler_name)
        resp = asyncio.run(
            handler(_FakeRequest(path, {"agent_instance": "jung_norel"}), admin={"role": "master"})
        )
        assert resp["admin_relation_resolved"] is False
        assert [row["cycle_id"] for row in resp[rows_key]] == ["norel-null"]
        assert resp[rows_key][0]["scope_label"] == "sem relação"
    finally:
        db.conn.close()


def test_will_expressions_template_and_route_are_read_only():
    tpl = (ROOT / "admin_web" / "templates" / "dashboards" / "will_expressions.html").read_text(encoding="utf-8").lower()
    assert "<form" not in tpl
    assert "method=\"post\"" not in tpl
    assert "<button" not in tpl
    assert "fetch(" not in tpl

    routes_src = (ROOT / "admin_web" / "routes" / "research_lab_routes.py").read_text(encoding="utf-8")
    assert '@router.get("/will-expressions"' in routes_src
    assert '@router.post("/will-expressions"' not in routes_src
    assert '@router.delete("/will-expressions"' not in routes_src
    assert '@router.patch("/will-expressions"' not in routes_src


def test_will_screens_isolate_other_user_rows_with_and_without_relation_on_same_instance(monkeypatch):
    """Two users on the same instance (with and without Relation): only ADMIN_USER_ID rows appear."""
    db = _setup(monkeypatch)
    try:
        _seed_relation(db, "rel-admin-v1", "jung_v1", ADMIN_USER_ID)
        _seed_relation(db, "rel-other-v1", "jung_v1", "other-user")

        # agent_will_states: admin (NULL + rel), other-user (NULL + own rel + spoofed admin rel)
        db.conn.executemany(
            """
            INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, relation_id, created_at, updated_at)
            VALUES (?, ?, 'will', 'generated', ?, ?, ?, ?)
            """,
            [
                (ADMIN_USER_ID, "admin-null", "jung_v1", None, "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                (ADMIN_USER_ID, "admin-rel", "jung_v1", "rel-admin-v1", "2026-12-23 10:00:00", "2026-12-23 10:00:00"),
                ("other-user", "other-null", "jung_v1", None, "2026-12-23 11:00:00", "2026-12-23 11:00:00"),
                ("other-user", "other-rel", "jung_v1", "rel-other-v1", "2026-12-23 12:00:00", "2026-12-23 12:00:00"),
                ("other-user", "other-spoofed-rel", "jung_v1", "rel-admin-v1", "2026-12-23 13:00:00", "2026-12-23 13:00:00"),
                # Also on an instance without any admin relation (no_relation scope).
                (ADMIN_USER_ID, "norel-admin-null", "jung_norel", None, "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                ("other-user", "norel-other-null", "jung_norel", None, "2026-12-23 11:00:00", "2026-12-23 11:00:00"),
            ],
        )
        # agent_will_pressure_state: newest row belongs to other-user with relation_id IS NULL!
        db.conn.executemany(
            """
            INSERT INTO agent_will_pressure_state (user_id, cycle_id, saber_pressure, dominant_pressure, agent_instance, relation_id, created_at, updated_at)
            VALUES (?, ?, ?, 'saber', ?, ?, ?, ?)
            """,
            [
                (ADMIN_USER_ID, "admin-pressure-null", 15, "jung_v1", None, "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                (ADMIN_USER_ID, "admin-pressure-rel", 60, "jung_v1", "rel-admin-v1", "2026-12-23 10:00:00", "2026-12-23 10:00:00"),
                ("other-user", "other-pressure-null", 99, "jung_v1", None, "2026-12-23 14:00:00", "2026-12-23 14:00:00"),
                ("other-user", "other-pressure-rel", 98, "jung_v1", "rel-other-v1", "2026-12-23 15:00:00", "2026-12-23 15:00:00"),
                (ADMIN_USER_ID, "norel-admin-pressure", 22, "jung_norel", None, "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                ("other-user", "norel-other-pressure", 97, "jung_norel", None, "2026-12-23 15:00:00", "2026-12-23 15:00:00"),
            ],
        )
        # agent_will_pulse_events
        db.conn.executemany(
            """
            INSERT INTO agent_will_pulse_events (user_id, cycle_id, winning_will, status, agent_instance, relation_id, created_at, updated_at)
            VALUES (?, ?, 'saber', 'completed', ?, ?, ?, ?)
            """,
            [
                (ADMIN_USER_ID, "admin-pulse-null", "jung_v1", None, "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                (ADMIN_USER_ID, "admin-pulse-rel", "jung_v1", "rel-admin-v1", "2026-12-23 10:00:00", "2026-12-23 10:00:00"),
                ("other-user", "other-pulse-null", "jung_v1", None, "2026-12-23 14:00:00", "2026-12-23 14:00:00"),
                ("other-user", "other-pulse-rel", "jung_v1", "rel-other-v1", "2026-12-23 15:00:00", "2026-12-23 15:00:00"),
                ("other-user", "other-pulse-spoofed", "jung_v1", "rel-admin-v1", "2026-12-23 16:00:00", "2026-12-23 16:00:00"),
                (ADMIN_USER_ID, "norel-admin-pulse", "jung_norel", None, "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                ("other-user", "norel-other-pulse", "jung_norel", None, "2026-12-23 15:00:00", "2026-12-23 15:00:00"),
            ],
        )
        # will_expressions + will_delivery_outbox
        db.conn.executemany(
            """
            INSERT INTO will_expressions (
                id, agent_instance, relation_id, scope_kind, user_id, cycle_id,
                will_name, capability_key, gate_level, cost_class, idempotency_key,
                status, reason, intent_json, prepared_payload_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'saber', 'saber_world_refresh', 'admin_communicate', 'world_refresh', ?, 'delivered', NULL, '{}', '{}', ?, ?)
            """,
            [
                (1, "jung_v1", None, "global", ADMIN_USER_ID, "expr-admin-null", "k-a-null", "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                (2, "jung_v1", "rel-admin-v1", "relation", ADMIN_USER_ID, "expr-admin-rel", "k-a-rel", "2026-12-23 10:00:00", "2026-12-23 10:00:00"),
                (3, "jung_v1", None, "global", "other-user", "expr-other-null", "k-o-null", "2026-12-23 11:00:00", "2026-12-23 11:00:00"),
                (4, "jung_v1", "rel-other-v1", "relation", "other-user", "expr-other-rel", "k-o-rel", "2026-12-23 12:00:00", "2026-12-23 12:00:00"),
                (5, "jung_v1", "rel-admin-v1", "relation", "other-user", "expr-other-spoofed", "k-o-spoof", "2026-12-23 13:00:00", "2026-12-23 13:00:00"),
                (6, "jung_norel", None, "global", ADMIN_USER_ID, "expr-norel-admin", "k-na", "2026-12-23 09:00:00", "2026-12-23 09:00:00"),
                (7, "jung_norel", None, "global", "other-user", "expr-norel-other", "k-no", "2026-12-23 11:00:00", "2026-12-23 11:00:00"),
            ],
        )
        db.conn.executemany(
            """
            INSERT INTO will_delivery_outbox (
                id, agent_instance, will_expression_id, will_name, cycle_id,
                payload_json, status, claimed_by, created_at, delivered_at, receipt_json, failure_reason
            ) VALUES (?, ?, ?, 'saber', ?, ?, 'delivered', 'openbot-worker', ?, ?, '{"transport":"openbot"}', NULL)
            """,
            [
                (10, "jung_v1", 1, "expr-admin-null", json.dumps({"text": "ADMIN_NULL_TEXT"}), "2026-12-23 09:01:00", "2026-12-23 09:02:00"),
                (11, "jung_v1", 2, "expr-admin-rel", json.dumps({"text": "ADMIN_REL_TEXT"}), "2026-12-23 10:01:00", "2026-12-23 10:02:00"),
                (12, "jung_v1", 3, "expr-other-null", json.dumps({"text": "OTHER_NULL_SECRET"}), "2026-12-23 11:01:00", "2026-12-23 11:02:00"),
                (13, "jung_v1", 4, "expr-other-rel", json.dumps({"text": "OTHER_REL_SECRET"}), "2026-12-23 12:01:00", "2026-12-23 12:02:00"),
                (14, "jung_v1", 5, "expr-other-spoofed", json.dumps({"text": "OTHER_SPOOFED_SECRET"}), "2026-12-23 13:01:00", "2026-12-23 13:02:00"),
                (15, "jung_norel", 6, "expr-norel-admin", json.dumps({"text": "NOREL_ADMIN_TEXT"}), "2026-12-23 09:01:00", "2026-12-23 09:02:00"),
                (16, "jung_norel", 7, "expr-norel-other", json.dumps({"text": "NOREL_OTHER_SECRET"}), "2026-12-23 11:01:00", "2026-12-23 11:02:00"),
            ],
        )
        db.conn.commit()
        master = {"role": "master"}

        # /admin/research on jung_v1 (with admin relation)
        will_v1 = asyncio.run(
            research_lab_dashboards.research_dashboard(
                _FakeRequest("/admin/research", {"agent_instance": "jung_v1"}),
                admin=master,
            )
        )
        assert {s["cycle_id"] for s in will_v1["will_states"]} == {"admin-null", "admin-rel"}
        assert will_v1["will_stats"]["total_states"] == 2
        assert will_v1["will_stats"]["distinct_cycles"] == 2
        assert will_v1["latest_pressure"]["cycle_id"] == "admin-pressure-rel"
        assert {p["cycle_id"] for p in will_v1["pulse_events"]} == {"admin-pulse-null", "admin-pulse-rel"}
        assert will_v1["pressure_stats"]["total_pulse_events"] == 2
        assert will_v1["pressure_stats"]["completed_actions"] == 2

        # /admin/research on jung_norel (no_relation scope: relation_id IS NULL only)
        will_norel = asyncio.run(
            research_lab_dashboards.research_dashboard(
                _FakeRequest("/admin/research", {"agent_instance": "jung_norel"}),
                admin=master,
            )
        )
        assert {s["cycle_id"] for s in will_norel["will_states"]} == {"norel-admin-null"}
        assert will_norel["will_stats"]["total_states"] == 1
        assert will_norel["latest_pressure"]["cycle_id"] == "norel-admin-pressure"
        assert {p["cycle_id"] for p in will_norel["pulse_events"]} == {"norel-admin-pulse"}
        assert will_norel["pressure_stats"]["total_pulse_events"] == 1

        # /admin/will-expressions on jung_v1
        expr_v1 = asyncio.run(
            research_lab_dashboards.will_expressions_dashboard(
                _FakeRequest("/admin/will-expressions", {"agent_instance": "jung_v1"}),
                admin=master,
            )
        )
        assert [e["id"] for e in expr_v1["expressions"]] == [2, 1]
        assert expr_v1["expression_scope_counts"] == {"relation": 1, "no_relation": 1}
        assert [o["id"] for o in expr_v1["outbox_items"]] == [11, 10]
        assert {o["payload_text"] for o in expr_v1["outbox_items"]} == {"ADMIN_NULL_TEXT", "ADMIN_REL_TEXT"}
        assert expr_v1["outbox_scope_counts"] == {"relation": 1, "no_relation": 1}
        dumped_v1 = json.dumps(expr_v1["outbox_items"])
        for secret in ("OTHER_NULL_SECRET", "OTHER_REL_SECRET", "OTHER_SPOOFED_SECRET"):
            assert secret not in dumped_v1

        # /admin/will-expressions on jung_norel
        expr_norel = asyncio.run(
            research_lab_dashboards.will_expressions_dashboard(
                _FakeRequest("/admin/will-expressions", {"agent_instance": "jung_norel"}),
                admin=master,
            )
        )
        assert [e["id"] for e in expr_norel["expressions"]] == [6]
        assert [o["id"] for o in expr_norel["outbox_items"]] == [15]
        assert expr_norel["outbox_items"][0]["payload_text"] == "NOREL_ADMIN_TEXT"
        assert "NOREL_OTHER_SECRET" not in json.dumps(expr_norel["outbox_items"])
    finally:
        db.conn.close()


def test_admin_user_clause_and_empty_admin_id_fail_closed(monkeypatch):
    # Missing user_id column fails closed.
    assert research_lab_dashboards._admin_user_clause({"id", "agent_instance"}) == (" AND 1 = 0", ())
    assert research_lab_dashboards._admin_user_clause({"id", "user_id"}, prefix="e.") == (
        " AND e.user_id = ?",
        (ADMIN_USER_ID,),
    )

    # Empty ADMIN_USER_ID fails closed with 403 in both handlers and 1 = 0 in clause helper.
    db = _setup(monkeypatch)
    try:
        monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "   ")
        assert research_lab_dashboards._admin_user_clause({"id", "user_id"}) == (" AND 1 = 0", ())
        for handler_name, path in (
            ("research_dashboard", "/admin/research"),
            ("will_expressions_dashboard", "/admin/will-expressions"),
        ):
            handler = getattr(research_lab_dashboards, handler_name)
            with pytest.raises(HTTPException) as exc:
                asyncio.run(handler(_FakeRequest(path, {"agent_instance": "jung_v1"}), admin={"role": "master"}))
            assert exc.value.status_code == 403
            assert exc.value.detail == "consent_gate_unavailable_for_relation_scope"
    finally:
        db.conn.close()
