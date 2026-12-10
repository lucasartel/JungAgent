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
    assert circuit.export_circuit(**claims)["operation"] == "export.export"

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
