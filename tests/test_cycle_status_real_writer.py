"""cycle.status and context.retrieve driven by the real phase writer."""
import pytest

from consciousness_loop import ConsciousnessLoopManager
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _issued, _register
from tests.test_m3_mcp_adapter import _setup


def _manager(db):
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db, manager.agent_instance, manager.admin_user_id = db, _INSTANCE_A, "alice"
    return manager


def _save(manager, phase, *, status="success", refs=None, complete=None):
    """Persist through the real writer; ownership is never set by hand.

    ``complete`` stands for a producer that proved it enumerated every input;
    no production producer does so yet, so the default leaves it unset."""
    result = {"cycle_id": "synthetic", "phase": phase, "trigger_name": "test",
              "trigger_source": "test", "status": status, "started_at": "now",
              "completed_at": "now", "duration_ms": 1, "input_summary": "",
              "output_summary": f"{phase} summary", "artifacts_created": [],
              "warnings": [], "errors": [], "metrics": {}, "raw_result": {},
              "source_refs": refs}
    if complete is not None:
        result["source_refs_complete"] = complete
    return manager._save_phase_result(result, register_post_commit=False)


def _phase_items(adapter, claims, phase_id):
    return [item for item in adapter.call("context.retrieve", claims)["items"]
            if item.get("item_kind") == "cycle_phase" and item.get("item_id") == phase_id]


def _state(adapter, phase):
    return adapter.call("cycle.status")["phases"][phase]


def test_real_writer_owner_can_read_result_and_other_relation_cannot(tmp_path):
    db, relation, conversation, _, circuit, adapter, claims = _setup(tmp_path)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    bob_conversation = _conversation(db, bob, instance=_INSTANCE_A, user="bob")
    bob_adapter = InteriorityMCPAdapter(db, circuit, _issued(db, "bob", bob)["secret"])
    bob_claims = {**claims, "participant_user_id": "bob", "relation_id": bob}
    manager = _manager(db)
    partial_id = _save(manager, "identity", refs=[f"conversation#{conversation}"])
    # Partial tracking (strict mode): owned and visible as held back, never read.
    assert _phase_items(adapter, claims, partial_id) == []
    assert _state(adapter, "identity") == {"state": "withheld", "reason_code": "incomplete_provenance"}
    assert _state(bob_adapter, "identity") == {"state": "not_run"}
    phase_id = _save(manager, "identity", refs=[f"conversation#{conversation}"], complete=1)
    owner = db.conn.execute(
        "SELECT source_owner_relation, source_owner_participant FROM consciousness_loop_phase_results WHERE id=?",
        (phase_id,)).fetchone()
    assert tuple(owner) == (relation, "alice")
    assert [item["content"] for item in _phase_items(adapter, claims, phase_id)] == ["identity summary"]
    assert _state(adapter, "identity") == {
        "state": "available", "source_refs": [f"conversation#{conversation}"]}
    assert _phase_items(bob_adapter, bob_claims, phase_id) == []
    assert _state(bob_adapter, "identity") == {"state": "not_run"}
    # A source the owner cannot reach never authorizes the result.
    other_id = _save(manager, "identity", refs=[f"conversation#{bob_conversation}"], complete=1)
    assert _phase_items(adapter, claims, other_id) == []
    assert _state(adapter, "identity") == {"state": "withheld", "reason_code": "anchor_unsupported"}
    assert _state(bob_adapter, "identity") == {"state": "not_run"}


def test_real_writer_latest_execution_decides_the_state(tmp_path):
    db, _, conversation, _, _, adapter, _ = _setup(tmp_path)
    manager = _manager(db)
    ref = [f"conversation#{conversation}"]
    _save(manager, "will", status="failed")
    assert _state(adapter, "will") == {"state": "failed"}
    _save(manager, "will", refs=ref)
    assert _state(adapter, "will") == {"state": "withheld", "reason_code": "incomplete_provenance"}
    _save(manager, "will", refs=ref, complete=1)
    assert _state(adapter, "will") == {"state": "available", "source_refs": ref}
    _save(manager, "will", status="failed")
    assert _state(adapter, "will") == {"state": "failed"}
    _save(manager, "will", refs=None)
    assert _state(adapter, "will") == {"state": "withheld", "reason_code": "unknown_provenance"}
    assert _state(adapter, "identity") == {"state": "not_run"}


def test_real_writer_newer_dream_run_never_leaves_old_result_current(tmp_path):
    db, _, conversation, _, _, adapter, _ = _setup(tmp_path)
    manager = _manager(db)
    _save(manager, "identity", refs=[f"conversation#{conversation}"], complete=1)
    assert _state(adapter, "identity")["state"] == "available"
    # Failure, success or partial: dream existence is never disclosed.
    for status in ("failed", "success"):
        _save(manager, "identity", status=status, refs=["dream#1"], complete=1)
        assert _state(adapter, "identity") == {"state": "not_run"}
    _save(manager, "identity", status="failed", refs=["meta#1"])
    assert _state(adapter, "identity") == {"state": "failed"}
    _save(manager, "identity", refs=["conversation#999999"], complete=1)
    assert _state(adapter, "identity") == {"state": "withheld", "reason_code": "anchor_unsupported"}


def _rumination_tables(db, *, fragment_kind="conversation"):
    cursor = db.conn.cursor()
    cursor.execute("CREATE TABLE rumination_fragments (id INTEGER PRIMARY KEY, agent_instance TEXT, "
                   "relation_id TEXT, source_kind TEXT)")
    cursor.execute("CREATE TABLE rumination_tensions (id INTEGER PRIMARY KEY, "
                   "pole_a_fragment_ids TEXT, pole_b_fragment_ids TEXT)")
    cursor.execute("CREATE TABLE rumination_insights (id INTEGER PRIMARY KEY, agent_instance TEXT, "
                   "relation_id TEXT, source_tension_id INTEGER)")


def test_indirect_dream_lineage_is_gated_before_a_phase_is_disclosed(tmp_path):
    db, relation, _, _, _, adapter, claims = _setup(tmp_path)
    _rumination_tables(db)
    insert = "INSERT INTO rumination_fragments (id,agent_instance,relation_id,source_kind) VALUES (?,?,?,?)"
    for fragment_id, kind in ((1, "conversation"), (2, "conversation"), (3, "dream")):
        db.conn.execute(insert, (fragment_id, _INSTANCE_A, relation, kind))
    db.conn.execute("INSERT INTO rumination_tensions VALUES (1,'[1]','[2]')")
    db.conn.execute("INSERT INTO rumination_tensions VALUES (2,'[1]','[3]')")
    db.conn.execute("INSERT INTO rumination_tensions VALUES (3,'[1]','not json')")
    for insight_id, tension in ((1, 1), (2, 2), (3, 3), (4, 404), (5, None)):
        db.conn.execute("INSERT INTO rumination_insights VALUES (?,?,?,?)",
                        (insight_id, _INSTANCE_A, relation, tension))
    manager = _manager(db)
    dreamed = {"rumination_fragment#3", "rumination_insight#2"}
    proven = {"rumination_fragment#1": True, "rumination_fragment#3": False,
              "rumination_insight#1": True, "rumination_insight#2": False,
              "rumination_insight#3": False, "rumination_insight#4": False,
              "rumination_insight#5": False}
    for ref, readable in proven.items():
        phase_id = _save(manager, "identity", refs=[ref], complete=1)
        assert bool(_phase_items(adapter, claims, phase_id)) is readable, ref
        expected = ({"state": "available", "source_refs": [ref]} if readable
                    else {"state": "not_run"} if ref in dreamed else {"state": "withheld"})
        assert _state(adapter, "identity") == expected, ref


def test_status_is_read_only_after_real_writes(tmp_path):
    db, _, conversation, _, _, adapter, _ = _setup(tmp_path)
    _save(_manager(db), "identity", refs=[f"conversation#{conversation}"])
    db.conn.commit()
    before = db.conn.total_changes
    _state(adapter, "identity")
    assert db.conn.total_changes == before
