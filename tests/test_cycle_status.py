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


def assert_retired_phase_hidden(adapter, phase="hobby"):
    """A0: world/work/hobby left the Core cycle; old rows never show in cycle.status."""
    assert phase not in adapter.call("cycle.status")["phases"]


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
    # A0: world/work/hobby sao fases retiradas do ciclo; linhas historicas sao
    # ignoradas sem erro e nunca aparecem como falha, vazio ou retida.
    assert set(status["phases"]) == {"identity", "rumination_intro", "rumination_extro", "will"}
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
        "cycle.retrieve", "will.state", "identity.read", "rumination.query",
        "observability.query", "will.outbox.poll", "will.outbox.ack", "capabilities",
        "dream.query",
    }
    with pytest.raises(ValueError):
        adapter.call("cycle.status", {"relation_id": bob})


def test_correction_and_uncertain_provenance_never_expose_sources(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    phase_id = _phase(db, phase="identity", relation=relation, refs=[ref])
    _phase(db, phase="work", relation=None, refs=[ref])
    _phase(db, phase="will", relation=relation, refs=None, complete=0)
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
    assert phases["identity"] == {"state": "withheld", "reason_code": "correction_withheld"}
    assert phases["will"] == {"state": "withheld", "reason_code": "unknown_provenance"}
    assert "work" not in phases and "world" not in phases


def test_unknown_phase_status_is_not_reported_as_available(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    _phase(db, phase="identity", relation=relation, refs=[f"conversation#{conversation}"], status="unknown")
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "withheld"}


def test_registered_host_anchor_is_a_direct_scoped_source(tmp_path):
    db, relation, _, _, circuit, adapter, _ = _setup(tmp_path)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    bob_adapter = InteriorityMCPAdapter(db, circuit, _issued(db, "bob", bob)["secret"])
    ref = adapter.call("provenance.register_host_anchor", {
        "host_operation": "synthetic_phase_test", "operation_version": "1"})["source_ref"]
    _phase(db, phase="identity", relation=relation, refs=[ref])
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "available", "source_refs": [ref]}
    assert bob_adapter.call("cycle.status")["phases"]["identity"] == {"state": "not_run"}


@pytest.mark.parametrize("marker", [1, 2, "invalid"])
def test_uncertain_or_invalid_privacy_marker_is_absent_everywhere(tmp_path, marker):
    db, relation, conversation, _, _, adapter, claims = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    phase_id = _phase(db, phase="identity", relation=relation, refs=[ref])
    db.conn.execute("UPDATE consciousness_loop_phase_results SET source_privacy_uncertain=? WHERE id=?",
                    (marker, phase_id))
    # Uncertain privacy: the phase answers exactly like one that never ran.
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "not_run"}
    assert not [item for item in adapter.call("context.retrieve", claims)["items"]
                if item.get("item_kind") == "cycle_phase" and item.get("item_id") == phase_id]
    with pytest.raises(ValueError, match="correction_target_not_found"):
        adapter.call("correction.apply", {"idempotency_key": "private-marker", "action": "correction",
            "target_kind": "cycle_phase", "target_id": phase_id, "reason": "synthetic",
            "source_refs": [ref]})


@pytest.mark.parametrize("private_ref", ["dream#1", "rumination_fragment#1", "rumination_insight#1",
                                         "meta#1", "loop#1", "will_state#1", "experience#1",
                                         "conversation#bad", 42])
def test_newer_private_execution_never_resurrects_old_available_result(tmp_path, private_ref):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    _phase(db, phase="identity", relation=relation, refs=[f"conversation#{conversation}"])
    assert adapter.call("cycle.status")["phases"]["identity"]["state"] == "available"
    _phase(db, phase="identity", relation=relation, refs=[private_ref], status="failed", complete=0)
    # A failure discloses only its status; a dream is never disclosed at all.
    assert adapter.call("cycle.status")["phases"]["identity"] == (
        {"state": "not_run"} if private_ref == "dream#1" else {"state": "failed"})
    _phase(db, phase="identity", relation=relation, refs=[private_ref])
    held = adapter.call("cycle.status")["phases"]["identity"]
    if private_ref == "dream#1":
        assert held == {"state": "not_run"}
    else:
        # Owned and held back: only the closed vocabulary may explain why.
        assert held["state"] == "withheld"
        assert set(held) <= {"state", "reason_code"}
        assert held.get("reason_code", "anchor_unsupported") in {
            "anchor_unsupported", "incomplete_provenance"}


def test_verified_derived_anchor_does_not_bypass_dream_gate(tmp_path):
    from core.db.knowledge_question_anchors import verify_anchor_support

    db, relation, conversation, _, _, adapter, claims = _setup(tmp_path)
    meta_id = db.conn.execute(
        "INSERT INTO agent_meta_consciousness (user_id,agent_instance,integration_note,source_summary_json) "
        "VALUES (?,?,?,?)", ("alice", _INSTANCE_A, "synthetic dream-derived note",
                              json.dumps({"source_refs": ["dream#1"]})),
    ).lastrowid
    ref = f"meta#{meta_id}"
    assert verify_anchor_support(db, [ref], agent_instance=_INSTANCE_A, relation_id=relation,
                                 participant_user_id="alice", read_only=True)["supported"]
    phase_id = _phase(db, phase="identity", relation=relation, refs=[ref])
    # Dream-derived: exactly like a phase that never ran.
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "not_run"}
    assert not [item for item in adapter.call("context.retrieve", claims)["items"]
                if item.get("item_kind") == "cycle_phase" and item.get("item_id") == phase_id]
    with pytest.raises(ValueError, match="correction_target_not_found"):
        adapter.call("correction.apply", {"idempotency_key": "private-meta", "action": "correction",
            "target_kind": "cycle_phase", "target_id": phase_id, "reason": "synthetic",
            "source_refs": [f"conversation#{conversation}"]})


def test_revoked_relation_is_refused_and_audited(tmp_path):
    db, relation, _, _, _, adapter, _ = _setup(tmp_path)
    db.conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?", (relation,))
    db.conn.commit()
    before = db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0]
    with pytest.raises(ValueError):
        adapter.call("cycle.status")
    after = db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0]
    assert after == before + 1


def test_correction_target_cannot_reveal_private_phase_metadata(tmp_path):
    db, relation, conversation, _, circuit, adapter, _ = _setup(tmp_path)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    bob_adapter = InteriorityMCPAdapter(db, circuit, _issued(db, "bob", bob)["secret"])
    ref = f"conversation#{conversation}"
    visible = _phase(db, phase="identity", relation=relation, refs=[ref])
    dream = _phase(db, phase="identity", relation=relation, refs=["dream#1"])
    unowned = _phase(db, phase="identity", relation=None, refs=[ref])
    mismatched = _phase(db, phase="identity", relation=relation, participant="bob", refs=[ref])
    unsupported = _phase(db, phase="world", relation=relation, refs=["conversation#999999"])
    private_world = _phase(db, phase="hobby", relation=relation, refs=[ref])
    db.conn.execute("UPDATE consciousness_loop_phase_results SET source_privacy_uncertain=1 WHERE id=?",
                    (private_world,))

    def request(target_id, key):
        return {"idempotency_key": key, "action": "correction", "target_kind": "cycle_phase",
                "target_id": target_id, "reason": "synthetic", "source_refs": [ref]}

    for target in (visible, dream, unowned, mismatched, unsupported, private_world, 999999):
        with pytest.raises(ValueError, match="correction_target_not_found"):
            bob_adapter.call("correction.apply", request(target, f"bob-{target}"))
    for target in (dream, unowned, mismatched, unsupported, private_world, 999999):
        with pytest.raises(ValueError, match="correction_target_not_found"):
            adapter.call("correction.apply", request(target, f"alice-{target}"))
    assert db.conn.execute("SELECT COUNT(*) FROM derived_corrections").fetchone()[0] == 0
    params = request(visible, "alice-visible")
    assert adapter.call("correction.apply", params)["reused"] is False
    assert adapter.call("correction.apply", params)["reused"] is True


def test_real_hobby_producer_does_not_resurrect_empty_or_expose_unknown_world(tmp_path, monkeypatch):
    import hobby_art_engine
    from hobby_art_engine import HobbyArtEngine
    from tests.m2_transport_identity_support import _conversation

    db, relation, conversation, _, circuit, adapter, claims = _setup(tmp_path)
    db.conn.execute(
        "CREATE TABLE IF NOT EXISTS rumination_insights (id INTEGER PRIMARY KEY, user_id TEXT, "
        "relation_id TEXT, agent_instance TEXT, symbol_content TEXT, question_content TEXT, "
        "full_message TEXT)"
    )
    bob = _register(db, "bob", instance=_INSTANCE_A)
    bob_conversation = _conversation(db, bob, instance=_INSTANCE_A, user="bob")
    bob_adapter = InteriorityMCPAdapter(db, circuit, _issued(db, "bob", bob)["secret"])
    carol = _register(db, "carol", instance="other_instance")
    carol_circuit = InteriorityCircuit(db, circuit.voice_generator, agent_instance="other_instance")
    carol_adapter = InteriorityMCPAdapter(
        db, carol_circuit, _issued(db, "carol", carol, instance="other_instance")["secret"]
    )
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db, manager.agent_instance, manager.admin_user_id = db, _INSTANCE_A, "alice"
    manager._promote_from_placeholder = lambda _: None
    manager._inject_working_memory_context = lambda _result, value: value
    manager._record_virtual_artifact = lambda *_args, **_kwargs: None
    world = {"hobby_seeds": []}
    manager._world_fetcher = lambda: types.SimpleNamespace(get_world_state=lambda **_: world)

    def result():
        return {"cycle_id": "synthetic", "phase": "hobby", "trigger_name": "test",
                "trigger_source": "test", "status": "success", "started_at": "now",
                "completed_at": "now", "duration_ms": 1, "input_summary": "",
                "output_summary": "", "artifacts_created": [], "warnings": [],
                "errors": [], "metrics": {}, "raw_result": {}, "source_refs": None}

    manager._save_phase_result(manager._run_hobby_phase(result()), register_post_commit=False)
    assert_retired_phase_hidden(adapter)
    assert db.conn.execute("SELECT source_empty_reason FROM consciousness_loop_phase_results "
                           "WHERE phase='hobby' ORDER BY id DESC LIMIT 1").fetchone()[0] \
        == '{"code": "no_world_hobby_seeds"}'
    world["hobby_seeds"] = ["synthetic, unversioned world data"]

    monkeypatch.setattr(hobby_art_engine, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(HobbyArtEngine, "_compose_textual_art_payload",
                        lambda _self, inputs: {"title": "synthetic art",
                                               "summary": inputs["conversations"][0]})
    saved_id = manager._save_phase_result(manager._run_hobby_phase(result()), register_post_commit=False)
    saved = db.conn.execute(
        "SELECT source_owner_relation,source_owner_participant,source_refs_complete,"
        "source_privacy_uncertain,source_refs FROM consciousness_loop_phase_results WHERE id=?", (saved_id,),
    ).fetchone()
    assert tuple(saved)[:4] == (relation, "alice", 0, 1)
    assert json.loads(saved["source_refs"]) == [f"conversation#{conversation}"]
    assert f"conversation#{bob_conversation}" not in json.loads(saved["source_refs"])
    # A newer owned event must not leave the earlier empty result visible.
    # With unknown world lineage the result is held back, never shown as empty.
    assert_retired_phase_hidden(adapter)
    assert_retired_phase_hidden(bob_adapter)
    assert_retired_phase_hidden(carol_adapter)
    assert not [item for item in adapter.call("context.retrieve", claims)["items"]
                if item.get("item_kind") == "cycle_phase" and item.get("item_id") == saved_id]

    # Even an erroneously complete flag must not bypass the privacy marker.
    db.conn.execute("UPDATE consciousness_loop_phase_results SET source_refs_complete=1 WHERE id=?", (saved_id,))
    assert_retired_phase_hidden(adapter)
    assert not [item for item in adapter.call("context.retrieve", claims)["items"]
                if item.get("item_kind") == "cycle_phase" and item.get("item_id") == saved_id]


def test_real_failed_hobby_run_records_owner_and_reports_only_failure(tmp_path, monkeypatch):
    import sys

    db, relation, _, _, circuit, adapter, _ = _setup(tmp_path)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    bob_adapter = InteriorityMCPAdapter(db, circuit, _issued(db, "bob", bob)["secret"])
    manager = ConsciousnessLoopManager(db, agent_instance=_INSTANCE_A)
    manager.admin_user_id = "alice"
    manager._phase_input_summary = lambda *_args: ""
    manager._read_working_memory_inbox = lambda *_args: None
    manager._claim_will_phase_satisfaction = lambda **_kwargs: None
    manager._finish_phase_pulse = lambda *_args: None
    manager._count_consecutive_phase_failures = lambda _phase: 0
    manager._get_phase_retry_policy = lambda _phase: {"retry_limit": 2, "cooldown_minutes": 10}
    state = {"fail": False}

    def fetch(**_kwargs):
        if state["fail"]:
            raise RuntimeError("synthetic cache failure")
        return {"hobby_seeds": []}

    manager._world_fetcher = lambda: types.SimpleNamespace(get_world_state=fetch)
    manager._inject_working_memory_context = lambda _result, value: value
    monkeypatch.setitem(sys.modules, "engines.loop_post_commit_integration",
                        types.SimpleNamespace(ensure_schema=lambda *_args: None,
                                              register=lambda *_args, **_kwargs: None,
                                              integrate=lambda *_args: latest["result"]))
    monkeypatch.setitem(sys.modules, "engines.loop_failure_post_commit_integration",
                        types.SimpleNamespace(ensure_schema=lambda *_args: None,
                                              register=lambda *_args, **_kwargs: None,
                                              integrate=lambda *_args: latest["result"]))
    latest = {}
    real_save = manager._save_phase_result

    def save(result, **kwargs):
        latest["result"] = result
        return real_save(result, **kwargs)

    manager._save_phase_result = save
    manager.execute_phase("hobby", "empty-cycle", trigger_source="test", allow_retired_phase=True)
    assert_retired_phase_hidden(adapter)
    assert json.loads(db.conn.execute(
        "SELECT source_empty_reason FROM consciousness_loop_phase_results WHERE cycle_id='empty-cycle'"
    ).fetchone()[0]) == {"code": "no_world_hobby_seeds"}
    state["fail"] = True
    result = manager.execute_phase("hobby", "failed-cycle", trigger_source="test", allow_retired_phase=True)
    assert result["status"] == "failed"
    row = db.conn.execute(
        "SELECT status,source_owner_relation,source_owner_participant,source_privacy_uncertain "
        "FROM consciousness_loop_phase_results WHERE cycle_id='failed-cycle'"
    ).fetchone()
    assert tuple(row) == ("failed", relation, "alice", 1)
    assert_retired_phase_hidden(adapter)
    assert_retired_phase_hidden(bob_adapter)

    # The retry policy also reads previous phase events. Their provenance is
    # uncertain; the failure reports only its status, never refs or reasons.
    manager._phase_input_summary = ConsciousnessLoopManager._phase_input_summary.__get__(manager)
    manager._read_working_memory_inbox = ConsciousnessLoopManager._read_working_memory_inbox.__get__(manager)

    def fail_constructor():
        raise RuntimeError("synthetic constructor failure")

    manager._world_fetcher = fail_constructor
    result = manager.execute_phase("hobby", "constructor-failure", trigger_source="test", allow_retired_phase=True)
    assert result["status"] == "failed"
    row = db.conn.execute(
        "SELECT source_refs,source_empty_reason,source_refs_complete,source_privacy_uncertain "
        "FROM consciousness_loop_phase_results WHERE cycle_id='constructor-failure'"
    ).fetchone()
    assert row["source_refs"] is None and row["source_empty_reason"] is None
    assert (row["source_refs_complete"], row["source_privacy_uncertain"]) == (0, 1)
    assert_retired_phase_hidden(adapter)
    assert_retired_phase_hidden(bob_adapter)

    def private_inbox(_phase, result):
        result["metrics"]["working_memory_inbox_present"] = 1
        result["raw_result"]["working_memory_inbox"] = {"focus_summary": "private"}

    manager._read_working_memory_inbox = private_inbox
    manager.execute_phase("hobby", "private-inbox-failure", trigger_source="test", allow_retired_phase=True)
    assert_retired_phase_hidden(adapter)
    assert_retired_phase_hidden(bob_adapter)

    # A separate instance with no prior phase events and no inbox can prove
    # the constructor failed before consuming any cognitive material.
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_db, fresh_relation, _, _, fresh_circuit, fresh_adapter, _ = _setup(fresh_dir)
    fresh_bob = _register(fresh_db, "bob", instance=_INSTANCE_A)
    fresh_bob_adapter = InteriorityMCPAdapter(
        fresh_db, fresh_circuit, _issued(fresh_db, "bob", fresh_bob)["secret"]
    )
    fresh = ConsciousnessLoopManager(fresh_db, agent_instance=_INSTANCE_A)
    fresh.admin_user_id = "alice"
    fresh._world_fetcher = fail_constructor
    fresh._claim_will_phase_satisfaction = lambda **_kwargs: None
    fresh._finish_phase_pulse = lambda *_args: None
    fresh._get_phase_retry_policy = lambda _phase: {"retry_limit": 2, "cooldown_minutes": 10}
    fresh_save = fresh._save_phase_result

    def save_fresh(result, **kwargs):
        latest["result"] = result
        return fresh_save(result, **kwargs)

    fresh._save_phase_result = save_fresh
    result = fresh.execute_phase("hobby", "initial-failure", trigger_source="test", allow_retired_phase=True)
    assert result["status"] == "failed"
    row = fresh_db.conn.execute(
        "SELECT source_refs,source_empty_reason,source_refs_complete,source_privacy_uncertain,"
        "source_owner_relation FROM consciousness_loop_phase_results WHERE cycle_id='initial-failure'"
    ).fetchone()
    assert json.loads(row["source_refs"]) == []
    assert json.loads(row["source_empty_reason"]) == {"code": "world_source_unavailable"}
    assert (row["source_refs_complete"], row["source_privacy_uncertain"], row["source_owner_relation"]) == (1, 0, fresh_relation)
    assert_retired_phase_hidden(fresh_adapter)
    assert_retired_phase_hidden(fresh_bob_adapter)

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
    assert_retired_phase_hidden(adapter)
    assert_retired_phase_hidden(other)
    # A later owned result with unknown provenance must supersede the empty
    # result, even though it cannot be disclosed as available.
    result.update({"source_refs": None, "source_refs_complete": 0,
                   "source_empty_reason": None, "status": "success"})
    manager._save_phase_result(result, register_post_commit=False)
    assert_retired_phase_hidden(adapter)
    assert_retired_phase_hidden(other)
    result.update({"source_refs": ["dream#1"], "source_refs_complete": 1})
    manager._save_phase_result(result, register_post_commit=False)
    assert_retired_phase_hidden(adapter)
    result.update({"source_refs": ["rumination_fragment#1"]})
    manager._save_phase_result(result, register_post_commit=False)
    assert_retired_phase_hidden(adapter)
