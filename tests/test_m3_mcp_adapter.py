"""Offline acceptance of the explicit M3 MCP adapter and transport boundary."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace
from pathlib import Path

import pytest

from tests.m2_transport_identity_support import (
    _INSTANCE_A, _conversation, _db, _generator, _issued, _register,
)
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter, serve_stdio
from engines.interiority_voice_generator import VoiceGenerator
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


@pytest.mark.parametrize("operation", [
    "dream_read", "relation_scope_flag", "pending_dreams", "add_knowledge_gap",
    "active_knowledge_gaps", "current_facts", "pending_maturation",
])
def test_relation_reads_reenter_memory_db_lock_without_deadlock(operation):
    from core.database import HybridDatabaseManager

    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:", check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    relation = _register(db, "alice", instance=_INSTANCE_A)

    outcome = {}
    finished = threading.Event()

    def run_operation():
        try:
            if operation == "dream_read":
                outcome["value"] = db.get_latest_dream_insight(
                    "alice", relation_id=relation, agent_instance=_INSTANCE_A
                )
            elif operation == "relation_scope_flag":
                outcome["value"] = db.set_relation_scope_flag(
                    relation_id=relation,
                    flag="global_interiority",
                    enabled=True,
                    admin="test",
                )
            elif operation == "pending_dreams":
                outcome["value"] = db.get_pending_unprocessed_dreams(
                    "alice", relation_id=relation, agent_instance=_INSTANCE_A
                )
            elif operation == "add_knowledge_gap":
                outcome["value"] = db.add_knowledge_gap(
                    "alice", "topic", "what is known?", relation_id=relation,
                    agent_instance=_INSTANCE_A,
                )
            elif operation == "active_knowledge_gaps":
                outcome["value"] = db.get_active_knowledge_gaps(
                    "alice", relation_id=relation, agent_instance=_INSTANCE_A
                )
            elif operation == "current_facts":
                outcome["value"] = db._get_current_facts_any("alice", relation_id=relation)
            else:
                outcome["value"] = db.list_pending_maturation_items(
                    agent_instance=_INSTANCE_A, user_id="alice", relation_id=relation
                )
        except Exception as exc:  # surfaced in the main test thread
            outcome["error"] = exc
        finally:
            finished.set()

    worker = threading.Thread(target=run_operation, daemon=True)
    worker.start()
    assert finished.wait(2), f"{operation} deadlocked on a nested relation read"
    assert "error" not in outcome, repr(outcome.get("error"))
    if operation == "dream_read":
        assert outcome["value"] is None
    elif operation == "relation_scope_flag":
        assert outcome["value"]["changed"] is True
        assert outcome["value"]["relation"]["relation_id"] == relation
    elif operation == "add_knowledge_gap":
        assert isinstance(outcome["value"], int)
    else:
        assert isinstance(outcome["value"], list)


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
    propose_schema = next(tool for tool in replies[1]["result"]["tools"]
                          if tool["name"] == "question.propose")["inputSchema"]
    assert propose_schema["properties"]["source_kind"]["enum"] == [
        "conversation", "goal_manager", "work_reading", "world"
    ]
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


def test_transport_credential_listing_returns_metadata_without_hash_or_secret(tmp_path):
    from core.db.transport_credentials import credentials_for_binding

    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    rows = credentials_for_binding(db, _INSTANCE_A, relation)
    assert rows == [{key: issued[key] for key in (
        "credential_id", "issued_by", "issued_at", "expires_at", "revoked_at"
    )}]
    assert issued["secret"] not in repr(rows)
    assert "secret_hash" not in repr(rows)
    other_relation = _register(db, "bob", instance="another-instance")
    _issued(db, "bob", other_relation, instance="another-instance")
    assert len(credentials_for_binding(db, _INSTANCE_A, relation)) == 1
    assert credentials_for_binding(db, _INSTANCE_A, other_relation) == []
    revoke_transport_credential(db, issued["credential_id"])
    assert credentials_for_binding(db, _INSTANCE_A, relation)[0]["revoked_at"]


def test_transport_credential_cli_requires_explicit_db_and_lists_safe_fields(tmp_path, monkeypatch, capsys):
    import importlib.util
    from types import SimpleNamespace

    cli_path = Path(__file__).resolve().parents[1] / "scripts" / "operations" / "transport_credentials.py"
    spec = importlib.util.spec_from_file_location("transport_credentials_cli_test", cli_path)
    cli = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(cli)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    _issued(db, "alice", relation)
    database_path = tmp_path / "transport.db"
    db.conn.close()
    monkeypatch.setenv("SQLITE_DB_PATH", str(database_path))
    import instance_config
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", _INSTANCE_A)
    cli.run(SimpleNamespace(db_path=str(database_path), command="list", relation_id=relation))
    output = capsys.readouterr().out
    assert "credential_id" in output
    assert "secret_hash" not in output
    cli.run(SimpleNamespace(db_path=str(database_path), command="issue", relation_id=relation, ttl_seconds=None))
    issued_output = capsys.readouterr().out
    secret = issued_output.split("secret (shown once): ", 1)[1].strip()
    credential_id = issued_output.split('"credential_id": "', 1)[1].split('"', 1)[0]
    assert secret and issued_output.count(secret) == 1
    cli.run(SimpleNamespace(db_path=str(database_path), command="revoke", credential_id=credential_id))
    assert '"revoked": true' in capsys.readouterr().out
    import sqlite3
    conn = sqlite3.connect(str(database_path))
    assert conn.execute(
        "SELECT revoked_at FROM transport_credentials WHERE credential_id = ?", (credential_id,)
    ).fetchone()[0]
    conn.close()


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
    withheld = adapter.call("context.retrieve", claims)
    assert withheld["correction_withheld"]["pending"] >= 1
    assert private not in repr(withheld["items"])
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
    assert caps["explicit_turn_capture"] is True
    assert caps["automatic_turn_capture"] is False
    assert caps["automatic_prompt_injection"] is False
    assert caps["participant_identity_attestation"] is False
    assert all({"operation", "contract_version", "duration_ms", "status", "error_code",
                "tokens", "cost"} <= event.keys() for event in adapter.events + later.events)
    rendered = repr(adapter.events + later.events)
    assert private not in rendered and issued["secret"] not in rendered


def test_conversation_exchange_captures_idempotently_and_returns_scoped_context(tmp_path):
    db, relation, conversation, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, False)
    db.upsert_relational_state(
        agent_instance=_INSTANCE_A, user_id="alice", relation_id=relation,
        agent_stance="curious", source_refs=[f"conversation#{conversation}"],
    )
    args = {
        **claims,
        "content": "A conversa autorizada desta rodada",
        "idempotency_key": "host-turn-001",
        "focus": "conversa autorizada",
    }
    first = adapter.call("conversation.exchange", args)
    replay = adapter.call("conversation.exchange", args)

    assert first["experience"]["operation"] == "experience.intake"
    assert first["experience"]["lifecycle_state"] == "admitted"
    assert len(first["experience"]["source_refs"]) == 1
    assert first["experience"]["source_refs"][0].startswith("mcp_host#")
    assert first["experience"]["experience_id"] == replay["experience"]["experience_id"]
    assert replay["experience"]["reused"] is True
    contextual_experience = next(
        item for item in first["context"]["items"] if item["item_kind"] == "experience"
    )
    assert contextual_experience["epistemic_class"] == "source_report"
    assert contextual_experience["anchor_valid"] is True
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        adapter.call("conversation.exchange", {
            **args, "content": "altered content with the same key",
        })
    assert first["posture"]["agent_stance"] == "curious"
    assert first["proactivity_enabled"] is False
    assert db.get_agent_instance(_INSTANCE_A)["proactivity_enabled"] == 0
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_experiences"
    ).fetchone()[0] == 1
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_mcp_host_anchors"
    ).fetchone()[0] == 1

    # Noise and a fresh adapter/model object do not mutate the persisted identity
    # or the explicit proactivity switch.
    instance_before = db.get_agent_instance(_INSTANCE_A)
    second_circuit = InteriorityCircuit(db, lambda _voice, _payload: "new model", agent_instance=_INSTANCE_A)
    restarted = InteriorityMCPAdapter(db, second_circuit, _issued_info["secret"])
    restarted.call("conversation.exchange", {
        **claims, "content": "small talk noise", "idempotency_key": "host-turn-noise",
    })
    instance_after = db.get_agent_instance(_INSTANCE_A)
    assert instance_after["instance_id"] == instance_before["instance_id"]
    assert instance_after["display_name"] == instance_before["display_name"]
    assert instance_after["proactivity_enabled"] == instance_before["proactivity_enabled"] == 0


def test_context_withholds_content_when_anchor_is_no_longer_available(tmp_path):
    db, _relation, _conversation, _issued_info, _circuit, adapter, claims = _setup(tmp_path)
    result = adapter.call("conversation.exchange", {
        **claims,
        "content": "Não apresentar sem a fonte vigente",
        "idempotency_key": "host-turn-stale-anchor",
    })
    source_ref = result["experience"]["source_refs"][0]
    source_id = int(source_ref.rpartition("#")[2])
    db.conn.execute(
        "DELETE FROM interiority_mcp_host_anchors WHERE id = ?", (source_id,)
    )

    context = adapter.call("context.retrieve", claims)
    experience = next(item for item in context["items"] if item["item_kind"] == "experience")
    assert experience["source_refs"] == [source_ref]
    assert experience["anchor_valid"] is False
    assert experience["anchor_support"]["refs"][source_ref] == "missing"
    assert experience["content"] is None


def test_exchange_uses_scoped_will_signal_and_instance_proactivity_gate(tmp_path, monkeypatch):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    from will_pressure import PRESSURE_THRESHOLD
    from datetime import datetime, timezone
    import will_engine

    observed = []

    def scoped_will_state(_db, **scope):
        observed.append(scope)
        return {"pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 4,
            "relacionar_pressure": 0,
            "expressar_pressure": 0,
            "dominant_pressure": "saber",
            "threshold_crossed": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, "will_conflict": None}

    monkeypatch.setattr(will_engine, "load_latest_will_state", scoped_will_state)
    args = {**claims, "content": "turno com vontade", "idempotency_key": "will-enabled"}
    enabled = adapter.call("conversation.exchange", args)
    assert enabled["will_signal"]["status"] == "proposed"
    assert enabled["will_signal"]["will_name"] == "saber"
    shadow = db.conn.execute("""SELECT intention, execution_confirmed,
        need_met, learning_incorporated FROM interiority_mcp_cycles
        WHERE agent_instance=? AND relation_id=?""", (_INSTANCE_A, relation)).fetchone()
    intent = json.loads(shadow["intention"])
    assert intent["will"] == "saber"
    assert intent["goal"] == "review_relevant_question"
    assert intent["evidence_refs"]
    assert intent["success_criterion"]
    assert tuple(shadow)[1:] == ("unknown", "unknown", "unknown")
    assert observed[-1]["agent_instance"] == _INSTANCE_A
    assert observed[-1]["relation_id"] == relation
    assert observed[-1]["user_id"] == "alice"

    db.update_agent_instance_proactivity(_INSTANCE_A, False)
    disabled = adapter.call("conversation.exchange", {
        **args, "idempotency_key": "will-disabled",
    })
    assert disabled["will_signal"] == {"status": "disabled", "proposal": None}
    assert db.conn.execute("""SELECT COUNT(*) FROM interiority_mcp_cycles
        WHERE agent_instance=? AND relation_id=?""", (_INSTANCE_A, relation)).fetchone()[0] == 1
    assert disabled["context"]["reason"] is None
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 4,
            "relacionar_pressure": 0,
            "expressar_pressure": 0,
            "dominant_pressure": "saber",
            "threshold_crossed": 1,
            "last_action_status": "failed",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    })
    after_failure = adapter.call("conversation.exchange", {
        **args, "idempotency_key": "will-after-failure",
    })
    assert after_failure["will_signal"] == {
        "status": "deferred", "reason": "prior_attempt_not_confirmed",
        "proposal": None,
    }


@pytest.mark.parametrize("status", ["failed", "refused"])
def test_exchange_uses_persisted_relation_pressure_and_contains_failed_shadow_intent(
    tmp_path, status,
):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    from will_pressure import PRESSURE_THRESHOLD, WillPressureEngine

    engine = WillPressureEngine(db, agent_instance=_INSTANCE_A)
    row = engine._get_or_create_state(
        "alice", cycle_id="mcp-persisted", relation_id=relation,
        agent_instance=_INSTANCE_A, scope_kind="relation")
    engine._update_state(
        row["id"], saber_pressure=PRESSURE_THRESHOLD + 5,
        relacionar_pressure=0, expressar_pressure=0,
        dominant_pressure="saber", threshold_crossed=1,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}),
    )
    assert adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True)["status"] == "proposed"

    # A prior failed proposal is looked up from persisted scoped cycle rows.
    adapter._record_intention(cycle_ref="old-shadow", agent_instance=_INSTANCE_A,
                              relation_id=relation)
    db.conn.execute("""UPDATE interiority_mcp_cycles SET intention=?
        WHERE agent_instance=? AND relation_id=? AND cycle_ref='old-shadow'""",
        (json.dumps({"state": "proposed", "will": "saber"}), _INSTANCE_A, relation))
    adapter.call("cycle.record_result", {
        **claims, "cycle_ref": "old-shadow", "status": status})
    contained = adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True)
    assert contained == {
        "status": "deferred", "reason": "prior_attempt_not_confirmed",
        "proposal": None,
    }


def test_exchange_idempotent_replay_keeps_persisted_will_when_pressure_changes(tmp_path):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    from will_pressure import PRESSURE_THRESHOLD, WillPressureEngine

    engine = WillPressureEngine(db, agent_instance=_INSTANCE_A)
    row = engine._get_or_create_state(
        "alice", cycle_id="mcp-replay", relation_id=relation,
        agent_instance=_INSTANCE_A, scope_kind="relation")
    engine._update_state(row["id"], saber_pressure=PRESSURE_THRESHOLD + 5,
        relacionar_pressure=0, expressar_pressure=0, dominant_pressure="saber",
        threshold_crossed=1,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}))
    args = {**claims, "content": "turno repetido", "idempotency_key": "same-will-key"}
    first = adapter.call("conversation.exchange", args)
    assert first["will_signal"]["will_name"] == "saber"

    engine._update_state(row["id"], saber_pressure=0,
        relacionar_pressure=0, expressar_pressure=PRESSURE_THRESHOLD + 6,
        dominant_pressure="expressar", threshold_crossed=1,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}))
    replay = adapter.call("conversation.exchange", args)
    persisted = db.conn.execute(
        "SELECT intention FROM interiority_mcp_cycles WHERE agent_instance=? "
        "AND relation_id=? AND cycle_ref LIKE 'mcp:%'",
        (_INSTANCE_A, relation),
    ).fetchone()
    intent = json.loads(persisted["intention"])
    assert replay["experience"]["reused"] is True
    # The dominant will changed completely. Replay must defer instead of
    # returning expressar against the persisted saber intention.
    assert replay["will_signal"]["status"] == "deferred"
    assert replay["will_signal"]["reason"] == "will_ineligible"
    assert intent["will"] == "saber"
    assert replay["will_signal"]["proposal"] is None


def test_exchange_defers_when_deterministic_cycle_ref_belongs_to_regular_cycle(tmp_path):
    import hashlib
    from will_pressure import PRESSURE_THRESHOLD, WillPressureEngine

    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    key = "cycle-reference-collision"
    cycle_ref = "mcp:" + hashlib.blake2s(key.encode("utf-8"), digest_size=20).hexdigest()
    # A normal public cycle claims the reference before exchange writes its
    # shadow row. The ignored INSERT must not leave a proposed response.
    ordinary = adapter.call("cycle.record_intention", {**claims, "cycle_ref": cycle_ref})
    assert ordinary["intention"] == "recorded"

    engine = WillPressureEngine(db, agent_instance=_INSTANCE_A)
    state = engine._get_or_create_state(
        "alice", cycle_id="collision-pressure", relation_id=relation,
        agent_instance=_INSTANCE_A, scope_kind="relation")
    engine._update_state(state["id"], saber_pressure=PRESSURE_THRESHOLD + 5,
        relacionar_pressure=0, expressar_pressure=0, dominant_pressure="saber",
        threshold_crossed=1,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}))

    result = adapter.call("conversation.exchange", {
        **claims, "content": "turn with occupied cycle reference",
        "idempotency_key": key,
    })
    persisted = db.conn.execute(
        "SELECT intention, result, execution_confirmed FROM interiority_mcp_cycles "
        "WHERE agent_instance=? AND relation_id=? AND cycle_ref=?",
        (_INSTANCE_A, relation, cycle_ref),
    ).fetchone()
    assert result["will_signal"] == {
        "status": "deferred", "reason": "will_intention_reference_conflict",
        "proposal": None,
    }
    assert tuple(persisted) == ("recorded", None, "unknown")

    completed = adapter.call("cycle.record_result", {
        **claims, "cycle_ref": cycle_ref, "status": "ok"})
    persisted_after_result = db.conn.execute(
        "SELECT intention, result, execution_confirmed FROM interiority_mcp_cycles "
        "WHERE agent_instance=? AND relation_id=? AND cycle_ref=?",
        (_INSTANCE_A, relation, cycle_ref),
    ).fetchone()
    assert tuple(persisted_after_result) == ("recorded", "ok", "confirmed")
    assert completed["intention"] == "recorded"


def test_ordinary_failed_cycle_does_not_contain_independent_shadow_will(tmp_path):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    adapter.call("cycle.record_intention", {**claims, "cycle_ref": "ordinary-failure"})
    adapter.call("cycle.record_result", {
        **claims, "cycle_ref": "ordinary-failure", "status": "failed"})
    from will_pressure import PRESSURE_THRESHOLD, WillPressureEngine

    engine = WillPressureEngine(db, agent_instance=_INSTANCE_A)
    row = engine._get_or_create_state(
        "alice", cycle_id="independent-will", relation_id=relation,
        agent_instance=_INSTANCE_A, scope_kind="relation")
    engine._update_state(row["id"], saber_pressure=0,
        relacionar_pressure=PRESSURE_THRESHOLD + 5, expressar_pressure=0,
        dominant_pressure="relacionar", threshold_crossed=1,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}))
    result = adapter.call("conversation.exchange", {
        **claims, "content": "retomar tema", "idempotency_key": "independent-will"})
    assert result["will_signal"]["status"] == "proposed"
    assert result["will_signal"]["will_name"] == "relacionar"


@pytest.mark.parametrize("signal", [
    {"r3b_diagnostics": {"risk_level": "high"}},
    {"cost_level": "critical"},
])
def test_high_risk_or_cost_defers_will_proposal(tmp_path, monkeypatch, signal):
    db, relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    from datetime import datetime, timezone
    from will_pressure import PRESSURE_THRESHOLD
    import will_engine
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        **signal, "epistemic_status": "validated_deliberation",
        "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 5,
            "relacionar_pressure": 0, "expressar_pressure": 0,
            "dominant_pressure": "saber", "threshold_crossed": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    })
    result = adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True)
    assert result == {
        "status": "deferred", "reason": "will_risk_or_cost_high", "proposal": None,
    }


def test_exchange_comparison_without_and_with_persisted_interiority(tmp_path):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    baseline = adapter.call("conversation.exchange", {
        **claims, "content": "mesmo tipo de turno", "idempotency_key": "baseline-no-will"})
    assert baseline["will_signal"]["status"] == "unavailable"

    from will_pressure import PRESSURE_THRESHOLD, WillPressureEngine
    engine = WillPressureEngine(db, agent_instance=_INSTANCE_A)
    row = engine._get_or_create_state(
        "alice", cycle_id="paired-will", relation_id=relation,
        agent_instance=_INSTANCE_A, scope_kind="relation")
    engine._update_state(row["id"], saber_pressure=PRESSURE_THRESHOLD + 5,
        relacionar_pressure=0, expressar_pressure=0, dominant_pressure="saber",
        threshold_crossed=1,
        source_markers_json=json.dumps({"last_gap_conversation_id": 1}))
    interiority = adapter.call("conversation.exchange", {
        **claims, "content": "mesmo tipo de turno", "idempotency_key": "paired-with-will"})
    assert interiority["will_signal"]["status"] == "proposed"
    assert interiority["will_signal"]["will_name"] == "saber"


def test_shadow_result_does_not_claim_real_execution_and_utc_refractory_is_expired(
    tmp_path, monkeypatch,
):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    from datetime import datetime, timedelta, timezone
    from will_pressure import PRESSURE_THRESHOLD
    import will_engine

    now = datetime.now(timezone.utc)
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        "epistemic_status": "validated_deliberation",
        "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 2,
            "relacionar_pressure": 0, "expressar_pressure": 0,
            "dominant_pressure": "saber", "threshold_crossed": 1,
            "updated_at": now.isoformat(),
            "refractory_until_saber": (now - timedelta(hours=1)).isoformat(),
        },
    })
    assert adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True)["status"] == "proposed"

    cycle_ref = "mcp:shadow-result"
    db.conn.execute("""INSERT INTO interiority_mcp_cycles
        (agent_instance, relation_id, cycle_ref, intention, result)
        VALUES (?, ?, ?, ?, NULL)""",
        (_INSTANCE_A, relation, cycle_ref,
         json.dumps({"state": "proposed", "will": "saber"})))
    result = adapter.call("cycle.record_result", {
        **claims, "cycle_ref": cycle_ref, "status": "ok"})
    assert result["execution_confirmed"] == "unknown"
    assert result["need_met"] == result["learning_incorporated"] == "unknown"


def test_uncertain_will_judgment_is_deferred(tmp_path, monkeypatch):
    db, relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    from datetime import datetime, timezone
    from will_pressure import PRESSURE_THRESHOLD
    import will_engine
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        "epistemic_status": "preliminary_deliberation",
        "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 2,
            "relacionar_pressure": 0, "expressar_pressure": 0,
            "dominant_pressure": "saber", "threshold_crossed": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    })
    assert adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True) == {
            "status": "deferred", "reason": "will_uncertain", "proposal": None,
        }


def test_exchange_defers_conflicted_will_signal_and_reflects_scoped_identity(
    tmp_path, monkeypatch
):
    db, relation, conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    import will_engine
    from will_pressure import PRESSURE_THRESHOLD
    from datetime import datetime, timezone

    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        "will_conflict": "saber versus expressar",
        "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 3,
            "relacionar_pressure": 0,
            "expressar_pressure": PRESSURE_THRESHOLD + 2,
            "dominant_pressure": "saber",
            "threshold_crossed": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    })
    monkeypatch.setattr(
        "agent_identity_context_builder.AgentIdentityContextBuilder._identity_table_exists",
        lambda *_a: True,
    )
    monkeypatch.setattr(
        "agent_identity_context_builder.AgentIdentityContextBuilder._resolve_identity_relation",
        lambda _builder, _user: relation,
    )
    monkeypatch.setattr(
        "agent_identity_context_builder.AgentIdentityContextBuilder._get_nuclear_beliefs",
        lambda *_a: [{
            "content": "responde com curiosidade",
            "certainty": 0.8,
            "supporting_ids": json.dumps([conversation]),
        }],
    )
    monkeypatch.setattr(
        "core.db.knowledge_question_anchors.verify_anchor_support",
        lambda _db, refs, **_kw: {"refs": {ref: "verified" for ref in refs}},
    )
    exchange = adapter.call("conversation.exchange", {
        **claims, "content": "pedido", "idempotency_key": "identity-and-conflict",
    })
    assert exchange["will_signal"] == {
        "status": "deferred", "reason": "will_conflict", "proposal": None,
    }
    assert exchange["identity_reflection"] == [{
        "content": "responde com curiosidade", "certainty": 0.8,
        "source_refs": [f"conversation#{conversation}"],
    }]
    assert exchange["context"]["scope"]["relation_id"] == relation


def test_identity_reflection_uses_real_builder_and_drops_revoked_source(tmp_path):
    db, relation, conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    db.conn.execute("""CREATE TABLE agent_identity_core (
        id INTEGER PRIMARY KEY, agent_instance TEXT, attribute_type TEXT,
        content TEXT, certainty REAL, stability_score REAL,
        first_crystallized_at TEXT, last_reaffirmed_at TEXT,
        emerged_in_relation_to TEXT, supporting_conversation_ids TEXT,
        contradiction_count INTEGER, updated_at TEXT, is_current INTEGER,
        ownership_class TEXT, origin_class TEXT, origin_relation_id TEXT,
        origin_participant_user_id TEXT)""")
    db.conn.execute("""INSERT INTO agent_identity_core (
        agent_instance, attribute_type, content, certainty, stability_score,
        supporting_conversation_ids, is_current, ownership_class, origin_class,
        origin_relation_id, origin_participant_user_id)
        VALUES (?, 'trait', 'responde com curiosidade', .8, .7, ?, 1,
                'instance_global', 'relation_private', ?, 'alice')""",
        (_INSTANCE_A, json.dumps([conversation]), relation))
    db.conn.commit()
    first = adapter._current_identity_reflection(
        agent_instance=_INSTANCE_A, participant_user_id="alice", relation_id=relation)
    assert first == [{"content": "responde com curiosidade", "certainty": .8,
                      "source_refs": [f"conversation#{conversation}"]}]
    db.conn.execute("DELETE FROM conversations WHERE id=?", (conversation,))
    db.conn.commit()
    assert adapter._current_identity_reflection(
        agent_instance=_INSTANCE_A, participant_user_id="alice", relation_id=relation) == []


def test_exchange_defers_will_during_relation_refractory_from_persisted_state(
    tmp_path, monkeypatch
):
    db, relation, _conversation, _issued, _circuit, adapter, claims = _setup(tmp_path)
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="M2 test")
    db.update_agent_instance_proactivity(_INSTANCE_A, True)
    from datetime import datetime, timedelta, timezone
    from will_pressure import PRESSURE_THRESHOLD
    import will_engine
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 2, "relacionar_pressure": 0,
            "expressar_pressure": 0, "dominant_pressure": "saber",
            "threshold_crossed": 1, "updated_at": now.isoformat(),
            "refractory_until_saber": (now + timedelta(hours=1)).isoformat(),
        }})
    result = adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True)
    assert result == {"status": "deferred", "reason": "will_ineligible", "proposal": None}


def test_will_conflict_text_is_descriptive_and_does_not_veto_single_pressure(
    tmp_path, monkeypatch
):
    _db_obj, relation, _conversation, _issued, _circuit, adapter, _claims = _setup(tmp_path)
    from datetime import datetime, timezone
    from will_pressure import PRESSURE_THRESHOLD
    import will_engine
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *_a, **_k: {
        "will_conflict": "avaliação textual antiga", "pressure_state": {
            "saber_pressure": PRESSURE_THRESHOLD + 2, "relacionar_pressure": 0,
            "expressar_pressure": 0, "dominant_pressure": "saber",
            "threshold_crossed": 1, "updated_at": datetime.now(timezone.utc).isoformat(),
        }})
    result = adapter._current_will_signal(
        agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, enabled=True)
    assert result["status"] == "proposed"
    assert result["will_name"] == "saber"


def test_context_withholds_conversation_backed_claim_after_direct_correction(tmp_path):
    db, _relation, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path)
    from core.db.derived_corrections import ensure_schema
    ensure_schema(db)
    exp = adapter.call("experience.intake", {
        **claims, "content": "Aluguel já quitado", "source_refs": [f"conversation#{conversation}"],
        "idempotency_key": "rent-claim",
    })
    db.conn.execute("UPDATE conversations SET user_input=? WHERE id=?",
                    ("Aluguel em aberto", conversation))
    context = adapter.call("context.retrieve", claims)
    item = next(row for row in context["items"]
                if row.get("item_id") == exp["experience_id"])
    assert item["anchor_valid"] is False
    assert item["anchor_support"]["refs"][f"conversation#{conversation}"] == "contradicted"
    assert item["content"] is None


@pytest.mark.parametrize(("source", "claim", "expected", "supported"), [
    ("Aluguel não quitado", "Aluguel quitado", "contradicted", False),
    ("Aluguel quitado e comércio aberto", "Aluguel quitado", "verified", True),
    ("Aluguel em aberto", "Aluguel quitado", "contradicted", False),
    ("Projeto não foi concluído", "Projeto concluído", "contradicted", False),
    ("Aluguel não foi quitado", "Aluguel quitado", "contradicted", False),
    ("Aluguel é pendente", "Aluguel quitado", "contradicted", False),
    ("Conta de água paga e conta de luz pendente", "Conta de água paga", "verified", True),
    ("Proposta não foi aprovada", "Proposta aprovada", "contradicted", False),
    ("Pedido rejeitado", "Pedido aprovado", "contradicted", False),
    ("Conta pendente", "Conta paga", "contradicted", False),
    ("Projeto Alfa concluído e projeto Beta incompleto", "Projeto Alfa concluído",
     "verified", True),
    ("Pedido 456 rejeitado", "Pedido 123 aprovado", "verified", True),
    ("Proposta ainda não foi aprovada", "Proposta aprovada", "contradicted", False),
    ("Pedido 12-34 aprovado", "Pedido 34-12 rejeitado", "verified", True),
    ("Projeto concluído\nPedido rejeitado", "Pedido aprovado", "contradicted", False),
    ("Pedido aprovado\nPagamento pendente", "Pedido rejeitado", "contradicted", False),
])
def test_context_anchor_polarity_is_subject_and_clause_scoped(
    tmp_path, source, claim, expected, supported
):
    db, _relation, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path)
    from core.db.derived_corrections import ensure_schema
    ensure_schema(db)
    db.conn.execute("UPDATE conversations SET user_input=?, ai_response='' WHERE id=?",
                    (source, conversation))
    exp = adapter.call("experience.intake", {
        **claims, "content": claim, "source_refs": [f"conversation#{conversation}"],
        "idempotency_key": f"polarity-{conversation}-{expected}-{supported}",
    })
    context = adapter.call("context.retrieve", claims)
    item = next(row for row in context["items"]
                if row.get("item_id") == exp["experience_id"])
    source_ref = f"conversation#{conversation}"
    assert item["anchor_support"]["refs"][source_ref] == expected
    assert item["anchor_support"]["supported"] is supported
    assert item["anchor_valid"] is supported
    assert (item["content"] is None) is (not supported)


def test_context_checks_user_and_assistant_conversation_fields_separately(tmp_path):
    db, _relation, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path)
    from core.db.derived_corrections import ensure_schema
    ensure_schema(db)
    # Put the independent propositions in their respective conversation fields.
    db.conn.execute(
        "UPDATE conversations SET user_input=?, ai_response=? WHERE id=?",
        ("Projeto concluído", "Pedido rejeitado", conversation),
    )
    exp = adapter.call("experience.intake", {
        **claims, "content": "Pedido aprovado",
        "source_refs": [f"conversation#{conversation}"],
        "idempotency_key": f"split-propositions-{conversation}",
    })
    context = adapter.call("context.retrieve", claims)
    item = next(row for row in context["items"]
                if row.get("item_id") == exp["experience_id"])
    source_ref = f"conversation#{conversation}"
    assert item["anchor_support"]["refs"][source_ref] == "contradicted"
    assert item["anchor_support"]["supported"] is False
    assert item["anchor_valid"] is False
    assert item["content"] is None


@pytest.mark.parametrize("failure_stage", ["after_anchor", "after_experience"])
@pytest.mark.parametrize("external_transaction", [False, True])
def test_conversation_exchange_rolls_back_anchor_and_experience_together(
    tmp_path, monkeypatch, failure_stage, external_transaction
):
    db, _relation, _conversation, _proof, circuit, adapter, claims = _setup(tmp_path)
    if external_transaction:
        db.conn.execute("BEGIN")
        db.conn.execute("INSERT INTO interiority_mcp_cycles "
                        "(agent_instance, relation_id, cycle_ref, intention, result) "
                        "VALUES (?, ?, 'caller-owned', 'kept', NULL)",
                        (_INSTANCE_A, claims["relation_id"]))
    original_intake = circuit.intake_experience

    def fail_after_anchor(**kwargs):
        if failure_stage == "after_anchor":
            raise RuntimeError("injected failure after anchor write")
        result = original_intake(**kwargs)
        raise RuntimeError("injected failure after experience write")

    monkeypatch.setattr(circuit, "intake_experience", fail_after_anchor)
    with pytest.raises(RuntimeError, match="injected failure"):
        adapter.call("conversation.exchange", {
            **claims, "content": "transactional turn", "idempotency_key": failure_stage,
        })
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_host_anchors").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0
    if external_transaction:
        assert db.conn.in_transaction
        assert db.conn.execute("SELECT intention FROM interiority_mcp_cycles "
                               "WHERE cycle_ref='caller-owned'").fetchone()[0] == "kept"
        db.conn.rollback()
        assert db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_cycles "
                               "WHERE cycle_ref='caller-owned'").fetchone()[0] == 0


def test_adapter_construction_does_not_commit_concurrent_exchange(tmp_path, monkeypatch):
    db, _relation, _conversation, issued, circuit, adapter, claims = _setup(tmp_path)
    anchor_written = threading.Event()
    competing_schema_entered = threading.Event()
    errors = []
    from engines import interiority_mcp_adapter as adapter_module
    original_ensure_schema = adapter_module.ensure_mcp_schema
    original_register = circuit.register_mcp_host_anchor

    def signal_schema_entry(database):
        competing_schema_entered.set()
        return original_ensure_schema(database)

    monkeypatch.setattr(adapter_module, "ensure_mcp_schema", signal_schema_entry)

    def pause_after_anchor(**kwargs):
        result = original_register(**kwargs)
        anchor_written.set()
        assert competing_schema_entered.wait(5)
        raise RuntimeError("injected concurrent failure after anchor")

    monkeypatch.setattr(circuit, "register_mcp_host_anchor", pause_after_anchor)

    def exchange():
        try:
            adapter.call("conversation.exchange", {
                **claims, "content": "concurrent transactional turn",
                "idempotency_key": "concurrent-construction",
            })
        except RuntimeError as exc:
            errors.append(str(exc))

    def construct_adapter():
        assert anchor_written.wait(5)
        InteriorityMCPAdapter(db, circuit, issued["secret"])

    exchange_thread = threading.Thread(target=exchange)
    constructor_thread = threading.Thread(target=construct_adapter)
    exchange_thread.start()
    constructor_thread.start()
    exchange_thread.join(10)
    constructor_thread.join(10)

    assert not exchange_thread.is_alive()
    assert not constructor_thread.is_alive()
    assert errors == ["injected concurrent failure after anchor"]
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_host_anchors").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0


def test_availability_engine_construction_does_not_commit_other_exchange(
    tmp_path, monkeypatch
):
    db, _relation, _conversation, _proof, circuit, adapter, claims = _setup(tmp_path)
    anchor_written = threading.Event()
    engine_constructed = threading.Event()
    errors = []
    original_register = circuit.register_mcp_host_anchor

    def pause_failed_exchange(**kwargs):
        anchor = original_register(**kwargs)
        if threading.current_thread().name == "failing-exchange":
            anchor_written.set()
            assert engine_constructed.wait(5)
            raise RuntimeError("injected concurrent failure after anchor")
        return anchor

    monkeypatch.setattr(circuit, "register_mcp_host_anchor", pause_failed_exchange)

    def fail_exchange():
        try:
            adapter.call("conversation.exchange", {
                **claims, "content": "rolled back concurrent turn",
                "idempotency_key": "availability-concurrent-failure",
            })
        except RuntimeError as exc:
            errors.append(str(exc))

    def evaluate_availability():
        assert anchor_written.wait(5)
        from engines.availability import AvailabilityEngine
        AvailabilityEngine(db).evaluate({
            "agent_instance": _INSTANCE_A, "relation_id": claims["relation_id"],
            "scope_kind": "relation",
        })
        engine_constructed.set()

    failed = threading.Thread(target=fail_exchange, name="failing-exchange")
    evaluator = threading.Thread(target=evaluate_availability, name="availability-evaluator")
    failed.start()
    evaluator.start()
    failed.join(10)
    evaluator.join(10)
    assert not failed.is_alive()
    assert not evaluator.is_alive()
    assert errors == ["injected concurrent failure after anchor"]

    # A later successful exchange must be the only persisted anchor/experience.
    adapter.call("conversation.exchange", {
        **claims, "content": "successful concurrent turn",
        "idempotency_key": "availability-concurrent-success",
    })
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_mcp_host_anchors"
    ).fetchone()[0] == 1
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_experiences"
    ).fetchone()[0] == 1


def test_posture_requires_every_nonempty_anchor_to_be_verified(tmp_path, monkeypatch):
    db, relation, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path)
    db.upsert_relational_state(agent_instance=_INSTANCE_A, user_id="alice",
        relation_id=relation, agent_stance="curious", source_refs=[f"conversation#{conversation}"])
    from core.db import knowledge_question_anchors
    verify = knowledge_question_anchors.verify_anchor_support
    monkeypatch.setattr(knowledge_question_anchors, "verify_anchor_support",
        lambda *_a, **_k: {"refs": {}, "supported": True})
    assert adapter.call("conversation.exchange", {**claims, "content": "turn",
        "idempotency_key": "empty-posture-support"})["posture"] is None
    monkeypatch.setattr(knowledge_question_anchors, "verify_anchor_support",
        lambda *_a, **_k: {"refs": {f"conversation#{conversation}": "verified"}, "supported": True})
    assert adapter._current_posture(agent_instance=_INSTANCE_A,
        participant_user_id="alice", relation_id=relation)
    monkeypatch.setattr(knowledge_question_anchors, "verify_anchor_support",
        lambda *_a, **_k: {"refs": {f"conversation#{conversation}": "verified",
                                    "relational_state#999999": "missing"}, "supported": False})
    assert adapter._current_posture(agent_instance=_INSTANCE_A,
        participant_user_id="alice", relation_id=relation) is None


@pytest.mark.parametrize("content,limit", [("", 5), ("valid", 0), ("valid", "bad")])
def test_invalid_exchange_leaves_no_anchor_or_experience(tmp_path, content, limit):
    db, _relation, _conversation, _proof, _circuit, adapter, claims = _setup(tmp_path)
    with pytest.raises(ValueError):
        adapter.call("conversation.exchange", {**claims, "content": content,
            "limit": limit, "idempotency_key": f"invalid-{content}-{limit}"})
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_mcp_host_anchors").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0


def test_posture_with_expired_snapshot_is_not_returned(tmp_path):
    from datetime import date, timedelta
    db, relation, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path)
    db.upsert_relational_state(agent_instance=_INSTANCE_A, user_id="alice",
        relation_id=relation, agent_stance="curious", source_refs=[f"conversation#{conversation}"])
    db.conn.execute("UPDATE relational_state SET snapshot_date=? WHERE agent_instance=? AND relation_id=?",
        ((date.today() - timedelta(days=1)).isoformat(), _INSTANCE_A, relation))
    assert adapter._current_posture(agent_instance=_INSTANCE_A,
        participant_user_id="alice", relation_id=relation) is None


def test_conversation_exchange_keeps_instance_and_relation_context_isolated(tmp_path):
    db, relation_a, _conversation_a, _issued_a, _circuit_a, adapter_a, claims_a = _setup(tmp_path)
    instance_b = "jung_m2_b"
    db.register_agent_instance(instance_id=instance_b, display_name="M2 second test")
    relation_b = _register(db, "bob", instance=instance_b)
    _conversation(db, relation_b, instance=instance_b, user="bob")
    issued_b = _issued(db, "bob", relation_b, instance=instance_b)
    # Both request adapters share the same DB object, as the HTTP route does.
    circuit_b = InteriorityCircuit(db, _generator, agent_instance=instance_b)
    adapter_b = InteriorityMCPAdapter(db, circuit_b, issued_b["secret"])
    claims_b = {
        "agent_instance": instance_b,
        "participant_user_id": "bob",
        "relation_id": relation_b,
    }

    adapter_a.call("conversation.exchange", {
        **claims_a, "content": "alice private turn", "idempotency_key": "alice-turn",
    })
    adapter_b.call("conversation.exchange", {
        **claims_b, "content": "bob private turn", "idempotency_key": "bob-turn",
    })

    context_a = adapter_a.call("context.retrieve", claims_a)
    context_b = adapter_b.call("context.retrieve", claims_b)
    rendered_a = repr(context_a["items"])
    rendered_b = repr(context_b["items"])
    assert "alice private turn" in rendered_a
    assert "bob private turn" in rendered_b
    assert "bob private turn" not in rendered_a
    assert "alice private turn" not in rendered_b


def test_conversation_exchange_refuses_after_relation_revocation(tmp_path):
    db, relation, _conversation_id, _issued_info, circuit, adapter, claims = _setup(tmp_path)
    circuit.revoke_relation(
        participant_user_id="alice", relation_id=relation,
        agent_instance=_INSTANCE_A,
    )
    with pytest.raises(ValueError, match="invalid_or_refused_request"):
        adapter.call("conversation.exchange", {
            **claims, "content": "não capturar", "idempotency_key": "after-revoke",
        })
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0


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
    for tool in tools:
        assert tool["description"]
        assert "Bearer credential" in tool["description"]
    for name, properties in schema.items():
        for field, definition in properties["properties"].items():
            if definition["type"] == "array":
                assert "items" in definition, (name, field)
    assert schema["correction.reconcile"]["properties"]["decisions"]["items"]["type"] == "object"
    for params in (["bad"], {"name": 1}, None):
        response = adapter.handle({"jsonrpc": "2.0", "id": 2,
                                   "method": "tools/call", "params": params})
        assert response["error"]["code"] == -32602
    assert adapter.handle({"jsonrpc": "2.0", "method": "notifications/cancelled"}) is None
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
    competing = InteriorityMCPAdapter(db, circuit, proof["secret"])
    with pytest.raises(ValueError, match="cycle_result_conflict"):
        competing.call("cycle.record_result", {
            **claims, "cycle_ref": "same", "status": "failed"})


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


def test_metrics_none_and_replay_do_not_reuse_stale_metrics(tmp_path):
    def generator(voice, _payload):
        return f"safe {voice}"

    generator.last_metrics = None
    _db_obj, _rel, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path, generator)
    exp = adapter.call("experience.intake", {**claims, "content": "metric safe",
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "metric-none-exp"})
    args = {**claims, "experience_id": exp["experience_id"], "idempotency_key": "metric-none-run",
        "source_refs": [f"conversation#{conversation}"]}
    adapter.call("elaboration.elaborate", args)
    assert adapter.events[-1]["tokens"] is None and adapter.events[-1]["cost"] is None
    generator.last_metrics = {"tokens": 5, "cost": float("inf")}
    adapter.call("elaboration.elaborate", {**args, "idempotency_key": "metric-infinite-cost"})
    assert adapter.events[-1]["tokens"] == 5 and adapter.events[-1]["cost"] is None
    generator.last_metrics = {"tokens": 900, "cost": float("inf")}
    adapter.call("elaboration.elaborate", args)
    assert adapter.events[-1]["tokens"] is None and adapter.events[-1]["cost"] is None


def test_stdio_server_runs_offline_across_two_processes(tmp_path):
    db, _rel, conversation, proof, _circuit, _adapter, claims = _setup(tmp_path)
    database_path = db.conn.execute("PRAGMA database_list").fetchone()[2]
    db.conn.close()
    generator_file = tmp_path / "m3_test_generator.py"
    generator_file.write_text("def generate(voice, payload):\n    return 'offline ' + voice\n")
    root = Path(__file__).resolve().parents[1]
    import_check = subprocess.run([sys.executable, "-c",
        "import core.db.interiority_store, engines.interiority_mcp_adapter, engines.interiority_mcp_server"],
        text=True, capture_output=True, cwd=root,
        env={**os.environ, "PYTHONPATH": str(root)})
    assert import_check.returncode == 0, import_check.stderr
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": os.pathsep.join([str(tmp_path), str(root),
            "/tmp/opencode/mem0-env/lib/python3.12/site-packages",
            "/tmp/opencode/jungagent-test-deps/lib/python3.12/site-packages"]),
        "SQLITE_DB_PATH": database_path,
        "JUNGAGENT_AGENT_INSTANCE": claims["agent_instance"],
        "JUNGAGENT_TRANSPORT_CREDENTIAL": proof["secret"],
        "JUNGAGENT_VOICE_GENERATOR": "m3_test_generator:generate",
    })

    def run(messages, overrides=None):
        child_env = {**env, **(overrides or {})}
        completed = subprocess.run([sys.executable, "-m", "engines.interiority_mcp_server"],
            input="\n".join(json.dumps(item) for item in messages) + "\n",
            text=True, capture_output=True, env=child_env, cwd=root, timeout=30)
        assert completed.returncode == 0, completed.stderr
        lines = completed.stdout.splitlines()
        replies = [json.loads(line) for line in lines]
        assert all(item.get("jsonrpc") == "2.0" for item in replies)
        return replies

    def call(name, args, request_id):
        return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                "params": {"name": name, "arguments": args}}

    first = run([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 3, "method": "ping"},
        call("cycle.record_intention", {**claims, "cycle_ref": "stdio-cycle"}, 4),
        call("experience.intake", {**claims, "content": "saved offline",
            "source_refs": [f"conversation#{conversation}"], "idempotency_key": "stdio-exp"}, 5),
        call("question.propose", {**claims, "topic": "continuity", "the_gap": "what persists?",
            "question_kind": "sense_question", "source_kind": "conversation",
            "relevance_justification": "explicit test flow",
            "source_refs": [f"conversation#{conversation}"]}, 6),
    ])
    assert first[0]["result"]["serverInfo"]["name"] == "jungagent-interiority"
    assert "observability.query" in [tool["name"] for tool in first[1]["result"]["tools"]]
    assert first[2]["result"] == {}
    # replies omit the notification, so ids 5 and 6 follow ping and intention.
    exp_result = json.loads(first[4]["result"]["content"][0]["text"])
    proposal = json.loads(first[5]["result"]["content"][0]["text"])
    elaboration = run([call("elaboration.elaborate", {**claims,
        "experience_id": exp_result["experience_id"], "gap_id": proposal["gap_id"],
        "idempotency_key": "stdio-elaboration",
        "source_refs": [f"conversation#{conversation}"]}, 7)])
    assert json.loads(elaboration[0]["result"]["content"][0]["text"])["status"] == "completed"
    later = run([
        call("context.retrieve", claims, 8),
        call("question.query", claims, 9),
        call("cycle.record_result", {**claims, "cycle_ref": "stdio-cycle", "status": "ok"}, 10),
        call("observability.query", claims, 11),
    ])
    assert json.loads(later[0]["result"]["content"][0]["text"])["items"]
    assert json.loads(later[1]["result"]["content"][0]["text"])["items"]
    assert json.loads(later[2]["result"]["content"][0]["text"])["result"] == "ok"
    assert json.loads(later[3]["result"]["content"][0]["text"])["items"]
    no_generator = run([call("elaboration.elaborate", {**claims,
        "experience_id": exp_result["experience_id"], "gap_id": proposal["gap_id"],
        "idempotency_key": "stdio-no-generator",
        "source_refs": [f"conversation#{conversation}"]}, 12)],
        {"JUNGAGENT_VOICE_GENERATOR": ""})
    assert no_generator[0]["result"]["isError"] is True
    assert no_generator[0]["result"]["content"][0]["text"] == "voice_generator_required"

    missing_auth = subprocess.run([sys.executable, "-m", "engines.interiority_mcp_server"],
        input="", text=True, capture_output=True,
        env={**env, "JUNGAGENT_TRANSPORT_CREDENTIAL": ""}, cwd=root, timeout=30)
    assert missing_auth.returncode == 2 and missing_auth.stdout == ""
    missing_instance = subprocess.run([sys.executable, "-m", "engines.interiority_mcp_server"],
        input="", text=True, capture_output=True,
        env={**env, "JUNGAGENT_AGENT_INSTANCE": ""}, cwd=root, timeout=30)
    assert missing_instance.returncode == 2 and missing_instance.stdout == ""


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


def _provider_reply(text, tokens, cost):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(total_tokens=tokens, cost=cost),
    )


def test_configured_voice_generator_factory_and_accumulated_observability(tmp_path, monkeypatch):
    from engines.interiority_mcp_server import _configured_generator

    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR",
        "engines.interiority_voice_generator:generate_voice")
    configured = _configured_generator()
    assert callable(configured)

    replies = iter([_provider_reply(f"texto {n}", n, n / 100) for n in (1, 2, 3)])
    generator = VoiceGenerator(provider=lambda _prompt: next(replies))
    _db_obj, _rel, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path, generator)
    exp = adapter.call("experience.intake", {**claims, "content": "material reservado",
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "voice-metrics-exp"})
    result = adapter.call("elaboration.elaborate", {**claims,
        "experience_id": exp["experience_id"], "idempotency_key": "voice-metrics-run",
        "source_refs": [f"conversation#{conversation}"]})
    assert result["status"] == "completed"
    event = next(row for row in adapter.call("observability.query", claims)["items"]
                 if row["operation"] == "elaboration.elaborate")
    assert (event["tokens"], event["cost"]) == (6, 0.06)
    assert "material reservado" not in repr(adapter.events)


def test_elaboration_retry_records_generation_metrics_after_partial_replay(tmp_path):
    calls = 0

    def provider(_prompt):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("provider temporarily unavailable")
        return _provider_reply(f"texto {calls}", 5, 0.03)

    generator = VoiceGenerator(provider=provider)
    _db_obj, _rel, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path, generator)
    exp = adapter.call("experience.intake", {**claims, "content": "material privado",
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "retry-metrics-exp"})
    arguments = {**claims, "experience_id": exp["experience_id"],
        "idempotency_key": "retry-metrics-run", "source_refs": [f"conversation#{conversation}"]}
    first = adapter.call("elaboration.elaborate", arguments)
    assert first["status"] == "partial"
    retried = adapter.call("elaboration.elaborate", arguments)
    assert retried["retried"] is True
    assert retried["status"] == "completed"
    events = [row for row in adapter.call("observability.query", claims)["items"]
              if row["operation"] == "elaboration.elaborate"]
    assert len(events) == 2
    assert (events[0]["tokens"], events[0]["cost"]) == (5, 0.03)
    assert (events[1]["tokens"], events[1]["cost"]) == (10, 0.06)


def test_partial_voice_failure_keeps_prior_usage_without_logging_private_text(tmp_path):
    calls = 0

    def provider(_prompt):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("texto privado do provedor")
        return _provider_reply("voz produzida", 7, 0.02)

    generator = VoiceGenerator(provider=provider)
    _db_obj, _rel, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path, generator)
    exp = adapter.call("experience.intake", {**claims, "content": "conteudo pessoal",
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "voice-partial-exp"})
    result = adapter.call("elaboration.elaborate", {**claims,
        "experience_id": exp["experience_id"], "idempotency_key": "voice-partial-run",
        "source_refs": [f"conversation#{conversation}"]})
    assert result["status"] == "partial"
    event = next(row for row in adapter.call("observability.query", claims)["items"]
                 if row["operation"] == "elaboration.elaborate")
    assert (event["tokens"], event["cost"]) == (14, 0.04)
    assert "texto privado do provedor" not in repr(adapter.events)
    assert "conteudo pessoal" not in repr(adapter.events)


def test_voice_generator_fails_closed_when_provider_key_is_missing(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("JUNGAGENT_LLM_PROVIDER", "openrouter")
    generator = VoiceGenerator()
    with pytest.raises(ValueError, match="voice_provider_credentials_required"):
        generator("canto", {"subject": "privado"})
    assert generator.last_metrics is None


def test_voice_generator_prompt_filters_internal_payload_fields():
    prompt = VoiceGenerator._prompt("canto", {
        "experience": {"content": "relato", "user_id": "u-secret",
                       "origin_relation_id": "r-secret", "idempotency_key": "i-secret"},
        "question": {"topic": "tema", "the_gap": "lacuna", "user_id": "u-secret"},
    })
    assert "relato" in prompt and "tema lacuna" in prompt
    for secret in ("u-secret", "r-secret", "i-secret", "origin_relation_id"):
        assert secret not in prompt


def test_voice_generator_anthropic_extract_and_missing_key(monkeypatch):
    generator = VoiceGenerator()
    response = SimpleNamespace(
        content=[SimpleNamespace(text="voz")],
        usage=SimpleNamespace(input_tokens=4, output_tokens=6),
    )
    text, metrics = generator._extract(response)
    assert (text, metrics) == ("voz", {"tokens": 10})
    truncated = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="frase cortada"), finish_reason="length")],
        usage=SimpleNamespace(total_tokens=10),
    )
    assert generator._extract(truncated) == (None, {"tokens": 10})
    monkeypatch.setenv("JUNGAGENT_LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError, match="voice_provider_credentials_required"):
        generator("canto", {"subject": "privado"})


def test_voice_generator_invalid_provider_and_empty_model_fallback(monkeypatch):
    generator = VoiceGenerator()
    monkeypatch.setenv("JUNGAGENT_LLM_PROVIDER", "bogus")
    with pytest.raises(ValueError, match="voice_provider_configuration_invalid"):
        generator("canto", {"subject": "privado"})

    class FakeOpenAI:
        def __init__(self, **kwargs):
            pass

        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    FakeOpenAI.request = kwargs
                    return "ok"

    monkeypatch.setenv("JUNGAGENT_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("INTERNAL_MODEL", "")
    import openai
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    generator._request("prompt")
    assert FakeOpenAI.request["model"] == "z-ai/glm-5"
    assert FakeOpenAI.request["max_tokens"] == 2000


def test_configured_generator_adapter_resets_metrics_on_success_failure_and_refusal(tmp_path, monkeypatch):
    from engines import interiority_voice_generator as voice_module
    from engines.interiority_mcp_server import _configured_generator

    replies = iter([_provider_reply("voz", 5, 0.01) for _ in range(3)])
    voice_module._default_generator = VoiceGenerator(provider=lambda _prompt: next(replies))
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR",
        "engines.interiority_voice_generator:generate_voice")
    configured = _configured_generator()
    _db_obj, _rel, conversation, _proof, _circuit, adapter, claims = _setup(tmp_path, configured)
    exp = adapter.call("experience.intake", {**claims, "content": "material",
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "adapter-generator-exp"})
    run_args = {**claims, "experience_id": exp["experience_id"],
        "source_refs": [f"conversation#{conversation}"], "idempotency_key": "adapter-generator-run"}
    assert adapter.call("elaboration.elaborate", run_args)["status"] == "completed"
    assert voice_module.generate_voice.last_metrics["tokens"] == 15
    partial = adapter.call("elaboration.elaborate", {**run_args, "idempotency_key": "adapter-generator-fail"})
    assert partial["status"] == "failed"
    assert voice_module.generate_voice.last_metrics is None
    with pytest.raises(ValueError, match="invalid_arguments"):
        adapter.call("elaboration.elaborate", {**claims, "unexpected": True})
    assert voice_module.generate_voice.last_metrics is None
