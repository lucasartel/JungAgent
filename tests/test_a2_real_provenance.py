"""A2: real provenance, end to end, with no manual INSERT of a phase result.

An authorized MCP experience (linked to a conversation of its Relation) feeds the
REAL WillEngine through the REAL will-phase runner and phase writer. The result
must cross ``cycle.status``, ``cycle.retrieve`` and ``will.state`` as
``available`` with ``source_refs_complete=1``, while the LLM prompt stays intact
and the negative controls stay withheld. Offline, synthetic, $0.
"""
import json
import socket

import pytest

import will_engine as will_module
from consciousness_loop import ConsciousnessLoopManager
from engines import interiority_assimilation as asm
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _register
from tests.test_circadian_interiority_bridge import _experience
from tests.test_m3_mcp_adapter import _setup
from tests.test_will_state_lineage import _TABLES

SECRET = "SYNTHETIC_A2_EXPERIENCE_MARKER"
WILL_OK = json.dumps({
    "saber_score": 0.5, "relacionar_score": 0.3, "expressar_score": 0.2,
    "dominant_will": "saber", "secondary_will": "relacionar",
    "constrained_will": "expressar", "will_conflict": "c", "daily_text": "texto",
})


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*_a, **_k):
        raise AssertionError("network is forbidden in offline tests")
    monkeypatch.setattr(socket.socket, "connect", _blocked)


class World:
    """One Relation with a conversation and an authorized, linked MCP experience."""

    def __init__(self, tmp_path, monkeypatch):
        (self.db, self.relation, self.conversation, _, self.circuit,
         self.adapter, self.claims) = _setup(tmp_path)
        for ddl in _TABLES:
            self.db.conn.execute(ddl)
        self.prompts = []
        monkeypatch.setattr(will_module, "get_llm_response", self._llm)
        monkeypatch.setattr(will_module.WillEngine, "_latest_world_state", lambda *_a, **_k: {})
        manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
        manager.db, manager.agent_instance, manager.admin_user_id = self.db, _INSTANCE_A, "alice"
        for name in ("_run_action_proposal_cycle", "_generate_integrative_self_snapshot",
                     "_run_double_loop_metacognition", "_run_epistemic_agency_essay"):
            monkeypatch.setattr(manager, name, lambda *_a, **_k: None)
        monkeypatch.setattr(manager, "_refresh_relational_state_snapshot", lambda *_a, **_k: None)
        monkeypatch.setattr(manager, "_inject_working_memory_context", lambda _r, state: state)
        self.manager = manager
        import agent_identity_context_builder as builder
        monkeypatch.setattr(builder.AgentIdentityContextBuilder, "build_current_mind_state",
                            lambda *_a, **_k: {})

    def _llm(self, prompt, **_kwargs):
        self.prompts.append(prompt)
        return WILL_OK

    def experience(self, key="k", refs=None):
        eid = _experience(self.db, instance=_INSTANCE_A, user="alice",
                          relation=self.relation, key=key, content=SECRET)
        refs = refs if refs is not None else [f"conversation#{self.conversation}"]
        self.db.conn.execute("UPDATE interiority_experiences SET source_refs_json=? WHERE id=?",
                             (json.dumps(refs), eid))
        self.db.conn.commit()
        return eid

    def run_will_phase(self, cycle="c1", phase="will", current_ids=()):
        """The real runner and the real writer; the only stub is the state builder."""
        import agent_identity_context_builder as builder
        state = {asm.IDS_KEY: list(current_ids)} if current_ids else {}
        original = builder.AgentIdentityContextBuilder.build_current_mind_state
        builder.AgentIdentityContextBuilder.build_current_mind_state = lambda *_a, **_k: dict(state)
        try:
            result = {"cycle_id": cycle, "phase": phase, "trigger_name": "test",
                      "trigger_source": "test", "status": "success", "started_at": "now",
                      "completed_at": "now", "duration_ms": 1, "input_summary": "",
                      "output_summary": "", "artifacts_created": [], "warnings": ["placeholder_execution"],
                      "errors": [], "metrics": {}, "raw_result": {}, "source_refs": None}
            self.manager._run_will_phase(result)
            result["output_summary"] = result["output_summary"] or "will summary"
            phase_id = self.manager._save_phase_result(result, register_post_commit=False)
        finally:
            builder.AgentIdentityContextBuilder.build_current_mind_state = original
        return result, phase_id

    def row(self, phase_id):
        return self.db.conn.execute(
            "SELECT * FROM consciousness_loop_phase_results WHERE id=?", (phase_id,)).fetchone()


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def test_real_will_phase_with_mcp_experience_is_complete_and_available_everywhere(world):
    eid = world.experience()
    result, phase_id = world.run_will_phase(current_ids=[eid])
    row = world.row(phase_id)
    refs = json.loads(row["source_refs"])
    assert f"experience#{eid}" in refs and f"conversation#{world.conversation}" in refs
    assert row["source_refs_complete"] == 1 and row["source_privacy_uncertain"] is None
    assert row["source_owner_relation"] == world.relation
    # The lineage never reached the model; the experience did, as untrusted data.
    prompt = world.prompts[0]
    assert SECRET in prompt
    for leaked in ("source_lineage", "untracked_inputs", "source_refs_complete"):
        assert leaked not in prompt
    # cycle.status / cycle.retrieve / will.state: all available.
    status = world.adapter.call("cycle.status")["phases"]["will"]
    assert status["state"] == "available" and f"experience#{eid}" in status["source_refs"]
    retrieved = world.adapter.call("cycle.retrieve")
    entry = retrieved["cycles"][0]["phases"]["will"]
    assert entry["state"] == "available" and entry["anchor_valid"] is True
    assert f"experience#{eid}" in entry["source_refs"]
    chain = retrieved["transformation_chain"]
    assert chain["experience_and_sources"]["present"] is True
    assert chain["posterior_state"]["present"] is True
    assert chain["previous_state"] == {"present": False, "reason": "no_earlier_cycle"}
    assert "missing_link:previous_state" in chain["remaining_uncertainty"]
    will = world.adapter.call("will.state")["current"]
    assert will["state"] == "available" and will["cycle_id"] == "c1"
    # The derived link was written in the same transaction as the state.
    states = asm.summarize_states(world.db, agent_instance=_INSTANCE_A, experience_ids=[eid])
    assert states[eid]["consumers"]["will"] == "derived_linked"
    # Phase result text carries references only, never the experience content.
    assert SECRET not in json.dumps(dict(row))


def test_complete_phase_is_recoverable_in_context_retrieve(world):
    eid = world.experience()
    _, phase_id = world.run_will_phase(current_ids=[eid])
    items = [i for i in world.adapter.call("context.retrieve", world.claims)["items"]
             if i.get("item_kind") == "cycle_phase" and i.get("item_id") == phase_id]
    assert len(items) == 1


def _correct(db, relation, kind, record_id):
    """A pending correction on a source, written the way the ledger does."""
    db.conn.execute(
        "INSERT INTO derived_corrections "
        "(agent_instance,origin_relation_id,user_id,idempotency_key,action,target_kind,target_id,"
        "reason,status,created_at,updated_at) VALUES (?,?,?,?,'correction',?,?,'synthetic',"
        "'pending_reconciliation','now','now')",
        (_INSTANCE_A, relation, "alice", f"a2-{kind}-{record_id}", kind, record_id))
    correction = db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.conn.execute(
        "INSERT INTO derived_correction_impacts "
        "(correction_id,agent_instance,origin_relation_id,record_kind,record_id,role,state,"
        "created_at,updated_at) VALUES (?,?,?,?,?,'source','pending','now','now')",
        (correction, _INSTANCE_A, relation, kind, record_id))
    db.conn.commit()


def test_experience_linked_to_another_relation_conversation_is_not_complete(world):
    bob = _register(world.db, "bob", instance=_INSTANCE_A)
    foreign = _conversation(world.db, bob, instance=_INSTANCE_A, user="bob")
    eid = world.experience(key="foreign", refs=[f"conversation#{foreign}"])
    _, phase_id = world.run_will_phase(current_ids=[eid])
    assert world.row(phase_id)["source_refs_complete"] == 0
    assert world.adapter.call("will.state")["current"] == {"state": "withheld"}
    assert world.adapter.call("cycle.status")["phases"]["will"]["state"] == "withheld"


def test_experience_with_dream_ancestor_never_becomes_available(world):
    eid = world.experience(key="dream", refs=["dream#1"])
    _, phase_id = world.run_will_phase(current_ids=[eid])
    assert world.row(phase_id)["source_refs_complete"] == 0
    assert world.adapter.call("will.state")["current"] == {"state": "withheld"}


def test_pending_correction_on_the_experience_withholds_every_reader(world):
    eid = world.experience()
    world.run_will_phase(current_ids=[eid])
    assert world.adapter.call("will.state")["current"]["state"] == "available"
    _correct(world.db, world.relation, "experience", eid)
    assert world.adapter.call("will.state")["current"] == {"state": "withheld"}
    # The source is no longer supported: the held phase says so, nothing more.
    assert world.adapter.call("cycle.status")["phases"]["will"] == {
        "state": "withheld", "reason_code": "anchor_unsupported"}
    chain = world.adapter.call("cycle.retrieve")["transformation_chain"]
    assert chain["retained_phases"] == {"will": "anchor_unsupported"}


def test_pending_correction_on_the_phase_result_reports_correction_withheld(world):
    eid = world.experience()
    _, phase_id = world.run_will_phase(current_ids=[eid])
    _correct(world.db, world.relation, "cycle_phase", phase_id)
    assert world.adapter.call("cycle.status")["phases"]["will"] == {
        "state": "withheld", "reason_code": "correction_withheld"}
    chain = world.adapter.call("cycle.retrieve")["transformation_chain"]
    assert chain["retained_phases"] == {"will": "correction_withheld"}


def test_experience_derived_phase_result_can_be_corrected_by_its_owner(world):
    eid = world.experience()
    _, phase_id = world.run_will_phase(current_ids=[eid])
    outcome = world.adapter.call("correction.apply", {
        "idempotency_key": "a2-phase", "action": "correction", "target_kind": "cycle_phase",
        "target_id": phase_id, "reason": "synthetic",
        "source_refs": [f"conversation#{world.conversation}"]})
    assert outcome  # the target resolved: scope covers experience-derived results
    assert world.adapter.call("cycle.status")["phases"]["will"]["state"] == "withheld"


def test_experience_under_correction_never_enters_the_phase(world):
    eid = world.experience()
    _correct(world.db, world.relation, "experience", eid)
    _, phase_id = world.run_will_phase(current_ids=[eid])
    assert SECRET not in "".join(world.prompts)
    assert f"experience#{eid}" not in world.row(phase_id)["source_refs"]


def test_phase_with_no_material_records_a_structured_empty_reason(world):
    world.db.conn.execute("DELETE FROM conversations")
    world.db.conn.commit()
    _, phase_id = world.run_will_phase()
    row = world.row(phase_id)
    assert row["source_refs_complete"] == 1 and json.loads(row["source_refs"]) == []
    assert json.loads(row["source_empty_reason"]) == {"code": "no_eligible_material"}
    assert world.adapter.call("cycle.status")["phases"]["will"] == {
        "state": "empty", "reason": {"code": "no_eligible_material"}}


_WRITES = ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "REPLACE", "DROP")


def test_authorized_reads_write_nothing_and_refusals_stay_audited(world):
    eid = world.experience()
    world.run_will_phase(current_ids=[eid])
    db = world.db
    counts = lambda: (db.conn.total_changes,
                      db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_events").fetchone()[0],
                      db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0])
    before, statements = counts(), []
    db.conn.set_trace_callback(statements.append)
    for tool in ("cycle.status", "cycle.retrieve", "will.state"):
        world.adapter.call(tool)
    db.conn.set_trace_callback(None)
    assert counts() == before
    assert not [sql for sql in statements if sql.lstrip().upper().startswith(_WRITES)]
    db.conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?",
                    (world.relation,))
    db.conn.commit()
    denied = counts()[2]
    with pytest.raises(ValueError):
        world.adapter.call("cycle.status")
    assert counts()[2] == denied + 1
