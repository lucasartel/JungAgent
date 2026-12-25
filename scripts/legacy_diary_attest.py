"""Pre-multiinstance owner attestation helpers for legacy ``jung_v1`` migration.

When an operator explicitly passes ``--attest-pre-multiinstance-owner`` together
with ``--confirm-legacy-owner``, unlabeled legacy rows created strictly BEFORE
the earliest ``agent_relations`` row of any non-canonical instance may be
attested as belonging to the canonical root instance.

Guards:
- The cutoff is ALWAYS derived from ``agent_relations`` (never hardcoded).
- If the cutoff cannot be derived unambiguously, attestation aborts fail-closed.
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
_META_ATTESTABLE_GAPS = frozenset({"relation_column_missing", "instance_empty"})
_LOOP_ATTESTABLE_GAPS = frozenset(
    {"loop_source_refs_missing", "loop_source_refs_empty", "instance_empty"}
)
_DREAM_ATTESTABLE_GAPS = frozenset({"instance_empty"})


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
) -> Tuple[str, datetime, str]:
    """Derive earliest non-canonical ``agent_relations.created_at`` as UTC cutoff.

    Returns ``(cutoff_iso, cutoff_dt, source_relation_id)``. Raises ``ValueError``
    whenever the schema, rows, or timestamps cannot establish a single unambiguous
    cutoff instant.
    """
    clean_canonical = str(canonical_instance or "").strip()
    if not clean_canonical:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:canonical_empty")
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_relations' LIMIT 1"
    ).fetchone()
    if exists is None:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:table_missing")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(agent_relations)").fetchall()}
    if not {"relation_id", "agent_instance", "created_at"} <= cols:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:column_missing")

    rows = conn.execute(
        "SELECT relation_id, agent_instance, created_at FROM agent_relations"
    ).fetchall()
    candidates: List[Tuple[datetime, str]] = []
    for raw in rows:
        rel_id = str(raw[0] or "").strip()
        inst = str(raw[1] or "").strip() if raw[1] is not None else ""
        created_at = raw[2]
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
        dt = parse_utc_timestamp(created_at)
        if dt is None:
            raise ValueError(
                f"legacy_diary_multiinstance_cutoff_unavailable:invalid_created_at:{rel_id or 'unknown'}"
            )
        candidates.append((dt, rel_id))

    if not candidates:
        raise ValueError(
            "legacy_diary_multiinstance_cutoff_unavailable:no_other_instance_relation"
        )
    earliest_dt, earliest_rel_id = min(candidates, key=lambda item: (item[0], item[1]))
    return earliest_dt.isoformat(), earliest_dt, earliest_rel_id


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
    cutoff_source_relation_id: str,
    attested_map: Dict[str, str],
) -> Dict[str, Any]:
    """Build manifest-safe attestation metadata (counts only, no content)."""
    clean_rel = str(cutoff_source_relation_id or "").strip()
    if not clean_rel:
        raise ValueError("legacy_diary_multiinstance_cutoff_unavailable:blank_relation_id")
    counts: Dict[str, int] = {}
    for table in attested_map.values():
        counts[table] = counts.get(table, 0) + 1
    by_table = {k: counts[k] for k in sorted(counts)}
    return {
        "attested_by_operator": True,
        "canonical_instance": canonical_instance,
        "cutoff_created_at": cutoff_iso,
        "cutoff_source_relation_id": clean_rel,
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
    rel_id = record.get("cutoff_source_relation_id")
    if not isinstance(rel_id, str) or not rel_id.strip():
        errors.append("manifest_attestation_source_relation_invalid")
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
    live_rel_id: str,
    live_attested_map: Dict[str, str],
) -> List[str]:
    """Compare live-derived cutoff and attested counts against manifest record."""
    errors: List[str] = []
    manifest_dt = parse_utc_timestamp(manifest_attestation.get("cutoff_created_at"))
    if manifest_dt is None or manifest_dt != live_dt:
        errors.append(
            f"attestation_cutoff_mismatch:{manifest_attestation.get('cutoff_created_at')}!={live_iso}"
        )
    if str(manifest_attestation.get("cutoff_source_relation_id") or "").strip() != live_rel_id:
        errors.append("attestation_source_relation_mismatch")
    live_summary = summarize_attestation(
        canonical_instance=canonical_instance,
        cutoff_iso=live_iso,
        cutoff_source_relation_id=live_rel_id,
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
) -> Tuple[Optional[str], Optional[datetime], Optional[str], Optional[Dict[str, str]], List[str]]:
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
        cutoff_iso, cutoff_dt, cutoff_rel_id = derive_pre_multiinstance_cutoff(
            conn, canonical_instance=canonical_instance
        )
    except ValueError as exc:
        if require_match:
            raise
        return None, None, None, None, [str(exc)]
    if require_match and has_prior_attestation:
        prior_dt = parse_utc_timestamp(prior_attestation.get("cutoff_created_at"))
        if (
            not cutoff_rel_id
            or prior_dt != cutoff_dt
            or str(prior_attestation.get("cutoff_source_relation_id") or "").strip() != cutoff_rel_id
        ):
            raise ValueError("legacy_diary_attestation_cutoff_mismatch")
    return cutoff_iso, cutoff_dt, cutoff_rel_id, {}, []
