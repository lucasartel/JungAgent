"""Regressao de agregados de cockpit e identidade M2, sem efeitos externos."""
import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    openai_stub = type(sys)("openai")
    openai_stub.OpenAI = object
    sys.modules["openai"] = openai_stub

from core.db.processing_queue import AggregateStatsScope
from core.db import cockpit_identity_aggregates as agg


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    schemas = {
        "work_briefs": "status TEXT",
        "work_approval_tickets": "status TEXT",
        "work_artifacts": "status TEXT",
        "rumination_fragments": "user_id TEXT",
        "rumination_tensions": "user_id TEXT, status TEXT",
        "rumination_insights": "user_id TEXT, status TEXT",
        "agent_hobby_artifacts": "user_id TEXT, provider TEXT, status TEXT",
        "agent_identity_core": "is_current INT, certainty REAL, stability_score REAL",
        "agent_identity_contradictions": "status TEXT, tension_level REAL",
        "agent_possible_selves": "status TEXT, self_type TEXT",
        "agent_narrative_chapters": "chapter TEXT",
        "agent_relational_identity": "is_current INT",
        "agent_agency_memory": "agency_type TEXT",
    }
    for table, columns in schemas.items():
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, agent_instance TEXT, origin_class TEXT, relation_id TEXT, origin_relation_id TEXT, {columns})")
    db = SimpleNamespace(conn=conn, agent_instance="instance-a")
    return db


@pytest.fixture
def internal_scope(monkeypatch):
    calls = []
    monkeypatch.setattr(agg, "resolve_internal_stats_scope", lambda db, **kw: calls.append(("internal", kw)) or AggregateStatsScope("instance-a"))
    monkeypatch.setattr(agg, "resolve_stats_scope", lambda db, **kw: calls.append(("participant", kw)) or AggregateStatsScope("instance-a"))
    return calls


def test_cockpit_counts_only_bound_instance_and_never_legacy(monkeypatch, internal_scope):
    db = _db()
    db.conn.executemany("INSERT INTO work_briefs(agent_instance,origin_class,status) VALUES (?,?,?)", [
        ("instance-a", "instance_global", "queued"),
        ("instance-a", "legacy_unscoped", "queued"),
        ("instance-b", "instance_global", "queued"), (None, "legacy_unscoped", "queued")])
    result = agg.internal_cockpit_stats(db)
    assert result["available"] is True
    assert result["counts"]["work_pending_briefs"] == 1
    assert result["legacy_unscoped"] is None and result["text_free"] is True
    assert internal_scope == [("internal", {"bound_instance": None})]
    assert "None" not in json.dumps(result)


def test_participant_and_internal_interfaces_are_separate(internal_scope):
    db = _db()
    assert agg.internal_cockpit_stats(db)["available"]
    assert agg.cockpit_stats(db, participant_user_id="participant")["available"]
    assert internal_scope[0][0] == "internal"
    assert internal_scope[1][0] == "participant"


def test_public_surfaces_require_participant_and_validate_instance_claim():
    db = _db()
    for public in (agg.cockpit_stats, agg.identity_stats):
        result = public(db)
        assert result["available"] is False
        assert result["reason"] == "relation_scope_required_for_production"
        mismatch = public(db, agent_instance="another-instance")
        assert mismatch["available"] is False
        assert mismatch["reason"] == "agent_instance_authentication_mismatch"


def test_divergent_instance_claim_is_refused_with_stable_reason(monkeypatch):
    db = _db()
    def refuse(*args, **kwargs):
        raise ValueError("agent_instance_authentication_mismatch")
    monkeypatch.setattr(agg, "resolve_stats_scope", refuse)
    result = agg.cockpit_stats(db, agent_instance="instance-b")
    assert result["available"] is False
    assert result["reason"] == "agent_instance_authentication_mismatch"
    assert result["legacy_unscoped"] is None


def test_missing_scope_schema_is_fail_closed_and_exception_text_is_hidden(monkeypatch, internal_scope):
    db = _db()
    db.conn.execute("DROP TABLE work_briefs")
    result = agg.internal_cockpit_stats(db)
    assert result["available"] is False
    assert result["reason"] == "cockpit_identity_scope_column_missing"
    assert "no such table" not in json.dumps(result)
    assert result["counts"] == {}


def test_identity_stats_keeps_legacy_dashboard_keys_and_audit_envelope(internal_scope):
    db = _db()
    db.conn.execute("INSERT INTO agent_identity_core(agent_instance,is_current,certainty,stability_score) VALUES ('instance-a',1,.7,.8)")
    db.conn.execute("INSERT INTO agent_possible_selves(agent_instance,status,self_type) VALUES ('instance-a','active','PRIVATE-CATEGORY-MARKER')")
    result = agg.internal_identity_stats(db)
    assert result["available"] is True
    stats = result["counts"]
    assert stats["nuclear_count"] == 1
    assert stats["contradictions_active"] == 0
    assert stats["possible_selves_by_type"] == {"other": 1}
    assert "PRIVATE-CATEGORY-MARKER" not in json.dumps(result)
    assert result["legacy_unscoped"] is None and result["text_free"] is True


def test_relation_scope_counts_participant_owned_rumination_rows(internal_scope, monkeypatch):
    db = _db()
    monkeypatch.setattr(agg, "resolve_stats_scope", lambda db, **kw: AggregateStatsScope("instance-a", "relation", "rel-a"))
    db.conn.execute("INSERT INTO rumination_fragments(agent_instance, relation_id, user_id) VALUES ('instance-a','rel-a','participant')")
    result = agg.cockpit_stats(db, participant_user_id="participant", relation_id="rel-a")
    assert result["available"] is True
    assert result["counts"]["rumination_fragments"] == 1


def test_real_hybrid_schema_allows_cockpit_before_lazy_rumination_tables():
    import sqlite3
    from core.database import HybridDatabaseManager

    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:")
    db.conn.row_factory = sqlite3.Row
    import threading
    db._lock = threading.RLock()
    db._init_sqlite_schema()
    result = agg.internal_cockpit_stats(db, bound_instance="test_jung_ci")
    assert result["available"] is True
    assert result["counts"]["work_pending_briefs"] == 0
    assert result["counts"]["rumination_fragments"] == 0
    assert result["counts"]["artifact_count"] == 0
    identity = agg.internal_identity_stats(db, bound_instance="test_jung_ci")
    assert identity["available"] is False
    assert identity["reason"] == "cockpit_identity_scope_column_missing"
    db.conn.close()


def test_legacy_identity_builder_surface_and_art_dashboard_keep_contract(monkeypatch, internal_scope):
    from agent_identity_context_builder import AgentIdentityContextBuilder
    import instance_dashboard

    db = _db()
    db.conn.execute("INSERT INTO agent_identity_core(agent_instance,is_current,certainty,stability_score) VALUES ('instance-a',1,.7,.8)")
    db.conn.execute("INSERT INTO agent_possible_selves(agent_instance,status,self_type) VALUES ('instance-a','active','PRIVATE-CATEGORY-MARKER')")
    stats = AgentIdentityContextBuilder(db).get_identity_stats()
    assert stats["nuclear_count"] == 1
    assert stats["aggregate"]["available"] is True
    assert stats["possible_selves_by_type"] == {"other": 1}
    assert "PRIVATE-CATEGORY-MARKER" not in json.dumps(stats)

    envelope = {"available": True, "agent_instance": "instance-a", "counts": {"artifact_count": 3}, "legacy_unscoped": None, "text_free": True}
    monkeypatch.setattr(instance_dashboard, "_cockpit_aggregate", lambda _db: envelope)
    monkeypatch.setattr(instance_dashboard, "_safe_world_state", lambda: {})
    monkeypatch.setattr(instance_dashboard, "get_latest_artifacts", lambda _db, limit=12, aggregate=None: [])
    monkeypatch.setattr(instance_dashboard, "_fetch_all", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(instance_dashboard, "get_latest_loop_state", lambda _db: {})
    payload = instance_dashboard.get_art_dashboard_payload(db)
    assert payload["artifact_count"] == 3
    assert payload["cockpit_aggregate"] == envelope


def test_artifact_reader_uses_server_resolved_instance_and_quarantines_legacy():
    import instance_dashboard

    db = _db()
    for column in ("title", "cycle_id", "summary", "image_prompt", "image_url", "critique_summary", "evaluation_model", "created_at"):
        db.conn.execute(f"ALTER TABLE agent_hobby_artifacts ADD COLUMN {column} TEXT")
    db.conn.executemany(
        "INSERT INTO agent_hobby_artifacts(agent_instance, origin_class, user_id, title) VALUES (?,?,?,?)",
        [
            ("instance-a", "instance_global", "test_admin_ci", "in-scope"),
            ("instance-b", "instance_global", "test_admin_ci", "other-instance"),
            ("instance-a", "legacy_unscoped", "test_admin_ci", "legacy"),
        ],
    )
    rows = instance_dashboard.get_latest_artifacts(
        db,
        aggregate={"available": True, "agent_instance": "instance-a"},
    )
    assert [row["title"] for row in rows] == ["in-scope"]
