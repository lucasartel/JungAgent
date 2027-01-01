"""Structural SQL filter for ``rumination.query``: cheap, conservative, no signal.

The transitive trace is the authority on what is served. Running it over tens of
thousands of rows that can never be served would burn the scan budget and could
push a valid row out of reach, so the query itself drops the rows whose origin
is structurally impossible for the authenticated Relation:

* the row is blank (an erased shell, or nothing to say);
* a fragment is a dream, has an unsupported origin kind, points at no origin, at
  a conversation that does not exist or belongs to another participant, or at an
  experience that does not exist in this instance and Relation;
* a tension stands on no fragment at all;
* an insight has no source tension.

The clause is a strict subset of what the trace would hide and never removes a
row the trace could serve or *retain* under a correction (origins of retained
rows exist and are in scope). Hidden rows produce no count, cursor or flag, so
nothing here is an oracle. Read-only; tables or columns that are missing simply
leave the clause out (the trace then decides alone).
"""
from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Set, Tuple

_TEXT = {"fragments": ("content",), "tensions": ("pole_a_content", "pole_b_content"),
         "insights": ("full_message", "symbol_content", "question_content")}
_EMPTY_LIST = "('', '[]')"


def _columns(conn: sqlite3.Connection, table: str) -> Set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _blank(columns: Set[str], kind: str) -> str:
    names = [name for name in _TEXT[kind] if name in columns]
    if not names:
        return ""
    return " AND (" + " OR ".join(f"TRIM(COALESCE({n}, '')) != ''" for n in names) + ")"


def _fragment_origin(conn: sqlite3.Connection, columns: Set[str],
                     scope: Dict[str, str]) -> Tuple[str, List[Any]]:
    """Origin must exist for this caller: a conversation of the participant, or an experience."""
    branches: List[str] = []
    params: List[Any] = []
    if _columns(conn, "conversations") >= {"id", "user_id"}:
        branches.append(
            "(source_kind = 'conversation' AND source_conversation_id IS NOT NULL AND EXISTS ("
            "SELECT 1 FROM conversations c WHERE c.id = rumination_fragments.source_conversation_id "
            "AND (c.user_id IS NULL OR CAST(c.user_id AS TEXT) = ?)))")
        params.append(str(scope["participant_user_id"]))
    experiences = _columns(conn, "interiority_experiences")
    if {"source_table", "source_id"} <= columns \
            and {"id", "agent_instance", "origin_relation_id"} <= experiences:
        branches.append(
            "(source_kind = 'experience' AND source_table = 'interiority_experiences' "
            "AND source_id IS NOT NULL AND EXISTS (SELECT 1 FROM interiority_experiences e "
            "WHERE e.id = CAST(rumination_fragments.source_id AS INTEGER) "
            "AND e.agent_instance = ? AND e.origin_relation_id = ?))")
        params.extend([scope["agent_instance"], scope["relation_id"]])
    if not branches:
        return " AND 0", []  # no way to prove any origin: nothing can be served
    return " AND (" + " OR ".join(branches) + ")", params


def structural_clause(conn: sqlite3.Connection, kind: str,
                      scope: Dict[str, str]) -> Tuple[str, List[Any]]:
    """``(sql, params)`` to append to the page query (starts with `` AND``)."""
    table = {"fragments": "rumination_fragments", "tensions": "rumination_tensions",
             "insights": "rumination_insights"}[kind]
    columns = _columns(conn, table)
    sql = _blank(columns, kind)
    params: List[Any] = []
    if kind == "fragments":
        sql += " AND COALESCE(source_kind, '') != 'dream'"
        origin_sql, origin_params = _fragment_origin(conn, columns, scope)
        return sql + origin_sql, origin_params
    if kind == "tensions":
        from core.db.phase_source_lineage import INPUT_FRAGMENTS_COLUMN
        empty = (f"COALESCE(pole_a_fragment_ids, '') IN {_EMPTY_LIST} "
                 f"AND COALESCE(pole_b_fragment_ids, '') IN {_EMPTY_LIST}")
        if INPUT_FRAGMENTS_COLUMN in columns:
            empty += f" AND COALESCE({INPUT_FRAGMENTS_COLUMN}, '') IN {_EMPTY_LIST}"
        sql += f" AND NOT ({empty})"
    elif "source_tension_id" in columns:
        sql += " AND source_tension_id IS NOT NULL"
    return sql, params
