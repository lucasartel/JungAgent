"""Read-only, text-free scope and MCP window probe for beliefs and questions.

Two explicit entrypoints separate diagnostic identifier checks from real
investigations:

* ``probe_mcp_scope_authenticated`` (and default ``probe_mcp_scope``) requires
  a bound, active transport credential from ``transport_credentials`` and
  verifies any supplied identifiers against that authenticated binding before
  querying ``agent_relations`` or the corpus.
* ``probe_mcp_scope_declared`` checks only explicitly supplied identifiers
  against ``agent_relations`` for offline synthetic diagnostics and parity tests.
"""
from __future__ import annotations

import hmac
import sqlite3
import threading
from typing import Any, Dict, Optional

from core.db.interiority_store import DEFAULT_CONTEXT_LIMIT, MAX_CONTEXT_ITEMS
from core.db.knowledge_questions import MAX_QUESTION_SEARCH_LIMIT
from core.db.mcp_scope_beliefs import (
    MCP_BELIEF_WINDOW_LIMIT,
    _table_exists,
    probe_beliefs,
    refused_beliefs_payload,
)
from core.db.mcp_scope_questions import probe_questions, refused_questions_payload
from core.db.relations import RelationsDatabaseMixin, is_relation_eligible
from core.db.transport_credentials import CREDENTIALS_TABLE, secret_fingerprint
from engines.interiority_scope import verify_relation_claim
from engines.transport_identity import (
    INSTANCE_AUTH_MISMATCH,
    MAX_SECRET_CHARS,
    MIN_SECRET_CHARS,
    SCOPE_REQUIRED,
    TRANSPORT_IDENTITY_REQUIRED,
    TRANSPORT_IDENTITY_UNPROVEN,
    _now,
    _parse_time,
)

DEFAULT_QUESTION_QUERY_LIMIT = 10

__all__ = [
    "DEFAULT_QUESTION_QUERY_LIMIT",
    "MCP_BELIEF_WINDOW_LIMIT",
    "probe_mcp_scope",
    "probe_mcp_scope_authenticated",
    "probe_mcp_scope_declared",
]


class _DummyDatabaseListCursor:
    """In-memory PRAGMA database_list result preventing disk .guard creation."""

    def fetchall(self) -> list[tuple[int, str, str]]:
        return [(0, "main", "")]

    def fetchone(self) -> tuple[int, str, str]:
        return (0, "main", "")


class _ReadOnlySnapshotConn:
    """Read-only connection proxy that keeps ``db_lock`` strictly in-process."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = ()) -> Any:
        if sql.strip().lower().startswith("pragma database_list"):
            return _DummyDatabaseListCursor()
        return self._conn.execute(sql, params)

    def cursor(self) -> sqlite3.Cursor:
        return self._conn.cursor()

    def __getattr__(self, item: str) -> Any:
        return getattr(self._conn, item)


class _ReadOnlyProbeDB(RelationsDatabaseMixin):
    """Lightweight read-only DB wrapper exposing Relations API without writes."""

    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = _ReadOnlySnapshotConn(conn)
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _resolve_scope(
    db: _ReadOnlyProbeDB,
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> Dict[str, Any]:
    if not _table_exists(cursor, "agent_relations"):
        return {
            "agent_instance": agent_instance,
            "relation_id": relation_id,
            "relation_registered": False,
            "relation_eligible": False,
            "relation_status": None,
            "consent_status": None,
            "scope_reason": "consent_gate_unavailable_for_relation_scope",
        }
    try:
        verified = verify_relation_claim(
            db,
            participant_user_id=participant_user_id,
            instance=agent_instance,
            relation_id=relation_id,
        )
    except ValueError as exc:
        return {
            "agent_instance": agent_instance,
            "relation_id": relation_id,
            "relation_registered": False,
            "relation_eligible": False,
            "relation_status": None,
            "consent_status": None,
            "scope_reason": str(exc),
        }
    if not verified:
        return {
            "agent_instance": agent_instance,
            "relation_id": relation_id,
            "relation_registered": False,
            "relation_eligible": False,
            "relation_status": None,
            "consent_status": None,
            "scope_reason": "relation_scope_required_for_production",
        }
    relation = db.get_agent_relation(verified)
    eligible = is_relation_eligible(relation)
    return {
        "agent_instance": agent_instance,
        "relation_id": verified,
        "relation_registered": True,
        "relation_eligible": eligible,
        "relation_status": relation.get("status") if relation else None,
        "consent_status": relation.get("consent_status") if relation else None,
        "scope_reason": None if eligible else "relation_not_eligible",
    }


def _bound_int(value: Any, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError("invalid_limit")
    if isinstance(value, int):
        return max(minimum, min(value, maximum))
    raw = str(value).strip() if value is not None else ""
    if not raw or not raw.isascii() or not raw.isdigit() or len(raw.lstrip("0") or "0") > len(str(maximum)):
        raise ValueError("invalid_limit")
    return max(minimum, min(int(raw), maximum))


def _refused_probe_payload(
    *,
    scope_info: Dict[str, Any],
    reason: str,
    bounded_context: int,
    bounded_query: int,
    focus: str,
) -> Dict[str, Any]:
    return {
        "probe": "mcp_scope",
        "mode": "read_only",
        "text_free": True,
        "refused": True,
        "reason": reason,
        "scope": scope_info,
        "beliefs": refused_beliefs_payload(reason=reason),
        "questions": refused_questions_payload(
            context_limit=bounded_context,
            question_query_limit=bounded_query,
            focus=focus,
            reason=reason,
        ),
    }


def _unverified_scope_info(
    *,
    agent_instance: Optional[str],
    relation_id: Optional[str],
    reason: str,
    verification_mode: str,
    credential_id: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "agent_instance": str(agent_instance or "").strip() or None,
        "relation_id": str(relation_id or "").strip() or None,
        "relation_registered": False,
        "relation_eligible": False,
        "relation_status": None,
        "consent_status": None,
        "scope_reason": reason,
        "verification_mode": verification_mode,
        "credential_verified": False,
        "credential_id": credential_id,
    }


def _authenticate_credential(
    cursor: sqlite3.Cursor,
    *,
    credential: Optional[str],
    claimed_instance: Optional[str] = None,
    claimed_relation_id: Optional[str] = None,
    claimed_participant: Optional[str] = None,
) -> Dict[str, Any]:
    """Read-only verification of a transport credential and any claimed identifiers."""
    secret = str(credential or "").strip()
    if not secret:
        return {"verified": False, "reason": TRANSPORT_IDENTITY_REQUIRED, "credential_id": None}
    if not (MIN_SECRET_CHARS <= len(secret) <= MAX_SECRET_CHARS):
        return {"verified": False, "reason": TRANSPORT_IDENTITY_UNPROVEN, "credential_id": None}
    if not _table_exists(cursor, CREDENTIALS_TABLE):
        return {"verified": False, "reason": TRANSPORT_IDENTITY_UNPROVEN, "credential_id": None}

    fingerprint = secret_fingerprint(secret)
    row = cursor.execute(
        f"SELECT credential_id, agent_instance, participant_user_id, relation_id,"
        f" secret_hash, expires_at, revoked_at"
        f" FROM {CREDENTIALS_TABLE} WHERE secret_hash = ? LIMIT 1",
        (fingerprint,),
    ).fetchone()
    if row is None or not hmac.compare_digest(str(row["secret_hash"] or ""), fingerprint):
        return {"verified": False, "reason": TRANSPORT_IDENTITY_UNPROVEN, "credential_id": None}

    cred_id = str(row["credential_id"] or "").strip() or None
    if row["revoked_at"]:
        return {"verified": False, "reason": TRANSPORT_IDENTITY_UNPROVEN, "credential_id": None}
    expires = _parse_time(row["expires_at"])
    if expires is not None and _now() >= expires:
        return {"verified": False, "reason": TRANSPORT_IDENTITY_UNPROVEN, "credential_id": None}

    bound_instance = str(row["agent_instance"] or "").strip()
    bound_relation = str(row["relation_id"] or "").strip()
    bound_participant = str(row["participant_user_id"] or "").strip()
    if not bound_instance or not bound_relation or not bound_participant:
        return {"verified": False, "reason": TRANSPORT_IDENTITY_UNPROVEN, "credential_id": None}

    claim_inst = str(claimed_instance or "").strip()
    claim_rel = str(claimed_relation_id or "").strip()
    claim_part = str(claimed_participant or "").strip()
    if claim_inst and claim_inst != bound_instance:
        return {"verified": False, "reason": INSTANCE_AUTH_MISMATCH, "credential_id": cred_id}
    if (claim_part and claim_part != bound_participant) or (claim_rel and claim_rel != bound_relation):
        return {"verified": False, "reason": SCOPE_REQUIRED, "credential_id": cred_id}

    return {
        "verified": True,
        "reason": None,
        "credential_id": cred_id,
        "agent_instance": bound_instance,
        "relation_id": bound_relation,
        "participant_user_id": bound_participant,
    }


def _execute_verified_probe(
    db: _ReadOnlyProbeDB,
    cursor: sqlite3.Cursor,
    *,
    scope_info: Dict[str, Any],
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    bounded_context: int,
    bounded_query: int,
    focus: str,
) -> Dict[str, Any]:
    if not scope_info["relation_eligible"]:
        reason = scope_info["scope_reason"] or SCOPE_REQUIRED
        return _refused_probe_payload(
            scope_info=scope_info,
            reason=reason,
            bounded_context=bounded_context,
            bounded_query=bounded_query,
            focus=focus,
        )

    beliefs = probe_beliefs(
        db,
        cursor,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        scope_info=scope_info,
    )
    questions = probe_questions(
        db,
        cursor,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        scope_info=scope_info,
        context_limit=bounded_context,
        question_query_limit=bounded_query,
        focus=focus,
    )
    return {
        "probe": "mcp_scope",
        "mode": "read_only",
        "text_free": True,
        "refused": False,
        "reason": None,
        "scope": scope_info,
        "beliefs": beliefs,
        "questions": questions,
    }


def probe_mcp_scope_authenticated(
    conn: sqlite3.Connection,
    *,
    credential: Optional[str],
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    context_limit: int = DEFAULT_CONTEXT_LIMIT,
    question_query_limit: int = DEFAULT_QUESTION_QUERY_LIMIT,
    focus: str = "",
) -> Dict[str, Any]:
    """Run a read-only probe authenticated by a bound transport credential."""
    bounded_context = _bound_int(context_limit, minimum=1, maximum=MAX_CONTEXT_ITEMS)
    bounded_query = _bound_int(question_query_limit, minimum=1, maximum=MAX_QUESTION_SEARCH_LIMIT)
    cursor = conn.cursor()

    auth = _authenticate_credential(
        cursor,
        credential=credential,
        claimed_instance=agent_instance,
        claimed_relation_id=relation_id,
        claimed_participant=participant_user_id,
    )
    if not auth["verified"]:
        reason = auth["reason"] or TRANSPORT_IDENTITY_UNPROVEN
        scope_info = _unverified_scope_info(
            agent_instance=agent_instance,
            relation_id=relation_id,
            reason=reason,
            verification_mode="transport_credential",
            credential_id=auth.get("credential_id"),
        )
        return _refused_probe_payload(
            scope_info=scope_info,
            reason=reason,
            bounded_context=bounded_context,
            bounded_query=bounded_query,
            focus=focus,
        )

    bound_instance = auth["agent_instance"]
    bound_relation = auth["relation_id"]
    bound_participant = auth["participant_user_id"]
    db = _ReadOnlyProbeDB(conn, agent_instance=bound_instance)
    scope_info = _resolve_scope(
        db,
        cursor,
        agent_instance=bound_instance,
        relation_id=bound_relation,
        participant_user_id=bound_participant,
    )
    scope_info["verification_mode"] = "transport_credential"
    scope_info["credential_verified"] = True
    scope_info["credential_id"] = auth["credential_id"]
    return _execute_verified_probe(
        db,
        cursor,
        scope_info=scope_info,
        agent_instance=bound_instance,
        relation_id=bound_relation,
        participant_user_id=bound_participant,
        bounded_context=bounded_context,
        bounded_query=bounded_query,
        focus=focus,
    )


def probe_mcp_scope_declared(
    conn: sqlite3.Connection,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    context_limit: int = DEFAULT_CONTEXT_LIMIT,
    question_query_limit: int = DEFAULT_QUESTION_QUERY_LIMIT,
    focus: str = "",
) -> Dict[str, Any]:
    """Run an offline read-only diagnostic probe for explicitly declared identifiers."""
    bounded_context = _bound_int(context_limit, minimum=1, maximum=MAX_CONTEXT_ITEMS)
    bounded_query = _bound_int(question_query_limit, minimum=1, maximum=MAX_QUESTION_SEARCH_LIMIT)
    clean_instance = str(agent_instance or "").strip()
    clean_relation = str(relation_id or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    if not clean_instance or not clean_relation or not clean_participant:
        scope_info = _unverified_scope_info(
            agent_instance=clean_instance,
            relation_id=clean_relation,
            reason=SCOPE_REQUIRED,
            verification_mode="declared_identifiers",
        )
        return _refused_probe_payload(
            scope_info=scope_info,
            reason=SCOPE_REQUIRED,
            bounded_context=bounded_context,
            bounded_query=bounded_query,
            focus=focus,
        )

    db = _ReadOnlyProbeDB(conn, agent_instance=clean_instance)
    cursor = conn.cursor()
    scope_info = _resolve_scope(
        db,
        cursor,
        agent_instance=clean_instance,
        relation_id=clean_relation,
        participant_user_id=clean_participant,
    )
    scope_info["verification_mode"] = "declared_identifiers"
    scope_info["credential_verified"] = False
    scope_info["credential_id"] = None
    return _execute_verified_probe(
        db,
        cursor,
        scope_info=scope_info,
        agent_instance=clean_instance,
        relation_id=clean_relation,
        participant_user_id=clean_participant,
        bounded_context=bounded_context,
        bounded_query=bounded_query,
        focus=focus,
    )


def probe_mcp_scope(
    conn: sqlite3.Connection,
    *,
    credential: Optional[str] = None,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    context_limit: int = DEFAULT_CONTEXT_LIMIT,
    question_query_limit: int = DEFAULT_QUESTION_QUERY_LIMIT,
    focus: str = "",
) -> Dict[str, Any]:
    """Fail-closed default probe entrypoint requiring an authenticated credential."""
    return probe_mcp_scope_authenticated(
        conn,
        credential=credential,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        context_limit=context_limit,
        question_query_limit=question_query_limit,
        focus=focus,
    )
