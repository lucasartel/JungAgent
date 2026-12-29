import json
import sys
import types

import pytest

from tests.m2_transport_identity_support import _db, _register


def _experience(db, *, instance, user, relation, key, content="private synthetic fact"):
    from core.db.interiority_store import ensure_schema

    ensure_schema(db)
    now = "2026-12-19T00:00:00+00:00"
    with db.conn:
        db.conn.execute("""INSERT INTO interiority_experiences
            (agent_instance,user_id,origin_relation_id,origin_class,idempotency_key,
             content,source_refs_json,anchor_support_json,lifecycle_state,created_at,updated_at)
            VALUES (?,?,?,'authorized',?,?, '[]','{}','admitted',?,?)""",
            (instance,user,relation,key,content,now,now))
    return db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_bridge_reads_only_admin_relation_for_each_instance(tmp_path):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    rel_v1 = _register(db, "admin", instance="jung_v1")
    rel_open = _register(db, "admin", instance="jung_openbot")
    v1_id = _experience(db, instance="jung_v1", user="admin", relation=rel_v1, key="v1")
    open_id = _experience(db, instance="jung_openbot", user="admin", relation=rel_open, key="open")
    assert [x["id"] for x in fetch_pending_for_loop(db, agent_instance="jung_v1", relation_id=rel_v1, admin_user_id="admin")] == [v1_id]
    assert [x["id"] for x in fetch_pending_for_loop(db, agent_instance="jung_openbot", relation_id=rel_open, admin_user_id="admin")] == [open_id]


def test_bridge_excludes_other_user_and_relation(tmp_path):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    admin_rel = _register(db, "admin", instance="jung_v1")
    user_rel = _register(db, "other", instance="jung_v1")
    admin_id = _experience(db, instance="jung_v1", user="admin", relation=admin_rel, key="admin")
    _experience(db, instance="jung_v1", user="other", relation=user_rel, key="other")
    rows = fetch_pending_for_loop(db, agent_instance="jung_v1", relation_id=admin_rel, admin_user_id="admin")
    assert [row["id"] for row in rows] == [admin_id]


def test_bridge_marks_once_and_returns_empty_when_consumed(tmp_path):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop, mark_consumed

    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    eid = _experience(db, instance="jung_v1", user="admin", relation=relation, key="once")
    args = dict(agent_instance="jung_v1", relation_id=relation, admin_user_id="admin")
    mark_consumed(db, agent_instance="jung_v1", experience_ids=[eid])
    assert fetch_pending_for_loop(db, **args) == []


def test_bridge_empty_when_no_new_experience_and_logs_no_content(tmp_path, caplog):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    assert fetch_pending_for_loop(db, agent_instance="jung_v1", relation_id=relation, admin_user_id="admin") == []
    assert "private synthetic fact" not in caplog.text


def _identity_manager(db, monkeypatch, *, consolidation_success=True, observed_states=None,
                      real_engines=False):
    """Build an offline identity-phase manager with deterministic collaborators."""
    from consciousness_loop import ConsciousnessLoopManager

    async def consolidate(**_kwargs):
        return {
            "success": consolidation_success,
            "status": "no_conversations" if consolidation_success else "failed",
            "processed_count": 0,
            "elements_total": 0,
            "total_conversations": 0,
            "errors": [] if consolidation_success else ["synthetic_failure"],
        }

    consolidation_module = types.ModuleType("agent_identity_consolidation_job")
    consolidation_module.run_agent_identity_consolidation = consolidate
    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", consolidation_module)

    class Builder:
        def __init__(self, *_args, **_kwargs):
            pass

        def build_current_mind_state(self, **_kwargs):
            return {"current_phase": "synthetic"}

    class MetaEngine:
        def __init__(self, *_args, **_kwargs):
            pass

        def generate_cycle_reading(self, **kwargs):
            if observed_states is not None:
                observed_states.append(dict(kwargs["current_state"]))
            return {"id": 1, "internal_questions": [], "integration_note": "ok"}

    class WillEngine:
        def __init__(self, *_args, **_kwargs):
            pass

        def refresh_cycle_state(self, **kwargs):
            if observed_states is not None:
                observed_states.append(dict(kwargs["current_state"]))
            return {"id": 2, "daily_text": "ok", "dominant_will": "synthetic"}

    replacements = [("agent_identity_context_builder", "AgentIdentityContextBuilder", Builder)]
    if not real_engines:
        replacements += [
            ("agent_meta_consciousness", "AgentMetaConsciousnessEngine", MetaEngine),
            ("will_engine", "WillEngine", WillEngine),
        ]
    for module_name, symbol, replacement in replacements:
        module = types.ModuleType(module_name)
        setattr(module, symbol, replacement)
        monkeypatch.setitem(sys.modules, module_name, module)

    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = db
    manager.agent_instance = "jung_v1"
    manager.admin_user_id = "admin"
    monkeypatch.setattr(manager, "_promote_from_placeholder", lambda _result: None)
    monkeypatch.setattr(manager, "_count_rows", lambda _table: 0)
    monkeypatch.setattr(manager, "_inject_working_memory_context", lambda _result, state: state)
    monkeypatch.setattr(manager, "_refresh_relational_state_snapshot", lambda _result: None)
    return manager


def _phase_result(cycle_id):
    return {
        "cycle_id": cycle_id, "phase": "identity", "status": "running",
        "raw_result": {}, "metrics": {}, "warnings": [], "errors": [],
        "artifacts_created": [], "started_at": "2026-12-19T00:00:00+00:00",
    }


def test_identity_phase_without_assimilation_proof_does_not_mark_consumed(tmp_path, monkeypatch, caplog):
    """Engines that ignore the experience (as the old mocks did) prove nothing."""
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    eid = _experience(
        db, instance="jung_v1", user="admin", relation=relation,
        key="identity-phase", content="SYNTHETIC_PRIVATE_BRIDGE_MARKER",
    )
    observed = []
    manager = _identity_manager(db, monkeypatch, observed_states=observed)

    first = manager._run_identity_phase(_phase_result("first"))
    second = manager._run_identity_phase(_phase_result("second"))

    assert first["status"] == "running" and second["status"] == "running"
    # The state carries candidate ids only; content is re-read by each engine.
    assert observed[0]["interiority_experience_ids"] == [eid]
    assert "interiority_experiences" not in observed[0]
    assert "interiority_experience_ids" not in first["raw_result"]["current_mind_state"]
    assert "SYNTHETIC_PRIVATE_BRIDGE_MARKER" not in json.dumps(first["raw_result"], default=str)
    assert first["metrics"]["interiority_experiences_derived_linked"] == 0
    assert "interiority_experiences_not_fully_assimilated" in first["warnings"]
    assert [row["id"] for row in fetch_pending_for_loop(
        db, agent_instance="jung_v1", relation_id=relation, admin_user_id="admin")] == [eid]
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_loop_feed_state").fetchone()[0] == 0
    assert "SYNTHETIC_PRIVATE_BRIDGE_MARKER" not in caplog.text


def test_identity_phase_failure_leaves_experience_unconsumed_and_empty_feed_is_unchanged(tmp_path, monkeypatch):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    _experience(db, instance="jung_v1", user="admin", relation=relation, key="failed-phase")
    manager = _identity_manager(db, monkeypatch, consolidation_success=False)
    result = manager._run_identity_phase(_phase_result("failed"))
    assert result["status"] == "failed"
    assert fetch_pending_for_loop(
        db, agent_instance="jung_v1", relation_id=relation, admin_user_id="admin"
    )

    empty_path = tmp_path / "empty"
    empty_path.mkdir()
    clean_db = _db(empty_path)
    clean_relation = _register(clean_db, "admin", instance="jung_v1")
    observed = []
    clean_manager = _identity_manager(clean_db, monkeypatch, observed_states=observed)
    clean_result = clean_manager._run_identity_phase(_phase_result("empty"))
    assert clean_result["status"] == "running"
    assert all("interiority_experiences" not in state for state in observed)
