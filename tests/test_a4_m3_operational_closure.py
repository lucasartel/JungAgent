"""A4: the M3 two-way circuit over HTTP ``POST /mcp``, without Telegram.

Encounter 1 admits an experience over HTTP, the real instance scheduler runs
``rumination_extro`` while no channel exists, and a new session with no history
reads the elaboration back with ``experience#id`` beside it. A second Relation sees
none of it and a retraction withholds it. Only the LLM is stubbed; offline, $0.
"""
import json
import socket
import sqlite3
import sys
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from core.database import HybridDatabaseManager
from engines.instance_consciousness_scheduler import sync_scheduled_instances
from tests.i1_support import I1World, blob
from tests.m2_transport_identity_support import _INSTANCE_A, _issued
from tests.test_a25_extro_experience_lineage import ECHO, SRC
from tests.test_conversation_compose import ComposeEngine
from tests.test_m3_cross_session_http_mcp import _SimulatedHTTPMCPClient
from tests.test_m3_http_mcp_routes import _load_routes

EXTRO_EVENING = datetime(2027, 1, 2, 19, 10, tzinfo=ZoneInfo("America/Sao_Paulo"))
SURFACES = ("cycle.status", "cycle.retrieve", "identity.read", "rumination.query",
            "context.retrieve", "conversation.compose")


def _no_network(*args, **kwargs):
    raise AssertionError("A4 closure must stay offline")


def _surfaces(client, key):
    """Every read a new session can make, over HTTP."""
    answers = {}
    for name in SURFACES:
        arguments = ({"user_input": "o que ficou daquele relato?", "idempotency_key": key}
                     if name == "conversation.compose" else {})
        response, parsed = client.tool(name, arguments)
        assert response.status_code == 200 and response["result"]["isError"] is False, (name, response)
        answers[name] = parsed
    return answers


def _reopen(monkeypatch, path):
    """A new process: new SQLite handle and freshly loaded route module."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(path, check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.RLock()
    db.agent_instance = _INSTANCE_A
    db.mem0 = None
    db._init_sqlite_schema()
    sys.modules.pop("admin_web.routes.interiority_mcp_routes", None)
    routes = _load_routes(monkeypatch)
    routes.init_interiority_mcp_routes(db)
    return db, routes


def test_two_way_circuit_over_http_mcp_without_telegram(tmp_path, monkeypatch):
    import consciousness_loop
    import core.engine

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")
    monkeypatch.setattr(core.engine, "JungianEngine", lambda _db: ComposeEngine())
    monkeypatch.setattr(consciousness_loop, "ADMIN_USER_ID", "alice")
    monkeypatch.setattr(consciousness_loop.ConsciousnessLoopManager, "_now", lambda _m: EXTRO_EVENING)

    world = I1World(tmp_path, monkeypatch)
    db = world.db
    db.register_agent_instance(instance_id=_INSTANCE_A, display_name="A4 closure")
    assert db.update_agent_instance_consciousness_loop(_INSTANCE_A, True)
    alice_secret = _issued(db, "alice", world.relation)["secret"]
    carol_secret = _issued(db, "carol", world.rel_carol)["secret"]
    routes = _load_routes(monkeypatch)
    routes.init_interiority_mcp_routes(db)

    # -- encounter 1: admit over HTTP with an idempotency key ------------------
    first = _SimulatedHTTPMCPClient(routes, alice_secret)
    assert first.rpc("initialize")["result"]["protocolVersion"] == "2024-11-05"
    assert len(first.rpc("tools/list")["result"]["tools"]) == 24
    turn = {"content": f"{SRC} relato do primeiro encontro", "idempotency_key": "a4-turn-1"}
    _, exchange = first.tool("conversation.exchange", turn)
    eid = exchange["experience"]["experience_id"]
    anchor = exchange["experience"]["source_refs"][0]
    ref = f"experience#{eid}"
    assert exchange["experience"]["lifecycle_state"] == "admitted" and anchor.startswith("mcp_host#")
    _, replay = first.tool("conversation.exchange", turn)
    assert replay["experience"]["reused"] is True
    assert replay["experience"]["experience_id"] == eid

    # -- between encounters: the real scheduler, no channel --------------------
    (outcome,) = sync_scheduled_instances(db, legacy_instance="not_registered")
    assert (outcome["instance_id"], outcome["status"]) == (_INSTANCE_A, "completed")
    rows = db.conn.execute(
        "SELECT phase, source_refs, source_refs_complete FROM consciousness_loop_phase_results "
        "WHERE agent_instance=?", (_INSTANCE_A,)).fetchall()
    assert [(row["phase"], row["source_refs_complete"], json.loads(row["source_refs"]))
            for row in rows] == [("rumination_extro", 1, [ref])]
    assert len(world.extro_prompts()) == 1 and ref in world.extro_prompts()[0]

    # -- restart, new session with no history ----------------------------------
    path = db.conn.execute("PRAGMA database_list").fetchone()[2]
    db.conn.close()
    db, routes = _reopen(monkeypatch, path)
    try:
        second = _SimulatedHTTPMCPClient(routes, alice_secret)
        assert second.rpc("initialize")["result"]["protocolVersion"] == "2024-11-05"
        seen = _surfaces(second, "a4-compose-1")

        status = seen["cycle.status"]["phases"]["rumination_extro"]
        assert status["state"] == "available" and status["source_refs"] == [ref]
        chain = seen["cycle.retrieve"]["transformation_chain"]
        assert chain["experience_and_sources"] == {"present": True, "evidence": [ref]}
        assert chain["verifiable_elaboration"]["present"] is True
        assert "missing_link:manifestation_in_new_encounter" in chain["remaining_uncertainty"]
        fragments = seen["rumination.query"]["kinds"]["fragments"]["items"]
        assert fragments and all(ref in item["source_refs"] for item in fragments)
        assert ECHO in blob(fragments)
        for name in ("context.retrieve", "conversation.compose"):
            reflective = seen[name]["reflective_context"]
            assert reflective["is_instruction"] is False
            signals = [item for item in reflective["items"] if ref in item["source_refs"]]
            assert signals and all(item["ref"].startswith("rumination_") for item in signals), name
            assert ECHO in blob(reflective), name             # the elaboration, ref beside it
        # identity.read answers, but holds nothing from the report: by design (A2.5)
        # rumination born from an MCP experience is never promoted into identity.
        identity = seen["identity.read"]
        assert identity["read_only"] is True
        assert all(identity[section]["items"] == []
                   for section in ("core", "contradictions", "possible_selves"))
        experience = next(item for item in seen["context.retrieve"]["items"]
                          if (item["item_kind"], item["item_id"]) == ("experience", eid))
        assert experience["anchor_valid"] is True and experience["source_refs"] == [anchor]

        # -- a second Relation of the same instance learns nothing -------------
        carol = _SimulatedHTTPMCPClient(routes, carol_secret)
        other = blob(_surfaces(carol, "a4-compose-carol"))
        for private in (SRC, ECHO, ref, anchor):
            assert private not in other, private

        # -- retraction: pending already hides, reconciliation keeps it hidden -
        _, correction = second.tool("correction.apply", {
            "idempotency_key": "a4-retract-1", "action": "correction", "target_kind": "experience",
            "target_id": eid, "reason": "retratar relato", "source_refs": [anchor]})
        pending = blob(_surfaces(second, "a4-compose-1"))
        assert SRC not in pending and ECHO not in pending
        _, reconciled = second.tool("correction.reconcile", {
            "correction_id": correction["correction_id"], "reviewer_id": "a4-reviewer",
            "decisions": [{"record_kind": impact["record_kind"], "record_id": impact["record_id"],
                           "decision": "retracted", "material_version": impact["material_version"]}
                          for impact in correction["impacts"]]})
        assert reconciled["status"] == "reconciled"
        for key in ("a4-compose-1", "a4-compose-2"):          # replayed and fresh package
            after = _surfaces(second, key)
            assert SRC not in blob(after) and ECHO not in blob(after)
        assert after["context.retrieve"]["correction_withheld"]["retracted"] >= 1
        assert after["rumination.query"]["kinds"]["fragments"]["state"] == "retained"
        assert after["cycle.status"]["phases"]["rumination_extro"]["state"] == "withheld"
    finally:
        db.conn.close()
