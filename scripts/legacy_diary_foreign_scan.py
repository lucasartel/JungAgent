"""Fail-closed SQLite scan for pre-cutoff foreign-instance activity.

Before accepting any unlabeled legacy row under
``--attest-pre-multiinstance-owner``, validates and scans:
1. All 60 canonical scoped tables created unconditionally by
   ``HybridDatabaseManager`` (``REQUIRED_HISTORY_SPECS``), requiring each
   table's presence, expected identification columns, primary timestamp column,
   and compatible SQLite declared types.
2. Known lazy/migration-managed history tables (``OPTIONAL_HISTORY_SPECS``):
   enforced in full whenever present, and co-required as complete groups when
   any sibling table exists or ``schema_migrations`` records
   ``006_agent_identity_nuclear.sql`` as applied.
3. Any additional SQLite table carrying ``agent_instance``, ``relation_id``, or
   ``origin_relation_id`` (excluding ``agent_instances`` and
   ``agent_relations``, which ``derive_pre_multiinstance_cutoff`` validates in
   full).

Returns count-only findings (never row content).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from scripts.legacy_diary_history_specs import (
    IDENTITY_NUCLEAR_HISTORY_TABLES,
    IDENTITY_NUCLEAR_MIGRATION_FILE,
    OPTIONAL_HISTORY_SPECS,
    REQUIRED_HISTORY_SPECS,
    REQUIRED_HISTORY_TABLES,
    RUMINATION_HISTORY_TABLES,
    HistoryTableSpec,
)

_EXCLUDED_DISCOVERY_TABLES = frozenset({"agent_instances", "agent_relations"})
_SCOPE_RELATION_COLS = ("relation_id", "origin_relation_id")
_COMPATIBLE_SCOPE_TYPES = frozenset({"TEXT", "VARCHAR", "NVARCHAR", "CHAR", "CLOB"})
_COMPATIBLE_TS_TYPES = frozenset({"TEXT", "DATETIME", "TIMESTAMP", "VARCHAR", "NVARCHAR"})
_PREFERRED_PRIMARY_TS_COLS = (
    "created_at",
    "timestamp",
    "last_updated",
    "last_updated_at",
    "started_at",
    "reviewed_at",
    "decided_at",
    "consumed_at",
    "achieved_at",
    "crystallized_at",
    "first_detected_at",
    "first_mentioned_at",
    "last_run_at",
    "linked_at",
    "indexed_at",
    "uploaded_at",
    "assigned_at",
    "updated_at",
)
_NON_ACTIVITY_TS_COLS = frozenset(
    {
        "deadline_at",
        "phase_deadline_at",
        "expires_at",
        "next_at",
        "recovery_next_at",
        "integration_next_at",
        "contact_window_start_at",
        "contact_window_end_at",
        "recovery_at",
    }
)

# Discovered child tables without their own timestamp column, mapped to
# (fk_col, parent_table, parent_pk_col, parent_ts_cols). Orphan FKs, missing
# parent tables/columns, incompatible types, or invalid/pre-cutoff parent
# timestamps still abort fail-closed.
PARENT_TIMESTAMP_JOINS: Dict[str, Tuple[str, str, str, Tuple[str, ...]]] = {
    "interiority_experience_anchor_refs": (
        "experience_id", "interiority_experiences", "id", ("created_at", "updated_at"),
    ),
    "interiority_experience_tokens": (
        "experience_id", "interiority_experiences", "id", ("created_at", "updated_at"),
    ),
}

# Non-attestable telemetry tables with NO timestamp column and NO parent FK
# carrying a timestamp; never referenced by legacy diary handles. Any other
# timestamp-less table continues to abort fail-closed.
EXEMPT_NO_ACTIVITY_TIMESTAMP = frozenset({
    # engines/interiority_mcp_adapter.py: metrics only (operation, duration_ms,
    # status, error_code, tokens, cost), no date column and no parent FK.
    "interiority_mcp_events",
})


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _normalize_sql_type(raw_type: Any) -> str:
    text = str(raw_type or "").strip().upper()
    if "(" in text:
        text = text.split("(", 1)[0].strip()
    return text


def _list_user_tables(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
            (table,),
        ).fetchone()
        is not None
    )


def _table_schema(conn: sqlite3.Connection, table: str) -> Tuple[List[str], Dict[str, str]]:
    rows = conn.execute(f"PRAGMA table_info({_quote_ident(table)})").fetchall()
    cols = [str(row[1]) for row in rows]
    col_types = {str(row[1]): _normalize_sql_type(row[2]) for row in rows}
    return cols, col_types


def _is_activity_ts_col(col: str) -> bool:
    if col in _NON_ACTIVITY_TS_COLS:
        return False
    return col in ("timestamp", "last_updated") or col.endswith("_at")


def _discover_scoped_tables(conn: sqlite3.Connection, exclude: Set[str]) -> List[str]:
    discovered: List[str] = []
    for name in _list_user_tables(conn):
        if name in _EXCLUDED_DISCOVERY_TABLES or name in exclude:
            continue
        cols, _ = _table_schema(conn, name)
        col_set = set(cols)
        if "agent_instance" in col_set or any(c in col_set for c in _SCOPE_RELATION_COLS):
            discovered.append(name)
    return discovered


def _identity_migration_applied(conn: sqlite3.Connection) -> Tuple[bool, Optional[str]]:
    if not _table_exists(conn, "schema_migrations"):
        return False, None
    cols, _ = _table_schema(conn, "schema_migrations")
    if not {"migration_file", "success"} <= set(cols):
        return False, "schema_migrations:column_missing"
    rows = conn.execute(
        "SELECT success FROM schema_migrations WHERE migration_file = ?",
        (IDENTITY_NUCLEAR_MIGRATION_FILE,),
    ).fetchall()
    applied = False
    for (raw_success,) in rows:
        if raw_success in (1, True):
            applied = True
        elif raw_success not in (0, False):
            return False, "schema_migrations:invalid_success"
    return applied, None


def _resolve_target_specs(
    conn: sqlite3.Connection,
) -> Tuple[Dict[str, Optional[HistoryTableSpec]], List[str]]:
    specs: Dict[str, Optional[HistoryTableSpec]] = dict(REQUIRED_HISTORY_SPECS)
    errors: List[str] = []
    existing = set(_list_user_tables(conn))

    if any(t in existing for t in RUMINATION_HISTORY_TABLES):
        for name in RUMINATION_HISTORY_TABLES:
            specs[name] = OPTIONAL_HISTORY_SPECS[name]

    identity_applied, mig_err = _identity_migration_applied(conn)
    if mig_err is not None:
        errors.append(mig_err)
    if identity_applied or any(t in existing for t in IDENTITY_NUCLEAR_HISTORY_TABLES):
        for name in IDENTITY_NUCLEAR_HISTORY_TABLES:
            specs[name] = OPTIONAL_HISTORY_SPECS[name]

    for name, spec in OPTIONAL_HISTORY_SPECS.items():
        if name in existing and name not in specs:
            specs[name] = spec

    for name in _discover_scoped_tables(conn, exclude=set(specs)):
        specs[name] = None
    return specs, errors


def _load_canonical_relations(
    conn: sqlite3.Connection, canonical_instance: str
) -> Tuple[Optional[set[str]], Optional[str]]:
    if not _table_exists(conn, "agent_relations"):
        return None, "agent_relations:table_missing"
    cols, col_types = _table_schema(conn, "agent_relations")
    if not {"relation_id", "agent_instance"} <= set(cols):
        return None, "agent_relations:column_missing"
    if (
        col_types["relation_id"] not in _COMPATIBLE_SCOPE_TYPES
        or col_types["agent_instance"] not in _COMPATIBLE_SCOPE_TYPES
    ):
        return None, "agent_relations:column_type_incompatible"
    canonical_rel_ids: set[str] = set()
    for raw_rel_id, raw_inst in conn.execute(
        "SELECT relation_id, agent_instance FROM agent_relations"
    ).fetchall():
        rid = str(raw_rel_id or "").strip() if raw_rel_id is not None else ""
        inst = str(raw_inst or "").strip() if raw_inst is not None else ""
        if rid and inst == canonical_instance:
            canonical_rel_ids.add(rid)
    return canonical_rel_ids, None


def _select_primary_ts_col(
    spec: Optional[HistoryTableSpec], col_set: set[str], activity_ts_cols: List[str]
) -> Optional[str]:
    if spec is not None:
        return spec.primary_ts_col if spec.primary_ts_col in col_set else None
    for candidate in _PREFERRED_PRIMARY_TS_COLS:
        if candidate in activity_ts_cols:
            return candidate
    return activity_ts_cols[0] if activity_ts_cols else None


def _validate_spec_scope_cols(
    table: str, spec: HistoryTableSpec, col_types: Dict[str, str]
) -> Tuple[List[str], bool]:
    """Validate required scope columns and their SQLite declared types."""
    findings: List[str] = []
    if "agent_instance" in spec.scope_cols:
        if "agent_instance" not in col_types:
            return [f"{table}:instance_column_missing"], True
        if col_types["agent_instance"] not in _COMPATIBLE_SCOPE_TYPES:
            return [f"{table}:instance_column_type_incompatible"], True
    for rel_col in spec.scope_cols:
        if rel_col not in _SCOPE_RELATION_COLS:
            continue
        if rel_col not in col_types:
            findings.append(f"{table}:relation_column_missing")
        elif col_types[rel_col] not in _COMPATIBLE_SCOPE_TYPES:
            return findings + [f"{table}:relation_column_type_incompatible"], True
    return findings, False


def _resolve_parent_ts_plan(
    conn: sqlite3.Connection, table: str, col_set: set[str]
) -> Tuple[Optional[Tuple[str, str, str, List[str]]], Optional[str]]:
    fk_col, parent_table, parent_pk, parent_ts_candidates = PARENT_TIMESTAMP_JOINS[table]
    if fk_col not in col_set:
        return None, f"{table}:parent_fk_column_missing"
    if not _table_exists(conn, parent_table):
        return None, f"{table}:parent_table_missing"
    p_cols, p_types = _table_schema(conn, parent_table)
    p_set = set(p_cols)
    if parent_pk not in p_set:
        return None, f"{table}:parent_pk_column_missing"
    required_ts = parent_ts_candidates[0]
    if required_ts not in p_set:
        return None, f"{table}:parent_timestamp_column_missing"
    p_ts_cols = [c for c in parent_ts_candidates if c in p_set]
    if any(p_types[c] not in _COMPATIBLE_TS_TYPES for c in p_ts_cols):
        return None, f"{table}:parent_timestamp_column_type_incompatible"
    return (fk_col, parent_table, parent_pk, p_ts_cols), None


def _scan_one_table(
    conn: sqlite3.Connection,
    table: str,
    *,
    spec: Optional[HistoryTableSpec],
    canonical_instance: str,
    canonical_rel_ids: set[str],
    cutoff_dt: datetime,
    parse_ts: Callable[[Any], Optional[datetime]],
) -> List[str]:
    if not _table_exists(conn, table):
        return [f"{table}:table_missing"]
    cols, col_types = _table_schema(conn, table)
    col_set = set(cols)
    has_inst_col = "agent_instance" in col_set
    rel_cols = [c for c in _SCOPE_RELATION_COLS if c in col_set]

    findings: List[str] = []
    if spec is not None:
        scope_findings, fatal = _validate_spec_scope_cols(table, spec, col_types)
        findings.extend(scope_findings)
        if fatal:
            return findings
    elif not has_inst_col and not rel_cols:
        return [f"{table}:scope_column_missing"]

    activity_ts_cols = [c for c in cols if _is_activity_ts_col(c)]
    ts_type_incompatible = False
    if spec is not None:
        if spec.primary_ts_col not in col_set:
            primary_ts_col: Optional[str] = None
            missing_required_primary = True
        else:
            primary_ts_col = spec.primary_ts_col
            missing_required_primary = False
            if col_types[primary_ts_col] not in _COMPATIBLE_TS_TYPES:
                ts_type_incompatible = True
                findings.append(f"{table}:timestamp_column_type_incompatible")
    else:
        primary_ts_col = _select_primary_ts_col(None, col_set, activity_ts_cols)
        missing_required_primary = False
    if primary_ts_col is not None and primary_ts_col not in activity_ts_cols:
        activity_ts_cols.append(primary_ts_col)

    parent_plan: Optional[Tuple[str, str, str, List[str]]] = None
    exempt_timeless = False
    if spec is None and not activity_ts_cols:
        if table in PARENT_TIMESTAMP_JOINS:
            parent_plan, plan_err = _resolve_parent_ts_plan(conn, table, col_set)
            if plan_err is not None or parent_plan is None:
                return [plan_err or f"{table}:parent_table_missing"]
            activity_ts_cols = list(parent_plan[3])
            primary_ts_col = activity_ts_cols[0]
        elif table in EXEMPT_NO_ACTIVITY_TIMESTAMP:
            exempt_timeless = True

    if parent_plan is not None:
        fk_col, parent_table, parent_pk, p_ts_cols = parent_plan
        sel = ([f"c.{_quote_ident('agent_instance')}"] if has_inst_col else []) + [
            f"c.{_quote_ident(c)}" for c in rel_cols
        ] + [f"p.{_quote_ident(c)}" for c in p_ts_cols]
        sql = (
            f"SELECT {', '.join(sel)} FROM {_quote_ident(table)} AS c "
            f"LEFT JOIN {_quote_ident(parent_table)} AS p "
            f"ON c.{_quote_ident(fk_col)} = p.{_quote_ident(parent_pk)}"
        )
    else:
        select_cols = (["agent_instance"] if has_inst_col else []) + rel_cols + activity_ts_cols
        sql = f"SELECT {', '.join(_quote_ident(c) for c in select_cols)} FROM {_quote_ident(table)}"

    pre_cutoff = 0
    invalid_ts = 0
    missing_ts_col_foreign = 0
    blank_inst = 0
    require_non_blank_inst = bool(spec and spec.require_non_blank_inst)

    for raw in conn.execute(sql).fetchall():
        idx = 0
        inst_val = ""
        if has_inst_col:
            raw_inst = raw[idx]
            idx += 1
            inst_val = str(raw_inst or "").strip() if raw_inst is not None else ""
        rel_vals: List[str] = []
        for _ in rel_cols:
            raw_rel = raw[idx]
            idx += 1
            rel_vals.append(str(raw_rel or "").strip() if raw_rel is not None else "")
        ts_values = {col: raw[idx + offset] for offset, col in enumerate(activity_ts_cols)}

        if require_non_blank_inst and not inst_val:
            blank_inst += 1
        is_foreign = bool(inst_val and inst_val != canonical_instance) or any(
            rv and rv not in canonical_rel_ids for rv in rel_vals
        )
        if not is_foreign:
            continue
        if exempt_timeless:
            continue
        if missing_required_primary or not activity_ts_cols:
            missing_ts_col_foreign += 1
            continue
        if ts_type_incompatible:
            continue

        row_pre_cutoff = False
        row_invalid = False
        saw_valid_ts = False
        if primary_ts_col is not None:
            primary_dt = parse_ts(ts_values.get(primary_ts_col))
            if primary_dt is None:
                row_invalid = True
            elif primary_dt < cutoff_dt:
                row_pre_cutoff = True
            else:
                saw_valid_ts = True
        for col in activity_ts_cols:
            if col == primary_ts_col:
                continue
            val = ts_values.get(col)
            if val is None:
                continue
            dt = parse_ts(val)
            if dt is None:
                row_invalid = True
            elif dt < cutoff_dt:
                row_pre_cutoff = True
            else:
                saw_valid_ts = True
        if row_pre_cutoff:
            pre_cutoff += 1
        elif row_invalid or not saw_valid_ts:
            invalid_ts += 1

    parts: List[str] = []
    if blank_inst:
        parts.append(f"blank_instance={blank_inst}")
    if pre_cutoff:
        parts.append(f"pre_cutoff={pre_cutoff}")
    if invalid_ts:
        parts.append(f"invalid_timestamp={invalid_ts}")
    if missing_ts_col_foreign:
        parts.append(f"timestamp_column_missing={missing_ts_col_foreign}")
    elif spec is not None and (missing_required_primary or not activity_ts_cols):
        parts.append("timestamp_column_missing")
    if parts:
        findings.append(f"{table}:" + ":".join(parts))
    return findings


def scan_pre_cutoff_foreign_activity(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
    cutoff_dt: datetime,
    parse_ts: Callable[[Any], Optional[datetime]],
    tables: Optional[Sequence[str]] = None,
) -> List[str]:
    """Scan required, co-required optional, and discovered scoped tables fail-closed."""
    clean_canonical = str(canonical_instance or "").strip()
    if not clean_canonical:
        return ["canonical_instance_empty"]
    canonical_rel_ids, rel_err = _load_canonical_relations(conn, clean_canonical)
    if rel_err is not None or canonical_rel_ids is None:
        return [rel_err or "agent_relations:table_missing"]

    findings: List[str] = []
    if tables is None:
        target_specs, group_errors = _resolve_target_specs(conn)
        findings.extend(group_errors)
    else:
        target_specs = {
            name: (REQUIRED_HISTORY_SPECS.get(name) or OPTIONAL_HISTORY_SPECS.get(name))
            for name in dict.fromkeys(tables)
        }
    if not target_specs:
        return findings

    for table in sorted(target_specs):
        findings.extend(
            _scan_one_table(
                conn,
                table,
                spec=target_specs[table],
                canonical_instance=clean_canonical,
                canonical_rel_ids=canonical_rel_ids,
                cutoff_dt=cutoff_dt,
                parse_ts=parse_ts,
            )
        )
    return findings


__all__ = [
    "EXEMPT_NO_ACTIVITY_TIMESTAMP",
    "PARENT_TIMESTAMP_JOINS",
    "REQUIRED_HISTORY_SPECS",
    "REQUIRED_HISTORY_TABLES",
    "OPTIONAL_HISTORY_SPECS",
    "scan_pre_cutoff_foreign_activity",
]
