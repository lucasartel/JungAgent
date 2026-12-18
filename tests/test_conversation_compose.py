"""Synthetic acceptance coverage for the explicit compose MCP tool."""
import json
import time
import pytest

from tests.test_m3_mcp_adapter import _setup
from engines import interiority_mcp_adapter as adapter_module


class ComposeEngine:
    def __init__(self, *, fail_antithesis=False, delay=0):
        self.fail_antithesis = fail_antithesis
        self.delay = delay
        self.calls = 0
        self.scope = None

    def _conversation_continuity_text(self, history, user_input):
        return "histórico sintético" if history else ""

    def _infer_active_speech_act(self, _user_input):
        return "information_request"

    def _generate_thesis(self, user_input, history):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return {"text": "canto sintético"}

    def build_active_memory_dossier(self, participant, user_input, thesis, history,
                                    *, relation_id, scoped_only):
        assert scoped_only is True
        self.scope = (participant, relation_id)
        return {"text": "dossiê sintético"}

    def _generate_antithesis(self, *args, **kwargs):
        if self.fail_antithesis:
            raise RuntimeError("synthetic provider failure")
        return {"parsed": {"response_direction": "examinar"}}

    def _build_agent_identity_text(self, participant, user_input, **kwargs):
        self.identity_options = kwargs
        return "identidade sintética"

    def _get_admin_user_id(self):
        return "test_admin_ci"


def test_compose_success_is_idempotent_and_returns_only_size_metadata(tmp_path):
    db, relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    engine = ComposeEngine()
    adapter.conversation_engine = engine
    args = {"user_input": "pergunta sintética", "idempotency_key": "compose-1",
            "chat_history": [{"role": "user", "content": "histórico"}]}
    first = adapter.call("conversation.compose", args)
    second = adapter.call("conversation.compose", args)
    assert second == first
    assert {
        "identity_block", "chat_history_text", "memory_dossier", "thesis",
        "antithesis", "speech_act", "warnings", "timings_ms", "sizes",
        "dream_delivered", "dream_id", "idempotency_key",
    } <= set(first)
    listed = adapter.handle({"jsonrpc": "2.0", "id": 99, "method": "tools/list"})
    schema = next(tool["inputSchema"] for tool in listed["result"]["tools"]
                  if tool["name"] == "conversation.compose")
    assert "agent_instance" not in schema["properties"]
    assert "relation_id" not in schema["properties"]
    assert engine.calls == 1
    assert engine.scope == ("alice", relation)
    assert first["sizes"] == {
        "identity_block_chars": len(first["identity_block"]),
        "memory_dossier_chars": len(first["memory_dossier"]),
        "thesis_chars": len(first["thesis"]),
        "antithesis_chars": len(json.dumps(first["antithesis"], ensure_ascii=False)),
        "chat_history_chars": len(first["chat_history_text"]),
    }
    assert all(value > 0 for value in first["sizes"].values())
    assert first["dream_delivered"] is False
    assert first["dream_id"] is None
    assert "identidade sintética" not in json.dumps(first["sizes"])
    with pytest.raises(ValueError, match="idempotency_key_conflict"):
        adapter.call("conversation.compose", {**args, "user_input": "outro pedido"})
    assert engine.calls == 1


def test_compose_antithesis_failure_degrades_with_warning(tmp_path):
    _db, _relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    engine = ComposeEngine(fail_antithesis=True)
    adapter.conversation_engine = engine
    result = adapter.call("conversation.compose", {
        "user_input": "pedido sintético", "idempotency_key": "compose-weak"})
    assert result["thesis"] == "canto sintético"
    assert result["memory_dossier"] == "dossiê sintético"
    assert result["warnings"] == ["antithesis_failed"]


def test_compose_rejects_free_relation_claim_and_does_not_call_engine(tmp_path):
    _db, _relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    engine = ComposeEngine()
    adapter.conversation_engine = engine
    with pytest.raises(ValueError, match="invalid_arguments"):
        adapter.call("conversation.compose", {
            "user_input": "pedido", "idempotency_key": "compose-scope",
            "relation_id": "another-relation"})
    assert engine.calls == 0


def test_compose_timeout_is_clear_and_does_not_return_partial_package(tmp_path, monkeypatch):
    _db, _relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    adapter.conversation_engine = ComposeEngine(delay=0.15)
    monkeypatch.setattr(adapter_module, "COMPOSE_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(ValueError, match="conversation_compose_timeout"):
        adapter.call("conversation.compose", {
            "user_input": "pedido", "idempotency_key": "compose-timeout"})
    time.sleep(0.2)
    with pytest.raises(ValueError, match="conversation_compose_in_progress"):
        adapter.call("conversation.compose", {
            "user_input": "pedido", "idempotency_key": "compose-timeout"})
