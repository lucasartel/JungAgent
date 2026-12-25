"""Fail-closed SQLite scan for pre-cutoff foreign-instance activity.

Before accepting any unlabeled legacy row under
``--attest-pre-multiinstance-owner``, scans both the required core history
tables and every other SQLite table carrying ``agent_instance``,
``relation_id``, or ``origin_relation_id`` (except ``agent_instances`` and
``agent_relations``, which ``derive_pre_multiinstance_cutoff`` validates in
full).

Returns count-only findings (never row content) whenever:
- a required table is missing or lacks ``agent_instance``, its required
  timestamp column, or (for ``agent_dreams``) ``origin_relation_id``;
- a non-attestable required loop table contains a row with blank
  ``agent_instance``;
- any foreign-instance row (different ``agent_instance`` or Relation not owned
  by ``canonical_instance``) has an activity timestamp strictly before
  ``cutoff_dt``, has a missing/invalid/ambiguous timestamp, or sits in a table
  without any activity timestamp column.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

REQUIRED_HISTORY_TABLES = frozenset(
    {
        "agent_dreams",
        "agent_meta_consciousness",
        "consciousness_loop_phase_results",
        "consciousness_loop_events",
        "consciousness_loop_artifacts",
        "consciousness_loop_state",
        "consciousness_phase_pulses",
    }
)
_NON_ATTESTABLE_REQUIRED_LOOP_TABLES = frozenset(
    {
        "consciousness_loop_events",
        "consciousness_loop_artifacts",
        "consciousness_loop_state",
        "consciousness_phase_pulses",
    }
)
_REQUIRED_PRIMARY_TS_COL: Dict[str, str] = {
    "agent_dreams": "created_at",
    "agent_meta_consciousness": "created_at",
    "consciousness_loop_phase_results": "created_at",
    "consciousness_loop_events": "created_at",
    "consciousness_loop_artifacts": "created_at",
    "consciousness_loop_state": "updated_at",
    "consciousness_phase_pulses": "created_at",
}
_EXCLUDED_DISCOVERY_TABLES = frozenset({"agent_instances", "agent_relations"})
_SCOPE_RELATION_COLS = ("relation_id", "origin_relation_id")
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


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
            (table,),
        ).fetchone()
        is not None
    )


def _table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [
        str(row[1])
        for row in conn.execute(f"PRAGMA table_info({_quote_ident(table)})").fetchall()
    ]


def _is_activity_ts_col(col: str) -> bool:
    if col in _NON_ACTIVITY_TS_COLS:
        return False
    return col in ("timestamp", "last_updated") or col.endswith("_at")


def _discover_scoped_tables(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    discovered: List[str] = []
    for (raw_name,) in rows:
        name = str(raw_name)
        if name in _EXCLUDED_DISCOVERY_TABLES or name in REQUIRED_HISTORY_TABLES:
            continue
        col_set = set(_table_columns(conn, name))
        if "agent_instance" in col_set or any(c in col_set for c in _SCOPE_RELATION_COLS):
            discovered.append(name)
    return discovered


def _load_canonical_relations(
    conn: sqlite3.Connection, canonical_instance: str
) -> tuple[Optional[set[str]], Optional[str]]:
    if not _table_exists(conn, "agent_relations"):
        return None, "agent_relations:table_missing"
    rel_cols = set(_table_columns(conn, "agent_relations"))
    if not {"relation_id", "agent_instance"} <= rel_cols:
        return None, "agent_relations:column_missing"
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
    table: str, col_set: set[str], activity_ts_cols: List[str]
) -> Optional[str]:
    required = _REQUIRED_PRIMARY_TS_COL.get(table)
    if required is not None:
        return required if required in col_set else None
    for candidate in _PREFERRED_PRIMARY_TS_COLS:
        if candidate in activity_ts_cols:
            return candidate
    return activity_ts_cols[0] if activity_ts_cols else None


def _scan_one_table(
    conn: sqlite3.Connection,
    table: str,
    *,
    canonical_instance: str,
    canonical_rel_ids: set[str],
    cutoff_dt: datetime,
    is_required: bool,
    parse_ts: Callable[[Any], Optional[datetime]],
) -> List[str]:
    if not _table_exists(conn, table):
        return [f"{table}:table_missing"]
    cols = _table_columns(conn, table)
    col_set = set(cols)
    has_inst_col = "agent_instance" in col_set
    rel_cols = [c for c in _SCOPE_RELATION_COLS if c in col_set]
    if is_required and not has_inst_col:
        return [f"{table}:instance_column_missing"]
    if not has_inst_col and not rel_cols:
        return [f"{table}:scope_column_missing"]

    findings: List[str] = []
    if table == "agent_dreams" and "origin_relation_id" not in col_set:
        findings.append(f"{table}:relation_column_missing")

    activity_ts_cols = [c for c in cols if _is_activity_ts_col(c)]
    required_primary = _REQUIRED_PRIMARY_TS_COL.get(table)
    if required_primary is not None and required_primary not in col_set:
        primary_ts_col: Optional[str] = None
        missing_required_primary = True
    else:
        primary_ts_col = _select_primary_ts_col(table, col_set, activity_ts_cols)
        missing_required_primary = False
    if primary_ts_col is not None and primary_ts_col not in activity_ts_cols:
        activity_ts_cols.append(primary_ts_col)

    select_cols: List[str] = []
    if has_inst_col:
        select_cols.append("agent_instance")
    select_cols.extend(rel_cols)
    select_cols.extend(activity_ts_cols)
    sql = f"SELECT {', '.join(_quote_ident(c) for c in select_cols)} FROM {_quote_ident(table)}"

    pre_cutoff = 0
    invalid_ts = 0
    missing_ts_col_foreign = 0
    blank_inst = 0
    require_non_blank_inst = table in _NON_ATTESTABLE_REQUIRED_LOOP_TABLES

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
        if missing_required_primary or not activity_ts_cols:
            missing_ts_col_foreign += 1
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
    elif is_required and (missing_required_primary or not activity_ts_cols):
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
    """Scan required and dynamically discovered scoped tables fail-closed."""
    clean_canonical = str(canonical_instance or "").strip()
    if not clean_canonical:
        return ["canonical_instance_empty"]
    canonical_rel_ids, rel_err = _load_canonical_relations(conn, clean_canonical)
    if rel_err is not None or canonical_rel_ids is None:
        return [rel_err or "agent_relations:table_missing"]

    if tables is None:
        target_tables = sorted(REQUIRED_HISTORY_TABLES | set(_discover_scoped_tables(conn)))
    else:
        target_tables = sorted(dict.fromkeys(tables))
    if not target_tables:
        return []

    findings: List[str] = []
    for table in target_tables:
        findings.extend(
            _scan_one_table(
                conn,
                table,
                canonical_instance=clean_canonical,
                canonical_rel_ids=canonical_rel_ids,
                cutoff_dt=cutoff_dt,
                is_required=(table in REQUIRED_HISTORY_TABLES),
                parse_ts=parse_ts,
            )
        )
    return findings
