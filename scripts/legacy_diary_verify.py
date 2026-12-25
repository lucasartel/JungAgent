"""Integrity checks for ``verify_legacy_agent_diary``.

Extracted from ``scripts/migrate_legacy_agent_diary.py`` to keep both modules
well under 500 lines. Validates manifest structure, source-to-manifest set
equality, file hashes/sizes, and sanitization audit consistency.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from scripts.legacy_diary_fs import (
    ORIGIN_CLASS_MIGRATED_LEGACY,
    LegacyFileSnapshot,
    assert_no_symlink_in_path,
    assert_within,
    file_sha256_and_size,
    validate_manifest_integrity,
)
from scripts.legacy_diary_sanitize import extract_handles_from_text, verify_sanitized_entry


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
) -> Tuple[bool, bool, bool]:
    """Return ``(ok, is_sanitized, has_unaccounted_conflict)`` for one file."""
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
