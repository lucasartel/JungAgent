"""Decomposicao de escopo de visibilidade em faixas indexadas no SQLite.

Restringe a varredura dos indices ``interiority_experience_tokens`` e
``interiority_experiences`` ao escopo efetivo da consulta (com ou sem
``relation_id``), evitando que o SQLite percorra registros fora do escopo antes
de aplicar o filtro de visibilidade.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

_RE_ORIGIN_CLASS_EQ = re.compile(r"^origin_class\s*=\s*\?$", re.IGNORECASE)
_RE_ORIGIN_CLASS_IN = re.compile(
    r"^origin_class\s+IN\s*\(\s*\?(?:\s*,\s*\?)*\s*\)$", re.IGNORECASE
)
_RE_ORIGIN_REL_EQ = re.compile(r"^origin_relation_id\s*=\s*\?$", re.IGNORECASE)
_RE_UNLINKED_USER_A = re.compile(
    r"^origin_relation_id\s+IS\s+NULL\s+AND\s+user_id\s*=\s*\?$", re.IGNORECASE
)
_RE_UNLINKED_USER_B = re.compile(
    r"^user_id\s*=\s*\?\s+AND\s+origin_relation_id\s+IS\s+NULL$", re.IGNORECASE
)


def _strip_outer_parens(expr: str) -> str:
    text = expr.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        balanced = True
        for idx, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(text) - 1:
                    balanced = False
                    break
        if not balanced or depth != 0:
            break
        text = text[1:-1].strip()
    return text


def _split_top_level_or(expr: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    start = 0
    upper = expr.upper()
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "(":
            depth += 1
            i += 1
        elif ch == ")":
            depth = max(0, depth - 1)
            i += 1
        elif (
            depth == 0
            and upper[i : i + 2] == "OR"
            and (i == 0 or not (upper[i - 1].isalnum() or upper[i - 1] == "_"))
            and (i + 2 == n or not (upper[i + 2].isalnum() or upper[i + 2] == "_"))
        ):
            parts.append(expr[start:i].strip())
            i += 2
            start = i
        else:
            i += 1
    parts.append(expr[start:].strip())
    return parts


def parse_visibility_branches(
    visibility: str, vis_params: Sequence[Any]
) -> Optional[List[Tuple[str, Any]]]:
    """Decompoe clausulas de visibilidade canonicas em ramos indexaveis."""
    cleaned = _strip_outer_parens(str(visibility or ""))
    if not cleaned:
        return None
    branches: List[Tuple[str, Any]] = []
    seen: set[Tuple[str, Any]] = set()
    cursor = 0
    for raw_branch in _split_top_level_or(cleaned):
        clause = _strip_outer_parens(raw_branch)
        if _RE_ORIGIN_CLASS_EQ.match(clause):
            if cursor >= len(vis_params):
                return None
            item = ("origin_class", vis_params[cursor])
            cursor += 1
            if item not in seen:
                seen.add(item)
                branches.append(item)
        elif _RE_ORIGIN_CLASS_IN.match(clause):
            count = clause.count("?")
            if cursor + count > len(vis_params):
                return None
            for val in vis_params[cursor : cursor + count]:
                item = ("origin_class", val)
                if item not in seen:
                    seen.add(item)
                    branches.append(item)
            cursor += count
        elif _RE_ORIGIN_REL_EQ.match(clause):
            if cursor >= len(vis_params):
                return None
            item = ("origin_relation_id", vis_params[cursor])
            cursor += 1
            if item not in seen:
                seen.add(item)
                branches.append(item)
        elif _RE_UNLINKED_USER_A.match(clause) or _RE_UNLINKED_USER_B.match(clause):
            if cursor >= len(vis_params):
                return None
            item = ("unlinked_user", vis_params[cursor])
            cursor += 1
            if item not in seen:
                seen.add(item)
                branches.append(item)
        else:
            return None
    if cursor != len(vis_params) or not branches:
        return None
    return branches


def build_token_streams(
    visibility: str,
    instance: Any,
    vis_params: Sequence[Any],
    *,
    relation_id: Optional[str],
    token: str,
    require_anchor_eligible: bool,
) -> List[Dict[str, Any]]:
    """Constroi streams indexados por faixa de escopo sem varredura fora do escopo."""
    elig_clause = " AND anchor_eligible = 1" if require_anchor_eligible else ""
    branches = parse_visibility_branches(visibility, vis_params)
    streams: List[Dict[str, Any]] = []
    if branches is not None:
        ordered = sorted(
            branches,
            key=lambda b: 0 if b[0] == "origin_relation_id" else 1,
        )
        for kind, val in ordered:
            if kind == "origin_relation_id":
                base_where = (
                    "agent_instance = ? AND origin_relation_id = ? AND token = ?"
                    f"{elig_clause} AND ({visibility})"
                )
                base_params = (instance, val, token, *vis_params)
            elif kind == "origin_class":
                base_where = (
                    "agent_instance = ? AND origin_class = ? AND token = ?"
                    f"{elig_clause} AND ({visibility})"
                )
                base_params = (instance, val, token, *vis_params)
            else:
                base_where = (
                    "agent_instance = ? AND origin_relation_id IS NULL"
                    f" AND user_id = ? AND token = ?{elig_clause}"
                    f" AND ({visibility})"
                )
                base_params = (instance, val, token, *vis_params)
            streams.append(
                {
                    "base_where": base_where,
                    "base_params": base_params,
                    "cursor_id": None,
                    "exhausted": False,
                    "batch_size": 0,
                }
            )
        return streams

    if relation_id:
        for pred, val in (
            ("origin_relation_id = ?", relation_id),
            ("origin_class = ?", "instance_global"),
            ("origin_class = ?", "authorized_aggregate"),
        ):
            streams.append(
                {
                    "base_where": (
                        f"agent_instance = ? AND {pred} AND token = ?"
                        f"{elig_clause} AND ({visibility})"
                    ),
                    "base_params": (instance, val, token, *vis_params),
                    "cursor_id": None,
                    "exhausted": False,
                    "batch_size": 0,
                }
            )
        return streams

    return [
        {
            "base_where": (
                f"agent_instance = ? AND token = ?{elig_clause} AND ({visibility})"
            ),
            "base_params": (instance, token, *vis_params),
            "cursor_id": None,
            "exhausted": False,
            "batch_size": 0,
        }
    ]


def encode_excluded_ids_json(excluded_ids: Sequence[int]) -> Optional[str]:
    """Serializa IDs excluidos em um unico parametro JSON para ``json_each(?)``."""
    unique_ids = sorted({int(item) for item in excluded_ids})
    if not unique_ids:
        return None
    return json.dumps(unique_ids, separators=(",", ":"))


def fetch_recency_experiences_in_scope(
    conn: sqlite3.Connection,
    visibility: str,
    params: Sequence[Any],
    *,
    admitted_state: str,
    excluded_ids: Sequence[int] = (),
    fetch_limit: int,
) -> List[Any]:
    """Busca experiencias recentes usando faixas indexadas e exclusoes em SQL.

    Usa ``json_each(?)`` em um unico parametro (CTE compartilhada entre os
    ramos) para aplicar exclusoes ANTES de ``LIMIT`` mesmo com >500 IDs e sem
    estourar o limite de 999 variaveis SQL do SQLite.
    """
    instance = params[0]
    vis_params = tuple(params[1:])
    excluded_json = encode_excluded_ids_json(excluded_ids)
    branches = parse_visibility_branches(visibility, vis_params)
    if branches is None:
        if excluded_json is None:
            return conn.execute(
                f"""
                SELECT * FROM interiority_experiences
                WHERE agent_instance = ? AND ({visibility}) AND lifecycle_state = ?
                ORDER BY id DESC LIMIT ?
                """,
                (*params, admitted_state, fetch_limit),
            ).fetchall()
        return conn.execute(
            f"""
            SELECT * FROM interiority_experiences
            WHERE agent_instance = ? AND ({visibility}) AND lifecycle_state = ?
              AND id NOT IN (SELECT CAST(value AS INTEGER) FROM json_each(?))
            ORDER BY id DESC LIMIT ?
            """,
            (*params, admitted_state, excluded_json, fetch_limit),
        ).fetchall()

    cte_prefix = ""
    excluded_clause = ""
    query_params: List[Any] = []
    if excluded_json is not None:
        cte_prefix = (
            "WITH excluded_ids(id) AS ("
            "SELECT CAST(value AS INTEGER) FROM json_each(?)"
            ") "
        )
        excluded_clause = " AND id NOT IN (SELECT id FROM excluded_ids)"
        query_params.append(excluded_json)

    subqueries: List[str] = []
    for kind, val in branches:
        if kind == "origin_relation_id":
            pred = "origin_relation_id = ?"
        elif kind == "origin_class":
            pred = "origin_class = ?"
        else:
            pred = "origin_relation_id IS NULL AND user_id = ?"
        subqueries.append(
            "SELECT * FROM ("
            " SELECT * FROM interiority_experiences"
            f" WHERE agent_instance = ? AND {pred} AND lifecycle_state = ?"
            f" AND ({visibility}){excluded_clause}"
            " ORDER BY id DESC LIMIT ?"
            ")"
        )
        query_params.extend(
            [instance, val, admitted_state, *vis_params, fetch_limit]
        )

    if len(subqueries) == 1:
        sql = cte_prefix + subqueries[0]
    else:
        sql = (
            cte_prefix
            + "SELECT * FROM ("
            + " UNION ".join(subqueries)
            + ") ORDER BY id DESC LIMIT ?"
        )
        query_params.append(fetch_limit)
    return conn.execute(sql, query_params).fetchall()


def build_stale_ref_queries(
    visibility: Optional[str],
    params: Sequence[Any],
    *,
    tokens: Optional[Sequence[str]] = None,
) -> List[Tuple[str, Tuple[Any, ...], str, Tuple[Any, ...]]]:
    """Constroi consultas de ``stale = 1`` restritas ao escopo e tokens da busca."""
    token_clause = ""
    token_params: Tuple[Any, ...] = ()
    if tokens is not None:
        unique_tokens = list(dict.fromkeys(str(tok) for tok in tokens if tok))
        if not unique_tokens:
            return []
        placeholders = ",".join("?" for _ in unique_tokens)
        token_clause = (
            " AND EXISTS (SELECT 1 FROM interiority_experience_tokens t"
            f" WHERE t.experience_id = r.experience_id AND t.token IN ({placeholders}))"
        )
        token_params = tuple(unique_tokens)

    select_head = (
        "SELECT r.experience_id, r.anchor_table, r.anchor_row_id,"
        " e.agent_instance, e.user_id, e.origin_relation_id, e.content"
        " FROM interiority_experience_anchor_refs r"
        " JOIN interiority_experiences e ON e.id = r.experience_id"
    )
    if visibility is None:
        return [
            (
                f"SELECT 1 FROM interiority_experience_anchor_refs r WHERE r.stale = 1{token_clause} LIMIT 1",
                token_params,
                f"{select_head} WHERE r.stale = 1{token_clause}",
                token_params,
            )
        ]

    if not params:
        return []
    instance = params[0]
    vis_params = tuple(params[1:])
    branches = parse_visibility_branches(visibility, vis_params)
    if branches is None:
        where_sql = (
            "r.stale = 1 AND r.agent_instance = ?"
            " AND e.agent_instance = ?"
            " AND e.id IN (SELECT id FROM interiority_experiences"
            f" WHERE agent_instance = ? AND ({visibility})){token_clause}"
        )
        query_params = (instance, instance, instance, *vis_params, *token_params)
        return [
            (
                "SELECT 1 FROM interiority_experience_anchor_refs r"
                " JOIN interiority_experiences e ON e.id = r.experience_id"
                f" WHERE {where_sql} LIMIT 1",
                query_params,
                f"{select_head} WHERE {where_sql}",
                query_params,
            )
        ]

    specs: List[Tuple[str, Tuple[Any, ...], str, Tuple[Any, ...]]] = []
    for kind, val in branches:
        if kind == "origin_relation_id":
            r_where = "r.stale = 1 AND r.agent_instance = ? AND r.origin_relation_id = ?"
            r_params: Tuple[Any, ...] = (instance, val)
            p_sql = f"SELECT 1 FROM interiority_experience_anchor_refs r WHERE {r_where}{token_clause} LIMIT 1"
            p_params = (*r_params, *token_params)
            s_sql = f"{select_head} WHERE {r_where} AND e.agent_instance = ? AND e.origin_relation_id = ?{token_clause}"
            s_params = (*r_params, instance, val, *token_params)
        elif kind == "origin_class":
            r_where = "r.stale = 1 AND r.agent_instance = ? AND r.origin_class = ?"
            r_params = (instance, val)
            p_sql = f"SELECT 1 FROM interiority_experience_anchor_refs r WHERE {r_where}{token_clause} LIMIT 1"
            p_params = (*r_params, *token_params)
            s_sql = f"{select_head} WHERE {r_where} AND e.agent_instance = ? AND e.origin_class = ?{token_clause}"
            s_params = (*r_params, instance, val, *token_params)
        else:
            r_where = "r.stale = 1 AND r.agent_instance = ? AND r.origin_relation_id IS NULL"
            r_params = (instance,)
            p_sql = (
                "SELECT 1 FROM interiority_experience_anchor_refs r"
                " JOIN interiority_experiences e ON e.id = r.experience_id"
                f" WHERE {r_where} AND e.user_id = ?{token_clause} LIMIT 1"
            )
            p_params = (*r_params, val, *token_params)
            s_sql = (
                f"{select_head} WHERE {r_where} AND e.agent_instance = ?"
                f" AND e.origin_relation_id IS NULL AND e.user_id = ?{token_clause}"
            )
            s_params = (*r_params, instance, val, *token_params)
        specs.append((p_sql, p_params, s_sql, s_params))
    return specs
