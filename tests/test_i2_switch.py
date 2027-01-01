"""I2: the ``dream_reading_enabled`` column: additive, default off, fail closed, HTTP read-only."""
import asyncio
import json

import pytest

from core.db.dream_gate import dream_reading_enabled
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _db, _issued, _register
from tests.test_m3_http_mcp_routes import _Request, _load_routes


def _http(routes, secret, number, method, params=None):
    body = {"jsonrpc": "2.0", "id": number, "method": method, **({"params": params} if params else {})}
    return asyncio.run(routes.mcp_post(_Request("Bearer " + secret, body)))


def test_column_is_additive_default_off_and_survives_a_second_init(tmp_path):
    db = _db(tmp_path)
    instance = db.register_agent_instance(instance_id="dream_test", display_name="Dream test",
                                          host_kind="other")
    assert instance["dream_reading_enabled"] == 0
    assert db.update_agent_instance_dream_reading("dream_test", True)["dream_reading_enabled"] == 1
    assert dream_reading_enabled(db, "dream_test") is True
    db._init_agent_instances_schema()            # idempotent: the opt-in is not reset
    assert db.get_agent_instance("dream_test")["dream_reading_enabled"] == 1
    assert db.update_agent_instance_dream_reading("dream_test", False)["dream_reading_enabled"] == 0
    with pytest.raises(ValueError, match="agent_instance_not_found"):
        db.update_agent_instance_dream_reading("missing", True)
    with pytest.raises(ValueError, match="agent_instance_dream_reading_invalid"):
        db.update_agent_instance_dream_reading("dream_test", "yes")


def test_column_is_added_to_an_existing_table_and_old_rows_read_as_off(tmp_path):
    db = _db(tmp_path)
    db.register_agent_instance(instance_id="old_one", display_name="Old", host_kind="other")
    db.conn.execute("ALTER TABLE agent_instances DROP COLUMN dream_reading_enabled")
    db.conn.commit()
    assert dream_reading_enabled(db, "old_one") is False      # no column: off, no error
    db._init_agent_instances_schema()
    assert db.get_agent_instance("old_one")["dream_reading_enabled"] == 0


@pytest.mark.parametrize("value", [None, "", "  ", 7, "missing_instance"])
def test_a_missing_or_malformed_instance_reads_as_off(tmp_path, value):
    assert dream_reading_enabled(_db(tmp_path), value) is False


def test_http_dream_query_and_readers_write_nothing_under_query_only(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    conversation = _conversation(db, relation, instance=_INSTANCE_A, user="alice")
    secret = _issued(db, "alice", relation)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")
    db.conn.execute("INSERT OR IGNORE INTO agent_instances (instance_id, display_name, status, "
                    "created_at, updated_at) VALUES (?, 'x', 'active', datetime('now'), "
                    "datetime('now'))", (_INSTANCE_A,))
    db.conn.execute("UPDATE agent_instances SET dream_reading_enabled=1 WHERE instance_id=?",
                    (_INSTANCE_A,))
    db.conn.execute(
        "INSERT INTO agent_dreams (user_id,agent_instance,ownership_class,origin_class,"
        "origin_relation_id,origin_participant_user_id,source_refs_json,provenance_json,"
        "dream_content,symbolic_theme,extracted_insight,status) VALUES ('alice',?, "
        "'relation_private','relation_private',?,'alice',?,'{}','HTTP_SONHO','T','I','pending')",
        (_INSTANCE_A, relation, json.dumps([f"conversation#{conversation}"])))
    db.conn.commit()
    names = {t["name"] for t in _http(routes, secret, 1, "tools/list")["result"]["tools"]}
    assert "dream.query" in names and len(names) == 24
    db.conn.execute("PRAGMA query_only=ON")
    try:
        changes = db.conn.total_changes
        reply = _http(routes, secret, 2, "tools/call", {"name": "dream.query", "arguments": {}})
        assert reply["result"].get("isError") is not True, reply
        payload = json.loads(reply["result"]["content"][0]["text"])
        assert payload["state"] == "available" and "HTTP_SONHO" in json.dumps(payload)
        assert payload["items"][0]["epistemic_status"] == "symbolic_dream"
        for number, name in enumerate(("identity.read", "rumination.query", "cycle.status",
                                       "cycle.retrieve", "will.state"),
                                      start=10):
            out = _http(routes, secret, number, "tools/call", {"name": name, "arguments": {}})
            assert out["result"].get("isError") is not True, (name, out)
        assert db.conn.total_changes == changes
        bad = _http(routes, secret, 30, "tools/call", {"name": "dream.query",
                                                       "arguments": {"limit": 99}})
        assert bad["result"]["isError"] is True
        assert bad["result"]["error"]["code"] == "invalid_arguments"
        forged = _http(routes, secret, 31, "tools/call", {
            "name": "dream.query", "arguments": {"relation_id": "other"}})
        assert forged["error"]["code"] == -32602
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    db.conn.execute("UPDATE agent_instances SET dream_reading_enabled=0")
    db.conn.commit()
    off = json.loads(_http(routes, secret, 40, "tools/call", {
        "name": "dream.query", "arguments": {}})["result"]["content"][0]["text"])
    assert off["state"] == "disabled" and "HTTP_SONHO" not in json.dumps(off)
