"""Sole-Relation owner attestation helpers for legacy ``jung_v1`` migration.

When an operator explicitly passes ``--attest-sole-relation-owner`` together
with ``--confirm-legacy-owner`` and ``--attest-pre-multiinstance-owner``, a
narrow set of unlabeled legacy gaps may be attested if SQLite proves the
canonical instance had EXACTLY ONE Relation created at or before the row's
timestamp (regardless of status), matching the requested ``relation_id`` and
``participant_user_id``.

Guards:
- Opt-in only; rejected with ``--verify`` and required again on resume.
- Only ``loop_source_refs_missing`` / ``loop_source_refs_empty`` on
  ``consciousness_loop_phase_results`` and ``relation_column_missing`` on
  ``agent_meta_consciousness`` are eligible; conflicts always take precedence.
- Row ``agent_instance`` must match ``canonical_instance`` EXACTLY (no blank,
  no whitespace padding, no other instance). Empty post-cutoff instances are
  never attested by this rule.
- When the table carries ``user_id``, it must match ``user_id`` exactly and
  never be empty.
- ``agent_relations`` must exist with valid full datetime ``created_at`` values
  (date-only rejected via ``parse_utc_timestamp``).
- Manifest stores only metadata and per-table integer counts (no row content).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from scripts.legacy_diary_attest import parse_utc_timestamp, timestamp_column_for_table
from scripts.legacy_diary_foreign_scan import _COMPATIBLE_SCOPE_TYPES, _COMPATIBLE_TS_TYPES, _normalize_sql_type
from scripts.legacy_diary_sole_history import scan_sole_relation_history

SOLE_RELATION_ATTESTABLE_TABLES = frozenset(
    {
        "agent_meta_consciousness",
        "consciousness_loop_phase_results",
    }
)
_ALLOWED_SOLE_GAPS: Dict[str, frozenset[str]] = {
    "agent_meta_consciousness": frozenset({"relation_column_missing"}),
    "consciousness_loop_phase_results": frozenset(
        {"loop_source_refs_missing", "loop_source_refs_empty"}
    ),
}
_EXPECTED_MANIFEST_KEYS = frozenset(
    {
        "attested_by_operator",
        "canonical_instance",
        "sole_relation_id",
        "participant_user_id",
        "attested_total",
        "attested_by_table",
    }
)


@dataclass(frozen=True)
class CanonicalRelationRecord:
    created_at: datetime
    relation_id: str
    participant_user_id: str


@dataclass(frozen=True)
class ForeignRelationRecord:
    created_at: datetime
    relation_id: str
    agent_instance: str
    participant_user_id: str


@dataclass
class SoleRelationContext:
    canonical_instance: str
    relation_id: str
    user_id: str
    canonical_relations: Tuple[CanonicalRelationRecord, ...]
    bounded_conflict_dt: Optional[datetime] = None
    bounded_conflict_table: Optional[str] = None
    history_errors: Tuple[str, ...] = ()
    attested_map: Dict[str, str] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)

    def record_error(self, code: str) -> None:
        if code not in self.errors:
            self.errors.append(code)


def _load_relations_timelines(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
) -> Tuple[Tuple[CanonicalRelationRecord, ...], Tuple[ForeignRelationRecord, ...]]:
    clean_canonical = str(canonical_instance or "").strip()
    if not clean_canonical:
        raise ValueError("legacy_diary_sole_relation_unavailable:canonical_empty")
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_relations' LIMIT 1"
    ).fetchone()
    if exists is None:
        raise ValueError("legacy_diary_sole_relation_unavailable:table_missing")
    col_info = conn.execute("PRAGMA table_info(agent_relations)").fetchall()
    col_types = {str(row[1]): _normalize_sql_type(row[2]) for row in col_info}
    required_scope = ("relation_id", "agent_instance", "participant_user_id")
    if not (set(required_scope) | {"created_at"}) <= set(col_types):
        raise ValueError("legacy_diary_sole_relation_unavailable:column_missing")
    if any(col_types[c] not in _COMPATIBLE_SCOPE_TYPES for c in required_scope):
        raise ValueError("legacy_diary_sole_relation_unavailable:column_type_incompatible")
    if col_types["created_at"] not in _COMPATIBLE_TS_TYPES:
        raise ValueError("legacy_diary_sole_relation_unavailable:column_type_incompatible")

    canonical_records: List[CanonicalRelationRecord] = []
    foreign_records: List[ForeignRelationRecord] = []
    rows = conn.execute(
        "SELECT relation_id, agent_instance, participant_user_id, created_at "
        "FROM agent_relations"
    ).fetchall()
    for raw_rel_id, raw_inst, raw_participant, raw_created in rows:
        inst = str(raw_inst or "").strip() if raw_inst is not None else ""
        if not inst:
            raise ValueError("legacy_diary_sole_relation_unavailable:blank_agent_instance")
        rid = str(raw_rel_id or "").strip() if raw_rel_id is not None else ""
        rel_dt = parse_utc_timestamp(raw_created)
        participant = str(raw_participant or "").strip() if raw_participant is not None else ""
        if inst != clean_canonical:
            # Only trust fully valid foreign Relations to recognize foreign-instance rows.
            if rid and participant and rel_dt is not None:
                foreign_records.append(
                    ForeignRelationRecord(
                        created_at=rel_dt,
                        relation_id=rid,
                        agent_instance=inst,
                        participant_user_id=participant,
                    )
                )
            continue
        if not rid:
            raise ValueError("legacy_diary_sole_relation_unavailable:blank_relation_id")
        if rel_dt is None:
            raise ValueError(
                "legacy_diary_sole_relation_unavailable:invalid_relation_created_at"
            )
        if not participant:
            raise ValueError(
                "legacy_diary_sole_relation_unavailable:blank_participant_user_id"
            )
        canonical_records.append(
            CanonicalRelationRecord(
                created_at=rel_dt,
                relation_id=rid,
                participant_user_id=participant,
            )
        )
    canonical_records.sort(key=lambda rec: (rec.created_at, rec.relation_id))
    foreign_records.sort(key=lambda rec: (rec.created_at, rec.relation_id))
    return tuple(canonical_records), tuple(foreign_records)


def _load_canonical_relations_timeline(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
) -> Tuple[CanonicalRelationRecord, ...]:
    canonical_records, _ = _load_relations_timelines(
        conn, canonical_instance=canonical_instance
    )
    return canonical_records


def summarize_sole_relation_attestation(
    *,
    canonical_instance: str,
    relation_id: str,
    user_id: str,
    attested_map: Dict[str, str],
) -> Dict[str, Any]:
    """Build manifest-safe sole-Relation attestation metadata (counts only)."""
    counts: Dict[str, int] = {}
    for table in attested_map.values():
        counts[table] = counts.get(table, 0) + 1
    by_table = {k: counts[k] for k in sorted(counts)}
    return {
        "attested_by_operator": True,
        "canonical_instance": canonical_instance,
        "sole_relation_id": relation_id,
        "participant_user_id": user_id,
        "attested_total": sum(by_table.values()),
        "attested_by_table": by_table,
    }


def validate_sole_relation_record(
    record: Any,
    *,
    expected_instance: Optional[str] = None,
    expected_relation_id: Optional[str] = None,
    expected_user_id: Optional[str] = None,
) -> List[str]:
    """Validate structure of ``manifest['sole_relation_attestation']``."""
    if not isinstance(record, dict):
        return ["manifest_sole_relation_invalid"]
    errors: List[str] = []
    if set(record.keys()) != _EXPECTED_MANIFEST_KEYS:
        errors.append("manifest_sole_relation_keys_invalid")
    if record.get("attested_by_operator") is not True:
        errors.append("manifest_sole_relation_operator_flag_invalid")
    inst = record.get("canonical_instance")
    if not isinstance(inst, str) or not inst.strip():
        errors.append("manifest_sole_relation_instance_invalid")
    elif expected_instance and inst != expected_instance:
        errors.append("manifest_sole_relation_instance_mismatch")
    rid = record.get("sole_relation_id")
    if not isinstance(rid, str) or not rid.strip():
        errors.append("manifest_sole_relation_id_invalid")
    elif expected_relation_id and rid != expected_relation_id:
        errors.append("manifest_sole_relation_id_mismatch")
    uid = record.get("participant_user_id")
    if not isinstance(uid, str) or not uid.strip():
        errors.append("manifest_sole_relation_user_invalid")
    elif expected_user_id and uid != expected_user_id:
        errors.append("manifest_sole_relation_user_mismatch")
    total = record.get("attested_total")
    by_table = record.get("attested_by_table")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        errors.append("manifest_sole_relation_total_invalid")
    if not isinstance(by_table, dict):
        errors.append("manifest_sole_relation_counts_invalid")
    else:
        running = 0
        for tbl, cnt in by_table.items():
            if (
                not isinstance(tbl, str)
                or tbl not in SOLE_RELATION_ATTESTABLE_TABLES
                or isinstance(cnt, bool)
                or not isinstance(cnt, int)
                or cnt < 0
            ):
                errors.append("manifest_sole_relation_counts_invalid")
                running = -1
                break
            running += cnt
        if running >= 0 and isinstance(total, int) and not isinstance(total, bool) and running != total:
            errors.append("manifest_sole_relation_total_mismatch")
    return list(dict.fromkeys(errors))


def compare_live_sole_relation_attestation(
    *,
    manifest_record: Dict[str, Any],
    canonical_instance: str,
    relation_id: str,
    user_id: str,
    live_attested_map: Dict[str, str],
) -> List[str]:
    """Compare live-derived sole-Relation attestation against manifest record."""
    errors: List[str] = []
    live_summary = summarize_sole_relation_attestation(
        canonical_instance=canonical_instance,
        relation_id=relation_id,
        user_id=user_id,
        attested_map=live_attested_map,
    )
    if manifest_record.get("canonical_instance") != live_summary["canonical_instance"]:
        errors.append("sole_relation_instance_mismatch")
    if manifest_record.get("sole_relation_id") != live_summary["sole_relation_id"]:
        errors.append("sole_relation_id_mismatch")
    if manifest_record.get("participant_user_id") != live_summary["participant_user_id"]:
        errors.append("sole_relation_user_mismatch")
    if manifest_record.get("attested_total") != live_summary["attested_total"]:
        errors.append("sole_relation_total_mismatch")
    if manifest_record.get("attested_by_table") != live_summary["attested_by_table"]:
        errors.append("sole_relation_counts_mismatch")
    return errors


def prepare_sole_relation_context(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
    relation_id: str,
    user_id: str,
    prior_record: Any = None,
    has_prior_record: bool = False,
    require_valid: bool,
) -> Tuple[Optional[SoleRelationContext], List[str]]:
    """Build sole-Relation proof context from SQLite ``agent_relations``."""
    clean_instance = str(canonical_instance or "").strip()
    clean_relation = str(relation_id or "").strip()
    clean_user = str(user_id or "").strip()
    if require_valid and has_prior_record:
        struct_errors = validate_sole_relation_record(
            prior_record,
            expected_instance=clean_instance,
            expected_relation_id=clean_relation,
            expected_user_id=clean_user,
        )
        if struct_errors:
            raise ValueError(
                "legacy_diary_sole_relation_manifest_invalid:" + ",".join(struct_errors)
            )
    try:
        timeline, foreign_timeline = _load_relations_timelines(
            conn, canonical_instance=clean_instance
        )
    except ValueError as exc:
        if require_valid:
            raise
        return None, [str(exc)]
    history = scan_sole_relation_history(
        conn,
        canonical_instance=clean_instance,
        canonical_relation_id=clean_relation,
        canonical_user_id=clean_user,
        canonical_relations=timeline,
        foreign_relations=foreign_timeline,
        parse_ts=parse_utc_timestamp,
    )
    blocking = history.blocking_errors
    if blocking:
        code = "legacy_diary_sole_relation_history_conflict:" + ",".join(blocking)
        if require_valid:
            raise ValueError(code)
        return (
            SoleRelationContext(
                canonical_instance=clean_instance,
                relation_id=clean_relation,
                user_id=clean_user,
                canonical_relations=timeline,
                bounded_conflict_dt=history.bounded_conflict_dt,
                bounded_conflict_table=history.bounded_conflict_table,
                history_errors=tuple(blocking),
            ),
            [code],
        )
    return (
        SoleRelationContext(
            canonical_instance=clean_instance,
            relation_id=clean_relation,
            user_id=clean_user,
            canonical_relations=timeline,
            bounded_conflict_dt=history.bounded_conflict_dt,
            bounded_conflict_table=history.bounded_conflict_table,
        ),
        [],
    )


def apply_sole_relation_to_row_gaps(
    *,
    table: str,
    handle: str,
    row: Dict[str, Any],
    row_gaps: List[str],
    reasons: List[str],
    ctx: Optional[SoleRelationContext],
) -> List[str]:
    """Filter eligible sole-Relation gaps when explicit attestation is active.

    Never clears conflicts, non-eligible gaps, empty/padded/foreign instances,
    empty/mismatched ``user_id``, invalid row timestamps, or rows where the
    canonical instance does not have EXACTLY ONE matching Relation created at
    or before the row timestamp.
    """
    if ctx is None or not row_gaps or reasons:
        return row_gaps
    allowed = _ALLOWED_SOLE_GAPS.get(table)
    if not allowed:
        return row_gaps
    eligible = [gap for gap in row_gaps if gap in allowed]
    if not eligible:
        return row_gaps
    # Exact canonical instance match required (no strip, no blank, no foreign).
    raw_inst = row.get("agent_instance")
    if not isinstance(raw_inst, str) or raw_inst != ctx.canonical_instance:
        return row_gaps
    # When table has user_id, require exact match and forbid missing/empty.
    if "user_column_missing" in row_gaps or "user_id_empty" in row_gaps:
        return row_gaps
    if "user_id" in row:
        raw_user = row.get("user_id")
        if not isinstance(raw_user, str) or not raw_user or raw_user != ctx.user_id:
            return row_gaps

    ts_col = timestamp_column_for_table(table)
    if not ts_col or ts_col not in row:
        ctx.record_error(f"sole_relation_timestamp_column_missing:{handle}")
        return row_gaps
    row_dt = parse_utc_timestamp(row.get(ts_col))
    if row_dt is None:
        ctx.record_error(f"sole_relation_row_timestamp_invalid:{handle}")
        return row_gaps

    if ctx.history_errors:
        ctx.record_error(
            "sole_relation_history_conflict:" + ",".join(ctx.history_errors)
        )
        return row_gaps
    if ctx.bounded_conflict_dt is not None and row_dt >= ctx.bounded_conflict_dt:
        ctx.record_error(
            f"sole_relation_history_conflict_before_row:{handle}:{ctx.bounded_conflict_table or 'unknown'}"
        )
        return row_gaps

    matching = [rec for rec in ctx.canonical_relations if rec.created_at <= row_dt]
    if len(matching) != 1:
        ctx.record_error(f"sole_relation_count_invalid:{handle}:count={len(matching)}")
        return row_gaps
    sole = matching[0]
    if sole.relation_id != ctx.relation_id:
        ctx.record_error(f"sole_relation_id_mismatch:{handle}")
        return row_gaps
    if sole.participant_user_id != ctx.user_id:
        ctx.record_error(f"sole_relation_participant_mismatch:{handle}")
        return row_gaps

    ctx.attested_map[handle] = table
    return [gap for gap in row_gaps if gap not in allowed]
