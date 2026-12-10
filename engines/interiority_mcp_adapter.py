"""Explicit, authenticated MCP tool adapter for the local M3 circuit."""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable, Dict, Optional

from core.db.interiority_store import CONTRACT_VERSION
from engines.transport_identity import admit_transport_request


class InteriorityMCPAdapter:
    """MCP JSON-RPC dispatcher. Credential is transport configuration, never input."""

    def __init__(self, db: Any, circuit: Any, credential: Optional[str] = None):
        self.db = db
        self.circuit = circuit
        self._credential = credential if credential is not None else os.environ.get(
            "JUNGAGENT_TRANSPORT_CREDENTIAL", ""
        )
        self.events = []
        self.cycles: Dict[str, Dict[str, Any]] = {}
        self.tools: Dict[str, Callable[..., Any]] = {
            "experience.intake": self._intake,
            "question.propose": self._propose,
            "question.query": self._query,
            "question.revise": self._revise,
            "elaboration.elaborate": self._elaborate,
            "context.retrieve": self._context,
            "correction.apply": self._correction,
            "correction.reconcile": self._reconcile,
            "export.export": self._export,
            "cycle.record_intention": self._record_intention,
            "cycle.record_result": self._record_result,
            "capabilities": self._capabilities,
        }

    @staticmethod
    def capabilities() -> Dict[str, Any]:
        return {
            "tools_invocable": True,
            "explicit_cycle_flow": True,
            "automatic_turn_capture": False,
            "automatic_prompt_injection": False,
            "participant_identity_attestation": False,
            "model_generation": "explicit_injected_generator_only",
        }

    @staticmethod
    def _tool_schema(name: str) -> Dict[str, Any]:
        common = {
            "agent_instance": {"type": "string"},
            "participant_user_id": {"type": "string"},
            "relation_id": {"type": "string"},
        }
        fields = {
            "experience.intake": {"content": {"type": "string"}, "source_refs": {"type": "array"}, "idempotency_key": {"type": "string"}},
            "question.propose": {"topic": {"type": "string"}, "the_gap": {"type": "string"}, "question_kind": {"type": "string"}, "source_kind": {"type": "string"}, "relevance_justification": {"type": "string"}, "source_refs": {"type": "array"}},
            "question.query": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "question.revise": {"gap_id": {"type": "integer"}, "new_state": {"type": "string"}, "reason": {"type": "string"}},
            "elaboration.elaborate": {"idempotency_key": {"type": "string"}, "source_refs": {"type": "array"}, "experience_id": {"type": "integer"}, "gap_id": {"type": "integer"}, "subject": {"type": "string"}},
            "context.retrieve": {"focus": {"type": "string"}, "limit": {"type": "integer"}},
            "correction.apply": {"idempotency_key": {"type": "string"}, "action": {"type": "string"}, "target_kind": {"type": "string"}, "target_id": {"type": "integer"}, "reason": {"type": "string"}, "source_refs": {"type": "array"}},
            "correction.reconcile": {"correction_id": {"type": "string"}, "decisions": {"type": "array"}},
            "export.export": {},
            "cycle.record_intention": {"cycle_ref": {"type": "string"}},
            "cycle.record_result": {"cycle_ref": {"type": "string"}, "status": {"type": "string", "enum": ["ok", "failed", "refused"]}},
            "capabilities": {},
        }
        properties = {**common, **fields.get(name, {})}
        return {"type": "object", "properties": properties, "additionalProperties": False}

    def _record(self, operation: str, started: float, status: str,
                code: Optional[str] = None, usage: Optional[Dict[str, Any]] = None):
        event = {
            "operation": operation,
            "contract_version": CONTRACT_VERSION,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "status": status,
            "error_code": code,
            "tokens": None,
            "cost": None,
        }
        if usage:
            for key in ("input_tokens", "output_tokens", "total_tokens", "cost"):
                if key in usage and isinstance(usage[key], (int, float)):
                    event["tokens" if key.endswith("tokens") else "cost"] = usage[key]
        self.events.append(event)

    @staticmethod
    def _claims(args: Dict[str, Any]) -> Dict[str, Any]:
        return {key: args[key] for key in (
            "agent_instance", "participant_user_id", "relation_id"
        ) if key in args}

    def call(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = arguments or {}
        started = time.monotonic()
        if not isinstance(args, dict):
            self._record(name, started, "refused", "invalid_arguments")
            raise ValueError("invalid_arguments")
        try:
            if name not in self.tools:
                raise ValueError("unknown_operation")
            identity = admit_transport_request(
                self.db, credential=self._credential, **{
                    "claimed_instance": args.get("agent_instance"),
                    "claimed_participant": args.get("participant_user_id"),
                    "claimed_relation_id": args.get("relation_id"),
                }
            )
            claims = identity.claims()
            safe_args = {k: v for k, v in args.items() if k not in claims}
            if name in {"cycle.record_intention", "cycle.record_result", "capabilities"}:
                result = self.tools[name](**safe_args)
            else:
                result = self.tools[name](**claims, **safe_args)
            if isinstance(result, dict) and result.get("status") in {"failed", "partial"}:
                self._record(name, started, "failed", "generation_incomplete")
            else:
                self._record(name, started, "ok")
            return result
        except (TypeError, ValueError) as exc:
            code = str(exc) if str(exc) in {
                "transport_identity_required", "transport_identity_unproven",
                "agent_instance_authentication_mismatch",
                "relation_scope_required_for_production", "unknown_operation",
                "invalid_arguments", "relation_not_eligible",
                "source_refs_required", "voice_generator_required",
            } else "invalid_or_refused_request"
            self._record(name, started, "refused", code)
            raise ValueError(code) from None
        except Exception:
            self._record(name, started, "failed", "operation_failed")
            raise

    def _intake(self, **a): return self.circuit.intake_experience(**a)
    def _propose(self, **a): return self.circuit.propose_question(**a)
    def _query(self, **a): return self.circuit.query_questions(**a)
    def _revise(self, **a): return self.circuit.revise_question(**a)
    def _elaborate(self, **a): return self.circuit.elaborate(**a)
    def _context(self, **a): return self.circuit.retrieve_context(**a)
    def _correction(self, **a): return self.circuit.apply_correction(**a)
    def _reconcile(self, **a): return self.circuit.reconcile_correction(**a)
    def _export(self, **a): return self.circuit.export_circuit(**a)

    def _record_intention(self, cycle_ref: str, **_):
        if not cycle_ref or len(cycle_ref) > 128:
            raise ValueError("invalid_arguments")
        return self.cycles.setdefault(cycle_ref, {"cycle_ref": cycle_ref,
            "intention": "recorded", "result": None})

    def _record_result(self, cycle_ref: str, status: str, **_):
        if not cycle_ref or len(cycle_ref) > 128 or status not in {"ok", "failed", "refused"}:
            raise ValueError("invalid_arguments")
        row = self.cycles.setdefault(cycle_ref, {"cycle_ref": cycle_ref,
            "intention": None, "result": None})
        row["result"] = status
        return dict(row)

    def _capabilities(self, **_): return self.capabilities()

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Handle one MCP JSON-RPC message; notifications have no response."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": -32600, "message": "Invalid Request"}}
        method, msg_id = message.get("method"), message.get("id")
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "jungagent-interiority", "version": CONTRACT_VERSION}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": "Explicit authenticated JungAgent operation",
                "inputSchema": self._tool_schema(n)} for n in self.tools]}
        elif method == "tools/call":
            params = message.get("params") or {}
            try:
                value = self.call(params.get("name", ""), params.get("arguments", {}))
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False,
                            default=str)}], "isError": False}
            except ValueError as exc:
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            except Exception:
                result = {"content": [{"type": "text", "text": "operation_failed"}],
                          "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": msg_id,
                    "error": {"code": -32601, "message": "Method not found"}}
        if msg_id is None:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def serve_stdio(adapter: InteriorityMCPAdapter, reader=None, writer=None) -> None:
    """Serve newline-framed JSON-RPC over stdio; diagnostics never go to stdout."""
    import sys
    source, sink = reader or sys.stdin, writer or sys.stdout
    for line in source:
        try:
            response = adapter.handle(json.loads(line))
            if response is not None:
                sink.write(json.dumps(response, ensure_ascii=False) + "\n")
                sink.flush()
        except (json.JSONDecodeError, TypeError):
            sink.write(json.dumps({"jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "Parse error"}}) + "\n")
            sink.flush()
