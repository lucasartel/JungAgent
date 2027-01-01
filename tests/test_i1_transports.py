"""I1: the two read tools over HTTP ``/mcp`` and stdio, scoped by the credential."""
import asyncio
import io
import json

from engines.interiority_mcp_adapter import serve_stdio
from tests.i1_support import I1World, table_counts
from tests.m2_transport_identity_support import _INSTANCE_A, _db, _issued, _register
from tests.test_m3_http_mcp_routes import _Request, _load_routes


def _http(routes, secret, number, method, params=None):
    body = {"jsonrpc": "2.0", "id": number, "method": method, **({"params": params} if params else {})}
    return asyncio.run(routes.mcp_post(_Request("Bearer " + secret, body)))


def test_http_lists_and_serves_both_tools_inside_the_credential_scope(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    other = _register(db, "carol", instance=_INSTANCE_A)
    alice = _issued(db, "alice", relation)["secret"]
    carol = _issued(db, "carol", other)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    names = {t["name"] for t in _http(routes, alice, 1, "tools/list")["result"]["tools"]}
    assert {"identity.read", "rumination.query"} <= names and len(names) == 24
    counts = table_counts(db)
    for name in ("identity.read", "rumination.query"):
        reply = _http(routes, alice, 2, "tools/call", {"name": name, "arguments": {}})
        payload = json.loads(reply["result"]["content"][0]["text"])
        assert payload["read_only"] is True and payload["is_instruction"] is False
    assert table_counts(db) == counts
    # A foreign Relation claimed in the arguments is refused, never honoured.
    forged = _http(routes, carol, 3, "tools/call", {
        "name": "rumination.query", "arguments": {"relation_id": relation}})
    assert forged["error"]["code"] == -32602
    bad = _http(routes, alice, 4, "tools/call", {
        "name": "rumination.query", "arguments": {"limit": 99}})
    assert bad["result"]["isError"] is True
    assert bad["result"]["error"]["code"] == "invalid_arguments"
    assert _http(routes, "x" * 43, 5, "tools/list").status_code == 401


def test_stdio_lists_and_calls_both_tools(tmp_path, monkeypatch):
    world = I1World(tmp_path, monkeypatch)
    world.chain("STDIO")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "rumination.query", "arguments": {"limit": 1}}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "identity.read", "arguments": {"limit": 0}}},
    ]
    sink = io.StringIO()
    counts = table_counts(world.db)
    serve_stdio(world.adapter, io.StringIO("\n".join(map(json.dumps, requests))), sink)
    replies = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert {"identity.read", "rumination.query"} <= {t["name"] for t in replies[0]["result"]["tools"]}
    served = json.loads(replies[1]["result"]["content"][0]["text"])
    assert served["kinds"]["fragments"]["items"][0]["content"] == "STDIO_FRAGMENT"
    assert replies[2]["result"]["isError"] is True
    assert table_counts(world.db) == counts
