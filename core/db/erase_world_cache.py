"""Verified per-instance erasure and private-field redaction for world caches."""
from __future__ import annotations

import json
import logging
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.db.erase_history_cache_removal import _remove_verified_file

logger = logging.getLogger(__name__)

STATE_VERIFIED = "verified"
STATE_UNKNOWN = "unknown"
STATE_UNAVAILABLE = "unavailable"
PRIVATE_FIELDS = frozenset({
    "knowledge_gap", "knowledge_resolution_summary", "knowledge_journal_entry",
    "knowledge_gap_closure", "epistemic_object", "epistemic_receipts",
    "epistemic_longitudinal_summary", "source_refs", "private_trigger",
    "trigger_private", "private_triggers", "source_trace", "world_source_trace",
    "formatted_prompt_summary", "formatted_admin_summary", "formatted_synthesis",
    "latent_probe_summary", "dynamic_queries", "firecrawl_urls",
    "firecrawl_findings", "firecrawl_errors", "knowledge_findings", "knowledge_seed",
    "will_signature", "will_bias_summary", "seed_bias_explanation",
    "world_seeds", "work_seeds", "hobby_seeds", "knowledge_source_decision",
    "knowledge_carried_from_recent_cycle", "epistemic_discernment_active",
})

# Cache refresh can safely reuse only these public fields. Keeping this list
# narrow prevents newly added _build_world_state fields from leaking by default.
PUBLIC_FIELDS = frozenset({
    "agent_instance", "state_version", "ownership_class", "cache_timestamp",
    "current_time", "weather", "atmosphere", "dominant_tension",
    "dominant_tensions", "confidence_overall", "lucidity_level", "signals",
    "headlines", "raw_area_digest", "area_digest", "stale_areas", "area_panels",
    "world_area_panels", "consensus_map", "world_consensus_map", "divergence_map",
    "world_divergence_map", "world_confidence_map", "continuity",
    "continuity_note", "news",
})


def _paths(instance: str, cache_dir: Optional[str]) -> Tuple[Path, Path]:
    default_dir = "/data" if os.path.exists("/data") else "./data"
    root = Path(cache_dir or os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or default_dir)
    slug = re.sub(r"[^a-zA-Z0-9_.-]+", "_", instance).strip("._") or "instance"
    return (
        root / f"world_state_cache.{slug}.json",
        root / f"world_state_history.{slug}.jsonl",
    )


def _read_bound(path: Path, instance: str, *, lines: bool) -> Tuple[Optional[List[Dict[str, Any]]], Optional[os.stat_result], str]:
    """Read a regular, single-link file and prove every record's instance."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return [], None, "absent"
    except OSError as exc:
        return None, None, type(exc).__name__
    if stat.S_ISLNK(before.st_mode):
        return None, None, "symlink_refused"
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        return None, None, "shared_or_nonregular_file"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                return None, None, "file_replaced_during_preflight"
            text = stream.read()
        after = os.lstat(path)
        if (after.st_dev, after.st_ino) != (opened.st_dev, opened.st_ino):
            return None, None, "file_replaced_during_preflight"
    except (OSError, UnicodeError) as exc:
        return None, None, type(exc).__name__
    try:
        records = [json.loads(line) for line in text.splitlines() if line.strip()] if lines else [json.loads(text)]
    except (json.JSONDecodeError, TypeError):
        return None, None, "payload_unreadable"
    if lines and not records:
        return None, None, "empty_payload_unverifiable"
    if any(not isinstance(record, dict) or record.get("agent_instance") != instance for record in records):
        return None, None, "instance_binding_mismatch"
    return records, opened, "verified"


def _redact(value: Any, *, top_level: bool = True) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact(item, top_level=False)
            for key, item in value.items()
            if key not in PRIVATE_FIELDS and (not top_level or key in PUBLIC_FIELDS)
        }
    if isinstance(value, list):
        return [_redact(item, top_level=False) for item in value]
    return value


def _write_verified(path: Path, instance: str, records: List[Dict[str, Any]], identity: os.stat_result, *, lines: bool) -> Optional[str]:
    """Atomically replace only the inode preflighted; post-read verifies result."""
    temp_name = None
    try:
        current = os.lstat(path)
        if stat.S_ISLNK(current.st_mode) or current.st_nlink != 1 or (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
            return "file_replaced_before_write"
        rendered = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records) if lines else json.dumps(records[0], ensure_ascii=False, indent=2)
        fd, temp_name = tempfile.mkstemp(prefix=".world-erase-", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(rendered)
            stream.flush()
            os.fsync(stream.fileno())
        current = os.lstat(path)
        if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino) or stat.S_ISLNK(current.st_mode) or current.st_nlink != 1:
            return "file_replaced_before_write"
        os.replace(temp_name, path)
        temp_name = None
        checked, _, reason = _read_bound(path, instance, lines=lines)
        if reason != "verified" or checked != records:
            return "post_operation_verification_failed"
        return None
    except OSError as exc:
        return type(exc).__name__
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError as exc:
                logger.warning("erase_world_cache: temporary cleanup failed type=%s", type(exc).__name__)


def _operate(instance: str, cache_dir: Optional[str], *, redact: bool) -> Dict[str, Any]:
    name = str(instance or "").strip()
    if not name:
        return {"state": STATE_UNKNOWN, "reason": "instance_required", "files": {}}
    files: Dict[str, Any] = {}
    plan = []
    for path in _paths(name, cache_dir):
        # Singleton legacy files are intentionally never constructed as targets.
        lines = path.name.startswith("world_state_history.")
        records, identity, reason = _read_bound(path, name, lines=lines)
        if reason == "absent":
            files[path.name] = {"state": "absent"}
            continue
        if reason != "verified" or records is None:
            files[path.name] = {"state": STATE_UNKNOWN, "reason": reason}
            continue
        plan.append((path, lines, records, identity))
    # A failed preflight blocks the complete operation; never partially erase
    # one file when its paired cache cannot be attributed safely.
    if any(item["state"] == STATE_UNKNOWN for item in files.values()):
        return {"state": STATE_UNKNOWN, "agent_instance": name, "files": files}
    for path, _lines, _records, identity in plan:
        try:
            current = os.lstat(path)
        except OSError as exc:
            files[path.name] = {"state": STATE_UNAVAILABLE, "reason": type(exc).__name__}
            return {"state": STATE_UNAVAILABLE, "agent_instance": name, "files": files}
        if stat.S_ISLNK(current.st_mode) or current.st_nlink != 1 or (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
            files[path.name] = {"state": STATE_UNKNOWN, "reason": "file_replaced_before_operation"}
            return {"state": STATE_UNKNOWN, "agent_instance": name, "files": files}
    for path, lines, records, identity in plan:
        if redact:
            redacted = [_redact(item) for item in records]
            failure = _write_verified(path, name, redacted, identity, lines=lines)
            if failure:
                files[path.name] = {"state": STATE_UNAVAILABLE, "reason": failure}
            else:
                files[path.name] = {"state": STATE_VERIFIED, "records": len(records), "redacted": True}
        else:
            try:
                outcome, reason = _remove_verified_file(str(path), identity)
                if outcome != "removed":
                    failure = reason or "file_replaced_before_operation"
                    files[path.name] = {
                        "state": STATE_UNKNOWN if outcome == "refused" else STATE_UNAVAILABLE,
                        "reason": failure,
                    }
                    continue
                try:
                    os.lstat(path)
                except FileNotFoundError:
                    pass
                else:
                    raise RuntimeError("post_operation_verification_failed")
                files[path.name] = {"state": STATE_VERIFIED, "records": len(records), "erased": True}
            except (OSError, RuntimeError) as exc:
                files[path.name] = {"state": STATE_UNKNOWN if str(exc) == "file_replaced_before_operation" else STATE_UNAVAILABLE, "reason": str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__}
    states = [item["state"] for item in files.values()]
    overall = STATE_VERIFIED if all(state in {STATE_VERIFIED, "absent"} for state in states) else STATE_UNAVAILABLE if STATE_UNAVAILABLE in states else STATE_UNKNOWN
    return {"state": overall, "agent_instance": name, "files": files}


def erase_instance_world_cache(instance: str, cache_dir: Optional[str] = None) -> Dict[str, Any]:
    """Delete stamped world files only after identity preflight and verify absence."""
    return _operate(instance, cache_dir, redact=False)


def redact_instance_world_cache(instance: str, cache_dir: Optional[str] = None) -> Dict[str, Any]:
    """Redact private/epistemic text while retaining public world synthesis."""
    return _operate(instance, cache_dir, redact=True)
