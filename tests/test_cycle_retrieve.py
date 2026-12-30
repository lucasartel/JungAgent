"""cycle.retrieve: scoped, fail-closed, read-only and factual (synthetic data only)."""
import json

import pytest

from tests.test_m3_mcp_adapter import _setup
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _issued, _register
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.interiority_mcp_errors import TOOL_DESCRIPTIONS

_WRITES = ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "REPLACE", "DROP")


def _event(db, cycle, phase, relation, refs, *, summary="synthetic summary", status="success",
           participant="alice", complete=1, instance=_INSTANCE_A, reason=None):
    return db.conn.execute(
        "INSERT INTO consciousness_loop_phase_results "
        "(cycle_id,agent_instance,phase,status,output_summary,source_refs,source_empty_reason,"
        "source_owner_relation,source_owner_participant,source_refs_complete) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (cycle, instance, phase, status, summary, json.dumps(refs) if refs is not None else None,
         json.dumps(reason) if reason is not None else None, relation, participant, complete),
    ).lastrowid


def _adapter(db, circuit, name, *, instance=_INSTANCE_A):
    relation = _register(db, name, instance=instance)
    if instance != _INSTANCE_A:
        circuit = InteriorityCircuit(db, circuit.voice_generator, agent_instance=instance)
    secret = _issued(db, name, relation, instance=instance)["secret"]
    return relation, InteriorityMCPAdapter(db, circuit, secret)


def test_isolation_between_relations_and_instances(tmp_path):
    db, relation, conversation, _, circuit, adapter, _ = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    bob_rel, bob = _adapter(db, circuit, "bob")
    carol_rel, carol = _adapter(db, circuit, "carol", instance="other_instance")
    bob_conv = _conversation(db, bob_rel, instance=_INSTANCE_A, user="bob")
    carol_conv = _conversation(db, carol_rel, instance="other_instance", user="carol")
    _event(db, "c1", "identity", relation, [ref], summary="alice only")
    _event(db, "c1", "identity", bob_rel, [f"conversation#{bob_conv}"], participant="bob",
           summary="bob only")
    _event(db, "c1", "identity", carol_rel, [f"conversation#{carol_conv}"], participant="carol",
           instance="other_instance", summary="carol only")
    # Wrong participant, no owner and a foreign Relation's owner stamp stay invisible.
    _event(db, "c1", "world", relation, [ref], participant="bob")
    _event(db, "c1", "work", None, [ref])
    _event(db, "c1", "will", bob_rel, [ref], participant="bob")
    # A0: historical rows of retired phases are ignored even when valid and owned.
    _event(db, "c1", "hobby", bob_rel, [f"conversation#{bob_conv}"], participant="bob")
    db.conn.commit()
    expected = {"alice": ({"identity"}, "alice only"), "bob": ({"identity", "will"}, "bob only"),
                "carol": ({"identity"}, "carol only")}
    for name, client in (("alice", adapter), ("bob", bob), ("carol", carol)):
        result = client.call("cycle.retrieve")
        assert result["read_only"] is True
        assert [cycle["cycle_id"] for cycle in result["cycles"]] == ["c1"]
        phases = result["cycles"][0]["phases"]
        assert (set(phases), phases["identity"]["summary"]) == expected[name]
    # Bob's will ref belongs to Alice's conversation, so it is withheld, not shown.
    assert bob.call("cycle.retrieve")["cycles"][0]["phases"]["will"] == {"state": "withheld", "reason_code": "anchor_unsupported"}
    with pytest.raises(ValueError):
        adapter.call("cycle.retrieve", {"relation_id": bob_rel})
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        InteriorityMCPAdapter(db, circuit, _issued(db, "carol", carol_rel,
                                                   instance="other_instance")["secret"]).call("cycle.retrieve")


def _rumination(db, relation):
    cur = db.conn.cursor()
    cur.execute("CREATE TABLE rumination_fragments (id INTEGER PRIMARY KEY, agent_instance TEXT, "
                "relation_id TEXT, source_kind TEXT)")
    cur.execute("CREATE TABLE rumination_tensions (id INTEGER PRIMARY KEY, "
                "pole_a_fragment_ids TEXT, pole_b_fragment_ids TEXT)")
    cur.execute("CREATE TABLE rumination_insights (id INTEGER PRIMARY KEY, agent_instance TEXT, "
                "relation_id TEXT, source_tension_id INTEGER)")
    for fid, kind in ((1, "conversation"), (2, "conversation"), (3, "dream")):
        cur.execute("INSERT INTO rumination_fragments VALUES (?,?,?,?)",
                    (fid, _INSTANCE_A, relation, kind))
    cur.execute("INSERT INTO rumination_tensions VALUES (1,'[1]','[2]')")
    cur.execute("INSERT INTO rumination_tensions VALUES (2,'[1]','[3]')")
    cur.execute("INSERT INTO rumination_insights VALUES (1,?,?,1)", (_INSTANCE_A, relation))
    cur.execute("INSERT INTO rumination_insights VALUES (2,?,?,2)", (_INSTANCE_A, relation))


def test_strict_mode_withholds_and_never_exposes_dream_or_partial_provenance(tmp_path):
    db, relation, conversation, _, circuit, adapter, _ = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    _rumination(db, relation)
    # Gates are exercised on the visible phases, one cycle each (newest cycle is c1).
    _event(db, "c-partial", "identity", relation, [ref], complete=0)
    corrected = _event(db, "c-corrected", "identity", relation, [ref])
    _event(db, "c-private", "identity", relation, [ref])
    db.conn.execute("UPDATE consciousness_loop_phase_results SET source_privacy_uncertain=1 "
                    "WHERE cycle_id='c-private'")
    # A0: valid historical rows of retired phases must be ignored, never listed.
    _event(db, "c1", "world", relation, [ref])
    _event(db, "c1", "work", relation, [ref])
    _event(db, "c1", "hobby", relation, [ref])
    _event(db, "c1", "identity", relation, [ref], summary="good")
    _event(db, "c1", "rumination_intro", relation, ["dream#1"], summary="dream text")
    _event(db, "c1", "rumination_extro", relation, ["rumination_insight#2"], summary="dreamed")
    _event(db, "c1", "will", relation, ["rumination_insight#1"], summary="conversation-derived")
    _event(db, "c1", "dream", relation, [ref], summary="never listed")
    db.conn.commit()
    adapter.call("correction.apply", {
        "idempotency_key": "k1", "action": "correction", "target_kind": "cycle_phase",
        "target_id": corrected, "reason": "synthetic", "source_refs": [ref]})
    cycles = {c["cycle_id"]: c["phases"] for c in adapter.call("cycle.retrieve", {"limit": 10})["cycles"]}
    phases = cycles["c1"]
    assert phases["identity"]["state"] == "available" and phases["identity"]["anchor_valid"] is True
    assert phases["will"]["state"] == "available"
    assert cycles["c-partial"]["identity"] == {"state": "withheld", "reason_code": "incomplete_provenance"}    # source_refs_complete != 1
    assert cycles["c-corrected"]["identity"] == {"state": "withheld", "reason_code": "correction_withheld"}  # correction pending
    assert cycles["c-private"]["identity"] == {"state": "withheld"}    # privacy uncertain
    assert not {"world", "work", "hobby"} & set(phases)
    # Dreams and dream lineage are invisible: no phase entry, no metadata, no text.
    assert "rumination_intro" not in phases and "rumination_extro" not in phases
    assert "dream" not in phases
    dumped = json.dumps(adapter.call("cycle.retrieve"))
    assert "dream text" not in dumped and "dreamed" not in dumped and "never listed" not in dumped


def test_newer_hidden_event_never_resurrects_an_older_result(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    _event(db, "c1", "identity", relation, [ref], summary="old")
    _event(db, "c1", "identity", relation, ["dream#1"], summary="newer dream")
    db.conn.commit()
    assert adapter.call("cycle.retrieve")["cycles"] == []
    _event(db, "c1", "identity", relation, [ref], complete=0)
    assert adapter.call("cycle.retrieve")["cycles"][0]["phases"]["identity"] == {"state": "withheld", "reason_code": "incomplete_provenance"}


def test_zero_one_and_many_cycles_factual_comparison(tmp_path):
    db, relation, first, _, _, adapter, _ = _setup(tmp_path)
    second = _conversation(db, relation, instance=_INSTANCE_A, user="alice")
    empty = adapter.call("cycle.retrieve")
    assert empty["cycles"] == [] and empty["comparison"] == {"status": "no_cycles", "pairs": []}
    assert empty["outcome"]["overall"]["label"] == "indeterminate"
    assert empty["transformation_chain"]["complete"] is False
    assert empty["transformation_chain"]["previous_state"]["reason"] == "no_visible_cycle"
    assert empty["retrospective_interpretation"] is None
    _event(db, "c1", "identity", relation, [f"conversation#{first}"], summary="before")
    one = adapter.call("cycle.retrieve")
    assert one["comparison"]["status"] == "single_cycle" and one["comparison"]["pairs"] == []
    assert one["outcome"]["overall"] == {"label": "indeterminate", "reason": "insufficient_cycles",
                                         "basis": "mechanical_factual_classification"}
    assert one["transformation_chain"]["previous_state"]["reason"] == "no_earlier_cycle"
    _event(db, "c2", "identity", relation, [f"conversation#{second}"], summary="after")
    two = adapter.call("cycle.retrieve")
    assert [c["cycle_id"] for c in two["cycles"]] == ["c2", "c1"]  # newest first
    pair = two["comparison"]["pairs"][0]
    assert (pair["newer_cycle_id"], pair["older_cycle_id"]) == ("c2", "c1")
    assert pair["phases"]["identity"] == {
        "newer": "available", "older": "available", "state_changed": False,
        "source_refs_added": [f"conversation#{second}"],
        "source_refs_removed": [f"conversation#{first}"], "source_refs_shared": 0,
        "summary_changed": True}
    # Different verified content is a factual difference, never "stability".
    assert two["outcome"]["per_phase"]["identity"] == {
        "label": "indeterminate", "reason": "content_changed",
        "basis": "mechanical_factual_classification"}
    _event(db, "c3", "identity", relation, [f"conversation#{second}"], summary="after")
    three = adapter.call("cycle.retrieve")
    assert three["outcome"]["per_phase"]["identity"]["label"] == "stability"
    assert three["outcome"]["overall"]["label"] == "stability"
    assert three["comparison"]["pairs"][0]["phases"]["identity"]["summary_changed"] is False
    _event(db, "c4", "identity", relation, [f"conversation#{first}"], summary="before")
    assert adapter.call("cycle.retrieve")["outcome"]["per_phase"]["identity"]["reason"] == "content_changed"
    _event(db, "c5", "identity", relation, [f"conversation#{second}"], summary="after")
    assert adapter.call("cycle.retrieve")["outcome"]["per_phase"]["identity"]["label"] == "reversal"
    # Same summary beyond the clipped text still counts as different content.
    _event(db, "c6", "identity", relation, [f"conversation#{second}"], summary="x" * 400 + "a")
    _event(db, "c7", "identity", relation, [f"conversation#{second}"], summary="x" * 400 + "b")
    clipped = adapter.call("cycle.retrieve")
    assert clipped["outcome"]["per_phase"]["identity"]["reason"] == "content_changed"
    assert clipped["cycles"][0]["phases"]["identity"]["summary"] == \
        clipped["cycles"][1]["phases"]["identity"]["summary"]
    assert clipped["cycles"][0]["phases"]["identity"]["content_truncated"] is True
    assert [c["cycle_id"] for c in adapter.call("cycle.retrieve", {"limit": 2})["cycles"]] == ["c7", "c6"]
    started = adapter.call("cycle.retrieve", {"cycle_id": "c3", "limit": 2})
    assert [c["cycle_id"] for c in started["cycles"]] == ["c3", "c2"]
    assert adapter.call("cycle.retrieve", {"cycle_id": "unknown"})["cycles"] == []
    only = adapter.call("cycle.retrieve", {"phase": "identity"})
    assert all(set(c["phases"]) == {"identity"} for c in only["cycles"])
    # A0: retired phases are no longer valid filters.
    for retired in ("world", "work", "hobby"):
        with pytest.raises(ValueError, match="invalid_arguments"):
            adapter.call("cycle.retrieve", {"phase": retired})


def test_unverified_side_is_indeterminate_never_regression_or_stability(tmp_path):
    db, relation, first, _, _, adapter, _ = _setup(tmp_path)
    ref = [f"conversation#{first}"]
    _event(db, "c1", "identity", relation, ref)
    _event(db, "c1", "will", relation, ref)
    _event(db, "c2", "identity", relation, ref)   # c2 is still in progress: no will yet
    result = adapter.call("cycle.retrieve")
    per_phase = result["outcome"]["per_phase"]
    assert per_phase["identity"]["label"] == "stability"
    assert (per_phase["will"]["label"], per_phase["will"]["reason"]) == (
        "indeterminate", "side_not_verified")
    assert result["outcome"]["overall"]["reason"] == "mixed_phase_outcomes"
    # A newer failed, withheld or incomplete result is not a regression.
    for cycle, kwargs in (("c3", {"status": "failed"}), ("c4", {"complete": 0}),
                          ("c5", {"refs": ["dream#1"]})):
        _event(db, cycle, "identity", relation, kwargs.get("refs", ref),
               status=kwargs.get("status", "success"), complete=kwargs.get("complete", 1))
        identity = adapter.call("cycle.retrieve")["outcome"]["per_phase"]["identity"]
        assert (identity["label"], identity["reason"]) == ("indeterminate", "side_not_verified")
        labels = {item["label"] for item in
                  adapter.call("cycle.retrieve")["outcome"]["per_phase"].values()}
        assert labels.isdisjoint({"regression", "objection"})
    # With no verified result in the window nothing is labelled, least of all "stability".
    _event(db, "c6", "identity", relation, ref, complete=0)
    assert "identity" not in adapter.call("cycle.retrieve")["outcome"]["per_phase"]


def test_transformation_chain_marks_present_and_missing_links(tmp_path):
    db, relation, first, _, _, adapter, _ = _setup(tmp_path)
    second = _conversation(db, relation, instance=_INSTANCE_A, user="alice")
    _event(db, "c1", "identity", relation, [f"conversation#{first}"])
    _event(db, "c2", "rumination_intro", relation, [f"conversation#{second}"])
    chain = adapter.call("cycle.retrieve")["transformation_chain"]
    assert chain["previous_state"]["present"] is True
    assert chain["experience_and_sources"]["evidence"] == [f"conversation#{second}"]
    assert chain["verifiable_elaboration"]["present"] is True
    assert chain["posterior_state"] == {"present": False, "reason": "no_verified_result"}
    assert chain["manifestation_in_new_encounter"] == {
        "present": False, "reason": "not_observable_in_cycle_results"}
    assert "missing_link:posterior_state" in chain["remaining_uncertainty"]
    assert "retrospective_interpretation_not_generated" in chain["remaining_uncertainty"]
    assert chain["complete"] is False


def test_authorized_read_does_not_write_and_refusals_stay_audited(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    _event(db, "c1", "identity", relation, [f"conversation#{conversation}"])
    db.conn.commit()
    counts = lambda: (db.conn.total_changes,
                      db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_events").fetchone()[0],
                      db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0])
    before, statements = counts(), []
    db.conn.set_trace_callback(statements.append)
    adapter.call("cycle.retrieve", {"limit": 2})
    with pytest.raises(ValueError):
        adapter.call("cycle.retrieve", {"limit": 99})
    db.conn.set_trace_callback(None)
    assert counts() == before
    assert not [sql for sql in statements if sql.lstrip().upper().startswith(_WRITES)]
    assert len(adapter.events) == 0
    db.conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?", (relation,))
    db.conn.commit()
    denied = counts()[2]
    with pytest.raises(ValueError):
        adapter.call("cycle.retrieve")
    assert counts()[2] == denied + 1


@pytest.mark.parametrize("args", [{"limit": 0}, {"limit": True}, {"limit": "3"}, {"phase": "dream"},
                                  {"phase": ["identity"]}, {"cycle_id": ""}, {"cycle_id": 5},
                                  {"unknown": 1}, {"participant_user_id": "bob"}])
def test_invalid_arguments_are_refused_without_recording(tmp_path, args):
    db, *_, adapter, _ = _setup(tmp_path)
    with pytest.raises(ValueError):
        adapter.call("cycle.retrieve", args)
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_events").fetchone()[0] == 0


def test_contract_and_inventory_are_compatible(tmp_path):
    *_, adapter, _ = _setup(tmp_path)
    previous = {
        "conversation.exchange", "conversation.compose", "experience.intake",
        "provenance.register_host_anchor", "question.propose", "question.query",
        "question.revise", "elaboration.elaborate", "context.retrieve",
        "correction.apply", "correction.reconcile", "export.export",
        "cycle.record_intention", "cycle.record_result", "cycle.status",
        "observability.query", "will.outbox.poll", "will.outbox.ack", "capabilities",
    }
    assert set(adapter.tools) == previous | {"cycle.retrieve", "will.state"}
    assert len(adapter.tools) == 21
    caps = adapter.capabilities()
    assert caps["cycle_retrieve_read_only"] is True and caps["will_state_read_only"] is True
    assert caps["cycle_status_read_only"] is True
    schema = adapter._tool_schema("cycle.retrieve")
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) >= {"phase", "cycle_id", "limit", "relation_id"}
    assert "required" not in schema
    assert {"cycle.retrieve", "will.state"} <= set(TOOL_DESCRIPTIONS)
    assert set(adapter.tools) <= set(TOOL_DESCRIPTIONS)
