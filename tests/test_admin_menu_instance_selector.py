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
if not hasattr(_responses, "JSONResponse"):
    class _StubJSONResponse:
        def __init__(self, content, status_code: int = 200):
            self.content = content
            self.status_code = status_code
            self.body = json.dumps(content, ensure_ascii=False).encode("utf-8")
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

    # Rumination (/admin/jung-lab)
    rum_v1 = asyncio.run(research_lab_rumination.jung_lab_dashboard(_req("/admin/jung-lab", instance="jung_v1"), admin=master))
    rum_v2 = asyncio.run(research_lab_rumination.jung_lab_dashboard(_req("/admin/jung-lab", instance="jung_openbot"), admin=master))
    assert {f["content"] for f in rum_v1["fragments"]} == {"frag-v1", "frag-legacy-null"}
    assert {f["content"] for f in rum_v2["fragments"]} == {"frag-v2"}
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


def test_expanded_cycle_dashboard_counts_dates_failures_without_private_text(tmp_path):
    db = _setup_two_instances(tmp_path)
    db.conn.executemany(
        """INSERT INTO consciousness_loop_phase_results
           (agent_instance, cycle_id, phase, status, metrics_json, output_summary, errors_json, completed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            ("jung_openbot", "2026-12-22", "rumination_intro", "failed", '{"failure_category": "llm_timeout"}', "private-err-summary", '["private-raw-error"]', "2026-12-22T03:00:00+00:00"),
            ("jung_openbot", "2026-12-23", "rumination_intro", "success", "{}", "private-ok-summary", "[]", "2026-12-23T03:00:00+00:00"),
            ("jung_openbot", "2026-12-23", "dream", "failed", '{"failure_category": "bad text with spaces"}', "private-dream-err", "[]", "2026-12-23T01:00:00+00:00"),
            ("jung_v1", "2026-12-23", "dream", "failed", '{"failure_category": "v1_only_err"}', "private-v1", "[]", "2026-12-23T02:00:00+00:00"),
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
        ],
    )
    db.conn.executemany(
        """INSERT INTO rumination_insights (user_id, agent_instance, full_message, status, crystallized_at)
           VALUES (?, ?, ?, ?, ?)""",
        [
            (ADMIN_USER_ID, "jung_openbot", "private-insight-1", "ready", "2026-12-22 10:00:00"),
            (ADMIN_USER_ID, "jung_openbot", "private-insight-2", "delivered", "2026-12-23 11:00:00"),
            (ADMIN_USER_ID, "jung_v1", "private-insight-v1", "ready", "2026-12-24 12:00:00"),
        ],
    )
    db.conn.commit()
    db.conn.execute("PRAGMA query_only = ON")

    cycle = read_instance_cycle(
        db, "jung_openbot", org_id=None, is_master=True,
        now=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
    )
    assert "private" not in repr(cycle)
    assert "bad text" not in repr(cycle)
    assert "v1_only_err" not in repr(cycle)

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
    assert phases["rumination_intro"]["last_failure_category"] == "llm_timeout"
    assert phases["rumination_intro"]["last_failed_at"] == "22/12/2026 00:00 UTC-0300"
    assert phases["dream"]["last_failure_category"] is None
    assert phases["will"]["last_failed_at"] is None

    cycle_src = (TEMPLATES_DIR / "dashboards" / "instance_cycle.html").read_text(encoding="utf-8")
    assert "Última falha" in cycle_src
    assert "Abertas {{ summary.tensions_open or 0 }} · Amadurecendo {{ summary.tensions_maturing or 0 }} · Prontas {{ summary.tensions_ready or 0 }}" in cycle_src
    assert "Não processados: {{ summary.fragments_unprocessed or 0 }}" in cycle_src
    assert "Prontos {{ summary.insights_ready or 0 }} · Último: {{ summary.last_insight_at or \"—\" }}" in cycle_src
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
    assert "llm_timeout" in html
    assert "Abertas 2 · Amadurecendo 1 · Prontas 1" in html
    assert "Não processados: 2" in html
    assert "Prontos 1 · Último: 23/12/2026 08:00 UTC-0300" in html
    assert "/admin/instances/" in html and "encodeURIComponent" in html
