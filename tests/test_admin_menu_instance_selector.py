"""Offline multi-instance tests for the admin menu, selector, and expanded cycle page."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

try:
    from jinja2 import Environment, FileSystemLoader
except ImportError:
    Environment = None
    FileSystemLoader = None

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
    })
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

if not hasattr(_fastapi, "status"):
    _fastapi.status = SimpleNamespace(
        HTTP_401_UNAUTHORIZED=401,
        HTTP_403_FORBIDDEN=403,
        HTTP_404_NOT_FOUND=404,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
    )
if not hasattr(_fastapi, "Form"):
    _fastapi.Form = lambda default=None, *args, **kwargs: default
if not hasattr(_responses, "RedirectResponse"):
    _responses.RedirectResponse = object

import importlib.util

def _load_module(name: str, rel_path: str):
    path = Path(__file__).resolve().parents[1] / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod

_routes_pkg = types.ModuleType("admin_web.routes")
_routes_pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "admin_web" / "routes")]
sys.modules.setdefault("admin_web.routes", _routes_pkg)

from admin_web.instance_selector import (
    instance_nav_context,
    list_selectable_instances,
    resolve_selected_instance,
)
research_lab_context = _load_module("admin_web.routes.research_lab_context", "admin_web/routes/research_lab_context.py")
research_lab_memory = _load_module("admin_web.routes.research_lab_memory", "admin_web/routes/research_lab_memory.py")
research_lab_dashboards = _load_module("admin_web.routes.research_lab_dashboards", "admin_web/routes/research_lab_dashboards.py")
research_lab_rumination = _load_module("admin_web.routes.research_lab_rumination", "admin_web/routes/research_lab_rumination.py")
research_lab_mind = _load_module("admin_web.routes.research_lab_mind", "admin_web/routes/research_lab_mind.py")
from core.db.instance_cycle_dashboard import read_instance_cycle
from instance_config import ADMIN_USER_ID, AGENT_INSTANCE
from jung_rumination import RuminationEngine
from tests.m2_transport_identity_support import _db

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "admin_web" / "templates"


def _jinja_env():
    if Environment is None or FileSystemLoader is None:
        return None
    return Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)


def _req(path: str, *, instance: str | None = None, role: str = "master", org_id: str | None = None):
    params = {} if instance is None else {"agent_instance": instance}
    return SimpleNamespace(
        url=SimpleNamespace(path=path),
        query_params=params,
        state=SimpleNamespace(admin={"role": role, "org_id": org_id, "email": "admin@test.local"}),
    )


def _setup_two_instances(tmp_path):
    db = _db(tmp_path)
    db.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS organizations (org_id TEXT PRIMARY KEY, org_name TEXT);
        INSERT OR IGNORE INTO organizations VALUES ('org-a', 'Org A'), ('org-b', 'Org B');
        """
    )
    db.register_agent_instance(instance_id="jung_v1", display_name="Jung v1", org_id="org-a")
    db.register_agent_instance(instance_id="jung_openbot", display_name="Jung OpenBot", org_id="org-b")
    RuminationEngine(db, agent_instance="jung_v1")
    return db


def test_menu_hides_disabled_modules_and_shows_submenu_only_when_selected():
    base_src = (TEMPLATES_DIR / "base_v2.html").read_text(encoding="utf-8")
    assert "/admin/art/dashboard" not in base_src
    assert "/admin/work/dashboard" not in base_src
    assert "/admin/world-consciousness/dashboard" not in base_src
    assert "/admin/master/dashboard" not in base_src
    assert ">Legacy<" not in base_src
    assert "{% if active_instance %}" in base_src

    subnav_src = (TEMPLATES_DIR / "partials" / "admin_agent_subnav.html").read_text(encoding="utf-8")
    for hidden in ("Art", "Work", "World"):
        assert hidden not in subnav_src
    expected_items = [
        ("Loop", "/admin/consciousness-loop/dashboard"),
        ("Identity", "/admin/agent-identity/dashboard"),
        ("Will", "/admin/research"),
        ("Expressions", "/admin/will-expressions"),
        ("Relations", "/admin/relations"),
        ("Dreams", "/admin/dreams"),
        ("Rumination", "/admin/jung-lab"),
        ("Memory", "/admin/memory-metrics"),
        ("Maps", "/admin/jung-mind"),
    ]
    subnav_positions = [subnav_src.index(href) for _, href in expected_items]
    assert subnav_positions == sorted(subnav_positions)

    # Every submenu dashboard (except relations, which already has a selector) includes the selector partial.
    for rel_path in (
        "dashboards/consciousness_loop.html",
        "dashboards/agent_identity.html",
        "dashboards/dreams.html",
        "dashboards/research.html",
        "dashboards/will_expressions.html",
        "dashboards/instance_cycle.html",
        "jung_lab.html",
        "memory_metrics.html",
        "jung_mind.html",
    ):
        src = (TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")
        assert 'include "partials/instance_selector.html"' in src, rel_path

    # JS read-only fetch calls forward the selected instance.
    for rel_path in (
        "dashboards/consciousness_loop.html",
        "dashboards/agent_identity.html",
        "memory_metrics.html",
        "jung_mind.html",
    ):
        src = (TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")
        assert "encodeURIComponent(" in src and "agent_instance=" in src, rel_path

    env = _jinja_env()
    if env is None:
        return
    tpl = env.get_template("base_v2.html")

    html_no_instance = tpl.render(request=_req("/admin"))
    for label in ("Cockpit", "Instances"):
        assert f">{label}<" in html_no_instance or label in html_no_instance
    for hidden in (
        "/admin/art/dashboard",
        "/admin/work/dashboard",
        "/admin/world-consciousness/dashboard",
        "/admin/master/dashboard",
        "admin-subnav-bar-v2",
        "Submenu da instancia",
    ):
        assert hidden not in html_no_instance

    html_selected = tpl.render(
        request=_req("/admin/dreams", instance="jung_openbot"),
        selected_agent_instance="jung_openbot",
    )
    assert "admin-subnav-bar-v2" in html_selected
    positions = []
    for _label, base_href in expected_items:
        href = f"{base_href}?agent_instance=jung_openbot"
        assert f'href="{href}"' in html_selected
        positions.append(html_selected.index(f'href="{href}"'))
    assert positions == sorted(positions)
    for hidden in (
        "/admin/art/dashboard",
        "/admin/work/dashboard",
        "/admin/world-consciousness/dashboard",
        "/admin/master/dashboard",
    ):
        assert hidden not in html_selected

    html_org = tpl.render(
        request=_req("/admin/instances/jung_v1/cycle", role="org_admin", org_id="org-a"),
        selected_agent_instance="jung_v1",
    )
    assert "/admin/relations?agent_instance=jung_v1" in html_org
    assert "/admin/consciousness-loop/dashboard" not in html_org
    assert "/admin/master/dashboard" not in html_org
    assert ">Legacy<" not in html_org

    subnav_html = env.get_template("partials/admin_agent_subnav.html").render(
        request=_req("/admin/jung-mind", instance="jung_openbot"),
        selected_agent_instance="jung_openbot",
    )
    for hidden in ("Art", "Work", "World"):
        assert hidden not in subnav_html
    assert "/admin/jung-mind?agent_instance=jung_openbot" in subnav_html


def test_selector_validates_known_instances_and_rejects_unknown(tmp_path):
    db = _setup_two_instances(tmp_path)
    master = {"role": "master"}
    org_a = {"role": "org_admin", "org_id": "org-a"}

    assert resolve_selected_instance(db, _req("/admin/dreams"), master) is None
    assert resolve_selected_instance(db, _req("/admin/dreams", instance="jung_v1"), master) == "jung_v1"
    assert resolve_selected_instance(db, _req("/admin/dreams", instance="jung_openbot"), master) == "jung_openbot"

    with pytest.raises(HTTPException) as exc:
        resolve_selected_instance(db, _req("/admin/dreams", instance="unknown_bot"), master)
    assert exc.value.status_code == 404

    with pytest.raises(HTTPException) as exc:
        resolve_selected_instance(db, _req("/admin/relations", instance="jung_openbot"), org_a)
    assert exc.value.status_code == 404

    assert [i["instance_id"] for i in list_selectable_instances(db, org_a)] == ["jung_v1"]
    ctx = instance_nav_context(db, _req("/admin/dreams", instance="jung_openbot"), master)
    assert ctx["selected_agent_instance"] == "jung_openbot"
    assert {"jung_v1", "jung_openbot"}.issubset(
        {item["instance_id"] for item in ctx["selectable_instances"]}
    )


def test_submenu_routes_isolate_v1_v2_and_reject_invalid_instance(tmp_path, monkeypatch):
    db = _setup_two_instances(tmp_path)
    monkeypatch.setattr(research_lab_context, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_dashboards, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_rumination, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_mind, "get_db", lambda: db)

    class _CaptureTemplates:
        def TemplateResponse(self, name, context, **kwargs):
            return {"template": name, **context}

    fake_templates = _CaptureTemplates()
    monkeypatch.setattr(research_lab_dashboards, "templates", fake_templates)
    monkeypatch.setattr(research_lab_rumination, "templates", fake_templates)
    monkeypatch.setattr(research_lab_mind, "templates", fake_templates)

    # Ensure AGENT_INSTANCE matches jung_v1 for default/legacy NULL check.
    import instance_config
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    import admin_web.instance_selector as sel
    monkeypatch.setattr(sel, "AGENT_INSTANCE", "jung_v1")

    db.conn.executemany(
        """INSERT INTO agent_dreams (user_id, agent_instance, origin_relation_id, dream_content, status, created_at)
           VALUES (?, ?, NULL, ?, 'pending', ?)""",
        [
            (ADMIN_USER_ID, None, "dream-legacy-null", "2026-12-20 01:00:00"),
            (ADMIN_USER_ID, "jung_v1", "dream-v1", "2026-12-21 01:00:00"),
            (ADMIN_USER_ID, "jung_openbot", "dream-v2", "2026-12-22 01:00:00"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO agent_will_states (user_id, cycle_id, phase, status, created_at, updated_at, relation_id, agent_instance)
           VALUES (?, ?, 'will', 'generated', ?, ?, NULL, ?)""",
        [
            (ADMIN_USER_ID, "c-null", "2026-12-20", "2026-12-20", None),
            (ADMIN_USER_ID, "c-v1", "2026-12-21", "2026-12-21", "jung_v1"),
            (ADMIN_USER_ID, "c-v2", "2026-12-22", "2026-12-22", "jung_openbot"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO rumination_fragments (user_id, agent_instance, relation_id, fragment_type, content, processed)
           VALUES (?, ?, NULL, 'thought', ?, 0)""",
        [
            (ADMIN_USER_ID, None, "frag-legacy-null"),
            (ADMIN_USER_ID, "jung_v1", "frag-v1"),
            (ADMIN_USER_ID, "jung_openbot", "frag-v2"),
        ],
    )
    db.conn.executemany(
        "INSERT OR IGNORE INTO users (user_id, user_name, platform) VALUES (?, ?, 'telegram')",
        [("u-v1", "User V1"), ("u-v2", "User V2")],
    )
    db.conn.executemany(
        """INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response)
           VALUES (?, ?, ?, ?, datetime('now'), 'hi', 'hello')""",
        [
            ("u-v1", "User V1", "jung_v1", "rel-v1"),
            ("u-v2", "User V2", "jung_openbot", "rel-v2"),
        ],
    )
    db.add_symbolic_triple(
        agent_instance="jung_v1",
        subject_name="JungV1",
        predicate="explora",
        object_name="SimboloV1",
        source_ref="loop#1",
    )
    db.add_symbolic_triple(
        agent_instance="jung_openbot",
        subject_name="JungV2",
        predicate="explora",
        object_name="SimboloV2",
        source_ref="loop#2",
    )
    db.conn.commit()
    master = {"role": "master"}

    # Dreams
    dreams_v1 = asyncio.run(research_lab_dashboards.dreams_dashboard(_req("/admin/dreams", instance="jung_v1"), admin=master))
    dreams_v2 = asyncio.run(research_lab_dashboards.dreams_dashboard(_req("/admin/dreams", instance="jung_openbot"), admin=master))
    assert {d["dream_content"] for d in dreams_v1["dreams"]} == {"dream-v1", "dream-legacy-null"}
    assert {d["dream_content"] for d in dreams_v2["dreams"]} == {"dream-v2"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_dashboards.dreams_dashboard(_req("/admin/dreams", instance="invalid_id"), admin=master))
    assert exc.value.status_code == 404

    # Will (/admin/research)
    will_v1 = asyncio.run(research_lab_dashboards.research_dashboard(_req("/admin/research", instance="jung_v1"), admin=master))
    will_v2 = asyncio.run(research_lab_dashboards.research_dashboard(_req("/admin/research", instance="jung_openbot"), admin=master))
    assert {s["cycle_id"] for s in will_v1["will_states"]} == {"c-v1", "c-null"}
    assert {s["cycle_id"] for s in will_v2["will_states"]} == {"c-v2"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_dashboards.research_dashboard(_req("/admin/research", instance="invalid_id"), admin=master))
    assert exc.value.status_code == 404

    # Rumination (/admin/jung-lab) — both lists and stats must honor strict instance scoping.
    rum_v1 = asyncio.run(research_lab_rumination.jung_lab_dashboard(_req("/admin/jung-lab", instance="jung_v1"), admin=master))
    rum_v2 = asyncio.run(research_lab_rumination.jung_lab_dashboard(_req("/admin/jung-lab", instance="jung_openbot"), admin=master))
    assert {f["content"] for f in rum_v1["fragments"]} == {"frag-v1", "frag-legacy-null"}
    assert {f["content"] for f in rum_v2["fragments"]} == {"frag-v2"}
    assert rum_v1["stats"]["fragments_total"] == 2
    assert rum_v2["stats"]["fragments_total"] == 1
    assert rum_v1["is_non_default_instance"] is False
    assert rum_v2["is_non_default_instance"] is True
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_rumination.jung_lab_dashboard(_req("/admin/jung-lab", instance="invalid_id"), admin=master))
    assert exc.value.status_code == 404

    # Memory (/admin/memory-metrics)
    mem_v1 = research_lab_memory._build_memory_metrics_payload(db, admin=master, agent_instance="jung_v1")
    mem_v2 = research_lab_memory._build_memory_metrics_payload(db, admin=master, agent_instance="jung_openbot")
    assert [u["user_id"] for u in mem_v1["users"]] == ["u-v1"]
    assert [u["user_id"] for u in mem_v2["users"]] == ["u-v2"]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_dashboards.memory_metrics_dashboard(_req("/admin/memory-metrics", instance="invalid_id"), admin=master))
    assert exc.value.status_code == 404

    # Maps (/admin/api/jung-mind-data and /admin/api/symbolic-graph-data)
    mind_v1 = json.loads(asyncio.run(research_lab_mind.jung_mind_data(admin=master, request=_req("/admin/api/jung-mind-data", instance="jung_v1"))).body)
    mind_v2 = json.loads(asyncio.run(research_lab_mind.jung_mind_data(admin=master, request=_req("/admin/api/jung-mind-data", instance="jung_openbot"))).body)
    assert mind_v1["stats"]["total_fragments"] == 2
    assert mind_v2["stats"]["total_fragments"] == 1
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_mind.jung_mind_data(admin=master, request=_req("/admin/api/jung-mind-data", instance="invalid_id")))
    assert exc.value.status_code == 404

    sym_v1 = json.loads(asyncio.run(research_lab_mind.symbolic_graph_data(admin=master, request=_req("/admin/api/symbolic-graph-data", instance="jung_v1"))).body)
    sym_v2 = json.loads(asyncio.run(research_lab_mind.symbolic_graph_data(admin=master, request=_req("/admin/api/symbolic-graph-data", instance="jung_openbot"))).body)
    assert {t["subject"] for t in sym_v1["triples"]} == {"JungV1"}
    assert {t["subject"] for t in sym_v2["triples"]} == {"JungV2"}
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_mind.symbolic_graph_data(admin=master, request=_req("/admin/api/symbolic-graph-data", instance="invalid_id")))
    assert exc.value.status_code == 404

    assert AGENT_INSTANCE  # sanity


def test_expanded_cycle_dashboard_counts_dates_failures_without_private_text(tmp_path, monkeypatch):
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    db = _setup_two_instances(tmp_path)
    db.conn.executemany(
        """INSERT INTO consciousness_loop_phase_results
           (agent_instance, cycle_id, phase, status, metrics_json, output_summary, errors_json, completed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            ("jung_openbot", "2026-12-22", "rumination_intro", "failed", '{"failure_category": "recoverable_external"}', "private-err-summary", '["private-raw-error"]', "2026-12-22T03:00:00+00:00"),
            ("jung_openbot", "2026-12-23", "rumination_intro", "success", "{}", "private-ok-summary", "[]", "2026-12-23T03:00:00+00:00"),
            ("jung_openbot", "2026-12-23", "dream", "failed", '{"failure_category": "private_word"}', "private-dream-err", "[]", "2026-12-23T01:00:00+00:00"),
            ("jung_openbot", "2026-12-23", "identity", "failed", '{"failure_category": "bad text with spaces"}', "private-id-err", "[]", "2026-12-23T01:30:00+00:00"),
            ("jung_v1", "2026-12-23", "dream", "failed", '{"failure_category": "configuration"}', "private-v1", "[]", "2026-12-23T02:00:00+00:00"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO agent_dreams (user_id, agent_instance, dream_content, status, created_at)
           VALUES (?, ?, ?, 'pending', ?)""",
        [
            (ADMIN_USER_ID, "jung_openbot", "private-dream-v2", "2026-12-23 03:03:00"),
            (ADMIN_USER_ID, "jung_v1", "private-dream-v1", "2026-12-24 03:03:00"),
            (ADMIN_USER_ID, None, "private-dream-null", "2026-12-25 03:03:00"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO rumination_fragments (user_id, agent_instance, fragment_type, content, processed)
           VALUES (?, ?, 'thought', ?, ?)""",
        [
            (ADMIN_USER_ID, "jung_openbot", "private-frag-1", 0),
            (ADMIN_USER_ID, "jung_openbot", "private-frag-2", 0),
            (ADMIN_USER_ID, "jung_openbot", "private-frag-3", 1),
            (ADMIN_USER_ID, "jung_v1", "private-frag-v1", 0),
            (ADMIN_USER_ID, None, "private-frag-null", 0),
        ],
    )
    db.conn.executemany(
        """INSERT INTO rumination_tensions (user_id, agent_instance, tension_type, pole_a_content, pole_b_content, status)
           VALUES (?, ?, 'dialectic', 'private-a', 'private-b', ?)""",
        [
            (ADMIN_USER_ID, "jung_openbot", "open"),
            (ADMIN_USER_ID, "jung_openbot", "open"),
            (ADMIN_USER_ID, "jung_openbot", "maturing"),
            (ADMIN_USER_ID, "jung_openbot", "ready_for_synthesis"),
            (ADMIN_USER_ID, "jung_v1", "ready_for_synthesis"),
            (ADMIN_USER_ID, None, "open"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO rumination_insights (user_id, agent_instance, full_message, status, crystallized_at)
           VALUES (?, ?, ?, ?, ?)""",
        [
            (ADMIN_USER_ID, "jung_openbot", "private-insight-1", "ready", "2026-12-22 10:00:00"),
            (ADMIN_USER_ID, "jung_openbot", "private-insight-2", "delivered", "2026-12-23 11:00:00"),
            (ADMIN_USER_ID, "jung_v1", "private-insight-v1", "ready", "2026-12-24 12:00:00"),
            (ADMIN_USER_ID, None, "private-insight-null", "delivered", "2026-12-25 13:00:00"),
        ],
    )
    db.conn.commit()
    db.conn.execute("PRAGMA query_only = ON")

    cycle = read_instance_cycle(
        db, "jung_openbot", org_id=None, is_master=True,
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )
    assert "private" not in repr(cycle)
    assert "private_word" not in repr(cycle)
    assert "bad text" not in repr(cycle)
    assert "configuration" not in repr(cycle)

    summary = cycle["summary"]
    assert summary["dreams_total"] == 1
    assert summary["last_dream_at"] == "23/12/2026 00:03 UTC-0300"
    assert summary["fragments_total"] == 3
    assert summary["fragments_unprocessed"] == 2
    assert summary["tensions_total"] == 4
    assert summary["tensions_open"] == 2
    assert summary["tensions_maturing"] == 1
    assert summary["tensions_ready"] == 1
    assert summary["insights_total"] == 2
    assert summary["insights_ready"] == 1
    assert summary["insights_delivered"] == 1
    assert summary["last_insight_at"] == "23/12/2026 08:00 UTC-0300"

    phases = {p["phase"]: p for p in cycle["phases"]}
    assert phases["rumination_intro"]["status"] == "success"
    assert phases["rumination_intro"]["last_failed_cycle_id"] == "2026-12-22"
    assert phases["rumination_intro"]["last_failure_category"] == "recoverable_external"
    assert phases["rumination_intro"]["last_failed_at"] == "22/12/2026 00:00 UTC-0300"
    assert phases["dream"]["last_failure_category"] is None
    assert phases["identity"]["last_failure_category"] is None
    assert phases["will"]["last_failed_at"] is None

    # Default instance (jung_v1) includes legacy NULL rows without leaking jung_openbot.
    cycle_v1 = read_instance_cycle(
        db, "jung_v1", org_id=None, is_master=True,
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )
    summary_v1 = cycle_v1["summary"]
    assert summary_v1["dreams_total"] == 2
    assert summary_v1["last_dream_at"] == "25/12/2026 00:03 UTC-0300"
    assert summary_v1["fragments_total"] == 2
    assert summary_v1["fragments_unprocessed"] == 2
    assert summary_v1["tensions_total"] == 2
    assert summary_v1["tensions_open"] == 1
    assert summary_v1["tensions_ready"] == 1
    assert summary_v1["insights_total"] == 2
    assert summary_v1["insights_ready"] == 1
    assert summary_v1["insights_delivered"] == 1
    assert {p["phase"]: p for p in cycle_v1["phases"]}["dream"]["last_failure_category"] == "configuration"

    cycle_src = (TEMPLATES_DIR / "dashboards" / "instance_cycle.html").read_text(encoding="utf-8")
    assert "Última falha" in cycle_src
    assert 'summary.tensions_open is none' in cycle_src
    assert 'summary.fragments_unprocessed is none' in cycle_src
    assert 'summary.insights_ready is none' in cycle_src
    assert 'summary.dreams_total is none' in cycle_src
    assert "dream_content" not in cycle_src
    assert "full_message" not in cycle_src

    env = _jinja_env()
    if env is None:
        return
    html = env.get_template("dashboards/instance_cycle.html").render(
        request=_req("/admin/instances/jung_openbot/cycle"),
        is_master_admin=True,
        cycle=cycle,
        selected_agent_instance="jung_openbot",
        selectable_instances=[{"instance_id": "jung_v1", "display_name": "Jung v1"}, {"instance_id": "jung_openbot", "display_name": "Jung OpenBot"}],
        instance_selector_mode="cycle",
    )
    assert "private" not in html
    assert "recoverable_external" in html
    assert "Abertas 2 · Amadurecendo 1 · Prontas 1" in html
    assert "Não processados: 2" in html
    assert "Prontos 1 · Último: 23/12/2026 08:00 UTC-0300" in html
    assert "/admin/instances/" in html and "encodeURIComponent" in html


def test_cycle_summary_marks_missing_tables_and_columns_unavailable_not_zero(tmp_path):
    db = _setup_two_instances(tmp_path)
    db.conn.executescript(
        """
        DROP TABLE agent_dreams;
        DROP TABLE rumination_fragments;
        DROP TABLE rumination_tensions;
        DROP TABLE rumination_insights;
        CREATE TABLE rumination_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_instance TEXT
        );
        INSERT INTO rumination_insights (agent_instance) VALUES ('jung_openbot');
        """
    )
    db.conn.commit()
    cycle = read_instance_cycle(db, "jung_openbot", org_id=None, is_master=True)
    summary = cycle["summary"]
    assert summary["dreams_total"] is None
    assert summary["fragments_total"] is None
    assert summary["fragments_unprocessed"] is None
    assert summary["tensions_total"] is None
    assert summary["tensions_open"] is None
    assert summary["tensions_maturing"] is None
    assert summary["tensions_ready"] is None
    assert summary["insights_total"] == 1
    assert summary["insights_ready"] is None
    assert summary["insights_delivered"] is None
    assert summary["last_insight_at"] is None


def test_identity_self_awareness_excludes_legacy_null_for_non_default_instance(tmp_path, monkeypatch):
    import instance_config
    from agent_identity_context_builder import AgentIdentityContextBuilder

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    db = _setup_two_instances(tmp_path)
    db.conn.executemany(
        """INSERT INTO agent_dreams (user_id, agent_instance, origin_relation_id, symbolic_theme, extracted_insight, dream_content, status, created_at)
           VALUES (?, ?, NULL, ?, ?, ?, 'pending', ?)""",
        [
            (ADMIN_USER_ID, None, "tema-null", "sonho-legado-null", "conteudo-null", "2026-12-25 01:00:00"),
            (ADMIN_USER_ID, "jung_v1", "tema-v1", "sonho-v1", "conteudo-v1", "2026-12-21 01:00:00"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO agent_will_states (user_id, agent_instance, scope_kind, relation_id, cycle_id, phase, status, dominant_will, will_conflict, created_at, updated_at)
           VALUES (?, ?, 'global', NULL, ?, 'will', 'generated', ?, ?, ?, ?)""",
        [
            (ADMIN_USER_ID, None, "c-null", "saber", "vontade-legada-null", "2026-12-25", "2026-12-25"),
            (ADMIN_USER_ID, "jung_v1", "c-v1", "expressar", "vontade-v1", "2026-12-21", "2026-12-21"),
        ],
    )
    db.conn.commit()

    # Non-default instance sees neither NULL nor jung_v1 legacy rows.
    ctx_v2 = AgentIdentityContextBuilder(db, agent_instance="jung_openbot").build_architectural_self_awareness_context(ADMIN_USER_ID)
    evidence_v2 = repr(ctx_v2["evidence"])
    assert "sonho-legado-null" not in evidence_v2
    assert "sonho-v1" not in evidence_v2
    assert "vontade-legada-null" not in evidence_v2
    assert "vontade-v1" not in evidence_v2

    # Default instance still sees legacy NULL rows.
    ctx_v1 = AgentIdentityContextBuilder(db, agent_instance="jung_v1").build_architectural_self_awareness_context(ADMIN_USER_ID)
    evidence_v1 = repr(ctx_v1["evidence"])
    assert "sonho-legado-null" in evidence_v1
    assert "vontade-legada-null" in evidence_v1

    # Missing agent_instance column fails closed for non-default instances.
    legacy_dir = tmp_path / "legacy_schema"
    legacy_dir.mkdir()
    raw_db = _setup_two_instances(legacy_dir)
    raw_db.conn.executescript(
        """
        DROP TABLE agent_dreams;
        CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, dream_content TEXT);
        """
    )
    cur = raw_db.conn.cursor()
    scope_v2, _ = AgentIdentityContextBuilder(raw_db, agent_instance="jung_openbot")._dream_visibility_scope(cur, ADMIN_USER_ID)
    scope_v1, _ = AgentIdentityContextBuilder(raw_db, agent_instance="jung_v1")._dream_visibility_scope(cur, ADMIN_USER_ID)
    assert scope_v2 == "1 = 0"
    assert scope_v1 == "1 = 1"


def test_memory_detail_facts_isolates_same_user_across_instances(tmp_path, monkeypatch):
    import instance_config
    import admin_web.instance_selector as sel
    from admin_web.routes import research_lab_context, research_lab_dashboards

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(sel, "AGENT_INSTANCE", "jung_v1")
    db = _setup_two_instances(tmp_path)
    monkeypatch.setattr(research_lab_context, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_dashboards, "get_db", lambda: db)

    class _FakeMem0:
        def __init__(self):
            self.calls = []

        def get_all_memories(self, user_id, **kwargs):
            self.calls.append((user_id, kwargs))
            rel = kwargs.get("relation_id")
            return [{"memory": f"mem-for-{rel}"}]

    db.mem0 = _FakeMem0()

    db.conn.execute(
        "INSERT OR IGNORE INTO users (user_id, user_name, platform) VALUES ('u-shared', 'Shared User', 'telegram')"
    )
    rel_v1 = db.register_agent_relation(
        agent_instance="jung_v1", participant_user_id="u-shared", consent_status="granted"
    )
    rel_v2 = db.register_agent_relation(
        agent_instance="jung_openbot", participant_user_id="u-shared", consent_status="granted"
    )
    db.conn.executemany(
        """INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response)
           VALUES ('u-shared', 'Shared User', ?, ?, datetime('now'), ?, ?)""",
        [
            ("jung_v1", rel_v1, "msg-v1", "resp-v1"),
            ("jung_openbot", rel_v2, "msg-v2", "resp-v2"),
            ("jung_openbot", rel_v2, "msg-v2-2", "resp-v2-2"),
        ],
    )
    db.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_facts_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            fact_category TEXT,
            fact_type TEXT,
            fact_attribute TEXT,
            fact_value TEXT,
            confidence REAL,
            extraction_method TEXT,
            context TEXT,
            source_conversation_id INTEGER,
            is_current INTEGER DEFAULT 1,
            version INTEGER DEFAULT 1
        );
        """
    )
    db.conn.executemany(
        """INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, is_current, version)
           VALUES ('u-shared', ?, ?, 'pref', 'theme', 'color', ?, 1, 1)""",
        [
            ("jung_v1", rel_v1, "blue-v1"),
            ("jung_openbot", rel_v2, "green-v2"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO knowledge_gaps (user_id, agent_instance, origin_relation_id, ownership_class, origin_class, topic, the_gap, importance_score, status, source_kind, dedup_key, observation_count, last_observed_at, origin_quarantined)
           VALUES ('u-shared', ?, ?, 'relation_private', 'relation_private', ?, 'gap-text', 0.8, 'open', 'chat', ?, 1, '2026-12-23T00:00:00', 0)""",
        [
            ("jung_v1", rel_v1, "topic-v1", "k-v1"),
            ("jung_openbot", rel_v2, "topic-v2", "k-v2"),
        ],
    )
    db.conn.commit()

    import admin_web.auth.middleware as auth_mw
    monkeypatch.setattr(auth_mw, "verify_user_access", lambda admin, uid: True)
    master = {"role": "master", "email": "admin@test.local"}
    resp_v1 = asyncio.run(
        research_lab_dashboards.memory_metrics_dashboard(
            _req("/admin/memory-metrics", instance="jung_v1"),
            format="facts",
            user_id="u-shared",
            admin=master,
        )
    )
    resp_v2 = asyncio.run(
        research_lab_dashboards.memory_metrics_dashboard(
            _req("/admin/memory-metrics", instance="jung_openbot"),
            format="facts",
            user_id="u-shared",
            admin=master,
        )
    )
    data_v1 = json.loads(resp_v1.body)
    data_v2 = json.loads(resp_v2.body)

    assert data_v1["agent_instance"] == "jung_v1"
    assert data_v1["summary"]["conversation_count"] == 1
    assert [f["value"] for f in data_v1["sqlite"]["facts_v2"]] == ["blue-v1"]
    assert [g["topic"] for g in data_v1["knowledge_gaps"]] == ["topic-v1"]
    assert data_v1["mem0"]["memories"] == [{"memory": f"mem-for-{rel_v1}"}]

    assert data_v2["agent_instance"] == "jung_openbot"
    assert data_v2["summary"]["conversation_count"] == 2
    assert [f["value"] for f in data_v2["sqlite"]["facts_v2"]] == ["green-v2"]
    assert [g["topic"] for g in data_v2["knowledge_gaps"]] == ["topic-v2"]
    assert data_v2["mem0"]["memories"] == [{"memory": f"mem-for-{rel_v2}"}]

    # Invalid instance fails with 404.
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            research_lab_dashboards.memory_metrics_dashboard(
                _req("/admin/memory-metrics", instance="invalid_id"),
                format="facts",
                user_id="u-shared",
                admin=master,
            )
        )
    assert exc.value.status_code == 404

    # Legacy NULL admin facts and gaps must not leak into non-default instance.
    db.conn.execute("INSERT OR IGNORE INTO users (user_id, user_name, platform) VALUES (?, 'Admin', 'telegram')", (ADMIN_USER_ID,))
    db.conn.execute(
        """INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, is_current, version)
           VALUES (?, NULL, NULL, 'pref', 'theme', 'legacy', 'null-fact', 1, 1)""",
        (ADMIN_USER_ID,),
    )
    db.conn.execute(
        """INSERT INTO knowledge_gaps (user_id, agent_instance, origin_relation_id, ownership_class, origin_class, topic, the_gap, importance_score, status, source_kind, dedup_key, observation_count, last_observed_at, origin_quarantined)
           VALUES (?, NULL, NULL, 'legacy_unscoped', 'legacy_unscoped', 'null-gap', 'gap-null', 0.8, 'open', 'chat', 'k-null', 1, '2026-12-23T00:00:00', 0)""",
        (ADMIN_USER_ID,),
    )
    db.conn.commit()

    admin_v1 = json.loads(asyncio.run(
        research_lab_dashboards.memory_metrics_dashboard(
            _req("/admin/memory-metrics", instance="jung_v1"),
            format="facts",
            user_id=ADMIN_USER_ID,
            admin=master,
        )
    ).body)
    admin_v2 = json.loads(asyncio.run(
        research_lab_dashboards.memory_metrics_dashboard(
            _req("/admin/memory-metrics", instance="jung_openbot"),
            format="facts",
            user_id=ADMIN_USER_ID,
            admin=master,
        )
    ).body)
    assert [f["value"] for f in admin_v1["sqlite"]["facts_v2"]] == ["null-fact"]
    assert [g["topic"] for g in admin_v1["knowledge_gaps"]] == ["null-gap"]
    assert admin_v2["sqlite"]["facts_v2"] == []
    assert admin_v2["knowledge_gaps"] == []


def test_action_templates_and_guards_prevent_cross_instance_writes(tmp_path, monkeypatch):
    import instance_config
    import admin_web.instance_selector as sel
    from admin_web.routes import research_lab_context, research_lab_rumination
    from engines.instance_consciousness_scheduler import _InstanceDatabaseView

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(sel, "AGENT_INSTANCE", "jung_v1")
    db = _setup_two_instances(tmp_path)
    monkeypatch.setattr(research_lab_context, "get_db", lambda: db)
    monkeypatch.setattr(research_lab_rumination, "get_db", lambda: db)

    loop_src = (TEMPLATES_DIR / "dashboards" / "consciousness_loop.html").read_text(encoding="utf-8")
    assert "`/admin/consciousness-loop/sync${INSTANCE_QS}`" in loop_src
    assert "`/admin/consciousness-loop/execute-current${INSTANCE_QS}`" in loop_src
    assert "`/admin/consciousness-loop/phase-config/pulse-count${INSTANCE_QS}`" in loop_src

    id_src = (TEMPLATES_DIR / "dashboards" / "agent_identity.html").read_text(encoding="utf-8")
    assert "`/admin/agent-identity/consolidate${INSTANCE_QS}`" in id_src
    assert "not (is_non_default_instance|default(false))" in id_src

    lab_src = (TEMPLATES_DIR / "jung_lab.html").read_text(encoding="utf-8")
    assert "`/admin/api/jung-lab/digest${INSTANCE_QS}`" in lab_src
    assert "`/admin/api/jung-lab/diagnose${INSTANCE_QS}`" in lab_src
    assert "is_non_default_instance|default(false)" in lab_src

    mem_src = (TEMPLATES_DIR / "memory_metrics.html").read_text(encoding="utf-8")
    assert "`/admin/memory-metrics?format=facts&user_id=${encodeURIComponent(userId)}${INSTANCE_SUFFIX}`" in mem_src
    assert "not (is_non_default_instance|default(false))" in mem_src

    # Global-only guard in research_lab_routes rejects non-default instances.
    import importlib.util
    resp_mod = sys.modules.get("fastapi.responses")
    if resp_mod is None:
        resp_mod = types.ModuleType("fastapi.responses")
        monkeypatch.setitem(sys.modules, "fastapi.responses", resp_mod)
    if not hasattr(resp_mod, "JSONResponse"):
        monkeypatch.setattr(resp_mod, "JSONResponse", _StubJSONResponse, raising=False)
    if not hasattr(resp_mod, "HTMLResponse"):
        monkeypatch.setattr(resp_mod, "HTMLResponse", object, raising=False)
    for mod_name in (
        "admin_web.routes.research_lab_debug",
        "admin_web.routes.research_lab_exports",
    ):
        if mod_name not in sys.modules:
            monkeypatch.setitem(sys.modules, mod_name, types.ModuleType(mod_name))
    routes_path = Path(__file__).resolve().parents[1] / "admin_web" / "routes" / "research_lab_routes.py"
    spec = importlib.util.spec_from_file_location("research_lab_routes_guard_test", routes_path)
    routes_mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(routes_mod)
    monkeypatch.setattr(routes_mod, "get_db", lambda: db)
    master = {"role": "master"}
    routes_mod._reject_non_default_instance(_req("/admin/api/jung-lab/fix-platform"), master)
    routes_mod._reject_non_default_instance(_req("/admin/api/jung-lab/fix-platform", instance="jung_v1"), master)
    routes_http_exc = (HTTPException, routes_mod.HTTPException)
    with pytest.raises(routes_http_exc) as exc:
        routes_mod._reject_non_default_instance(_req("/admin/api/jung-lab/fix-platform", instance="jung_openbot"), master)
    assert exc.value.status_code == 400
    with pytest.raises(routes_http_exc) as exc:
        routes_mod._reject_non_default_instance(_req("/admin/api/jung-lab/fix-platform", instance="invalid_id"), master)
    assert exc.value.status_code == 404

    # run_manual_digest validates instance and binds DB view to requested instance.
    seen = {}

    class _FakeRum:
        def __init__(self, inner_db, agent_instance=None):
            seen["db"] = inner_db
            seen["instance"] = agent_instance

        def digest(self, uid):
            return {"uid": uid}

        def check_and_deliver(self, uid):
            return None

        def get_stats(self, uid):
            return {}

    import jung_rumination
    monkeypatch.setattr(jung_rumination, "RuminationEngine", _FakeRum)
    resp = asyncio.run(research_lab_rumination.run_manual_digest(_req("/admin/api/jung-lab/digest", instance="jung_openbot"), admin=master))
    assert resp.status_code == 200
    assert seen["instance"] == "jung_openbot"
    assert isinstance(seen["db"], _InstanceDatabaseView)
    assert seen["db"].agent_instance == "jung_openbot"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_rumination.run_manual_digest(_req("/admin/api/jung-lab/digest", instance="invalid_id"), admin=master))
    assert exc.value.status_code == 404

    # diagnose_rumination rejects unknown instance and applies strict instance filter.
    with pytest.raises(HTTPException) as exc:
        asyncio.run(research_lab_rumination.diagnose_rumination(agent_instance="invalid_id", admin=master))
    assert exc.value.status_code == 404
    db.conn.executemany(
        """INSERT INTO rumination_fragments (user_id, agent_instance, relation_id, fragment_type, content, processed)
           VALUES (?, ?, NULL, 'thought', ?, 0)""",
        [
            (ADMIN_USER_ID, None, "diag-null"),
            (ADMIN_USER_ID, "jung_openbot", "diag-v2"),
        ],
    )
    db.conn.commit()
    monkeypatch.setattr(research_lab_rumination, "UNSAFE_ADMIN_ENDPOINTS_ENABLED", True)
    diag = json.loads(asyncio.run(research_lab_rumination.diagnose_rumination(agent_instance="jung_openbot", admin=master)).body)
    assert diag["rumination_tables"]["rumination_fragments"]["count"] == 1

    # consciousness_loop_routes.get_loop_manager wraps DB in _InstanceDatabaseView.
    cl_path = Path(__file__).resolve().parents[1] / "admin_web" / "routes" / "consciousness_loop_routes.py"
    cl_spec = importlib.util.spec_from_file_location("consciousness_loop_routes_guard_test", cl_path)
    cl_mod = importlib.util.module_from_spec(cl_spec)
    assert cl_spec.loader is not None
    cl_spec.loader.exec_module(cl_mod)
    monkeypatch.setattr(cl_mod, "get_hybrid_db", lambda: db)
    seen_cl = {}
    import consciousness_loop

    class _FakeCLM:
        def __init__(self, inner_db, agent_instance=None):
            seen_cl["db"] = inner_db
            seen_cl["instance"] = agent_instance

    monkeypatch.setattr(consciousness_loop, "ConsciousnessLoopManager", _FakeCLM)
    cl_mod.get_loop_manager("jung_openbot")
    assert seen_cl["instance"] == "jung_openbot"
    assert isinstance(seen_cl["db"], _InstanceDatabaseView)
    assert seen_cl["db"].agent_instance == "jung_openbot"


def _seed_admin_for_rumination_delivery(db, admin_user_id: str) -> None:
    from datetime import timedelta

    db.mem0 = None
    stale_seen = (datetime.now() - timedelta(hours=72)).isoformat()
    db.conn.execute(
        """
        INSERT OR REPLACE INTO users (user_id, user_name, platform_id, last_seen)
        VALUES (?, 'Admin', 'tg-admin-1', ?)
        """,
        (admin_user_id, stale_seen),
    )
    db.conn.commit()


def _seed_rumination_triple(db, admin_user_id: str, *, include_v2_insight: bool = True):
    from datetime import timedelta

    old_ts = (datetime.now() - timedelta(days=2)).isoformat()
    db.conn.executemany(
        """
        INSERT INTO rumination_fragments (
            user_id, agent_instance, relation_id, fragment_type, content, processed
        ) VALUES (?, ?, NULL, 'thought', ?, 0)
        """,
        [
            (admin_user_id, None, "frag-legacy"),
            (admin_user_id, "jung_v1", "frag-v1"),
            (admin_user_id, "jung_openbot", "frag-v2"),
        ],
    )
    tension_ids = {}
    for key, inst in (("legacy", None), ("v1", "jung_v1"), ("v2", "jung_openbot")):
        cur = db.conn.execute(
            """
            INSERT INTO rumination_tensions (
                user_id, agent_instance, relation_id, tension_type,
                pole_a_content, pole_a_fragment_ids,
                pole_b_content, pole_b_fragment_ids,
                tension_description, intensity, maturity_score,
                evidence_count, first_detected_at, status
            ) VALUES (?, ?, NULL, 'value_behavior', 'autonomia', '[]',
                      'pertencimento', '[]', ?, 0.6, 0.2, 2, ?, 'open')
            """,
            (admin_user_id, inst, f"tension-{key}", old_ts),
        )
        tension_ids[key] = cur.lastrowid

    insight_ids = {}
    insight_specs = []
    if include_v2_insight:
        insight_specs.append(("v2", "jung_openbot", "insight-v2"))
    insight_specs.extend([
        ("v1", "jung_v1", "insight-v1"),
        ("legacy", None, "insight-legacy"),
    ])
    for key, inst, msg in insight_specs:
        cur = db.conn.execute(
            """
            INSERT INTO rumination_insights (
                user_id, agent_instance, relation_id, full_message,
                depth_score, status, crystallized_at
            ) VALUES (?, ?, NULL, ?, 0.9, 'ready', ?)
            """,
            (admin_user_id, inst, msg, old_ts),
        )
        insight_ids[key] = cur.lastrowid

    db.conn.commit()
    return tension_ids, insight_ids


def test_manual_digest_real_engine_isolates_legacy_null_and_instances(tmp_path, monkeypatch):
    import instance_config
    import admin_web.instance_selector as sel
    from admin_web.routes import research_lab_rumination
    from core.config import Config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(sel, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(Config, "TELEGRAM_BOT_TOKEN", "fake-token", raising=False)
    monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", "true")
    monkeypatch.setattr(RuminationEngine, "_send_telegram_text_chunks", lambda self, tok, tid, msg: True)

    db = _setup_two_instances(tmp_path)
    _seed_admin_for_rumination_delivery(db, ADMIN_USER_ID)
    tension_ids, insight_ids = _seed_rumination_triple(db, ADMIN_USER_ID, include_v2_insight=False)
    monkeypatch.setattr(research_lab_rumination, "get_db", lambda: db)
    master = {"role": "master"}

    # Non-default instance without its own insight must NOT read, digest, or deliver legacy NULL or default rows.
    resp_v2 = asyncio.run(
        research_lab_rumination.run_manual_digest(
            _req("/admin/api/jung-lab/digest", instance="jung_openbot"),
            admin=master,
        )
    )
    payload_v2 = json.loads(resp_v2.body)
    assert resp_v2.status_code == 200
    assert payload_v2["agent_instance"] == "jung_openbot"
    assert payload_v2["digest_stats"]["tensions_processed"] == 1
    assert payload_v2["delivered_insight_id"] is None
    assert payload_v2["current_stats"]["fragments_total"] == 1
    assert payload_v2["current_stats"]["tensions_total"] == 1
    assert payload_v2["current_stats"]["insights_total"] == 0

    def _tension_status(tid):
        return db.conn.execute("SELECT status FROM rumination_tensions WHERE id = ?", (tid,)).fetchone()[0]

    def _insight_status(iid):
        return db.conn.execute("SELECT status FROM rumination_insights WHERE id = ?", (iid,)).fetchone()[0]

    assert _tension_status(tension_ids["v2"]) == "maturing"
    assert _tension_status(tension_ids["v1"]) == "open"
    assert _tension_status(tension_ids["legacy"]) == "open"
    assert _insight_status(insight_ids["v1"]) == "ready"
    assert _insight_status(insight_ids["legacy"]) == "ready"

    # Once non-default instance has its own insight, manual digest delivers ONLY its own insight.
    from datetime import timedelta

    old_ts = (datetime.now() - timedelta(days=2)).isoformat()
    v2_ins_id = db.conn.execute(
        """
        INSERT INTO rumination_insights (
            user_id, agent_instance, relation_id, full_message,
            depth_score, status, crystallized_at
        ) VALUES (?, 'jung_openbot', NULL, 'insight-v2-only', 0.9, 'ready', ?)
        """,
        (ADMIN_USER_ID, old_ts),
    ).lastrowid
    db.conn.commit()

    resp_v2_deliv = asyncio.run(
        research_lab_rumination.run_manual_digest(
            _req("/admin/api/jung-lab/digest", instance="jung_openbot"),
            admin=master,
        )
    )
    payload_v2_deliv = json.loads(resp_v2_deliv.body)
    assert payload_v2_deliv["delivered_insight_id"] == v2_ins_id
    assert payload_v2_deliv["current_stats"]["insights_total"] == 1
    assert payload_v2_deliv["current_stats"]["insights_delivered"] == 1
    assert _insight_status(v2_ins_id) == "delivered"
    assert _insight_status(insight_ids["v1"]) == "ready"
    assert _insight_status(insight_ids["legacy"]) == "ready"

    # Default instance still processes and reads its own rows + legacy NULL, never jung_openbot.
    resp_v1 = asyncio.run(
        research_lab_rumination.run_manual_digest(
            _req("/admin/api/jung-lab/digest", instance="jung_v1"),
            admin=master,
        )
    )
    payload_v1 = json.loads(resp_v1.body)
    assert resp_v1.status_code == 200
    assert payload_v1["agent_instance"] == "jung_v1"
    assert payload_v1["digest_stats"]["tensions_processed"] == 2
    assert payload_v1["delivered_insight_id"] in {insight_ids["v1"], insight_ids["legacy"]}
    assert payload_v1["current_stats"]["fragments_total"] == 2
    assert payload_v1["current_stats"]["tensions_total"] == 2
    assert payload_v1["current_stats"]["insights_total"] == 2
    assert payload_v1["current_stats"]["insights_delivered"] == 1
    assert _tension_status(tension_ids["v1"]) == "maturing"
    assert _tension_status(tension_ids["legacy"]) == "maturing"


def test_consciousness_loop_rumination_phase_isolates_legacy_null_and_instances(tmp_path, monkeypatch):
    import instance_config
    from consciousness_loop import ConsciousnessLoopManager
    from core.config import Config
    from engines.instance_consciousness_scheduler import _InstanceDatabaseView

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(Config, "TELEGRAM_BOT_TOKEN", "fake-token", raising=False)
    monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", "true")
    monkeypatch.setattr(RuminationEngine, "_send_telegram_text_chunks", lambda self, tok, tid, msg: True)
    monkeypatch.setattr(RuminationEngine, "detect_tensions", lambda self, *a, **kw: [])
    monkeypatch.setattr(
        ConsciousnessLoopManager,
        "_world_fetcher",
        lambda self: SimpleNamespace(get_world_state=lambda force_refresh=False: {}),
    )

    db = _setup_two_instances(tmp_path)
    _seed_admin_for_rumination_delivery(db, ADMIN_USER_ID)
    tension_ids, insight_ids = _seed_rumination_triple(db, ADMIN_USER_ID, include_v2_insight=True)

    def _empty_result(cycle_id="2026-12-23"):
        return {
            "cycle_id": cycle_id,
            "phase": "rumination_extro",
            "status": "success",
            "warnings": [],
            "errors": [],
            "metrics": {},
            "raw_result": {},
            "artifacts_created": [],
            "output_summary": "",
        }

    def _tension_status(tid):
        return db.conn.execute("SELECT status FROM rumination_tensions WHERE id = ?", (tid,)).fetchone()[0]

    def _insight_status(iid):
        return db.conn.execute("SELECT status FROM rumination_insights WHERE id = ?", (iid,)).fetchone()[0]

    mgr_v2 = ConsciousnessLoopManager(_InstanceDatabaseView(db, "jung_openbot"), agent_instance="jung_openbot")
    mgr_v1 = ConsciousnessLoopManager(_InstanceDatabaseView(db, "jung_v1"), agent_instance="jung_v1")

    # _rumination_ownership_scope excludes legacy NULL for non-default instances.
    _, _, sql_v2, params_v2 = mgr_v2._rumination_ownership_scope(db.conn.cursor(), "rumination_insights")
    assert "IS NULL" not in sql_v2.split("relation_id IS NULL")[-1]
    assert "agent_instance = ?" in sql_v2
    assert params_v2 == ["jung_openbot"]

    # _record_latest_rumination_insights must ignore newer legacy NULL and v1 insights for jung_openbot.
    rec_v2 = _empty_result()
    mgr_v2._record_latest_rumination_insights(rec_v2, 3)
    assert [a["artifact_id"] for a in rec_v2["artifacts_created"]] == [str(insight_ids["v2"])]

    # Default instance still includes legacy NULL + v1, never jung_openbot.
    rec_v1 = _empty_result()
    mgr_v1._record_latest_rumination_insights(rec_v1, 3)
    v1_artifact_ids = {a["artifact_id"] for a in rec_v1["artifacts_created"]}
    assert v1_artifact_ids == {str(insight_ids["v1"]), str(insight_ids["legacy"])}

    # Full _run_rumination_phase execution for non-default instance stays strictly isolated.
    result_v2 = _empty_result()
    mgr_v2._run_rumination_phase(result_v2, "extro")
    assert result_v2["metrics"]["fragments_total"] == 1
    assert result_v2["metrics"]["tensions_total"] == 1
    assert result_v2["metrics"]["tensions_processed"] == 1
    assert result_v2["metrics"]["insights_total"] == 1
    assert result_v2["metrics"]["delivered_insight_id"] == insight_ids["v2"]
    assert _tension_status(tension_ids["v2"]) == "maturing"
    assert _tension_status(tension_ids["v1"]) == "open"
    assert _tension_status(tension_ids["legacy"]) == "open"
    assert _insight_status(insight_ids["v2"]) == "delivered"
    assert _insight_status(insight_ids["v1"]) == "ready"
    assert _insight_status(insight_ids["legacy"]) == "ready"

    # Full _run_rumination_phase execution for default instance sees v1 + legacy NULL, never jung_openbot.
    result_v1 = _empty_result()
    mgr_v1._run_rumination_phase(result_v1, "extro")
    assert result_v1["metrics"]["fragments_total"] == 2
    assert result_v1["metrics"]["tensions_total"] == 2
    assert result_v1["metrics"]["tensions_processed"] == 2
    assert result_v1["metrics"]["insights_total"] == 2
    assert result_v1["metrics"]["delivered_insight_id"] in {insight_ids["v1"], insight_ids["legacy"]}
    assert _tension_status(tension_ids["v1"]) == "maturing"
    assert _tension_status(tension_ids["legacy"]) == "maturing"

    # Missing agent_instance column fails closed for non-default instances.
    db.conn.execute("CREATE TABLE legacy_no_instance (id INTEGER PRIMARY KEY, user_id TEXT)")
    _, _, sql_missing, _ = mgr_v2._rumination_ownership_scope(db.conn.cursor(), "legacy_no_instance")
    assert "1 = 0" in sql_missing
