"""Elegibilidade estrutural de ancoras para o indice de busca por foco.

Mantem a tabela reversa ``interiority_experience_anchor_refs`` e triggers
SQLite sobre as tabelas canonicas de ancora para atualizar
``interiority_experience_tokens.anchor_eligible`` no momento da revogacao ou
reautorizacao, evitando que texto retido ocupe orcamento sob tetos ativos.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.db.cognitive_provenance import normalize_source_refs
from core.db.interiority_anchor_eval import (
    anchor_valid_sql,
    evaluate_anchor_row_valid,
    sync_stale_anchor_refs,
)
from core.db.interiority_polarity_sql import (
    ANCHOR_POLARITY_MIGRATION_NAME,
    build_conversation_polarity_trigger_sql,
    encode_polarity_claims_json,
    ensure_polarity_claims_backfilled,
)
from core.db.knowledge_question_anchors import _ANCHOR_TABLES

ANCHOR_ELIGIBILITY_INDEX_NAME = "experience_anchor_refs_v3"
ANCHOR_STALE_MIGRATION_NAME = "experience_tokens_anchor_stale_v2"
ANCHOR_STALE_TOKEN_SQL = (
    "CASE WHEN EXISTS ("
    " SELECT 1 FROM interiority_experience_anchor_refs r"
    " WHERE r.experience_id = interiority_experience_tokens.experience_id"
    " AND r.stale = 1"
    " ) THEN CASE WHEN EXISTS ("
    " SELECT 1 FROM interiority_experience_anchor_refs r"
    " WHERE r.experience_id = interiority_experience_tokens.experience_id"
    " AND r.valid = 0"
    " ) THEN 2 ELSE 1 END ELSE 0 END"
)

ANCHOR_REFS_STATEMENT = (
    "CREATE TABLE IF NOT EXISTS interiority_experience_anchor_refs ("
    " experience_id INTEGER NOT NULL REFERENCES interiority_experiences(id),"
    " agent_instance TEXT,"
    " origin_relation_id TEXT,"
    " origin_class TEXT,"
    " anchor_table TEXT NOT NULL,"
    " anchor_row_id INTEGER NOT NULL,"
    " valid INTEGER NOT NULL DEFAULT 1,"
    " stale INTEGER NOT NULL DEFAULT 0,"
    " polarity_claims_json TEXT,"
    " PRIMARY KEY (anchor_table, anchor_row_id, experience_id))"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _existing_tables(cursor: sqlite3.Cursor) -> set[str]:
    return {
        str(row[0])
        for row in cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }


def _table_columns(cursor: sqlite3.Cursor, table: str) -> set[str]:
    return {
        str(row[1])
        for row in cursor.execute(f"PRAGMA table_info({table})").fetchall()
    }


def _sync_trigger(
    cursor: sqlite3.Cursor,
    existing_triggers: Dict[str, str],
    name: str,
    sql: str,
) -> None:
    desired = sql.strip()
    if existing_triggers.get(name) == desired:
        return
    cursor.execute(f"DROP TRIGGER IF EXISTS {name}")
    cursor.execute(desired)


def _ensure_anchor_triggers(cursor: sqlite3.Cursor) -> None:
    tables = _existing_tables(cursor)
    has_corrections = "derived_correction_impacts" in tables
    existing_triggers = {
        str(row[0]): str(row[1] or "").strip()
        for row in cursor.execute(
            "SELECT name, sql FROM sqlite_master"
            " WHERE type='trigger' AND name LIKE 'trg_int_anc_%'"
        ).fetchall()
    }
    for table in sorted(set(_ANCHOR_TABLES.values())):
        if table not in tables:
            continue
        cols = _table_columns(cursor, table)
        if "id" not in cols:
            continue
        stale_tok_expr = ANCHOR_STALE_TOKEN_SQL
        del_name = f"trg_int_anc_del_{table}"
        del_sql = (
            f"CREATE TRIGGER {del_name} AFTER DELETE ON {table} BEGIN"
            " UPDATE interiority_experience_anchor_refs SET valid = 0, stale = 0"
            f" WHERE anchor_table = '{table}' AND anchor_row_id = OLD.id;"
            f" UPDATE interiority_experience_tokens SET anchor_eligible = 0, anchor_stale = {stale_tok_expr}"
            " WHERE experience_id IN ("
            " SELECT experience_id FROM interiority_experience_anchor_refs"
            f" WHERE anchor_table = '{table}' AND anchor_row_id = OLD.id"
            " ); END"
        )
        _sync_trigger(cursor, existing_triggers, del_name, del_sql)

        if table == "interiority_mcp_host_anchors":
            watch_candidates = (
                "agent_instance", "origin_relation_id",
                "participant_user_id", "origin_class",
            )
        elif table == "interiority_experiences":
            watch_candidates = (
                "agent_instance", "origin_relation_id",
                "lifecycle_state", "origin_quarantined",
            )
        else:
            watch_candidates = (
                "agent_instance", "origin_relation_id", "relation_id",
                "origin_quarantined", "origin_class",
                "source_kind", "source_refs_json", "provenance_json",
                "user_input", "ai_response",
            )
        watch_cols = [col for col in watch_candidates if col in cols]
        if not watch_cols:
            continue
        valid_expr = anchor_valid_sql(
            table, cols, alias="NEW", has_corrections=has_corrections
        )
        upd_name = f"trg_int_anc_upd_{table}"
        if table == "conversations" and (
            "user_input" in cols or "ai_response" in cols
        ):
            struct_exists = (
                "EXISTS (SELECT 1 FROM interiority_experiences e"
                " WHERE e.id = interiority_experience_anchor_refs.experience_id"
                f" AND ({valid_expr}))"
            )
            conv_valid_sql, conv_stale_sql = build_conversation_polarity_trigger_sql(
                cols, struct_exists=struct_exists
            )
            upd_sql = (
                f"CREATE TRIGGER {upd_name}"
                f" AFTER UPDATE OF {', '.join(watch_cols)} ON {table} BEGIN"
                " UPDATE interiority_experience_anchor_refs"
                f" SET valid = {conv_valid_sql},"
                f" stale = {conv_stale_sql}"
                f" WHERE anchor_table = '{table}' AND anchor_row_id = NEW.id;"
                " UPDATE interiority_experience_tokens"
                " SET anchor_eligible = CASE WHEN EXISTS ("
                " SELECT 1 FROM interiority_experience_anchor_refs r"
                " WHERE r.experience_id = interiority_experience_tokens.experience_id"
                " AND (r.valid = 0 OR r.stale = 1)"
                " ) THEN 0 ELSE 1 END,"
                f" anchor_stale = {stale_tok_expr}"
                " WHERE experience_id IN ("
                " SELECT experience_id FROM interiority_experience_anchor_refs"
                f" WHERE anchor_table = '{table}' AND anchor_row_id = NEW.id"
                " ); END"
            )
        else:
            upd_sql = (
                f"CREATE TRIGGER {upd_name}"
                f" AFTER UPDATE OF {', '.join(watch_cols)} ON {table} BEGIN"
                " UPDATE interiority_experience_anchor_refs SET valid = CASE WHEN EXISTS ("
                " SELECT 1 FROM interiority_experiences e"
                " WHERE e.id = interiority_experience_anchor_refs.experience_id"
                f" AND ({valid_expr})"
                " ) THEN 1 ELSE 0 END, stale = 0"
                f" WHERE anchor_table = '{table}' AND anchor_row_id = NEW.id;"
                " UPDATE interiority_experience_tokens SET anchor_eligible = CASE WHEN EXISTS ("
                " SELECT 1 FROM interiority_experience_anchor_refs r"
                " WHERE r.experience_id = interiority_experience_tokens.experience_id"
                " AND (r.valid = 0 OR r.stale = 1)"
                " ) THEN 0 ELSE 1 END,"
                f" anchor_stale = {stale_tok_expr}"
                " WHERE experience_id IN ("
                " SELECT experience_id FROM interiority_experience_anchor_refs"
                f" WHERE anchor_table = '{table}' AND anchor_row_id = NEW.id"
                " ); END"
            )
        _sync_trigger(cursor, existing_triggers, upd_name, upd_sql)

    if has_corrections and "interiority_experiences" in tables:
        exp_cols = _table_columns(cursor, "interiority_experiences")
        exp_valid_expr = anchor_valid_sql(
            "interiority_experiences", exp_cols, alias="a", has_corrections=True
        )
        for suffix, event, ref_row in (
            ("ins", "AFTER INSERT", "NEW"),
            ("upd", "AFTER UPDATE OF state", "NEW"),
            ("del", "AFTER DELETE", "OLD"),
        ):
            name = f"trg_int_anc_corr_{suffix}"
            sql = (
                f"CREATE TRIGGER {name} {event} ON derived_correction_impacts"
                f" WHEN {ref_row}.record_kind = 'experience' BEGIN"
                " UPDATE interiority_experience_anchor_refs SET valid = CASE WHEN EXISTS ("
                " SELECT 1 FROM interiority_experiences e"
                " JOIN interiority_experiences a"
                " ON a.id = interiority_experience_anchor_refs.anchor_row_id"
                " WHERE e.id = interiority_experience_anchor_refs.experience_id"
                f" AND ({exp_valid_expr})"
                " ) THEN 1 ELSE 0 END, stale = 0"
                " WHERE anchor_table = 'interiority_experiences'"
                f" AND anchor_row_id = {ref_row}.record_id;"
                " UPDATE interiority_experience_tokens SET anchor_eligible = CASE WHEN EXISTS ("
                " SELECT 1 FROM interiority_experience_anchor_refs r"
                " WHERE r.experience_id = interiority_experience_tokens.experience_id"
                " AND (r.valid = 0 OR r.stale = 1)"
                " ) THEN 0 ELSE 1 END,"
                f" anchor_stale = {ANCHOR_STALE_TOKEN_SQL}"
                " WHERE experience_id IN ("
                " SELECT experience_id FROM interiority_experience_anchor_refs"
                " WHERE anchor_table = 'interiority_experiences'"
                f" AND anchor_row_id = {ref_row}.record_id"
                " ); END"
            )
            _sync_trigger(cursor, existing_triggers, name, sql)


def ensure_focus_index_schema(cursor: sqlite3.Cursor) -> None:
    """Cria tabela reversa de ancoras, coluna ``anchor_eligible``, indices e triggers."""
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS interiority_index_state ("
        " index_name TEXT PRIMARY KEY,"
        " last_experience_id INTEGER NOT NULL DEFAULT 0,"
        " completed INTEGER NOT NULL DEFAULT 0,"
        " updated_at DATETIME NOT NULL)"
    )
    cursor.execute(ANCHOR_REFS_STATEMENT)
    ref_cols = _table_columns(cursor, "interiority_experience_anchor_refs")
    if "stale" not in ref_cols:
        cursor.execute(
            "ALTER TABLE interiority_experience_anchor_refs"
            " ADD COLUMN stale INTEGER NOT NULL DEFAULT 0"
        )
    if "polarity_claims_json" not in ref_cols:
        cursor.execute(
            "ALTER TABLE interiority_experience_anchor_refs"
            " ADD COLUMN polarity_claims_json TEXT"
        )
    added_scope = False
    for scope_col in ("agent_instance", "origin_class"):
        if scope_col not in ref_cols:
            cursor.execute(
                "ALTER TABLE interiority_experience_anchor_refs"
                f" ADD COLUMN {scope_col} TEXT"
            )
            added_scope = True
    if added_scope:
        cursor.execute(
            "UPDATE interiority_experience_anchor_refs"
            " SET agent_instance = COALESCE(agent_instance, ("
            "  SELECT e.agent_instance FROM interiority_experiences e"
            "  WHERE e.id = interiority_experience_anchor_refs.experience_id"
            " )),"
            " origin_class = COALESCE(origin_class, ("
            "  SELECT e.origin_class FROM interiority_experiences e"
            "  WHERE e.id = interiority_experience_anchor_refs.experience_id"
            " ))"
            " WHERE agent_instance IS NULL OR origin_class IS NULL"
        )
    tok_cols = _table_columns(cursor, "interiority_experience_tokens")
    if "anchor_eligible" not in tok_cols:
        cursor.execute(
            "ALTER TABLE interiority_experience_tokens"
            " ADD COLUMN anchor_eligible INTEGER NOT NULL DEFAULT 1"
        )
    if "anchor_stale" not in tok_cols:
        cursor.execute(
            "ALTER TABLE interiority_experience_tokens"
            " ADD COLUMN anchor_stale INTEGER NOT NULL DEFAULT 0"
        )
    for ddl in (
        "idx_interiority_exp_anchor_refs_exp ON interiority_experience_anchor_refs(experience_id, valid)",
        "idx_interiority_exp_anchor_refs_stale ON interiority_experience_anchor_refs(experience_id) WHERE stale = 1",
        "idx_interiority_exp_anchor_refs_inst_rel_stale ON interiority_experience_anchor_refs(agent_instance, origin_relation_id, experience_id) WHERE stale = 1",
        "idx_interiority_exp_anchor_refs_inst_class_stale ON interiority_experience_anchor_refs(agent_instance, origin_class, experience_id) WHERE stale = 1",
        "idx_interiority_exp_anchor_refs_erase ON interiority_experience_anchor_refs(origin_relation_id)",
        "idx_interiority_exp_tokens_unlinked ON interiority_experience_tokens(agent_instance, user_id, token, experience_id DESC, origin_class, origin_relation_id) WHERE origin_relation_id IS NULL",
        "idx_interiority_exp_tokens_rel_elig ON interiority_experience_tokens(agent_instance, origin_relation_id, token, experience_id DESC, origin_class, user_id) WHERE anchor_eligible = 1",
        "idx_interiority_exp_tokens_class_elig ON interiority_experience_tokens(agent_instance, origin_class, token, experience_id DESC, origin_relation_id, user_id) WHERE anchor_eligible = 1",
        "idx_interiority_exp_tokens_unlinked_elig ON interiority_experience_tokens(agent_instance, user_id, token, experience_id DESC, origin_class, origin_relation_id) WHERE origin_relation_id IS NULL AND anchor_eligible = 1",
        "idx_interiority_exp_tokens_scope_elig ON interiority_experience_tokens(agent_instance, token, experience_id DESC, origin_relation_id, origin_class, user_id) WHERE anchor_eligible = 1",
        "idx_interiority_exp_tokens_rel_stale_v2 ON interiority_experience_tokens(agent_instance, origin_relation_id, token, anchor_stale, experience_id DESC) WHERE anchor_stale > 0",
        "idx_interiority_exp_tokens_class_stale_v2 ON interiority_experience_tokens(agent_instance, origin_class, token, anchor_stale, experience_id DESC) WHERE anchor_stale > 0",
        "idx_interiority_exp_tokens_unlinked_stale_v2 ON interiority_experience_tokens(agent_instance, user_id, token, anchor_stale, experience_id DESC, origin_relation_id) WHERE origin_relation_id IS NULL AND anchor_stale > 0",
        "idx_interiority_exp_tokens_scope_stale_v2 ON interiority_experience_tokens(agent_instance, token, anchor_stale, experience_id DESC, origin_relation_id, origin_class, user_id) WHERE anchor_stale > 0",
        "idx_interiority_exp_tokens_tok_stale_v2 ON interiority_experience_tokens(token, anchor_stale, experience_id DESC) WHERE anchor_stale > 0",
        "idx_interiority_experiences_rel_id ON interiority_experiences(agent_instance, origin_relation_id, lifecycle_state, id DESC)",
        "idx_interiority_experiences_class_id ON interiority_experiences(agent_instance, origin_class, lifecycle_state, id DESC)",
        "idx_interiority_experiences_unlinked_id ON interiority_experiences(agent_instance, user_id, lifecycle_state, id DESC) WHERE origin_relation_id IS NULL",
    ):
        cursor.execute(f"CREATE INDEX IF NOT EXISTS {ddl}")
    _ensure_anchor_triggers(cursor)
    stale_state = cursor.execute(
        "SELECT completed FROM interiority_index_state WHERE index_name = ?",
        (ANCHOR_STALE_MIGRATION_NAME,),
    ).fetchone()
    if stale_state is None or int(stale_state[0]) != 1:
        for suffix in ("rel", "class", "unlinked", "scope", "tok"):
            cursor.execute(f"DROP INDEX IF EXISTS idx_interiority_exp_tokens_{suffix}_stale")
        cursor.execute(
            "UPDATE interiority_experience_tokens"
            " SET anchor_stale = CASE WHEN EXISTS ("
            "  SELECT 1 FROM interiority_experience_anchor_refs r"
            "  WHERE r.experience_id = interiority_experience_tokens.experience_id"
            "  AND r.valid = 0"
            " ) THEN 2 ELSE 1 END, anchor_eligible = 0"
            " WHERE experience_id IN ("
            "  SELECT DISTINCT experience_id FROM interiority_experience_anchor_refs"
            "  WHERE stale = 1"
            " )"
        )
        cursor.execute(
            "INSERT OR REPLACE INTO interiority_index_state"
            " (index_name, last_experience_id, completed, updated_at)"
            " VALUES (?, 0, 1, ?)",
            (ANCHOR_STALE_MIGRATION_NAME, _now_iso()),
        )
    ensure_polarity_claims_backfilled(cursor, now_iso=_now_iso())


def index_experience_anchor_refs(
    cursor: sqlite3.Cursor,
    *,
    experience_id: int,
    origin_relation_id: Optional[str],
    source_refs: Sequence[str],
    exp_row: Optional[Dict[str, Any]] = None,
    tables_cache: Optional[set[str]] = None,
    cols_cache: Optional[Dict[str, set[str]]] = None,
) -> int:
    """Registra ancoras da experiencia e devolve ``anchor_eligible`` (1 ou 0)."""
    refs = normalize_source_refs(source_refs)
    if not refs:
        return 0
    if exp_row is None:
        loaded = cursor.execute(
            "SELECT id, agent_instance, user_id, origin_relation_id, origin_class, content"
            " FROM interiority_experiences WHERE id = ?",
            (int(experience_id),),
        ).fetchone()
        if loaded is None:
            return 0
        exp_row = {
            "id": int(loaded[0]),
            "agent_instance": loaded[1],
            "user_id": loaded[2],
            "origin_relation_id": loaded[3],
            "origin_class": loaded[4],
            "content": loaded[5],
        }
    tables = tables_cache if tables_cache is not None else _existing_tables(cursor)
    has_corrections = "derived_correction_impacts" in tables
    all_valid = True
    rows_to_insert: List[Tuple[int, Optional[str], Optional[str], Optional[str], str, int, int, int, Optional[str]]] = []
    exp_inst = str(exp_row.get("agent_instance") or "") or None
    exp_class = str(exp_row.get("origin_class") or "") or None
    conv_claims_json: Optional[str] = None
    for ref in refs:
        prefix, _, raw_id = ref.rpartition("#")
        table = _ANCHOR_TABLES.get(prefix)
        try:
            row_id = int(raw_id)
        except ValueError:
            all_valid = False
            continue
        if table is None:
            all_valid = False
            continue
        valid = 0
        if table in tables:
            if cols_cache is not None and table in cols_cache:
                cols = cols_cache[table]
            else:
                cols = _table_columns(cursor, table)
                if cols_cache is not None:
                    cols_cache[table] = cols
            if "id" in cols:
                valid = evaluate_anchor_row_valid(
                    cursor,
                    exp_row=exp_row,
                    table=table,
                    row_id=row_id,
                    has_corrections=has_corrections,
                )
        if valid == 0:
            all_valid = False
        claims_val: Optional[str] = None
        if table == "conversations":
            if conv_claims_json is None:
                conv_claims_json = encode_polarity_claims_json(str(exp_row.get("content") or ""))
            claims_val = conv_claims_json
        rows_to_insert.append(
            (int(experience_id), exp_inst, origin_relation_id, exp_class, table, row_id, valid, 0, claims_val)
        )
    if rows_to_insert:
        cursor.executemany(
            "INSERT OR REPLACE INTO interiority_experience_anchor_refs"
            " (experience_id, agent_instance, origin_relation_id, origin_class,"
            "  anchor_table, anchor_row_id, valid, stale, polarity_claims_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows_to_insert,
        )
    return 1 if all_valid else 0


def backfill_experience_anchor_refs(
    conn: sqlite3.Connection,
    *,
    admitted_state: str,
    batch_size: int = 200,
) -> None:
    """Migra ancoras e ``anchor_eligible`` em lotes retomaveis para bancos existentes."""
    step = max(1, int(batch_size))
    cursor = conn.cursor()
    state_row = cursor.execute(
        "SELECT last_experience_id, completed FROM interiority_index_state"
        " WHERE index_name = ?",
        (ANCHOR_ELIGIBILITY_INDEX_NAME,),
    ).fetchone()
    if state_row is not None and int(state_row[1]) == 1:
        return
    last_id = int(state_row[0]) if state_row is not None else 0
    tables_cache = _existing_tables(cursor)
    cols_cache: Dict[str, set[str]] = {}
    while True:
        rows = cursor.execute(
            "SELECT id, agent_instance, user_id, origin_relation_id, origin_class, content, source_refs_json"
            " FROM interiority_experiences"
            " WHERE lifecycle_state = ? AND id > ?"
            " ORDER BY id ASC LIMIT ?",
            (admitted_state, last_id, step),
        ).fetchall()
        try:
            batch_last_id = last_id
            for existing in rows:
                exp_id = int(existing[0])
                refs = json.loads(existing[6] or "[]")
                exp_row = {
                    "id": exp_id,
                    "agent_instance": existing[1],
                    "user_id": existing[2],
                    "origin_relation_id": existing[3],
                    "origin_class": existing[4],
                    "content": existing[5],
                }
                eligible = index_experience_anchor_refs(
                    cursor,
                    experience_id=exp_id,
                    origin_relation_id=existing[3],
                    source_refs=refs,
                    exp_row=exp_row,
                    tables_cache=tables_cache,
                    cols_cache=cols_cache,
                )
                cursor.execute(
                    "UPDATE interiority_experience_tokens"
                    " SET anchor_eligible = ?, anchor_stale = 0 WHERE experience_id = ?",
                    (eligible, exp_id),
                )
                batch_last_id = exp_id
            done = 1 if len(rows) < step else 0
            cursor.execute(
                "INSERT OR REPLACE INTO interiority_index_state"
                " (index_name, last_experience_id, completed, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (ANCHOR_ELIGIBILITY_INDEX_NAME, batch_last_id, done, _now_iso()),
            )
            conn.commit()
            last_id = batch_last_id
        except Exception:
            if getattr(conn, "in_transaction", False):
                conn.rollback()
            raise
        if done:
            break
    sync_stale_anchor_refs(conn)
