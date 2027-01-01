"""Synthetic acceptance coverage for the explicit compose MCP tool."""
import json
import logging
import time
from types import SimpleNamespace
import pytest

from tests.test_m3_mcp_adapter import _setup
from tests.m2_transport_identity_support import (
    _INSTANCE_A, _INSTANCE_B, _conversation, _db, _generator, _issued, _register,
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


def _insert_dream(db, *, user, instance, relation, participant=None,
                  ownership="relation_private", origin="relation_private",
                  refs=None, content="synthetic dream", theme="synthetic",
                  insight="pending synthetic insight", status="pending"):
    return db.conn.execute(
        """INSERT INTO agent_dreams
           (user_id, agent_instance, ownership_class, origin_class,
            origin_relation_id, origin_participant_user_id,
            source_refs_json, provenance_json,
            dream_content, symbolic_theme, extracted_insight, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)""",
        (str(user), instance, ownership, origin, relation, participant,
         json.dumps(refs if refs is not None else []),
         content, theme, insight, status)).lastrowid


def _legacy_dream_world(tmp_path, *, with_dream=True):
    from core.engine import JungianEngine
    from instance_config import ADMIN_USER_ID

    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    relation = _register(db, ADMIN_USER_ID, instance="jung_openbot")
    conv_id = _conversation(db, relation, instance="jung_openbot", user=str(ADMIN_USER_ID))
    issued = _issued(db, ADMIN_USER_ID, relation, instance="jung_openbot")
    circuit = InteriorityCircuit(db, _generator, agent_instance="jung_openbot")
    adapter = InteriorityMCPAdapter(db, circuit, issued["secret"])
    dream_id = _real_dream(db, relation) if with_dream else None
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
    """Regression reproducer: each distinct host turn sees the pending dream once."""
    from core.engine import JungianEngine
    from instance_config import ADMIN_USER_ID

    db = _db(tmp_path)
    db.agent_instance = "jung_openbot"
    relation = _register(db, ADMIN_USER_ID, instance="jung_openbot")
    conv_id = _conversation(db, relation, instance="jung_openbot", user=str(ADMIN_USER_ID))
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
    assert "_dream_digest" not in first
    assert second["dream_id"] is None
    assert db.conn.execute(
        "SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
    ).fetchone()["status"] == "delivered"
    replay = adapter.call("conversation.compose", {
        "user_input": "turn one", "idempotency_key": "dream-1"})
    assert replay == first


def test_compose_and_identity_reject_unproven_foreign_global_and_corrected_dreams(tmp_path):
    """I2 item 1: legacy dream delivery enforces the exact dream.query gate."""
    from instance_config import ADMIN_USER_ID
    from core.db.derived_correction_records import create_correction

    db, adapter, _ = _legacy_dream_world(tmp_path, with_dream=False)
    _switch_dream_reading(db, True)
    relation = db.resolve_relation_id(
        agent_instance="jung_openbot", participant_user_id=str(ADMIN_USER_ID))
    own_conv = db.conn.execute(
        "SELECT id FROM conversations WHERE agent_instance='jung_openbot' AND relation_id=? "
        "ORDER BY id DESC LIMIT 1", (relation,)).fetchone()[0]
    other_rel = _register(db, "carol", instance="jung_openbot")
    other_conv = _conversation(db, other_rel, instance="jung_openbot", user="carol")
    # Admitted experience via the real intake tool that we will retract.
    intake = adapter.call("experience.intake", {
        "content": "exp text",
        "source_refs": [f"conversation#{own_conv}"],
        "idempotency_key": "exp-k1",
    })
    assert intake["lifecycle_state"] == "admitted"
    exp_id = intake["experience_id"]
    bad_ids = [
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=relation,
                      participant=str(ADMIN_USER_ID), refs=[], insight="UNPROVEN_EMPTY"),
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=relation,
                      participant=str(ADMIN_USER_ID), refs=["conversation#99999"],
                      insight="UNPROVEN_MISSING"),
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=relation,
                      participant=str(ADMIN_USER_ID), refs=[f"conversation#{other_conv}"],
                      insight="FOREIGN_SOURCE"),
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=other_rel,
                      participant="carol", refs=[f"conversation#{other_conv}"],
                      insight="OTHER_RELATION"),
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=None,
                      participant=None, ownership="instance_global", origin="instance_global",
                      refs=[f"conversation#{other_conv}"], insight="GLOBAL_DREAM"),
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=None,
                      participant=None, ownership="authorized_aggregate",
                      origin="authorized_aggregate", refs=[f"conversation#{other_conv}"],
                      insight="AGGREGATE_DREAM"),
        _insert_dream(db, user=ADMIN_USER_ID, instance="jung_openbot", relation=relation,
                      participant=str(ADMIN_USER_ID), refs=[f"experience#{exp_id}"],
                      insight="CORRECTED_DREAM"),
    ]
    db.conn.commit()
    create_correction(
        db, agent_instance="jung_openbot", origin_relation_id=relation,
        user_id=str(ADMIN_USER_ID), idempotency_key="corr-dream-test",
        action="retraction", target_kind="experience", target_id=exp_id,
        reason="test_retraction", source_refs=[f"conversation#{own_conv}"],
    )
    out = adapter.call("conversation.compose", {
        "user_input": "turn", "idempotency_key": "bad-dreams"})
    assert out["dream_id"] is None and out["dream_delivered"] is False
    blob = json.dumps(out, ensure_ascii=False)
    for secret in ("UNPROVEN_EMPTY", "UNPROVEN_MISSING", "FOREIGN_SOURCE",
                   "OTHER_RELATION", "GLOBAL_DREAM", "AGGREGATE_DREAM", "CORRECTED_DREAM"):
        assert secret not in blob
    direct_identity = adapter.conversation_engine._build_agent_identity_text(
        ADMIN_USER_ID, "turn",
        development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance="jung_openbot",
        mark_dream_delivered=True, allow_dreams=True,
    )
    for secret in ("UNPROVEN_EMPTY", "UNPROVEN_MISSING", "FOREIGN_SOURCE",
                   "OTHER_RELATION", "GLOBAL_DREAM", "AGGREGATE_DREAM", "CORRECTED_DREAM"):
        assert secret not in direct_identity
    statuses = [
        db.conn.execute("SELECT status FROM agent_dreams WHERE id=?", (did,)
                        ).fetchone()["status"]
        for did in bad_ids
    ]
    assert all(s == "pending" for s in statuses)


@pytest.mark.parametrize("mutation", ["switch_off", "purge", "change", "already_delivered"])
def test_compose_revalidates_dream_atomically_during_composition(tmp_path, mutation):
    """I2 item 2: changes to switch or dream AFTER selection prevent delivery and leakage."""
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    engine = adapter.conversation_engine
    real_identity = engine._build_agent_identity_text

    def mutate_after_dream_selected(*args, **kwargs):
        rendered = real_identity(*args, **kwargs)
        assert "pending synthetic insight" in rendered
        if mutation == "switch_off":
            _switch_dream_reading(db, False)
        elif mutation == "purge":
            db.conn.execute("DELETE FROM agent_dreams WHERE id=?", (dream_id,))
            db.conn.commit()
        elif mutation == "change":
            db.conn.execute(
                "UPDATE agent_dreams SET extracted_insight='MUTATED_INSIGHT' WHERE id=?",
                (dream_id,))
            db.conn.commit()
        elif mutation == "already_delivered":
            db.conn.execute(
                "UPDATE agent_dreams SET status='delivered' WHERE id=?", (dream_id,))
            db.conn.commit()
        return rendered

    engine._build_agent_identity_text = mutate_after_dream_selected
    out = adapter.call("conversation.compose", {
        "user_input": "turn", "idempotency_key": f"mid-{mutation}"})
    assert out["dream_id"] is None and out["dream_delivered"] is False
    assert out["identity_block"] == "" and out["retention_withheld"] is True
    expected_warning = "dream_reading_disabled" if mutation == "switch_off" else "dream_withheld"
    assert expected_warning in out["warnings"]
    package_only = {k: v for k, v in out.items() if k != "reflective_context"}
    assert "pending synthetic insight" not in json.dumps(package_only, ensure_ascii=False)
    stored_json = db.conn.execute(
        "SELECT package_json FROM interiority_mcp_compositions WHERE idempotency_key=?",
        (f"mid-{mutation}",)).fetchone()["package_json"]
    assert "pending synthetic insight" not in stored_json
    if mutation in ("switch_off", "change"):
        assert db.conn.execute("SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
                               ).fetchone()["status"] == "pending"
    replay = adapter.call("conversation.compose", {
        "user_input": "turn", "idempotency_key": f"mid-{mutation}"})
    assert replay["dream_id"] is None and replay["dream_delivered"] is False
    assert replay["identity_block"] == ""
    replay_pkg = {k: v for k, v in replay.items() if k != "reflective_context"}
    assert "pending synthetic insight" not in json.dumps(replay_pkg, ensure_ascii=False)


@pytest.mark.parametrize("mutation", ["purge", "change"])
def test_compose_replay_withholds_when_dream_is_purged_or_changed(tmp_path, mutation):
    """I2 item 2: replay revalidates the included dream against its saved digest."""
    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    _switch_dream_reading(db, True)
    first = adapter.call("conversation.compose", {
        "user_input": "turn", "idempotency_key": f"replay-{mutation}"})
    assert first["dream_id"] == dream_id and first["dream_delivered"] is True
    if mutation == "purge":
        db.conn.execute("DELETE FROM agent_dreams WHERE id=?", (dream_id,))
    else:
        db.conn.execute(
            "UPDATE agent_dreams SET extracted_insight='CHANGED_AFTER_DELIVERY' WHERE id=?",
            (dream_id,))
    db.conn.commit()
    replay = adapter.call("conversation.compose", {
        "user_input": "turn", "idempotency_key": f"replay-{mutation}"})
    assert replay["dream_id"] is None and replay["dream_delivered"] is False
    assert replay["identity_block"] == "" and replay["memory_dossier"] == ""
    assert replay["thesis"] == "" and replay["antithesis"] == {}
    assert "dream_withheld" in replay["warnings"]
    assert "pending synthetic insight" not in json.dumps(replay, ensure_ascii=False)
    assert "CHANGED_AFTER_DELIVERY" not in replay["identity_block"]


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
    assert replay["identity_block"] == "" and "dream_withheld" in replay["warnings"]
def test_direct_identity_happy_path_includes_and_delivers_dream(tmp_path):
    """I2 item 2: direct identity path delivers and includes a valid pending dream once."""
    from instance_config import ADMIN_USER_ID

    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    relation = db.resolve_relation_id(
        agent_instance="jung_openbot", participant_user_id=str(ADMIN_USER_ID))
    engine = adapter.conversation_engine
    engine.identity_context_builder = None
    first = engine._build_agent_identity_text(
        ADMIN_USER_ID, "turn one",
        development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance="jung_openbot",
        mark_dream_delivered=True, allow_dreams=True,
    )
    assert "pending synthetic insight" in first
    assert "dreams" in engine._last_context_assembly_audit["accepted_domains"]
    assert db.conn.execute(
        "SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
    ).fetchone()["status"] == "delivered"
    second = engine._build_agent_identity_text(
        ADMIN_USER_ID, "turn two",
        development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance="jung_openbot",
        mark_dream_delivered=True, allow_dreams=True,
    )
    assert "pending synthetic insight" not in second
    assert "dreams" not in engine._last_context_assembly_audit["accepted_domains"]


def test_direct_identity_omits_dream_when_mark_delivery_fails(tmp_path, monkeypatch):
    """I2 item 2: if _mark_verified_dream_delivered fails, dream text must not leak."""
    from instance_config import ADMIN_USER_ID

    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    relation = db.resolve_relation_id(
        agent_instance="jung_openbot", participant_user_id=str(ADMIN_USER_ID))
    engine = adapter.conversation_engine
    engine.identity_context_builder = None
    monkeypatch.setattr(engine, "_mark_verified_dream_delivered", lambda *_, **__: False)
    rendered = engine._build_agent_identity_text(
        ADMIN_USER_ID, "turn",
        development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance="jung_openbot",
        mark_dream_delivered=True, allow_dreams=True,
    )
    assert "pending synthetic insight" not in rendered
    assert "dreams" not in engine._last_context_assembly_audit["accepted_domains"]
    assert db.conn.execute(
        "SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
    ).fetchone()["status"] == "pending"


@pytest.mark.parametrize("mark_delivered", [True, False])
@pytest.mark.parametrize(
    "mutation",
    ["purge", "change", "already_delivered", "erase", "revoke_consent", "pause_relation", "retract"],
)
def test_direct_identity_withholds_dream_on_mutation_during_composition(
    tmp_path, monkeypatch, mutation, mark_delivered,
):
    """I2 item 2: mid-composition mutations prevent both delivery and prompt leakage."""
    from instance_config import ADMIN_USER_ID
    from core.db.erase import erase_relation
    from core.db.derived_correction_records import create_correction

    db, adapter, _ = _legacy_dream_world(tmp_path, with_dream=False)
    relation = db.resolve_relation_id(
        agent_instance="jung_openbot", participant_user_id=str(ADMIN_USER_ID))
    own_conv = db.conn.execute(
        "SELECT id FROM conversations WHERE agent_instance='jung_openbot' AND relation_id=? "
        "ORDER BY id DESC LIMIT 1", (relation,)).fetchone()[0]
    if mutation == "retract":
        intake = adapter.call("experience.intake", {
            "content": "exp text direct",
            "source_refs": [f"conversation#{own_conv}"],
            "idempotency_key": f"exp-direct-{mark_delivered}",
        })
        assert intake["lifecycle_state"] == "admitted"
        exp_id = intake["experience_id"]
        dream_id = _insert_dream(
            db, user=ADMIN_USER_ID, instance="jung_openbot", relation=relation,
            participant=str(ADMIN_USER_ID), refs=[f"experience#{exp_id}"])
    else:
        exp_id = None
        dream_id = _insert_dream(
            db, user=ADMIN_USER_ID, instance="jung_openbot", relation=relation,
            participant=str(ADMIN_USER_ID), refs=[f"conversation#{own_conv}"])
    db.conn.commit()

    engine = adapter.conversation_engine
    engine.identity_context_builder = None

    def mutate_mid_composition(_user_id):
        if mutation == "purge":
            db.conn.execute("DELETE FROM agent_dreams WHERE id=?", (dream_id,))
            db.conn.commit()
        elif mutation == "change":
            db.conn.execute(
                "UPDATE agent_dreams SET extracted_insight='MUTATED_DIRECT' WHERE id=?",
                (dream_id,))
            db.conn.commit()
        elif mutation == "already_delivered":
            db.conn.execute(
                "UPDATE agent_dreams SET status='delivered' WHERE id=?", (dream_id,))
            db.conn.commit()
        elif mutation == "erase":
            erase_relation(db.conn, relation)
        elif mutation == "revoke_consent":
            db.conn.execute(
                "UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?",
                (relation,))
            db.conn.commit()
        elif mutation == "pause_relation":
            db.conn.execute(
                "UPDATE agent_relations SET status='paused' WHERE relation_id=?",
                (relation,))
            db.conn.commit()
        elif mutation == "retract":
            create_correction(
                db, agent_instance="jung_openbot", origin_relation_id=relation,
                user_id=str(ADMIN_USER_ID),
                idempotency_key=f"corr-direct-{mark_delivered}",
                action="retraction", target_kind="experience", target_id=exp_id,
                reason="test_retraction", source_refs=[f"conversation#{own_conv}"],
            )
        return ""

    monkeypatch.setattr(engine, "_build_ism_prompt_context", mutate_mid_composition)
    rendered = engine._build_agent_identity_text(
        ADMIN_USER_ID, "turn",
        development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance="jung_openbot",
        mark_dream_delivered=mark_delivered, allow_dreams=True,
    )
    assert "pending synthetic insight" not in rendered
    assert "MUTATED_DIRECT" not in rendered
    assert "dreams" not in engine._last_context_assembly_audit["accepted_domains"]
    row = db.conn.execute("SELECT status FROM agent_dreams WHERE id=?", (dream_id,)).fetchone()
    if mutation == "purge":
        assert row is None
    elif mutation == "already_delivered":
        assert row["status"] == "delivered"
    elif mutation == "erase":
        assert row is not None and row["status"] == "pending"
    else:
        assert row["status"] == "pending"


def test_direct_identity_revalidates_against_concurrent_thread_mutation(tmp_path, monkeypatch):
    """I2 item 2: a concurrent writer mutating the dream mid-build blocks delivery and inclusion."""
    import threading
    from instance_config import ADMIN_USER_ID
    from core.db.db_lock import db_write

    db, adapter, dream_id = _legacy_dream_world(tmp_path)
    relation = db.resolve_relation_id(
        agent_instance="jung_openbot", participant_user_id=str(ADMIN_USER_ID))
    engine = adapter.conversation_engine
    engine.identity_context_builder = None

    entered = threading.Event()
    resume = threading.Event()
    result = {}

    def pause_mid_build(_user_id):
        entered.set()
        assert resume.wait(timeout=5)
        return ""

    monkeypatch.setattr(engine, "_build_ism_prompt_context", pause_mid_build)

    def run_build():
        result["text"] = engine._build_agent_identity_text(
            ADMIN_USER_ID, "turn",
            development_policy={"state": {}, "prompt_block": ""},
            relation_id=relation, agent_instance="jung_openbot",
            mark_dream_delivered=True, allow_dreams=True,
        )

    worker = threading.Thread(target=run_build)
    worker.start()
    assert entered.wait(timeout=5)
    with db_write(db):
        db.conn.execute(
            "UPDATE agent_dreams SET extracted_insight='THREAD_MUTATED' WHERE id=?",
            (dream_id,))
    resume.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert "pending synthetic insight" not in result["text"]
    assert "THREAD_MUTATED" not in result["text"]
    assert "dreams" not in engine._last_context_assembly_audit["accepted_domains"]
    assert db.conn.execute(
        "SELECT status FROM agent_dreams WHERE id=?", (dream_id,)
    ).fetchone()["status"] == "pending"
