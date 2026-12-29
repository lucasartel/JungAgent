"""Evidence recorded at phase boundaries must have actually been consumed."""
import sys
import sqlite3
import types

import pytest

from consciousness_loop import ConsciousnessLoopManager
from core.db.knowledge_question_anchors import verify_anchor_support


def _result(phase):
    return {"phase": phase, "cycle_id": "synthetic", "trigger_source": "test",
            "status": "success", "metrics": {}, "warnings": [], "errors": [],
            "raw_result": {}, "artifacts_created": [], "source_refs": None}


def test_world_records_gap_that_was_part_of_the_result(monkeypatch):
    module = types.ModuleType("will_engine")
    module.load_latest_will_state = lambda *_args, **_kwargs: None
    monkeypatch.setitem(sys.modules, "will_engine", module)
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = object()
    manager.admin_user_id = "alice"
    manager.agent_instance = "instance"
    manager._promote_from_placeholder = lambda _: None
    manager._record_virtual_artifact = lambda *_args, **_kwargs: None
    manager._world_fetcher = lambda: types.SimpleNamespace(
        get_world_state=lambda **_: {"knowledge_gap": {"knowledge_gap_id": 31}, "dominant_tensions": []}
    )
    result = manager._run_world_phase(_result("world"))
    assert result["source_refs"] == ["knowledge_gap#31"]
    assert not result.get("source_refs_complete")


def test_world_records_consumed_will_state_without_confusing_will_expression(monkeypatch):
    module = types.ModuleType("will_engine")
    module.load_latest_will_state = lambda *_args, **_kwargs: {"id": 7}
    monkeypatch.setitem(sys.modules, "will_engine", module)
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = object()
    manager.admin_user_id = "alice"
    manager.agent_instance = "instance"
    manager._promote_from_placeholder = lambda _: None
    manager._record_virtual_artifact = lambda *_args, **_kwargs: None
    manager._world_fetcher = lambda: types.SimpleNamespace(
        get_world_state=lambda **_: {"dominant_tensions": []}
    )
    result = manager._run_world_phase(_result("world"))
    assert result["source_refs"] == ["will_state#7"]
    assert not result.get("source_refs_complete")


def test_will_state_scope_and_unknown_lineage_fail_closed():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE agent_will_states (id INTEGER, user_id TEXT, agent_instance TEXT, relation_id TEXT)")
    conn.execute("INSERT INTO agent_will_states VALUES (1, 'alice', 'a', 'alice-relation')")
    db = types.SimpleNamespace(conn=conn)
    def verdict(instance, relation, participant):
        return verify_anchor_support(
            db, ["will_state#1"], agent_instance=instance, relation_id=relation,
            participant_user_id=participant, read_only=True,
        )["refs"]["will_state#1"]
    assert verdict("a", "alice-relation", "alice") == "unverifiable"
    assert verdict("a", "bob-relation", "alice") == "unauthorized"
    assert verdict("b", "alice-relation", "alice") == "unauthorized"
    assert verdict("a", "alice-relation", "bob") == "unauthorized"
    from core.db.interiority_anchor_eval import anchor_valid_sql, evaluate_anchor_row_valid
    exp = {"agent_instance": "a", "origin_relation_id": "alice-relation", "user_id": "alice"}
    assert evaluate_anchor_row_valid(conn.cursor(), exp_row=exp, table="agent_will_states", row_id=1, has_corrections=False) == 0
    sql = anchor_valid_sql("agent_will_states", {"agent_instance", "relation_id"}, alias="a", has_corrections=False)
    assert conn.execute(f"SELECT {sql} FROM agent_will_states AS a WHERE id=1").fetchone()[0] == 0


@pytest.mark.parametrize("instance,relation,participant,expected", [
    ("a", "alice-relation", "alice", "unverifiable"),
    ("b", "alice-relation", "alice", "unauthorized"),
    ("a", "bob-relation", "alice", "unauthorized"),
    ("a", "alice-relation", "bob", "unauthorized"),
])
def test_will_state_verdict_equivalence(instance, relation, participant, expected):
    from core.db.interiority_anchor_eval import anchor_valid_sql, evaluate_anchor_row_valid

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE agent_will_states (id INTEGER, user_id TEXT, agent_instance TEXT, relation_id TEXT)")
    conn.execute("INSERT INTO agent_will_states VALUES (1, 'alice', 'a', 'alice-relation')")
    db = types.SimpleNamespace(conn=conn)
    actual = verify_anchor_support(db, ["will_state#1"], agent_instance=instance,
        relation_id=relation, participant_user_id=participant, read_only=True)["refs"]["will_state#1"]
    assert actual == expected
    exp = {"agent_instance": instance, "origin_relation_id": relation, "user_id": participant}
    valid_python = evaluate_anchor_row_valid(conn.cursor(), exp_row=exp, table="agent_will_states",
        row_id=1, has_corrections=False)
    sql = anchor_valid_sql("agent_will_states", {"agent_instance", "relation_id"},
        alias="a", has_corrections=False)
    valid_sql = conn.execute(f"SELECT {sql} FROM agent_will_states AS a WHERE id=1").fetchone()[0]
    assert valid_python == valid_sql == int(actual == "verified")


def test_work_records_existing_ticket_not_new_output(monkeypatch):
    module = types.ModuleType("work")
    module.WorkEngine = lambda _: types.SimpleNamespace(run_work_phase=lambda **_: {
        "success": True, "metrics": {"ticket_ids": [10, 11], "new_ticket_ids": [11]},
        "artifacts": [], "warnings": [], "errors": [], "output_summary": "synthetic",
    })
    monkeypatch.setitem(sys.modules, "work", module)
    scheduler = types.ModuleType("engines.work_scheduler")
    scheduler.WorkScheduler = lambda _: types.SimpleNamespace(
        plan_for_phase=lambda **_: {}, get_pulse_awareness=lambda **_: {},
    )
    monkeypatch.setitem(sys.modules, "engines.work_scheduler", scheduler)
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = object()
    manager._promote_from_placeholder = lambda _: None
    manager._get_phase_pulse_count = lambda _: 1
    manager._get_phase_window_minutes = lambda _: 60
    manager._count_phase_pulses_executed = lambda **_: 0
    result = manager._run_work_phase(_result("work"))
    assert result["source_refs"] == ["work_ticket#10"]
    assert not result.get("source_refs_complete")


def test_hobby_with_no_seed_persists_explicit_empty_reason():
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = object()
    manager._promote_from_placeholder = lambda _: None
    manager._world_fetcher = lambda: types.SimpleNamespace(get_world_state=lambda **_: {"hobby_seeds": []})
    manager._inject_working_memory_context = lambda _result, payload: payload
    result = manager._run_hobby_phase(_result("hobby"))
    assert result["source_refs"] == []
    assert result["source_empty_reason"] == {"code": "no_world_hobby_seeds"}
    assert result["source_refs_complete"] == 1
    assert "source_owner_relation" not in result


def test_hobby_binds_producer_to_the_loop_instance(monkeypatch):
    """The database default must not replace the executing loop's instance."""
    captured = {}

    class Engine:
        def __init__(self, db, *, agent_instance):
            captured["instance"] = agent_instance
            self.last_phase_source_refs = None

        def _query_scope(self, user_id):
            return types.SimpleNamespace(require_production=lambda: types.SimpleNamespace(relation_id=None))

        def generate_cycle_art(self, **kwargs):
            return {"success": True, "title": "test"}

    monkeypatch.setitem(sys.modules, "hobby_art_engine", types.SimpleNamespace(HobbyArtEngine=Engine))
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = types.SimpleNamespace(agent_instance="different-instance")
    manager.agent_instance = "loop-instance"
    manager.admin_user_id = "alice"
    manager._promote_from_placeholder = lambda _: None
    manager._record_virtual_artifact = lambda *_args, **_kwargs: None
    manager._world_fetcher = lambda: types.SimpleNamespace(
        get_world_state=lambda **_: {"hobby_seeds": ["synthetic"]}
    )
    manager._inject_working_memory_context = lambda _result, payload: payload
    manager._run_hobby_phase(_result("hobby"))
    assert captured["instance"] == "loop-instance"


def test_hobby_records_only_a_will_state_that_contributed_content(monkeypatch):
    from hobby_art_engine import HobbyArtEngine

    engine = HobbyArtEngine(types.SimpleNamespace(agent_instance="instance"))
    monkeypatch.setattr(engine, "_latest_dream", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(engine, "_latest_rumination", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(engine, "_recent_conversations", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(engine, "_latest_will", lambda *_args, **_kwargs: {"id": 17, "daily_text": "synthetic"})
    payload = engine._build_inspirations("alice", "cycle", {})
    assert payload["will"]["daily_text"] == "synthetic"
    assert engine.last_phase_source_refs == ["will_state#17"]
    monkeypatch.setattr(engine, "_latest_will", lambda *_args, **_kwargs: {"id": 18})
    engine._build_inspirations("alice", "cycle", {})
    assert engine.last_phase_source_refs == []
