"""Cross-session HTTP MCP persistence and governance gap tests (M3/Cut D)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import threading

from core.database import HybridDatabaseManager
from engines.transport_identity import revoke_transport_credential
from tests.m2_transport_identity_support import _INSTANCE_A, _db, _issued, _register
from tests.test_m3_http_mcp_routes import _Request, _load_routes

_INSTANCE_B = "jung_m3_cross_b"


class _SimulatedHTTPMCPClient:
    """Minimal local client modeling HTTP POST /mcp calls with zero memory buffer."""

    def __init__(self, routes_mod, secret: str):
        self._routes = routes_mod
        self._auth = "Bearer " + secret
        self._next_id = 1
        self.modeled_replies: list[str] = []

    def rpc(self, method: str, params=None):
        req_id = None if method.startswith("notifications/") else self._next_id
        if req_id is not None:
            self._next_id += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            payload["id"] = req_id
        if params is not None:
            payload["params"] = params
        return asyncio.run(self._routes.mcp_post(_Request(self._auth, payload)))

    def tool(self, name: str, arguments: dict):
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if resp.status_code != 200 or "error" in resp:
            return resp, None
        result = resp["result"]
        text = result["content"][0]["text"]
        parsed = text if result["isError"] else json.loads(text)
        return resp, parsed

    def compose_modeled_reply(self, items: list[dict], *, exclude_exp_id: int | None = None) -> str:
        """Model client-side consumption of verified prior MCP items (synthetic simulation)."""
        verified_prior = [
            str(item["content"])
            for item in items
            if item.get("anchor_valid") is True
            and item.get("content")
            and not (item.get("item_kind") == "experience" and item.get("item_id") == exclude_exp_id)
        ]
        reply = " | ".join(verified_prior) if verified_prior else "sem_contexto_verificado"
        self.modeled_replies.append(reply)
        return reply


def _reopen_backend(monkeypatch, db_path: str):
    """Reopen persistent SQLite handle and reload HTTP MCP route module state."""
    db2 = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db2.conn = sqlite3.connect(db_path, check_same_thread=False)
    db2.conn.row_factory = sqlite3.Row
    db2._lock = threading.RLock()
    db2.agent_instance = _INSTANCE_A
    db2.mem0 = None
    db2._init_sqlite_schema()
    routes2 = _load_routes(monkeypatch)
    routes2.init_interiority_mcp_routes(db2)
    return db2, routes2


def test_http_mcp_cross_session_reopen_idempotency_isolation_correction_and_revocation(monkeypatch, tmp_path):
    routes1 = _load_routes(monkeypatch)
    db1 = _db(tmp_path)
    db_path = db1.conn.execute("PRAGMA database_list").fetchone()[2]
    db1.register_agent_instance(instance_id=_INSTANCE_A, display_name="Inst A")
    db1.register_agent_instance(instance_id=_INSTANCE_B, display_name="Inst B")
    rel_a = _register(db1, "alice", instance=_INSTANCE_A)
    rel_b = _register(db1, "bob", instance=_INSTANCE_B)
    secret_a = _issued(db1, "alice", rel_a, instance=_INSTANCE_A)["secret"]
    cred_b = _issued(db1, "bob", rel_b, instance=_INSTANCE_B)
    routes1.init_interiority_mcp_routes(db1)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")

    turn1_text = "Decisao sintetica da sessao 1 sobre caderno de campo"
    turn2_text = "Abertura da sessao 2 sem buffer previo"

    # --- Session 1 (Client 1 -> POST /mcp -> db1) ---
    client1 = _SimulatedHTTPMCPClient(routes1, secret_a)
    assert client1.rpc("initialize")["result"]["protocolVersion"] == "2024-11-05"
    assert client1.rpc("notifications/initialized").status_code == 202
    _, intent = client1.tool("cycle.record_intention", {"cycle_ref": "cross-sess-c1"})
    assert intent["intention"] == "recorded"

    _, ex1 = client1.tool(
        "conversation.exchange",
        {"content": turn1_text, "idempotency_key": "cross-sess-turn-1", "focus": "caderno campo", "limit": 5},
    )
    exp1_id = ex1["experience"]["experience_id"]
    anchor1_ref = ex1["experience"]["source_refs"][0]
    assert ex1["experience"]["operation"] == "experience.intake"
    assert ex1["experience"]["lifecycle_state"] == "admitted"
    assert anchor1_ref.startswith("mcp_host#")

    # Idempotent replay keeps the exact experience/anchor pair.
    _, replay1 = client1.tool(
        "conversation.exchange",
        {"content": turn1_text, "idempotency_key": "cross-sess-turn-1", "focus": "caderno campo", "limit": 5},
    )
    assert replay1["experience"]["reused"] is True
    assert replay1["experience"]["experience_id"] == exp1_id
    assert replay1["experience"]["source_refs"] == [anchor1_ref]

    # Same key with different content refuses without overwriting or duplicating.
    conflict_resp, conflict_err = client1.tool(
        "conversation.exchange",
        {"content": "conteudo alterado conflitante", "idempotency_key": "cross-sess-turn-1"},
    )
    assert conflict_resp["result"]["isError"] is True
    assert conflict_err == "idempotency_key_payload_mismatch"
    assert db1.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 1
    assert db1.conn.execute("SELECT COUNT(*) FROM interiority_mcp_host_anchors").fetchone()[0] == 1
    assert db1.conn.execute(
        "SELECT content FROM interiority_experiences WHERE id = ?", (exp1_id,)
    ).fetchone()[0] == turn1_text

    _, res1 = client1.tool("cycle.record_result", {"cycle_ref": "cross-sess-c1", "status": "ok"})
    assert res1["execution_confirmed"] == "confirmed"

    # --- Full backend + client reopen on same persistent SQLite path ---
    cred_a_id = db1.conn.execute(
        "SELECT credential_id FROM transport_credentials WHERE relation_id = ?", (rel_a,)
    ).fetchone()[0]
    db1.conn.close()
    sys.modules.pop("admin_web.routes.interiority_mcp_routes", None)
    del client1, routes1, db1

    db2, routes2 = _reopen_backend(monkeypatch, db_path)
    try:
        # --- Session 2 (fresh Client 2 -> POST /mcp -> db2) ---
        client2 = _SimulatedHTTPMCPClient(routes2, secret_a)
        assert client2.rpc("initialize")["result"]["protocolVersion"] == "2024-11-05"
        assert client2.rpc("notifications/initialized").status_code == 202

        _, ctx2 = client2.tool("context.retrieve", {"focus": "caderno campo", "limit": 5})
        assert ctx2["scope"] == {"agent_instance": _INSTANCE_A, "relation_id": rel_a}
        first_item = ctx2["items"][0]
        assert (first_item["item_kind"], first_item["item_id"]) == ("experience", exp1_id)
        assert first_item["source_refs"] == [anchor1_ref]
        assert first_item["anchor_valid"] is True
        assert first_item["anchor_support"]["refs"][anchor1_ref] == "verified"
        assert first_item["scope_label"] == {"origin_class": "relation_private", "origin_relation_id": rel_a}
        assert first_item["content"] == turn1_text

        # New turn in Session 2 recovers Turn 1 among first results WITHOUT using Turn 2 as evidence.
        _, ex2 = client2.tool(
            "conversation.exchange",
            {"content": turn2_text, "idempotency_key": "cross-sess-turn-2", "focus": "caderno campo", "limit": 5},
        )
        exp2_id = ex2["experience"]["experience_id"]
        anchor2_ref = ex2["experience"]["source_refs"][0]
        prior_items = [
            it for it in ex2["context"]["items"]
            if not (it["item_kind"] == "experience" and it["item_id"] == exp2_id)
        ]
        assert prior_items[0]["item_id"] == exp1_id
        assert prior_items[0]["source_refs"] == [anchor1_ref]
        assert prior_items[0]["anchor_valid"] is True
        modeled_with_prior = client2.compose_modeled_reply(ex2["context"]["items"], exclude_exp_id=exp2_id)
        assert turn1_text in modeled_with_prior and turn2_text not in modeled_with_prior

        # --- Distinct Relation / instance isolation & forged agent_instance claim on POST /mcp ---
        client_b = _SimulatedHTTPMCPClient(routes2, cred_b["secret"])
        _, ctx_b = client_b.tool("context.retrieve", {"focus": "caderno campo", "limit": 5})
        assert ctx_b["scope"] == {"agent_instance": _INSTANCE_B, "relation_id": rel_b}
        assert ctx_b["items"] == []
        _, obs_b = client_b.tool("observability.query", {"limit": 20})
        assert len(obs_b["items"]) == 1
        forged_resp, _ = client2.tool("context.retrieve", {"agent_instance": _INSTANCE_B})
        assert forged_resp["error"]["code"] == -32602

        # --- Correction pending vs reconciled (retained and retracted) over POST /mcp ---
        _, corr1 = client2.tool(
            "correction.apply",
            {
                "idempotency_key": "cross-corr-1",
                "action": "correction",
                "target_kind": "experience",
                "target_id": exp1_id,
                "reason": "revisao entre sessoes",
                "source_refs": [anchor1_ref],
            },
        )
        _, ctx_pending = client2.tool("context.retrieve", {"focus": "caderno campo", "limit": 5})
        assert all(it["item_id"] != exp1_id for it in ctx_pending["items"])
        assert ctx_pending["correction_withheld"]["pending"] >= 1
        assert turn1_text not in client2.compose_modeled_reply(ctx_pending["items"], exclude_exp_id=exp2_id)

        decisions_retain = [
            {"record_kind": imp["record_kind"], "record_id": imp["record_id"],
             "decision": "retained", "material_version": imp["material_version"]}
            for imp in corr1["impacts"]
        ]
        _, rec1 = client2.tool(
            "correction.reconcile",
            {"correction_id": corr1["correction_id"], "reviewer_id": "rev-http", "decisions": decisions_retain},
        )
        assert rec1["status"] == "reconciled"
        _, ctx_retained = client2.tool("context.retrieve", {"focus": "caderno campo", "limit": 5})
        restored = next(it for it in ctx_retained["items"] if it["item_id"] == exp1_id)
        assert restored["anchor_valid"] is True and restored["content"] == turn1_text
        assert ctx_retained["correction_withheld"] == {"pending": 0, "retracted": 0}
        assert turn1_text in client2.compose_modeled_reply(ctx_retained["items"], exclude_exp_id=exp2_id)

        # Retracting Turn 2 removes it permanently while retained Turn 1 stays accessible.
        _, corr2 = client2.tool(
            "correction.apply",
            {
                "idempotency_key": "cross-corr-2",
                "action": "correction",
                "target_kind": "experience",
                "target_id": exp2_id,
                "reason": "retratar turno 2",
                "source_refs": [anchor2_ref],
            },
        )
        decisions_retract = [
            {"record_kind": imp["record_kind"], "record_id": imp["record_id"],
             "decision": "retracted", "material_version": imp["material_version"]}
            for imp in corr2["impacts"]
        ]
        client2.tool(
            "correction.reconcile",
            {"correction_id": corr2["correction_id"], "reviewer_id": "rev-http", "decisions": decisions_retract},
        )
        _, ctx_retracted = client2.tool("context.retrieve", {"focus": "caderno campo", "limit": 5})
        assert ctx_retracted["correction_withheld"]["retracted"] >= 1
        assert all(it["item_id"] != exp2_id for it in ctx_retracted["items"])
        assert any(it["item_id"] == exp1_id and it["content"] == turn1_text for it in ctx_retracted["items"])

        # --- Revoked Relation and revoked credential after persistence on POST /mcp ---
        db2.register_agent_relation(
            agent_instance=_INSTANCE_A, participant_user_id="alice",
            status="revoked", consent_status="revoked",
        )
        _, ctx_rev = client2.tool("context.retrieve", {"focus": "caderno campo", "limit": 5})
        assert ctx_rev["scope"] is None and ctx_rev["items"] == []
        assert ctx_rev["reason"] == "relation_scope_required_for_production"
        assert client2.compose_modeled_reply(ctx_rev["items"]) == "sem_contexto_verificado"
        ex_rev_resp, ex_rev_err = client2.tool(
            "conversation.exchange", {"content": "apos revogacao", "idempotency_key": "cross-after-rev"}
        )
        assert ex_rev_resp["result"]["isError"] is True and ex_rev_err == "invalid_or_refused_request"

        assert revoke_transport_credential(db2, cred_a_id)
        denied_after_revoke = client2.rpc("ping")
        assert denied_after_revoke.status_code == 401
        assert denied_after_revoke == {"error": "Unauthorized"}
    finally:
        db2.conn.close()
