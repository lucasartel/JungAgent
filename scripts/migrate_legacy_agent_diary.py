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
)
from core.db.relation_scope import relations_api
from core.db.relations import assert_relation_eligible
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
    load_existing_manifest,
    manifest_path,
    migration_lock,
    read_legacy_snapshots,
    sha256_file,
    write_bytes_no_overwrite as _write_bytes_no_overwrite,
    write_json_atomic,
)
from scripts.legacy_diary_sanitize import (
    SanitizedFile,
    extract_handles_from_text,
    plan_sanitized_bytes,
    verify_sanitized_entry,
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
    "work_run": ("work_runs", None, "agent_instance", None),
    "work_ticket": ("work_approval_tickets", None, "agent_instance", None),
    "work_delivery": ("work_delivery_events", None, "agent_instance", None),
}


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
    conflicts: List[Dict[str, Any]] = []
    for kind in sorted(refs):
        table, user_col, inst_col, rel_col = _SOURCE_TABLE_MAP[kind]
        if not _table_exists(conn, table):
            skipped_tables.append(table)
            continue
        cols = _table_columns(conn, table)
        select_cols = ["id"] + [c for c in (user_col, inst_col, rel_col) if c and c in cols]
        sql = f"SELECT {', '.join(select_cols)} FROM {table} WHERE id = ? LIMIT 1"
        for row_id in sorted(refs[kind]):
            checked += 1
            raw = conn.execute(sql, (row_id,)).fetchone()
            if raw is None:
                missing_rows.append(f"{kind}#{row_id}")
                continue
            row = {col: raw[i] for i, col in enumerate(select_cols)}
            reasons: List[str] = []
            for col, expected, tag in (
                (user_col, user_id, "user_mismatch"),
                (inst_col, instance, "instance_mismatch"),
                (rel_col, relation_id, "relation_mismatch"),
            ):
                if col and col in row and row[col] is not None:
                    val = str(row[col]).strip()
                    if val and val != expected:
                        reasons.append(f"{tag}:{val}")
            if reasons:
                conflicts.append({"source": f"{kind}#{row_id}", "table": table, "reasons": reasons})
            elif user_col and (user_col not in row or not str(row[user_col] or "").strip()):
                reason = "user_column_missing" if user_col not in row else "user_id_empty"
                unverified_rows.append({"source": f"{kind}#{row_id}", "table": table, "reason": reason})
            else:
                matched += 1
    return {
        "checked": checked, "matched": matched, "missing_rows": missing_rows,
        "skipped_tables": skipped_tables, "unverified_rows": unverified_rows, "conflicts": conflicts,
    }


def _provenance_gaps(provenance: Dict[str, Any]) -> List[str]:
    gaps = [f"table_missing:{t}" for t in (provenance.get("skipped_tables") or [])]
    gaps.extend(f"row_missing:{s}" for s in (provenance.get("missing_rows") or []))
    gaps.extend(f"{i['reason']}:{i['source']}" for i in (provenance.get("unverified_rows") or []))
    return gaps


def _execute_migration(
    db: Any, root: Path, *, instance: str, relation_id: str, user_id: str,
    apply: bool, drop_conflicting_sources: bool = False,
) -> Dict[str, Any]:
    dest_dir = resolve_agent_diary_dir(root, agent_instance=instance, relation_id=relation_id)
    mpath = manifest_path(root)
    existing_manifest = load_existing_manifest(mpath)
    previous_files = check_manifest_claim(
        existing_manifest, instance=instance, relation_id=relation_id, user_id=user_id
    )
    snapshots = read_legacy_snapshots(_discover_legacy_files(root))
    provenance = _verify_source_provenance(
        getattr(db, "conn", db), snapshots, instance=instance, relation_id=relation_id, user_id=user_id
    )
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

    entries: List[Dict[str, Any]] = []
    totals = {"copied": 0, "identical": 0, "conflict": 0, "would_copy": 0}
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
        copied_now = _write_bytes_no_overwrite(payload_bytes, destination) if (apply and not destination.exists()) else False
        if copied_now:
            record["status"], record["copied_at"] = "copied", now
            totals["copied"] += 1
        elif destination.is_file():
            dest_hash = sha256_file(destination)
            record["copied_at"] = previous_files.get(rel_path, {}).get("copied_at") or now
            if dest_hash == expected_hash:
                record["status"] = "identical"
                totals["identical"] += 1
            else:
                record["status"], record["destination_sha256"] = "conflict", dest_hash
                totals["conflict"] += 1
        else:
            record["status"], record["copied_at"] = "would_copy", now
            totals["would_copy"] += 1
        entries.append(record)

    final_status = ("unverified" if gaps else "dry_run") if not apply else ("conflict" if totals["conflict"] else "complete")
    if apply and entries:
        write_json_atomic(mpath, build_manifest_payload(
            instance=instance, relation_id=relation_id, user_id=user_id, status=final_status,
            migrated_at=migrated_at, updated_at=now, provenance=provenance, files=entries,
            drop_conflicting_sources=drop_conflicting_sources,
            conflicting_sources_omitted=omitted_sources, omissions=omissions,
        ))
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
        "conflicting_sources_omitted": omitted_sources,
        "omissions": omissions,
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
) -> Dict[str, Any]:
    """Plan or execute an exclusive, proven-link copy of legacy root diary files."""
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
            )
    return _execute_migration(
        db, root, instance=clean_instance, relation_id=clean_relation, user_id=clean_user,
        apply=apply, drop_conflicting_sources=drop_conflicting_sources,
    )


def verify_legacy_agent_diary(
    db: Any,
    root_dir: Path = DEFAULT_AGENT_DIR,
    *,
    instance: Optional[str] = None,
    relation_id: str,
    user_id: str,
) -> Dict[str, Any]:
    """Verify every legacy root file matches the target Relation copy and claim is complete."""
    clean_instance = str(instance or "").strip() or _canonical_root_instance()
    _validate_target_binding(db, instance=clean_instance, relation_id=relation_id, user_id=user_id)
    clean_relation = _safe_path_segment(relation_id, "invalid_relation_id_path")
    clean_user = str(user_id).strip()
    root = Path(root_dir)
    if root.is_symlink():
        raise ValueError(f"legacy_diary_symlink_rejected:{root}")
    dest_dir = resolve_agent_diary_dir(root, agent_instance=clean_instance, relation_id=clean_relation)
    existing_manifest = load_existing_manifest(manifest_path(root))
    manifest_files = check_manifest_claim(
        existing_manifest, instance=clean_instance, relation_id=clean_relation, user_id=clean_user
    )
    manifest_status = str(existing_manifest.get("status") or "in_progress") if existing_manifest else None
    manifest_drop = bool(existing_manifest and existing_manifest.get("drop_conflicting_sources"))
    manifest_omitted = set((existing_manifest or {}).get("conflicting_sources_omitted") or [])
    manifest_omissions = {
        str(item["rel_path"]): item
        for item in ((existing_manifest or {}).get("omissions") or [])
        if isinstance(item, dict) and item.get("rel_path")
    }
    snapshots = read_legacy_snapshots(_discover_legacy_files(root))
    has_sanitized = any(bool(e.get("sanitized")) for e in manifest_files.values())
    live_conflicts: set[str] = set()
    provenance_gaps: List[str] = []
    if has_sanitized:
        prov = _verify_source_provenance(
            getattr(db, "conn", db), snapshots, instance=clean_instance, relation_id=clean_relation, user_id=clean_user
        )
        live_conflicts = {item["source"] for item in prov["conflicts"]}
        provenance_gaps = _provenance_gaps(prov)
    missing: List[str] = []
    mismatches: List[str] = []
    sanitized_verified = 0
    for snap in snapshots:
        rel_path = snap.rel_path
        destination = dest_dir / rel_path
        assert_no_symlink_in_path(destination, root)
        if not destination.is_file():
            missing.append(rel_path)
            continue
        entry = manifest_files.get(rel_path) or {}
        if entry.get("sanitized"):
            ok_san = verify_sanitized_entry(
                rel_path=rel_path, source_bytes=snap.raw_bytes,
                source_sha256=snap.sha256, destination_sha256=sha256_file(destination),
                entry=entry, audit=manifest_omissions.get(rel_path) or {},
                manifest_drop=manifest_drop, manifest_omitted=manifest_omitted,
                live_conflicts=live_conflicts,
            )
            if not ok_san:
                mismatches.append(rel_path)
                continue
            sanitized_verified += 1
        elif snap.sha256 != sha256_file(destination):
            mismatches.append(rel_path)
    return {
        "checked": len(snapshots), "sanitized_verified": sanitized_verified,
        "missing": missing, "mismatches": mismatches, "provenance_gaps": provenance_gaps,
        "manifest_present": existing_manifest is not None, "manifest_status": manifest_status,
        "ok": manifest_status == "complete" and not missing and not mismatches and not provenance_gaps,
    }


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
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    db_path = args.db_path
    if not db_path:
        from core.config import Config

        db_path = Config.SQLITE_PATH
    conn = _open_sqlite(db_path)
    try:
        if args.verify:
            report = verify_legacy_agent_diary(
                conn, args.root_dir, instance=args.instance, relation_id=args.relation_id, user_id=args.user_id
            )
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 1
        report = migrate_legacy_agent_diary(
            conn, args.root_dir, instance=args.instance, relation_id=args.relation_id, user_id=args.user_id,
            apply=args.apply, confirm_legacy_owner=args.confirm_legacy_owner,
            drop_conflicting_sources=args.drop_conflicting_sources,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if (report["totals"]["conflict"] or report["status"] == "unverified") else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
