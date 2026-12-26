"""Regression tests for --merge-existing-destination in legacy jung_v1 migration."""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Optional

import pytest

if not hasattr(sys.modules.get("openai"), "OpenAI"):
    _openai = types.ModuleType("openai")
    _openai.OpenAI = object
    sys.modules["openai"] = _openai
if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
    _anthropic = types.ModuleType("anthropic")
    _anthropic.Anthropic = object
    sys.modules["anthropic"] = _anthropic

import instance_config
import scripts.legacy_diary_merge as merge_mod
import scripts.migrate_legacy_agent_diary as mod
from agent_diary import resolve_agent_diary_dir
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_fs import MANIFEST_FILENAME, sha256_bytes, sha256_file
from scripts.migrate_legacy_agent_diary import (
    main as migrate_cli,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _MergeTestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, *, agent_instance: str = "jung_v1") -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._init_relations_schema()

    def resolve_relation_id(
        self,
        *,
        agent_instance: Optional[str] = None,
        participant_user_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> Optional[str]:
        if relation_id:
            rel = self.get_agent_relation(relation_id)
            if not rel:
                return None
            if participant_user_id and str(rel["participant_user_id"]) != str(participant_user_id):
                raise ValueError("relation_participant_mismatch")
            if agent_instance and str(rel["agent_instance"]) != str(agent_instance):
                return None
            return str(relation_id)
        return None


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "merge.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT,
            phase INTEGER DEFAULT 0
        );
        INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', NULL);
        INSERT INTO conversations VALUES (2, 'admin-main', 'jung_v1', 'rel-owner');
        INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', 1);
        """
    )
    conn.commit()
    db = _MergeTestDB(conn)
    db.conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """,
        [
            ("rel-owner", "jung_v1", "admin-main"),
            ("rel-v2", "jung_openbot", "admin-main"),
        ],
    )
    db.conn.commit()

    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True)
    legacy_events = [
        {"date": "2026-12-20", "kind": "conversation", "title": "Legado antigo", "summary": "A", "source": "conversation#1"},
        {"date": "2026-12-22", "kind": "development", "title": "V2-LEAK", "summary": "X", "source": "agent_development#31"},
        {"date": "2026-12-25", "kind": "conversation", "title": "Compartilhado", "summary": "Same", "source": "conversation#1"},
        {"date": "2026-12-25", "kind": "conversation", "title": "Legado mesmo dia", "summary": "L", "source": "conversation#1"},
        {"date": "2026-12-25", "kind": "conversation", "title": "Legado mesmo dia", "summary": "L", "source": "conversation#1"},
    ]
    (root / "profile.md").write_text("# Quem eu era\n", encoding="utf-8")
    (root / "profile_meta.json").write_text('{"cycle_id":"2026-12-18","mode":"legacy"}\n', encoding="utf-8")
    (root / "timeline.json").write_text(json.dumps(legacy_events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (root / "sessions" / "2026-12-20.md").write_text("# Legado 2026-12-20\nConversa conversation#1.\n", encoding="utf-8")

    dest_dir = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")
    (dest_dir / "sessions").mkdir(parents=True)
    dest_events = [
        {"date": "2026-12-19", "kind": "conversation", "title": "Destino mais cedo", "summary": "E", "source": "conversation#2"},
        {"date": "2026-12-25", "kind": "conversation", "title": "Compartilhado", "summary": "Same", "source": "conversation#1"},
        {"date": "2026-12-25", "kind": "conversation", "title": "Novo mesmo dia", "summary": "N", "source": "conversation#2"},
        {"date": "2026-12-26", "kind": "conversation", "title": "Destino recente", "summary": "R", "source": "conversation#2"},
    ]
    (dest_dir / "profile.md").write_text(
        "# Perfil completo jung_v1\nEscrito no ciclo noturno de 26/12 com conteudo preservado.\n",
        encoding="utf-8",
    )
    (dest_dir / "profile_meta.json").write_text('{"cycle_id":"2026-12-26","mode":"llm"}\n', encoding="utf-8")
    (dest_dir / "timeline.json").write_text(json.dumps(dest_events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (dest_dir / "sessions" / "2026-12-25.md").write_text("# Sessao destino\n", encoding="utf-8")

    # Sentinel file for another instance/Relation that must never be touched.
    other_dir = resolve_agent_diary_dir(root, agent_instance="jung_openbot", relation_id="rel-v2")
    other_dir.mkdir(parents=True)
    other_file = other_dir / "profile.md"
    other_file.write_text("# Sentinel v2\n", encoding="utf-8")

    return db, db_path, root, dest_dir, other_file


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_without_merge_flag_still_conflicts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, db_path, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        rc = migrate_cli([
            "--root-dir", str(root), "--db-path", str(db_path),
            "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
            "--drop-conflicting-sources",
        ])
        assert rc == 1
        report = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            drop_conflicting_sources=True,
        )
        assert report["totals"]["conflict"] == 3
        assert not (dest_dir / "profile.legacy.md").exists()
        assert not (dest_dir / "profile_meta.legacy.json").exists()
    finally:
        db.conn.close()


def test_merge_flag_requires_confirmation_and_rejected_with_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, db_path, root, _, _ = _setup_env(tmp_path, monkeypatch)
    try:
        with pytest.raises(ValueError, match="^legacy_diary_merge_requires_confirmation$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                merge_existing_destination=True,
            )
        with pytest.raises(ValueError, match="^legacy_diary_verify_does_not_accept_merge_flag$"):
            migrate_cli([
                "--root-dir", str(root), "--db-path", str(db_path),
                "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
                "--verify", "--merge-existing-destination",
            ])
    finally:
        db.conn.close()


def test_dry_run_merge_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, db_path, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        before = _snapshot_tree(root)
        report = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=False, confirm_legacy_owner=True,
            drop_conflicting_sources=True, merge_existing_destination=True,
        )
        assert report["mode"] == "dry-run"
        assert report["status"] == "dry_run"
        assert report["totals"]["conflict"] == 0
        assert report["totals"]["would_merge"] == 1
        assert report["totals"]["would_preserve_dest"] == 2
        assert report["totals"]["would_copy"] == 1
        assert report["manifest_written"] is False
        assert _snapshot_tree(root) == before
        rc = migrate_cli([
            "--root-dir", str(root), "--db-path", str(db_path),
            "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
            "--confirm-legacy-owner", "--drop-conflicting-sources", "--merge-existing-destination",
        ])
        assert rc == 0
        assert not (root / MANIFEST_FILENAME).exists()
        assert not (dest_dir / "profile.legacy.md").exists()
    finally:
        db.conn.close()


def test_apply_merge_timeline_profile_idempotent_and_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, db_path, root, dest_dir, other_file = _setup_env(tmp_path, monkeypatch)
    try:
        legacy_profile_bytes = (root / "profile.md").read_bytes()
        legacy_meta_bytes = (root / "profile_meta.json").read_bytes()
        legacy_timeline_bytes = (root / "timeline.json").read_bytes()
        dest_profile_bytes = (dest_dir / "profile.md").read_bytes()
        dest_meta_bytes = (dest_dir / "profile_meta.json").read_bytes()
        dest_timeline_bytes = (dest_dir / "timeline.json").read_bytes()
        dest_session_bytes = (dest_dir / "sessions" / "2026-12-25.md").read_bytes()
        other_before = other_file.read_bytes()

        first = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
            drop_conflicting_sources=True, merge_existing_destination=True,
        )
        assert first["status"] == "complete"
        assert first["totals"]["conflict"] == 0
        assert first["totals"]["merged"] == 1
        assert first["totals"]["preserved_dest"] == 2
        assert first["totals"]["copied"] == 1
        assert first["manifest_written"] is True

        # Originals untouched and other instance/Relation untouched.
        assert (root / "profile.md").read_bytes() == legacy_profile_bytes
        assert (root / "profile_meta.json").read_bytes() == legacy_meta_bytes
        assert (root / "timeline.json").read_bytes() == legacy_timeline_bytes
        assert other_file.read_bytes() == other_before

        # Destination profiles preserved; legacy sidecars saved alongside.
        assert (dest_dir / "profile.md").read_bytes() == dest_profile_bytes
        assert (dest_dir / "profile_meta.json").read_bytes() == dest_meta_bytes
        assert (dest_dir / "profile.legacy.md").read_bytes() == legacy_profile_bytes
        assert (dest_dir / "profile_meta.legacy.json").read_bytes() == legacy_meta_bytes
        assert (dest_dir / "sessions" / "2026-12-25.md").read_bytes() == dest_session_bytes

        # Timeline union: sanitized, deduplicated, stable date order (legacy before dest).
        merged_events = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        assert all(ev.get("source") != "agent_development#31" for ev in merged_events)
        assert [(ev["date"], ev["title"]) for ev in merged_events] == [
            ("2026-12-19", "Destino mais cedo"),
            ("2026-12-20", "Legado antigo"),
            ("2026-12-25", "Compartilhado"),
            ("2026-12-25", "Legado mesmo dia"),
            ("2026-12-25", "Novo mesmo dia"),
            ("2026-12-26", "Destino recente"),
        ]
        # Backup of previous destination timeline saved untouched alongside.
        manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert manifest["merge_existing_destination"] is True
        by_rel = {f["rel_path"]: f for f in manifest["files"]}
        t_details = by_rel["timeline.json"]["merge_details"]
        assert t_details["legacy_count"] == 4
        assert t_details["dest_count"] == 4
        assert t_details["result_count"] == 6
        assert t_details["duplicate_count"] == 2
        backup_path = dest_dir / t_details["backup_rel_path"]
        assert backup_path.read_bytes() == dest_timeline_bytes
        assert sha256_file(backup_path) == t_details["backup_sha256"] == sha256_bytes(dest_timeline_bytes)
        assert by_rel["profile.md"]["legacy_sidecar_sha256"] == sha256_bytes(legacy_profile_bytes)
        assert by_rel["profile_meta.json"]["legacy_sidecar_sha256"] == sha256_bytes(legacy_meta_bytes)

        # Verify passes after first apply.
        ver1 = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver1["ok"] is True
        assert ver1["sanitized_verified"] == 1

        # Second apply is strictly idempotent: no files or manifest rewritten.
        snap_after_first = _snapshot_tree(root)
        second = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
            drop_conflicting_sources=True, merge_existing_destination=True,
        )
        assert second["status"] == "complete"
        assert second["totals"]["identical"] == 4
        assert second["totals"]["merged"] == 0
        assert second["totals"]["preserved_dest"] == 0
        assert second["totals"]["copied"] == 0
        assert second["totals"]["conflict"] == 0
        assert second["manifest_written"] is False
        assert _snapshot_tree(root) == snap_after_first

        # Verify still passes via CLI after idempotent run.
        rc_verify = migrate_cli([
            "--root-dir", str(root), "--db-path", str(db_path),
            "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
            "--verify",
        ])
        assert rc_verify == 0

        # Resume without --merge-existing-destination fails closed.
        with pytest.raises(ValueError, match="^legacy_diary_merge_flag_required_on_resume$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
            )
    finally:
        db.conn.close()


def test_merge_preserves_distinct_events_with_same_event_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        (root / "timeline.json").write_text(
            json.dumps([
                {"event_id": "dup-id", "date": "2026-12-25", "title": "Legacy", "source": "conversation#1"},
            ]) + "\n",
            encoding="utf-8",
        )
        (dest_dir / "timeline.json").write_text(
            json.dumps([
                {"event_id": "dup-id", "date": "2026-12-25", "title": "Dest", "source": "conversation#2"},
            ]) + "\n",
            encoding="utf-8",
        )
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
            drop_conflicting_sources=True, merge_existing_destination=True,
        )
        merged = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        assert [(ev["event_id"], ev["title"]) for ev in merged] == [
            ("dup-id", "Legacy"),
            ("dup-id", "Dest"),
        ]
    finally:
        db.conn.close()


def test_merge_cas_aborts_on_concurrent_timeline_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        timeline_dest = dest_dir / "timeline.json"
        concurrent_payload = json.dumps([
            {"date": "2026-12-26", "kind": "conversation", "title": "Escrita concorrente", "source": "conversation#2"}
        ]) + "\n"
        original_replace = merge_mod.os.replace
        triggered = {"done": False}

        def _racy_replace(src, dst):
            return original_replace(src, dst)

        orig_check = merge_mod._check_cas_hash

        def _racy_check(destination: Path, expected_sha: str) -> None:
            if not triggered["done"]:
                triggered["done"] = True
                destination.write_text(concurrent_payload, encoding="utf-8")
            orig_check(destination, expected_sha)

        monkeypatch.setattr(merge_mod, "_check_cas_hash", _racy_check)
        monkeypatch.setattr(merge_mod.os, "replace", _racy_replace)

        with pytest.raises(ValueError) as exc_info:
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True,
                drop_conflicting_sources=True, merge_existing_destination=True,
            )
        msg = str(exc_info.value)
        assert msg == "legacy_diary_merge_cas_mismatch:timeline.json"
        assert "rel-owner" not in msg
        assert timeline_dest.read_text(encoding="utf-8") == concurrent_payload
        assert list(dest_dir.glob("timeline.pre_migration.*.json")) == []
        assert list(dest_dir.glob(".legacy_merge.*.tmp")) == []
    finally:
        db.conn.close()


def test_merge_still_blocks_other_conflicting_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, db_path, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        (dest_dir / "sessions" / "2026-12-20.md").write_text("# Conflito diferente\n", encoding="utf-8")
        rc = migrate_cli([
            "--root-dir", str(root), "--db-path", str(db_path),
            "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
            "--apply", "--confirm-legacy-owner",
            "--drop-conflicting-sources", "--merge-existing-destination",
        ])
        assert rc == 1
        manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert manifest["status"] == "conflict"
        by_rel = {f["rel_path"]: f for f in manifest["files"]}
        assert by_rel["sessions/2026-12-20.md"]["status"] == "conflict"
    finally:
        db.conn.close()


def test_merge_sidecar_conflict_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, _, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        (dest_dir / "profile.legacy.md").write_text("# Outro legado\n", encoding="utf-8")
        report = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
            drop_conflicting_sources=True, merge_existing_destination=True,
        )
        assert report["status"] == "conflict"
        assert report["totals"]["conflict"] == 1
        assert (dest_dir / "profile.legacy.md").read_text(encoding="utf-8") == "# Outro legado\n"
    finally:
        db.conn.close()


def test_verify_detects_tampered_merged_timeline_backup_and_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
            drop_conflicting_sources=True, merge_existing_destination=True,
        )
        manifest_file = root / MANIFEST_FILENAME
        manifest_raw = manifest_file.read_bytes()
        manifest = json.loads(manifest_raw.decode("utf-8"))
        by_rel = {f["rel_path"]: f for f in manifest["files"]}
        backup_path = dest_dir / by_rel["timeline.json"]["merge_details"]["backup_rel_path"]
        timeline_path = dest_dir / "timeline.json"
        sidecar_path = dest_dir / "profile.legacy.md"
        saved_timeline = timeline_path.read_bytes()
        saved_backup = backup_path.read_bytes()
        saved_sidecar = sidecar_path.read_bytes()

        # Tampered timeline.json (dropped event).
        events = json.loads(saved_timeline.decode("utf-8"))
        timeline_path.write_text(json.dumps(events[:-1]) + "\n", encoding="utf-8")
        ver_tl = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
        assert ver_tl["ok"] is False
        assert "timeline.json" in ver_tl["mismatches"]
        timeline_path.write_bytes(saved_timeline)

        # Missing backup.
        backup_path.unlink()
        ver_bk = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
        assert ver_bk["ok"] is False
        assert "timeline.json" in ver_bk["mismatches"]
        backup_path.write_bytes(saved_backup)

        # Tampered sidecar.
        sidecar_path.write_text("tampered\n", encoding="utf-8")
        ver_sc = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
        assert ver_sc["ok"] is False
        assert "profile.md" in ver_sc["mismatches"]
        sidecar_path.write_bytes(saved_sidecar)

        # Manifest without merge flag.
        bad_manifest = json.loads(manifest_raw.decode("utf-8"))
        bad_manifest.pop("merge_existing_destination")
        manifest_file.write_text(json.dumps(bad_manifest) + "\n", encoding="utf-8")
        ver_mf = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
        assert ver_mf["ok"] is False
        assert "manifest_merge_without_flag:timeline.json" in ver_mf["manifest_errors"]
        manifest_file.write_bytes(manifest_raw)

        # Invalid count mismatch in merge_details.
        bad_counts = json.loads(manifest_raw.decode("utf-8"))
        for f in bad_counts["files"]:
            if f["rel_path"] == "timeline.json":
                f["merge_details"]["duplicate_count"] = 999
        manifest_file.write_text(json.dumps(bad_counts) + "\n", encoding="utf-8")
        ver_cnt = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
        assert ver_cnt["ok"] is False
        assert "manifest_merge_count_mismatch:timeline.json" in ver_cnt["manifest_errors"]
    finally:
        db.conn.close()


def test_invalid_destination_timeline_fails_closed_without_relation_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir, _ = _setup_env(tmp_path, monkeypatch)
    try:
        (dest_dir / "timeline.json").write_text('{"not":"a list"}\n', encoding="utf-8")
        with pytest.raises(ValueError) as exc_info:
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True,
                drop_conflicting_sources=True, merge_existing_destination=True,
            )
        msg = str(exc_info.value)
        assert msg == "legacy_diary_merge_invalid_timeline:destination:not_a_list"
        assert "rel-owner" not in msg
    finally:
        db.conn.close()
