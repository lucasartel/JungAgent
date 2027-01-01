"""Synthetic acceptance coverage for the explicit compose MCP tool."""
import json
import logging
import time
from types import SimpleNamespace
import pytest

from tests.test_m3_mcp_adapter import _setup
from tests.m2_transport_identity_support import (
    _INSTANCE_A, _INSTANCE_B, _db, _generator, _issued, _register,
)
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines import interiority_mcp_adapter as adapter_module
from engines.conversation_compose import compose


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
    assert engine.identity_options["mark_dream_delivered"] is False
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


def test_compose_uses_only_credential_instance_and_relation(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    issued_a = _issued(db, "alice", rel_a, instance=_INSTANCE_A)
    issued_b = _issued(db, "alice", rel_b, instance=_INSTANCE_B)
    circuit_a = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_B)
    adapter_a = InteriorityMCPAdapter(db, circuit_a, issued_a["secret"])
    adapter_b = InteriorityMCPAdapter(db, circuit_b, issued_b["secret"])
    engine_a, engine_b = ComposeEngine(), ComposeEngine()
    adapter_a.conversation_engine = engine_a
    adapter_b.conversation_engine = engine_b
    args = {"user_input": "pergunta", "idempotency_key": "same-key"}
    result_a = adapter_a.call("conversation.compose", args)
    result_b = adapter_b.call("conversation.compose", args)
    assert engine_a.scope == ("alice", rel_a)
    assert engine_b.scope == ("alice", rel_b)
    assert result_a["idempotency_key"] == result_b["idempotency_key"] == "same-key"
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_mcp_compositions "
        "WHERE agent_instance=?", (_INSTANCE_A,)
    ).fetchone()[0] == 1
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_mcp_compositions "
        "WHERE agent_instance=?", (_INSTANCE_B,)
    ).fetchone()[0] == 1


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


def test_compose_retries_failed_idempotency_key_with_same_payload(tmp_path):
    _db, _relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)

    class FailOnceEngine(ComposeEngine):
        def _generate_thesis(self, user_input, history):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("synthetic transient failure")
            return {"text": "canto recuperado"}

    engine = FailOnceEngine()
    adapter.conversation_engine = engine
    args = {"user_input": "mesmo payload", "idempotency_key": "retry-after-fail"}
    with pytest.raises(ValueError, match="conversation_compose_failed"):
        adapter.call("conversation.compose", args)
    assert adapter.db.conn.execute(
        "SELECT status FROM interiority_mcp_compositions WHERE idempotency_key=?",
        (args["idempotency_key"],),
    ).fetchone()[0] == "failed"

    package = adapter.call("conversation.compose", args)
    assert package["thesis"] == "canto recuperado"
    assert package["memory_dossier"] == "dossiê sintético"
    assert engine.calls == 2
    assert adapter.db.conn.execute(
        "SELECT status FROM interiority_mcp_compositions WHERE idempotency_key=?",
        (args["idempotency_key"],),
    ).fetchone()[0] == "completed"


def test_compose_failed_key_still_rejects_different_payload(tmp_path):
    _db, _relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)

    class AlwaysFailEngine(ComposeEngine):
        def _generate_thesis(self, user_input, history):
            self.calls += 1
            raise RuntimeError("synthetic failure")

    engine = AlwaysFailEngine()
    adapter.conversation_engine = engine
    with pytest.raises(ValueError, match="conversation_compose_failed"):
        adapter.call("conversation.compose", {
            "user_input": "pedido original", "idempotency_key": "failed-conflict"})
    with pytest.raises(ValueError, match="idempotency_key_conflict"):
        adapter.call("conversation.compose", {
            "user_input": "pedido alterado", "idempotency_key": "failed-conflict"})
    assert engine.calls == 1


def test_admin_openbot_composition_runs_real_identity_assembly(tmp_path):
    from core.engine import JungianEngine
    from instance_config import ADMIN_USER_ID

    db = _db(tmp_path)
    relation = _register(db, ADMIN_USER_ID, instance="jung_openbot")
    engine = JungianEngine.__new__(JungianEngine)
    engine.db = db
    engine._get_admin_user_id = lambda: ADMIN_USER_ID
    engine._conversation_continuity_text = lambda history, text: ""
    engine._infer_active_speech_act = lambda text: "information_request"
    engine._generate_thesis = lambda text, history: {"text": "thesis"}
    engine.build_active_memory_dossier = lambda *args, **kwargs: {"text": "dossier"}
    engine._generate_antithesis = lambda *args, **kwargs: {"parsed": {"response_direction": "test"}}
    engine.identity_context_builder = SimpleNamespace(
        build_context_summary_for_llm_v2=lambda **kwargs: "identity context " * 12
    )
    package = compose(
        engine, db, instance="jung_openbot", relation=relation,
        participant=ADMIN_USER_ID, user_input="SENTINELA_X7Q9",
    )
    assert package["identity_block"]


def _switch_dream_reading(db, on, instance="jung_openbot"):
    """The per-instance I2 opt-in (default off) that gates the legacy dream delivery."""
    db.conn.execute(
        "INSERT OR IGNORE INTO agent_instances (instance_id, display_name, status, created_at, "
        "updated_at) VALUES (?, ?, 'active', datetime('now'), datetime('now'))",
        (instance, instance))
    db.conn.execute("UPDATE agent_instances SET dream_reading_enabled=? WHERE instance_id=?",
                    (1 if on else 0, instance))
    db.conn.commit()


def _real_dream(db, relation, *, refs="own", user=None, **kwargs):
    """A pending dream written by the real producer ``save_dream`` (admin Relation)."""
    from instance_config import ADMIN_USER_ID
    from tests.m2_transport_identity_support import _conversation

    user = str(user or ADMIN_USER_ID)
    if refs == "own":
        refs = [f"conversation#{_conversation(db, relation, instance='jung_openbot', user=user)}"]
    dream_id = db.save_dream(user, "synthetic dream", "synthetic", relation_id=relation,
                             agent_instance="jung_openbot", source_refs=refs, **kwargs)
    db.conn.execute("UPDATE agent_dreams SET extracted_insight='pending synthetic insight' "
                    "WHERE id=?", (dream_id,))
    db.conn.commit()
    return dream_id


def _legacy_dream_world(tmp_path):
    from core.engine import JungianEngine
    from instance_config import ADMIN_USER_ID

    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    relation = _register(db, ADMIN_USER_ID, instance="jung_openbot")
    issued = _issued(db, ADMIN_USER_ID, relation, instance="jung_openbot")
    circuit = InteriorityCircuit(db, _generator, agent_instance="jung_openbot")
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    dream_id = _real_dream(db, relation)
    engine = JungianEngine.__new__(JungianEngine)
    engine.db = db
    engine._get_admin_user_id = lambda: ADMIN_USER_ID
    engine._conversation_continuity_text = lambda history, text: ""
    engine._infer_active_speech_act = lambda text: "information_request"
    engine._generate_thesis = lambda text, history: {"text": "thesis"}
    engine.build_active_memory_dossier = lambda *args, **kwargs: {"text": "dossier"}
    engine._generate_antithesis = lambda *args, **kwargs: {"parsed": {"response_direction": "test"}}
    engine.identity_context_builder = SimpleNamespace(
        build_context_summary_for_llm_v2=lambda **kwargs: "identity context " * 12
    )
    adapter.conversation_engine = engine
    return db, adapter, dream_id


def test_legacy_admin_dream_is_neither_delivered_nor_consumed_with_the_switch_off(tmp_path):
    """I2: dream_reading_enabled=0 (default) keeps the dream out of the package entirely."""
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    for n in range(2):
        out = adapter.call("conversation.compose", {
            "user_input": f"turn {n}", "idempotency_key": f"off-{n}"})
        assert out["dream_id"] is None and out["dream_delivered"] is False
        assert "pending synthetic insight" not in json.dumps(out, ensure_ascii=False)
    assert db.conn.execute("SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
                           ).fetchone()["status"] == "pending"


def test_switching_off_stops_the_replay_of_a_package_that_carried_a_dream(tmp_path):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    first = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "r-1"})
    assert first["dream_id"] == dream_id and first["dream_delivered"] is True
    _switch_dream_reading(db, False)
    replay = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "r-1"})
    assert replay["dream_id"] is None and replay["dream_delivered"] is False
    assert replay["identity_block"] == "" and "dream_reading_disabled" in replay["warnings"]


def test_admin_pending_dream_repeats_across_new_compose_keys_before_fix(tmp_path):
    """Regression reproducer: each distinct host turn sees the pending dream."""
    from core.engine import JungianEngine
    from instance_config import ADMIN_USER_ID

    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    relation = _register(db, ADMIN_USER_ID, instance="jung_openbot")
    issued = _issued(db, ADMIN_USER_ID, relation, instance="jung_openbot")
    circuit = InteriorityCircuit(db, _generator, agent_instance="jung_openbot")
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    dream_id = _real_dream(db, relation)
    engine = JungianEngine.__new__(JungianEngine)
    engine.db = db
    engine._get_admin_user_id = lambda: ADMIN_USER_ID
    engine._conversation_continuity_text = lambda history, text: ""
    engine._infer_active_speech_act = lambda text: "information_request"
    engine._generate_thesis = lambda text, history: {"text": "thesis"}
    engine.build_active_memory_dossier = lambda *args, **kwargs: {"text": "dossier"}
    engine._generate_antithesis = lambda *args, **kwargs: {"parsed": {"response_direction": "test"}}
    engine.identity_context_builder = SimpleNamespace(
        build_context_summary_for_llm_v2=lambda **kwargs: "identity context " * 12
    )
    adapter.conversation_engine = engine
    _switch_dream_reading(db, True)

    original_thesis = engine._generate_thesis
    engine._generate_thesis = lambda *_: (_ for _ in ()).throw(RuntimeError("synthetic failure"))
    with pytest.raises(ValueError, match="conversation_compose_failed"):
        adapter.call("conversation.compose", {
            "user_input": "failed turn", "idempotency_key": "dream-failed"})
    assert db.conn.execute(
        "SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
    ).fetchone()["status"] == "pending"
    engine._generate_thesis = original_thesis

    first = adapter.call("conversation.compose", {"user_input": "turn one", "idempotency_key": "dream-1"})
    second = adapter.call("conversation.compose", {"user_input": "turn two", "idempotency_key": "dream-2"})
    assert first["dream_id"] == dream_id
    assert first["dream_delivered"] is True
    assert second["dream_id"] is None
    assert db.conn.execute(
        "SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
    ).fetchone()["status"] == "delivered"
    replay = adapter.call("conversation.compose", {
        "user_input": "turn one", "idempotency_key": "dream-1"})
    assert replay == first


def test_admin_compose_failure_log_contains_stage_and_no_prompt(caplog, tmp_path):
    from core.engine import JungianEngine
    from instance_config import ADMIN_USER_ID

    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    relation = _register(db, ADMIN_USER_ID, instance="jung_openbot")
    issued = _issued(db, ADMIN_USER_ID, relation, instance="jung_openbot")
    circuit = InteriorityCircuit(db, _generator, agent_instance="jung_openbot")
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    engine = JungianEngine.__new__(JungianEngine)
    engine.db = db
    engine._get_admin_user_id = lambda: ADMIN_USER_ID
    engine._conversation_continuity_text = lambda history, text: ""
    engine._infer_active_speech_act = lambda text: "information_request"
    engine._generate_thesis = lambda text, history: {"text": "synthetic thesis"}
    engine.build_active_memory_dossier = lambda *args, **kwargs: {"text": "synthetic dossier"}
    engine._generate_antithesis = lambda *args, **kwargs: {"parsed": {"response_direction": "test"}}
    engine.identity_context_builder = SimpleNamespace(
        build_context_summary_for_llm_v2=lambda **kwargs: "identity context " * 12
    )
    engine._build_ism_prompt_context = lambda *_: (_ for _ in ()).throw(
        RuntimeError("SENTINELA_X7Q9 must not be logged")
    )
    adapter.conversation_engine = engine

    with pytest.raises(ValueError, match="conversation_compose_failed"):
        adapter.call("conversation.compose", {
            "user_input": "SENTINELA_X7Q9", "idempotency_key": "secretkey-prefix-test"})
    assert "stage=identity" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "key_prefix=secretke" in caplog.text
    assert "SENTINELA_X7Q9" not in caplog.text
    assert "must not be logged" not in caplog.text


def test_llm_provider_errors_do_not_log_prompt_or_exception_text(caplog):
    from core.engine import JungianEngine

    class FailingProvider:
        def create(self, **_kwargs):
            raise RuntimeError("sensitive-conversation-content")

    engine = JungianEngine.__new__(JungianEngine)
    engine.openrouter_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=FailingProvider().create))
    )
    engine.anthropic_client = SimpleNamespace(
        messages=SimpleNamespace(create=FailingProvider().create)
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError, match="conversation_llm_unavailable_after_fallback"):
            engine._call_conversation_llm("prompt-private-example")
    assert "sensitive-conversation-content" not in caplog.text
    assert "prompt-private-example" not in caplog.text


def _status(db, dream_id):
    return db.conn.execute("SELECT status FROM agent_dreams WHERE id=?",
                           (dream_id,)).fetchone()["status"]


def test_legacy_dream_text_and_id_come_from_one_verified_source(tmp_path):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    out = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "one-1"})
    assert out["dream_id"] == dream_id and out["dream_delivered"] is True
    assert f"dream#{dream_id}" in out["identity_block"]
    assert "pending synthetic insight" in out["identity_block"]
    assert _status(db, dream_id) == "delivered"


@pytest.mark.parametrize("shape", ["no_participant", "no_sources", "bad_sources",
                                   "aggregate_origin", "other_relation", "erased_text"])
def test_legacy_dream_without_proof_is_neither_shown_nor_consumed(tmp_path, shape):
    """The switch is on, but an unproven dream (global/aggregate/no roots) is not delivered."""
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    sql = {
        "no_participant": "UPDATE agent_dreams SET origin_participant_user_id=NULL WHERE id=?",
        "no_sources": "UPDATE agent_dreams SET source_refs_json='[]' WHERE id=?",
        "bad_sources": "UPDATE agent_dreams SET source_refs_json='[\"conversation#99999\"]' "
                       "WHERE id=?",
        "aggregate_origin": "UPDATE agent_dreams SET origin_class='authorized_aggregate', "
                            "origin_relation_id=NULL WHERE id=?",
        "other_relation": "UPDATE agent_dreams SET origin_relation_id='other-relation' "
                          "WHERE id=?",
        "erased_text": "UPDATE agent_dreams SET dream_content='' WHERE id=?",
    }[shape]
    db.conn.execute(sql, (dream_id,))
    db.conn.commit()
    out = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "np-1"})
    assert out["dream_id"] is None and out["dream_delivered"] is False
    assert "pending synthetic insight" not in json.dumps(out, ensure_ascii=False)
    assert _status(db, dream_id) == "pending"


def test_switch_turned_off_before_consumption_keeps_the_dream_pending(tmp_path):
    """``mark_dream_delivered`` runs under the guard that re-checks the switch."""
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    engine = adapter.conversation_engine
    original = engine._generate_antithesis

    def turn_off(*args, **kwargs):
        _switch_dream_reading(db, False)  # between composition and consumption
        return original(*args, **kwargs)

    engine._generate_antithesis = turn_off
    out = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "race-1"})
    assert out["dream_delivered"] is False
    assert _status(db, dream_id) == "pending"


def test_replay_of_a_package_whose_dream_is_no_longer_provable_is_withheld(tmp_path):
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    first = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "rp-1"})
    assert first["dream_id"] == dream_id
    db.conn.execute("UPDATE agent_dreams SET source_refs_json='[]' WHERE id=?", (dream_id,))
    db.conn.commit()
    replay = adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": "rp-1"})
    assert replay["dream_id"] is None and replay["dream_delivered"] is False
    assert replay["identity_block"] == "" and "dream_not_verifiable" in replay["warnings"]
