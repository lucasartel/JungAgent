#!/usr/bin/env python3
"""Safe, explicit migration for legacy root ``jung_v1`` diary files.

Follows the C12c4 "copy + manifest, originals untouched" pattern
(``scripts/migrate_legacy_user_data.py``). When a Relation is active on
``jung_v1``, runtime code isolates files under
``<root>/instances/<instance>/relations/<relation_id>/`` and never attributes
unscoped ``<root>`` files to a Relation by inference.

Guards:
- Dry-run by default; ``--apply`` requires ``--confirm-legacy-owner``.
- Requires explicit ``--relation-id`` and ``--user-id`` (no auto-selection).
- Accepts only ``DEFAULT_AGENT_INSTANCE`` (canonical root instance).
- Verifies ``agent_relations`` ownership and eligibility (active + granted).
- Scans ``source#id`` handles in legacy files and aborts before claiming or
  copying on any SQLite conflict (different user, instance, or Relation).
- Rejects symlinks (``O_NOFOLLOW``) and path traversal on source and destination.
- Under an exclusive cross-process ``flock``, durably creates the single-claim
  ``legacy_diary_migration_manifest.json`` (``O_CREAT | O_EXCL`` + ``fsync``)
  with ``status="in_progress"`` BEFORE copying any file. A concurrent or later
  run for another Relation fails closed without copying a byte; re-running for
  the same owner resumes safely after interruption.
- Copies via temp file + ``fsync`` + ``os.link`` (never overwrites).
- Originals in ``<root>`` are never modified or deleted.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agent_diary import (
    DEFAULT_AGENT_DIR,
    _canonical_root_instance,
    _safe_path_segment,
    resolve_agent_diary_dir,
    timeline_lock,
)
from core.db.relation_scope import relations_api
from core.db.relations import assert_relation_eligible
from scripts.legacy_diary_attest import (
    VALID_CUTOFF_SOURCE_TABLES,
    compare_live_attestation,
    find_pre_cutoff_foreign_activity,
    prepare_attestation_context,
    summarize_attestation,
)
from scripts.legacy_diary_sole_relation import (
    SoleRelationContext,
    compare_live_sole_relation_attestation,
    prepare_sole_relation_context,
    summarize_sole_relation_attestation,
    validate_sole_relation_record,
)
from scripts.legacy_diary_fs import (
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    ORIGIN_CLASS_MIGRATED_LEGACY,
    LegacyFileSnapshot,
    assert_no_symlink_in_path,
    assert_within,
    build_manifest_payload,
    check_manifest_claim,
    copy_file_no_overwrite as _copy_file_no_overwrite,
    create_manifest_exclusive,
    file_sha256_and_size,
    load_existing_manifest,
    manifest_path,
    migration_lock,
    read_legacy_snapshots,
    read_regular_file_bytes,
    sha256_file,
    write_bytes_no_overwrite as _write_bytes_no_overwrite,
    write_json_atomic,
)
from scripts.legacy_diary_merge import (
    LEGACY_SIDECAR_NAMES,
    MERGE_MODE_PRESERVE_DEST,
    MERGE_MODE_TIMELINE_UNION,
    atomic_write_timeline_with_cas,
    find_matching_timeline_backup,
    merge_details_from_plan,
    plan_timeline_merge,
    validate_timeline_merge_details,
)
from scripts.legacy_diary_sanitize import (
    SanitizedFile,
    extract_handles_from_text,
    plan_sanitized_bytes,
)
from scripts.legacy_diary_verify import (
    check_source_handle_provenance,
    verify_manifest_and_snapshots,
)

LEGACY_TOP_LEVEL_FILES = ("profile.md", "profile_meta.json", "timeline.json")

_SOURCE_REF_PARSE_RE = re.compile(
    r"\b(loop|conversation|dream|will|meta|rumination_insight|work_run|"
    r"work_ticket|work_delivery|hobby_artifact|agent_development)#(\d+)\b"
)
_SOURCE_TABLE_MAP: Dict[str, Tuple[str, Optional[str], Optional[str], Optional[str]]] = {
    "conversation": ("conversations", "user_id", "agent_instance", "relation_id"),
    "dream": ("agent_dreams", "user_id", "agent_instance", "origin_relation_id"),
    "rumination_insight": ("rumination_insights", "user_id", "agent_instance", "relation_id"),
    "will": ("agent_will_states", "user_id", "agent_instance", "relation_id"),
    "meta": ("agent_meta_consciousness", "user_id", "agent_instance", "relation_id"),
    "hobby_artifact": ("agent_hobby_artifacts", "user_id", "agent_instance", "relation_id"),
    "agent_development": ("agent_development", "user_id", "agent_instance", "relation_id"),
    "loop": ("consciousness_loop_phase_results", None, "agent_instance", None),
    "work_run": ("work_runs", None, "agent_instance", "origin_relation_id"),
    "work_ticket": ("work_approval_tickets", None, "agent_instance", "origin_relation_id"),
    "work_delivery": ("work_delivery_events", None, "agent_instance", "origin_relation_id"),
}
# Legacy singleton-era jung_v1 rows predate agent_relations: SQL NULL is
# permitted ONLY on the Relation column (when that column exists in the table
# and all other declared scope columns — user_id when applicable, plus
# agent_instance — exist, are non-empty, and match). Missing columns, empty or
# whitespace strings, and NULL user_id/agent_instance are always unverified.
_LEGACY_NULL_ALLOWED_COLS = frozenset({"relation_id", "origin_relation_id"})


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1", (table_name,)
    ).fetchone() is not None


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _validate_target_binding(
    db: Any, *, instance: str, relation_id: str, user_id: str
) -> Dict[str, Any]:
    clean_instance = _safe_path_segment(instance, "invalid_agent_instance_path")
    clean_relation = _safe_path_segment(relation_id, "invalid_relation_id_path")
    clean_user = str(user_id or "").strip()
    if not clean_user:
        raise ValueError("legacy_diary_user_id_required")
    root_instance = _canonical_root_instance()
    if not root_instance or clean_instance != root_instance:
        raise ValueError("legacy_diary_only_canonical_root_instance_allowed")
    conn = getattr(db, "conn", db)
    if not _table_exists(conn, "agent_relations"):
        raise ValueError("consent_gate_unavailable_for_relation_scope")
    relation = relations_api(db, agent_instance=clean_instance).get_agent_relation(clean_relation)
    if not relation:
        raise ValueError("legacy_diary_relation_not_found")
    if str(relation.get("agent_instance") or "").strip() != clean_instance:
        raise ValueError("legacy_diary_relation_instance_mismatch")
    if str(relation.get("participant_user_id") or "").strip() != clean_user:
        raise ValueError("legacy_diary_relation_participant_mismatch")
    return assert_relation_eligible(relation)


def _discover_legacy_files(root_dir: Path) -> List[Tuple[str, Path]]:
    if not root_dir.exists():
        return []
    if root_dir.is_symlink():
        raise ValueError(f"legacy_diary_symlink_rejected:{root_dir}")
    found: List[Tuple[str, Path]] = []
    for name in LEGACY_TOP_LEVEL_FILES:
        candidate = root_dir / name
        if candidate.is_symlink():
            raise ValueError(f"legacy_diary_symlink_rejected:{candidate}")
        if candidate.is_file():
            assert_within(candidate, root_dir, "legacy_diary_source_outside_root")
            found.append((name, candidate))
    sessions_dir = root_dir / "sessions"
    if sessions_dir.is_symlink():
        raise ValueError(f"legacy_diary_symlink_rejected:{sessions_dir}")
    if sessions_dir.is_dir():
        for entry in sorted(sessions_dir.iterdir()):
            if entry.is_symlink():
                raise ValueError(f"legacy_diary_symlink_rejected:{entry}")
            if entry.is_file() and entry.suffix == ".md":
                assert_within(entry, root_dir, "legacy_diary_source_outside_root")
                found.append((f"sessions/{entry.name}", entry))
    return found


def _verify_source_provenance(
    conn: sqlite3.Connection,
    snapshots: Sequence[LegacyFileSnapshot],
    *,
    instance: str,
    relation_id: str,
    user_id: str,
    attestation_cutoff_dt: Optional[datetime] = None,
    attested_map: Optional[Dict[str, str]] = None,
    sole_relation_ctx: Optional[SoleRelationContext] = None,
) -> Dict[str, Any]:
    refs: Dict[str, set[int]] = {}
    for snap in snapshots:
        try:
            text = snap.raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"legacy_diary_unreadable_file:{snap.source_path}") from exc
        for handle in extract_handles_from_text(snap.rel_path, text):
            match = _SOURCE_REF_PARSE_RE.fullmatch(handle)
            if match:
                refs.setdefault(match.group(1), set()).add(int(match.group(2)))

    checked = matched = 0
    missing_rows: List[str] = []
    skipped_tables: List[str] = []
    unverified_rows: List[Dict[str, Any]] = []
    legacy_null_rows: List[str] = []
    conflicts: List[Dict[str, Any]] = []
    table_cache: Dict[str, Optional[set[str]]] = {}
    result_cache: Dict[Tuple[str, int], Tuple[str, List[str], List[str], bool]] = {}
    visiting: set[str] = set()
    for kind in sorted(refs):
        table = _SOURCE_TABLE_MAP[kind][0]
        if not _table_exists(conn, table):
            skipped_tables.append(table)
            continue
        for row_id in sorted(refs[kind]):
            checked += 1
            handle = f"{kind}#{row_id}"
            status, reasons, row_gaps, used_legacy_null = check_source_handle_provenance(
                conn,
                kind,
                row_id,
                source_table_map=_SOURCE_TABLE_MAP,
                legacy_null_allowed_cols=_LEGACY_NULL_ALLOWED_COLS,
                handle_re=_SOURCE_REF_PARSE_RE,
                instance=instance,
                relation_id=relation_id,
                user_id=user_id,
                table_cache=table_cache,
                result_cache=result_cache,
                visiting=visiting,
                attestation_cutoff_dt=attestation_cutoff_dt,
                attested_map=attested_map,
                sole_relation_ctx=sole_relation_ctx,
            )
            if status == "missing_row":
                missing_rows.append(handle)
                continue
            if reasons:
                conflicts.append({"source": handle, "table": table, "reasons": reasons})
            if kind == "loop" and row_gaps:
                for reason in row_gaps:
                    unverified_rows.append({"source": handle, "table": table, "reason": reason})
            elif not reasons and row_gaps:
                for reason in row_gaps:
                    unverified_rows.append({"source": handle, "table": table, "reason": reason})
            elif not reasons:
                if used_legacy_null:
                    legacy_null_rows.append(handle)
                matched += 1
    return {
        "checked": checked, "matched": matched, "missing_rows": missing_rows,
        "skipped_tables": skipped_tables, "unverified_rows": unverified_rows,
        "legacy_null_rows": legacy_null_rows, "conflicts": conflicts,
    }


def _provenance_gaps(provenance: Dict[str, Any]) -> List[str]:
    gaps = [f"table_missing:{t}" for t in (provenance.get("skipped_tables") or [])]
    gaps.extend(f"row_missing:{s}" for s in (provenance.get("missing_rows") or []))
    gaps.extend(f"{i['reason']}:{i['source']}" for i in (provenance.get("unverified_rows") or []))
    return gaps


def _manifest_materially_equal(existing: Dict[str, Any], candidate: Dict[str, Any]) -> bool:
    """Return True when rewriting the manifest would change no durable facts."""
    ignore_top = {"updated_at", "files"}
    if {k: v for k, v in existing.items() if k not in ignore_top} != {
        k: v for k, v in candidate.items() if k not in ignore_top
    }:
        return False
    old_files = existing.get("files")
    new_files = candidate.get("files")
    if not isinstance(old_files, list) or not isinstance(new_files, list) or len(old_files) != len(new_files):
        return False
    ignore_entry = {"status", "copied_at"}
    for old_item, new_item in zip(old_files, new_files):
        if not isinstance(old_item, dict) or not isinstance(new_item, dict):
            return False
        if {k: v for k, v in old_item.items() if k not in ignore_entry} != {
            k: v for k, v in new_item.items() if k not in ignore_entry
        }:
            return False
    return True


def _recover_recorded_timeline_merge(
    *,
    dest_dir: Path,
    root: Path,
    payload_bytes: bytes,
    expected_hash: str,
    dest_bytes: bytes,
    dest_before_hash: str,
    recorded_details: Any,
    is_pending: bool,
    record: Dict[str, Any],
    apply: bool,
    totals: Dict[str, int],
) -> bool:
    """Validate and resume or recognize a previously recorded timeline merge."""
    if validate_timeline_merge_details(recorded_details, rel_path="timeline.json"):
        raise ValueError("legacy_diary_merge_resume_invalid_metadata:timeline.json")
    if recorded_details["legacy_sha256"] != expected_hash:
        raise ValueError("legacy_diary_merge_resume_state_mismatch:timeline.json")
    backup_path = dest_dir / recorded_details["backup_rel_path"]
    assert_no_symlink_in_path(backup_path, root)
    assert_within(backup_path, dest_dir, "legacy_diary_destination_outside_relation")
    if not backup_path.is_file():
        raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
    try:
        backup_bytes = read_regular_file_bytes(backup_path)
    except (OSError, ValueError) as exc:
        raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json") from exc
    if (
        sha256_file(backup_path) != recorded_details["backup_sha256"]
        or recorded_details["backup_sha256"] != recorded_details["dest_before_sha256"]
    ):
        raise ValueError("legacy_diary_merge_resume_backup_unavailable:timeline.json")
    recomputed = plan_timeline_merge(payload_bytes, backup_bytes)
    if (
        recomputed["dest_after_sha256"] != recorded_details["dest_after_sha256"]
        or recomputed["legacy_count"] != recorded_details["legacy_count"]
        or recomputed["dest_count"] != recorded_details["dest_count"]
        or recomputed["result_count"] != recorded_details["result_count"]
        or recomputed["duplicate_count"] != recorded_details["duplicate_count"]
    ):
        raise ValueError("legacy_diary_merge_resume_state_mismatch:timeline.json")

    if dest_before_hash == recorded_details["dest_after_sha256"]:
        record["sha256"] = dest_before_hash
        record["bytes"] = len(dest_bytes)
        record["merge_mode"] = MERGE_MODE_TIMELINE_UNION
        record["merge_details"] = dict(recorded_details)
        if is_pending:
            record["status"] = "merged" if apply else "would_merge"
            totals["merged" if apply else "would_merge"] += 1
        else:
            record["status"] = "identical"
            totals["identical"] += 1
        return True
    if is_pending and dest_before_hash == recorded_details["dest_before_sha256"]:
        record["merge_mode"] = MERGE_MODE_TIMELINE_UNION
        record["merge_details"] = dict(recorded_details)
        record["sha256"] = recomputed["dest_after_sha256"]
        record["bytes"] = recomputed["merged_size"]
        if apply:
            atomic_write_timeline_with_cas(
                dest_dir / "timeline.json",
                recomputed["merged_bytes"],
                expected_dest_sha256=recomputed["dest_before_sha256"],
                backup_path=backup_path,
                backup_bytes=backup_bytes,
                root=root,
                dest_dir=dest_dir,
                lock_held=True,
            )
            record["status"] = "merged"
            totals["merged"] += 1
        else:
            record["status"] = "would_merge"
            totals["would_merge"] += 1
        return True
    if is_pending:
        raise ValueError("legacy_diary_merge_resume_state_mismatch:timeline.json")
    return False


def _handle_existing_merge(
    *,
    rel_path: str,
    destination: Path,
    dest_dir: Path,
    root: Path,
    dest_hash: str,
    payload_bytes: bytes,
    expected_hash: str,
    previous_entry: Dict[str, Any],
    record: Dict[str, Any],
    apply: bool,
    totals: Dict[str, int],
    has_pending_timeline_merge: bool = False,
    pending_timeline_merge: Optional[Any] = None,
    resuming_in_progress: bool = False,
    on_pending_timeline_merge: Optional[Any] = None,
) -> None:
    if rel_path == "timeline.json":
        dest_bytes = read_regular_file_bytes(destination)
        dest_before_hash = sha256_file(destination)
        if has_pending_timeline_merge:
            _recover_recorded_timeline_merge(
                dest_dir=dest_dir,
                root=root,
                payload_bytes=payload_bytes,
                expected_hash=expected_hash,
                dest_bytes=dest_bytes,
                dest_before_hash=dest_before_hash,
                recorded_details=pending_timeline_merge,
                is_pending=True,
                record=record,
                apply=apply,
                totals=totals,
            )
            return
        if (
            previous_entry.get("merge_mode") == MERGE_MODE_TIMELINE_UNION
            and isinstance(previous_entry.get("merge_details"), dict)
            and previous_entry["merge_details"].get("dest_after_sha256") == dest_before_hash
        ):
            if _recover_recorded_timeline_merge(
                dest_dir=dest_dir,
                root=root,
                payload_bytes=payload_bytes,
                expected_hash=expected_hash,
                dest_bytes=dest_bytes,
                dest_before_hash=dest_before_hash,
                recorded_details=previous_entry["merge_details"],
                is_pending=False,
                record=record,
                apply=apply,
                totals=totals,
            ):
                return
        plan = plan_timeline_merge(payload_bytes, dest_bytes)
        if plan["dest_before_sha256"] != dest_before_hash:
            raise ValueError("legacy_diary_merge_cas_mismatch:timeline.json")
        details = merge_details_from_plan(plan)
        if not plan["changed"]:
            require_existing_backup = (
                resuming_in_progress
                or previous_entry.get("merge_mode") == MERGE_MODE_TIMELINE_UNION
            )
            recovered = find_matching_timeline_backup(
                dest_dir,
                root,
                payload_bytes=payload_bytes,
                live_dest_hash=dest_before_hash,
                require_existing=require_existing_backup,
            )
            record["sha256"] = dest_before_hash
            record["bytes"] = len(dest_bytes)
            record["merge_mode"] = MERGE_MODE_TIMELINE_UNION
            if recovered is not None:
                record["merge_details"] = recovered
                if resuming_in_progress:
                    record["status"] = "merged" if apply else "would_merge"
                    totals["merged" if apply else "would_merge"] += 1
                else:
                    record["status"] = "identical"
                    totals["identical"] += 1
                return
            record["merge_details"] = details
            record["status"] = "identical"
            if apply:
                backup_path = dest_dir / plan["backup_rel_path"]
                assert_no_symlink_in_path(backup_path, root)
                assert_within(backup_path, dest_dir, "legacy_diary_destination_outside_relation")
                if backup_path.exists() or backup_path.is_symlink():
                    if sha256_file(backup_path) != dest_before_hash:
                        raise ValueError("legacy_diary_merge_backup_conflict:timeline.json")
                else:
                    created = _write_bytes_no_overwrite(dest_bytes, backup_path)
                    if not created and sha256_file(backup_path) != dest_before_hash:
                        raise ValueError("legacy_diary_merge_backup_conflict:timeline.json")
            totals["identical"] += 1
            return
        record["merge_mode"] = MERGE_MODE_TIMELINE_UNION
        record["merge_details"] = details
        record["sha256"] = plan["dest_after_sha256"]
        record["bytes"] = plan["merged_size"]
        if apply:
            backup_path = dest_dir / plan["backup_rel_path"]
            before_replace = (
                (lambda: on_pending_timeline_merge(details))
                if on_pending_timeline_merge is not None
                else None
            )
            atomic_write_timeline_with_cas(
                destination,
                plan["merged_bytes"],
                expected_dest_sha256=plan["dest_before_sha256"],
                backup_path=backup_path,
                backup_bytes=dest_bytes,
                root=root,
                dest_dir=dest_dir,
                lock_held=True,
                before_replace=before_replace,
            )
            record["status"] = "merged"
            totals["merged"] += 1
        else:
            record["status"] = "would_merge"
            totals["would_merge"] += 1
        return

    sidecar_rel = LEGACY_SIDECAR_NAMES.get(rel_path)
    if sidecar_rel is None:
        record["status"], record["destination_sha256"] = "conflict", dest_hash
        totals["conflict"] += 1
        return

    _, dest_size = file_sha256_and_size(destination)
    sidecar_path = dest_dir / sidecar_rel
    assert_no_symlink_in_path(sidecar_path, root)
    assert_within(sidecar_path, dest_dir, "legacy_diary_destination_outside_relation")
    record.update({
        "sha256": dest_hash,
        "bytes": dest_size,
        "destination_sha256": dest_hash,
        "merge_mode": MERGE_MODE_PRESERVE_DEST,
        "legacy_sha256": expected_hash,
        "legacy_bytes": len(payload_bytes),
        "legacy_sidecar_rel_path": sidecar_rel,
        "legacy_sidecar_path": str(sidecar_path),
        "legacy_sidecar_sha256": expected_hash,
    })
    if sidecar_path.exists() or sidecar_path.is_symlink():
        sidecar_hash, _ = file_sha256_and_size(sidecar_path)
        if sidecar_hash == expected_hash:
            record["status"] = "identical"
            totals["identical"] += 1
        else:
            record["status"] = "conflict"
            record["legacy_sidecar_sha256"] = sidecar_hash
            totals["conflict"] += 1
        return
    if apply:
        created = _write_bytes_no_overwrite(payload_bytes, sidecar_path)
        if created:
            record["status"] = "preserved_dest"
            totals["preserved_dest"] += 1
        else:
            sidecar_hash, _ = file_sha256_and_size(sidecar_path)
            if sidecar_hash == expected_hash:
                record["status"] = "identical"
                totals["identical"] += 1
            else:
                record["status"] = "conflict"
                record["legacy_sidecar_sha256"] = sidecar_hash
                totals["conflict"] += 1
    else:
        record["status"] = "would_preserve_dest"
        totals["would_preserve_dest"] += 1


def _execute_migration(
    db: Any, root: Path, *, instance: str, relation_id: str, user_id: str,
    apply: bool, drop_conflicting_sources: bool = False,
    attest_pre_multiinstance_owner: bool = False,
    attest_sole_relation_owner: bool = False,
    merge_existing_destination: bool = False,
) -> Dict[str, Any]:
    dest_dir = resolve_agent_diary_dir(root, agent_instance=instance, relation_id=relation_id)
    mpath = manifest_path(root)
    existing_manifest = load_existing_manifest(mpath)
    previous_files = check_manifest_claim(
        existing_manifest, instance=instance, relation_id=relation_id, user_id=user_id
    )
    conn = getattr(db, "conn", db)
    has_prior_att = bool(existing_manifest is not None and "pre_multiinstance_attestation" in existing_manifest)
    prior_att = existing_manifest.get("pre_multiinstance_attestation") if has_prior_att else None
    has_prior_sole = bool(existing_manifest is not None and "sole_relation_attestation" in existing_manifest)
    prior_sole = existing_manifest.get("sole_relation_attestation") if has_prior_sole else None
    has_prior_merge = bool(existing_manifest is not None and existing_manifest.get("merge_existing_destination") is True)
    if apply and has_prior_att and not attest_pre_multiinstance_owner:
        raise ValueError("legacy_diary_attestation_flag_required_on_resume")
    if apply and has_prior_sole and not attest_sole_relation_owner:
        raise ValueError("legacy_diary_sole_relation_flag_required_on_resume")
    if apply and has_prior_merge and not merge_existing_destination:
        raise ValueError("legacy_diary_merge_flag_required_on_resume")
    cutoff_iso: Optional[str] = None
    cutoff_dt: Optional[datetime] = None
    cutoff_source_table: Optional[str] = None
    cutoff_source_id: Optional[str] = None
    attested_map: Optional[Dict[str, str]] = None
    sole_ctx: Optional[SoleRelationContext] = None
    if attest_pre_multiinstance_owner:
        cutoff_iso, cutoff_dt, cutoff_source_table, cutoff_source_id, attested_map, _ = prepare_attestation_context(
            conn, canonical_instance=instance, prior_attestation=prior_att,
            has_prior_attestation=has_prior_att, require_match=True,
        )
    if attest_sole_relation_owner:
        sole_ctx, _ = prepare_sole_relation_context(
            conn, canonical_instance=instance, relation_id=relation_id, user_id=user_id,
            prior_record=prior_sole, has_prior_record=has_prior_sole, require_valid=True,
        )
    snapshots = read_legacy_snapshots(_discover_legacy_files(root))
    provenance = _verify_source_provenance(
        conn, snapshots, instance=instance, relation_id=relation_id, user_id=user_id,
        attestation_cutoff_dt=cutoff_dt, attested_map=attested_map,
        sole_relation_ctx=sole_ctx,
    )
    attestation_record: Optional[Dict[str, Any]] = None
    if attest_pre_multiinstance_owner:
        clean_source_table = str(cutoff_source_table or "").strip()
        clean_source_id = str(cutoff_source_id or "").strip()
        if (
            not cutoff_iso
            or cutoff_dt is None
            or clean_source_table not in VALID_CUTOFF_SOURCE_TABLES
            or not clean_source_id
            or attested_map is None
        ):
            raise ValueError("legacy_diary_attestation_context_incomplete")
        foreign_errors = find_pre_cutoff_foreign_activity(
            conn,
            canonical_instance=instance,
            cutoff_dt=cutoff_dt,
        )
        if foreign_errors:
            raise ValueError(
                "legacy_diary_attestation_foreign_pre_cutoff:" + ",".join(foreign_errors)
            )
        if has_prior_att:
            mismatch_errors = compare_live_attestation(
                manifest_attestation=prior_att, canonical_instance=instance,
                live_iso=cutoff_iso, live_dt=cutoff_dt,
                live_source_table=clean_source_table, live_source_id=clean_source_id,
                live_attested_map=attested_map,
            )
            if mismatch_errors:
                raise ValueError("legacy_diary_attestation_mismatch:" + ",".join(mismatch_errors))
        attestation_record = summarize_attestation(
            canonical_instance=instance,
            cutoff_iso=cutoff_iso,
            cutoff_source_table=clean_source_table,
            cutoff_source_id=clean_source_id,
            attested_map=attested_map,
        )
        provenance["attested_total"] = attestation_record["attested_total"]
        provenance["attested_by_table"] = attestation_record["attested_by_table"]
    sole_attestation_record: Optional[Dict[str, Any]] = None
    if attest_sole_relation_owner:
        if sole_ctx is None:
            raise ValueError("legacy_diary_sole_relation_context_incomplete")
        if sole_ctx.errors:
            raise ValueError("legacy_diary_sole_relation_proof_failed:" + ",".join(sole_ctx.errors))
        if has_prior_sole:
            sole_mismatches = compare_live_sole_relation_attestation(
                manifest_record=prior_sole, canonical_instance=instance,
                relation_id=relation_id, user_id=user_id,
                live_attested_map=sole_ctx.attested_map,
            )
            if sole_mismatches:
                raise ValueError("legacy_diary_sole_relation_mismatch:" + ",".join(sole_mismatches))
        sole_attestation_record = summarize_sole_relation_attestation(
            canonical_instance=instance, relation_id=relation_id, user_id=user_id,
            attested_map=sole_ctx.attested_map,
        )
        provenance["sole_relation_attested_total"] = sole_attestation_record["attested_total"]
        provenance["sole_relation_attested_by_table"] = sole_attestation_record["attested_by_table"]
    conflicting_handles = {item["source"] for item in provenance["conflicts"]}
    if conflicting_handles and not drop_conflicting_sources:
        raise ValueError(
            "legacy_diary_source_provenance_conflict:"
            + ",".join(item["source"] for item in provenance["conflicts"])
        )
    gaps = _provenance_gaps(provenance)
    if apply and gaps:
        raise ValueError("legacy_diary_source_provenance_unverified:" + ",".join(gaps))
    sanitized_plan: Dict[str, SanitizedFile] = (
        plan_sanitized_bytes([(s.rel_path, s.raw_bytes) for s in snapshots], conflicting_handles)
        if drop_conflicting_sources else {}
    )
    omissions = [san.to_omission_record() for san in sanitized_plan.values()]
    omitted_sources = sorted({s for san in sanitized_plan.values() for s in san.omitted_sources})

    now = datetime.now(timezone.utc).isoformat()
    migrated_at = (existing_manifest.get("migrated_at") if existing_manifest else now) or now
    manifest_written = False
    if apply and snapshots and existing_manifest is None:
        claim = build_manifest_payload(
            instance=instance, relation_id=relation_id, user_id=user_id, status="in_progress",
            migrated_at=migrated_at, updated_at=now, provenance=provenance, files=[],
            drop_conflicting_sources=drop_conflicting_sources,
            conflicting_sources_omitted=omitted_sources, omissions=omissions,
            pre_multiinstance_attestation=attestation_record,
            sole_relation_attestation=sole_attestation_record,
            merge_existing_destination=merge_existing_destination,
        )
        try:
            create_manifest_exclusive(mpath, claim)
        except FileExistsError:
            existing_manifest = load_existing_manifest(mpath)
            previous_files = check_manifest_claim(
                existing_manifest, instance=instance, relation_id=relation_id, user_id=user_id
            )
        else:
            existing_manifest = claim
            manifest_written = True

    has_prior_pending_timeline = bool(
        existing_manifest is not None and "pending_timeline_merge" in existing_manifest
    )
    prior_pending_timeline = (
        existing_manifest.get("pending_timeline_merge")
        if has_prior_pending_timeline
        else None
    )
    resuming_in_progress = bool(
        existing_manifest is not None and existing_manifest.get("status") == "in_progress"
    )

    def _persist_pending_timeline(details: Dict[str, Any]) -> None:
        prior_entries = list(existing_manifest.get("files") or []) if existing_manifest else []
        pending_payload = build_manifest_payload(
            instance=instance, relation_id=relation_id, user_id=user_id, status="in_progress",
            migrated_at=migrated_at, updated_at=now, provenance=provenance, files=prior_entries,
            drop_conflicting_sources=drop_conflicting_sources,
            conflicting_sources_omitted=omitted_sources, omissions=omissions,
            pre_multiinstance_attestation=attestation_record,
            sole_relation_attestation=sole_attestation_record,
            merge_existing_destination=merge_existing_destination,
            pending_timeline_merge=details,
        )
        write_json_atomic(mpath, pending_payload)

    entries: List[Dict[str, Any]] = []
    totals: Dict[str, int] = {"copied": 0, "identical": 0, "conflict": 0, "would_copy": 0}
    if merge_existing_destination:
        totals.update({"merged": 0, "would_merge": 0, "preserved_dest": 0, "would_preserve_dest": 0})
    for snap in snapshots:
        rel_path, source = snap.rel_path, snap.source_path
        destination = dest_dir / rel_path
        assert_no_symlink_in_path(destination, root)
        if apply:
            destination.parent.mkdir(parents=True, exist_ok=True)
        assert_within(destination, dest_dir, "legacy_diary_destination_outside_relation")
        san = sanitized_plan.get(rel_path)
        payload_bytes = san.content if san is not None else snap.raw_bytes
        expected_hash = san.destination_sha256 if san is not None else snap.sha256
        record: Dict[str, Any] = {
            "rel_path": rel_path, "source_path": str(source), "destination_path": str(destination),
            "sha256": expected_hash, "bytes": len(payload_bytes), "origin_class": ORIGIN_CLASS_MIGRATED_LEGACY,
        }
        if san is not None:
            record.update({
                "source_sha256": san.source_sha256, "source_bytes": snap.size, "sanitized": True,
                "omitted_count": san.omitted_count, "omitted_sources": san.omitted_sources,
                "omitted_by_source": san.omitted_by_source,
            })
        if rel_path == "timeline.json" and apply:
            with timeline_lock(dest_dir):
                if merge_existing_destination and has_prior_pending_timeline and not destination.exists():
                    raise ValueError("legacy_diary_merge_resume_state_mismatch:timeline.json")
                copied_now = (
                    _write_bytes_no_overwrite(payload_bytes, destination)
                    if not destination.exists()
                    else False
                )
                if copied_now:
                    record["status"], record["copied_at"] = "copied", now
                    totals["copied"] += 1
                elif destination.is_file():
                    dest_hash = sha256_file(destination)
                    prev_entry = previous_files.get(rel_path, {})
                    record["copied_at"] = prev_entry.get("copied_at") or now
                    if (
                        dest_hash == expected_hash
                        and not (
                            merge_existing_destination
                            and (
                                has_prior_pending_timeline
                                or prev_entry.get("merge_mode") == MERGE_MODE_TIMELINE_UNION
                            )
                        )
                    ):
                        record["status"] = "identical"
                        totals["identical"] += 1
                    elif merge_existing_destination:
                        _handle_existing_merge(
                            rel_path=rel_path,
                            destination=destination,
                            dest_dir=dest_dir,
                            root=root,
                            dest_hash=dest_hash,
                            payload_bytes=payload_bytes,
                            expected_hash=expected_hash,
                            previous_entry=prev_entry,
                            record=record,
                            apply=apply,
                            totals=totals,
                            has_pending_timeline_merge=has_prior_pending_timeline,
                            pending_timeline_merge=prior_pending_timeline,
                            resuming_in_progress=resuming_in_progress,
                            on_pending_timeline_merge=_persist_pending_timeline,
                        )
                    else:
                        record["status"], record["destination_sha256"] = "conflict", dest_hash
                        totals["conflict"] += 1
                else:
                    record["status"], record["copied_at"] = "would_copy", now
                    totals["would_copy"] += 1
            entries.append(record)
            continue
        copied_now = _write_bytes_no_overwrite(payload_bytes, destination) if (apply and not destination.exists()) else False
        if copied_now:
            record["status"], record["copied_at"] = "copied", now
            totals["copied"] += 1
        elif destination.is_file():
            dest_hash = sha256_file(destination)
            prev_entry = previous_files.get(rel_path, {})
            record["copied_at"] = prev_entry.get("copied_at") or now
            if (
                dest_hash == expected_hash
                and not (
                    merge_existing_destination
                    and rel_path == "timeline.json"
                    and (
                        has_prior_pending_timeline
                        or prev_entry.get("merge_mode") == MERGE_MODE_TIMELINE_UNION
                    )
                )
            ):
                record["status"] = "identical"
                totals["identical"] += 1
            elif merge_existing_destination:
                _handle_existing_merge(
                    rel_path=rel_path,
                    destination=destination,
                    dest_dir=dest_dir,
                    root=root,
                    dest_hash=dest_hash,
                    payload_bytes=payload_bytes,
                    expected_hash=expected_hash,
                    previous_entry=prev_entry,
                    record=record,
                    apply=apply,
                    totals=totals,
                    has_pending_timeline_merge=has_prior_pending_timeline if rel_path == "timeline.json" else False,
                    pending_timeline_merge=prior_pending_timeline if rel_path == "timeline.json" else None,
                    resuming_in_progress=resuming_in_progress,
                    on_pending_timeline_merge=_persist_pending_timeline if rel_path == "timeline.json" else None,
                )
            else:
                record["status"], record["destination_sha256"] = "conflict", dest_hash
                totals["conflict"] += 1
        else:
            record["status"], record["copied_at"] = "would_copy", now
            totals["would_copy"] += 1
        entries.append(record)

    final_status = ("unverified" if gaps else "dry_run") if not apply else ("conflict" if totals["conflict"] else "complete")
    if apply and entries:
        final_payload = build_manifest_payload(
            instance=instance, relation_id=relation_id, user_id=user_id, status=final_status,
            migrated_at=migrated_at, updated_at=now, provenance=provenance, files=entries,
            drop_conflicting_sources=drop_conflicting_sources,
            conflicting_sources_omitted=omitted_sources, omissions=omissions,
            pre_multiinstance_attestation=attestation_record,
            sole_relation_attestation=sole_attestation_record,
            merge_existing_destination=merge_existing_destination,
        )
        if not (
            existing_manifest is not None
            and existing_manifest.get("status") == "complete"
            and final_status == "complete"
            and all(e.get("status") == "identical" for e in entries)
            and _manifest_materially_equal(existing_manifest, final_payload)
        ):
            write_json_atomic(mpath, final_payload)
            manifest_written = True
    return {
        "mode": "apply" if apply else "dry-run",
        "status": final_status,
        "agent_instance": instance,
        "relation_id": relation_id,
        "participant_user_id": user_id,
        "root_dir": str(root),
        "destination_dir": str(dest_dir),
        "manifest_path": str(mpath),
        "manifest_written": manifest_written,
        "drop_conflicting_sources": bool(drop_conflicting_sources),
        "merge_existing_destination": bool(merge_existing_destination),
        "conflicting_sources_omitted": omitted_sources,
        "omissions": omissions,
        "pre_multiinstance_attestation": attestation_record,
        "sole_relation_attestation": sole_attestation_record,
        "totals": totals,
        "db_provenance": provenance,
        "files": entries,
    }


def migrate_legacy_agent_diary(
    db: Any,
    root_dir: Path = DEFAULT_AGENT_DIR,
    *,
    instance: Optional[str] = None,
    relation_id: str,
    user_id: str,
    apply: bool = False,
    confirm_legacy_owner: bool = False,
    drop_conflicting_sources: bool = False,
    attest_pre_multiinstance_owner: bool = False,
    attest_sole_relation_owner: bool = False,
    merge_existing_destination: bool = False,
) -> Dict[str, Any]:
    """Plan or execute an exclusive, proven-link copy of legacy root diary files."""
    if merge_existing_destination and not confirm_legacy_owner:
        raise ValueError("legacy_diary_merge_requires_confirmation")
    if attest_sole_relation_owner and not confirm_legacy_owner:
        raise ValueError("legacy_diary_sole_relation_requires_confirmation")
    if attest_sole_relation_owner and not attest_pre_multiinstance_owner:
        raise ValueError("legacy_diary_sole_relation_requires_pre_multiinstance_attestation")
    if attest_pre_multiinstance_owner and not confirm_legacy_owner:
        raise ValueError("legacy_diary_attestation_requires_confirmation")
    if apply and not confirm_legacy_owner:
        raise ValueError("legacy_diary_confirmation_required")
    clean_instance = str(instance or "").strip() or _canonical_root_instance()
    _validate_target_binding(db, instance=clean_instance, relation_id=relation_id, user_id=user_id)
    clean_relation = _safe_path_segment(relation_id, "invalid_relation_id_path")
    clean_user = str(user_id).strip()
    root = Path(root_dir)
    if apply and root.exists():
        if root.is_symlink():
            raise ValueError(f"legacy_diary_symlink_rejected:{root}")
        with migration_lock(root):
            return _execute_migration(
                db, root, instance=clean_instance, relation_id=clean_relation, user_id=clean_user,
                apply=True, drop_conflicting_sources=drop_conflicting_sources,
                attest_pre_multiinstance_owner=attest_pre_multiinstance_owner,
                attest_sole_relation_owner=attest_sole_relation_owner,
                merge_existing_destination=merge_existing_destination,
            )
    return _execute_migration(
        db, root, instance=clean_instance, relation_id=clean_relation, user_id=clean_user,
        apply=apply, drop_conflicting_sources=drop_conflicting_sources,
        attest_pre_multiinstance_owner=attest_pre_multiinstance_owner,
        attest_sole_relation_owner=attest_sole_relation_owner,
        merge_existing_destination=merge_existing_destination,
    )


def verify_legacy_agent_diary(
    db: Any,
    root_dir: Path = DEFAULT_AGENT_DIR,
    *,
    instance: Optional[str] = None,
    relation_id: str,
    user_id: str,
) -> Dict[str, Any]:
    """Verify legacy root files match target copies and manifest integrity."""
    clean_instance = str(instance or "").strip() or _canonical_root_instance()
    _validate_target_binding(db, instance=clean_instance, relation_id=relation_id, user_id=user_id)
    clean_relation = _safe_path_segment(relation_id, "invalid_relation_id_path")
    clean_user = str(user_id).strip()
    root = Path(root_dir)
    if root.is_symlink():
        raise ValueError(f"legacy_diary_symlink_rejected:{root}")
    dest_dir = resolve_agent_diary_dir(root, agent_instance=clean_instance, relation_id=clean_relation)
    existing_manifest = load_existing_manifest(manifest_path(root))
    check_manifest_claim(
        existing_manifest, instance=clean_instance, relation_id=clean_relation, user_id=clean_user
    )
    snapshots = read_legacy_snapshots(_discover_legacy_files(root))

    def _check_provenance() -> Tuple[set[str], List[str]]:
        conn = getattr(db, "conn", db)
        manifest_att = existing_manifest.get("pre_multiinstance_attestation") if existing_manifest else None
        has_manifest_sole = bool(existing_manifest is not None and "sole_relation_attestation" in existing_manifest)
        manifest_sole = existing_manifest.get("sole_relation_attestation") if has_manifest_sole else None
        live_iso = live_source_table = live_source_id = None
        live_dt: Optional[datetime] = None
        live_attested_map: Optional[Dict[str, str]] = None
        sole_ctx: Optional[SoleRelationContext] = None
        att_errors: List[str] = []
        if manifest_att is not None:
            if isinstance(manifest_att, dict):
                live_iso, live_dt, live_source_table, live_source_id, live_attested_map, att_errors = prepare_attestation_context(
                    conn, canonical_instance=clean_instance, prior_attestation=manifest_att,
                    has_prior_attestation=True, require_match=False,
                )
            else:
                att_errors = ["manifest_attestation_invalid"]
        if has_manifest_sole:
            if manifest_att is None:
                att_errors.append("manifest_sole_relation_without_pre_multiinstance")
            if isinstance(manifest_sole, dict):
                sole_struct = validate_sole_relation_record(
                    manifest_sole,
                    expected_instance=clean_instance,
                    expected_relation_id=clean_relation,
                    expected_user_id=clean_user,
                )
                att_errors.extend(sole_struct)
                sole_ctx, sole_init_errors = prepare_sole_relation_context(
                    conn, canonical_instance=clean_instance, relation_id=clean_relation,
                    user_id=clean_user, prior_record=manifest_sole,
                    has_prior_record=True, require_valid=False,
                )
                att_errors.extend(sole_init_errors)
            else:
                att_errors.append("manifest_sole_relation_invalid")
        prov = _verify_source_provenance(
            conn, snapshots, instance=clean_instance, relation_id=clean_relation, user_id=clean_user,
            attestation_cutoff_dt=live_dt, attested_map=live_attested_map,
            sole_relation_ctx=sole_ctx,
        )
        if isinstance(manifest_att, dict) and live_dt is not None:
            clean_table = str(live_source_table or "").strip()
            clean_id = str(live_source_id or "").strip()
            if (
                not live_iso
                or clean_table not in VALID_CUTOFF_SOURCE_TABLES
                or not clean_id
                or live_attested_map is None
            ):
                att_errors.append("legacy_diary_attestation_context_incomplete")
            else:
                foreign_errors = find_pre_cutoff_foreign_activity(
                    conn,
                    canonical_instance=clean_instance,
                    cutoff_dt=live_dt,
                )
                att_errors.extend(
                    f"legacy_diary_attestation_foreign_pre_cutoff:{err}"
                    for err in foreign_errors
                )
                att_errors.extend(compare_live_attestation(
                    manifest_attestation=manifest_att, canonical_instance=clean_instance,
                    live_iso=live_iso, live_dt=live_dt,
                    live_source_table=clean_table, live_source_id=clean_id,
                    live_attested_map=live_attested_map,
                ))
        if isinstance(manifest_sole, dict) and sole_ctx is not None:
            att_errors.extend(sole_ctx.errors)
            att_errors.extend(compare_live_sole_relation_attestation(
                manifest_record=manifest_sole, canonical_instance=clean_instance,
                relation_id=clean_relation, user_id=clean_user,
                live_attested_map=sole_ctx.attested_map,
            ))
        return {item["source"] for item in prov["conflicts"]}, list(dict.fromkeys(att_errors)) + _provenance_gaps(prov)

    return verify_manifest_and_snapshots(
        root=root, dest_dir=dest_dir, existing_manifest=existing_manifest,
        snapshots=snapshots, allowed_top_level=LEGACY_TOP_LEVEL_FILES,
        check_provenance=_check_provenance,
    )


def _open_sqlite(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root-dir", type=Path, default=DEFAULT_AGENT_DIR)
    parser.add_argument("--db-path", default=None)
    parser.add_argument("--instance", default=None)
    parser.add_argument("--relation-id", required=True)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm-legacy-owner", action="store_true")
    parser.add_argument("--drop-conflicting-sources", action="store_true")
    parser.add_argument("--attest-pre-multiinstance-owner", action="store_true")
    parser.add_argument("--attest-sole-relation-owner", action="store_true")
    parser.add_argument("--merge-existing-destination", action="store_true")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    db_path = args.db_path
    if not db_path:
        from core.config import Config

        db_path = Config.SQLITE_PATH
    conn = _open_sqlite(db_path)
    try:
        if args.verify:
            if args.attest_pre_multiinstance_owner or args.attest_sole_relation_owner:
                raise ValueError("legacy_diary_verify_does_not_accept_attestation_flag")
            if args.merge_existing_destination:
                raise ValueError("legacy_diary_verify_does_not_accept_merge_flag")
            report = verify_legacy_agent_diary(
                conn, args.root_dir, instance=args.instance, relation_id=args.relation_id, user_id=args.user_id
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 1
        report = migrate_legacy_agent_diary(
            conn, args.root_dir, instance=args.instance, relation_id=args.relation_id, user_id=args.user_id,
            apply=args.apply, confirm_legacy_owner=args.confirm_legacy_owner,
            drop_conflicting_sources=args.drop_conflicting_sources,
            attest_pre_multiinstance_owner=args.attest_pre_multiinstance_owner,
            attest_sole_relation_owner=args.attest_sole_relation_owner,
            merge_existing_destination=args.merge_existing_destination,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if (report["totals"]["conflict"] or report["status"] == "unverified") else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
