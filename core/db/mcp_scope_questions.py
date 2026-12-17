"""Read-only, text-free scope and MCP window counts for historical questions."""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, Optional, Set, Tuple

from core.db.derived_corrections import STATE_PENDING, STATE_RETRACTED
from core.db.knowledge_questions import DEFAULT_RETRIEVAL_STATES, question_read_scope
from core.db.mcp_scope_beliefs import _count, _table_columns, _table_exists
from core.db.mcp_scope_question_window import focus_meta, measure_questions_window

_REQUIRED_MCP_COLS = frozenset(
    {
        "agent_instance",
        "origin_relation_id",
        "origin_class",
        "origin_quarantined",
        "question_kind",
        "question_state",
        "source_refs_json",
        "provenance_json",
        "question_interpretation_json",
        "linked_unit_ids",
        "question_support_json",
        "topic",
        "the_gap",
        "public_question",
        "relevance_justification",
        "importance_score",
        "source_kind",
        "user_id",
    }
)


def _unavailable_window(
    *,
    reason: Optional[str],
    refused: bool,
    focus_mode: str,
    empty_focus: bool,
    withheld_by_correction: int = 0,
    unknown_counts: bool = False,
) -> Dict[str, Any]:
    zero_or_none = None if unknown_counts else 0
    false_or_none = None if unknown_counts else False
    return {
        "window_available": False,
        "unavailable_reason": reason,
        "refused": refused,
        "focus_mode": focus_mode,
        "empty_focus": empty_focus,
        "malformed_metadata_rows": 0,
        "eligible": zero_or_none,
        "eligible_valid_anchors": zero_or_none,
        "eligible_invalid_anchors": zero_or_none,
        "excluded_by_focus": zero_or_none,
        "withheld_by_correction": withheld_by_correction,
        "in_mcp_context_window": zero_or_none,
        "in_mcp_context_window_with_text": zero_or_none,
        "in_mcp_context_window_without_text": zero_or_none,
        "truncated_in_context_window": zero_or_none,
        "context_window_truncated": false_or_none,
        "in_mcp_question_query_window": zero_or_none,
        "in_mcp_question_query_window_valid_anchors": zero_or_none,
        "in_mcp_question_query_window_invalid_anchors": zero_or_none,
        "truncated_in_question_query_window": zero_or_none,
        "question_query_window_truncated": false_or_none,
    }


def refused_questions_payload(
    *,
    context_limit: int,
    question_query_limit: int,
    focus: str = "",
    reason: Optional[str],
) -> Dict[str, Any]:
    """Fail-closed empty envelope returned before querying ``knowledge_gaps``."""
    _focus_text, focus_mode, empty_focus = focus_meta(focus)
    return {
        "available": False,
        "refused": True,
        "reason": reason,
        "focus_mode": focus_mode,
        "empty_focus": empty_focus,
        "mcp_context_window_limit": context_limit,
        "mcp_question_query_limit": question_query_limit,
        "counts_by_scope": {},
        "mcp_window": _unavailable_window(
            reason=reason,
            refused=True,
            focus_mode=focus_mode,
            empty_focus=empty_focus,
        ),
    }


def _blocked_question_ids(
    cursor: sqlite3.Cursor, *, agent_instance: str, relation_id: str
) -> Set[int]:
    if not _table_exists(cursor, "derived_correction_impacts"):
        return set()
    rows = cursor.execute(
        """
        SELECT DISTINCT record_id
        FROM derived_correction_impacts
        WHERE agent_instance = ?
          AND origin_relation_id = ?
          AND record_kind = 'question'
          AND state IN (?, ?)
        """,
        (agent_instance, relation_id, STATE_PENDING, STATE_RETRACTED),
    ).fetchall()
    return {int(row[0]) for row in rows}


def _gap_bucket_counts(
    cursor: sqlite3.Cursor,
    cols: Set[str],
    where: str,
    params: Tuple[Any, ...],
    *,
    correction_scope: Optional[Tuple[str, str]] = None,
    has_corrections_table: bool = False,
) -> Dict[str, int]:
    total = _count(cursor, "knowledge_gaps", where, params)
    has_qkind = "question_kind" in cols
    has_qstate = "question_state" in cols
    has_quarantined = "origin_quarantined" in cols

    if has_qkind:
        question_registered = _count(
            cursor, "knowledge_gaps", f"({where}) AND question_kind IS NOT NULL", params
        )
        legacy_without_qkind = total - question_registered
    else:
        question_registered = 0
        legacy_without_qkind = total

    if has_qkind and has_qstate:
        marks = ",".join("?" for _ in DEFAULT_RETRIEVAL_STATES)
        active_states = _count(
            cursor,
            "knowledge_gaps",
            f"({where}) AND question_kind IS NOT NULL AND question_state IN ({marks})",
            (*params, *DEFAULT_RETRIEVAL_STATES),
        )
        closed_or_blocked = question_registered - active_states
    else:
        active_states = 0
        closed_or_blocked = 0

    quarantined = (
        _count(
            cursor,
            "knowledge_gaps",
            f"({where}) AND COALESCE(origin_quarantined, 0) != 0",
            params,
        )
        if has_quarantined
        else 0
    )

    out = {
        "total": total,
        "question_registered": question_registered,
        "legacy_without_question_kind": legacy_without_qkind,
        "active_retrieval_states": active_states,
        "closed_or_blocked_states": closed_or_blocked,
        "quarantined": quarantined,
    }
    if correction_scope is not None and has_qkind:
        if has_corrections_table:
            out["correction_blocked"] = _count(
                cursor,
                "knowledge_gaps",
                f"({where}) AND question_kind IS NOT NULL AND EXISTS ("
                "SELECT 1 FROM derived_correction_impacts dci "
                "WHERE dci.agent_instance = ? "
                "AND dci.origin_relation_id = ? "
                "AND dci.record_kind = 'question' "
                "AND dci.state IN (?, ?) "
                "AND dci.record_id = knowledge_gaps.id)",
                (
                    *params,
                    correction_scope[0],
                    correction_scope[1],
                    STATE_PENDING,
                    STATE_RETRACTED,
                ),
            )
        else:
            out["correction_blocked"] = 0
    return out


def probe_questions(
    db: Any,
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    scope_info: Dict[str, Any],
    context_limit: int,
    question_query_limit: int,
    focus: str = "",
) -> Dict[str, Any]:
    """Compute text-free scope counts and real MCP window counts for ``knowledge_gaps``."""
    if not scope_info.get("relation_eligible"):
        return refused_questions_payload(
            context_limit=context_limit,
            question_query_limit=question_query_limit,
            focus=focus,
            reason=scope_info.get("scope_reason"),
        )

    _focus_text, focus_mode, empty_focus = focus_meta(focus)
    table = "knowledge_gaps"
    if not _table_exists(cursor, table):
        return {
            "available": False,
            "refused": False,
            "reason": None,
            "focus_mode": focus_mode,
            "empty_focus": empty_focus,
            "mcp_context_window_limit": context_limit,
            "mcp_question_query_limit": question_query_limit,
            "counts_by_scope": {},
            "mcp_window": _unavailable_window(
                reason="table_missing",
                refused=False,
                focus_mode=focus_mode,
                empty_focus=empty_focus,
            ),
        }

    cols = _table_columns(cursor, table)
    has_corrections_table = _table_exists(cursor, "derived_correction_impacts")
    blocked_ids = (
        _blocked_question_ids(cursor, agent_instance=agent_instance, relation_id=relation_id)
        if has_corrections_table
        else set()
    )

    has_instance = "agent_instance" in cols
    has_origin = "origin_relation_id" in cols and "origin_class" in cols
    empty_bucket = {
        "total": 0,
        "question_registered": 0,
        "legacy_without_question_kind": 0,
        "active_retrieval_states": 0,
        "closed_or_blocked_states": 0,
        "quarantined": 0,
    }
    if has_instance and has_origin:
        target_rel_counts = _gap_bucket_counts(
            cursor,
            cols,
            "agent_instance = ? AND origin_relation_id = ?",
            (agent_instance, relation_id),
            correction_scope=(agent_instance, relation_id),
            has_corrections_table=has_corrections_table,
        )
        inst_global_counts = _gap_bucket_counts(
            cursor,
            cols,
            "agent_instance = ? AND origin_relation_id IS NULL AND origin_class = 'instance_global'",
            (agent_instance,),
        )
        auth_agg_counts = _gap_bucket_counts(
            cursor,
            cols,
            "agent_instance = ? AND origin_relation_id IS NULL AND origin_class = 'authorized_aggregate'",
            (agent_instance,),
        )
        legacy_counts = _gap_bucket_counts(
            cursor,
            cols,
            "agent_instance = ? AND origin_relation_id IS NULL AND COALESCE(NULLIF(origin_class, ''), 'legacy_unscoped') = 'legacy_unscoped'",
            (agent_instance,),
        )
    elif has_instance:
        target_rel_counts = {**empty_bucket, "correction_blocked": 0}
        inst_global_counts = dict(empty_bucket)
        auth_agg_counts = dict(empty_bucket)
        legacy_counts = _gap_bucket_counts(cursor, cols, "agent_instance = ?", (agent_instance,))
    else:
        target_rel_counts = {**empty_bucket, "correction_blocked": 0}
        inst_global_counts = dict(empty_bucket)
        auth_agg_counts = dict(empty_bucket)
        legacy_counts = dict(empty_bucket)

    counts_by_scope = {
        "target_relation": target_rel_counts,
        "instance_global": inst_global_counts,
        "instance_authorized_aggregate": auth_agg_counts,
        "instance_legacy_unscoped": legacy_counts,
    }

    if not (_REQUIRED_MCP_COLS <= cols):
        return {
            "available": True,
            "refused": False,
            "reason": None,
            "focus_mode": focus_mode,
            "empty_focus": empty_focus,
            "mcp_context_window_limit": context_limit,
            "mcp_question_query_limit": question_query_limit,
            "counts_by_scope": counts_by_scope,
            "mcp_window": _unavailable_window(
                reason="missing_mcp_columns",
                refused=False,
                focus_mode=focus_mode,
                empty_focus=empty_focus,
                withheld_by_correction=len(blocked_ids),
                unknown_counts=True,
            ),
        }

    read_scope = question_read_scope(
        db,
        participant_user_id,
        relation_id=relation_id,
        agent_instance=agent_instance,
    )
    if read_scope is None or not read_scope.get("relation"):
        return refused_questions_payload(
            context_limit=context_limit,
            question_query_limit=question_query_limit,
            focus=focus,
            reason="relation_scope_required_for_production",
        )

    window = measure_questions_window(
        db,
        cursor,
        read_scope=read_scope,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        blocked_ids=blocked_ids,
        context_limit=context_limit,
        question_query_limit=question_query_limit,
        focus=focus,
    )
    return {
        "available": True,
        "refused": False,
        "reason": None,
        "focus_mode": focus_mode,
        "empty_focus": empty_focus,
        "mcp_context_window_limit": context_limit,
        "mcp_question_query_limit": question_query_limit,
        "counts_by_scope": counts_by_scope,
        "mcp_window": window,
    }
