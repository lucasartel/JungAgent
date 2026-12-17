"""Read-only, text-free scope and MCP window probe for beliefs and questions."""
from __future__ import annotations

import sqlite3
import threading
from typing import Any, Dict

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
from engines.interiority_scope import verify_relation_claim

DEFAULT_QUESTION_QUERY_LIMIT = 10

__all__ = [
    "DEFAULT_QUESTION_QUERY_LIMIT",
    "MCP_BELIEF_WINDOW_LIMIT",
    "probe_mcp_scope",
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


def probe_mcp_scope(
    conn: sqlite3.Connection,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    context_limit: int = DEFAULT_CONTEXT_LIMIT,
    question_query_limit: int = DEFAULT_QUESTION_QUERY_LIMIT,
    focus: str = "",
) -> Dict[str, Any]:
    """Run a read-only, text-free scope and MCP window count probe."""
    bounded_context = _bound_int(context_limit, minimum=1, maximum=MAX_CONTEXT_ITEMS)
    bounded_query = _bound_int(question_query_limit, minimum=1, maximum=MAX_QUESTION_SEARCH_LIMIT)
    db = _ReadOnlyProbeDB(conn, agent_instance=agent_instance)
    cursor = conn.cursor()

    scope_info = _resolve_scope(
        db,
        cursor,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
    )
    if not scope_info["relation_eligible"]:
        reason = scope_info["scope_reason"] or "relation_scope_required_for_production"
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
