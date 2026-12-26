"""Integrity checks for ``verify_legacy_agent_diary``.

Extracted from ``scripts/migrate_legacy_agent_diary.py`` to keep both modules
well under 500 lines. Validates manifest structure, source-to-manifest set
equality, file hashes/sizes, and sanitization audit consistency.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from scripts.legacy_diary_attest import (
    apply_attestation_to_row_gaps,
    timestamp_column_for_table,
)
from scripts.legacy_diary_sole_relation import (
    SoleRelationContext,
    apply_sole_relation_to_row_gaps,
)

from scripts.legacy_diary_fs import (
    ORIGIN_CLASS_MIGRATED_LEGACY,
    LegacyFileSnapshot,
    assert_no_symlink_in_path,
    assert_within,
    file_sha256_and_size,
    validate_manifest_integrity,
)
from scripts.legacy_diary_merge import (
    MERGE_MODE_PRESERVE_DEST,
    MERGE_MODE_TIMELINE_UNION,
    verify_merged_timeline_entry,
    verify_preserved_dest_entry,
)
from scripts.legacy_diary_sanitize import extract_handles_from_text, verify_sanitized_entry

_MAX_LOOP_PROVENANCE_DEPTH = 16


def parse_loop_source_refs(
    raw_value: Any,
    handle_re: re.Pattern[str],
) -> Tuple[List[str], List[str]]:
    """Parse ``consciousness_loop_phase_results.source_refs`` fail-closed.

    Returns ``(valid_handles, gap_reasons)``. Historical ``NULL``, empty values,
    invalid JSON, non-lists, non-strings, or unrecognized handles produce gaps.
    """
    if raw_value is None:
        return [], ["loop_source_refs_missing"]
    if not isinstance(raw_value, str) or not raw_value.strip():
        return [], ["loop_source_refs_empty"]
    try:
        parsed = json.loads(raw_value)
    except json.JSONDecodeError:
        return [], ["loop_source_refs_invalid"]
    if not isinstance(parsed, list):
        return [], ["loop_source_refs_invalid"]
    if not parsed:
        return [], ["loop_source_refs_empty"]
    valid: List[str] = []
    gaps: List[str] = []
    for item in parsed:
        if not isinstance(item, str):
            gaps.append("loop_source_refs_invalid")
            continue
        clean = item.strip()
        if not clean:
            gaps.append("loop_source_refs_invalid")
            continue
        if not handle_re.fullmatch(clean):
            gaps.append(f"loop_source_ref_unverifiable:{clean}")
            continue
        if clean not in valid:
            valid.append(clean)
    return valid, list(dict.fromkeys(gaps))


def _table_columns_cached(
    conn: sqlite3.Connection,
    table_name: str,
    cache: Dict[str, Optional[set[str]]],
) -> Optional[set[str]]:
    if table_name not in cache:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
            (table_name,),
        ).fetchone() is not None
        if not exists:
            cache[table_name] = None
        else:
            cache[table_name] = {
                row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()
            }
    return cache[table_name]


def check_source_handle_provenance(
    conn: sqlite3.Connection,
    kind: str,
    row_id: int,
    *,
    source_table_map: Dict[str, Tuple[str, Optional[str], Optional[str], Optional[str]]],
    legacy_null_allowed_cols: frozenset[str],
    handle_re: re.Pattern[str],
    instance: str,
    relation_id: str,
    user_id: str,
    table_cache: Dict[str, Optional[set[str]]],
    result_cache: Dict[Tuple[str, int], Tuple[str, List[str], List[str], bool]],
    visiting: set[str],
    depth: int = 0,
    attestation_cutoff_dt: Optional[datetime] = None,
    attested_map: Optional[Dict[str, str]] = None,
    sole_relation_ctx: Optional[SoleRelationContext] = None,
) -> Tuple[str, List[str], List[str], bool]:
    """Verify one source handle (recursively checking ``loop`` ``source_refs``).

    Returns ``(status, conflict_reasons, gap_reasons, used_legacy_null)`` where
    ``status`` is ``matched``, ``missing_table``, ``missing_row``, ``conflict``,
    or ``unverified``.
    """
    cache_key = (kind, row_id)
    if cache_key in result_cache:
        st, c_reasons, g_reasons, legacy = result_cache[cache_key]
        return st, list(c_reasons), list(g_reasons), legacy

    table, user_col, inst_col, rel_col = source_table_map[kind]
    cols = _table_columns_cached(conn, table, table_cache)
    if cols is None:
        return "missing_table", [], [], False

    scope_checks = (
        (user_col, user_id, "user_mismatch", "user_column_missing", "user_id_empty"),
        (inst_col, instance, "instance_mismatch", "instance_column_missing", "instance_empty"),
        (rel_col, relation_id, "relation_mismatch", "relation_column_missing", "relation_id_empty"),
    )
    select_cols = ["id"] + [c for c in (user_col, inst_col, rel_col) if c and c in cols]
    if kind == "loop" and "source_refs" in cols:
        select_cols.append("source_refs")
    ts_col = timestamp_column_for_table(table)
    if (attestation_cutoff_dt is not None or sole_relation_ctx is not None) and ts_col and ts_col in cols and ts_col not in select_cols:
        select_cols.append(ts_col)
    sql = f"SELECT {', '.join(select_cols)} FROM {table} WHERE id = ? LIMIT 1"
    raw = conn.execute(sql, (row_id,)).fetchone()
    if raw is None:
        return "missing_row", [], [], False

    row = {col: raw[i] for i, col in enumerate(select_cols)}
    reasons: List[str] = []
    row_gaps: List[str] = []
    used_legacy_null = False
    for col, expected, tag, missing_reason, empty_reason in scope_checks:
        if not col:
            continue
        if col not in row:
            row_gaps.append(missing_reason)
            continue
        raw_val = row[col]
        if raw_val is None:
            if col in legacy_null_allowed_cols:
                used_legacy_null = True
            else:
                row_gaps.append(empty_reason)
            continue
        val = str(raw_val).strip()
        if not val:
            row_gaps.append(empty_reason)
        elif val != expected:
            reasons.append(f"{tag}:{val}")

    hit_transient = False
    if kind == "loop" and not reasons:
        if "source_refs" not in row:
            row_gaps.append("loop_source_refs_column_missing")
        else:
            child_handles, parse_gaps = parse_loop_source_refs(row["source_refs"], handle_re)
            row_gaps.extend(parse_gaps)
            if depth >= _MAX_LOOP_PROVENANCE_DEPTH:
                row_gaps.append("loop_source_depth_exceeded")
                hit_transient = True
            else:
                handle = f"{kind}#{row_id}"
                visiting.add(handle)
                try:
                    for child_handle in child_handles:
                        if child_handle in visiting:
                            row_gaps.append(f"loop_source_cycle:{child_handle}")
                            hit_transient = True
                            continue
                        child_match = handle_re.fullmatch(child_handle)
                        if not child_match:
                            row_gaps.append(f"loop_source_ref_unverifiable:{child_handle}")
                            continue
                        child_kind, child_id = child_match.group(1), int(child_match.group(2))
                        c_status, c_reasons, c_gaps, c_legacy = check_source_handle_provenance(
                            conn,
                            child_kind,
                            child_id,
                            source_table_map=source_table_map,
                            legacy_null_allowed_cols=legacy_null_allowed_cols,
                            handle_re=handle_re,
                            instance=instance,
                            relation_id=relation_id,
                            user_id=user_id,
                            table_cache=table_cache,
                            result_cache=result_cache,
                            visiting=visiting,
                            depth=depth + 1,
                            attestation_cutoff_dt=attestation_cutoff_dt,
                            attested_map=attested_map,
                            sole_relation_ctx=sole_relation_ctx,
                        )
                        if c_legacy:
                            used_legacy_null = True
                        if c_status == "missing_table":
                            row_gaps.append(
                                f"loop_source_table_missing:{source_table_map[child_kind][0]}"
                            )
                        elif c_status == "missing_row":
                            row_gaps.append(f"loop_source_row_missing:{child_handle}")
                        else:
                            for cr in c_reasons:
                                reasons.append(f"loop_source_conflict:{child_handle}:{cr}")
                            for cg in c_gaps:
                                if "loop_source_cycle:" in cg or "loop_source_depth_exceeded" in cg:
                                    hit_transient = True
                                row_gaps.append(f"loop_source_unverified:{child_handle}:{cg}")
                finally:
                    visiting.discard(handle)

    row_gaps = list(dict.fromkeys(row_gaps))
    row_gaps = apply_attestation_to_row_gaps(
        table=table,
        handle=f"{kind}#{row_id}",
        row=row,
        row_gaps=row_gaps,
        reasons=reasons,
        cutoff_dt=attestation_cutoff_dt,
        attested_map=attested_map,
    )
    row_gaps = apply_sole_relation_to_row_gaps(
        table=table,
        handle=f"{kind}#{row_id}",
        row=row,
        row_gaps=row_gaps,
        reasons=reasons,
        ctx=sole_relation_ctx,
    )
    status = "conflict" if reasons else ("unverified" if row_gaps else "matched")
    outcome = (status, reasons, row_gaps, used_legacy_null)
    if not hit_transient:
        result_cache[cache_key] = (status, list(reasons), list(row_gaps), used_legacy_null)
    return outcome


def _verify_entry_match(
    snap: LegacyFileSnapshot,
    dest_hash: str,
    dest_size: int,
    entry: Dict[str, Any],
    audit: Dict[str, Any],
    *,
    manifest_drop: bool,
    manifest_omitted: set[str],
    live_conflicts: set[str],
    dest_dir: Optional[Path] = None,
    root: Optional[Path] = None,
    manifest_merge: bool = False,
) -> Tuple[bool, bool, bool]:
    """Return ``(ok, is_sanitized, has_unaccounted_conflict)`` for one file."""
    merge_mode = entry.get("merge_mode")
    if merge_mode is not None:
        if entry.get("origin_class") != ORIGIN_CLASS_MIGRATED_LEGACY or dest_dir is None or root is None:
            return False, entry.get("sanitized") is True, False
        if merge_mode == MERGE_MODE_TIMELINE_UNION:
            return verify_merged_timeline_entry(
                rel_path=snap.rel_path,
                source_bytes=snap.raw_bytes,
                source_sha256=snap.sha256,
                dest_dir=dest_dir,
                root=root,
                dest_hash=dest_hash,
                dest_size=dest_size,
                entry=entry,
                audit=audit,
                manifest_merge=manifest_merge,
                manifest_drop=manifest_drop,
                manifest_omitted=manifest_omitted,
                live_conflicts=live_conflicts,
            )
        if merge_mode == MERGE_MODE_PRESERVE_DEST:
            return verify_preserved_dest_entry(
                rel_path=snap.rel_path,
                source_bytes=snap.raw_bytes,
                source_sha256=snap.sha256,
                dest_dir=dest_dir,
                root=root,
                dest_hash=dest_hash,
                dest_size=dest_size,
                entry=entry,
                manifest_merge=manifest_merge,
                live_conflicts=live_conflicts,
            )
        return False, entry.get("sanitized") is True, False
    entry_bytes = entry.get("bytes")
    if (
        entry.get("status") not in ("copied", "identical")
        or entry.get("origin_class") != ORIGIN_CLASS_MIGRATED_LEGACY
        or entry.get("sha256") != dest_hash
        or isinstance(entry_bytes, bool)
        or not isinstance(entry_bytes, int)
        or entry_bytes != dest_size
    ):
        return False, False, False
    if entry.get("sanitized") is True:
        src_bytes = entry.get("source_bytes")
        if src_bytes is not None and (
            isinstance(src_bytes, bool)
            or not isinstance(src_bytes, int)
            or src_bytes != snap.size
        ):
            return False, True, False
        ok_san = verify_sanitized_entry(
            rel_path=snap.rel_path,
            source_bytes=snap.raw_bytes,
            source_sha256=snap.sha256,
            destination_sha256=dest_hash,
            entry=entry,
            audit=audit,
            manifest_drop=manifest_drop,
            manifest_omitted=manifest_omitted,
            live_conflicts=live_conflicts,
        )
        return ok_san, True, False
    unaccounted = bool(
        extract_handles_from_text(snap.rel_path, snap.raw_bytes.decode("utf-8"))
        & live_conflicts
    )
    ok_raw = snap.sha256 == dest_hash and snap.size == dest_size and not unaccounted
    return ok_raw, False, unaccounted


def verify_manifest_and_snapshots(
    *,
    root: Path,
    dest_dir: Path,
    existing_manifest: Optional[Dict[str, Any]],
    snapshots: Sequence[LegacyFileSnapshot],
    allowed_top_level: Sequence[str],
    check_provenance: Callable[[], Tuple[set[str], List[str]]],
) -> Dict[str, Any]:
    """Validate manifest, provenance, and every source/destination file pair."""
    manifest_status = (
        str(existing_manifest.get("status") or "in_progress")
        if existing_manifest
        else None
    )
    manifest_files: Dict[str, Dict[str, Any]] = {}
    manifest_omissions: Dict[str, Dict[str, Any]] = {}
    manifest_omitted: set[str] = set()
    manifest_errors: List[str] = []
    manifest_drop = bool(
        existing_manifest and existing_manifest.get("drop_conflicting_sources") is True
    )
    manifest_merge = bool(
        existing_manifest and existing_manifest.get("merge_existing_destination") is True
    )
    if existing_manifest is not None:
        manifest_files, manifest_omissions, manifest_omitted, manifest_errors = (
            validate_manifest_integrity(
                existing_manifest,
                allowed_top_level=allowed_top_level,
                manifest_status=manifest_status,
            )
        )

    snap_by_path = {s.rel_path: s for s in snapshots}
    source_paths, manifest_paths = set(snap_by_path), set(manifest_files)
    missing_from_manifest = sorted(source_paths - manifest_paths)
    missing_sources = sorted(manifest_paths - source_paths)
    live_conflicts: set[str] = set()
    provenance_gaps: List[str] = []
    if snapshots:
        live_conflicts, provenance_gaps = check_provenance()

    missing: List[str] = []
    mismatches: List[str] = []
    unaccounted_conflicts: List[str] = []
    sanitized_verified = 0
    for rel_path in sorted(source_paths | manifest_paths):
        destination = dest_dir / rel_path
        assert_no_symlink_in_path(destination, root)
        assert_within(destination, dest_dir, "legacy_diary_destination_outside_relation")
        if not destination.is_file():
            missing.append(rel_path)
            continue
        snap = snap_by_path.get(rel_path)
        entry = manifest_files.get(rel_path)
        if snap is None:
            continue
        if entry is None:
            if extract_handles_from_text(rel_path, snap.raw_bytes.decode("utf-8")) & live_conflicts:
                unaccounted_conflicts.append(rel_path)
            mismatches.append(rel_path)
            continue
        dest_hash, dest_size = file_sha256_and_size(destination)
        ok_item, is_san, unaccounted = _verify_entry_match(
            snap,
            dest_hash,
            dest_size,
            entry,
            manifest_omissions.get(rel_path) or {},
            manifest_drop=manifest_drop,
            manifest_omitted=manifest_omitted,
            live_conflicts=live_conflicts,
            dest_dir=dest_dir,
            root=root,
            manifest_merge=manifest_merge,
        )
        if unaccounted:
            unaccounted_conflicts.append(rel_path)
        if not ok_item:
            mismatches.append(rel_path)
        elif is_san:
            sanitized_verified += 1

    return {
        "checked": len(snapshots),
        "sanitized_verified": sanitized_verified,
        "missing": missing,
        "missing_sources": missing_sources,
        "missing_from_manifest": missing_from_manifest,
        "mismatches": mismatches,
        "manifest_errors": manifest_errors,
        "provenance_gaps": provenance_gaps,
        "unaccounted_conflicts": unaccounted_conflicts,
        "manifest_present": existing_manifest is not None,
        "manifest_status": manifest_status,
        "ok": (
            manifest_status == "complete"
            and bool(manifest_files)
            and not manifest_errors
            and not missing
            and not missing_sources
            and not missing_from_manifest
            and not mismatches
            and not provenance_gaps
            and not unaccounted_conflicts
        ),
    }
