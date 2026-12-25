"""Pre-multiinstance owner attestation helpers for legacy ``jung_v1`` migration.

When an operator explicitly passes ``--attest-pre-multiinstance-owner`` together
with ``--confirm-legacy-owner``, unlabeled legacy rows created strictly BEFORE
the earliest non-canonical instance creation timestamp across
``agent_instances`` and ``agent_relations`` may be attested as belonging to the
canonical root instance.

Guards:
- Both ``agent_instances`` and ``agent_relations`` must exist with valid
  timestamps (never hardcoded); every non-canonical instance referenced in
  ``agent_relations`` must also have a valid record in ``agent_instances``.
- If either source is missing, incomplete, or ambiguous, attestation aborts
  fail-closed.
- Rows with another user, another instance, another Relation, missing/invalid
  timestamp, or timestamp ``>=`` the derived cutoff are never attested.
- Only specific pre-multiinstance gaps are eligible: ``instance_empty`` on the
  three affected tables, ``relation_column_missing`` on
  ``agent_meta_consciousness``, and ``loop_source_refs_missing`` /
  ``loop_source_refs_empty`` on ``consciousness_loop_phase_results``.
- Manifest records only metadata and per-table integer counts (no intimate text).
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

ATTESTABLE_TABLES = frozenset(
    {
        "agent_dreams",
        "agent_meta_consciousness",
        "consciousness_loop_phase_results",
    }
)
_TABLE_TIMESTAMP_COL: Dict[str, str] = {
    "agent_dreams": "created_at",
    "agent_meta_consciousness": "created_at",
    "consciousness_loop_phase_results": "created_at",
}
_TABLE_RELATION_COL: Dict[str, str] = {
    "agent_dreams": "origin_relation_id",
    "agent_meta_consciousness": "relation_id",
    "consciousness_loop_phase_results": "relation_id",
}
_META_ATTESTABLE_GAPS = frozenset({"relation_column_missing", "instance_empty"})
_LOOP_ATTESTABLE_GAPS = frozenset(
    {"loop_source_refs_missing", "loop_source_refs_empty", "instance_empty"}
)
_DREAM_ATTESTABLE_GAPS = frozenset({"instance_empty"})
VALID_CUTOFF_SOURCE_TABLES = frozenset({"agent_instances", "agent_relations"})


def parse_utc_timestamp(raw: Any) -> Optional[datetime]:
    """Parse a full DB datetime string into timezone-aware UTC, else ``None``.

    Date-only strings (without a time component) are rejected to avoid ambiguity
    around the multi-instance cutoff instant.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or ("T" not in text and " " not in text and "t" not in text):
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def timestamp_column_for_table(table: str) -> Optional[str]:
    return _TABLE_TIMESTAMP_COL.get(table)


def _allowed_gaps_for_table(table: str) -> frozenset[str]:
    if table == "agent_dreams":
        return _DREAM_ATTESTABLE_GAPS
    if table == "agent_meta_consciousness":
        return _META_ATTESTABLE_GAPS
    if table == "consciousness_loop_phase_results":
        return _LOOP_ATTESTABLE_GAPS
    return frozenset()


def derive_pre_multiinstance_cutoff(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
) -> Tuple[str, datetime, str, str]:
    """Derive earliest non-canonical timestamp from ``agent_instances`` and ``agent_relations``.

    Returns ``(cutoff_iso, cutoff_dt, source_table, source_id)``. Raises
    ``ValueError`` whenever either table is missing, incomplete, inconsistent,
    or contains invalid timestamps that prevent proving when multi-instance
    operation began.
    """
    clean_canonical = str(canonical_instance or "").strip()
    if not clean_canonical:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:canonical_empty")
    inst_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_instances' LIMIT 1"
    ).fetchone()
    if inst_exists is None:
        raise ValueError(
            "legacy_diary_multiinstance_cutoff_unavailable:agent_instances_table_missing"
        )
    inst_cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_instances)").fetchall()}
    if not {"instance_id", "created_at"} <= inst_cols:
        raise ValueError(
            "legacy_diary_multiinstance_cutoff_unavailable:agent_instances_column_missing"
        )
    rel_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_relations' LIMIT 1"
    ).fetchone()
    if rel_exists is None:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:table_missing")
    rel_cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_relations)").fetchall()}
    if not {"relation_id", "agent_instance", "created_at"} <= rel_cols:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:column_missing")

    candidates: List[Tuple[datetime, str, str]] = []
    registered_noncanonical: set[str] = set()
    inst_rows = conn.execute(
        "SELECT instance_id, created_at FROM agent_instances"
    ).fetchall()
    for raw in inst_rows:
        inst = str(raw[0] or "").strip() if raw[0] is not None else ""
        if not inst:
            raise ValueError(
                "legacy_diary_multiinstance_cutoff_unavailable:blank_agent_instance"
            )
        if inst == clean_canonical:
            continue
        dt = parse_utc_timestamp(raw[1])
        if dt is None:
            raise ValueError(
                f"legacy_diary_multiinstance_cutoff_unavailable:invalid_instance_created_at:{inst}"
            )
        registered_noncanonical.add(inst)
        candidates.append((dt, "agent_instances", inst))

    rel_rows = conn.execute(
        "SELECT relation_id, agent_instance, created_at FROM agent_relations"
    ).fetchall()
    for raw in rel_rows:
        rel_id = str(raw[0] or "").strip() if raw[0] is not None else ""
        inst = str(raw[1] or "").strip() if raw[1] is not None else ""
        if not inst:
            raise ValueError(
                f"legacy_diary_multiinstance_cutoff_unavailable:blank_instance:{rel_id or 'unknown'}"
            )
        if inst == clean_canonical:
            continue
        if not rel_id:
            raise ValueError(
                f"legacy_diary_multiinstance_cutoff_unavailable:blank_relation_id:{inst}"
            )
        dt = parse_utc_timestamp(raw[2])
        if dt is None:
            raise ValueError(
                f"legacy_diary_multiinstance_cutoff_unavailable:invalid_created_at:{rel_id}"
            )
        if inst not in registered_noncanonical:
            raise ValueError(
                f"legacy_diary_multiinstance_cutoff_unavailable:missing_instance_record:{inst}"
            )
        candidates.append((dt, "agent_relations", rel_id))

    if not candidates:
        raise ValueError(
            "legacy_diary_multiinstance_cutoff_unavailable:no_other_instance"
        )
    earliest_dt, earliest_table, earliest_id = min(
        candidates,
        key=lambda item: (item[0], 0 if item[1] == "agent_instances" else 1, item[2]),
    )
    return earliest_dt.isoformat(), earliest_dt, earliest_table, earliest_id


def find_pre_cutoff_foreign_activity(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
    cutoff_dt: datetime,
    tables: List[str],
) -> List[str]:
    """Fail-closed scan for foreign-instance rows pre-cutoff or with bad timestamps.

    Before accepting any unlabeled row under attestation, checks every row in
    each requested attestable table whose ``agent_instance`` differs from
    ``canonical_instance`` or whose relation column references a Relation not
    owned by ``canonical_instance``. Returns count-only findings (no content)
    for rows created strictly before ``cutoff_dt``, rows with missing/invalid
    timestamps, or missing/incompatible table schemas.
    """
    clean_canonical = str(canonical_instance or "").strip()
    if not clean_canonical:
        return ["canonical_instance_empty"]
    target_tables = sorted(dict.fromkeys(tables))
    if not target_tables:
        return []
    rel_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_relations' LIMIT 1"
    ).fetchone()
    if rel_exists is None:
        return ["agent_relations:table_missing"]
    rel_cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_relations)").fetchall()}
    if not {"relation_id", "agent_instance"} <= rel_cols:
        return ["agent_relations:column_missing"]
    canonical_rel_ids: set[str] = set()
    for raw_rel_id, raw_inst in conn.execute(
        "SELECT relation_id, agent_instance FROM agent_relations"
    ).fetchall():
        rid = str(raw_rel_id or "").strip() if raw_rel_id is not None else ""
        inst = str(raw_inst or "").strip() if raw_inst is not None else ""
        if rid and inst == clean_canonical:
            canonical_rel_ids.add(rid)

    findings: List[str] = []
    for table in target_tables:
        if table not in ATTESTABLE_TABLES:
            findings.append(f"{table}:invalid_table")
            continue
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
            (table,),
        ).fetchone()
        if exists is None:
            findings.append(f"{table}:table_missing")
            continue
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "agent_instance" not in cols:
            findings.append(f"{table}:instance_column_missing")
            continue
        rel_col = _TABLE_RELATION_COL.get(table)
        has_rel_col = bool(rel_col and rel_col in cols)
        ts_col = timestamp_column_for_table(table)
        has_ts_col = bool(ts_col and ts_col in cols)
        if table == "agent_dreams" and not has_rel_col:
            findings.append(f"{table}:relation_column_missing")
        select_cols = ["agent_instance"]
        if has_rel_col and rel_col:
            select_cols.append(rel_col)
        if has_ts_col and ts_col:
            select_cols.append(ts_col)

        pre_cutoff = 0
        invalid_ts = 0
        missing_ts_col_foreign = 0
        for raw in conn.execute(f"SELECT {', '.join(select_cols)} FROM {table}").fetchall():
            idx = 0
            raw_inst = raw[idx]
            idx += 1
            inst_val = str(raw_inst or "").strip() if raw_inst is not None else ""
            rel_val = ""
            if has_rel_col:
                raw_rel = raw[idx]
                idx += 1
                rel_val = str(raw_rel or "").strip() if raw_rel is not None else ""
            is_foreign = bool(inst_val and inst_val != clean_canonical) or bool(
                rel_val and rel_val not in canonical_rel_ids
            )
            if not is_foreign:
                continue
            if not has_ts_col:
                missing_ts_col_foreign += 1
                continue
            row_dt = parse_utc_timestamp(raw[idx])
            if row_dt is None:
                invalid_ts += 1
            elif row_dt < cutoff_dt:
                pre_cutoff += 1
        parts: List[str] = []
        if pre_cutoff:
            parts.append(f"pre_cutoff={pre_cutoff}")
        if invalid_ts:
            parts.append(f"invalid_timestamp={invalid_ts}")
        if missing_ts_col_foreign:
            parts.append(f"timestamp_column_missing={missing_ts_col_foreign}")
        elif not has_ts_col:
            parts.append("timestamp_column_missing")
        if parts:
            findings.append(f"{table}:" + ":".join(parts))
    return findings


def apply_attestation_to_row_gaps(
    *,
    table: str,
    handle: str,
    row: Dict[str, Any],
    row_gaps: List[str],
    reasons: List[str],
    cutoff_dt: Optional[datetime],
    attested_map: Optional[Dict[str, str]],
) -> List[str]:
    """Filter eligible pre-cutoff gaps when explicit attestation is active.

    Never clears conflicts (``reasons`` non-empty), missing/invalid timestamps,
    timestamps ``>= cutoff_dt``, or gaps outside the table's allowed set.
    """
    if cutoff_dt is None or not row_gaps or reasons or table not in ATTESTABLE_TABLES:
        return row_gaps
    allowed = _allowed_gaps_for_table(table)
    if not allowed:
        return row_gaps
    ts_col = timestamp_column_for_table(table)
    row_dt = parse_utc_timestamp(row.get(ts_col)) if ts_col else None
    if row_dt is None or row_dt >= cutoff_dt:
        return row_gaps
    # Never attest when user_id or agent_instance column is missing, user_id is empty,
    # or relation_id column is missing on tables other than agent_meta_consciousness.
    blocking_gaps = {"user_column_missing", "user_id_empty", "instance_column_missing"}
    if table != "agent_meta_consciousness":
        blocking_gaps.add("relation_column_missing")
    if any(g in blocking_gaps for g in row_gaps):
        return row_gaps
    remaining: List[str] = []
    attested_any = False
    for gap in row_gaps:
        if gap in allowed:
            attested_any = True
        else:
            remaining.append(gap)
    if attested_any and attested_map is not None:
        attested_map[handle] = table
    return remaining


def summarize_attestation(
    *,
    canonical_instance: str,
    cutoff_iso: str,
    cutoff_source_table: str,
    cutoff_source_id: str,
    attested_map: Dict[str, str],
) -> Dict[str, Any]:
    """Build manifest-safe attestation metadata (counts only, no content)."""
    clean_table = str(cutoff_source_table or "").strip()
    clean_id = str(cutoff_source_id or "").strip()
    if clean_table not in VALID_CUTOFF_SOURCE_TABLES:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:invalid_source_table")
    if not clean_id:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:blank_source_id")
    counts: Dict[str, int] = {}
    for table in attested_map.values():
        counts[table] = counts.get(table, 0) + 1
    by_table = {k: counts[k] for k in sorted(counts)}
    return {
        "attested_by_operator": True,
        "canonical_instance": canonical_instance,
        "cutoff_created_at": cutoff_iso,
        "cutoff_source_table": clean_table,
        "cutoff_source_id": clean_id,
        "attested_total": sum(by_table.values()),
        "attested_by_table": by_table,
    }


def validate_attestation_record(
    record: Any,
    *,
    expected_instance: Optional[str] = None,
) -> List[str]:
    """Validate structure of ``manifest['pre_multiinstance_attestation']``."""
    if not isinstance(record, dict):
        return ["manifest_attestation_invalid"]
    errors: List[str] = []
    if record.get("attested_by_operator") is not True:
        errors.append("manifest_attestation_operator_flag_invalid")
    inst = record.get("canonical_instance")
    if not isinstance(inst, str) or not inst.strip():
        errors.append("manifest_attestation_instance_invalid")
    elif expected_instance and inst.strip() != expected_instance:
        errors.append("manifest_attestation_instance_mismatch")
    cutoff_raw = record.get("cutoff_created_at")
    if parse_utc_timestamp(cutoff_raw) is None:
        errors.append("manifest_attestation_cutoff_invalid")
    source_table = record.get("cutoff_source_table")
    if not isinstance(source_table, str) or source_table.strip() not in VALID_CUTOFF_SOURCE_TABLES:
        errors.append("manifest_attestation_source_table_invalid")
    source_id = record.get("cutoff_source_id")
    if not isinstance(source_id, str) or not source_id.strip():
        errors.append("manifest_attestation_source_id_invalid")
    total = record.get("attested_total")
    by_table = record.get("attested_by_table")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        errors.append("manifest_attestation_total_invalid")
    if not isinstance(by_table, dict):
        errors.append("manifest_attestation_counts_invalid")
    else:
        running = 0
        for tbl, cnt in by_table.items():
            if (
                not isinstance(tbl, str)
                or tbl not in ATTESTABLE_TABLES
                or isinstance(cnt, bool)
                or not isinstance(cnt, int)
                or cnt < 0
            ):
                errors.append("manifest_attestation_counts_invalid")
                running = -1
                break
            running += cnt
        if running >= 0 and isinstance(total, int) and not isinstance(total, bool) and running != total:
            errors.append("manifest_attestation_total_mismatch")
    return list(dict.fromkeys(errors))


def compare_live_attestation(
    *,
    manifest_attestation: Dict[str, Any],
    canonical_instance: str,
    live_iso: str,
    live_dt: datetime,
    live_source_table: str,
    live_source_id: str,
    live_attested_map: Dict[str, str],
) -> List[str]:
    """Compare live-derived cutoff and attested counts against manifest record."""
    errors: List[str] = []
    manifest_dt = parse_utc_timestamp(manifest_attestation.get("cutoff_created_at"))
    if manifest_dt is None or manifest_dt != live_dt:
        errors.append(
            f"attestation_cutoff_mismatch:{manifest_attestation.get('cutoff_created_at')}!={live_iso}"
        )
    if str(manifest_attestation.get("cutoff_source_table") or "").strip() != live_source_table:
        errors.append("attestation_source_table_mismatch")
    if str(manifest_attestation.get("cutoff_source_id") or "").strip() != live_source_id:
        errors.append("attestation_source_id_mismatch")
    live_summary = summarize_attestation(
        canonical_instance=canonical_instance,
        cutoff_iso=live_iso,
        cutoff_source_table=live_source_table,
        cutoff_source_id=live_source_id,
        attested_map=live_attested_map,
    )
    if live_summary["attested_total"] != manifest_attestation.get("attested_total"):
        errors.append("attestation_total_mismatch")
    if live_summary["attested_by_table"] != manifest_attestation.get("attested_by_table"):
        errors.append("attestation_counts_mismatch")
    return errors


def prepare_attestation_context(
    conn: sqlite3.Connection,
    *,
    canonical_instance: str,
    prior_attestation: Any,
    has_prior_attestation: bool = False,
    require_match: bool,
) -> Tuple[Optional[str], Optional[datetime], Optional[str], Optional[str], Optional[Dict[str, str]], List[str]]:
    """Derive live cutoff and validate against an existing manifest record.

    When ``require_match`` is True (apply/resume), raises ``ValueError`` on any
    error; otherwise (verify) returns the error list so verification fails
    closed with ``ok: false``.
    """
    if require_match and has_prior_attestation:
        struct_errors = validate_attestation_record(
            prior_attestation, expected_instance=canonical_instance
        )
        if struct_errors:
            raise ValueError(
                "legacy_diary_attestation_manifest_invalid:" + ",".join(struct_errors)
            )
    try:
        cutoff_iso, cutoff_dt, cutoff_source_table, cutoff_source_id = (
            derive_pre_multiinstance_cutoff(conn, canonical_instance=canonical_instance)
        )
    except ValueError as exc:
        if require_match:
            raise
        return None, None, None, None, None, [str(exc)]
    if require_match and has_prior_attestation:
        prior_dt = parse_utc_timestamp(prior_attestation.get("cutoff_created_at"))
        if (
            cutoff_source_table not in VALID_CUTOFF_SOURCE_TABLES
            or not cutoff_source_id
            or prior_dt != cutoff_dt
            or str(prior_attestation.get("cutoff_source_table") or "").strip() != cutoff_source_table
            or str(prior_attestation.get("cutoff_source_id") or "").strip() != cutoff_source_id
        ):
            raise ValueError("legacy_diary_attestation_cutoff_mismatch")
    return cutoff_iso, cutoff_dt, cutoff_source_table, cutoff_source_id, {}, []
