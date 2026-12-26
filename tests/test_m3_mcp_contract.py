"""Regression tests for the additive MCP contract (errors, schemas, limits, truncation)."""
from __future__ import annotations

import inspect
import json

import pytest

from core.db.cognitive_provenance import SOURCE_REF_PREFIXES, SOURCE_REF_RE
from core.db.interiority_store import (
    MAX_CONTEXT_CONTENT_CHARS,
    MAX_CONTEXT_ITEMS,
    MAX_EXPERIENCE_CONTENT_CHARS,
    MAX_HOST_ANCHOR_OPERATION_CHARS,
    MAX_HOST_ANCHOR_VERSION_CHARS,
    MAX_IDEMPOTENCY_KEY_CHARS,
    MAX_SOURCE_REFS,
)
from engines.adapters.openbot_will_adapter import MAX_POLL_LIMIT, MIN_POLL_LIMIT
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.interiority_mcp_errors import (
    ALLOWED_ERROR_CODES,
    CALL_ERROR_ALLOWLIST,
    ERROR_SPECS,
    build_mcp_error,
)
from engines.interiority_requests import check_idempotency_key, check_source_refs
from tests.m2_transport_identity_support import (
    _INSTANCE_A,
    _conversation,
    _db,
    _generator,
    _issued,
    _register,
)


def _setup(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    conversation = _conversation(db, relation, instance=_INSTANCE_A, user="alice")
    issued = _issued(db, "alice", relation, instance=_INSTANCE_A)
    circuit = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    claims = {
        "agent_instance": _INSTANCE_A,
        "participant_user_id": "alice",
        "relation_id": relation,
    }
    return db, relation, conversation, issued, circuit, adapter, claims


def _rpc_call(adapter: InteriorityMCPAdapter, name: str, arguments: dict | None = None, req_id: int = 1):
    return adapter.handle({
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments if arguments is not None else {}},
    })["result"]


def test_source_ref_prefixes_match_canonical_regex():
    expected_regex = rf"^(?:{'|'.join(SOURCE_REF_PREFIXES)})#\d+$"
    assert SOURCE_REF_RE.pattern == expected_regex
    for prefix in SOURCE_REF_PREFIXES:
        assert SOURCE_REF_RE.fullmatch(f"{prefix}#1")
    assert not SOURCE_REF_RE.fullmatch("free-text-ref:2026-12-26:synthetic")


def test_experience_intake_free_text_ref_vs_empty_ref(tmp_path):
    db, _rel, _conv, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    bogus = "inwart-side-chat:2026-12-26:synthetic-ref"

    invalid = _rpc_call(adapter, "experience.intake", {
        **claims,
        "content": "synthetic content",
        "source_refs": [bogus],
        "idempotency_key": "contract-invalid-ref",
    })
    assert invalid["isError"] is True
    assert invalid["content"][0]["text"] == "source_refs_invalid_format"
    err = invalid["error"]
    assert err["code"] == "source_refs_invalid_format"
    assert bogus not in err["message"] and bogus not in err["next_step"]
    for prefix in SOURCE_REF_PREFIXES:
        assert prefix in err["message"], f"missing prefix {prefix} in error.message"
    assert "provenance.register_host_anchor" in err["next_step"]

    for idx, empty_refs in enumerate(([], [""], ["   "])):
        missing = _rpc_call(adapter, "experience.intake", {
            **claims,
            "content": "synthetic content",
            "source_refs": empty_refs,
            "idempotency_key": f"contract-empty-ref-{idx}",
        })
        assert missing["isError"] is True
        assert missing["content"][0]["text"] == "source_refs_required"
        assert missing["error"]["code"] == "source_refs_required"
        assert "provenance.register_host_anchor" in missing["error"]["next_step"]

    # Nothing was written on validation errors.
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0


def test_question_propose_free_text_vs_empty_ref(tmp_path):
    db, _rel, _conv, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    base = {
        **claims,
        "topic": "memoria",
        "the_gap": "Como validar a ancora antes de registrar?",
        "question_kind": "sense_question",
        "source_kind": "conversation",
        "relevance_justification": "teste de contrato MCP",
    }
    invalid = _rpc_call(adapter, "question.propose", {
        **base, "source_refs": ["free-text:not-an-anchor"],
    })
    assert invalid["isError"] is True
    assert invalid["error"]["code"] == "source_refs_invalid_format"

    empty = _rpc_call(adapter, "question.propose", {**base, "source_refs": []})
    assert empty["isError"] is True
    assert empty["error"]["code"] == "source_refs_required"
    assert db.conn.execute("SELECT COUNT(*) FROM knowledge_gaps").fetchone()[0] == 0


def test_check_source_refs_preserves_iterators_lists_and_rejects_invalid():
    # Single-pass iterators must not lose items during empty-input detection.
    assert check_source_refs(iter(["mcp_host#1"])) == ["mcp_host#1"]
    assert check_source_refs(iter(["mcp_host#1", "mcp_host#2"])) == [
        "mcp_host#1",
        "mcp_host#2",
    ]
    assert check_source_refs(
        ref for ref in ["mcp_host#1", "invalid", "experience#2", "mcp_host#1"]
    ) == ["mcp_host#1", "experience#2"]

    # Lists and tuples preserve valid entries in order.
    assert check_source_refs(["mcp_host#1", "experience#3"]) == [
        "mcp_host#1",
        "experience#3",
    ]
    assert check_source_refs(("mcp_host#4",)) == ["mcp_host#4"]

    # Empty or whitespace-only inputs raise source_refs_required.
    for empty in (None, [], (), iter([]), (x for x in ["", "   "]), "", "   ", b"", b"   ", [None, "   "]):
        with pytest.raises(ValueError, match="source_refs_required"):
            check_source_refs(empty)

    # Non-empty invalid inputs raise source_refs_invalid_format.
    for invalid in (
        ["free-text"],
        iter(["bad-1", "bad-2"]),
        "mcp_host#1",
        b"mcp_host#1",
        123,
        0,
        False,
    ):
        with pytest.raises(ValueError, match="source_refs_invalid_format"):
            check_source_refs(invalid)

    # Exceeding MAX_SOURCE_REFS fails for both lists and iterators.
    too_many = [f"mcp_host#{i}" for i in range(1, MAX_SOURCE_REFS + 2)]
    with pytest.raises(ValueError, match="source_refs_too_many"):
        check_source_refs(too_many)
    with pytest.raises(ValueError, match="source_refs_too_many"):
        check_source_refs(iter(too_many))


def test_foreign_relation_and_missing_anchor_share_identical_error_object(tmp_path):
    db, _rel_a, _conv_a, _issued_a, _circuit_a, adapter_a, claims_a = _setup(tmp_path)
    rel_b = _register(db, "bob", instance="other-instance")
    issued_b = _issued(db, "bob", rel_b, instance="other-instance")
    circuit_b = InteriorityCircuit(db, _generator, agent_instance="other-instance")
    adapter_b = InteriorityMCPAdapter(db, circuit_b, issued_b["secret"])

    anchor_b = json.loads(_rpc_call(adapter_b, "provenance.register_host_anchor", {
        "host_operation": "host.turn",
        "operation_version": "1",
    })["content"][0]["text"])["source_ref"]

    foreign_resp = _rpc_call(adapter_a, "experience.intake", {
        **claims_a,
        "content": "synthetic foreign attempt",
        "source_refs": [anchor_b],
        "idempotency_key": "contract-foreign-anchor",
    })
    missing_resp = _rpc_call(adapter_a, "experience.intake", {
        **claims_a,
        "content": "synthetic missing attempt",
        "source_refs": ["mcp_host#999999"],
        "idempotency_key": "contract-missing-anchor",
    })
    assert foreign_resp["isError"] is False and missing_resp["isError"] is False
    assert json.loads(foreign_resp["content"][0]["text"])["lifecycle_state"] == "refused"
    assert json.loads(missing_resp["content"][0]["text"])["lifecycle_state"] == "refused"
    assert foreign_resp["error"] == missing_resp["error"]
    assert foreign_resp["error"]["code"] == "experience_refused"
    assert anchor_b not in json.dumps(foreign_resp["error"])
    assert "mcp_host#999999" not in json.dumps(missing_resp["error"])
    assert "synthetic" not in json.dumps(foreign_resp["error"])

    obs = adapter_a.call("observability.query", {**claims_a, "limit": 2})["items"]
    assert [row["error_code"] for row in obs] == ["experience_refused", "experience_refused"]


def test_every_error_code_has_fixed_message_and_next_step():
    assert CALL_ERROR_ALLOWLIST == ALLOWED_ERROR_CODES - {"operation_failed"}
    for code, (message, next_step) in ERROR_SPECS.items():
        assert isinstance(message, str) and message.strip(), code
        assert isinstance(next_step, str) and next_step.strip(), code
        built = build_mcp_error(code)
        assert built == {"code": code, "message": message, "next_step": next_step}
    # Unknown codes fall back safely without echoing input.
    fallback = build_mcp_error("secret-client-input-123")
    assert fallback["code"] == "invalid_or_refused_request"
    assert "secret-client-input-123" not in json.dumps(fallback)


def test_tool_schemas_required_fields_match_handler_signatures(tmp_path):
    _db_obj, _rel, _conv, _issued_info, circuit, adapter, _claims = _setup(tmp_path)
    tools_reply = adapter.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    schemas = {tool["name"]: tool["inputSchema"] for tool in tools_reply}
    descriptions = {tool["name"]: tool["description"] for tool in tools_reply}

    # Map thin **a forwarding methods on the adapter to their underlying circuit target.
    delegated = {
        "experience.intake": circuit.intake_experience,
        "provenance.register_host_anchor": circuit.register_mcp_host_anchor,
        "question.propose": circuit.propose_question,
        "question.query": circuit.query_questions,
        "question.revise": circuit.revise_question,
        "elaboration.elaborate": circuit.elaborate,
        "context.retrieve": circuit.retrieve_context,
        "correction.apply": circuit.apply_correction,
        "correction.reconcile": circuit.reconcile_correction,
        "export.export": circuit.export_circuit,
    }
    claim_fields = {"agent_instance", "participant_user_id", "relation_id"}

    assert set(schemas) == set(adapter.tools)
    for name, handler in adapter.tools.items():
        target = delegated.get(name, handler)
        sig = inspect.signature(target)
        expected_required = {
            param_name
            for param_name, param in sig.parameters.items()
            if param.default is inspect.Parameter.empty
            and param.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
            and param_name not in claim_fields
        }
        schema = schemas[name]
        declared_required = set(schema.get("required") or [])
        assert declared_required <= set(schema["properties"]), name
        assert declared_required == expected_required, (name, declared_required, expected_required)
        assert descriptions[name].strip(), name

    assert "provenance.register_host_anchor" in descriptions["experience.intake"]
    assert "source_refs" in descriptions["experience.intake"]


def test_capabilities_limits_match_code_constants(tmp_path):
    _db_obj, _rel, _conv, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    caps = adapter.call("capabilities", claims)
    limits = caps["limits"]
    assert limits == {
        "experience_content_max_chars": MAX_EXPERIENCE_CONTENT_CHARS,
        "source_refs_max": MAX_SOURCE_REFS,
        "host_anchor_operation_max_chars": MAX_HOST_ANCHOR_OPERATION_CHARS,
        "host_anchor_version_max_chars": MAX_HOST_ANCHOR_VERSION_CHARS,
        "idempotency_key_max_chars": MAX_IDEMPOTENCY_KEY_CHARS,
        "idempotency_key_format": "non_empty_trimmed_string",
        "will_outbox_poll_min_limit": MIN_POLL_LIMIT,
        "will_outbox_poll_max_limit": MAX_POLL_LIMIT,
        "context_item_content_max_chars": MAX_CONTEXT_CONTENT_CHARS,
        "context_max_items": MAX_CONTEXT_ITEMS,
    }
    # Sanity-check idempotency key rules match check_idempotency_key directly.
    assert check_idempotency_key("  valid-key-123  ") == "valid-key-123"
    with pytest.raises(ValueError, match="idempotency_key_required"):
        check_idempotency_key("   ")
    with pytest.raises(ValueError, match="idempotency_key_too_long"):
        check_idempotency_key("k" * (MAX_IDEMPOTENCY_KEY_CHARS + 1))


def test_context_retrieve_content_truncated_flag(tmp_path):
    db, _rel, _conv, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    anchor = adapter.call("provenance.register_host_anchor", {
        **claims, "host_operation": "host.turn", "operation_version": "1",
    })["source_ref"]
    withheld_anchor = adapter.call("provenance.register_host_anchor", {
        **claims, "host_operation": "host.turn", "operation_version": "2",
    })["source_ref"]

    exact_text = "a" * MAX_CONTEXT_CONTENT_CHARS
    long_text = "b" * (MAX_CONTEXT_CONTENT_CHARS + 57)
    withheld_text = "c" * (MAX_CONTEXT_CONTENT_CHARS + 25)

    exp_exact = adapter.call("experience.intake", {
        **claims, "content": exact_text, "source_refs": [anchor], "idempotency_key": "ctx-exact",
    })["experience_id"]
    exp_long = adapter.call("experience.intake", {
        **claims, "content": long_text, "source_refs": [anchor], "idempotency_key": "ctx-long",
    })["experience_id"]
    exp_withheld = adapter.call("experience.intake", {
        **claims, "content": withheld_text, "source_refs": [withheld_anchor], "idempotency_key": "ctx-withheld",
    })["experience_id"]

    # Remove the second anchor so its item is served with content=None.
    withheld_anchor_id = int(withheld_anchor.rpartition("#")[2])
    db.conn.execute("DELETE FROM interiority_mcp_host_anchors WHERE id = ?", (withheld_anchor_id,))

    ctx = adapter.call("context.retrieve", {**claims, "limit": 2})
    assert ctx["truncated"] is True

    full_ctx = adapter.call("context.retrieve", {**claims, "limit": 10})
    assert full_ctx["truncated"] is False
    by_id = {item["item_id"]: item for item in full_ctx["items"] if item["item_kind"] == "experience"}

    assert by_id[exp_exact]["content"] == exact_text
    assert by_id[exp_exact]["content_truncated"] is False

    assert by_id[exp_long]["content"] == long_text[:MAX_CONTEXT_CONTENT_CHARS]
    assert len(by_id[exp_long]["content"]) == MAX_CONTEXT_CONTENT_CHARS
    assert by_id[exp_long]["content_truncated"] is True
    assert str(len(long_text)) not in json.dumps(by_id[exp_long])

    assert by_id[exp_withheld]["content"] is None
    assert by_id[exp_withheld]["content_truncated"] is False


def test_soft_refusal_envelopes_get_structured_error_over_mcp(tmp_path):
    _db_obj, _rel, _conv, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    adapter.tools["question.propose"] = lambda **_kw: {
        "accepted": False, "reason": "question_admission_refused",
    }
    res = _rpc_call(adapter, "question.propose", {
        **claims,
        "topic": "t",
        "the_gap": "q",
        "question_kind": "sense_question",
        "source_kind": "conversation",
        "relevance_justification": "r",
        "source_refs": ["mcp_host#1"],
    })
    assert res["isError"] is False
    assert res["error"]["code"] == "question_refused"
    assert json.loads(res["content"][0]["text"])["accepted"] is False
