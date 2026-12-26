"""Opt-in safe merge helpers for existing destination diary files.

Used by ``scripts/migrate_legacy_agent_diary.py`` when the operator explicitly
passes ``--merge-existing-destination`` alongside ``--confirm-legacy-owner``.

Policies:
- ``timeline.json``: union of (optionally sanitized) legacy events and
  existing destination events, deduplicated only on identical JSON objects,
  sorted stably by date (legacy before destination on the same date), written
  via temp file + ``fsync`` + compare-and-swap + ``os.replace`` while keeping
  an untouched backup of the previous destination file alongside it.
- ``profile.md`` and ``profile_meta.json``: destination file prevails and is
  never modified; the legacy copy is saved alongside under a filename the
  runtime never reads (``profile.legacy.md`` / ``profile_meta.legacy.json``).
- Any other conflicting file remains blocking.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from agent_diary import timeline_lock
from scripts.legacy_diary_fs import (
    _fsync_dir,
    assert_no_symlink_in_path,
    assert_within,
    file_sha256_and_size,
    read_regular_file_bytes,
    sha256_bytes,
    sha256_file,
    write_bytes_no_overwrite,
)
from scripts.legacy_diary_sanitize import extract_handles_from_text, sanitize_legacy_file

logger = logging.getLogger(__name__)

MERGE_MODE_TIMELINE_UNION = "timeline_union"
MERGE_MODE_PRESERVE_DEST = "preserve_destination"
LEGACY_SIDECAR_NAMES: Dict[str, str] = {
    "profile.md": "profile.legacy.md",
    "profile_meta.json": "profile_meta.legacy.json",
}
TIMELINE_BACKUP_PREFIX = "timeline.pre_migration."
TIMELINE_BACKUP_SUFFIX = ".json"
_TIMELINE_BACKUP_RE = re.compile(r"^timeline\.pre_migration\.[0-9a-f]{12}\.json$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_TIMELINE_COUNT_KEYS = (
    "legacy_count",
    "dest_count",
    "result_count",
    "duplicate_count",
)


def timeline_backup_rel_path(dest_before_sha256: str) -> str:
    """Return a deterministic backup filename the app never reads."""
    return f"{TIMELINE_BACKUP_PREFIX}{dest_before_sha256[:12]}{TIMELINE_BACKUP_SUFFIX}"


def _canonical_event_key(event: Dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _event_date_sort_key(event: Dict[str, Any]) -> str:
    raw = event.get("date")
    if raw is None or not str(raw).strip():
        raw = event.get("timestamp")
    if raw is None:
        return ""
    text = str(raw).strip().replace("T", " ")
    return text[:10] if len(text) >= 10 else text


def parse_timeline_events(raw_bytes: bytes, *, label: str) -> List[Dict[str, Any]]:
    """Parse ``timeline.json`` fail-closed as a list of JSON objects."""
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"legacy_diary_merge_invalid_timeline:{label}:encoding") from exc

    dup_key = False

    def _pairs_hook(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
        nonlocal dup_key
        out: Dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                dup_key = True
            out[key] = value
        return out

    try:
        data = json.loads(text, object_pairs_hook=_pairs_hook)
    except json.JSONDecodeError as exc:
        raise ValueError(f"legacy_diary_merge_invalid_timeline:{label}:invalid_json") from exc
    if dup_key:
        raise ValueError(f"legacy_diary_merge_invalid_timeline:{label}:duplicate_key")
    if not isinstance(data, list):
        raise ValueError(f"legacy_diary_merge_invalid_timeline:{label}:not_a_list")
    if any(not isinstance(item, dict) for item in data):
        raise ValueError(f"legacy_diary_merge_invalid_timeline:{label}:non_object_item")
    return data


def merge_timeline_events(
    legacy_events: Sequence[Dict[str, Any]],
    dest_events: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], bytes, int]:
    """Return ``(merged_events, rendered_utf8_bytes, duplicate_count)``.

    Deduplicates strictly identical JSON objects, keeping legacy entries before
    destination entries when they share the same date (stable Timsort).
    """
    seen: Set[str] = set()
    combined: List[Dict[str, Any]] = []
    duplicate_count = 0
    for event in legacy_events:
        key = _canonical_event_key(event)
        if key in seen:
            duplicate_count += 1
            continue
        seen.add(key)
        combined.append(event)
    for event in dest_events:
        key = _canonical_event_key(event)
        if key in seen:
            duplicate_count += 1
            continue
        seen.add(key)
        combined.append(event)
    merged = sorted(combined, key=_event_date_sort_key)
    rendered = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return merged, rendered, duplicate_count


def plan_timeline_merge(legacy_bytes: bytes, dest_bytes: bytes) -> Dict[str, Any]:
    """Compute merged ``timeline.json`` payload and audit metadata in memory."""
    legacy_events = parse_timeline_events(legacy_bytes, label="legacy")
    dest_events = parse_timeline_events(dest_bytes, label="destination")
    merged, merged_bytes, duplicate_count = merge_timeline_events(legacy_events, dest_events)
    legacy_sha = sha256_bytes(legacy_bytes)
    dest_before_sha = sha256_bytes(dest_bytes)
    dest_after_sha = sha256_bytes(merged_bytes)
    backup_rel = timeline_backup_rel_path(dest_before_sha)
    return {
        "legacy_sha256": legacy_sha,
        "dest_before_sha256": dest_before_sha,
        "dest_after_sha256": dest_after_sha,
        "legacy_count": len(legacy_events),
        "dest_count": len(dest_events),
        "result_count": len(merged),
        "duplicate_count": duplicate_count,
        "backup_rel_path": backup_rel,
        "backup_sha256": dest_before_sha,
        "merged_bytes": merged_bytes,
        "merged_size": len(merged_bytes),
        "changed": dest_after_sha != dest_before_sha,
    }


def merge_details_from_plan(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Strip raw bytes from a merge plan for manifest and report output."""
    return {
        "legacy_sha256": plan["legacy_sha256"],
        "dest_before_sha256": plan["dest_before_sha256"],
        "dest_after_sha256": plan["dest_after_sha256"],
        "legacy_count": plan["legacy_count"],
        "dest_count": plan["dest_count"],
        "result_count": plan["result_count"],
        "duplicate_count": plan["duplicate_count"],
        "backup_rel_path": plan["backup_rel_path"],
        "backup_sha256": plan["backup_sha256"],
    }


def _check_cas_hash(destination: Path, expected_dest_sha256: str) -> None:
    try:
        live_hash = sha256_file(destination)
    except FileNotFoundError as exc:
        raise ValueError("legacy_diary_merge_cas_mismatch:timeline.json") from exc
    if live_hash != expected_dest_sha256:
        raise ValueError("legacy_diary_merge_cas_mismatch:timeline.json")


def atomic_write_timeline_with_cas(
    destination: Path,
    merged_bytes: bytes,
    *,
    expected_dest_sha256: str,
    backup_path: Path,
    backup_bytes: bytes,
    root: Path,
    dest_dir: Path,
    lock_held: bool = False,
    before_replace: Optional[Callable[[], None]] = None,
) -> None:
    """Atomically replace ``timeline.json`` after backup + compare-and-swap check.

    Acquires ``timeline_lock(dest_dir)`` unless the caller already holds it
    (``lock_held=True``). Calls ``before_replace`` (if given) after the backup
    is durably written and verified, and before the final CAS check and
    ``os.replace``.
    """
    assert_no_symlink_in_path(destination, root)
    assert_within(destination, dest_dir, "legacy_diary_destination_outside_relation")
    assert_no_symlink_in_path(backup_path, root)
    assert_within(backup_path, dest_dir, "legacy_diary_destination_outside_relation")

    lock_cm = contextlib.nullcontext() if lock_held else timeline_lock(dest_dir)
    with lock_cm:
        fd, tmp_name = tempfile.mkstemp(
            prefix=".legacy_merge.", suffix=".tmp", dir=str(destination.parent)
        )
        backup_created = False
        replaced = False
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(merged_bytes)
                handle.flush()
                os.fsync(handle.fileno())

            # First CAS check before touching the backup file.
            _check_cas_hash(destination, expected_dest_sha256)

            if backup_path.exists() or backup_path.is_symlink():
                assert_no_symlink_in_path(backup_path, root)
                if sha256_file(backup_path) != expected_dest_sha256:
                    raise ValueError("legacy_diary_merge_backup_conflict:timeline.json")
            else:
                backup_created = write_bytes_no_overwrite(backup_bytes, backup_path)
                if not backup_created and sha256_file(backup_path) != expected_dest_sha256:
                    raise ValueError("legacy_diary_merge_backup_conflict:timeline.json")

            if before_replace is not None:
                before_replace()

            # Final CAS check immediately before os.replace.
            _check_cas_hash(destination, expected_dest_sha256)
            os.replace(tmp_name, destination)
            replaced = True
            _fsync_dir(destination.parent)
        except Exception:
            if backup_created and not replaced:
                try:
                    backup_path.unlink(missing_ok=True)
                    _fsync_dir(backup_path.parent)
                except OSError as exc:
                    logger.warning(
                        "legacy_diary_backup_cleanup_failed error_type=%s errno=%s",
                        type(exc).__name__,
                        exc.errno,
                    )
            if not replaced:
                try:
                    Path(tmp_name).unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(
                        "legacy_diary_temp_cleanup_failed error_type=%s errno=%s",
                        type(exc).__name__,
                        exc.errno,
                    )
            raise


def find_matching_timeline_backup(
    dest_dir: Path,
    root: Path,
    *,
    payload_bytes: bytes,
    live_dest_hash: str,
    require_existing: bool = False,
) -> Optional[Dict[str, Any]]:
    """Recover an existing pre-migration backup matching ``live_dest_hash``.

    Returns the reconstructed ``merge_details`` dict when a unique valid backup
    in ``dest_dir`` produces ``live_dest_hash`` when merged with ``payload_bytes``.
    Returns ``None`` when no ``timeline.pre_migration.*.json`` files exist and
    ``require_existing`` is False.
    Raises ``ValueError`` (fail-closed) when ``require_existing`` is True and
    no backup exists, or when backups exist but are corrupt, mismatched, or
    ambiguous.
    """
    candidates = sorted(
        entry
        for entry in dest_dir.iterdir()
        if _TIMELINE_BACKUP_RE.fullmatch(entry.name)
    )
    if not candidates:
        if require_existing:
            raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
        return None
    matches: List[Dict[str, Any]] = []
    for cand in candidates:
        assert_no_symlink_in_path(cand, root)
        assert_within(cand, dest_dir, "legacy_diary_destination_outside_relation")
        try:
            cand_bytes = read_regular_file_bytes(cand)
            cand_sha = sha256_bytes(cand_bytes)
        except (OSError, ValueError):
            raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
        if cand.name != timeline_backup_rel_path(cand_sha):
            raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
        if cand_sha == live_dest_hash:
            continue
        try:
            recomputed = plan_timeline_merge(payload_bytes, cand_bytes)
        except ValueError:
            raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
        if recomputed["dest_after_sha256"] == live_dest_hash:
            matches.append(merge_details_from_plan(recomputed))
    if not matches:
        raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
    if len(matches) > 1:
        raise ValueError("legacy_diary_merge_resume_ambiguous_backup:timeline.json")
    return matches[0]


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def _is_non_neg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def validate_timeline_merge_details(
    details: Any,
    *,
    rel_path: str = "timeline.json",
    expected_after_sha256: Optional[str] = None,
) -> List[str]:
    """Validate internal integrity of a ``timeline_union`` metadata dict."""
    errors: List[str] = []
    if not isinstance(details, dict):
        return [f"manifest_merge_details_invalid:{rel_path}"]
    for hkey in ("legacy_sha256", "dest_before_sha256", "dest_after_sha256", "backup_sha256"):
        if not _is_valid_sha256(details.get(hkey)):
            errors.append(f"manifest_merge_hash_invalid:{rel_path}:{hkey}")
    if details.get("backup_sha256") != details.get("dest_before_sha256"):
        errors.append(f"manifest_merge_backup_hash_mismatch:{rel_path}")
    if expected_after_sha256 is not None and expected_after_sha256 != details.get("dest_after_sha256"):
        errors.append(f"manifest_merge_after_hash_mismatch:{rel_path}")
    backup_rel = details.get("backup_rel_path")
    if not isinstance(backup_rel, str) or not _TIMELINE_BACKUP_RE.fullmatch(backup_rel):
        errors.append(f"manifest_merge_backup_path_invalid:{rel_path}")
    elif (
        _is_valid_sha256(details.get("dest_before_sha256"))
        and backup_rel != timeline_backup_rel_path(details["dest_before_sha256"])
    ):
        errors.append(f"manifest_merge_backup_path_mismatch:{rel_path}")
    for ckey in _REQUIRED_TIMELINE_COUNT_KEYS:
        if not _is_non_neg_int(details.get(ckey)):
            errors.append(f"manifest_merge_count_invalid:{rel_path}:{ckey}")
    if all(_is_non_neg_int(details.get(ckey)) for ckey in _REQUIRED_TIMELINE_COUNT_KEYS):
        if (
            details["result_count"] + details["duplicate_count"]
            != details["legacy_count"] + details["dest_count"]
        ):
            errors.append(f"manifest_merge_count_mismatch:{rel_path}")
    return errors


def validate_merge_entry_metadata(
    rel_path: str,
    entry: Dict[str, Any],
    *,
    manifest_merge_flag: bool,
) -> List[str]:
    """Validate internal integrity of merge-mode fields on one manifest entry."""
    has_merge_fields = any(
        key in entry
        for key in ("merge_mode", "merge_details", "legacy_sidecar_rel_path", "legacy_sidecar_sha256")
    )
    if not has_merge_fields:
        return []
    errors: List[str] = []
    if not manifest_merge_flag:
        errors.append(f"manifest_merge_without_flag:{rel_path}")
    mode = entry.get("merge_mode")
    if mode == MERGE_MODE_TIMELINE_UNION:
        if rel_path != "timeline.json":
            errors.append(f"manifest_merge_mode_invalid:{rel_path}")
        if entry.get("status") not in ("merged", "identical"):
            errors.append(f"manifest_merge_status_invalid:{rel_path}")
        errors.extend(
            validate_timeline_merge_details(
                entry.get("merge_details"),
                rel_path=rel_path,
                expected_after_sha256=entry.get("sha256"),
            )
        )
    elif mode == MERGE_MODE_PRESERVE_DEST:
        expected_sidecar = LEGACY_SIDECAR_NAMES.get(rel_path)
        if not expected_sidecar:
            errors.append(f"manifest_merge_mode_invalid:{rel_path}")
            return errors
        if entry.get("status") not in ("preserved_dest", "identical"):
            errors.append(f"manifest_merge_status_invalid:{rel_path}")
        if entry.get("legacy_sidecar_rel_path") != expected_sidecar:
            errors.append(f"manifest_sidecar_path_invalid:{rel_path}")
        for hkey in ("legacy_sha256", "legacy_sidecar_sha256", "destination_sha256"):
            if not _is_valid_sha256(entry.get(hkey)):
                errors.append(f"manifest_sidecar_hash_invalid:{rel_path}:{hkey}")
        if entry.get("legacy_sidecar_sha256") != entry.get("legacy_sha256"):
            errors.append(f"manifest_sidecar_hash_mismatch:{rel_path}")
        if entry.get("sha256") != entry.get("destination_sha256"):
            errors.append(f"manifest_preserve_dest_hash_mismatch:{rel_path}")
        if not _is_non_neg_int(entry.get("legacy_bytes")):
            errors.append(f"manifest_sidecar_bytes_invalid:{rel_path}")
    else:
        errors.append(f"manifest_merge_mode_invalid:{rel_path}")
    return errors


def _expected_legacy_payload_for_verify(
    *,
    rel_path: str,
    source_bytes: bytes,
    source_sha256: str,
    entry: Dict[str, Any],
    audit: Dict[str, Any],
    manifest_drop: bool,
    manifest_omitted: Set[str],
    live_conflicts: Set[str],
) -> Optional[Tuple[bytes, str]]:
    if entry.get("sanitized") is True:
        raw_entry_handles = entry.get("omitted_sources")
        raw_by_source = entry.get("omitted_by_source")
        raw_count = entry.get("omitted_count")
        src_bytes = entry.get("source_bytes")
        if (
            src_bytes is not None
            and (isinstance(src_bytes, bool) or not isinstance(src_bytes, int) or src_bytes != len(source_bytes))
        ):
            return None
        if (
            not isinstance(raw_entry_handles, list)
            or not raw_entry_handles
            or any(not isinstance(h, str) or not h.strip() for h in raw_entry_handles)
            or not isinstance(raw_by_source, dict)
            or isinstance(raw_count, bool)
            or not isinstance(raw_count, int)
        ):
            return None
        entry_handles = set(raw_entry_handles)
        if (
            not manifest_drop
            or len(entry_handles) != len(raw_entry_handles)
            or not entry_handles <= manifest_omitted
            or not entry_handles <= live_conflicts
            or source_sha256 != entry.get("source_sha256")
            or audit.get("kind") != "timeline_entries"
            or audit.get("source_sha256") != entry.get("source_sha256")
            or audit.get("omitted_count") != raw_count
            or audit.get("omitted_sources") != raw_entry_handles
            or audit.get("omitted_by_source") != raw_by_source
        ):
            return None
        try:
            source_text = source_bytes.decode("utf-8")
            if not (extract_handles_from_text(rel_path, source_text) & live_conflicts) <= entry_handles:
                return None
            expected_san = sanitize_legacy_file(rel_path, source_bytes, entry_handles)
        except (UnicodeDecodeError, ValueError):
            return None
        if (
            expected_san is None
            or expected_san.omitted_count != raw_count
            or expected_san.omitted_sources != raw_entry_handles
            or expected_san.omitted_by_source != raw_by_source
            or audit.get("destination_sha256") != expected_san.destination_sha256
        ):
            return None
        return expected_san.content, expected_san.destination_sha256

    try:
        unaccounted = bool(
            extract_handles_from_text(rel_path, source_bytes.decode("utf-8")) & live_conflicts
        )
    except (UnicodeDecodeError, ValueError):
        return None
    if unaccounted:
        return None
    return source_bytes, source_sha256


def verify_merged_timeline_entry(
    *,
    rel_path: str,
    source_bytes: bytes,
    source_sha256: str,
    dest_dir: Path,
    root: Path,
    dest_hash: str,
    dest_size: int,
    entry: Dict[str, Any],
    audit: Dict[str, Any],
    manifest_merge: bool,
    manifest_drop: bool,
    manifest_omitted: Set[str],
    live_conflicts: Set[str],
) -> Tuple[bool, bool, bool]:
    """Verify a merged ``timeline.json`` against sanitized legacy + backup."""
    is_san = entry.get("sanitized") is True
    details = entry.get("merge_details")
    if (
        not manifest_merge
        or rel_path != "timeline.json"
        or entry.get("status") not in ("merged", "identical")
        or not isinstance(details, dict)
        or isinstance(entry.get("bytes"), bool)
        or entry.get("bytes") != dest_size
        or entry.get("sha256") != dest_hash
        or details.get("dest_after_sha256") != dest_hash
    ):
        return False, is_san, False

    expected_legacy = _expected_legacy_payload_for_verify(
        rel_path=rel_path,
        source_bytes=source_bytes,
        source_sha256=source_sha256,
        entry=entry,
        audit=audit,
        manifest_drop=manifest_drop,
        manifest_omitted=manifest_omitted,
        live_conflicts=live_conflicts,
    )
    if expected_legacy is None:
        try:
            unaccounted = not is_san and bool(
                extract_handles_from_text(rel_path, source_bytes.decode("utf-8")) & live_conflicts
            )
        except (UnicodeDecodeError, ValueError):
            unaccounted = False
        return False, is_san, unaccounted
    legacy_payload, legacy_sha = expected_legacy
    if details.get("legacy_sha256") != legacy_sha:
        return False, is_san, False

    backup_rel = details.get("backup_rel_path")
    if not isinstance(backup_rel, str) or not _TIMELINE_BACKUP_RE.fullmatch(backup_rel):
        return False, is_san, False
    backup_path = dest_dir / backup_rel
    assert_no_symlink_in_path(backup_path, root)
    assert_within(backup_path, dest_dir, "legacy_diary_destination_outside_relation")
    if not backup_path.is_file():
        return False, is_san, False
    try:
        backup_bytes = read_regular_file_bytes(backup_path)
        backup_sha = sha256_bytes(backup_bytes)
        if backup_sha != details.get("backup_sha256") or backup_sha != details.get("dest_before_sha256"):
            return False, is_san, False
        recomputed = plan_timeline_merge(legacy_payload, backup_bytes)
        dest_bytes = read_regular_file_bytes(dest_dir / rel_path)
        dest_events = parse_timeline_events(dest_bytes, label="destination")
        legacy_events = parse_timeline_events(legacy_payload, label="legacy")
        backup_events = parse_timeline_events(backup_bytes, label="backup")
    except (OSError, ValueError):
        return False, is_san, False

    dest_keys = {_canonical_event_key(ev) for ev in dest_events}
    legacy_keys = {_canonical_event_key(ev) for ev in legacy_events}
    backup_keys = {_canonical_event_key(ev) for ev in backup_events}
    ok = (
        legacy_keys <= dest_keys
        and backup_keys <= dest_keys
        and recomputed["dest_after_sha256"] == dest_hash
        and recomputed["merged_size"] == dest_size
        and recomputed["legacy_count"] == details.get("legacy_count")
        and recomputed["dest_count"] == details.get("dest_count")
        and recomputed["result_count"] == details.get("result_count")
        and recomputed["duplicate_count"] == details.get("duplicate_count")
    )
    return ok, is_san, False


def verify_preserved_dest_entry(
    *,
    rel_path: str,
    source_bytes: bytes,
    source_sha256: str,
    dest_dir: Path,
    root: Path,
    dest_hash: str,
    dest_size: int,
    entry: Dict[str, Any],
    manifest_merge: bool,
    live_conflicts: Set[str],
) -> Tuple[bool, bool, bool]:
    """Verify preserved destination profile file and its legacy sidecar copy."""
    expected_sidecar = LEGACY_SIDECAR_NAMES.get(rel_path)
    try:
        unaccounted = bool(
            extract_handles_from_text(rel_path, source_bytes.decode("utf-8")) & live_conflicts
        )
    except (UnicodeDecodeError, ValueError):
        return False, False, False
    if unaccounted:
        return False, False, True
    if (
        not manifest_merge
        or not expected_sidecar
        or entry.get("status") not in ("preserved_dest", "identical")
        or entry.get("legacy_sidecar_rel_path") != expected_sidecar
        or entry.get("legacy_sha256") != source_sha256
        or entry.get("legacy_sidecar_sha256") != source_sha256
        or isinstance(entry.get("legacy_bytes"), bool)
        or entry.get("legacy_bytes") != len(source_bytes)
        or entry.get("sha256") != dest_hash
        or entry.get("destination_sha256") != dest_hash
        or isinstance(entry.get("bytes"), bool)
        or entry.get("bytes") != dest_size
    ):
        return False, False, False
    sidecar_path = dest_dir / expected_sidecar
    assert_no_symlink_in_path(sidecar_path, root)
    assert_within(sidecar_path, dest_dir, "legacy_diary_destination_outside_relation")
    if not sidecar_path.is_file():
        return False, False, False
    try:
        sidecar_hash, sidecar_size = file_sha256_and_size(sidecar_path)
    except (OSError, ValueError):
        return False, False, False
    ok = sidecar_hash == source_sha256 and sidecar_size == len(source_bytes)
    return ok, False, False
