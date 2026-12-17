"""Read-only circadian dashboard coverage with synthetic instance data."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from core.db.instance_cycle_dashboard import list_cycle_instances, read_instance_cycle
from tests.m2_transport_identity_support import _db

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "admin_web" / "templates"


def test_dashboard_limits_rows_and_fields_to_registered_instance(tmp_path):
    db = _db(tmp_path)
    db.conn.executescript("""
        CREATE TABLE organizations (org_id TEXT PRIMARY KEY);
        INSERT INTO organizations VALUES ('org-alpha'), ('org-beta');
    """)
    db.register_agent_instance(instance_id="agent_alpha", display_name="Alpha", org_id="org-alpha")
    db.register_agent_instance(instance_id="agent_beta", display_name="Beta", org_id="org-beta")
    db.register_agent_instance(instance_id="agent_empty", display_name="Empty", org_id="org-alpha")
    db.register_agent_instance(instance_id="agent_unowned", display_name="Unowned")

    db.conn.execute(
        """
        INSERT INTO consciousness_loop_state
            (agent_instance, cycle_id, current_phase, next_phase, phase_deadline_at, last_cycle_completed_at, notes)
        VALUES ('agent_alpha', '2026-12-16', 'dream', 'identity',
                '2026-12-16T02:00:00-03:00', '2026-12-15T22:00:00-03:00', 'private state')
        """
    )
    db.conn.executemany(
        """
        INSERT INTO consciousness_loop_phase_results
            (agent_instance, cycle_id, phase, status, metrics_json, output_summary, completed_at)
        VALUES (?, '2026-12-16', ?, ?, ?, 'private summary', '2026-12-16T01:00:00-03:00')
        """,
        [
            ("agent_alpha", "dream", "success", "{}"),
            ("agent_alpha", "dream", "failed", "{"),
            ("agent_alpha", "will", "success", '{"phase_placeholder": 1}'),
            ("agent_beta", "dream", "partial_success", "{}"),
            ("agent_unowned", "dream", "success", "{}"),
        ],
    )
    db.conn.commit()

    db.conn.execute("PRAGMA query_only = ON")
    options = {"org_id": "org-alpha", "is_master": False}
    now = datetime(2026, 12, 16, 5, 6, tzinfo=timezone.utc)

    alpha = read_instance_cycle(db, "agent_alpha", now=now, **options)
    assert alpha["current_phase"] == "dream"
    assert alpha["next_phase"] == "identity"
    assert alpha["phase_deadline_at"] == "16/12/2026 02:00 UTC-0300"
    assert alpha["last_cycle_completed_at"] == "15/12/2026 22:00 UTC-0300"
    assert alpha["overdue"]
    assert not read_instance_cycle(
        db, "agent_alpha", now=now.replace(minute=4), **options
    )["overdue"]
    assert len(alpha["phases"]) == 8
    assert {phase["phase"]: phase["status"] for phase in alpha["phases"]} == {
        "dream": "failed", "identity": None, "rumination_intro": None,
        "world": None, "work": None, "hobby": None, "rumination_extro": None,
        "will": "placeholder",
    }
    assert "private" not in repr(alpha)

    assert read_instance_cycle(db, "agent_beta", **options) is None
    assert read_instance_cycle(db, "agent_unowned", **options) is None
    assert read_instance_cycle(db, "unknown", **options) is None
    assert read_instance_cycle(db, "agent_unowned", org_id=None, is_master=False) is None
    assert read_instance_cycle(
        db, "agent_beta", org_id=None, is_master=True
    )["phases"][0]["status"] == "partial_success"
    empty = read_instance_cycle(db, "agent_empty", **options)
    assert empty["loop_status"] is None
    assert not empty["overdue"]
    assert all(phase["status"] is None for phase in empty["phases"])

    assert [item["instance_id"] for item in list_cycle_instances(db, org_id="org-alpha")] == [
        "agent_alpha", "agent_empty",
    ]
    assert list_cycle_instances(db, org_id=None) == []

    template_source = (TEMPLATES_DIR / "dashboards" / "instance_cycle.html").read_text(encoding="utf-8")
    assert '<dt>Última virada registrada</dt><dd>{{ cycle.last_cycle_completed_at or "—" }}</dd>' in template_source
    assert "Último ciclo completo" not in template_source
    assert '"failed": "Falhou"' in template_source
    assert '"Sem registro"' in template_source

    try:
        from jinja2 import Environment, FileSystemLoader
    except ImportError:
        Environment = None
        FileSystemLoader = None

    if Environment is not None and FileSystemLoader is not None:
        env = Environment(loader=FileSystemLoader(str(TEMPLATES_DIR)), autoescape=True)
        request = SimpleNamespace(
            url=SimpleNamespace(path="/admin/instances/agent_alpha/cycle"),
            state=SimpleNamespace(admin={"role": "org_admin", "org_id": "org-alpha"}),
        )
        html = env.get_template("dashboards/instance_cycle.html").render({
            "request": request,
            "is_master_admin": False,
            "cycle": alpha,
        })
        assert "<dt>Última virada registrada</dt><dd>15/12/2026 22:00 UTC-0300</dd>" in html
        assert "Último ciclo completo" not in html
        assert "<td>Falhou</td>" in html
        assert html.count("<td>Sem registro</td>") == 6
