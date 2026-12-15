"""Avaliacao canonica de elegibilidade de ancoras e conflito de polaridade.

Centraliza duas regras compartilhadas entre o indice de busca por foco
(``core/db/interiority_focus_index.py``) e a validacao em tempo de entrega
(``engines/interiority_context.py``):

1. ``has_direct_polarity_conflict`` — detecta contradicao direta de polaridade
   no mesmo sujeito entre uma experiencia e sua conversa de origem;
2. ``authorized_aggregate_sql`` / ``evaluate_anchor_row_valid`` /
   ``sync_stale_anchor_refs`` — mantem a elegibilidade do indice alinhada a
   ``core/db/cognitive_ownership.is_globally_readable`` e a validacao de
   contradicao sem exigir UDFs Python em triggers persistidos no SQLite.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import sys
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from core.db.cognitive_ownership import (
    ANCHOR_PREFIXES,
    PUBLIC_SOURCE_KINDS,
    is_globally_readable,
)
from core.db.cognitive_provenance import AUTHORIZED_AGGREGATE, INSTANCE_GLOBAL
from core.db.db_lock import db_write
from core.db.interiority_focus_scopes import (
    build_stale_ref_queries,
    select_stale_experience_ids,
)

logger = logging.getLogger(__name__)


def has_direct_polarity_conflict(item: str, source: str) -> bool:
    """Detect explicit, same-subject reversals without cross-clause matches."""
    opposites = {
        "paid": "unpaid",
        "unpaid": "paid",
        "complete": "incomplete",
        "incomplete": "complete",
        "accepted": "rejected",
        "rejected": "accepted",
        "active": "revoked",
        "revoked": "active",
        "true": "false",
        "false": "true",
    }

    def proposition(text: str) -> List[Tuple[str, List[str]]]:
        # Preserve the accented copula before accent folding. Otherwise ``é``
        # becomes ``e`` and is mistaken for the clause conjunction.
        normalized = text.casefold().replace("é", "__copula__")
        normalized = unicodedata.normalize("NFKD", normalized)
        normalized = "".join(
            char for char in normalized if not unicodedata.combining(char)
        )
        # A line break separates independent propositions. Preserve it until
        # after clause splitting so facts on adjacent lines cannot share a
        # subject or polarity.
        normalized = re.sub(r"[ \t\r\f\v]+", " ", normalized)
        patterns = (
            (
                "incomplete",
                r"\b(?:incomplet[oa]s?|nao\s+(?:(?:foi|foram|esta|estao)\s+)?(?:concluid[oa]s?|complet[oa]s?))\b",
            ),
            (
                "unpaid",
                r"\b(?:em\s+aberto|pendente|nao\s+(?:(?:foi|foram|esta|estao)\s+)?(?:quitad[oa]s?|pag[oa]s?))\b",
            ),
            ("paid", r"\b(?:quitad[oa]s?|pag[oa]s?)\b"),
            ("complete", r"\b(?:concluid[oa]s?|complet[oa]s?)\b"),
            ("accepted", r"\b(?:aceit[oa]s?|aprovad[oa]s?)\b"),
            ("rejected", r"\b(?:recusad[oa]s?|rejeitad[oa]s?)\b"),
            ("active", r"\bativ[oa]s?\b"),
            ("revoked", r"\b(?:revogad[oa]s?|cancelad[oa]s?)\b"),
            ("true", r"\bverdadeir[oa]s?\b"),
            ("false", r"\bfals[oa]s?\b"),
        )
        found: List[Tuple[str, List[str]]] = []
        for clause in re.split(r"\n+|\s+(?:e|mas|porem)\s+|[.;,!?]", normalized):
            for polarity, pattern in patterns:
                match = re.search(pattern, clause)
                if match:
                    prefix = clause[: match.start()]
                    subject_words = [
                        word
                        for word in re.findall(r"[a-z0-9]+", prefix)
                        if word not in {
                            "o", "a", "os", "as", "um", "uma", "de", "do", "da",
                            "esta", "estao", "foi", "foram", "e", "copula",
                            "nao", "ja", "em", "ainda", "ficou", "segue",
                        }
                    ]
                    # Negation belongs to the polarity predicate, including
                    # auxiliary constructions such as "nao foi aprovado".
                    negated = re.search(r"\bnao\b(?:\s+\w+){0,2}\s*$", prefix)
                    if negated:
                        polarity = opposites.get(polarity, polarity)
                    found.append((polarity, subject_words))
                    break
        return found

    item_facts = proposition(item)
    source_facts = proposition(source)
    for item_polarity, item_subject in item_facts:
        for source_polarity, source_subject in source_facts:
            # Exact normalized subject sets treat an unqualified generic noun
            # as the same entity while keeping distinct qualifiers separate.
            same_subject = bool(item_subject) and item_subject == source_subject
            if same_subject and opposites.get(item_polarity) == source_polarity:
                return True
    return False


def _build_unicode_sql_mirrors() -> Tuple[str, str]:
    r"""Espelha ``str.strip()`` e ``\d`` do Python para expressoes SQLite."""
    ws_cps = [str(cp) for cp in range(sys.maxunicode + 1) if chr(cp).isspace()]
    ws_sql = "char(" + ",".join(ws_cps) + ")"
    digit_re = re.compile(r"^\d$")
    ranges: List[List[int]] = []
    for cp in range(sys.maxunicode + 1):
        if digit_re.match(chr(cp)):
            if not ranges or cp != ranges[-1][1] + 1:
                ranges.append([cp, cp])
            else:
                ranges[-1][1] = cp
    digit_glob = "".join(
        f"{chr(a)}-{chr(b)}" if a != b else chr(a) for a, b in ranges
    )
    return ws_sql, digit_glob


_UNICODE_WS_SQL, _UNICODE_DIGIT_GLOB = _build_unicode_sql_mirrors()


def authorized_aggregate_sql(cols: set[str], *, alias: str) -> str:
    """Expressao SQL equivalente a ``is_globally_readable`` para ``authorized_aggregate``."""
    if "source_kind" not in cols or "source_refs_json" not in cols:
        return "0"
    allowed_kinds = ", ".join(
        f"'{kind}'" for kind in sorted(PUBLIC_SOURCE_KINDS)
    )
    trimmed_ref = f"TRIM(anchor_ref.value, {_UNICODE_WS_SQL})"
    prefix_ok = " OR ".join(
        f"{trimmed_ref} GLOB '{name}#*'" for name in ANCHOR_PREFIXES
    )
    refs_col = f"{alias}.source_refs_json"
    refs_ok = (
        f"(CASE WHEN typeof({refs_col}) = 'text' AND json_valid({refs_col}) THEN"
        f" CASE WHEN json_type({refs_col}) = 'array' THEN"
        f" EXISTS (SELECT 1 FROM json_each({refs_col}) AS anchor_ref"
        " WHERE typeof(anchor_ref.value) = 'text'"
        f" AND {trimmed_ref} != ''"
        f" AND instr({trimmed_ref}, char(0)) = 0"
        f" AND ({prefix_ok})"
        f" AND {trimmed_ref} GLOB '*#[{_UNICODE_DIGIT_GLOB}]*'"
        f" AND NOT {trimmed_ref} GLOB '*#*[^{_UNICODE_DIGIT_GLOB}]*')"
        " ELSE 0 END ELSE 0 END)"
    )
    parts = [
        f"TRIM(COALESCE(e.agent_instance, ''), {_UNICODE_WS_SQL}) != ''",
        f"TRIM(COALESCE({alias}.source_kind, ''), {_UNICODE_WS_SQL}) IN ({allowed_kinds})",
        refs_ok,
    ]
    if "provenance_json" in cols:
        prov = f"{alias}.provenance_json"
        parts.append(
            f"(CASE WHEN {prov} IS NULL OR {prov} = '' THEN 1"
            f" WHEN typeof({prov}) = 'text' AND json_valid({prov}) THEN"
            f" CASE WHEN json_type({prov}) = 'object' THEN"
            " COALESCE((SELECT CASE"
            " WHEN j.type = 'false' THEN 1"
            " WHEN j.type = 'integer' AND j.value = 0 THEN 1"
            " ELSE 0 END"
            f" FROM json_each({prov}) AS j"
            " WHERE j.key = 'private_derived'"
            " ORDER BY j.id DESC LIMIT 1), 1)"
            " ELSE 0 END ELSE 0 END)"
        )
    return "(" + " AND ".join(parts) + ")"


def anchor_valid_sql(
    table: str,
    cols: set[str],
    *,
    alias: str,
    has_corrections: bool,
) -> str:
    """Expressao SQL equivalente a ``_anchor_verdict`` para a tabela de ancora."""
    if table == "interiority_mcp_host_anchors":
        return (
            f"CAST({alias}.agent_instance AS TEXT) = e.agent_instance"
            " AND e.origin_relation_id IS NOT NULL AND e.origin_relation_id != ''"
            f" AND CAST({alias}.origin_relation_id AS TEXT) = e.origin_relation_id"
            f" AND CAST({alias}.participant_user_id AS TEXT) = e.user_id"
            f" AND {alias}.origin_class = 'relation_private'"
        )
    if table == "interiority_experiences":
        parts = [
            f"CAST({alias}.agent_instance AS TEXT) = e.agent_instance",
            "e.origin_relation_id IS NOT NULL AND e.origin_relation_id != ''",
            f"CAST({alias}.origin_relation_id AS TEXT) = e.origin_relation_id",
            f"{alias}.lifecycle_state = 'admitted'",
        ]
        if "origin_quarantined" in cols:
            parts.append(f"COALESCE({alias}.origin_quarantined, 0) = 0")
        if has_corrections:
            parts.append(
                "NOT EXISTS ("
                " SELECT 1 FROM derived_correction_impacts dci"
                " WHERE dci.agent_instance = e.agent_instance"
                " AND COALESCE(dci.origin_relation_id, '') = COALESCE(e.origin_relation_id, '')"
                " AND dci.record_kind = 'experience'"
                f" AND dci.record_id = {alias}.id"
                " AND dci.state IN ('pending', 'retracted')"
                ")"
            )
        return " AND ".join(parts)

    has_inst = "agent_instance" in cols
    has_quar = "origin_quarantined" in cols
    rel_col = (
        "origin_relation_id"
        if "origin_relation_id" in cols
        else ("relation_id" if "relation_id" in cols else None)
    )
    has_class = "origin_class" in cols

    parts: List[str] = []
    if has_inst:
        parts.append(
            f"({alias}.agent_instance IS NULL"
            f" OR CAST({alias}.agent_instance AS TEXT) = e.agent_instance)"
        )
        inst_ok = (
            f"({alias}.agent_instance IS NOT NULL"
            f" AND CAST({alias}.agent_instance AS TEXT) = e.agent_instance)"
        )
    else:
        inst_ok = "0"
    if has_quar:
        parts.append(f"COALESCE({alias}.origin_quarantined, 0) = 0")
    if has_class:
        agg_ok = authorized_aggregate_sql(cols, alias=alias)
        no_rel_valid = (
            f"(({alias}.origin_class = 'instance_global' AND {inst_ok})"
            f" OR ({alias}.origin_class = 'authorized_aggregate' AND ({agg_ok})))"
        )
    else:
        no_rel_valid = inst_ok
    if rel_col:
        rel_present = (
            f"({alias}.{rel_col} IS NOT NULL"
            f" AND CAST({alias}.{rel_col} AS TEXT) != '')"
        )
        rel_match = (
            "((e.origin_relation_id IS NULL OR e.origin_relation_id = '')"
            f" OR CAST({alias}.{rel_col} AS TEXT) = e.origin_relation_id)"
        )
        parts.append(
            f"(CASE WHEN {rel_present} THEN ({rel_match}) ELSE ({no_rel_valid}) END)"
        )
    else:
        parts.append(f"({no_rel_valid})")
    return " AND ".join(parts)


def _fetch_row_dict(
    cursor: sqlite3.Cursor, sql: str, params: Tuple[Any, ...]
) -> Optional[Dict[str, Any]]:
    row = cursor.execute(sql, params).fetchone()
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return dict(row)
    cols = [col[0] for col in (cursor.description or ())]
    return dict(zip(cols, row))


def evaluate_anchor_row_valid(
    cursor: sqlite3.Cursor,
    *,
    exp_row: Dict[str, Any],
    table: str,
    row_id: int,
    has_corrections: bool,
) -> int:
    """Avalia uma ancora contra a experiencia pelas regras canonicas vigentes."""
    data = _fetch_row_dict(cursor, f"SELECT * FROM {table} WHERE id = ?", (int(row_id),))
    if data is None:
        return 0
    e_instance = str(exp_row.get("agent_instance") or "")
    e_user = str(exp_row.get("user_id") or "")
    e_relation = exp_row.get("origin_relation_id")
    e_relation_str = str(e_relation or "")

    if table == "interiority_mcp_host_anchors":
        return (
            1
            if (
                str(data.get("agent_instance") or "") == e_instance
                and bool(e_relation_str)
                and str(data.get("origin_relation_id") or "") == e_relation_str
                and str(data.get("participant_user_id") or "") == e_user
                and str(data.get("origin_class") or "") == "relation_private"
            )
            else 0
        )

    if table == "interiority_experiences":
        if (
            str(data.get("agent_instance") or "") != e_instance
            or not e_relation_str
            or str(data.get("origin_relation_id") or "") != e_relation_str
            or str(data.get("lifecycle_state") or "") != "admitted"
        ):
            return 0
        if "origin_quarantined" in data and int(data.get("origin_quarantined") or 0):
            return 0
        if has_corrections:
            blocked = cursor.execute(
                "SELECT 1 FROM derived_correction_impacts"
                " WHERE agent_instance = ?"
                " AND COALESCE(origin_relation_id, '') = COALESCE(?, '')"
                " AND record_kind = 'experience'"
                " AND record_id = ?"
                " AND state IN ('pending', 'retracted')"
                " LIMIT 1",
                (e_instance, e_relation_str, int(row_id)),
            ).fetchone()
            if blocked is not None:
                return 0
        return 1

    if "agent_instance" in data:
        anchor_inst = data.get("agent_instance")
        if anchor_inst is not None and str(anchor_inst) != e_instance:
            return 0
        inst_ok = anchor_inst is not None and str(anchor_inst) == e_instance
    else:
        inst_ok = False

    if "origin_quarantined" in data and int(data.get("origin_quarantined") or 0):
        return 0

    rel_col = (
        "origin_relation_id"
        if "origin_relation_id" in data
        else ("relation_id" if "relation_id" in data else None)
    )
    anchor_rel = data.get(rel_col) if rel_col else None
    if anchor_rel:
        if e_relation_str and str(anchor_rel) != e_relation_str:
            return 0
    elif "origin_class" in data:
        origin_class = str(data.get("origin_class") or "")
        if origin_class == INSTANCE_GLOBAL:
            if not inst_ok:
                return 0
        elif origin_class == AUTHORIZED_AGGREGATE:
            try:
                if not is_globally_readable(data, agent_instance=e_instance):
                    return 0
            except (TypeError, ValueError) as exc:
                logger.warning(
                    "interiority_anchor_eval: metadado invalido table=%s id=%s motivo=%s",
                    table,
                    row_id,
                    exc,
                )
                return 0
        else:
            return 0
    else:
        if not inst_ok:
            return 0

    if table == "conversations":
        exp_content = str(exp_row.get("content") or "")
        for col in ("user_input", "ai_response"):
            if col in data and has_direct_polarity_conflict(
                exp_content, str(data.get(col) or "")
            ):
                return 0
    return 1


def _reconcile_stale_rows(
    conn: sqlite3.Connection,
    query_groups: Sequence[Sequence[Tuple[str, Tuple[Any, ...], str, Tuple[Any, ...]]]],
    *,
    max_experiences: Optional[int] = None,
) -> None:
    cursor = conn.cursor()
    selected_ids = select_stale_experience_ids(cursor, query_groups, max_experiences=max_experiences)
    if not selected_ids:
        return
    tables = {str(r[0]) for r in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    has_corrections = "derived_correction_impacts" in tables
    updates: List[Tuple[int, str, int, int]] = []
    for start in range(0, len(selected_ids), 500):
        chunk = selected_ids[start : start + 500]
        ph = ",".join("?" for _ in chunk)
        rows = cursor.execute(
            "SELECT r.experience_id, r.anchor_table, r.anchor_row_id,"
            " e.agent_instance, e.user_id, e.origin_relation_id, e.content"
            " FROM interiority_experience_anchor_refs r"
            " JOIN interiority_experiences e ON e.id = r.experience_id"
            f" WHERE r.stale = 1 AND r.experience_id IN ({ph})",
            chunk,
        ).fetchall()
        for row in rows:
            exp_id, table, row_id = int(row[0]), str(row[1]), int(row[2])
            exp_row = {"id": exp_id, "agent_instance": row[3], "user_id": row[4], "origin_relation_id": row[5], "content": row[6]}
            valid = evaluate_anchor_row_valid(cursor, exp_row=exp_row, table=table, row_id=row_id, has_corrections=has_corrections) if table in tables else 0
            updates.append((valid, table, row_id, exp_id))
    if updates:
        cursor.executemany(
            "UPDATE interiority_experience_anchor_refs SET valid = ?, stale = 0"
            " WHERE anchor_table = ? AND anchor_row_id = ? AND experience_id = ?",
            updates,
        )
    cursor.executemany(
        "UPDATE interiority_experience_tokens"
        " SET anchor_eligible = CASE WHEN EXISTS ("
        " SELECT 1 FROM interiority_experience_anchor_refs r"
        " WHERE r.experience_id = interiority_experience_tokens.experience_id"
        " AND (r.valid = 0 OR r.stale = 1)"
        " ) THEN 0 ELSE 1 END,"
        " anchor_stale = CASE WHEN EXISTS ("
        " SELECT 1 FROM interiority_experience_anchor_refs r"
        " WHERE r.experience_id = interiority_experience_tokens.experience_id"
        " AND r.stale = 1"
        " ) THEN 1 ELSE 0 END WHERE experience_id = ?",
        [(exp_id,) for exp_id in sorted(selected_ids)],
    )


def sync_stale_anchor_refs(
    db_or_conn: Any,
    *,
    visibility: Optional[str] = None,
    params: Sequence[Any] = (),
    tokens: Optional[Sequence[str]] = None,
    max_experiences: Optional[int] = None,
) -> bool:
    """Reconcilia referencias ``stale = 1`` no escopo/tokens sob teto opcional."""
    query_groups = build_stale_ref_queries(visibility, params, tokens=tokens)
    if not query_groups:
        return True
    has_db = hasattr(db_or_conn, "conn")
    conn = db_or_conn.conn if has_db else db_or_conn
    has_pending = any(
        conn.execute(p_sql, p_params).fetchone() is not None
        for group in query_groups
        for p_sql, p_params, _, _ in group
    )
    if not has_pending:
        return True
    try:
        if has_db:
            with db_write(db_or_conn):
                _reconcile_stale_rows(
                    db_or_conn.conn, query_groups, max_experiences=max_experiences
                )
        else:
            was_in_tx = bool(getattr(conn, "in_transaction", False))
            _reconcile_stale_rows(
                conn, query_groups, max_experiences=max_experiences
            )
            if not was_in_tx and getattr(conn, "in_transaction", False):
                conn.commit()
        return True
    except sqlite3.OperationalError as exc:
        if "readonly" in str(exc).lower():
            logger.warning(
                "interiority_anchor_eval: conexao somente leitura impediu reconciliacao de ancoras stale: %s",
                exc,
            )
            return False
        raise
