"""will.state: scoped, read-only evolution of the three wills (synthetic data only)."""
import json

import pytest

from tests.test_m3_mcp_adapter import _setup
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _issued, _register
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter

_WRITES = ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "REPLACE", "DROP")
_SCORES = {"saber": (0.6, 0.2, 0.2), "relacionar": (0.2, 0.6, 0.2), "expressar": (0.2, 0.2, 0.6)}


def _will(db, cycle, relation, dominant="saber", constrained="expressar", *, scores=None,
          participant="alice", instance=_INSTANCE_A, scope="relation", summary="default",
          status="generated", text="private prose", stance="curious"):
    saber, relacionar, expressar = scores or _SCORES[dominant]
    if summary == "default":
        summary = {"has_dream": 0, "has_world": 1}
    return db.conn.execute(
        "INSERT INTO agent_will_states (user_id,cycle_id,phase,status,saber_score,relacionar_score,"
        "expressar_score,dominant_will,secondary_will,constrained_will,will_conflict,"
        "attention_bias_note,daily_text,source_summary_json,agent_stance,agent_instance,relation_id,"
        "scope_kind) VALUES (?,?,'will',?,?,?,?,?,'relacionar',?,?,?,?,?,?,?,?,?)",
        (participant, cycle, status, saber, relacionar, expressar, dominant, constrained, text, text,
         text, summary if isinstance(summary, str) else json.dumps(summary), stance, instance,
         relation if scope == "relation" else None, scope),
    ).lastrowid


def _client(db, circuit, name, *, instance=_INSTANCE_A):
    relation = _register(db, name, instance=instance)
    if instance != _INSTANCE_A:
        circuit = InteriorityCircuit(db, circuit.voice_generator, agent_instance=instance)
    return relation, InteriorityMCPAdapter(db, circuit, _issued(db, name, relation, instance=instance)["secret"])


def test_reads_three_wills_without_prose_and_with_flag_reported_only(tmp_path):
    db, relation, *_, adapter, _ = _setup(tmp_path)
    _will(db, "c1", relation, "saber", "expressar")
    db.conn.commit()
    result = adapter.call("will.state")
    current = result["current"]
    assert current["state"] == "available" and current["cycle_id"] == "c1"
    assert current["scores"] == {"saber": 0.6, "relacionar": 0.2, "expressar": 0.2}
    assert (current["dominant_will"], current["constrained_will"]) == ("saber", "expressar")
    assert current["epistemic_status"] == "validated_deliberation"
    assert result["read_only"] is True and result["authorizes_action"] is False
    assert result["text_withheld"] is True and result["retrospective_interpretation"] is None
    assert "private prose" not in json.dumps(result) and "has_world" not in json.dumps(result)
    assert set(result["admitted_outcomes"]) == {
        "stability", "objection", "regression", "reversal", "indeterminate"}


def test_isolation_between_relations_instances_and_unproven_rows(tmp_path):
    db, relation, _, _, circuit, adapter, _ = _setup(tmp_path)
    bob_rel, bob = _client(db, circuit, "bob")
    carol_rel, carol = _client(db, circuit, "carol", instance="other_instance")
    _will(db, "c1", relation, "saber")
    _will(db, "c1", bob_rel, "relacionar", participant="bob")
    _will(db, "c1", carol_rel, "expressar", participant="carol", instance="other_instance")
    # Not ownership proof: global/legacy rows, another participant, a foreign instance stamp.
    _will(db, "c2", relation, "expressar", scope="global")
    _will(db, "c3", relation, "expressar", participant="bob")
    _will(db, "c4", relation, "expressar", instance="other_instance")
    _will(db, "c5", bob_rel, "expressar", participant="alice")
    db.conn.commit()
    for name, client, wanted in (("alice", adapter, "saber"), ("bob", bob, "relacionar"),
                                 ("carol", carol, "expressar")):
        result = client.call("will.state")
        assert [c["cycle_id"] for c in result["cycles"]] == ["c1"], name
        assert result["current"]["dominant_will"] == wanted, name
    with pytest.raises(ValueError):
        adapter.call("will.state", {"relation_id": bob_rel})


@pytest.mark.parametrize("summary", [{"has_dream": 1}, {"has_world": 1}, "not json", None, [],
                                     {"has_dream": True}, {"has_dream": "0"}])
def test_dream_gate_withholds_without_reason_and_never_shows_older_as_current(tmp_path, summary):
    db, relation, *_, adapter, _ = _setup(tmp_path)
    _will(db, "c1", relation, "saber")
    _will(db, "c2", relation, "expressar", summary=summary)
    db.conn.commit()
    result = adapter.call("will.state")
    assert result["current"] == {"state": "withheld"}
    assert result["cycles"][0] == {"state": "withheld"}
    assert result["outcome"]["label"] == "indeterminate"
    assert result["comparison"]["pairs"] == [] and result["comparison"]["complete"] is False
    assert "expressar" not in json.dumps(result["current"])


def test_summary_source_refs_must_be_verified_and_free_of_dream_lineage(tmp_path):
    db, relation, conversation, _, circuit, adapter, _ = _setup(tmp_path)
    bob_rel, _ = _client(db, circuit, "bob")
    bob_conv = _conversation(db, bob_rel, instance=_INSTANCE_A, user="bob")
    good = {"has_dream": 0, "source_refs": [f"conversation#{conversation}"]}
    for cycle, refs in (("c1", good["source_refs"]), ("c2", ["dream#1"]),
                        ("c3", [f"conversation#{bob_conv}"]), ("c4", []), ("c5", ["will_state#1"])):
        _will(db, cycle, relation, summary={"has_dream": 0, "source_refs": refs})
    db.conn.commit()
    states = {c: adapter.call("will.state", {"limit": 10})["cycles"] for c in ("all",)}["all"]
    by_state = [entry["state"] for entry in states]  # newest first: c5..c1
    assert by_state == ["withheld", "withheld", "withheld", "withheld", "available"]


def test_zero_one_and_many_cycles_factual_comparison(tmp_path):
    db, relation, *_, adapter, _ = _setup(tmp_path)
    empty = adapter.call("will.state")
    assert empty["current"] == {"state": "not_run"} and empty["cycles"] == []
    assert empty["comparison"]["status"] == "no_cycles"
    assert empty["outcome"]["label"] == "indeterminate"
    _will(db, "c1", relation, "saber", "expressar")
    one = adapter.call("will.state")
    assert one["comparison"]["status"] == "single_cycle" and one["comparison"]["pairs"] == []
    assert one["outcome"]["reason"] == "insufficient_cycles"
    _will(db, "c2", relation, "saber", "expressar", scores=(0.61, 0.2, 0.19))
    two = adapter.call("will.state")
    assert two["comparison"]["status"] == "compared" and two["outcome"]["label"] == "stability"
    pair = two["comparison"]["pairs"][0]
    assert pair["score_deltas"] == {"saber": 0.01, "relacionar": 0.0, "expressar": -0.01}
    assert (pair["newer_cycle_id"], pair["older_cycle_id"]) == ("c2", "c1")
    assert pair["heuristic_involved"] is False
    _will(db, "c3", relation, "saber", "expressar", scores=(0.4, 0.3, 0.3))
    assert adapter.call("will.state")["outcome"]["label"] == "regression"
    _will(db, "c4", relation, "relacionar", "expressar")
    assert adapter.call("will.state")["outcome"] == {
        "label": "indeterminate", "reason": "change_without_pattern",
        "basis": "mechanical_factual_classification"}
    _will(db, "c5", relation, "saber", "expressar")   # saber -> relacionar -> saber
    assert adapter.call("will.state")["outcome"]["label"] == "reversal"
    _will(db, "c6", relation, "relacionar", "saber")  # prior dominant now constrained
    assert adapter.call("will.state")["outcome"]["label"] == "objection"
    assert [c["cycle_id"] for c in adapter.call("will.state", {"limit": 2})["cycles"]] == ["c6", "c5"]


def test_hidden_state_is_not_bridged_and_heuristic_states_are_flagged(tmp_path):
    db, relation, *_, adapter, _ = _setup(tmp_path)
    _will(db, "c1", relation, "saber")
    _will(db, "c2", relation, "relacionar", summary={"has_dream": 1})
    _will(db, "c3", relation, "saber", status="fallback")
    db.conn.commit()
    result = adapter.call("will.state")
    assert result["comparison"]["pairs"] == [] and result["comparison"]["complete"] is False
    assert result["outcome"]["reason"] == "insufficient_cycles"
    assert result["current"]["epistemic_status"] == "heuristic_contingency"
    _will(db, "c4", relation, "saber", status="fallback")
    flagged = adapter.call("will.state")["comparison"]["pairs"][0]
    assert flagged["heuristic_involved"] is True


def _snapshot(db):
    tables = [row[0] for row in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('will_delivery_outbox','agent_dreams','interiority_mcp_events')")]
    return db.conn.total_changes, {t: db.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                   for t in tables}


def test_identical_with_proactivity_off_and_on_and_never_acts_or_writes(tmp_path):
    db, relation, *_, adapter, _ = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="Synthetic")
    _will(db, "c1", relation, "saber")
    _will(db, "c2", relation, "relacionar", "saber")
    db.conn.commit()
    outputs = {}
    for enabled in (False, True):
        db.update_agent_instance_proactivity(_INSTANCE_A, enabled)
        before, statements = _snapshot(db), []
        db.conn.set_trace_callback(statements.append)
        outputs[enabled] = adapter.call("will.state")
        db.conn.set_trace_callback(None)
        assert _snapshot(db) == before
        assert not [sql for sql in statements if sql.lstrip().upper().startswith(_WRITES)]
        assert outputs[enabled]["authorizes_action"] is False
        assert outputs[enabled]["proactivity_enabled"] is enabled
    off, on = dict(outputs[False]), dict(outputs[True])
    off.pop("proactivity_enabled"), on.pop("proactivity_enabled")
    assert off == on and off["current"]["state"] == "available"
    assert len(adapter.events) == 0


def test_refusals_are_audited_and_invalid_arguments_are_not_recorded(tmp_path):
    db, relation, *_, adapter, _ = _setup(tmp_path)
    for args in ({"limit": 0}, {"limit": 11}, {"limit": True}, {"limit": "2"}, {"phase": "will"}):
        with pytest.raises(ValueError):
            adapter.call("will.state", args)
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_events").fetchone()[0] == 0
    db.conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?", (relation,))
    db.conn.commit()
    before = db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0]
    with pytest.raises(ValueError):
        adapter.call("will.state")
    assert db.conn.execute("SELECT COUNT(*) FROM transport_access_events").fetchone()[0] == before + 1
    schema = adapter._tool_schema("will.state")
    assert schema["additionalProperties"] is False and set(schema["properties"]) >= {"limit"}
