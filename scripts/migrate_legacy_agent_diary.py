#!/usr/bin/env python3
"""Safe, explicit migration for legacy root ``jung_v1`` diary files.

Follows the repository's C12c4 "copy + manifest, originals untouched" pattern
(``scripts/migrate_legacy_user_data.py``). When a Relation is active on
``jung_v1``, runtime code isolates files under
``<root>/instances/<instance>/relations/<relation_id>/`` and never attributes
unscoped ``<root>`` files to a Relation by inference.

Guards:
- Dry-run by default; ``--apply`` requires ``--confirm-legacy-owner``.
- Requires explicit ``--relation-id`` and ``--user-id`` (no auto-selection).
- Accepts only ``DEFAULT_AGENT_INSTANCE`` (canonical root instance).
- Verifies ``agent_relations`` ownership and eligibility (active + granted).
- Scans ``source#id`` handles in legacy files and aborts before copying on any
  SQLite conflict (different user, instance, or Relation).
- Rejects symlinks and path traversal on source and destination.
- Writes an atomic single-claim ``legacy_diary_migration_manifest.json`` so a
  second Relation cannot claim the same root. Re-runs for the same owner are
  idempotent and never overwrite conflicting destination files.
- Originals in ``<root>`` are never modified or deleted.

Usage:
    python scripts/migrate_legacy_agent_diary.py --relation-id REL --user-id UID
    python scripts/migrate_legacy_agent_diary.py --relation-id REL --user-id UID --apply --confirm-legacy-owner
    python scripts/migrate_legacy_agent_diary.py --relation-id REL --user-id UID --verify
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from agent_diary import (
    DEFAULT_AGENT_DIR,
    PROFILE_SOURCE_RE,
    _canonical_root_instance,
    _safe_path_segment,
    resolve_agent_diary_dir,
)
from core.db.relation_scope import relations_api
from core.db.relations import assert_relation_eligible

logger = logging.getLogger(__name__)
ORIGIN_CLASS_MIGRATED_LEGACY = "migrated_legacy_root"
MANIFEST_FILENAME = "legacy_diary_migration_manifest.json"
LEGACY_TOP_LEVEL_FILES = ("profile.md", "profile_meta.json", "timeline.json")

_SOURCE_REF_PARSE_RE = re.compile(
    r"\b(loop|conversation|dream|will|meta|rumination_insight|work_run|"
    r"work_ticket|work_delivery|hobby_artifact|agent_development)#(\d+)\b"
)
# Source handle -> (table, user_col, instance_col, relation_col)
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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_path(root_dir: Path) -> Path:
    return root_dir / MANIFEST_FILENAME


def _assert_no_symlink_in_path(path: Path, stop_at: Path) -> None:
    current = path
    while True:
        if current.is_symlink():
            raise ValueError(f"legacy_diary_symlink_rejected:{current}")
        if current == stop_at or current.parent == current:
            break
        current = current.parent


def _assert_within(path: Path, root: Path, error_code: str) -> None:
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if resolved_path != resolved_root and resolved_root not in resolved_path.parents:
        raise ValueError(f"{error_code}:{path}")


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ? LIMIT 1",
        (table_name,),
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
            _assert_within(candidate, root_dir, "legacy_diary_source_outside_root")
            found.append((name, candidate))
    sessions_dir = root_dir / "sessions"
    if sessions_dir.is_symlink():
        raise ValueError(f"legacy_diary_symlink_rejected:{sessions_dir}")
    if sessions_dir.is_dir():
        for entry in sorted(sessions_dir.iterdir()):
            if entry.is_symlink():
                raise ValueError(f"legacy_diary_symlink_rejected:{entry}")
            if entry.is_file() and entry.suffix == ".md":
                _assert_within(entry, root_dir, "legacy_diary_source_outside_root")
                found.append((f"sessions/{entry.name}", entry))
    return found


def _verify_source_provenance(
    conn: sqlite3.Connection,
    files: Sequence[Tuple[str, Path]],
    *,
    instance: str,
    relation_id: str,
    user_id: str,
) -> Dict[str, Any]:
    refs: Dict[str, set[int]] = {}
    for _rel, src in files:
        try:
            text = src.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"legacy_diary_unreadable_file:{src}") from exc
        for handle in PROFILE_SOURCE_RE.findall(text):
            match = _SOURCE_REF_PARSE_RE.fullmatch(handle)
            if match:
                refs.setdefault(match.group(1), set()).add(int(match.group(2)))

    checked = matched = 0
    missing_rows: List[str] = []
    skipped_tables: List[str] = []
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
            else:
                matched += 1
    return {
        "checked": checked,
        "matched": matched,
        "missing_rows": missing_rows,
        "skipped_tables": skipped_tables,
        "conflicts": conflicts,
    }


def _load_existing_manifest(path: Path) -> Optional[Dict[str, Any]]:
    if path.is_symlink():
        raise ValueError(f"legacy_diary_symlink_rejected:{path}")
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"legacy_diary_manifest_invalid:{path}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"legacy_diary_manifest_invalid:{path}")
    return data


def _check_manifest_claim(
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


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".legacy_diary_manifest.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError as exc:
            logger.warning("legacy_diary_temp_cleanup_failed path=%s error=%s", tmp_name, exc)
        raise


def migrate_legacy_agent_diary(
    db: Any,
    root_dir: Path = DEFAULT_AGENT_DIR,
    *,
    instance: Optional[str] = None,
    relation_id: str,
    user_id: str,
    apply: bool = False,
    confirm_legacy_owner: bool = False,
) -> Dict[str, Any]:
    """Plan or execute a proven-link copy of legacy root diary files."""
    if apply and not confirm_legacy_owner:
        raise ValueError("legacy_diary_confirmation_required")
    clean_instance = str(instance or "").strip() or _canonical_root_instance()
    _validate_target_binding(db, instance=clean_instance, relation_id=relation_id, user_id=user_id)
    clean_relation = _safe_path_segment(relation_id, "invalid_relation_id_path")
    clean_user = str(user_id).strip()
    root = Path(root_dir)
    dest_dir = resolve_agent_diary_dir(root, agent_instance=clean_instance, relation_id=clean_relation)
    mpath = manifest_path(root)
    existing_manifest = _load_existing_manifest(mpath)
    previous_files = _check_manifest_claim(
        existing_manifest, instance=clean_instance, relation_id=clean_relation, user_id=clean_user
    )
    files = _discover_legacy_files(root)
    provenance = _verify_source_provenance(
        getattr(db, "conn", db), files, instance=clean_instance, relation_id=clean_relation, user_id=clean_user
    )
    if provenance["conflicts"]:
        raise ValueError(
            "legacy_diary_source_provenance_conflict:"
            + ",".join(item["source"] for item in provenance["conflicts"])
        )

    now = datetime.now(timezone.utc).isoformat()
    entries: List[Dict[str, Any]] = []
    totals = {"copied": 0, "identical": 0, "conflict": 0, "would_copy": 0}
    for rel_path, source in files:
        destination = dest_dir / rel_path
        _assert_no_symlink_in_path(destination, root)
        if apply:
            destination.parent.mkdir(parents=True, exist_ok=True)
        _assert_within(destination, dest_dir, "legacy_diary_destination_outside_relation")
        source_hash = sha256_file(source)
        record: Dict[str, Any] = {
            "rel_path": rel_path,
            "source_path": str(source),
            "destination_path": str(destination),
            "sha256": source_hash,
            "bytes": source.stat().st_size,
            "origin_class": ORIGIN_CLASS_MIGRATED_LEGACY,
        }
        if destination.is_file():
            dest_hash = sha256_file(destination)
            record["copied_at"] = previous_files.get(rel_path, {}).get("copied_at") or now
            if dest_hash == source_hash:
                record["status"] = "identical"
                totals["identical"] += 1
            else:
                record["status"] = "conflict"
                record["destination_sha256"] = dest_hash
                totals["conflict"] += 1
        else:
            record["status"] = "copied" if apply else "would_copy"
            record["copied_at"] = now
            totals["copied" if apply else "would_copy"] += 1
            if apply:
                shutil.copy2(source, destination)
        entries.append(record)

    manifest_written = False
    if apply and entries:
        _write_json_atomic(mpath, {
            "schema_version": 1,
            "origin_class": ORIGIN_CLASS_MIGRATED_LEGACY,
            "agent_instance": clean_instance,
            "relation_id": clean_relation,
            "participant_user_id": clean_user,
            "confirmed_by_operator": True,
            "migrated_at": (existing_manifest.get("migrated_at") if existing_manifest else now) or now,
            "updated_at": now,
            "db_provenance": provenance,
            "files": entries,
        })
        manifest_written = True
    return {
        "mode": "apply" if apply else "dry-run",
        "agent_instance": clean_instance,
        "relation_id": clean_relation,
        "participant_user_id": clean_user,
        "root_dir": str(root),
        "destination_dir": str(dest_dir),
        "manifest_path": str(mpath),
        "manifest_written": manifest_written,
        "totals": totals,
        "db_provenance": provenance,
        "files": entries,
    }


def verify_legacy_agent_diary(
    db: Any,
    root_dir: Path = DEFAULT_AGENT_DIR,
    *,
    instance: Optional[str] = None,
    relation_id: str,
    user_id: str,
) -> Dict[str, Any]:
    """Verify every legacy root file matches the target Relation copy."""
    clean_instance = str(instance or "").strip() or _canonical_root_instance()
    _validate_target_binding(db, instance=clean_instance, relation_id=relation_id, user_id=user_id)
    clean_relation = _safe_path_segment(relation_id, "invalid_relation_id_path")
    clean_user = str(user_id).strip()
    root = Path(root_dir)
    dest_dir = resolve_agent_diary_dir(root, agent_instance=clean_instance, relation_id=clean_relation)
    existing_manifest = _load_existing_manifest(manifest_path(root))
    _check_manifest_claim(
        existing_manifest, instance=clean_instance, relation_id=clean_relation, user_id=clean_user
    )
    files = _discover_legacy_files(root)
    missing: List[str] = []
    mismatches: List[str] = []
    for rel_path, source in files:
        destination = dest_dir / rel_path
        _assert_no_symlink_in_path(destination, root)
        if not destination.is_file():
            missing.append(rel_path)
        elif sha256_file(source) != sha256_file(destination):
            mismatches.append(rel_path)
    return {
        "checked": len(files),
        "missing": missing,
        "mismatches": mismatches,
        "manifest_present": existing_manifest is not None,
        "ok": existing_manifest is not None and not missing and not mismatches,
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
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["totals"]["conflict"] else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
