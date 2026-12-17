"""Read-only, text-free scope and MCP window counts for identity beliefs."""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional, Set, Tuple

from agent_identity_context_builder import AgentIdentityContextBuilder
from core.db.cognitive_ownership import globally_readable_sql
from engines.interiority_mcp_adapter import _reflect_identity_beliefs

MCP_BELIEF_WINDOW_LIMIT = 3


def _table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    row = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def _table_columns(cursor: sqlite3.Cursor, table: str) -> Set[str]:
    if not _table_exists(cursor, table):
        return set()
    return {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}


def _count(cursor: sqlite3.Cursor, table: str, where: str = "", params: Tuple[Any, ...] = ()) -> int:
    sql = f"SELECT COUNT(*) FROM {table}"
    if where:
        sql += f" WHERE {where}"
    row = cursor.execute(sql, params).fetchone()
    return int(row[0] or 0) if row else 0


def refused_beliefs_payload(*, reason: Optional[str]) -> Dict[str, Any]:
    """Fail-closed empty envelope returned before touching ``agent_identity_core``."""
    return {
        "available": False,
        "refused": True,
        "reason": reason,
        "mcp_window_limit": MCP_BELIEF_WINDOW_LIMIT,
        "counts_by_scope": {},
        "mcp_window": {
            "window_available": False,
            "unavailable_reason": reason,
            "refused": True,
            "malformed_metadata_rows": 0,
            "visible_candidates": 0,
            "eligible": 0,
            "ineligible_by_evidence": 0,
            "in_mcp_window": 0,
            "truncated_by_window": 0,
            "window_truncated": False,
        },
    }


def _count_malformed_beliefs(
    db: Any,
    beliefs: list[Dict[str, Any]],
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: str,
) -> int:
    malformed = 0
    for belief in beliefs:
        try:
            _reflect_identity_beliefs(
                db,
                [belief],
                agent_instance=agent_instance,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
            )
        except (TypeError, ValueError):
            malformed += 1
    return malformed


def probe_beliefs(
    db: Any,
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    scope_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute text-free scope counts and real MCP window counts for ``agent_identity_core``."""
    if not scope_info.get("relation_eligible"):
        return refused_beliefs_payload(reason=scope_info.get("scope_reason"))

    table = "agent_identity_core"
    if not _table_exists(cursor, table):
        return {
            "available": False,
            "refused": False,
            "reason": None,
            "mcp_window_limit": MCP_BELIEF_WINDOW_LIMIT,
            "counts_by_scope": {},
            "mcp_window": {
                "window_available": False,
                "unavailable_reason": "table_missing",
                "refused": False,
                "malformed_metadata_rows": 0,
                "visible_candidates": 0,
                "eligible": 0,
                "ineligible_by_evidence": 0,
                "in_mcp_window": 0,
                "truncated_by_window": 0,
                "window_truncated": False,
            },
        }

    cols = _table_columns(cursor, table)
    has_origin = "origin_relation_id" in cols and "origin_class" in cols

    if has_origin:
        readable_sql = globally_readable_sql(cols)
        target_rel_current = _count(
            cursor,
            table,
            "agent_instance = ? AND is_current = 1 AND origin_relation_id = ?",
            (agent_instance, relation_id),
        )
        target_rel_historical = _count(
            cursor,
            table,
            "agent_instance = ? AND is_current = 0 AND origin_relation_id = ?",
            (agent_instance, relation_id),
        )
        inst_global_current = _count(
            cursor,
            table,
            "agent_instance = ? AND is_current = 1 AND origin_relation_id IS NULL AND origin_class = 'instance_global'",
            (agent_instance,),
        )
        inst_global_readable = _count(
            cursor,
            table,
            f"agent_instance = ? AND is_current = 1 AND origin_relation_id IS NULL AND origin_class = 'instance_global' AND {readable_sql}",
            (agent_instance,),
        )
        auth_agg_current = _count(
            cursor,
            table,
            "agent_instance = ? AND is_current = 1 AND origin_relation_id IS NULL AND origin_class = 'authorized_aggregate'",
            (agent_instance,),
        )
        auth_agg_readable = _count(
            cursor,
            table,
            f"agent_instance = ? AND is_current = 1 AND origin_relation_id IS NULL AND origin_class = 'authorized_aggregate' AND {readable_sql}",
            (agent_instance,),
        )
        legacy_current = _count(
            cursor,
            table,
            "agent_instance = ? AND is_current = 1 AND origin_relation_id IS NULL AND COALESCE(NULLIF(origin_class, ''), 'legacy_unscoped') = 'legacy_unscoped'",
            (agent_instance,),
        )
        legacy_historical = _count(
            cursor,
            table,
            "agent_instance = ? AND is_current = 0 AND origin_relation_id IS NULL AND COALESCE(NULLIF(origin_class, ''), 'legacy_unscoped') = 'legacy_unscoped'",
            (agent_instance,),
        )
    else:
        target_rel_current = 0
        target_rel_historical = 0
        inst_global_current = 0
        inst_global_readable = 0
        auth_agg_current = 0
        auth_agg_readable = 0
        legacy_current = _count(cursor, table, "agent_instance = ? AND is_current = 1", (agent_instance,))
        legacy_historical = _count(cursor, table, "agent_instance = ? AND is_current = 0", (agent_instance,))

    counts_by_scope = {
        "target_relation_current": target_rel_current,
        "target_relation_historical": target_rel_historical,
        "instance_global_current": inst_global_current,
        "instance_global_globally_readable": inst_global_readable,
        "instance_authorized_aggregate_current": auth_agg_current,
        "instance_authorized_aggregate_globally_readable": auth_agg_readable,
        "instance_legacy_unscoped_current": legacy_current,
        "instance_legacy_unscoped_historical": legacy_historical,
    }

    builder = AgentIdentityContextBuilder(db, agent_instance=agent_instance)
    visibility_sql, visibility_params = builder._identity_visibility(cursor, table, relation_id)
    visible_candidates = _count(
        cursor,
        table,
        f"agent_instance = ? AND is_current = 1 AND {visibility_sql}",
        (agent_instance, *visibility_params),
    )

    if visible_candidates == 0:
        return {
            "available": True,
            "refused": False,
            "reason": None,
            "mcp_window_limit": MCP_BELIEF_WINDOW_LIMIT,
            "counts_by_scope": counts_by_scope,
            "mcp_window": {
                "window_available": True,
                "unavailable_reason": None,
                "refused": False,
                "malformed_metadata_rows": 0,
                "visible_candidates": 0,
                "eligible": 0,
                "ineligible_by_evidence": 0,
                "in_mcp_window": 0,
                "truncated_by_window": 0,
                "window_truncated": False,
            },
        }

    top_beliefs = builder._get_nuclear_beliefs(cursor, MCP_BELIEF_WINDOW_LIMIT, relation_id)
    all_visible = builder._get_nuclear_beliefs(cursor, visible_candidates, relation_id)
    try:
        reflected_top = _reflect_identity_beliefs(
            db,
            top_beliefs,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
    except (TypeError, ValueError):
        malformed_count = _count_malformed_beliefs(
            db,
            all_visible,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
        return {
            "available": True,
            "refused": False,
            "reason": None,
            "mcp_window_limit": MCP_BELIEF_WINDOW_LIMIT,
            "counts_by_scope": counts_by_scope,
            "mcp_window": {
                "window_available": False,
                "unavailable_reason": "invalid_belief_metadata",
                "refused": False,
                "malformed_metadata_rows": malformed_count,
                "visible_candidates": visible_candidates,
                "eligible": None,
                "ineligible_by_evidence": None,
                "in_mcp_window": None,
                "truncated_by_window": None,
                "window_truncated": None,
            },
        }

    in_mcp_window = len(reflected_top)
    eligible = 0
    malformed_outside_window = 0
    for belief in all_visible:
        try:
            res = _reflect_identity_beliefs(
                db,
                [belief],
                agent_instance=agent_instance,
                participant_user_id=participant_user_id,
                relation_id=relation_id,
            )
            if res:
                eligible += 1
        except (TypeError, ValueError):
            malformed_outside_window += 1

    ineligible_by_evidence = visible_candidates - eligible
    truncated_by_window = max(0, eligible - in_mcp_window)
    return {
        "available": True,
        "refused": False,
        "reason": None,
        "mcp_window_limit": MCP_BELIEF_WINDOW_LIMIT,
        "counts_by_scope": counts_by_scope,
        "mcp_window": {
            "window_available": True,
            "unavailable_reason": None,
            "refused": False,
            "malformed_metadata_rows": malformed_outside_window,
            "visible_candidates": visible_candidates,
            "eligible": eligible,
            "ineligible_by_evidence": ineligible_by_evidence,
            "in_mcp_window": in_mcp_window,
            "truncated_by_window": truncated_by_window,
            "window_truncated": eligible > in_mcp_window,
        },
    }
