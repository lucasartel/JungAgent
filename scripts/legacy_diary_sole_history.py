"""Cross-table historical evidence scan for ``--attest-sole-relation-owner``.

A single row in ``agent_relations`` is NOT sufficient proof that the canonical
instance historically served only one Relation/user. Before allowing any row
attestation under ``--attest-sole-relation-owner``, this module validates and
scans:
1. All 60 canonical scoped tables in ``REQUIRED_HISTORY_SPECS`` (including
   their expected user-identity columns from ``HybridDatabaseManager``).
2. Known optional / migration-managed history tables (co-required groups from
   ``_resolve_target_specs``, including ``schema_migrations`` checks).
3. Any other SQLite table carrying ``agent_instance``, ``relation_id``,
   ``origin_relation_id``, ``user_id``, ``participant_user_id``, or
   ``origin_participant_user_id`` (excluding ``agent_instances``,
   ``agent_relations``, and ``users``).

Any missing/incompatible history table or column blocks fail-closed. Any row
relevant to ``canonical_instance`` (exact instance match, blank instance, or
table without ``agent_instance``) carrying a different non-empty relation or
user value with activity timestamp ``>=`` the target canonical Relation's
``created_at`` (or with a missing/invalid timestamp, outside the minimal
``EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP`` list) blocks fail-closed unless:
- For tables without ``agent_instance`` (or blank ``agent_instance``), the
  relation/user belongs to a Relation registered in ``agent_relations`` for
  another instance (consistent participant and ``>=`` that Relation's
  ``created_at``).
- For canonical ownership, the row is fully backed by a registered canonical
  Relation in ``agent_relations`` with valid full timestamps ``>=`` that
  Relation's ``created_at`` (in which case it still bounds attestation strictly
  before the earliest contradictory timestamp).

Contradictory rows with all valid activity timestamps strictly before the
target canonical Relation's ``created_at`` (and not claiming a registered
canonical Relation) are treated as pre-Relation history and do not block.

Returns count-only findings (never row content, user IDs, or relation IDs).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from scripts.legacy_diary_foreign_scan import (
    _COMPATIBLE_SCOPE_TYPES,
    _COMPATIBLE_TS_TYPES,
    _SCOPE_RELATION_COLS,
    PARENT_TIMESTAMP_JOINS,
    _is_activity_ts_col,
    _list_user_tables,
    _quote_ident,
    _resolve_parent_ts_plan,
    _resolve_target_specs,
    _select_primary_ts_col,
    _table_exists,
    _table_schema,
    _validate_spec_scope_cols,
)
from scripts.legacy_diary_history_specs import HistoryTableSpec

_USER_IDENTITY_COLS = ("user_id", "participant_user_id", "origin_participant_user_id")
_EXCLUDED_USER_DISCOVERY_TABLES = frozenset({"agent_instances", "agent_relations", "users"})

# Legacy user-level tables with NO activity timestamp column recognized by
# ``_is_activity_ts_col`` and NO ``agent_instance`` column; never a legacy
# diary handle source or attestable table. Any other timestamp-less table
# continues to abort fail-closed.
EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP = frozenset({
    # jung_proactive_advanced.py: only has last_mentioned (no *_at / timestamp /
    # last_updated column) and no agent_instance.
    "extracted_topics",
    # Legacy production schema without activity timestamp or agent_instance;
    # when added_at is present it is still validated against sole_relation_created_at.
    "user_organization_mapping",
})

# User-identity columns present on canonical HybridDatabaseManager tables.
SOLE_REQUIRED_USER_COLS: Dict[str, Tuple[str, ...]] = {
    "action_proposals": ("user_id",),
    "agent_development": ("user_id",),
    "agent_dreams": ("user_id", "origin_participant_user_id"),
    "agent_hobby_artifacts": ("user_id",),
    "agent_identity_promotion_reviews": ("origin_participant_user_id",),
    "agent_meta_cognition_evaluations": ("origin_participant_user_id",),
    "agent_meta_consciousness": ("user_id",),
    "agent_philosophical_essays": ("origin_participant_user_id",),
    "agent_theory_of_mind_snapshots": ("user_id", "participant_user_id"),
    "agent_will_message_signals": ("user_id",),
    "agent_will_pressure_state": ("user_id",),
    "agent_will_pulse_events": ("user_id",),
    "agent_will_states": ("user_id",),
    "archetype_conflicts": ("user_id",),
    "async_maturation_inbox": ("user_id", "participant_user_id"),
    "controlled_action_runs": ("participant_user_id",),
    "conversations": ("user_id",),
    "external_research": ("user_id", "origin_participant_user_id"),
    "full_analyses": ("user_id",),
    "goal_threads": ("participant_user_id",),
    "integrative_self_snapshots": ("user_id", "origin_participant_user_id"),
    "knowledge_gaps": ("user_id", "origin_participant_user_id"),
    "knowledge_units": ("origin_participant_user_id",),
    "relational_state": ("user_id",),
    "scholar_runs": ("user_id", "origin_participant_user_id"),
    "symbolic_triples": ("origin_participant_user_id",),
    "unesco_pilot_data": ("user_id",),
    "user_facts": ("user_id",),
    "user_milestones": ("user_id",),
    "user_patterns": ("user_id",),
    "user_psychometrics": ("user_id",),
    "will_expressions": ("user_id",),
    "will_phase_satisfactions": ("user_id",),
    "working_memory_items": ("participant_user_id",),
}


@dataclass(frozen=True)
class SoleRelationHistoryResult:
    schema_errors: Tuple[str, ...] = ()
    unbounded_conflicts: Tuple[str, ...] = ()
    bounded_conflict_dt: Optional[datetime] = None
    bounded_conflict_table: Optional[str] = None

    @property
    def blocking_errors(self) -> List[str]:
        return list(self.schema_errors) + list(self.unbounded_conflicts)


def _discover_user_tables(conn: sqlite3.Connection, exclude: Set[str]) -> List[str]:
    discovered: List[str] = []
    for name in _list_user_tables(conn):
        if name in _EXCLUDED_USER_DISCOVERY_TABLES or name in exclude:
            continue
        cols, _ = _table_schema(conn, name)
        if any(col in cols for col in _USER_IDENTITY_COLS):
            discovered.append(name)
    return discovered


def _validate_user_and_relation_types(
    table: str,
    col_types: Dict[str, str],
    required_user_cols: Sequence[str],
) -> Tuple[List[str], List[str], List[str], bool]:
    """Validate declared types for all present relation and user columns."""
    findings: List[str] = []
    fatal = False
    for col in required_user_cols:
        if col not in col_types:
            findings.append(f"{table}:user_column_missing:{col}")
            fatal = True
        elif col_types[col] not in _COMPATIBLE_SCOPE_TYPES:
            findings.append(f"{table}:user_column_type_incompatible:{col}")
            fatal = True
    present_rel = [c for c in _SCOPE_RELATION_COLS if c in col_types]
    present_user = [c for c in _USER_IDENTITY_COLS if c in col_types]
    for col in present_rel:
        if col_types[col] not in _COMPATIBLE_SCOPE_TYPES:
            findings.append(f"{table}:relation_column_type_incompatible:{col}")
            fatal = True
    for col in present_user:
        if col not in required_user_cols and col_types[col] not in _COMPATIBLE_SCOPE_TYPES:
            findings.append(f"{table}:user_column_type_incompatible:{col}")
            fatal = True
    return findings, present_rel, present_user, fatal


def _scan_table_history(
    conn: sqlite3.Connection,
    table: str,
    *,
    spec: Optional[HistoryTableSpec],
    canonical_instance: str,
    canonical_relation_id: str,
    canonical_user_id: str,
    sole_relation_created_at: Optional[datetime],
    canonical_relations_by_id: Dict[str, Tuple[datetime, str]],
    canonical_relations_by_user: Dict[str, datetime],
    foreign_relations_by_id: Dict[str, Tuple[datetime, str]],
    foreign_relations_by_user: Dict[str, datetime],
    parse_ts: Callable[[Any], Optional[datetime]],
) -> Tuple[List[str], List[str], Optional[datetime]]:
    if not _table_exists(conn, table):
        return [f"{table}:table_missing"], [], None

    cols, col_types = _table_schema(conn, table)
    col_set = set(cols)
    has_inst_col = "agent_instance" in col_set
    schema_errors: List[str] = []

    if spec is not None:
        scope_findings, scope_fatal = _validate_spec_scope_cols(table, spec, col_types)
        schema_errors.extend(scope_findings)
        if scope_fatal:
            return schema_errors, [], None
    elif has_inst_col and col_types["agent_instance"] not in _COMPATIBLE_SCOPE_TYPES:
        return [f"{table}:instance_column_type_incompatible"], [], None

    req_user_cols = SOLE_REQUIRED_USER_COLS.get(table, ())
    type_findings, rel_cols, user_cols, type_fatal = _validate_user_and_relation_types(
        table, col_types, req_user_cols
    )
    schema_errors.extend(type_findings)
    if type_fatal:
        return schema_errors, [], None
    if schema_errors:
        # Missing optional/expected spec relation col blocks fail-closed.
        return schema_errors, [], None

    activity_ts_cols = [c for c in cols if _is_activity_ts_col(c)]
    if spec is not None:
        if spec.primary_ts_col not in col_set:
            return [f"{table}:timestamp_column_missing"], [], None
        primary_ts_col: Optional[str] = spec.primary_ts_col
        if col_types[primary_ts_col] not in _COMPATIBLE_TS_TYPES:
            return [f"{table}:timestamp_column_type_incompatible"], [], None
    else:
        primary_ts_col = _select_primary_ts_col(None, col_set, activity_ts_cols)
    if primary_ts_col is not None and primary_ts_col not in activity_ts_cols:
        activity_ts_cols.append(primary_ts_col)

    parent_plan: Optional[Tuple[str, str, str, List[str]]] = None
    if spec is None and not activity_ts_cols:
        if table in PARENT_TIMESTAMP_JOINS:
            parent_plan, plan_err = _resolve_parent_ts_plan(conn, table, col_set)
            if plan_err is not None or parent_plan is None:
                return [plan_err or f"{table}:parent_table_missing"], [], None
            activity_ts_cols = list(parent_plan[3])
            primary_ts_col = activity_ts_cols[0]

    if not rel_cols and not user_cols:
        return [], [], None

    if parent_plan is not None:
        fk_col, parent_table, parent_pk, p_ts_cols = parent_plan
        sel = ([f"c.{_quote_ident('agent_instance')}"] if has_inst_col else []) + [
            f"c.{_quote_ident(c)}" for c in rel_cols
        ] + [f"c.{_quote_ident(c)}" for c in user_cols] + [
            f"p.{_quote_ident(c)}" for c in p_ts_cols
        ]
        sql = (
            f"SELECT {', '.join(sel)} FROM {_quote_ident(table)} AS c "
            f"LEFT JOIN {_quote_ident(parent_table)} AS p "
            f"ON c.{_quote_ident(fk_col)} = p.{_quote_ident(parent_pk)}"
        )
    else:
        select_cols = (["agent_instance"] if has_inst_col else []) + rel_cols + user_cols + activity_ts_cols
        sql = f"SELECT {', '.join(_quote_ident(c) for c in select_cols)} FROM {_quote_ident(table)}"

    unreg_rel = 0
    unreg_user = 0
    rel_user_mismatch = 0
    predates_rel = 0
    missing_ts = 0
    invalid_ts = 0
    bounded_earliest: Optional[datetime] = None

    for raw in conn.execute(sql).fetchall():
        idx = 0
        inst_val = ""
        if has_inst_col:
            raw_inst = raw[idx]
            idx += 1
            inst_val = str(raw_inst or "").strip() if raw_inst is not None else ""
        # Rows explicitly belonging to another instance do not contradict canonical_instance.
        if has_inst_col and inst_val and inst_val != canonical_instance:
            continue

        rel_vals: List[str] = []
        for _ in rel_cols:
            raw_rel = raw[idx]
            idx += 1
            rel_vals.append(str(raw_rel or "").strip() if raw_rel is not None else "")
        user_vals: List[str] = []
        for _ in user_cols:
            raw_user = raw[idx]
            idx += 1
            user_vals.append(str(raw_user or "").strip() if raw_user is not None else "")
        ts_values = {col: raw[idx + offset] for offset, col in enumerate(activity_ts_cols)}

        bad_rels = [rv for rv in rel_vals if rv and rv != canonical_relation_id]
        bad_users = [uv for uv in user_vals if uv and uv != canonical_user_id]
        if not bad_rels and not bad_users:
            continue

        non_empty_rels = [rv for rv in rel_vals if rv]
        non_empty_users = [uv for uv in user_vals if uv]

        # Validate timestamps on this contradictory row.
        if not activity_ts_cols:
            if not has_inst_col and table in EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP:
                continue
            missing_ts += 1
            continue
        row_invalid = False
        valid_dts: List[datetime] = []
        if primary_ts_col is not None:
            p_dt = parse_ts(ts_values.get(primary_ts_col))
            if p_dt is None:
                row_invalid = True
            else:
                valid_dts.append(p_dt)
        for col in activity_ts_cols:
            if col == primary_ts_col:
                continue
            val = ts_values.get(col)
            if val is None:
                continue
            dt = parse_ts(val)
            if dt is None:
                row_invalid = True
            else:
                valid_dts.append(dt)
        if row_invalid or not valid_dts:
            invalid_ts += 1
            continue
        row_earliest = min(valid_dts)
        row_latest = max(valid_dts)

        # Pre-Relation historical rows strictly older than the target canonical
        # Relation's created_at do not contradict sole-Relation ownership, unless
        # they explicitly claim a registered canonical Relation ID.
        has_canonical_rel_ref = any(rv in canonical_relations_by_id for rv in non_empty_rels)
        if (
            sole_relation_created_at is not None
            and row_latest < sole_relation_created_at
            and not has_canonical_rel_ref
        ):
            continue

        # Check whether the contradictory row is backed by a registered
        # canonical Relation (bounds attestation) or, when agent_instance is
        # absent/blank, by a registered foreign-instance Relation.
        row_unbounded = False
        row_matched_canonical = False
        allow_foreign_rel = not inst_val
        if non_empty_rels:
            for rv in non_empty_rels:
                rec = canonical_relations_by_id.get(rv)
                if rec is not None:
                    row_matched_canonical = True
                    rec_dt, rec_user = rec
                    if any(uv != rec_user for uv in non_empty_users):
                        rel_user_mismatch += 1
                        row_unbounded = True
                    if row_earliest < rec_dt:
                        predates_rel += 1
                        row_unbounded = True
                    continue
                if allow_foreign_rel:
                    frec = foreign_relations_by_id.get(rv)
                    if frec is not None:
                        frec_dt, frec_user = frec
                        if any(uv != frec_user for uv in non_empty_users):
                            rel_user_mismatch += 1
                            row_unbounded = True
                        if row_earliest < frec_dt:
                            predates_rel += 1
                            row_unbounded = True
                        continue
                unreg_rel += 1
                row_unbounded = True
        else:
            for uv in bad_users:
                earliest_user_rel_dt = canonical_relations_by_user.get(uv)
                if earliest_user_rel_dt is not None:
                    row_matched_canonical = True
                    if row_earliest < earliest_user_rel_dt:
                        predates_rel += 1
                        row_unbounded = True
                    continue
                if allow_foreign_rel:
                    f_earliest_dt = foreign_relations_by_user.get(uv)
                    if f_earliest_dt is not None:
                        if row_earliest < f_earliest_dt:
                            predates_rel += 1
                            row_unbounded = True
                        continue
                unreg_user += 1
                row_unbounded = True

        if not row_unbounded and row_matched_canonical:
            if bounded_earliest is None or row_earliest < bounded_earliest:
                bounded_earliest = row_earliest

    parts: List[str] = []
    if unreg_rel:
        parts.append(f"unregistered_relation={unreg_rel}")
    if unreg_user:
        parts.append(f"unregistered_user={unreg_user}")
    if rel_user_mismatch:
        parts.append(f"relation_user_mismatch={rel_user_mismatch}")
    if predates_rel:
        parts.append(f"predates_relation={predates_rel}")
    if missing_ts:
        parts.append(f"timestamp_column_missing={missing_ts}")
    if invalid_ts:
        parts.append(f"invalid_timestamp={invalid_ts}")
    unbounded = [f"{table}:" + ":".join(parts)] if parts else []
    return [], unbounded, bounded_earliest


def scan_sole_relation_history(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
    canonical_relation_id: str,
    canonical_user_id: str,
    canonical_relations: Sequence[Any],
    parse_ts: Callable[[Any], Optional[datetime]],
    foreign_relations: Sequence[Any] = (),
) -> SoleRelationHistoryResult:
    """Validate history completeness and detect cross-table ownership contradictions."""
    clean_instance = str(canonical_instance or "").strip()
    clean_relation = str(canonical_relation_id or "").strip()
    clean_user = str(canonical_user_id or "").strip()
    if not clean_instance or not clean_relation or not clean_user:
        return SoleRelationHistoryResult(schema_errors=("sole_relation_identity_empty",))

    canonical_relations_by_id: Dict[str, Tuple[datetime, str]] = {}
    canonical_relations_by_user: Dict[str, datetime] = {}
    for rec in canonical_relations:
        canonical_relations_by_id[rec.relation_id] = (rec.created_at, rec.participant_user_id)
        prev = canonical_relations_by_user.get(rec.participant_user_id)
        if prev is None or rec.created_at < prev:
            canonical_relations_by_user[rec.participant_user_id] = rec.created_at

    target_rec = canonical_relations_by_id.get(clean_relation)
    sole_relation_created_at = (
        target_rec[0] if target_rec is not None and target_rec[1] == clean_user else None
    )

    foreign_relations_by_id: Dict[str, Tuple[datetime, str]] = {}
    foreign_relations_by_user: Dict[str, datetime] = {}
    for frec in foreign_relations:
        foreign_relations_by_id[frec.relation_id] = (frec.created_at, frec.participant_user_id)
        fprev = foreign_relations_by_user.get(frec.participant_user_id)
        if fprev is None or frec.created_at < fprev:
            foreign_relations_by_user[frec.participant_user_id] = frec.created_at

    target_specs, group_errors = _resolve_target_specs(conn)
    for name in _discover_user_tables(conn, exclude=set(target_specs)):
        target_specs[name] = None

    schema_errors: List[str] = list(group_errors)
    unbounded_conflicts: List[str] = []
    bounded_dt: Optional[datetime] = None
    bounded_table: Optional[str] = None

    for table in sorted(target_specs):
        t_schema, t_unbounded, t_bounded = _scan_table_history(
            conn,
            table,
            spec=target_specs[table],
            canonical_instance=clean_instance,
            canonical_relation_id=clean_relation,
            canonical_user_id=clean_user,
            sole_relation_created_at=sole_relation_created_at,
            canonical_relations_by_id=canonical_relations_by_id,
            canonical_relations_by_user=canonical_relations_by_user,
            foreign_relations_by_id=foreign_relations_by_id,
            foreign_relations_by_user=foreign_relations_by_user,
            parse_ts=parse_ts,
        )
        schema_errors.extend(t_schema)
        unbounded_conflicts.extend(t_unbounded)
        if t_bounded is not None and (bounded_dt is None or t_bounded < bounded_dt):
            bounded_dt = t_bounded
            bounded_table = table

    return SoleRelationHistoryResult(
        schema_errors=tuple(schema_errors),
        unbounded_conflicts=tuple(unbounded_conflicts),
        bounded_conflict_dt=bounded_dt,
        bounded_conflict_table=bounded_table,
    )


__all__ = [
    "EXEMPT_SOLE_HISTORY_NO_ACTIVITY_TIMESTAMP",
    "SOLE_REQUIRED_USER_COLS",
    "SoleRelationHistoryResult",
    "scan_sole_relation_history",
]
