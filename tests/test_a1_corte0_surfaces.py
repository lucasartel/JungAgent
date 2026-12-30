"""A1: Will-phase redaction, legacy/MCP reconciliation, dashboard and probe (offline)."""
import argparse
import json
import sqlite3
import sys
import types

import pytest

from engines import interiority_assimilation as asm
from engines.circadian_interiority_bridge import ensure_schema
from tests.m2_transport_identity_support import _db, _register
from tests.test_circadian_interiority_bridge import _experience, _identity_manager, _phase_result
from tests.test_interiority_assimilation import INSTANCE, SECRET, Rig, _no_network, rig  # noqa: F401

WILL_TEXT = "WILL_DERIVED_TEXT_FROM_EXPERIENCE"


def _will_manager(db, monkeypatch, *, fed_cycle=None):
    """Will-phase manager whose engine returns derived text (no model call)."""
    manager = _identity_manager(db, monkeypatch)
    monkeypatch.setattr(manager, "_count_rows", lambda *_a, **_k: 0)
    ensure_schema(db)
    if fed_cycle is not None:  # ledger evidence that experiences reached a model this cycle
        db.conn.execute(
            "INSERT INTO interiority_assimilation_events "
            "(experience_id, agent_instance, consumer, state, cycle_id, updated_at) "
            "VALUES (1, ?, 'meta_consciousness', 'derived_linked', ?, 'now')",
            (INSTANCE, fed_cycle))
        db.conn.commit()

    class Will:
        def __init__(self, *_a, **_k):
            pass

        def refresh_cycle_state(self, **_kwargs):
            return {"id": 9, "status": "generated", "daily_text": WILL_TEXT,
                    "will_conflict": WILL_TEXT, "saber_score": 0.5}

    module = types.ModuleType("will_engine")
    module.WillEngine = Will
    monkeypatch.setitem(sys.modules, "will_engine", module)

    def proposals(result):
        result["raw_result"]["action_proposals"] = {
            "proposed_count": 1,
            "proposals": [{"id": 5, "title": WILL_TEXT, "body": WILL_TEXT}]}

    monkeypatch.setattr(manager, "_run_action_proposal_cycle", proposals)
    for name in ("_generate_integrative_self_snapshot", "_run_double_loop_metacognition",
                 "_run_epistemic_agency_essay"):
        monkeypatch.setattr(manager, name, lambda _result: None)
    monkeypatch.setitem(sys.modules, "engines.goal_manager", types.ModuleType("engines.goal_manager"))
    return manager


def _will_result(cycle):
    result = _phase_result(cycle)
    result["phase"] = "will"
    return result


def test_will_phase_fed_by_experiences_keeps_only_references(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _register(db, "admin", instance=INSTANCE)
    manager = _will_manager(db, monkeypatch, fed_cycle="cyc-fed")
    result = manager._run_will_phase(_will_result("cyc-fed"))

    assert WILL_TEXT not in json.dumps(result, default=str)  # raw_result, artifacts, summary
    assert result["raw_result"]["will_result"]["id"] == 9
    assert result["raw_result"]["will_result"]["redacted"]
    proposals = result["raw_result"]["action_proposals"]
    assert proposals == {"proposed_count": 1, "proposal_ids": [5], "redacted": "interiority_derived"}
    assert all("referencia" in a["summary"] for a in result["artifacts_created"])
    assert result["metrics"]["will_interiority_experiences_fed"] == 1
    assert "1 experiencia(s)" in result["output_summary"]


def test_will_phase_without_fed_experiences_is_unchanged(tmp_path, monkeypatch):
    db = _db(tmp_path)
    _register(db, "admin", instance=INSTANCE)
    manager = _will_manager(db, monkeypatch, fed_cycle="another-cycle")
    result = manager._run_will_phase(_will_result("cyc-clean"))
    assert result["raw_result"]["will_result"]["daily_text"] == WILL_TEXT
    assert result["output_summary"] == WILL_TEXT
    assert "will_interiority_experiences_fed" not in result["metrics"]


def test_identity_phase_reconciles_legacy_conversations_with_mcp_experiences(rig, monkeypatch):
    rig.experience(key="a")
    rig.experience(key="b")
    other_rel = _register(rig.db, "other", instance=INSTANCE)
    _experience(rig.db, instance=INSTANCE, user="other", relation=other_rel, key="x", content=SECRET + "_O")
    manager = _identity_manager(rig.db, monkeypatch, real_engines=True)
    result = manager._run_identity_phase(_phase_result("loop-1"))

    metrics = result["metrics"]
    assert metrics["conversations_processed"] == 0  # the legacy mechanism keeps its meaning
    assert metrics["mcp_experiences_scope_verified"] == 1
    assert metrics["mcp_experiences_total"] == 2  # the other Relation's experience is not counted
    assert metrics["mcp_experiences_derived_linked"] == 2
    assert metrics["mcp_experiences_admitted"] == 0
    reconciliation = result["raw_result"]["interiority_reconciliation"]
    assert reconciliation["legacy_conversations_processed"] == 0
    assert reconciliation["mcp_experiences"]["total"] == 2
    assert SECRET not in json.dumps(result, default=str)


def test_unverifiable_relation_reports_unverified_scope_not_zeros(tmp_path, monkeypatch):
    db = _db(tmp_path)  # no Relation registered for the admin
    manager = _identity_manager(db, monkeypatch)
    result = manager._run_identity_phase(_phase_result("loop-x"))
    assert result["metrics"]["mcp_experiences_scope_verified"] == 0
    assert not [k for k in result["metrics"] if k.startswith("mcp_experiences_") and k.endswith("total")]


def _dashboard_db(tmp_path, instance="agent_alpha"):
    db = _db(tmp_path)
    db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS organizations (org_id TEXT PRIMARY KEY);
        INSERT OR IGNORE INTO organizations VALUES ('org-alpha');
    """)
    db.register_agent_instance(instance_id=instance, display_name="Alpha", org_id="org-alpha")
    db.agent_instance = instance
    return db


def _identity_row(db, instance, relation, user):
    db.conn.execute(
        """INSERT INTO consciousness_loop_phase_results
           (agent_instance, cycle_id, phase, status, metrics_json, output_summary, completed_at,
            source_owner_relation, source_owner_participant)
           VALUES (?, '2026-12-30', 'identity', 'success', '{}', 'resumo privado',
                   '2026-12-30T01:00:00-03:00', ?, ?)""", (instance, relation, user))
    db.conn.commit()


def test_dashboard_shows_only_integer_counts_of_the_loops_own_relation(tmp_path):
    from core.db.instance_cycle_dashboard import read_instance_cycle

    db = _dashboard_db(tmp_path)
    mine = _register(db, "admin", instance="agent_alpha")
    other = _register(db, "other", instance="agent_alpha")
    _experience(db, instance="agent_alpha", user="admin", relation=mine, key="m1", content="PRIVATE_MINE")
    _experience(db, instance="agent_alpha", user="other", relation=other, key="o1", content="PRIVATE_OTHER")
    _experience(db, instance="agent_alpha", user="other", relation=other, key="o2", content="PRIVATE_OTHER2")
    _identity_row(db, "agent_alpha", mine, "admin")
    db.conn.execute("PRAGMA query_only = ON")  # the dashboard must stay read-only

    cycle = read_instance_cycle(db, "agent_alpha", org_id="org-alpha", is_master=False)
    counts = cycle["summary"]["mcp_experiences"]
    assert counts["total"] == 1 and counts["admitted"] == 1  # nothing from the other Relation
    assert all(isinstance(v, int) for v in counts.values())
    assert "PRIVATE" not in repr(cycle) and "resumo privado" not in repr(cycle)

    from pathlib import Path
    from types import SimpleNamespace

    from jinja2 import Environment, FileSystemLoader

    env = Environment(loader=FileSystemLoader(
        str(Path(__file__).resolve().parents[1] / "admin_web" / "templates")), autoescape=True)
    request = SimpleNamespace(url=SimpleNamespace(path="/admin/instances/agent_alpha/cycle"),
                              state=SimpleNamespace(admin={"role": "org_admin", "org_id": "org-alpha"}))
    html = env.get_template("dashboards/instance_cycle.html").render(
        {"request": request, "is_master_admin": False, "cycle": cycle})
    assert "Experiências MCP admitidas" in html and "PRIVATE" not in html


def test_dashboard_has_no_counts_without_a_verified_identity_owner(tmp_path):
    from core.db.instance_cycle_dashboard import read_instance_cycle

    db = _dashboard_db(tmp_path)
    mine = _register(db, "admin", instance="agent_alpha")
    _experience(db, instance="agent_alpha", user="admin", relation=mine, key="m1")
    assert read_instance_cycle(db, "agent_alpha", org_id="org-alpha", is_master=False)[
        "summary"]["mcp_experiences"] is None  # unavailable, never a fabricated zero
    _identity_row(db, "agent_alpha", "rel-forged", "admin")  # claimed owner that does not verify
    assert read_instance_cycle(db, "agent_alpha", org_id="org-alpha", is_master=False)[
        "summary"]["mcp_experiences"] is None


def test_dashboard_template_renders_the_reconciliation_line():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "admin_web" / "templates" / "dashboards"
              / "instance_cycle.html").read_text(encoding="utf-8")
    assert "if summary.mcp_experiences" in source
    for bucket in ("admitted", "eligible", "included_in_input", "processed", "derived_linked",
                   "legacy_unverified"):
        assert f"mcp_experiences.{bucket}" in source


def _probe_db(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE agent_meta_consciousness (
        id INTEGER PRIMARY KEY, user_id TEXT, cycle_id TEXT, phase TEXT, status TEXT,
        dominant_form TEXT, emergent_shift TEXT, dominant_gravity TEXT, blind_spot TEXT,
        integration_note TEXT, internal_questions_json TEXT, trigger_source TEXT,
        created_at TEXT, agent_instance TEXT, relation_id TEXT)""")
    rows = [(1, "admin", "c1", "identity", "generated", "f", "e", "g", "b", "SENSITIVE_NOTE", "[]",
             "t", "2026-12-30", "jung_v1", "rel-1"),
            (2, "admin", "c0", "identity", "generated", "f", "e", "g", "b", "OLD", "[]",
             "t", "2026-12-29", "jung_v1", None),
            (3, "admin", "c1", "identity", "generated", "f", "e", "g", "b", "ELSEWHERE", "[]",
             "t", "2026-12-30", "jung_other", "rel-9")]
    conn.executemany("INSERT INTO agent_meta_consciousness VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def _args(**kwargs):
    base = dict(user_id="admin", agent_instance="jung_v1", relation_id=None, scope_kind="global", limit=10)
    base.update(kwargs)
    return argparse.Namespace(**base)


def test_probe_global_scope_reports_withheld_count_without_exposing_rows(tmp_path):
    from scripts.remote_db_probe import connect_read_only, query_meta

    path = tmp_path / "probe.db"
    _probe_db(path)
    conn = connect_read_only(str(path))
    try:
        out = query_meta(conn.cursor(), _args())
        assert [r["id"] for r in out["rows"]] == [2]  # global scope is not widened
        assert out["relation_scoped_readings_withheld"] == 1  # only this instance's, a count
        assert "--scope-kind relation" in out["scope_hint"]
        assert "SENSITIVE_NOTE" not in json.dumps(out, default=str)
        with pytest.raises(sqlite3.OperationalError):  # the probe connection is read-only
            conn.execute("DELETE FROM agent_meta_consciousness")
    finally:
        conn.close()


def test_probe_relation_scope_is_unchanged_and_has_no_withheld_hint(tmp_path):
    from scripts.remote_db_probe import connect_read_only, query_meta

    path = tmp_path / "probe.db"
    _probe_db(path)
    conn = connect_read_only(str(path))
    try:
        out = query_meta(conn.cursor(), _args(scope_kind="relation", relation_id="rel-1"))
        assert [r["id"] for r in out["rows"]] == [1]
        assert "relation_scoped_readings_withheld" not in out and "scope_hint" not in out
        other = query_meta(conn.cursor(), _args(scope_kind="relation", relation_id="rel-9"))
        assert other["rows"] == []  # a Relation of another instance never leaks
    finally:
        conn.close()
