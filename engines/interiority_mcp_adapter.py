"""Explicit, authenticated MCP tool adapter for the local M3 circuit."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from core.db.interiority_store import (
    CONTRACT_VERSION,
    MAX_CONTEXT_CONTENT_CHARS,
    MAX_CONTEXT_ITEMS,
    MAX_EXPERIENCE_CONTENT_CHARS,
    MAX_HOST_ANCHOR_OPERATION_CHARS,
    MAX_HOST_ANCHOR_VERSION_CHARS,
    MAX_IDEMPOTENCY_KEY_CHARS,
    MAX_SOURCE_REFS,
)
from core.db.dream_gate import dream_reading_enabled
from core.db.schema_ready import storage_prepared
from core.db.db_lock import db_lock, db_write
from core.db.source_kinds import KNOWLEDGE_GAP_SOURCE_KINDS
from engines.adapters.openbot_will_adapter import MAX_POLL_LIMIT, MIN_POLL_LIMIT
from engines.cycle_retrieve import DEFAULT_CYCLES as CYCLE_RETRIEVE_DEFAULT
from engines.cycle_retrieve import MAX_CYCLES as CYCLE_RETRIEVE_MAX
from engines.cycle_status import PHASES as CYCLE_PHASES
from engines.will_state_read import DEFAULT_CYCLES as WILL_STATE_DEFAULT
from engines.will_state_read import MAX_CYCLES as WILL_STATE_MAX
from engines.identity_read import DEFAULT_LIMIT as IDENTITY_DEFAULT
from engines.identity_read import MAX_LIMIT as IDENTITY_MAX
from engines.dream_read import DEFAULT_LIMIT as DREAM_DEFAULT
from engines.dream_read import MAX_LIMIT as DREAM_MAX
from engines.rumination_read import DEFAULT_LIMIT as RUMINATION_DEFAULT
from engines.rumination_read import KINDS as RUMINATION_KINDS
from engines.rumination_read import MAX_LIMIT as RUMINATION_MAX
from engines.interiority_influence import MAX_SIGNALS as REFLECTIVE_MAX_SIGNALS
from engines.interiority_mcp_errors import (
    CALL_ERROR_ALLOWLIST,
    TOOL_DESCRIPTIONS,
    build_mcp_error,
)
from engines.transport_identity import admit_transport_request

COMPOSE_TIMEOUT_SECONDS = 28.0
# Authorized calls to these tools never write; refusals stay audited by the
# transport (not by the adapter's own event table).
READ_ONLY_TOOLS = frozenset({"cycle.status", "cycle.retrieve", "will.state",
                             "identity.read", "rumination.query", "dream.query"})
# Reads that walk a long history and take the database lock page by page themselves.
PAGED_READ_TOOLS = frozenset({"cycle.retrieve", "identity.read", "rumination.query",
                              "dream.query"})
logger = logging.getLogger(__name__)


def _is_read_only(name: Any) -> bool:
    return isinstance(name, str) and name in READ_ONLY_TOOLS


def ensure_mcp_schema(db: Any) -> None:
    """Create adapter-owned tables on a compatible SQLite manager."""
    if storage_prepared(db):
        return
    with db_lock(db), db.conn:
        conn = db.conn
        conn.execute("""CREATE TABLE IF NOT EXISTS interiority_mcp_cycles (
            agent_instance TEXT NOT NULL, relation_id TEXT NOT NULL,
            cycle_ref TEXT NOT NULL, intention TEXT, result TEXT,
            execution_confirmed TEXT NOT NULL DEFAULT 'unknown',
            need_met TEXT NOT NULL DEFAULT 'unknown',
            learning_incorporated TEXT NOT NULL DEFAULT 'unknown',
            PRIMARY KEY(agent_instance, relation_id, cycle_ref))""")
        cycle_columns = {row[1] for row in conn.execute(
            "PRAGMA table_info(interiority_mcp_cycles)")}
        for column in ("execution_confirmed", "need_met", "learning_incorporated"):
            if column not in cycle_columns:
                conn.execute(f"ALTER TABLE interiority_mcp_cycles ADD COLUMN {column} "
                             "TEXT NOT NULL DEFAULT 'unknown'")
        conn.execute("""CREATE TABLE IF NOT EXISTS interiority_mcp_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, agent_instance TEXT NOT NULL,
            relation_id TEXT NOT NULL, operation TEXT NOT NULL,
            contract_version TEXT NOT NULL, duration_ms REAL NOT NULL,
            status TEXT NOT NULL, error_code TEXT, tokens INTEGER, cost REAL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS interiority_mcp_compositions (
            agent_instance TEXT NOT NULL, relation_id TEXT NOT NULL,
            participant_user_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
            request_hash TEXT NOT NULL, status TEXT NOT NULL, package_json TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(agent_instance, relation_id, participant_user_id, idempotency_key))""")


def _reflect_identity_beliefs(
    db: Any,
    beliefs: Any,
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: str,
) -> list[Dict[str, Any]]:
    """Filter nuclear beliefs using the adapter's exact live-evidence gates."""
    from core.db.knowledge_question_anchors import verify_anchor_support
    from engines.interiority_context import _current_anchor_support

    reflected = []
    for belief in beliefs:
        try:
            ids = json.loads(belief.get("supporting_ids") or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(ids, list) or not ids:
            continue
        refs = [
            f"conversation#{int(value)}"
            for value in ids
            if str(value).isdigit() and int(value) > 0
        ]
        if len(refs) != len(ids):
            continue
        support = verify_anchor_support(
            db,
            refs,
            agent_instance=agent_instance,
            relation_id=relation_id,
            participant_user_id=participant_user_id,
        )
        if (
            len(support.get("refs") or {}) != len(refs)
            or any(
                verdict != "verified"
                for verdict in support.get("refs", {}).values()
            )
        ):
            continue
        # Reuse the contextual reader's current-source checks, including
        # polarity reversals after an edit or a revoked/corrected source.
        checked = _current_anchor_support(
            db,
            refs,
            scope={"instance": agent_instance, "relation": relation_id},
            participant_user_id=participant_user_id,
            content=belief.get("content"),
        )
        if not checked.get("supported") or any(
            verdict != "verified" for verdict in (checked.get("refs") or {}).values()
        ):
            continue
        reflected.append({
            "content": belief.get("content"),
            "certainty": belief.get("certainty"),
            "source_refs": refs,
        })
    return reflected


class InteriorityMCPAdapter:
    """MCP JSON-RPC dispatcher. Credential is transport configuration, never input."""

    def __init__(self, db: Any, circuit: Any, credential: Optional[str] = None,
                 conversation_engine: Any = None):
        self.db = db
        self.circuit = circuit
        self.conversation_engine = conversation_engine
        self._credential = credential if credential is not None else os.environ.get(
            "JUNGAGENT_TRANSPORT_CREDENTIAL", ""
        )
        self.events = []
        self.cycles: Dict[tuple[str, str, str], Dict[str, Any]] = {}
        # Availability tables are part of the database's core schema setup.
        # Re-running this legacy initializer here commits the shared SQLite
        # connection and can accidentally confirm another request's writes.
        ensure_mcp_schema(self.db)
        self._load_cycles()
        self._load_events()
        self._active_scope = None
        self.tools: Dict[str, Callable[..., Any]] = {
            "conversation.exchange": self._exchange,
            "conversation.compose": self._compose,
            "experience.intake": self._intake,
            "provenance.register_host_anchor": self._register_host_anchor,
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
            "cycle.status": self._cycle_status,
            "cycle.retrieve": self._cycle_retrieve,
            "will.state": self._will_state,
            "identity.read": self._identity_read,
            "rumination.query": self._rumination_query,
            "dream.query": self._dream_query,
            "observability.query": self._observability_query,
            "will.outbox.poll": self._will_outbox_poll,
            "will.outbox.ack": self._will_outbox_ack,
            "capabilities": self._capabilities,
        }

    @staticmethod
    def capabilities() -> Dict[str, Any]:
        return {
            "tools_invocable": True,
            "explicit_cycle_flow": True,
            "cycle_status_read_only": True,
            "cycle_retrieve_read_only": True,
            "will_state_read_only": True,
            "identity_read_read_only": True,
            "rumination_query_read_only": True,
            "dream_query_read_only": True,
            "dream_reading_opt_in_per_instance": True,
            "reflective_context_in_retrieval": True,
            "explicit_turn_capture": True,
            "automatic_turn_capture": False,
            "automatic_prompt_injection": False,
            "participant_identity_attestation": False,
            "model_generation": "explicit_injected_generator_only",
            "limits": {
                "experience_content_max_chars": MAX_EXPERIENCE_CONTENT_CHARS,
                "source_refs_max": MAX_SOURCE_REFS,
                "host_anchor_operation_max_chars": MAX_HOST_ANCHOR_OPERATION_CHARS,
                "host_anchor_version_max_chars": MAX_HOST_ANCHOR_VERSION_CHARS,
                "idempotency_key_max_chars": MAX_IDEMPOTENCY_KEY_CHARS,
                "idempotency_key_format": "non_empty_trimmed_string",
                "will_outbox_poll_min_limit": MIN_POLL_LIMIT,
                "will_outbox_poll_max_limit": MAX_POLL_LIMIT,
                "context_item_content_max_chars": MAX_CONTEXT_CONTENT_CHARS,
                "context_max_items": MAX_CONTEXT_ITEMS,
                "cycle_retrieve_default_cycles": CYCLE_RETRIEVE_DEFAULT,
                "cycle_retrieve_max_cycles": CYCLE_RETRIEVE_MAX,
                "will_state_default_cycles": WILL_STATE_DEFAULT,
                "will_state_max_cycles": WILL_STATE_MAX,
                "identity_read_default_limit": IDENTITY_DEFAULT,
                "identity_read_max_limit": IDENTITY_MAX,
                "rumination_query_default_limit": RUMINATION_DEFAULT,
                "rumination_query_max_limit": RUMINATION_MAX,
                "dream_query_default_limit": DREAM_DEFAULT,
                "dream_query_max_limit": DREAM_MAX,
                "reflective_context_max_signals": REFLECTIVE_MAX_SIGNALS,
            },
        }

    @staticmethod
    def _tool_schema(name: str) -> Dict[str, Any]:
        common = {
            "agent_instance": {"type": "string", "description": "Optional; must match the authenticated Bearer credential."},
            "participant_user_id": {"type": "string", "description": "Optional; must match the authenticated Bearer credential."},
            "relation_id": {"type": "string", "description": "Optional; must match the authenticated Bearer credential."},
        }
        string_array = {"type": "array", "items": {"type": "string"}}
        trimmed_key_schema = {
            "type": "string",
            "minLength": 1,
            "description": (
                f"Effective limit after trimming is {MAX_IDEMPOTENCY_KEY_CHARS} characters."
            ),
        }
        normalized_refs_schema = {
            **string_array,
            "minItems": 1,
            "description": (
                f"Effective limit after normalization and deduplication is {MAX_SOURCE_REFS} refs."
            ),
        }
        fields = {
            "conversation.exchange": {
                "content": {"type": "string", "minLength": 1, "maxLength": MAX_EXPERIENCE_CONTENT_CHARS},
                "idempotency_key": dict(trimmed_key_schema),
                "focus": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_CONTEXT_ITEMS},
            },
            "conversation.compose": {
                "user_input": {"type": "string", "minLength": 1, "maxLength": MAX_EXPERIENCE_CONTENT_CHARS},
                "chat_history": {"type": "array", "items": {"type": "object"}},
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": MAX_IDEMPOTENCY_KEY_CHARS},
            },
            "experience.intake": {
                "content": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        f"Effective limit after trimming is {MAX_EXPERIENCE_CONTENT_CHARS} characters."
                    ),
                },
                "source_refs": dict(normalized_refs_schema),
                "idempotency_key": dict(trimmed_key_schema),
            },
            "provenance.register_host_anchor": {
                "host_operation": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        f"Effective limit after trimming is {MAX_HOST_ANCHOR_OPERATION_CHARS} characters."
                    ),
                },
                "operation_version": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        f"Effective limit after trimming is {MAX_HOST_ANCHOR_VERSION_CHARS} characters."
                    ),
                },
            },
            "question.propose": {
                "topic": {"type": "string"},
                "the_gap": {"type": "string"},
                "question_kind": {"type": "string"},
                "source_kind": {
                    "type": "string",
                    "enum": sorted(KNOWLEDGE_GAP_SOURCE_KINDS),
                    "description": "Knowledge-gap origin. Must be one of the declared values; invalid values are refused before writing.",
                },
                "relevance_justification": {"type": "string"},
                "source_refs": {
                    **string_array,
                    "minItems": 1,
                    "description": "Registered '<prefix>#<id>' refs; no 20-ref cap is enforced on question.propose.",
                },
            },
            "question.query": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "question.revise": {"gap_id": {"type": "integer"}, "new_state": {"type": "string"}, "reason": {"type": "string"}},
            "elaboration.elaborate": {"idempotency_key": dict(trimmed_key_schema), "source_refs": dict(normalized_refs_schema), "experience_id": {"type": "integer"}, "gap_id": {"type": "integer"}, "subject": {"type": "string"}},
            "context.retrieve": {
                "focus": {"type": "string"},
                "limit": {
                    "type": "integer",
                    "description": f"Effective limit is clamped to 1..{MAX_CONTEXT_ITEMS} (e.g., 0 becomes 1 and 21 becomes {MAX_CONTEXT_ITEMS}).",
                },
            },
            "correction.apply": {"idempotency_key": dict(trimmed_key_schema), "action": {"type": "string"}, "target_kind": {"type": "string"}, "target_id": {"type": "integer"}, "reason": {"type": "string"}, "source_refs": dict(normalized_refs_schema)},
            "correction.reconcile": {"correction_id": {"type": "integer"}, "decisions": {"type": "array", "items": {"type": "object", "properties": {"record_kind": {"type": "string"}, "record_id": {"type": "integer"}, "decision": {"type": "string"}, "material_version": {"type": "integer"}}, "additionalProperties": True}}, "reviewer_id": {"type": "string"}},
            "export.export": {},
            "cycle.record_intention": {"cycle_ref": dict(trimmed_key_schema)},
            "cycle.record_result": {"cycle_ref": dict(trimmed_key_schema), "status": {"type": "string", "enum": ["ok", "failed", "refused"]}},
            "cycle.status": {},
            "cycle.retrieve": {
                "phase": {"type": "string", "enum": list(CYCLE_PHASES)},
                "cycle_id": {"type": "string", "minLength": 1, "maxLength": 128,
                             "description": "Start from this visible cycle and read it and older ones."},
                "limit": {"type": "integer", "minimum": 1, "maximum": CYCLE_RETRIEVE_MAX,
                          "description": f"Cycles to return; default {CYCLE_RETRIEVE_DEFAULT}."},
            },
            "will.state": {
                "limit": {"type": "integer", "minimum": 1, "maximum": WILL_STATE_MAX,
                          "description": f"Cycles to return; default {WILL_STATE_DEFAULT}."},
            },
            "identity.read": {
                "limit": {"type": "integer", "minimum": 1, "maximum": IDENTITY_MAX,
                          "description": f"Items per section; default {IDENTITY_DEFAULT}."},
            },
            "rumination.query": {
                "kinds": {"type": "array", "minItems": 1, "maxItems": len(RUMINATION_KINDS),
                          "uniqueItems": True,
                          "items": {"type": "string", "enum": list(RUMINATION_KINDS)},
                          "description": "Kinds to read; default all three."},
                "limit": {"type": "integer", "minimum": 1, "maximum": RUMINATION_MAX,
                          "description": f"Items per kind and page; default {RUMINATION_DEFAULT}."},
                "cursor": {"type": "string", "minLength": 1, "maxLength": 200,
                           "description": "Opaque next_cursor of the previous page with the same kinds."},
            },
            "dream.query": {
                "limit": {"type": "integer", "minimum": 1, "maximum": DREAM_MAX,
                          "description": f"Dreams per page; default {DREAM_DEFAULT}."},
                "cursor": {"type": "string", "minLength": 1, "maxLength": 200,
                           "description": "Opaque next_cursor of the previous page."},
            },
            "capabilities": {},
            "observability.query": {"limit": {"type": "integer"}},
            "will.outbox.poll": {"limit": {"type": "integer", "minimum": MIN_POLL_LIMIT, "maximum": MAX_POLL_LIMIT}},
            "will.outbox.ack": {
                "outbox_id": {"type": "integer", "minimum": 1},
                "outcome": {"type": "string", "enum": ["delivered", "failed"]},
                "message_ids": {"type": "array", "items": {"type": ["string", "integer"]}},
                "recipient_id": {"type": "string"},
                "reason": {"type": "string"},
            },
        }
        required_fields = {
            "conversation.exchange": ["content", "idempotency_key"],
            "conversation.compose": ["user_input", "idempotency_key"],
            "experience.intake": ["content", "source_refs", "idempotency_key"],
            "provenance.register_host_anchor": ["host_operation", "operation_version"],
            "question.propose": [
                "topic", "the_gap", "question_kind", "source_kind",
                "relevance_justification", "source_refs",
            ],
            "question.revise": ["gap_id", "new_state"],
            "elaboration.elaborate": ["idempotency_key", "source_refs"],
            "correction.apply": [
                "idempotency_key", "action", "target_kind",
                "target_id", "reason", "source_refs",
            ],
            "correction.reconcile": ["correction_id", "decisions"],
            "cycle.record_intention": ["cycle_ref"],
            "cycle.record_result": ["cycle_ref", "status"],
            "will.outbox.ack": ["outbox_id", "outcome"],
        }
        properties = {**({} if name == "conversation.compose" else common), **fields.get(name, {})}
        schema: Dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        }
        if name in required_fields:
            schema["required"] = required_fields[name]
        return schema

    def _load_cycles(self):
        with db_lock(self.db):
            rows = self.db.conn.execute("SELECT * FROM interiority_mcp_cycles").fetchall()
        for row in rows:
            key = (row["agent_instance"], row["relation_id"], row["cycle_ref"])
            self.cycles[key] = {"cycle_ref": row["cycle_ref"], "intention": row["intention"], "result": row["result"]}

    def _load_events(self):
        with db_lock(self.db):
            rows = self.db.conn.execute("""SELECT operation, contract_version, duration_ms,
                status, error_code, tokens, cost FROM interiority_mcp_events ORDER BY id""").fetchall()
        self.events.extend(dict(row) for row in rows)

    def _record(self, operation: str, started: float, status: str,
                code: Optional[str] = None, tokens=None, cost=None):
        scope = self._active_scope
        event = {
            "operation": operation,
            "contract_version": CONTRACT_VERSION,
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "status": status,
            "error_code": code,
            "tokens": tokens if type(tokens) is int and tokens >= 0 else None,
            "cost": cost if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0 else None,
        }
        if scope:
            with db_write(self.db):
                self.db.conn.execute("""INSERT INTO interiority_mcp_events
                    (agent_instance, relation_id, operation, contract_version,
                     duration_ms, status, error_code, tokens, cost)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (scope[0], scope[1], event["operation"], event["contract_version"],
                     event["duration_ms"], status, code, event["tokens"], event["cost"]))
        self.events.append(event)

    def call(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = {} if arguments is None else arguments
        started = time.monotonic()
        self._active_scope = None
        if name == "elaboration.elaborate":
            generator = getattr(self.circuit, "voice_generator", None)
            reset_metrics = getattr(generator, "reset_metrics", None)
            if callable(reset_metrics):
                reset_metrics()
        if not isinstance(args, dict) or not isinstance(name, str):
            if not _is_read_only(name):
                self._record(name, started, "refused", "invalid_arguments")
            raise ValueError("invalid_arguments")
        try:
            if name not in self.tools:
                raise ValueError("unknown_operation")
            allowed = set(self._tool_schema(name)["properties"])
            if set(args) - allowed:
                raise ValueError("invalid_arguments")
            if _is_read_only(name):
                if name in PAGED_READ_TOOLS:
                    # A history scan takes the database lock one short page at a
                    # time (never across the whole walk). Admission is checked
                    # before it and again by the tool itself in its final
                    # guarded section (``confirm``), together with the proof
                    # that every returned result is still current: nothing is
                    # served after a concurrent revocation or correction.
                    identity = self._admit_read_only(args)
                    safe_args = {k: v for k, v in args.items()
                                 if k not in ("agent_instance", "participant_user_id", "relation_id")}
                    return self.tools[name](**identity.claims(), **safe_args,
                                            confirm=lambda: self._admit_read_only(args))
                # Keep credential, consent, corrections and source checks in
                # one guarded read to avoid serving after concurrent revocation.
                with db_lock(self.db):
                    identity = self._admit_read_only(args)
                    safe_args = {k: v for k, v in args.items()
                                 if k not in ("agent_instance", "participant_user_id", "relation_id")}
                    return self.tools[name](**identity.claims(), **safe_args)
            identity = admit_transport_request(
                self.db, credential=self._credential, **{
                    "claimed_instance": args.get("agent_instance"),
                    "claimed_participant": args.get("participant_user_id"),
                    "claimed_relation_id": args.get("relation_id"),
                }
            )
            claims = identity.claims()
            self._active_scope = (claims["agent_instance"], claims["relation_id"])
            safe_args = {k: v for k, v in args.items() if k not in claims}
            if name in {"cycle.record_intention", "cycle.record_result"}:
                result = self.tools[name](**claims, **safe_args)
            elif name == "capabilities":
                result = self.tools[name](**safe_args)
            else:
                result = self.tools[name](**claims, **safe_args)
            refusal = self._refusal_code(result)
            if refusal:
                self._record(name, started, "refused", refusal)
                return result
            if isinstance(result, dict) and result.get("status") in {"failed", "partial"}:
                metrics = self._generation_metrics(name, result)
                self._record(name, started, "failed", "generation_incomplete", metrics.get("tokens"), metrics.get("cost"))
            else:
                metrics = self._generation_metrics(name, result)
                self._record(name, started, "ok", tokens=metrics.get("tokens"), cost=metrics.get("cost"))
            return result
        except (TypeError, ValueError) as exc:
            code = str(exc) if str(exc) in CALL_ERROR_ALLOWLIST else "invalid_or_refused_request"
            if not _is_read_only(name):
                self._record(name, started, "refused", code)
            raise ValueError(code) from None
        except Exception:
            if not _is_read_only(name):
                self._record(name, started, "failed", "operation_failed")
            raise

    def _generation_metrics(self, name: str, result: Any) -> Dict[str, Any]:
        if (name != "elaboration.elaborate" or not isinstance(result, dict)
                or (result.get("reused") and not result.get("retried"))):
            return {}
        metrics = getattr(getattr(self.circuit, "voice_generator", None), "last_metrics", None)
        return metrics if isinstance(metrics, dict) else {}

    def _admit_read_only(self, args: Dict[str, Any]):
        """Admit one read-only call under the database lock (credential, consent, instance)."""
        with db_lock(self.db):
            identity = admit_transport_request(
                self.db, credential=self._credential, read_only=True,
                claimed_instance=args.get("agent_instance"),
                claimed_participant=args.get("participant_user_id"),
                claimed_relation_id=args.get("relation_id"),
            )
            bound_instance = getattr(self.circuit, "_instance", None)
            if not bound_instance or identity.agent_instance != bound_instance:
                from engines.transport_identity import _record_denied
                _record_denied(
                    self.db, "agent_instance_authentication_mismatch",
                    credential_id=identity.credential_id,
                    claimed_instance=bool(args.get("agent_instance")),
                    claimed_participant=bool(args.get("participant_user_id")),
                    claimed_relation_id=bool(args.get("relation_id")),
                )
                raise ValueError("agent_instance_authentication_mismatch")
            return identity

    def _cycle_status(self, *, agent_instance: str, relation_id: str,
                      participant_user_id: str) -> Dict[str, Any]:
        from engines.cycle_status import cycle_status
        return cycle_status(self.db, agent_instance=agent_instance,
                            relation_id=relation_id,
                            participant_user_id=participant_user_id)

    def _cycle_retrieve(self, *, agent_instance: str, relation_id: str,
                        participant_user_id: str, phase: Optional[str] = None,
                        cycle_id: Optional[str] = None, limit: Optional[int] = None,
                        confirm: Any = None) -> Dict[str, Any]:
        from engines.cycle_retrieve import cycle_retrieve
        return cycle_retrieve(self.db, agent_instance=agent_instance,
                              relation_id=relation_id,
                              participant_user_id=participant_user_id,
                              phase=phase, cycle_id=cycle_id, limit=limit, confirm=confirm)

    def _will_state(self, *, agent_instance: str, relation_id: str,
                    participant_user_id: str, limit: Optional[int] = None) -> Dict[str, Any]:
        from engines.will_state_read import will_state
        return will_state(self.db, agent_instance=agent_instance,
                          relation_id=relation_id,
                          participant_user_id=participant_user_id, limit=limit)

    def _identity_read(self, *, agent_instance: str, relation_id: str,
                       participant_user_id: str, limit: Optional[int] = None,
                       confirm: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from engines.identity_read import identity_read
        return identity_read(self.db, agent_instance=agent_instance,
                             relation_id=relation_id,
                             participant_user_id=participant_user_id, limit=limit,
                             confirm=confirm)

    def _rumination_query(self, *, agent_instance: str, relation_id: str,
                          participant_user_id: str, kinds: Optional[list] = None,
                          limit: Optional[int] = None,
                          cursor: Optional[str] = None,
                          confirm: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from engines.rumination_read import rumination_query
        return rumination_query(self.db, agent_instance=agent_instance,
                                relation_id=relation_id,
                                participant_user_id=participant_user_id,
                                kinds=kinds, limit=limit, cursor=cursor,
                                confirm=confirm)

    def _dream_query(self, *, agent_instance: str, relation_id: str,
                     participant_user_id: str, limit: Optional[int] = None,
                     cursor: Optional[str] = None,
                     confirm: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from engines.dream_read import dream_query
        return dream_query(self.db, agent_instance=agent_instance,
                           relation_id=relation_id,
                           participant_user_id=participant_user_id,
                           limit=limit, cursor=cursor, confirm=confirm)

    @staticmethod
    def _refusal_code(result: Any) -> Optional[str]:
        """Return only a stable refusal marker, never envelope content."""
        if not isinstance(result, dict):
            return None
        if result.get("lifecycle_state") == "refused":
            return "experience_refused"
        if result.get("accepted") is False:
            return "question_refused"
        if result.get("scope") is None and result.get("reason"):
            reason = result["reason"]
            return reason if reason == "relation_scope_required_for_production" else "scope_refused"
        return None

    def _exchange(
        self, *, content: str, idempotency_key: str, focus: str = "",
        limit: int = 5, agent_instance: str, participant_user_id: str,
        relation_id: str, **_,
    ) -> Dict[str, Any]:
        """Capture one authorized host turn and return its current context."""
        if not isinstance(idempotency_key, str):
            raise ValueError("invalid_arguments")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("experience_content_required")
        if len(content) > MAX_EXPERIENCE_CONTENT_CHARS:
            raise ValueError("experience_content_too_long")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CONTEXT_ITEMS:
            raise ValueError("invalid_arguments")
        if not isinstance(focus, str):
            raise ValueError("invalid_arguments")
        key = idempotency_key.strip()
        if not key or len(key) > MAX_IDEMPOTENCY_KEY_CHARS:
            code = "idempotency_key_required" if not key else "idempotency_key_too_long"
            raise ValueError(code)
        turn_ref = hashlib.blake2s(key.encode("utf-8"), digest_size=20).hexdigest()
        cycle_ref = f"mcp:{turn_ref}"
        with db_lock(self.db):
            prior_cycle = self.db.conn.execute(
                """SELECT intention FROM interiority_mcp_cycles
                   WHERE agent_instance=? AND relation_id=? AND cycle_ref=?""",
                (agent_instance, relation_id, cycle_ref),
            ).fetchone()
        preferred_will = None
        if prior_cycle:
            try:
                prior_intention = json.loads(prior_cycle["intention"] or "")
            except (TypeError, ValueError):
                prior_intention = None
            if (isinstance(prior_intention, dict)
                    and prior_intention.get("state") == "proposed"
                    and prior_intention.get("will") in {"saber", "relacionar", "expressar"}):
                preferred_will = prior_intention["will"]
        # Keep the anchor and its experience atomic: a rejected or failed turn
        # must not leave provenance without the corresponding admitted record.
        with db_write(self.db):
            anchor = self.circuit.register_mcp_host_anchor(
                participant_user_id=participant_user_id,
                host_operation="conversation.turn",
                operation_version=turn_ref,
                relation_id=relation_id,
                agent_instance=agent_instance,
            )
            experience = self.circuit.intake_experience(
                participant_user_id=participant_user_id,
                content=content,
                source_refs=[anchor["source_ref"]],
                idempotency_key=f"conversation.exchange:{turn_ref}",
                relation_id=relation_id,
                agent_instance=agent_instance,
            )
        context = self.circuit.retrieve_context(
            participant_user_id=participant_user_id,
            focus=focus,
            limit=limit,
            relation_id=relation_id,
            agent_instance=agent_instance,
        )
        posture = self._current_posture(
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
        instance = self.db.get_agent_instance(agent_instance)
        proactivity_enabled = (
            bool(instance["proactivity_enabled"])
            if instance is not None and "proactivity_enabled" in instance
            else False
        )
        will_signal = self._current_will_signal(
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
            enabled=proactivity_enabled,
            preferred_will=preferred_will,
        )
        identity_reflection = self._current_identity_reflection(
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
        if will_signal.get("status") == "proposed":
            # Shadow-only intention record. It has a deterministic host-turn
            # reference and evidence; the adapter never dispatches an action.
            success_criteria = {
                "saber": "host verifies whether the surfaced question was relevant",
                "relacionar": "host verifies whether the prior Relation topic was resumed",
                "expressar": "host verifies whether the offered expression was accepted",
            }
            intention = json.dumps({
                "state": "proposed", "will": will_signal["will_name"],
                "goal": will_signal["proposal"],
                "evidence_refs": [anchor["source_ref"]],
                "success_criterion": success_criteria[will_signal["will_name"]],
                "decision_version": CONTRACT_VERSION,
            }, sort_keys=True)
            with db_write(self.db):
                self.db.conn.execute("""INSERT OR IGNORE INTO interiority_mcp_cycles
                    (agent_instance, relation_id, cycle_ref, intention, result)
                    VALUES (?, ?, ?, ?, NULL)""",
                    (agent_instance, relation_id, cycle_ref, intention))
                stored = self.db.conn.execute(
                    """SELECT intention FROM interiority_mcp_cycles
                       WHERE agent_instance=? AND relation_id=? AND cycle_ref=?""",
                    (agent_instance, relation_id, cycle_ref),
                ).fetchone()
            # The deterministic exchange reference can already belong to a
            # regular host cycle. Never return a simulation proposal unless
            # that exact shadow intention is the row SQLite actually kept.
            if stored is None or stored["intention"] != intention:
                will_signal = {
                    "status": "deferred",
                    "reason": "will_intention_reference_conflict",
                    "proposal": None,
                }
        return {
            "contract_version": CONTRACT_VERSION,
            "operation": "conversation.exchange",
            "experience": experience,
            "context": context,
            "posture": posture,
            "proactivity_enabled": proactivity_enabled if instance is not None else None,
            "will_signal": will_signal,
            "identity_reflection": identity_reflection,
        }

    def _compose(self, *, user_input: str, idempotency_key: str, chat_history=None,
                 agent_instance: str, participant_user_id: str, relation_id: str,
                 **_) -> Dict[str, Any]:
        """Idempotent composition plus a fresh, never stored reflective block.

        The stored package is the one produced at first call; the verified
        identity/rumination signals are recomputed on every call (first and
        replay), so a later correction, retraction or erasure applies at once.
        Eligibility is checked before any effect and retention over the whole
        package on every call (``engines/interiority_compose_retention.py``).
        """
        from engines.interiority_compose_retention import apply_retention, require_serveable
        from engines.interiority_influence import reflective_context
        with db_lock(self.db):
            # Eligibility BEFORE any effect: no provider call, no row written.
            require_serveable(self.db, relation_id)
        package = self._compose_stored(
            user_input=user_input, idempotency_key=idempotency_key, chat_history=chat_history,
            agent_instance=agent_instance, participant_user_id=participant_user_id,
            relation_id=relation_id)
        with db_lock(self.db):
            package = apply_retention(self.db, package, instance=agent_instance,
                                      relation=relation_id,
                                      participant=participant_user_id)
            reflective = reflective_context(
                self.db, instance=agent_instance, relation=relation_id,
                participant=participant_user_id)
        return {**package, "reflective_context": reflective}

    def _compose_stored(self, *, user_input: str, idempotency_key: str,
                        chat_history=None, agent_instance: str,
                        participant_user_id: str, relation_id: str, **_) -> Dict[str, Any]:
        """Compose scoped prompt blocks without generating a host response."""
        if not isinstance(user_input, str) or not user_input.strip() or len(user_input) > 4000:
            raise ValueError("conversation_compose_input_invalid")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key_required")
        key = idempotency_key.strip()
        if len(key) > 128:
            raise ValueError("idempotency_key_too_long")
        history = [] if chat_history is None else chat_history
        if (not isinstance(history, list) or len(history) > 18
                or any(
                    not isinstance(item, dict)
                    or item.get("role") not in {"user", "assistant"}
                    or not isinstance(item.get("content", ""), str)
                    or len(item.get("content", "")) > 4000
                    for item in history
                )):
            raise ValueError("conversation_compose_history_invalid")
        request_hash = hashlib.sha256(json.dumps(
            {"user_input": user_input, "chat_history": history}, sort_keys=True,
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        scope = (agent_instance, relation_id, participant_user_id, key)
        now = datetime.now(timezone.utc).isoformat()
        reopened = False
        with db_lock(self.db):
            with self.db.conn:
                prior = self.db.conn.execute(
                    "SELECT request_hash,status,package_json FROM interiority_mcp_compositions "
                    "WHERE agent_instance=? AND relation_id=? AND participant_user_id=? "
                    "AND idempotency_key=?", scope,
                ).fetchone()
                if prior:
                    if prior["request_hash"] != request_hash:
                        raise ValueError("idempotency_key_conflict")
                    if prior["status"] == "completed" and prior["package_json"]:
                        from engines.interiority_compose_retention import apply_retention
                        return apply_retention(
                            self.db, json.loads(prior["package_json"]),
                            instance=agent_instance, relation=relation_id,
                            participant=participant_user_id,
                        )
                    if prior["status"] == "pending":
                        raise ValueError("conversation_compose_in_progress")
                    if prior["status"] == "failed":
                        self.db.conn.execute(
                            "UPDATE interiority_mcp_compositions SET status='pending',updated_at=? "
                            "WHERE agent_instance=? AND relation_id=? AND participant_user_id=? "
                            "AND idempotency_key=? AND request_hash=? AND status='failed'",
                            (now, *scope, request_hash),
                        )
                        reopened = True
                if not reopened:
                    self.db.conn.execute(
                        "INSERT INTO interiority_mcp_compositions "
                        "(agent_instance,relation_id,participant_user_id,idempotency_key,request_hash,status,created_at,updated_at) "
                        "VALUES (?,?,?,?,?,'pending',?,?)", (*scope, request_hash, now, now),
                    )

        import threading
        result = {}

        def run():
            try:
                engine = self.conversation_engine
                if engine is None:
                    from core.engine import JungianEngine
                    engine = JungianEngine(self.db)
                    self.conversation_engine = engine
                from engines.conversation_compose import compose
                result["package"] = compose(
                    engine, self.db, instance=agent_instance, relation=relation_id,
                    participant=participant_user_id, user_input=user_input,
                    chat_history=history,
                )
            except Exception as exc:
                result["error"] = exc

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(COMPOSE_TIMEOUT_SECONDS)
        if worker.is_alive():
            # Keep the pending key reserved: a late provider call may still be
            # running, and a retry must not launch a duplicate composition.
            raise ValueError("conversation_compose_timeout")
        if "error" in result:
            error = result["error"]
            stage = getattr(error, "stage", "package")
            original_error = getattr(error, "original_error", error)
            logger.warning(
                "conversation.compose failed stage=%s error_type=%s key_prefix=%s",
                stage, type(original_error).__name__, key[:8],
            )
            with db_write(self.db):
                self.db.conn.execute(
                    "UPDATE interiority_mcp_compositions SET status='failed',updated_at=? "
                    "WHERE agent_instance=? AND relation_id=? AND participant_user_id=? "
                    "AND idempotency_key=? AND status='pending'",
                    (datetime.now(timezone.utc).isoformat(), *scope),
                )
            raise ValueError("conversation_compose_failed") from error
        package = result["package"]
        package["idempotency_key"] = key
        from engines.interiority_compose_retention import (
            DREAM_DIGEST_KEY, DREAM_OFF_WARNING, DREAM_WITHHELD_WARNING,
            redact_dream_package, require_serveable,
        )
        from engines.dream_read import verify_owned_pending_dream
        dream_digest = package.pop(DREAM_DIGEST_KEY, None)
        try:
            json.dumps(package, sort_keys=True, ensure_ascii=False)
        except Exception as exc:
            logger.warning(
                "conversation.compose failed stage=serialize error_type=%s key_prefix=%s",
                type(exc).__name__, key[:8],
            )
            with db_write(self.db):
                self.db.conn.execute(
                    "UPDATE interiority_mcp_compositions SET status='failed',updated_at=? "
                    "WHERE agent_instance=? AND relation_id=? AND participant_user_id=? "
                    "AND idempotency_key=? AND request_hash=? AND status='pending'",
                    (datetime.now(timezone.utc).isoformat(), *scope, request_hash),
                )
            raise ValueError("conversation_compose_failed") from exc
        # Consent, erasure, key state, dream switch, dream existence/content and
        # dream delivery are all validated and committed inside ONE protected
        # write transaction so no concurrent change can slip between checks and
        # consumption.
        try:
            from instance_config import ADMIN_USER_ID
            is_admin = str(participant_user_id) == str(ADMIN_USER_ID)
        except Exception:
            is_admin = False
        refused = False
        key_changed = False
        with db_write(self.db):
            try:
                require_serveable(self.db, relation_id)
            except ValueError:
                refused = True
                self.db.conn.execute(
                    "UPDATE interiority_mcp_compositions SET status='failed',updated_at=? "
                    "WHERE agent_instance=? AND relation_id=? AND participant_user_id=? "
                    "AND idempotency_key=? AND request_hash=? AND status='pending'",
                    (datetime.now(timezone.utc).isoformat(), *scope, request_hash),
                )
            else:
                current = self.db.conn.execute(
                    "SELECT request_hash,status FROM interiority_mcp_compositions "
                    "WHERE agent_instance=? AND relation_id=? AND participant_user_id=? "
                    "AND idempotency_key=?", scope,
                ).fetchone()
                if current is None or current["request_hash"] != request_hash \
                        or current["status"] != "pending":
                    key_changed = True
                else:
                    dream_id = package.get("dream_id")
                    stored_package = package
                    if dream_id is not None:
                        dreams_on = dream_reading_enabled(self.db, agent_instance)
                        verified = (
                            verify_owned_pending_dream(
                                self.db, int(dream_id),
                                agent_instance=agent_instance,
                                relation_id=relation_id,
                                participant_user_id=participant_user_id,
                                expected_digest=dream_digest,
                                allow_delivered=False,
                                require_switch=True,
                                require_recent=True,
                            ) if (is_admin and dreams_on) else None
                        )
                        if verified is not None:
                            cur = self.db.conn.execute(
                                "UPDATE agent_dreams "
                                "SET status='delivered', delivered_at=CURRENT_TIMESTAMP "
                                "WHERE id=? AND agent_instance=? AND origin_relation_id=? "
                                "AND origin_participant_user_id=? "
                                "AND ownership_class='relation_private' "
                                "AND origin_class='relation_private' "
                                "AND COALESCE(status, 'pending')='pending'",
                                (int(dream_id), agent_instance, relation_id,
                                 participant_user_id),
                            )
                            if cur.rowcount == 1:
                                package["dream_delivered"] = True
                                stored_package = {
                                    **package,
                                    DREAM_DIGEST_KEY: verified["_dream_digest"],
                                }
                            else:
                                package = redact_dream_package(
                                    package, reason=DREAM_WITHHELD_WARNING)
                                stored_package = package
                        else:
                            reason = (DREAM_OFF_WARNING if not dreams_on
                                      else DREAM_WITHHELD_WARNING)
                            package = redact_dream_package(package, reason=reason)
                            stored_package = package
                    package_json = json.dumps(
                        stored_package, sort_keys=True, ensure_ascii=False)
                    updated = self.db.conn.execute(
                        "UPDATE interiority_mcp_compositions "
                        "SET status='completed',package_json=?,updated_at=? "
                        "WHERE agent_instance=? AND relation_id=? "
                        "AND participant_user_id=? AND idempotency_key=? "
                        "AND request_hash=? AND status='pending'",
                        (package_json, datetime.now(timezone.utc).isoformat(),
                         *scope, request_hash),
                    )
                    if updated.rowcount != 1:
                        # Roll back any dream delivery update in this transaction.
                        raise ValueError("conversation_compose_key_changed")
        if refused:
            raise ValueError("relation_not_eligible")
        if key_changed:
            raise ValueError("conversation_compose_key_changed")
        return package

    def _current_identity_reflection(self, *, agent_instance, participant_user_id,
                                     relation_id):
        """Return only relation-visible identity beliefs with live evidence."""
        from agent_identity_context_builder import AgentIdentityContextBuilder

        builder = AgentIdentityContextBuilder(self.db, agent_instance=agent_instance)
        cursor = self.db.conn.cursor()
        if not builder._identity_table_exists(cursor, "agent_identity_core"):
            return []
        if builder._resolve_identity_relation(participant_user_id) != relation_id:
            return []
        beliefs = builder._get_nuclear_beliefs(cursor, 3, relation_id)
        return _reflect_identity_beliefs(
            self.db,
            beliefs,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )

    def _current_will_signal(self, *, agent_instance, participant_user_id,
                             relation_id, enabled, preferred_will=None):
        """Expose a non-executing, Relation-scoped signal from persisted WILL state."""
        from will_engine import load_latest_will_state

        state = load_latest_will_state(
            self.db,
            user_id=participant_user_id,
            relation_id=relation_id,
            agent_instance=agent_instance,
            scope_kind="relation",
            # The authenticated transport identity is the server-side binding
            # for this request. A shared DB object may carry another circuit's
            # default instance, which must not override this scoped read.
            bound_instance=agent_instance,
        )
        pressure = (state or {}).get("pressure_state") or {}
        values = {
            name: float(pressure.get(f"{name}_pressure") or 0.0)
            for name in ("saber", "relacionar", "expressar")
        }
        if not pressure:
            return {"status": "unavailable", "proposal": None}
        updated_at = str(pressure.get("updated_at") or "")[:10]
        current_day = datetime.now(timezone.utc).date().isoformat()
        if updated_at != current_day:
            return {"status": "deferred", "reason": "will_state_not_current",
                    "proposal": None}

        # The persisted threshold flag can be true because a non-dominant
        # pressure crossed it. Require an unambiguous dominant pressure and
        # withhold under conflict or uncertain state.
        from will_pressure import PRESSURE_THRESHOLD
        from instance_settings import get_setting_value
        try:
            threshold = float(get_setting_value("will_pressure_threshold", self.db)
                              or PRESSURE_THRESHOLD)
        except (TypeError, ValueError):
            threshold = PRESSURE_THRESHOLD
        active = [name for name, value in values.items() if value >= threshold]
        dominant = pressure.get("dominant_pressure")
        # will_conflict is descriptive prose. Contention is established from
        # the structured, persisted competing pressure measurements.
        conflict = len(active) > 1
        if not enabled:
            return {"status": "disabled", "proposal": None}
        if conflict:
            return {"status": "deferred", "reason": "will_conflict", "proposal": None}
        last_status = str(pressure.get("last_action_status") or "").lower()
        if last_status in {"failed", "refused", "delivery_uncertain"}:
            return {"status": "deferred", "reason": "prior_attempt_not_confirmed",
                    "proposal": None}
        if not pressure.get("threshold_crossed") or dominant not in active:
            return {"status": "quiet", "proposal": None}
        # The MCP proposal is a shadow signal. Uncertain/fallback judgments
        # are withheld; only a validated WILL result can arbitrate a proposal.
        epistemic_status = (state or {}).get("epistemic_status")
        if epistemic_status is not None and epistemic_status != "validated_deliberation":
            return {"status": "deferred", "reason": "will_uncertain", "proposal": None}
        diagnostics = (state or {}).get("r3b_diagnostics") or {}
        if isinstance(diagnostics, dict) and diagnostics.get("uncertain") is True:
            return {"status": "deferred", "reason": "will_uncertain", "proposal": None}
        # PW-4: elevated risk or cost is an explicit reason to defer. The
        # current state has no calibrated numeric scale, so only declared
        # levels/flags are interpreted; unknown numeric values fail neutral.
        risk_cost_sources = [state or {}, pressure]
        if isinstance(diagnostics, dict):
            risk_cost_sources.append(diagnostics)
        def elevated(value):
            if value is True:
                return True
            if isinstance(value, str):
                return value.strip().lower() in {"high", "critical", "excessive", "unacceptable"}
            if isinstance(value, dict):
                return any(elevated(value.get(key)) for key in ("level", "status", "band"))
            return False
        for source in risk_cost_sources:
            if any(elevated(source.get(key)) for key in (
                "risk", "risk_level", "risk_high", "cost", "cost_level",
                "cost_risk", "cost_high", "estimated_cost_level",
            )):
                return {"status": "deferred", "reason": "will_risk_or_cost_high",
                        "proposal": None}
        scope = {"agent_instance": agent_instance, "relation_id": relation_id,
                 "scope_kind": "relation"}
        from engines.availability import AvailabilityEngine
        eligibility = AvailabilityEngine(self.db).evaluate(scope)
        from engines.availability import _parse_time
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        blocked = not eligibility.get("allowed")
        def utc_boundary(value):
            boundary = _parse_time(value)
            if boundary is None:
                return None
            try:
                parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
            except ValueError:
                return boundary
            return (parsed.astimezone(timezone.utc).replace(tzinfo=None)
                    if parsed.tzinfo is not None else parsed)
        active = [name for name in active
                  if not (utc_boundary(pressure.get(f"refractory_until_{name}"))
                          and now < utc_boundary(pressure.get(f"refractory_until_{name}")))]
        if blocked or not active:
            return {"status": "deferred", "reason": "will_ineligible", "proposal": None}
        if preferred_will is not None:
            if preferred_will not in active:
                return {"status": "deferred", "reason": "will_ineligible", "proposal": None}
            dominant = preferred_will
        elif dominant not in active:
            # A currently eligible competing will may win; ties/absence defer.
            eligible = [(value, name) for name, value in values.items() if name in active]
            eligible.sort(reverse=True)
            if not eligible or (len(eligible) > 1 and eligible[0][0] == eligible[1][0]):
                return {"status": "deferred", "reason": "will_ineligible", "proposal": None}
            dominant = eligible[0][1]
        if self._has_prior_will_failure(agent_instance, relation_id, dominant):
            return {"status": "deferred", "reason": "prior_attempt_not_confirmed",
                    "proposal": None}
        return {
            "status": "proposed",
            "proposal": "review_relevant_question" if dominant == "saber"
            else "resume_relation_topic" if dominant == "relacionar"
            else "offer_relevant_expression",
            "will_name": dominant,
            "pressure": values[dominant],
            "threshold": threshold,
            "source": "scoped_will_pressure_state",
        }

    def _current_posture(self, *, agent_instance, participant_user_id, relation_id):
        """Expose only a current-day stance with currently verified sources."""
        getter = getattr(self.db, "get_latest_relational_state", None)
        if not callable(getter):
            return None
        state = getter(
            agent_instance=agent_instance,
            user_id=participant_user_id,
            relation_id=relation_id,
        )
        if not state:
            return None
        from datetime import date
        from core.db.knowledge_question_anchors import verify_anchor_support

        refs = state.get("source_refs") or []
        support = verify_anchor_support(
            self.db, refs, agent_instance=agent_instance,
            relation_id=relation_id, participant_user_id=participant_user_id,
        )
        valid = (
            str(state.get("snapshot_date") or "") == date.today().isoformat()
            and bool(refs)
            and len(support.get("refs") or {}) == len(refs)
            and set((support.get("refs") or {}).keys()) == set(refs)
            and all(
                verdict == "verified"
                for verdict in support.get("refs", {}).values()
            )
        )
        if not valid:
            return None
        return {
            "agent_stance": state.get("agent_stance"),
            "snapshot_date": state.get("snapshot_date"),
            "source_refs": refs,
            "anchor_support": support,
        }

    def _has_prior_will_failure(self, agent_instance, relation_id, will_name):
        """Contain failed shadow proposals for their will, not ordinary cycles."""
        with db_lock(self.db):
            rows = self.db.conn.execute(
                """SELECT intention FROM interiority_mcp_cycles
                   WHERE agent_instance=? AND relation_id=?
                     AND result IN ('failed', 'refused')""",
                (agent_instance, relation_id),
            ).fetchall()
        for row in rows:
            try:
                intention = json.loads(row["intention"] or "")
            except (TypeError, ValueError):
                continue
            if (isinstance(intention, dict)
                    and intention.get("state") == "proposed"
                    and intention.get("will") == will_name):
                return True
        return False

    def _intake(self, **a): return self.circuit.intake_experience(**a)
    def _register_host_anchor(self, **a): return self.circuit.register_mcp_host_anchor(**a)
    def _propose(self, **a): return self.circuit.propose_question(**a)
    def _query(self, **a): return self.circuit.query_questions(**a)
    def _revise(self, **a): return self.circuit.revise_question(**a)
    def _elaborate(self, **a): return self.circuit.elaborate(**a)
    def _context(self, **a): return self.circuit.retrieve_context(**a)
    def _correction(self, **a): return self.circuit.apply_correction(**a)
    def _reconcile(self, **a): return self.circuit.reconcile_correction(**a)
    def _export(self, **a): return self.circuit.export_circuit(**a)

    def _record_intention(self, cycle_ref: str, agent_instance: str,
                          relation_id: str, **_):
        if not isinstance(cycle_ref, str) or not cycle_ref.strip() or len(cycle_ref.strip()) > 128:
            raise ValueError("invalid_arguments")
        cycle_ref = cycle_ref.strip()
        key = (agent_instance, relation_id, cycle_ref)
        with db_lock(self.db), self.db.conn:
            self.db.conn.execute("""INSERT OR IGNORE INTO interiority_mcp_cycles
                (agent_instance, relation_id, cycle_ref, intention, result)
                VALUES (?, ?, ?, 'recorded', NULL)""", key)
            stored = self.db.conn.execute("""SELECT cycle_ref, intention, result,
                execution_confirmed, need_met, learning_incorporated
                FROM interiority_mcp_cycles WHERE agent_instance=? AND relation_id=? AND cycle_ref=?""", key).fetchone()
        row = dict(stored)
        self.cycles[key] = row
        return dict(row)

    def _record_result(self, cycle_ref: str, status: str, agent_instance: str,
                       relation_id: str, **_):
        if (not isinstance(cycle_ref, str) or not cycle_ref.strip()
                or len(cycle_ref.strip()) > 128
                or not isinstance(status, str)
                or status not in {"ok", "failed", "refused"}):
            raise ValueError("invalid_arguments")
        cycle_ref = cycle_ref.strip()
        key = (agent_instance, relation_id, cycle_ref)
        with db_lock(self.db), self.db.conn:
            stored = self.db.conn.execute("""SELECT cycle_ref, intention, result,
                execution_confirmed, need_met, learning_incorporated
                FROM interiority_mcp_cycles WHERE agent_instance=? AND relation_id=? AND cycle_ref=?""", key).fetchone()
            row = dict(stored) if stored else {
                "cycle_ref": cycle_ref, "intention": None, "result": None,
                "execution_confirmed": "unknown", "need_met": "unknown",
                "learning_incorporated": "unknown"}
            if row["result"] is not None and row["result"] != status:
                raise ValueError("cycle_result_conflict")
            shadow_intention = False
            try:
                parsed_intention = json.loads(row["intention"] or "")
                shadow_intention = (isinstance(parsed_intention, dict)
                                    and parsed_intention.get("state") == "proposed")
            except (TypeError, ValueError):
                pass
            # record_result reports the host's bookkeeping status. A shadow
            # proposal did not execute anything, so an "ok" cannot confirm an
            # external effect; only a later evidence-bearing contract can.
            execution = ("unknown" if shadow_intention else
                         "confirmed" if status == "ok" else "failed"
                         if status == "failed" else "refused")
            self.db.conn.execute("""INSERT INTO interiority_mcp_cycles
                (agent_instance, relation_id, cycle_ref, intention, result,
                 execution_confirmed, need_met, learning_incorporated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(agent_instance, relation_id, cycle_ref)
                DO UPDATE SET result=excluded.result,
                    execution_confirmed=excluded.execution_confirmed""",
                (agent_instance, relation_id, cycle_ref, row["intention"], status,
                 execution, row["need_met"], row["learning_incorporated"]))
            row["result"] = status
            row["execution_confirmed"] = execution
        self.cycles[key] = row
        return dict(row)

    def _observability_query(self, agent_instance: str, relation_id: str,
                             limit: int = 100, **_):
        limit = max(1, min(int(limit), 500))
        with db_lock(self.db):
            rows = self.db.conn.execute("""SELECT operation, contract_version, duration_ms,
                status, error_code, tokens, cost FROM interiority_mcp_events
                WHERE agent_instance=? AND relation_id=? ORDER BY id DESC LIMIT ?""",
                (agent_instance, relation_id, limit)).fetchall()
        return {"operation": "observability.query", "items": [dict(row) for row in rows]}

    def _will_outbox_poll(
        self,
        agent_instance: str,
        participant_user_id: str,
        relation_id: str,
        limit: int = 10,
    ):
        from engines.adapters.openbot_will_adapter import poll_outbox

        return poll_outbox(
            self.db,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
            limit=limit,
        )

    def _will_outbox_ack(
        self,
        agent_instance: str,
        participant_user_id: str,
        relation_id: str,
        outbox_id: int,
        outcome: str,
        message_ids: Optional[list] = None,
        recipient_id: Optional[str] = None,
        reason: str = "",
    ):
        from engines.adapters.openbot_will_adapter import confirm_delivery, report_failure

        if outcome == "delivered":
            return confirm_delivery(
                self.db,
                agent_instance=agent_instance,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                outbox_id=outbox_id,
                message_ids=message_ids,
                recipient_id=recipient_id,
            )
        if outcome == "failed":
            return report_failure(
                self.db,
                agent_instance=agent_instance,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
                outbox_id=outbox_id,
                reason=reason,
            )
        raise ValueError("invalid_arguments")

    def _capabilities(self, **_): return self.capabilities()

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Handle one MCP JSON-RPC message; notifications have no response."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": -32600, "message": "Invalid Request"}}
        method, msg_id = message.get("method"), message.get("id")
        if isinstance(method, str) and method.startswith("notifications/") and msg_id is None:
            return None
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "jungagent-interiority", "version": CONTRACT_VERSION}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": n, "description": TOOL_DESCRIPTIONS[n] + ("" if n == "conversation.compose" else " Optional agent_instance, participant_user_id, and relation_id arguments must match the Bearer credential."),
                "inputSchema": self._tool_schema(n)} for n in self.tools]}
        elif method == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": msg_id,
                        "error": {"code": -32602, "message": "Invalid params"}}
            try:
                value = self.call(params["name"], params.get("arguments"))
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False,
                            default=str)}], "isError": False}
                refusal = self._refusal_code(value)
                if refusal:
                    result["error"] = build_mcp_error(refusal)
            except ValueError as exc:
                code = str(exc)
                result = {
                    "content": [{"type": "text", "text": code}],
                    "isError": True,
                    "error": build_mcp_error(code),
                }
            except Exception:
                result = {
                    "content": [{"type": "text", "text": "operation_failed"}],
                    "isError": True,
                    "error": build_mcp_error("operation_failed"),
                }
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
        if not line.strip():
            continue
        try:
            response = adapter.handle(json.loads(line))
            if response is not None:
                sink.write(json.dumps(response, ensure_ascii=False) + "\n")
                sink.flush()
        except (json.JSONDecodeError, TypeError):
            sink.write(json.dumps({"jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "Parse error"}}) + "\n")
            sink.flush()
