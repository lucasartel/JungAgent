"""Offline protocol and authentication checks for the HTTP MCP boundary."""
from __future__ import annotations

import asyncio
import importlib
import sys
import types
import time
import threading
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.m2_transport_identity_support import _db, _issued, _register, _INSTANCE_A
from engines.transport_identity import revoke_transport_credential
from engines.interiority_voice_generator import VoiceGenerator


_HTTP_GENERATORS = []


def create_voice_generator():
    token_count = 1 if len(_HTTP_GENERATORS) == 0 else 10
    _HTTP_GENERATORS.append(token_count)

    def provider(_prompt):
        time.sleep(0.02)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="voz"))],
                               usage=SimpleNamespace(total_tokens=token_count, cost=token_count / 100))
    return VoiceGenerator(provider=provider)


def generate_voice(voice, payload):
    raise AssertionError("HTTP path should use an isolated factory")


class _Router:
    def __init__(self, **_kwargs):
        self.routes = []

    def post(self, path):
        return lambda fn: self.routes.append((path, fn)) or fn


class _Response(dict):
    def __init__(self, content, status_code=200):
        super().__init__(content)
        self.status_code = status_code


def _load_routes(monkeypatch):
    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter = _Router
    fastapi.Request = object
    responses = types.ModuleType("fastapi.responses")
    responses.JSONResponse = _Response
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses)
    routes_package = types.ModuleType("admin_web.routes")
    routes_package.__path__ = [str(Path(__file__).resolve().parents[1] / "admin_web" / "routes")]
    monkeypatch.setitem(sys.modules, "admin_web.routes", routes_package)
    sys.modules.pop("admin_web.routes.interiority_mcp_routes", None)
    return importlib.import_module("admin_web.routes.interiority_mcp_routes")


class _Request:
    def __init__(self, authorization, body=None, malformed=False):
        self.headers = {"authorization": authorization} if authorization is not None else {}
        self.body = body
        self.malformed = malformed

    async def json(self):
        if self.malformed:
            raise ValueError("bad json")
        return self.body

    async def stream(self):
        import json
        yield json.dumps(self.body).encode() if self.body is not None else b"{"


def test_http_mcp_requires_bearer_and_handles_jsonrpc(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    denied = asyncio.run(routes.mcp_post(_Request(None, {"jsonrpc": "2.0", "id": 1, "method": "ping"})))
    unknown = asyncio.run(routes.mcp_post(_Request("Bearer " + "x" * 43, {"jsonrpc": "2.0", "id": 1, "method": "ping"})))
    assert denied.status_code == unknown.status_code == 401
    assert denied == unknown

    init = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], {"jsonrpc": "2.0", "id": 1, "method": "initialize"})))
    tools = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})))
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert "capabilities" in [item["name"] for item in tools["result"]["tools"]]

    invalid = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "capabilities", "arguments": {"agent_instance": "forged"}}})))
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "invalid-configuration")
    unknown_method = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], {"jsonrpc": "2.0", "id": 4, "method": "absent"})))
    malformed = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], malformed=True)))
    bad_request = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], [])))
    assert invalid["error"]["code"] == -32602
    assert unknown_method["error"]["code"] == -32601
    assert malformed["error"]["code"] == -32700
    assert bad_request["error"]["code"] == -32600


def test_http_mcp_scoped_host_and_admitted_experience_anchors(monkeypatch, tmp_path):
    import json
    from core.db.erase import erase_relation

    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance="anchor-a")
    same_instance_relation = _register(db, "bob", instance="anchor-a")
    other_relation = _register(db, "bob", instance="anchor-b")
    token = _issued(db, "alice", relation, instance="anchor-a")["secret"]
    same_instance_token = _issued(
        db, "bob", same_instance_relation, instance="anchor-a"
    )["secret"]
    other_token = _issued(db, "bob", other_relation, instance="anchor-b")["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    def call(secret, number, name, arguments):
        response = asyncio.run(routes.mcp_post(_Request("Bearer " + secret, {
            "jsonrpc": "2.0", "id": number, "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })))
        return response["result"]

    def value(result):
        return json.loads(result["content"][0]["text"])

    registered = value(call(token, 1, "provenance.register_host_anchor", {
        "host_operation": "openbot.history_read", "operation_version": "v1",
    }))
    assert registered["source_ref"].startswith("mcp_host#")
    replay = value(call(token, 2, "provenance.register_host_anchor", {
        "host_operation": "openbot.history_read", "operation_version": "v1",
    }))
    assert replay["source_ref"] == registered["source_ref"] and replay["reused"]

    first = value(call(token, 3, "experience.intake", {
        "content": "experiencia recebida do host", "source_refs": [registered["source_ref"]],
        "idempotency_key": "external-anchor-first",
    }))
    assert first["lifecycle_state"] == "admitted"
    intake_replay = value(call(token, 31, "experience.intake", {
        "content": "experiencia recebida do host", "source_refs": [registered["source_ref"]],
        "idempotency_key": "external-anchor-first",
    }))
    assert intake_replay["reused"]
    assert value(call(token, 4, "experience.intake", {
        "content": "experiencia seguinte", "source_refs": [f"experience#{first['experience_id']}"],
        "idempotency_key": "external-anchor-second",
    }))['lifecycle_state'] == "admitted"

    second_id = db.conn.execute(
        "SELECT id FROM interiority_experiences WHERE idempotency_key='external-anchor-second'"
    ).fetchone()[0]
    question = call(token, 5, "question.propose", {
        "topic": "continuidade", "the_gap": "Como preservar esta experiencia?",
        "question_kind": "sense_question", "source_kind": "conversation",
        "relevance_justification": "teste de ancora admitida",
        "source_refs": [f"experience#{second_id}"],
    })
    assert question["isError"] is False
    elaboration = call(token, 6, "elaboration.elaborate", {
        "idempotency_key": "experience-anchor-elaboration",
        "experience_id": second_id, "source_refs": [f"experience#{second_id}"],
    })
    assert elaboration["isError"] is False
    assert value(elaboration)["status"] == "completed"

    invalid_source_kind = call(token, 61, "question.propose", {
        "topic": "origem desconhecida", "the_gap": "Esta origem pode ser usada?",
        "question_kind": "sense_question", "source_kind": "experience",
        "relevance_justification": "entrada deve ser validada antes de gravar",
        "source_refs": [f"experience#{second_id}", registered["source_ref"]],
    })
    assert invalid_source_kind["isError"] is True
    assert "question_source_kind_invalid" in invalid_source_kind["content"][0]["text"]
    assert db.conn.execute(
        "SELECT COUNT(*) FROM knowledge_gaps WHERE the_gap='Esta origem pode ser usada?'"
    ).fetchone()[0] == 0

    missing = call(token, 7, "experience.intake", {
        "content": "sem referencia registrada", "source_refs": ["mcp_host#999999"],
        "idempotency_key": "external-anchor-missing",
    })
    assert value(missing)["lifecycle_state"] == "refused"
    refused_id = db.conn.execute(
        "SELECT id FROM interiority_experiences WHERE idempotency_key='external-anchor-missing'"
    ).fetchone()[0]
    refused_question = call(token, 8, "question.propose", {
        "topic": "recusa", "the_gap": "Fonte recusada?", "question_kind": "sense_question",
        "source_kind": "conversation", "relevance_justification": "teste fail closed",
        "source_refs": [f"experience#{refused_id}"],
    })
    assert refused_question["isError"] is False
    stored_question = db.conn.execute(
        "SELECT question_state FROM knowledge_gaps WHERE the_gap='Fonte recusada?'"
    ).fetchone()
    assert stored_question[0] == "blocked"

    correction = call(token, 11, "correction.apply", {
        "idempotency_key": "block-experience-anchor",
        "action": "correction", "target_kind": "experience",
        "target_id": first["experience_id"], "reason": "validar bloqueio de ancora",
        "source_refs": [registered["source_ref"]],
    })
    assert correction["isError"] is False
    blocked_question = call(token, 12, "question.propose", {
        "topic": "experiencia corrigida", "the_gap": "Experiencia sob revisao?",
        "question_kind": "sense_question", "source_kind": "conversation",
        "relevance_justification": "ancora com correcao pendente",
        "source_refs": [f"experience#{first['experience_id']}"],
    })
    assert blocked_question["isError"] is False
    assert db.conn.execute(
        "SELECT question_state FROM knowledge_gaps WHERE the_gap='Experiencia sob revisao?'"
    ).fetchone()[0] == "blocked"

    cross_relation = value(call(other_token, 9, "experience.intake", {
        "content": "outra relacao", "source_refs": [registered["source_ref"]],
        "idempotency_key": "external-anchor-cross-relation",
    }))
    assert cross_relation["lifecycle_state"] == "refused"
    same_instance_cross_relation = value(call(same_instance_token, 10, "experience.intake", {
        "content": "outra relation na mesma instancia",
        "source_refs": [registered["source_ref"]],
        "idempotency_key": "external-anchor-same-instance-cross-relation",
    }))
    assert same_instance_cross_relation["lifecycle_state"] == "refused"

    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_experiences WHERE idempotency_key='external-anchor-first'"
    ).fetchone()[0] == 1
    counts = erase_relation(db.conn, relation)
    assert counts["interiority_mcp_host_anchors"] == 1
    assert db.conn.execute(
        "SELECT COUNT(*) FROM interiority_mcp_host_anchors WHERE origin_relation_id=?", (relation,)
    ).fetchone()[0] == 0


def test_http_mcp_host_anchor_rejects_non_string_values(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    token = _issued(db, "alice", relation, instance=_INSTANCE_A)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    for field in ("host_operation", "operation_version"):
        response = asyncio.run(routes.mcp_post(_Request("Bearer " + token, {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "provenance.register_host_anchor", "arguments": {
                "host_operation": "valid.operation", "operation_version": "v1",
                field: 7,
            }},
        })))
        result = response["result"]
        assert result["isError"] is True
        assert "host_anchor_operation_invalid" in result["content"][0]["text"]


def test_http_mcp_generator_is_opt_in_for_other_operations(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    monkeypatch.delenv("JUNGAGENT_VOICE_GENERATOR", raising=False)
    auth = "Bearer " + issued["secret"]
    for request_id, method in enumerate(("initialize", "ping", "tools/list"), start=1):
        response = asyncio.run(routes.mcp_post(_Request(auth, {
            "jsonrpc": "2.0", "id": request_id, "method": method,
        })))
        assert "result" in response
    caps = asyncio.run(routes.mcp_post(_Request(auth, {
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "capabilities", "arguments": None},
    })))
    assert caps["result"]["isError"] is False

    notification = asyncio.run(routes.mcp_post(_Request(auth, {
        "jsonrpc": "2.0", "method": "notifications/initialized", "params": None,
    })))
    assert notification.status_code == 202

    monkeypatch.delenv("JUNGAGENT_VOICE_GENERATOR", raising=False)
    elaboration = asyncio.run(routes.mcp_post(_Request(auth, {
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "elaboration.elaborate", "arguments": {
            "idempotency_key": "missing-generator", "source_refs": [],
        }},
    })))
    assert elaboration["result"]["isError"] is True
    assert elaboration["result"]["content"][0]["text"] == "voice_generator_required"


def test_http_compose_keeps_credential_scope_without_injecting_claims(monkeypatch, tmp_path):
    import json
    from engines.interiority_mcp_adapter import InteriorityMCPAdapter

    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    token = _issued(db, "alice", relation, instance=_INSTANCE_A)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    seen = []
    original_call = InteriorityMCPAdapter.call

    def recording_call(self, name, arguments=None):
        seen.append((name, dict(arguments or {})))
        if name == "conversation.compose":
            if set(arguments) != {"user_input", "chat_history", "idempotency_key"}:
                raise ValueError("invalid_arguments")
            return {"thesis": "synthetic", "memory_dossier": "synthetic"}
        if name == "context.retrieve":
            return {"ok": True}
        return original_call(self, name, arguments)

    monkeypatch.setattr(InteriorityMCPAdapter, "call", recording_call)

    def rpc(number, name, arguments):
        return asyncio.run(routes.mcp_post(_Request("Bearer " + token, {
            "jsonrpc": "2.0", "id": number, "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })))

    compose_args = {"user_input": "synthetic input", "chat_history": [],
                    "idempotency_key": "route-compose-1"}
    success = rpc(1, "conversation.compose", compose_args)
    assert "result" in success
    assert json.loads(success["result"]["content"][0]["text"])["thesis"] == "synthetic"
    assert seen[-1] == ("conversation.compose", compose_args)

    forged = rpc(2, "conversation.compose", {**compose_args, "agent_instance": "other"})
    assert forged["error"]["code"] == -32602
    extra = rpc(3, "conversation.compose", {**compose_args, "unknown": "x"})
    assert extra["result"]["isError"] is True
    assert "invalid_arguments" in extra["result"]["content"][0]["text"]

    legacy = rpc(4, "context.retrieve", {})
    assert "result" in legacy
    assert seen[-1][0] == "context.retrieve"
    assert seen[-1][1]["agent_instance"] == _INSTANCE_A
    assert seen[-1][1]["relation_id"] == relation


def test_http_compose_retries_after_failure_with_same_key(monkeypatch, tmp_path):
    import json
    from engines.interiority_mcp_adapter import InteriorityMCPAdapter
    from tests.test_conversation_compose import ComposeEngine

    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    token = _issued(db, "alice", relation, instance=_INSTANCE_A)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    class FailOnceEngine(ComposeEngine):
        def _generate_thesis(self, user_input, history):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("synthetic transient failure")
            return {"text": "canto recuperado"}

    original_init = InteriorityMCPAdapter.__init__
    engine = FailOnceEngine()

    def init_with_engine(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.conversation_engine = engine

    monkeypatch.setattr(InteriorityMCPAdapter, "__init__", init_with_engine)
    request_args = {"user_input": "mesmo pedido", "chat_history": [],
                    "idempotency_key": "http-retry-after-fail"}

    def call(request_id):
        return asyncio.run(routes.mcp_post(_Request("Bearer " + token, {
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "conversation.compose", "arguments": request_args},
        })))

    first = call(1)
    assert first["result"]["isError"] is True
    assert "conversation_compose_failed" in first["result"]["content"][0]["text"]
    second = call(2)
    assert second["result"]["isError"] is False
    assert json.loads(second["result"]["content"][0]["text"])["thesis"] == "canto recuperado"
    assert engine.calls == 2


def test_http_mcp_invalid_generator_configuration_is_controlled(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "malformed")
    response = asyncio.run(routes.mcp_post(_Request("Bearer " + issued["secret"], {
        "jsonrpc": "2.0", "id": 1, "method": "ping",
    })))
    assert response["error"] == {"code": -32603, "message": "Server configuration error"}
    assert "traceback" not in str(response).lower()


def test_http_mcp_null_params_and_arguments_and_claims(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")
    auth = "Bearer " + issued["secret"]

    for request_id, method in enumerate(("ping", "tools/list"), start=1):
        response = asyncio.run(routes.mcp_post(_Request(auth, {
            "jsonrpc": "2.0", "id": request_id, "method": method, "params": None,
        })))
        assert "result" in response
    null_arguments = asyncio.run(routes.mcp_post(_Request(auth, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "capabilities", "arguments": None},
    })))
    assert null_arguments["result"]["isError"] is False

    for claim, forged in (("participant_user_id", "mallory"), ("relation_id", "forged-relation")):
        response = asyncio.run(routes.mcp_post(_Request(auth, {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "capabilities", "arguments": {claim: forged}},
        })))
        assert response["error"]["code"] == -32602

    for invalid_params in ([], "bad", 1, True):
        response = asyncio.run(routes.mcp_post(_Request(auth, {
            "jsonrpc": "2.0", "id": 5, "method": "ping", "params": invalid_params,
        })))
        assert response["error"]["code"] == -32602


def test_http_mcp_keeps_concurrent_identity_scopes_separate(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation_a = _register(db, "alice", instance="instance-a")
    relation_b = _register(db, "bob", instance="instance-b")
    token_a = _issued(db, "alice", relation_a, instance="instance-a")["secret"]
    token_b = _issued(db, "bob", relation_b, instance="instance-b")["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    async def call(token, request_id):
        return await routes.mcp_post(_Request("Bearer " + token, {
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "cycle.record_intention", "arguments": {"cycle_ref": "same-ref"}},
        }))

    async def run_both():
        return await asyncio.gather(call(token_a, 1), call(token_b, 2))

    first, second = asyncio.run(run_both())
    assert first["result"]["content"] and second["result"]["content"]
    stored = db.conn.execute(
        "SELECT agent_instance, relation_id FROM interiority_mcp_cycles WHERE cycle_ref='same-ref' ORDER BY agent_instance"
    ).fetchall()
    assert {(row["agent_instance"], row["relation_id"]) for row in stored} == {
        ("instance-a", relation_a), ("instance-b", relation_b)
    }


def test_http_mcp_concurrent_initialization_does_not_block_event_loop(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    from engines.interiority_circuit import InteriorityCircuit
    original_init = InteriorityCircuit.__init__
    init_started = threading.Event()

    def slow_init(self, *args, **kwargs):
        init_started.set()
        time.sleep(0.06)
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(InteriorityCircuit, "__init__", slow_init)
    request = _Request("Bearer " + issued["secret"], {
        "jsonrpc": "2.0", "id": 1, "method": "ping",
    })

    async def run():
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            for _ in range(20):
                ticks += 1
                await asyncio.sleep(0.005)

        responses = await asyncio.gather(
            routes.mcp_post(request), routes.mcp_post(request), heartbeat()
        )
        return responses[:2], ticks

    responses, ticks = asyncio.run(run())
    assert init_started.is_set()
    assert all(response["result"] == {} for response in responses)
    assert ticks >= 10


def test_http_mcp_revoked_and_expired_credentials_share_401(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    revoked = _issued(db, "alice", relation)
    expired = _issued(db, "alice", relation, ttl_seconds=1)
    routes.init_interiority_mcp_routes(db)
    assert revoke_transport_credential(db, revoked["credential_id"])

    future = datetime.now(timezone.utc) + timedelta(seconds=5)
    monkeypatch.setattr("engines.transport_identity._now", lambda: future)
    body = {"jsonrpc": "2.0", "id": 7, "method": "ping"}
    revoked_response = asyncio.run(routes.mcp_post(_Request("Bearer " + revoked["secret"], body)))
    expired_response = asyncio.run(routes.mcp_post(_Request("Bearer " + expired["secret"], body)))
    assert revoked_response.status_code == expired_response.status_code == 401
    assert revoked_response == expired_response


def test_http_mcp_rejects_oversized_body_before_json_parse(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    request = _Request("Bearer " + issued["secret"], {"private": "x"})
    request.headers["content-length"] = str(routes.MAX_MCP_REQUEST_BYTES + 1)
    response = asyncio.run(routes.mcp_post(request))
    assert response.status_code == 413
    assert response["error"] == {"code": -32600, "message": "Request too large"}
    assert "private" not in str(response)


def test_http_mcp_invalid_content_length_and_generic_notification(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    issued = _issued(db, "alice", relation)
    routes.init_interiority_mcp_routes(db)
    auth = "Bearer " + issued["secret"]
    for value in ("abc", "-1"):
        request = _Request(auth, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        request.headers["content-length"] = value
        response = asyncio.run(routes.mcp_post(request))
        assert response["error"]["code"] == -32600
        assert response["error"]["message"] == "Invalid Request"
    notification = asyncio.run(routes.mcp_post(_Request(auth, {
        "jsonrpc": "2.0", "method": "notifications/cancelled",
    })))
    assert notification.status_code == 202


def test_http_mcp_elaboration_is_nonblocking_and_generator_metrics_are_isolated(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    _HTTP_GENERATORS.clear()
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    conversation = __import__("tests.m2_transport_identity_support", fromlist=["_conversation"])._conversation(
        db, relation, instance=_INSTANCE_A, user="alice")
    issued = _issued(db, "alice", relation)
    from engines.interiority_circuit import InteriorityCircuit
    from tests.test_m3_mcp_adapter import _generator
    circuit = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(agent_instance=_INSTANCE_A, participant_user_id="alice",
        relation_id=relation, content="offline", source_refs=[f"conversation#{conversation}"],
        idempotency_key="http-concurrent-exp")
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_http_mcp_routes:generate_voice")
    auth = "Bearer " + issued["secret"]

    async def call(request_id):
        return await routes.mcp_post(_Request(auth, {
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "elaboration.elaborate", "arguments": {
                "experience_id": exp["experience_id"], "idempotency_key": f"http-run-{request_id}",
                "source_refs": [f"conversation#{conversation}"],
            }},
        }))

    async def run():
        ticks = 0
        async def heartbeat():
            nonlocal ticks
            for _ in range(30):
                ticks += 1
                await asyncio.sleep(0.002)
        results = await asyncio.gather(call(1), call(2), heartbeat())
        return results[:2], ticks

    responses, ticks = asyncio.run(run())
    assert all(response["result"]["isError"] is False for response in responses), responses
    events = db.conn.execute("SELECT tokens, cost FROM interiority_mcp_events WHERE operation='elaboration.elaborate' ORDER BY id").fetchall()
    assert sorted(row["tokens"] for row in events) == [3, 30]
    assert sorted(round(row["cost"], 2) for row in events) == [0.03, 0.3]
    assert ticks > 10


def test_http_conversation_exchange_authenticates_two_instances_on_shared_db(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    instance_b = "jung_m2_http_b"
    db.register_agent_instance(instance_id=instance_b, display_name="HTTP second instance")
    relation_a = _register(db, "alice", instance=_INSTANCE_A)
    relation_b = _register(db, "bob", instance=instance_b)
    token_a = _issued(db, "alice", relation_a, instance=_INSTANCE_A)["secret"]
    token_b = _issued(db, "bob", relation_b, instance=instance_b)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_http_mcp_routes:create_voice_generator")

    def exchange(token, request_id, content, key):
        return asyncio.run(routes.mcp_post(_Request("Bearer " + token, {
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "conversation.exchange", "arguments": {
                "content": content, "idempotency_key": key,
            }},
        })))

    async def exchange_concurrently(token, request_id, content, key):
        return await routes.mcp_post(_Request("Bearer " + token, {
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "conversation.exchange", "arguments": {
                "content": content, "idempotency_key": key,
            }},
        }))

    async def run_concurrent_exchanges():
        return await asyncio.gather(
            exchange_concurrently(token_a, 1, "alice HTTP private turn", "alice-http-turn"),
            exchange_concurrently(token_b, 2, "bob HTTP private turn", "bob-http-turn"),
        )

    result_a, result_b = asyncio.run(run_concurrent_exchanges())
    assert result_a["result"]["isError"] is False
    assert result_b["result"]["isError"] is False
    rows = db.conn.execute(
        "SELECT agent_instance, origin_relation_id, content FROM interiority_experiences "
        "WHERE content LIKE '%HTTP private turn' ORDER BY content"
    ).fetchall()
    assert {(row["agent_instance"], row["origin_relation_id"], row["content"]) for row in rows} == {
        (_INSTANCE_A, relation_a, "alice HTTP private turn"),
        (instance_b, relation_b, "bob HTTP private turn"),
    }
