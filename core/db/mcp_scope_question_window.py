"""Read-only, text-free MCP window measurement for historical questions."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Set, Tuple

from core.db.cognitive_ownership import is_globally_readable
from core.db.knowledge_question_links import question_link_snapshot
from core.db.knowledge_questions import (
    DEFAULT_RETRIEVAL_STATES,
    MAX_QUESTION_SEARCH_LIMIT,
    _question_item,
    search_knowledge_questions,
)
from core.db.knowledge_unit_index import search_tokens
from engines.interiority_context import (
    _anchors_currently_valid,
    _context_slot_budget,
    _current_anchor_support,
)


def focus_meta(focus: str) -> Tuple[str, str, bool]:
    """Return normalized focus text, focus mode label, and empty-focus flag."""
    focus_text = str(focus or "").strip()
    empty_focus = not bool(focus_text)
    return focus_text, ("empty_focus" if empty_focus else "lexical_focus"), empty_focus


def _matches_focus(
    db: Any,
    cursor: sqlite3.Cursor,
    presented: Dict[str, Any],
    query_tokens: Set[str],
) -> bool:
    if not query_tokens:
        return True
    own_tokens = set(
        search_tokens(
            " ".join(
                str(presented.get(field) or "")
                for field in (
                    "topic",
                    "the_gap",
                    "public_question",
                    "relevance_justification",
                )
            )
        )
    )
    if float(len(query_tokens & own_tokens)) > 0.0:
        return True
    snapshot = question_link_snapshot(db, int(presented["id"]))
    for link in snapshot["links"]:
        if str(link.get("link_state") or "") != "active":
            continue
        idx_row = cursor.execute(
            "SELECT search_text FROM knowledge_unit_index WHERE id = ?",
            (int(link["unit_id"]),),
        ).fetchone()
        if idx_row is None:
            continue
        if query_tokens & set(search_tokens(idx_row["search_text"])):
            return True
    return False


def _count_malformed_question_rows(
    cursor: sqlite3.Cursor,
    *,
    read_scope: Dict[str, Any],
    agent_instance: str,
    blocked_ids: Set[int],
) -> int:
    state_marks = ",".join("?" for _ in DEFAULT_RETRIEVAL_STATES)
    rows = cursor.execute(
        f"""
        SELECT *
        FROM knowledge_gaps
        WHERE agent_instance = ?
          AND question_kind IS NOT NULL
          AND {read_scope["visibility"]}
          AND origin_quarantined = 0
          AND question_state IN ({state_marks})
        ORDER BY id
        """,
        (*read_scope["params"], *DEFAULT_RETRIEVAL_STATES),
    ).fetchall()
    malformed = 0
    for row_obj in rows:
        item = dict(row_obj)
        if int(item.get("id") or 0) in blocked_ids:
            continue
        if not is_globally_readable(item, agent_instance=agent_instance):
            continue
        try:
            _question_item(item)
        except (TypeError, ValueError, KeyError):
            malformed += 1
    return malformed


def _scan_eligible_stats(
    db: Any,
    cursor: sqlite3.Cursor,
    *,
    read_scope: Dict[str, Any],
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    blocked_ids: Set[int],
    focus_tokens: Set[str],
    cached_anchor_validity: Dict[int, bool],
) -> Tuple[int, int, int, int]:
    """Count all eligible matching questions and focus exclusions without emitting text."""
    state_marks = ",".join("?" for _ in DEFAULT_RETRIEVAL_STATES)
    rows = cursor.execute(
        f"""
        SELECT *
        FROM knowledge_gaps
        WHERE agent_instance = ?
          AND question_kind IS NOT NULL
          AND {read_scope["visibility"]}
          AND origin_quarantined = 0
          AND question_state IN ({state_marks})
        ORDER BY id
        """,
        (*read_scope["params"], *DEFAULT_RETRIEVAL_STATES),
    ).fetchall()
    eligible = 0
    eligible_valid = 0
    eligible_invalid = 0
    excluded_by_focus = 0
    for row_obj in rows:
        item = dict(row_obj)
        qid = int(item.get("id") or 0)
        if qid in blocked_ids:
            continue
        if not is_globally_readable(item, agent_instance=agent_instance):
            continue
        presented = _question_item(item)
        if focus_tokens and not _matches_focus(db, cursor, presented, focus_tokens):
            excluded_by_focus += 1
            continue
        eligible += 1
        valid = cached_anchor_validity.get(qid)
        if valid is None:
            support = _current_anchor_support(
                db,
                presented.get("source_refs"),
                scope={"instance": agent_instance, "relation": relation_id},
                participant_user_id=participant_user_id,
                content=presented.get("public_question") or presented.get("the_gap"),
            )
            valid = _anchors_currently_valid(support)
            cached_anchor_validity[qid] = valid
        if valid:
            eligible_valid += 1
        else:
            eligible_invalid += 1
    return eligible, eligible_valid, eligible_invalid, excluded_by_focus


def measure_questions_window(
    db: Any,
    cursor: sqlite3.Cursor,
    *,
    read_scope: Dict[str, Any],
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    blocked_ids: Set[int],
    context_limit: int,
    question_query_limit: int,
    focus: str,
) -> Dict[str, Any]:
    """Measure real MCP context and question.query windows using canonical ranking."""
    focus_text, focus_mode, empty_focus = focus_meta(focus)
    try:
        ranked_window = search_knowledge_questions(
            db,
            participant_user_id,
            focus_text or None,
            limit=MAX_QUESTION_SEARCH_LIMIT,
            relation_id=relation_id,
            agent_instance=agent_instance,
            states=DEFAULT_RETRIEVAL_STATES,
            exclude_ids=blocked_ids,
        )
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        malformed_rows = _count_malformed_question_rows(
            cursor,
            read_scope=read_scope,
            agent_instance=agent_instance,
            blocked_ids=blocked_ids,
        )
        return {
            "window_available": False,
            "unavailable_reason": "invalid_question_metadata",
            "refused": False,
            "focus_mode": focus_mode,
            "empty_focus": empty_focus,
            "malformed_metadata_rows": malformed_rows,
            "eligible": None,
            "eligible_valid_anchors": None,
            "eligible_invalid_anchors": None,
            "excluded_by_focus": None,
            "withheld_by_correction": len(blocked_ids),
            "in_mcp_context_window": None,
            "in_mcp_context_window_with_text": None,
            "in_mcp_context_window_without_text": None,
            "truncated_in_context_window": None,
            "context_window_truncated": None,
            "in_mcp_question_query_window": None,
            "in_mcp_question_query_window_valid_anchors": None,
            "in_mcp_question_query_window_invalid_anchors": None,
            "truncated_in_question_query_window": None,
            "question_query_window_truncated": None,
        }

    anchor_validity: Dict[int, bool] = {}
    scope_ctx = {"instance": agent_instance, "relation": relation_id}
    for presented in ranked_window:
        qid = int(presented["id"])
        support = _current_anchor_support(
            db,
            presented.get("source_refs"),
            scope=scope_ctx,
            participant_user_id=participant_user_id,
            content=presented.get("public_question") or presented.get("the_gap"),
        )
        anchor_validity[qid] = _anchors_currently_valid(support)

    from engines.interiority_influence import collect_signals

    signal_count = len(
        collect_signals(
            db,
            instance=agent_instance,
            relation=relation_id,
            participant=participant_user_id,
            focus=focus_text,
        )["signals"]
    )
    question_limit, _ = _context_slot_budget(len(ranked_window), signal_count, context_limit)
    context_slice = ranked_window[:question_limit]
    query_slice = ranked_window[:question_query_limit]

    in_context_window = len(context_slice)
    ctx_with_text = sum(1 for q in context_slice if anchor_validity[int(q["id"])])
    ctx_without_text = in_context_window - ctx_with_text

    in_query_window = len(query_slice)
    qry_valid = sum(1 for q in query_slice if anchor_validity[int(q["id"])])
    qry_invalid = in_query_window - qry_valid

    focus_tokens = set(search_tokens(focus_text)) if focus_text else set()
    if len(ranked_window) < MAX_QUESTION_SEARCH_LIMIT and not focus_tokens:
        eligible = len(ranked_window)
        eligible_valid_anchors = sum(1 for ok in anchor_validity.values() if ok)
        eligible_invalid_anchors = eligible - eligible_valid_anchors
        excluded_by_focus = 0
    else:
        eligible, eligible_valid_anchors, eligible_invalid_anchors, excluded_by_focus = (
            _scan_eligible_stats(
                db,
                cursor,
                read_scope=read_scope,
                agent_instance=agent_instance,
                relation_id=relation_id,
                participant_user_id=participant_user_id,
                blocked_ids=blocked_ids,
                focus_tokens=focus_tokens,
                cached_anchor_validity=anchor_validity,
            )
        )

    truncated_context = max(0, eligible - in_context_window)
    truncated_query = max(0, eligible - in_query_window)

    return {
        "window_available": True,
        "unavailable_reason": None,
        "refused": False,
        "focus_mode": focus_mode,
        "empty_focus": empty_focus,
        "malformed_metadata_rows": 0,
        "eligible": eligible,
        "eligible_valid_anchors": eligible_valid_anchors,
        "eligible_invalid_anchors": eligible_invalid_anchors,
        "excluded_by_focus": excluded_by_focus,
        "withheld_by_correction": len(blocked_ids),
        "in_mcp_context_window": in_context_window,
        "in_mcp_context_window_with_text": ctx_with_text,
        "in_mcp_context_window_without_text": ctx_without_text,
        "truncated_in_context_window": truncated_context,
        "context_window_truncated": eligible > in_context_window,
        "in_mcp_question_query_window": in_query_window,
        "in_mcp_question_query_window_valid_anchors": qry_valid,
        "in_mcp_question_query_window_invalid_anchors": qry_invalid,
        "truncated_in_question_query_window": truncated_query,
        "question_query_window_truncated": eligible > in_query_window,
    }
