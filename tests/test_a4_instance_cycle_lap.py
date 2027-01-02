"""A4: one full lap of the five Core phases on a client instance, read through the panel.

The real instance scheduler and the real phase runners drive the cycle offline (LLM
stubbed, sockets blocked). The panel is read through the real route function with the
real ``require_org_admin`` and rendered with the real template.
"""
import asyncio
import importlib
import importlib.util
import socket
import sys
import types
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from tests.m2_transport_identity_support import _db
from tests.test_agent_instances import _install_route_test_stubs

ROOT = Path(__file__).resolve().parents[1]
IDENTITY_MIGRATION = ROOT / "migrations" / "006_agent_identity_nuclear.sql"
TZ = ZoneInfo("America/Sao_Paulo")
PHASE_HOURS = (
    ("dream", 0), ("identity", 2), ("rumination_intro", 3), ("rumination_extro", 19), ("will", 22),
)
PHASE_KEYS = [phase for phase, _hour in PHASE_HOURS]
ADMIN_ALPHA = {"role": "org_admin", "org_id": "org-alpha", "email": "a@example.test"}
ADMIN_BETA = {"role": "org_admin", "org_id": "org-beta", "email": "b@example.test"}


class Panel:
    """A client world: simulated clock, real scheduler, real cycle route."""

    def __init__(self, tmp_path, monkeypatch):
        self.now = datetime(2027, 1, 2, 0, 10, tzinfo=TZ)
        world = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return world.now.astimezone(tz) if tz else world.now.replace(tzinfo=None)

        _install_route_test_stubs(monkeypatch)
        monkeypatch.setattr(socket.socket, "connect", _no_network)
        anthropic = types.ModuleType("anthropic")
        anthropic.Anthropic = lambda *args, **kwargs: SimpleNamespace()
        monkeypatch.setitem(sys.modules, "anthropic", anthropic)

        monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))  # world state files

        import llm_providers
        from consciousness_loop import ConsciousnessLoopManager
        from core.config import Config
        from jung_rumination import RuminationEngine
        from core.db import instance_cycle_dashboard

        monkeypatch.setattr(Config, "DATA_DIR", str(tmp_path))
        monkeypatch.setattr(Config, "SQLITE_PATH", str(tmp_path / "transport.db"))
        monkeypatch.setattr(llm_providers, "get_llm_response", lambda *args, **kwargs: "{}")
        monkeypatch.setattr(ConsciousnessLoopManager, "_now", lambda manager: world.now)
        monkeypatch.setattr(instance_cycle_dashboard, "datetime", Clock)
        self.manager_class = ConsciousnessLoopManager

        name = "admin_web.auth.middleware"
        spec = importlib.util.spec_from_file_location(name, ROOT / "admin_web" / "auth" / "middleware.py")
        self.middleware = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, self.middleware)
        monkeypatch.setattr(importlib.import_module("admin_web.auth"), "middleware", self.middleware,
                            raising=False)
        spec.loader.exec_module(self.middleware)
        monkeypatch.delitem(sys.modules, "admin_web.instance_selector", raising=False)
        route_spec = importlib.util.spec_from_file_location(
            "agent_instances_routes_cycle_lap", ROOT / "admin_web" / "routes" / "agent_instances_routes.py")
        self.routes = importlib.util.module_from_spec(route_spec)
        route_spec.loader.exec_module(self.routes)
        self.routes.templates = SimpleNamespace(TemplateResponse=_render)

        self.db = _db(tmp_path)                             # same file the identity job opens
        self.db.conn.executescript(IDENTITY_MIGRATION.read_text(encoding="utf-8"))
        RuminationEngine(self.db, agent_instance="client_alpha")   # rumination tables
        self.db.conn.executescript(
            "CREATE TABLE organizations (org_id TEXT PRIMARY KEY);"
            "INSERT INTO organizations VALUES ('org-alpha'), ('org-beta');")
        self.db.register_agent_instance(
            instance_id="client_alpha", display_name="Cliente Alpha", org_id="org-alpha")
        self.db.register_agent_instance(
            instance_id="client_beta", display_name="Cliente Beta", org_id="org-beta")
        assert self.db.update_agent_instance_consciousness_loop("client_alpha", True)
        self.routes.init_agent_instances_routes(self.db)

    def tick(self, day, hour):
        from engines.instance_consciousness_scheduler import sync_scheduled_instances

        self.now = datetime(2027, 1, day, hour, 10, tzinfo=TZ)
        outcomes = sync_scheduled_instances(self.db, legacy_instance="not_registered")
        assert [(item["instance_id"], item["status"]) for item in outcomes] == [
            ("client_alpha", "completed")]
        return outcomes[0]

    def open(self, admin, instance_id="client_alpha"):
        """What the framework does for the route: role dependency, then the handler."""
        request = SimpleNamespace(
            url=SimpleNamespace(path=f"/admin/instances/{instance_id}/cycle"),
            state=SimpleNamespace(admin=admin), query_params={}, cookies={})
        admin = self.middleware.require_org_admin(admin)
        return asyncio.run(self.routes.instance_cycle_dashboard(
            request=request, instance_id=instance_id, admin=admin))

    def read(self, admin=ADMIN_ALPHA):
        """Open the panel with writes forbidden by SQLite itself."""
        changes = self.db.conn.total_changes
        self.db.conn.execute("PRAGMA query_only = ON")
        try:
            response = self.open(admin)
        finally:
            self.db.conn.execute("PRAGMA query_only = OFF")
        assert self.db.conn.total_changes == changes
        assert response.headers == {"Cache-Control": "private, no-store"}
        return response

    def cycle_rows(self):
        return {
            table: [tuple(row) for row in self.db.conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("consciousness_loop_state", "consciousness_loop_phase_results",
                          "consciousness_loop_events")
        }


def _no_network(*args, **kwargs):
    raise AssertionError("A4 lap must stay offline")


def _render(name, context, headers=None):
    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(str(ROOT / "admin_web" / "templates")), autoescape=True)
    html = env.get_template(name).render({**context, "is_master_admin": False})
    return SimpleNamespace(context=context, headers=headers, html=html)


def _situations(cycle):
    return {phase["phase"]: phase["situation"] for phase in cycle["phases"]}


def test_org_admin_follows_a_full_lap_of_the_five_core_phases(tmp_path, monkeypatch):
    panel = Panel(tmp_path, monkeypatch)
    for index, (phase, hour) in enumerate(PHASE_HOURS):
        panel.tick(2, hour)
        cycle = panel.read().context["cycle"]
        assert (cycle["cycle_id"], cycle["current_phase"]) == ("2027-01-02", phase)
        assert [item["phase"] for item in cycle["phases"]] == PHASE_KEYS
        situations = _situations(cycle)
        assert situations[phase]["window"] == "current"
        assert situations[phase]["outcome"] in ("done", "partial")
        assert all(situations[key]["window"] == "closed" for key in PHASE_KEYS[:index])
        assert all(situations[key] == {"window": "upcoming", "outcome": None}
                   for key in PHASE_KEYS[index + 1:])

    before = panel.cycle_rows()
    page = panel.read()
    cycle = page.context["cycle"]
    assert panel.cycle_rows() == before                     # reading never advances the cycle
    assert (cycle["completed_in_cycle"], cycle["failed_in_cycle"], cycle["overdue"]) == (5, 0, False)
    assert [phase["cycle_id"] for phase in cycle["phases"]] == ["2027-01-02"] * 5
    assert "5 de 5 fases concluídas ou parciais · 0 com falha" in page.html
    assert "Sem registro</td>" not in page.html and "Atrasada" not in page.html
    # The instance switcher offers this organisation's instances only.
    assert [item["instance_id"] for item in page.context["selectable_instances"]] == ["client_alpha"]
    assert "Cliente Beta" not in page.html and "client_beta" not in page.html


def test_panel_tells_upcoming_missing_failed_and_late_apart(tmp_path, monkeypatch):
    panel = Panel(tmp_path, monkeypatch)
    for _phase, hour in PHASE_HOURS:
        panel.tick(2, hour)

    panel.tick(3, 0)                                        # the next lap starts
    cycle = panel.read().context["cycle"]
    assert (cycle["cycle_id"], cycle["completed_in_cycle"]) == ("2027-01-03", 1)
    previous = {phase["phase"]: phase["cycle_id"] for phase in cycle["phases"]}
    assert previous["will"] == "2027-01-02"                 # old result, not counted as today's
    assert _situations(cycle)["will"] == {"window": "upcoming", "outcome": None}

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic phase failure")

    monkeypatch.setattr(panel.manager_class, "_run_rumination_phase", broken)
    panel.tick(3, 3)                                        # identity's window was never run
    page = panel.read()
    cycle = page.context["cycle"]
    situations = _situations(cycle)
    assert situations["identity"] == {"window": "closed", "outcome": "no_result"}
    assert situations["rumination_intro"] == {"window": "current", "outcome": "failed"}
    assert situations["rumination_extro"] == {"window": "upcoming", "outcome": None}
    assert cycle["failed_in_cycle"] == 1
    for label in ("Sem resultado neste ciclo", "Fase ativa · falhou", "Aguardando a janela"):
        assert label in page.html
    assert "synthetic phase failure" not in page.html

    panel.now = datetime(2027, 1, 3, 20, 0, tzinfo=TZ)      # scheduler silent past the deadline
    page = panel.read()
    assert page.context["cycle"]["overdue"]
    assert _situations(page.context["cycle"])["rumination_intro"]["window"] == "late"
    assert "Atrasada · falhou" in page.html


def test_cycle_panel_refuses_everyone_outside_the_instance_organisation(tmp_path, monkeypatch):
    panel = Panel(tmp_path, monkeypatch)
    panel.tick(2, 0)
    http_error = sys.modules["fastapi"].HTTPException
    assert panel.routes.instance_cycle_dashboard.__defaults__[-1] is panel.middleware.require_org_admin

    for admin, instance_id, code in (
        (ADMIN_BETA, "client_alpha", 404),
        (ADMIN_ALPHA, "client_beta", 404),
        ({**ADMIN_ALPHA, "org_id": None}, "client_alpha", 404),
        ({**ADMIN_ALPHA, "role": "user"}, "client_alpha", 403),
    ):
        with pytest.raises(http_error) as refused:
            panel.open(admin, instance_id)
        assert refused.value.status_code == code
        assert "Alpha" not in str(refused.value.detail)
    assert panel.open(ADMIN_BETA, "client_beta").context["cycle"]["loop_status"] is None
