"""Offline acceptance of the explicit M3 MCP adapter and transport boundary."""
from __future__ import annotations

import io
import json

import pytest

from tests.m2_transport_identity_support import (
    _INSTANCE_A, _conversation, _db, _generator, _issued, _register,
)
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter, serve_stdio
from engines.transport_identity import revoke_transport_credential


def _setup(tmp_path, generator=None):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    conversation = _conversation(db, relation, instance=_INSTANCE_A, user="alice")
    issued = _issued(db, "alice", relation)
    circuit = InteriorityCircuit(db, generator or _generator, agent_instance=_INSTANCE_A)
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    claims = {"agent_instance": _INSTANCE_A, "participant_user_id": "alice",
              "relation_id": relation}
    return db, relation, conversation, issued, circuit, adapter, claims


def test_mcp_stdio_handshake_lists_tools_and_requires_credential(tmp_path):
    db, _rel, _conv, issued, circuit, adapter, claims = _setup(tmp_path)
    adapter._credential = ""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "experience.intake", "arguments": {**claims, "content": "privado",
            "source_refs": [f"conversation#{_conv}"], "idempotency_key": "m3-no-auth"}}},
    ]
    source, sink = io.StringIO("\n".join(map(json.dumps, requests))), io.StringIO()
    serve_stdio(adapter, source, sink)
    replies = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert replies[0]["result"]["serverInfo"]["name"] == "jungagent-interiority"
    assert "experience.intake" in [tool["name"] for tool in replies[1]["result"]["tools"]]
    assert replies[2]["result"]["isError"] is True
    assert replies[2]["result"]["content"][0]["text"] == "transport_identity_required"
    assert adapter.events[-1]["status"] == "refused"
    assert issued["secret"] not in repr(adapter.events)
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0
    assert adapter.handle({"jsonrpc": "2.0", "id": 4, "method": "ping"})["result"] == {}
    assert adapter.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    for name, args in (("capabilities", {}), ("cycle.record_intention", {"cycle_ref": "x"})):
        with pytest.raises(ValueError, match="transport_identity_required"):
            adapter.call(name, args)
    adapter._credential = "invalid-credential-value"
    with pytest.raises(ValueError, match="transport_identity_unproven"):
        adapter.call("context.retrieve", claims)


@pytest.mark.parametrize("claim,value,code", [
    ("agent_instance", "other-instance", "agent_instance_authentication_mismatch"),
    ("relation_id", "other-relation", "relation_scope_required_for_production"),
    ("participant_user_id", "mallory", "relation_scope_required_for_production"),
])
def test_adapter_rejects_forged_claims_and_revoked_credentials(tmp_path, claim, value, code):
    db, _rel, _conv, issued, _circuit, adapter, claims = _setup(tmp_path)
    with pytest.raises(ValueError, match=code):
        adapter.call("context.retrieve", {**claims, claim: value})
    revoke_transport_credential(db, issued["credential_id"])
    with pytest.raises(ValueError, match="transport_identity_unproven"):
        adapter.call("context.retrieve", claims)
    assert all(event["status"] == "refused" for event in adapter.events)
    assert issued["secret"] not in repr(adapter.events)


def test_explicit_m3_flow_persists_and_retrieves_without_private_observability(tmp_path):
    _db_obj, _rel, conversation, issued, circuit, adapter, claims = _setup(tmp_path)
    private = "conteudo privado M3 que nao pode ir para observabilidade"
    exp = adapter.call("experience.intake", {
        **claims, "content": private, "source_refs": [f"conversation#{conversation}"],
        "idempotency_key": "m3-experience",
    })
    question = adapter.call("question.propose", {
        **claims, "topic": "memoria", "the_gap": "Como manter continuidade?",
        "question_kind": "sense_question", "source_kind": "conversation",
        "relevance_justification": "fluxo explicito de aceite",
        "source_refs": [f"conversation#{conversation}"],
    })
    result = adapter.call("elaboration.elaborate", {
        **claims, "experience_id": exp["experience_id"], "gap_id": question["gap_id"],
        "idempotency_key": "m3-elaboration", "source_refs": [f"conversation#{conversation}"],
    })
    assert result["status"] == "completed"
    assert adapter.call("question.query", claims)["items"]
    assert adapter.call("context.retrieve", claims)["items"]
    assert adapter.call("export.export", claims)["operation"] == "export.export"
    revised = adapter.call("question.revise", {
        **claims, "gap_id": question["gap_id"], "new_state": "investigating",
    })
    assert revised["question_state"] == "investigating"
    correction = adapter.call("correction.apply", {
        **claims, "idempotency_key": "m3-correction", "action": "correction",
        "target_kind": "experience", "target_id": exp["experience_id"],
        "reason": "revisar material", "source_refs": [f"conversation#{conversation}"],
    })
    decision = [{"record_kind": item["record_kind"], "record_id": item["record_id"],
        "decision": "retained", "material_version": item["material_version"]}
        for item in correction["impacts"]]
    reconciled = adapter.call("correction.reconcile", {
        **claims, "correction_id": correction["correction_id"],
        "reviewer_id": "reviewer", "decisions": decision,
    })
    assert reconciled["status"] == "reconciled"

    # A new adapter models a later explicit session using the same persistent DB.
    later = InteriorityMCPAdapter(circuit.db, circuit, issued["secret"])
    assert later.call("context.retrieve", claims)["items"]
    later.call("cycle.record_intention", {**claims, "cycle_ref": "m3-cycle"})
    cycle = later.call("cycle.record_result", {
        **claims, "cycle_ref": "m3-cycle", "status": "ok"})
    assert cycle["result"] == "ok"
    caps = later.call("capabilities", claims)
    assert caps["automatic_turn_capture"] is False
    assert caps["automatic_prompt_injection"] is False
    assert caps["participant_identity_attestation"] is False
    assert all({"operation", "contract_version", "duration_ms", "status", "error_code",
                "tokens", "cost"} <= event.keys() for event in adapter.events + later.events)
    rendered = repr(adapter.events + later.events)
    assert private not in rendered and issued["secret"] not in rendered


def test_generator_failure_has_no_fabricated_synthesis_and_records_failure(tmp_path):
    def broken(voice, _payload):
        if voice == "coro":
            raise RuntimeError("private generation failure payload")
        return f"texto {voice}"

    _db_obj, _rel, conversation, issued, circuit, adapter, claims = _setup(tmp_path, broken)
    exp = adapter.call("experience.intake", {
        **claims, "content": "experiencia privada", "source_refs": [f"conversation#{conversation}"],
        "idempotency_key": "m3-failure-exp",
    })
    out = adapter.call("elaboration.elaborate", {
        **claims, "experience_id": exp["experience_id"], "idempotency_key": "m3-failure",
        "source_refs": [f"conversation#{conversation}"],
    })
    assert out["status"] in {"partial", "failed"}
    assert not any(item.get("voice") == "coro" and item.get("content")
                   for item in out.get("voices", []))
    assert adapter.events[-1]["status"] == "failed"
    assert adapter.events[-1]["error_code"] == "generation_incomplete"
    assert "private generation failure payload" not in repr(adapter.events)
    assert issued["secret"] not in repr(adapter.events)


def test_adapter_validates_arguments_and_json_rpc_params(tmp_path):
    _db_obj, _rel, _conv, _issued_proof, _circuit, adapter, claims = _setup(tmp_path)
    for invalid in ([], "", 0, False):
        with pytest.raises(ValueError, match="invalid_arguments"):
            adapter.call("capabilities", invalid)
    with pytest.raises(ValueError, match="invalid_arguments"):
        adapter.call("capabilities", {"unexpected": True})
    with pytest.raises(ValueError, match="invalid_arguments"):
        adapter.call("context.retrieve", {**claims, "voice_generator": "no"})
    with pytest.raises(ValueError, match="question_not_found"):
        adapter.call("question.revise", {**claims, "gap_id": 99999999,
                                          "new_state": "investigating"})
    tools = adapter.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    schema = {item["name"]: item["inputSchema"] for item in tools}
    assert schema["correction.reconcile"]["properties"]["correction_id"] == {"type": "integer"}
    assert schema["correction.reconcile"]["properties"]["reviewer_id"] == {"type": "string"}
    for params in (["bad"], {"name": 1}, None):
        response = adapter.handle({"jsonrpc": "2.0", "id": 2,
                                   "method": "tools/call", "params": params})
        assert response["error"]["code"] == -32602
    source, sink = io.StringIO("\n  \n"), io.StringIO()
    serve_stdio(adapter, source, sink)
    assert sink.getvalue() == ""


def test_cycle_records_are_scoped_copied_and_idempotent(tmp_path):
    db, _rel, _conv, proof, circuit, adapter, claims = _setup(tmp_path)
    first = adapter.call("cycle.record_intention", {**claims, "cycle_ref": "same"})
    first["intention"] = "mutated"
    assert adapter.call("cycle.record_intention", {**claims, "cycle_ref": "same"})["intention"] == "recorded"
    result = adapter.call("cycle.record_result", {**claims, "cycle_ref": "same", "status": "ok"})
    assert adapter.call("cycle.record_result", {**claims, "cycle_ref": "same", "status": "ok"}) == result
    with pytest.raises(ValueError, match="cycle_result_conflict"):
        adapter.call("cycle.record_result", {**claims, "cycle_ref": "same", "status": "failed"})
    with pytest.raises(ValueError, match="invalid_arguments"):
        adapter.call("cycle.record_intention", {**claims, "cycle_ref": "   "})

    rel_b = _register(db, "bob", instance=_INSTANCE_A)
    _conversation(db, rel_b, instance=_INSTANCE_A, user="bob")
    proof_b = _issued(db, "bob", rel_b)
    adapter_b = InteriorityMCPAdapter(db, circuit, proof_b["secret"])
    claims_b = {"agent_instance": _INSTANCE_A, "participant_user_id": "bob", "relation_id": rel_b}
    other = adapter_b.call("cycle.record_intention", {**claims_b, "cycle_ref": "same"})
    assert other["result"] is None
    adapter._record_intention(cycle_ref="same", agent_instance=_INSTANCE_A, relation_id=rel_b)
    assert result["result"] == "ok"
    assert len(adapter.cycles) == 2
    assert proof["secret"] not in repr(adapter.events + adapter_b.events)


def test_cycles_and_scoped_observability_survive_adapter_restart(tmp_path):
    db, relation, _conv, proof, circuit, adapter, claims = _setup(tmp_path)
    adapter.call("cycle.record_intention", {**claims, "cycle_ref": "restart"})
    adapter.call("cycle.record_result", {**claims, "cycle_ref": "restart", "status": "ok"})
    restarted = InteriorityMCPAdapter(db, circuit, proof["secret"])
    result = restarted.call("cycle.record_result", {
        **claims, "cycle_ref": "restart", "status": "ok"})
    assert result["result"] == "ok"
    with pytest.raises(ValueError, match="cycle_result_conflict"):
        restarted.call("cycle.record_result", {
            **claims, "cycle_ref": "restart", "status": "failed"})
    observed = restarted.call("observability.query", {**claims, "limit": 500})
    assert observed["items"]
    assert all(row["operation"] in restarted.tools for row in observed["items"])
    assert all("restart" not in repr(row) and proof["secret"] not in repr(row)
               for row in observed["items"])
    rel_b = _register(db, "bob", instance=_INSTANCE_A)
    _conversation(db, rel_b, instance=_INSTANCE_A, user="bob")
    proof_b = _issued(db, "bob", rel_b)
    other = InteriorityMCPAdapter(db, circuit, proof_b["secret"])
    other_claims = {"agent_instance": _INSTANCE_A, "participant_user_id": "bob",
                    "relation_id": rel_b}
    assert other.call("observability.query", other_claims)["items"] == []
    assert relation != rel_b


def test_adapter_records_explicit_generator_metrics_without_payload(tmp_path):
    def generator(voice, _payload):
        return f"safe {voice}"
    generator.last_metrics = {"tokens": 27, "cost": 0.004}
    _db_obj, _rel, conversation, proof, _circuit, adapter, claims = _setup(tmp_path, generator)
    exp = adapter.call("experience.intake", {**claims, "content": "private text",
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "metric-exp"})
    adapter.call("elaboration.elaborate", {**claims, "experience_id": exp["experience_id"],
        "idempotency_key": "metric-run", "source_refs": [f"conversation#{conversation}"]})
    row = adapter.call("observability.query", claims)["items"][0]
    assert (row["tokens"], row["cost"]) == (27, 0.004)
    assert "private text" not in repr(adapter.events)
    assert proof["secret"] not in repr(adapter.events)


def test_elaboration_fails_closed_without_configured_generator(tmp_path):
    db, _rel, conversation, proof, _circuit, _adapter, claims = _setup(tmp_path)
    circuit = InteriorityCircuit(db, None, agent_instance=_INSTANCE_A)
    adapter = InteriorityMCPAdapter(db, circuit, proof["secret"])
    with pytest.raises(ValueError, match="voice_generator_required"):
        adapter.call("elaboration.elaborate", {**claims, "idempotency_key": "no-generator",
            "source_refs": [f"conversation#{conversation}"]})
    assert adapter.events[-1]["status"] == "refused"


def test_refused_intake_is_recorded_without_private_anchor_details(tmp_path):
    _db_obj, _rel, _conv, _issued_proof, _circuit, adapter, claims = _setup(tmp_path)
    result = adapter.call("experience.intake", {
        **claims, "content": "conteudo confidencial", "source_refs": ["conversation#999999"],
        "idempotency_key": "m3-refused-anchor",
    })
    assert result["lifecycle_state"] == "refused"
    assert adapter.events[-1]["status"] == "refused"
    assert adapter.events[-1]["error_code"] == "experience_refused"
    assert "conteudo confidencial" not in repr(adapter.events)


@pytest.mark.parametrize("name,result,expected_code", [
    ("question.propose", {"accepted": False, "reason": "question_admission_refused"}, "question_refused"),
    ("question.query", {"scope": None, "reason": "relation_scope_required_for_production"},
     "relation_scope_required_for_production"),
    ("export.export", {"scope": None, "reason": "private details must not leak"}, "scope_refused"),
])
def test_refusal_envelopes_are_observed_without_private_reason(tmp_path, name, result, expected_code):
    _db_obj, _rel, _conv, _proof, _circuit, adapter, claims = _setup(tmp_path)
    adapter.tools[name] = lambda **_kwargs: result
    assert adapter.call(name, claims) == result
    assert adapter.events[-1]["status"] == "refused"
    assert adapter.events[-1]["error_code"] == expected_code
    assert "private details" not in repr(adapter.events)
