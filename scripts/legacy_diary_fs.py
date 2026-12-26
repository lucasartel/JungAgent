"""Filesystem locking, durable single-claim manifest, and no-overwrite copy helpers.

Used by ``scripts/migrate_legacy_agent_diary.py`` to keep legacy ``jung_v1``
root diary migration safe across concurrent processes and crash recovery.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import logging
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from scripts.legacy_diary_attest import validate_attestation_record
from scripts.legacy_diary_sole_relation import validate_sole_relation_record

logger = logging.getLogger(__name__)

ORIGIN_CLASS_MIGRATED_LEGACY = "migrated_legacy_root"
MANIFEST_FILENAME = "legacy_diary_migration_manifest.json"
LOCK_FILENAME = ".legacy_diary_migration.lock"
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class LegacyFileSnapshot:
    """Immutable snapshot of one legacy file read once via O_NOFOLLOW."""
    rel_path: str
    source_path: Path
    raw_bytes: bytes
    sha256: str
    size: int


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_regular_file_bytes(path: Path) -> bytes:
    """Read a regular file once without following symlinks."""
    try:
        fd = os.open(str(path), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"legacy_diary_symlink_rejected:{path}") from exc
        raise
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"legacy_diary_non_regular_file:{path}")
        return handle.read()


def read_legacy_snapshots(files: Sequence[Tuple[str, Path]]) -> List[LegacyFileSnapshot]:
    """Capture every discovered legacy file once before verification or copy."""
    snapshots: List[LegacyFileSnapshot] = []
    for rel_path, source in files:
        raw = read_regular_file_bytes(source)
        snapshots.append(
            LegacyFileSnapshot(
                rel_path=rel_path,
                source_path=source,
                raw_bytes=raw,
                sha256=sha256_bytes(raw),
                size=len(raw),
            )
        )
    return snapshots


def file_sha256_and_size(path: Path) -> Tuple[str, int]:
    """Hash and measure a regular file once without following symlinks."""
    try:
        fd = os.open(str(path), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"legacy_diary_symlink_rejected:{path}") from exc
        raise
    digest = hashlib.sha256()
    size = 0
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"legacy_diary_non_regular_file:{path}")
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def sha256_file(path: Path) -> str:
    return file_sha256_and_size(path)[0]


def manifest_path(root_dir: Path) -> Path:
    return root_dir / MANIFEST_FILENAME


def _fsync_dir(dir_path: Path) -> None:
    fd = os.open(str(dir_path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def migration_lock(root_dir: Path) -> Iterator[None]:
    """Serialize apply runs across processes using an advisory flock."""
    lock_path = root_dir / LOCK_FILENAME
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | _O_NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"legacy_diary_symlink_rejected:{lock_path}") from exc
        raise
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as exc:
            logger.warning("legacy_diary_unlock_failed path=%s error=%s", lock_path, exc)
        os.close(fd)


def assert_no_symlink_in_path(path: Path, stop_at: Path) -> None:
    current = path
    while True:
        if current.is_symlink():
            raise ValueError(f"legacy_diary_symlink_rejected:{current}")
        if current == stop_at or current.parent == current:
            break
        current = current.parent


def assert_within(path: Path, root: Path, error_code: str) -> None:
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if resolved_path != resolved_root and resolved_root not in resolved_path.parents:
        raise ValueError(f"{error_code}:{path}")


def load_existing_manifest(path: Path) -> Optional[Dict[str, Any]]:
    try:
        fd = os.open(str(path), os.O_RDONLY | _O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"legacy_diary_symlink_rejected:{path}") from exc
        raise
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception as exc:
        raise ValueError(f"legacy_diary_manifest_invalid:{path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"legacy_diary_manifest_invalid:{path}")
    return data


def check_manifest_claim(
    existing: Optional[Dict[str, Any]], *, instance: str, relation_id: str, user_id: str
) -> Dict[str, Dict[str, Any]]:
    if existing is None:
        return {}
    if (
        str(existing.get("agent_instance") or "").strip() != instance
        or str(existing.get("relation_id") or "").strip() != relation_id
        or str(existing.get("participant_user_id") or "").strip() != user_id
    ):
        raise ValueError("legacy_diary_already_claimed_by_other_relation")
    return {
        str(e["rel_path"]): e
        for e in (existing.get("files") or [])
        if isinstance(e, dict) and e.get("rel_path")
    }


def _is_safe_manifest_rel_path(rel_path: Any, allowed_top_level: Sequence[str]) -> bool:
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        return False
    parts = rel_path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if len(parts) == 1:
        return parts[0] in allowed_top_level
    return len(parts) == 2 and parts[0] == "sessions" and parts[1].endswith(".md")


def validate_manifest_integrity(
    existing: Dict[str, Any],
    *,
    allowed_top_level: Sequence[str],
    manifest_status: Optional[str],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], set[str], List[str]]:
    """Validate internal integrity of manifest files and omission audit records."""
    errors: List[str] = []
    raw_files = existing.get("files")
    files_map: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw_files, list):
        errors.append("manifest_files_not_list")
    else:
        for idx, item in enumerate(raw_files):
            if not isinstance(item, dict):
                errors.append(f"manifest_file_entry_invalid:{idx}")
                continue
            rel = item.get("rel_path")
            if not _is_safe_manifest_rel_path(rel, allowed_top_level):
                errors.append(f"manifest_file_path_invalid:{rel!r}")
                continue
            if rel in files_map:
                errors.append(f"manifest_file_duplicate:{rel}")
                continue
            san_flag = item.get("sanitized", False)
            if not isinstance(san_flag, bool):
                errors.append(f"manifest_sanitized_flag_invalid:{rel}")
                continue
            files_map[rel] = item
    if manifest_status == "complete" and not files_map:
        errors.append("manifest_files_empty")

    raw_drop = existing.get("drop_conflicting_sources", False)
    if not isinstance(raw_drop, bool):
        errors.append("manifest_drop_flag_invalid")
        manifest_drop = False
    else:
        manifest_drop = raw_drop

    raw_omissions = existing.get("omissions", [])
    omissions_map: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw_omissions, list):
        errors.append("manifest_omissions_not_list")
    else:
        for idx, item in enumerate(raw_omissions):
            if not isinstance(item, dict):
                errors.append(f"manifest_omission_entry_invalid:{idx}")
                continue
            rel = item.get("rel_path")
            if not _is_safe_manifest_rel_path(rel, allowed_top_level):
                errors.append(f"manifest_omission_path_invalid:{rel!r}")
                continue
            if rel in omissions_map:
                errors.append(f"manifest_omission_duplicate:{rel}")
                continue
            omissions_map[rel] = item

    raw_omitted = existing.get("conflicting_sources_omitted", [])
    omitted_set: set[str] = set()
    if not isinstance(raw_omitted, list) or any(not isinstance(h, str) or not h.strip() for h in raw_omitted):
        errors.append("manifest_omitted_sources_invalid")
    else:
        omitted_set = set(raw_omitted)
        if len(omitted_set) != len(raw_omitted):
            errors.append("manifest_omitted_sources_duplicate")

    sanitized_paths = {p for p, e in files_map.items() if e.get("sanitized") is True}
    if set(omissions_map.keys()) != sanitized_paths:
        errors.append("manifest_omissions_mismatch")
    union_handles: set[str] = set()
    for path_key in sanitized_paths:
        handles = files_map[path_key].get("omitted_sources")
        if not isinstance(handles, list) or not handles or any(not isinstance(h, str) or not h.strip() for h in handles):
            errors.append(f"manifest_sanitized_sources_invalid:{path_key}")
            continue
        union_handles.update(handles)
    if omitted_set != union_handles:
        errors.append("manifest_omitted_sources_mismatch")
    if (sanitized_paths or omissions_map or omitted_set) and not manifest_drop:
        errors.append("manifest_sanitized_without_drop_flag")
    raw_merge = existing.get("merge_existing_destination", False)
    if not isinstance(raw_merge, bool):
        errors.append("manifest_merge_flag_invalid")
        manifest_merge = False
    else:
        manifest_merge = raw_merge
    if files_map:
        from scripts.legacy_diary_merge import validate_merge_entry_metadata

        for rel_key, file_entry in files_map.items():
            errors.extend(
                validate_merge_entry_metadata(
                    rel_key, file_entry, manifest_merge_flag=manifest_merge
                )
            )
    if "pending_timeline_merge" in existing:
        if not manifest_merge:
            errors.append("manifest_merge_without_flag:timeline.json")
        if manifest_status == "complete":
            errors.append("manifest_pending_merge_on_complete:timeline.json")
        from scripts.legacy_diary_merge import validate_timeline_merge_details

        errors.extend(
            validate_timeline_merge_details(
                existing.get("pending_timeline_merge"),
                rel_path="timeline.json",
            )
        )
    if "pre_multiinstance_attestation" in existing:
        errors.extend(
            validate_attestation_record(
                existing.get("pre_multiinstance_attestation"),
                expected_instance=str(existing.get("agent_instance") or "").strip() or None,
            )
        )
    if "sole_relation_attestation" in existing:
        if "pre_multiinstance_attestation" not in existing:
            errors.append("manifest_sole_relation_without_pre_multiinstance")
        errors.extend(
            validate_sole_relation_record(
                existing.get("sole_relation_attestation"),
                expected_instance=str(existing.get("agent_instance") or "").strip() or None,
                expected_relation_id=str(existing.get("relation_id") or "").strip() or None,
                expected_user_id=str(existing.get("participant_user_id") or "").strip() or None,
            )
        )
    return files_map, omissions_map, omitted_set, errors


def create_manifest_exclusive(path: Path, payload: Dict[str, Any]) -> None:
    """Atomically claim the root manifest before copying any file."""
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_NOFOLLOW, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"legacy_diary_symlink_rejected:{path}") from exc
        raise
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    _fsync_dir(path.parent)


def write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".legacy_diary_manifest.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        _fsync_dir(path.parent)
    except Exception:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("legacy_diary_temp_cleanup_failed path=%s error=%s", tmp_name, exc)
        raise


def write_bytes_no_overwrite(data: bytes, destination: Path) -> bool:
    """Write ``data`` to a temp file, fsync, and link exclusively to ``destination``."""
    fd, tmp_name = tempfile.mkstemp(prefix=".legacy_copy.", suffix=".tmp", dir=str(destination.parent))
    try:
        with os.fdopen(fd, "wb") as dst:
            dst.write(data)
            dst.flush()
            os.fsync(dst.fileno())
        try:
            os.link(tmp_name, str(destination))
        except FileExistsError:
            return False
        _fsync_dir(destination.parent)
        return True
    finally:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("legacy_diary_temp_cleanup_failed path=%s error=%s", tmp_name, exc)


def copy_file_no_overwrite(source: Path, destination: Path) -> bool:
    """Write ``source`` to a temp file, fsync, and link exclusively to ``destination``."""
    fd, tmp_name = tempfile.mkstemp(prefix=".legacy_copy.", suffix=".tmp", dir=str(destination.parent))
    try:
        with os.fdopen(fd, "wb") as dst, source.open("rb") as src:
            while chunk := src.read(65536):
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        try:
            os.link(tmp_name, str(destination))
        except FileExistsError:
            return False
        _fsync_dir(destination.parent)
        return True
    finally:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("legacy_diary_temp_cleanup_failed path=%s error=%s", tmp_name, exc)


def build_manifest_payload(
    *, instance: str, relation_id: str, user_id: str, status: str,
    migrated_at: str, updated_at: str, provenance: Dict[str, Any], files: List[Dict[str, Any]],
    drop_conflicting_sources: bool = False,
    conflicting_sources_omitted: Optional[List[str]] = None,
    omissions: Optional[List[Dict[str, Any]]] = None,
    pre_multiinstance_attestation: Optional[Dict[str, Any]] = None,
    sole_relation_attestation: Optional[Dict[str, Any]] = None,
    merge_existing_destination: bool = False,
    pending_timeline_merge: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "origin_class": ORIGIN_CLASS_MIGRATED_LEGACY,
        "agent_instance": instance,
        "relation_id": relation_id,
        "participant_user_id": user_id,
        "confirmed_by_operator": True,
        "migrated_at": migrated_at,
        "updated_at": updated_at,
        "db_provenance": provenance,
        "files": files,
    }
    if drop_conflicting_sources or conflicting_sources_omitted or omissions:
        payload["drop_conflicting_sources"] = bool(drop_conflicting_sources)
        payload["conflicting_sources_omitted"] = list(conflicting_sources_omitted or [])
        payload["omissions"] = list(omissions or [])
    if merge_existing_destination:
        payload["merge_existing_destination"] = True
    if pending_timeline_merge is not None:
        payload["pending_timeline_merge"] = dict(pending_timeline_merge)
    if pre_multiinstance_attestation is not None:
        payload["pre_multiinstance_attestation"] = dict(pre_multiinstance_attestation)
    if sole_relation_attestation is not None:
        payload["sole_relation_attestation"] = dict(sole_relation_attestation)
    return payload
