"""Read-only scoped status contract for explicitly owned phase events."""
import json
import types

import pytest

from tests.test_m3_mcp_adapter import _setup
from tests.m2_transport_identity_support import _INSTANCE_A, _issued, _register
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.interiority_circuit import InteriorityCircuit
from consciousness_loop import ConsciousnessLoopManager


def _phase(db, *, phase, relation, participant="alice", refs=None, status="success", reason=None, complete=1):
    row = db.conn.execute(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,source_refs,source_empty_reason,"
        "source_owner_relation,source_owner_participant,source_refs_complete) VALUES (?,?,?,?,?,?,?,?)",
        (_INSTANCE_A, phase, status, json.dumps(refs) if refs is not None else None,
         json.dumps(reason) if reason is not None else None, relation, participant, complete),
    )
    return row.lastrowid


def test_status_states_privacy_and_read_only(tmp_path):
    db, relation, conversation, _, circuit, adapter, _ = _setup(tmp_path)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    other_proof = _issued(db, "bob", bob)
    other = InteriorityMCPAdapter(db, circuit, other_proof["secret"])
    ref = f"conversation#{conversation}"
    _phase(db, phase="identity", relation=relation, refs=[ref])
    _phase(db, phase="world", relation=relation, refs=[ref], status="failed")
    _phase(db, phase="hobby", relation=relation, refs=[],
           reason={"code": "no_world_hobby_seeds"})
    _phase(db, phase="work", relation=relation, refs=None)
    _phase(db, phase="dream", relation=relation, refs=[ref])
    db.conn.commit()
    statements = []
    db.conn.set_trace_callback(statements.append)
    status = adapter.call("cycle.status")
    db.conn.set_trace_callback(None)
    assert status["phases"]["identity"] == {"state": "available", "source_refs": [ref]}
    assert status["phases"]["world"] == {"state": "failed"}
    assert status["phases"]["hobby"] == {"state": "empty", "reason": {"code": "no_world_hobby_seeds"}}
    assert status["phases"]["work"] == {"state": "withheld"}
    assert status["phases"]["will"] == {"state": "not_run"}
    assert "dream" not in status["phases"]
    assert all(not sql.lstrip().upper().startswith(
        ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "REPLACE")) for sql in statements)
    assert all(item == {"state": "not_run"} for item in other.call("cycle.status")["phases"].values())
    carol = _register(db, "carol", instance="other_instance")
    carol_proof = _issued(db, "carol", carol, instance="other_instance")
    carol_circuit = InteriorityCircuit(db, circuit.voice_generator, agent_instance="other_instance")
    carol_adapter = InteriorityMCPAdapter(db, carol_circuit, carol_proof["secret"])
    assert all(item == {"state": "not_run"} for item in carol_adapter.call("cycle.status")["phases"].values())
    mismatched_adapter = InteriorityMCPAdapter(db, circuit, carol_proof["secret"])
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        mismatched_adapter.call("cycle.status")
    assert "cycle.status" in adapter.tools
    assert adapter.capabilities()["cycle_status_read_only"] is True
    assert set(adapter.tools) == {
        "conversation.exchange", "conversation.compose", "experience.intake",
        "provenance.register_host_anchor", "question.propose", "question.query",
        "question.revise", "elaboration.elaborate", "context.retrieve",
        "correction.apply", "correction.reconcile", "export.export",
        "cycle.record_intention", "cycle.record_result", "cycle.status",
        "observability.query", "will.outbox.poll", "will.outbox.ack", "capabilities",
    }
    with pytest.raises(ValueError):
        adapter.call("cycle.status", {"relation_id": bob})


def test_correction_and_uncertain_provenance_never_expose_sources(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    phase_id = _phase(db, phase="identity", relation=relation, refs=[ref])
    _phase(db, phase="work", relation=None, refs=[ref])
    _phase(db, phase="will", relation=relation, refs=[ref], complete=0)
    _phase(db, phase="world", relation=relation, refs=["dream#1"])
    db.conn.execute(
        "INSERT INTO derived_corrections "
        "(agent_instance,origin_relation_id,user_id,idempotency_key,action,target_kind,target_id,reason,status,created_at,updated_at) "
        "VALUES (?,?,?,'status-test','correction','cycle_phase',?,'test','pending_reconciliation','now','now')",
        (_INSTANCE_A, relation, "alice", phase_id),
    )
    correction_id = db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.conn.execute(
        "INSERT INTO derived_correction_impacts "
        "(correction_id,agent_instance,origin_relation_id,record_kind,record_id,role,state,created_at,updated_at) "
        "VALUES (?,?,?,'cycle_phase',?,'source','pending','now','now')",
        (correction_id, _INSTANCE_A, relation, phase_id),
    )
    db.conn.commit()
    phases = adapter.call("cycle.status")["phases"]
    assert phases["identity"] == {"state": "withheld"}
    assert phases["work"] == {"state": "not_run"}
    assert phases["will"] == {"state": "not_run"}
    assert phases["world"] == {"state": "not_run"}


def test_revoked_relation_is_refused_and_audited(tmp_path):
    db, relation, _, _, _, adapter, _ = _setup(tmp_path)
    db.conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?", (relation,))
    db.conn.commit()
    before = db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0]
    with pytest.raises(ValueError):
        adapter.call("cycle.status")
    after = db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0]
    assert after == before + 1


def test_real_empty_hobby_result_is_visible_only_in_owner_relation(tmp_path):
    db, relation, _, _, circuit, adapter, _ = _setup(tmp_path)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    proof = _issued(db, "bob", bob)
    other = InteriorityMCPAdapter(db, circuit, proof["secret"])
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = db
    manager.agent_instance = _INSTANCE_A
    manager.admin_user_id = "alice"
    manager._promote_from_placeholder = lambda _: None
    manager._world_fetcher = lambda: types.SimpleNamespace(get_world_state=lambda **_: {"hobby_seeds": []})
    manager._inject_working_memory_context = lambda _result, value: value
    result = {
        "cycle_id": "synthetic", "phase": "hobby", "trigger_name": "test", "trigger_source": "test",
        "status": "success", "started_at": "now", "completed_at": "now", "duration_ms": 1,
        "input_summary": "", "output_summary": "", "artifacts_created": [],
        "warnings": [], "errors": [], "metrics": {}, "raw_result": {}, "source_refs": None,
    }
    manager._save_phase_result(manager._run_hobby_phase(result), register_post_commit=False)
    assert adapter.call("cycle.status")["phases"]["hobby"] == {
        "state": "empty", "reason": {"code": "no_world_hobby_seeds"}}
    assert other.call("cycle.status")["phases"]["hobby"] == {"state": "not_run"}
