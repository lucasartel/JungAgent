"""Hardening tests for --merge-existing-destination (PR #213 review fixes).

Covers:
1. Cross-writer synchronization (timeline_lock) in both directions between
   AgentDiary.update_timeline and legacy diary merge.
2. Next-cycle preservation in AgentDiary.update_timeline: distinct events with
   duplicate event_id, events without event_id, and timelines exceeding 500 events.
3. Crash recovery between every merge step (before/after pending journal,
   after os.replace before final manifest, missing/corrupt/ambiguous backup,
   state drift, and _fsync_dir failure after os.replace).
4. Sanitized logging on both backup and temp cleanup failure paths.
"""
from __future__ import annotations

import errno
import json
import logging
import sqlite3
import sys
import threading
import time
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

import agent_diary as diary_mod
import instance_config
import scripts.legacy_diary_merge as merge_mod
import scripts.migrate_legacy_agent_diary as mod
from agent_diary import AgentDiaryWriter, resolve_agent_diary_dir
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_fs import MANIFEST_FILENAME, sha256_bytes, sha256_file
from scripts.migrate_legacy_agent_diary import (
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _HardeningDB(RelationsDatabaseMixin):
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
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")
    db_path = tmp_path / "hardening.sqlite"
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT
        );
        INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', NULL);
        INSERT INTO conversations VALUES (2, 'admin-main', 'jung_v1', 'rel-owner');
        """
    )
    conn.commit()
    db = _HardeningDB(conn)
    db.conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """
    )
    db.conn.commit()

    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True)
    legacy_events = [
        {"event_id": "legacy-1", "date": "2026-12-20", "timestamp": "2026-12-20 10:00:00", "kind": "conversation", "title": "Legado", "summary": "L1", "source": "conversation#1"},
    ]
    (root / "profile.md").write_text("# Legacy profile\n", encoding="utf-8")
    (root / "profile_meta.json").write_text('{"cycle_id":"2026-12-20","mode":"legacy"}\n', encoding="utf-8")
    (root / "timeline.json").write_text(json.dumps(legacy_events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (root / "sessions" / "2026-12-20.md").write_text("# Legado 2026-12-20\nconversation#1\n", encoding="utf-8")

    dest_dir = resolve_agent_diary_dir(root, agent_instance="jung_v1", relation_id="rel-owner")
    (dest_dir / "sessions").mkdir(parents=True)
    dest_events = [
        {"event_id": "dest-1", "date": "2026-12-25", "timestamp": "2026-12-25 10:00:00", "kind": "conversation", "title": "Destino", "summary": "D1", "source": "conversation#2"},
    ]
    (dest_dir / "profile.md").write_text("# Dest profile\n", encoding="utf-8")
    (dest_dir / "profile_meta.json").write_text('{"cycle_id":"2026-12-25","mode":"llm"}\n', encoding="utf-8")
    (dest_dir / "timeline.json").write_text(json.dumps(dest_events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return db, db_path, root, dest_dir


def _runtime_snapshot(cycle_id: str, dream_id: int, theme: str) -> dict:
    return {
        "cycle_id": cycle_id,
        "dreams": [
            {
                "id": dream_id,
                "created_at": f"{cycle_id} 12:00:00",
                "symbolic_theme": theme,
                "extracted_insight": f"Insight {dream_id}",
            }
        ],
    }


def _make_diary(db, root: Path) -> AgentDiaryWriter:
    return AgentDiaryWriter(
        db,
        base_dir=root,
        user_id="admin-main",
        agent_instance="jung_v1",
        relation_id="rel-owner",
    )


def test_concurrent_update_timeline_first_blocks_migration_and_preserves_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        diary = _make_diary(db, root)
        writer_in_lock = threading.Event()
        errors: list[BaseException] = []
        timings: dict[str, float] = {}
        orig_atomic = diary_mod._write_timeline_atomic

        def _paused_writer_atomic(timeline_path: Path, payload: bytes) -> None:
            writer_in_lock.set()
            time.sleep(0.2)
            timings["writer_done"] = time.monotonic()
            orig_atomic(timeline_path, payload)

        monkeypatch.setattr(diary_mod, "_write_timeline_atomic", _paused_writer_atomic)

        def _run_writer() -> None:
            try:
                diary.update_timeline(_runtime_snapshot("2026-12-26", 101, "Runtime Primeiro"))
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def _run_migration() -> None:
            try:
                assert writer_in_lock.wait(timeout=5)
                timings["migration_started"] = time.monotonic()
                migrate_legacy_agent_diary(
                    db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                    apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
                )
                timings["migration_done"] = time.monotonic()
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        t_writer = threading.Thread(target=_run_writer)
        t_mig = threading.Thread(target=_run_migration)
        t_writer.start()
        t_mig.start()
        t_writer.join(timeout=10)
        t_mig.join(timeout=10)
        assert not errors, f"unexpected thread errors: {errors}"
        assert timings["migration_done"] >= timings["writer_done"]

        merged = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        titles = [ev["title"] for ev in merged]
        assert "Legado" in titles
        assert "Destino" in titles
        assert "Runtime Primeiro" in titles

        manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        t_entry = {f["rel_path"]: f for f in manifest["files"]}["timeline.json"]
        backup_events = json.loads((dest_dir / t_entry["merge_details"]["backup_rel_path"]).read_text(encoding="utf-8"))
        assert "Runtime Primeiro" in [ev["title"] for ev in backup_events]

        assert verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )["ok"] is True
    finally:
        db.conn.close()


def test_concurrent_migration_first_blocks_update_timeline_and_preserves_all_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        orig_dest_bytes = (dest_dir / "timeline.json").read_bytes()
        diary = _make_diary(db, root)
        mig_in_lock = threading.Event()
        errors: list[BaseException] = []
        timings: dict[str, float] = {}
        orig_write_atomic = merge_mod.atomic_write_timeline_with_cas

        def _paused_merge_write(*args, **kwargs):
            orig_hook = kwargs.get("before_replace")

            def _wrapped_hook():
                if orig_hook:
                    orig_hook()
                mig_in_lock.set()
                time.sleep(0.2)
                timings["migration_replacing"] = time.monotonic()

            kwargs["before_replace"] = _wrapped_hook
            return orig_write_atomic(*args, **kwargs)

        monkeypatch.setattr(mod, "atomic_write_timeline_with_cas", _paused_merge_write)

        def _run_migration() -> None:
            try:
                migrate_legacy_agent_diary(
                    db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                    apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
                )
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def _run_writer() -> None:
            try:
                assert mig_in_lock.wait(timeout=5)
                diary.update_timeline(_runtime_snapshot("2026-12-26", 202, "Runtime Segundo"))
                timings["writer_done"] = time.monotonic()
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        t_mig = threading.Thread(target=_run_migration)
        t_writer = threading.Thread(target=_run_writer)
        t_mig.start()
        t_writer.start()
        t_mig.join(timeout=10)
        t_writer.join(timeout=10)
        assert not errors, f"unexpected thread errors: {errors}"
        assert timings["writer_done"] >= timings["migration_replacing"]

        final_events = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        titles = [ev["title"] for ev in final_events]
        assert "Legado" in titles
        assert "Destino" in titles
        assert "Runtime Segundo" in titles

        manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        t_entry = {f["rel_path"]: f for f in manifest["files"]}["timeline.json"]
        assert (dest_dir / t_entry["merge_details"]["backup_rel_path"]).read_bytes() == orig_dest_bytes
    finally:
        db.conn.close()


def test_next_cycle_preserves_duplicate_ids_missing_ids_and_over_500_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        # Three distinct events sharing the same event_id (2 legacy + 1 dest),
        # plus two distinct events without usable event_id, plus bulk history
        # starting at 498 and crossing 500 on the next cycle.
        legacy_events = [
            {"event_id": "dup-shared", "date": "2026-12-10", "title": "Dup 1", "source": "conversation#1"},
            {"event_id": "dup-shared", "date": "2026-12-10", "title": "Dup 2", "source": "conversation#1"},
            {"date": "2026-12-11", "title": "Sem event_id", "source": "conversation#1"},
            {"event_id": "", "date": "2026-12-12", "title": "Event id vazio", "source": "conversation#1"},
        ]
        legacy_events.extend(
            {"event_id": f"hist-{i}", "date": f"2025-01-{(i % 28) + 1:02d}", "title": f"Hist {i}", "source": "conversation#1"}
            for i in range(493)
        )
        dest_events = [
            {"event_id": "dup-shared", "date": "2026-12-10", "title": "Dup 3", "source": "conversation#2"},
        ]
        (root / "timeline.json").write_text(json.dumps(legacy_events, ensure_ascii=False) + "\n", encoding="utf-8")
        (dest_dir / "timeline.json").write_text(json.dumps(dest_events, ensure_ascii=False) + "\n", encoding="utf-8")

        report = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        assert report["status"] == "complete"
        after_merge = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        assert len(after_merge) == 498

        diary = _make_diary(db, root)
        # First cycle crosses 500 (498 + 3 new = 501), including one event
        # whose event_id collides with an existing event.
        snap = {
            "cycle_id": "2026-12-26",
            "dreams": [
                {"id": 1, "created_at": "2026-12-26 01:00:00", "symbolic_theme": "Novo 1", "extracted_insight": "A"},
                {"id": 2, "created_at": "2026-12-26 02:00:00", "symbolic_theme": "Novo 2", "extracted_insight": "B"},
                {"id": 3, "created_at": "2026-12-26 03:00:00", "symbolic_theme": "Novo 3", "extracted_insight": "C"},
            ],
        }
        added1 = diary.update_timeline(snap)
        assert len(added1) == 3
        after_cycle1 = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        assert len(after_cycle1) == 501

        # Re-running the exact same snapshot adds nothing; changing a field on
        # the same event_id adds the distinct version without collapsing prior ones.
        added_dup = diary.update_timeline(snap)
        assert added_dup == []
        snap_colliding = {
            "cycle_id": "2026-12-26",
            "dreams": [
                {"id": 1, "created_at": "2026-12-26 01:00:00", "symbolic_theme": "Novo 1 revisado", "extracted_insight": "A2"},
            ],
        }
        added_col = diary.update_timeline(snap_colliding)
        assert len(added_col) == 1

        # Running again starting well above TIMELINE_LIMIT (502 events) keeps all.
        after_cycle2 = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        assert len(after_cycle2) == 502
        assert sorted(ev["title"] for ev in after_cycle2 if ev.get("event_id") == "dup-shared") == [
            "Dup 1",
            "Dup 2",
            "Dup 3",
        ]
        titles = {ev["title"] for ev in after_cycle2}
        assert "Sem event_id" in titles
        assert "Event id vazio" in titles
        assert "Hist 0" in titles
        assert "Hist 492" in titles
        assert "Novo 1" in titles
        assert "Novo 1 revisado" in titles
    finally:
        db.conn.close()


def test_resume_after_replace_before_final_manifest_keeps_original_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        orig_dest_bytes = (dest_dir / "timeline.json").read_bytes()
        orig_dest_sha = sha256_bytes(orig_dest_bytes)
        real_write_json = mod.write_json_atomic
        calls = {"n": 0}

        def _crash_final_manifest(path: Path, payload: dict) -> None:
            calls["n"] += 1
            # Call 1 writes pending_timeline_merge before os.replace; call 2 is final manifest.
            if calls["n"] == 2:
                raise RuntimeError("crash_after_replace_before_final_manifest")
            return real_write_json(path, payload)

        monkeypatch.setattr(mod, "write_json_atomic", _crash_final_manifest)
        with pytest.raises(RuntimeError, match="crash_after_replace_before_final_manifest"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )

        mid_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert mid_manifest["status"] == "in_progress"
        assert mid_manifest["pending_timeline_merge"]["dest_before_sha256"] == orig_dest_sha
        assert verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )["ok"] is False

        # Resume cleanly without creating a fake backup of the already-merged file.
        monkeypatch.setattr(mod, "write_json_atomic", real_write_json)
        resumed = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        assert resumed["status"] == "complete"
        backups = list(dest_dir.glob("timeline.pre_migration.*.json"))
        assert len(backups) == 1
        assert backups[0].read_bytes() == orig_dest_bytes

        final_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        assert "pending_timeline_merge" not in final_manifest
        t_entry = {f["rel_path"]: f for f in final_manifest["files"]}["timeline.json"]
        assert t_entry["merge_details"]["dest_before_sha256"] == orig_dest_sha
        assert t_entry["merge_details"]["backup_rel_path"] == backups[0].name
        assert verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )["ok"] is True
    finally:
        db.conn.close()


def test_resume_after_crash_before_journal_and_before_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        orig_dest_bytes = (dest_dir / "timeline.json").read_bytes()
        orig_dest_sha = sha256_bytes(orig_dest_bytes)
        real_write_json = mod.write_json_atomic

        # Case 1: crash while persisting pending_timeline_merge (before os.replace).
        def _crash_pending(path: Path, payload: dict) -> None:
            raise RuntimeError("crash_writing_pending")

        monkeypatch.setattr(mod, "write_json_atomic", _crash_pending)
        with pytest.raises(RuntimeError, match="crash_writing_pending"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        assert (dest_dir / "timeline.json").read_bytes() == orig_dest_bytes
        assert list(dest_dir.glob("timeline.pre_migration.*.json")) == []

        # Case 2: pending_timeline_merge persisted, then crash right before os.replace.
        monkeypatch.setattr(mod, "write_json_atomic", real_write_json)
        real_replace = merge_mod.os.replace

        def _crash_replace(src, dst):
            if Path(dst) == dest_dir / "timeline.json":
                raise RuntimeError("crash_before_replace")
            return real_replace(src, dst)

        monkeypatch.setattr(merge_mod.os, "replace", _crash_replace)
        with pytest.raises(RuntimeError, match="crash_before_replace"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        # Note: backup was cleaned up because os.replace never ran; pending_timeline_merge
        # remains, so resume must block fail-closed instead of inventing a backup.
        monkeypatch.setattr(merge_mod.os, "replace", real_replace)
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )

        # Restoring the exact original backup allows resume to complete the replace.
        mid_manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        backup_path = dest_dir / mid_manifest["pending_timeline_merge"]["backup_rel_path"]
        backup_path.write_bytes(orig_dest_bytes)
        resumed = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        assert resumed["status"] == "complete"
        assert sha256_file(backup_path) == orig_dest_sha
        assert verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )["ok"] is True
    finally:
        db.conn.close()


def test_resume_blocks_when_backup_missing_corrupt_or_drifted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        orig_dest_bytes = (dest_dir / "timeline.json").read_bytes()
        real_write_json = mod.write_json_atomic
        calls = {"n": 0}

        def _crash_after_replace(path: Path, payload: dict) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("crash_after_replace")
            return real_write_json(path, payload)

        monkeypatch.setattr(mod, "write_json_atomic", _crash_after_replace)
        with pytest.raises(RuntimeError, match="crash_after_replace"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        monkeypatch.setattr(mod, "write_json_atomic", real_write_json)
        mid = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        backup_path = dest_dir / mid["pending_timeline_merge"]["backup_rel_path"]
        merged_bytes = (dest_dir / "timeline.json").read_bytes()

        # Missing backup blocks.
        backup_path.unlink()
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )

        # Corrupt backup blocks.
        backup_path.write_text("corrupt", encoding="utf-8")
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        backup_path.write_bytes(orig_dest_bytes)

        # External timeline drift blocks.
        (dest_dir / "timeline.json").write_text('[{"event_id":"drift"}]\n', encoding="utf-8")
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_state_mismatch:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )

        # Legacy manifest without pending_timeline_merge recovers the unique valid backup.
        (dest_dir / "timeline.json").write_bytes(merged_bytes)
        mid_no_pending = dict(mid)
        mid_no_pending.pop("pending_timeline_merge")
        real_write_json(root / MANIFEST_FILENAME, mid_no_pending)
        recovered = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        assert recovered["status"] == "complete"
        assert len(list(dest_dir.glob("timeline.pre_migration.*.json"))) == 1
        assert verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )["ok"] is True
    finally:
        db.conn.close()


def test_fsync_failure_after_replace_preserves_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        orig_dest_bytes = (dest_dir / "timeline.json").read_bytes()
        orig_fsync_dir = merge_mod._fsync_dir

        def _fail_fsync_once(path: Path) -> None:
            if path == dest_dir:
                raise OSError(errno.EIO, "simulated fsync failure")
            return orig_fsync_dir(path)

        monkeypatch.setattr(merge_mod, "_fsync_dir", _fail_fsync_once)
        with pytest.raises(OSError, match="simulated fsync failure"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        backups = list(dest_dir.glob("timeline.pre_migration.*.json"))
        assert len(backups) == 1
        assert backups[0].read_bytes() == orig_dest_bytes

        # Resume completes cleanly using pending_timeline_merge and the preserved backup.
        monkeypatch.setattr(merge_mod, "_fsync_dir", orig_fsync_dir)
        resumed = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        assert resumed["status"] == "complete"
        assert verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )["ok"] is True
    finally:
        db.conn.close()


def test_cleanup_failure_logs_are_sanitized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        destination = dest_dir / "timeline.json"
        orig_bytes = destination.read_bytes()
        orig_sha = sha256_bytes(orig_bytes)
        backup_path = dest_dir / merge_mod.timeline_backup_rel_path(orig_sha)
        orig_check = merge_mod._check_cas_hash
        calls = {"n": 0}

        def _fail_second_cas(dest: Path, expected_sha: str) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise ValueError("legacy_diary_merge_cas_mismatch:timeline.json")
            orig_check(dest, expected_sha)

        real_unlink = Path.unlink

        def _fail_unlink(self: Path, missing_ok: bool = False) -> None:
            if self == backup_path:
                raise OSError(errno.EACCES, f"denied {self}")
            if self.name.startswith(".legacy_merge."):
                raise OSError(errno.EPERM, f"denied {self}")
            return real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(merge_mod, "_check_cas_hash", _fail_second_cas)
        monkeypatch.setattr(Path, "unlink", _fail_unlink)

        with caplog.at_level(logging.WARNING, logger="scripts.legacy_diary_merge"):
            with pytest.raises(ValueError, match=r"^legacy_diary_merge_cas_mismatch:timeline\.json$"):
                merge_mod.atomic_write_timeline_with_cas(
                    destination,
                    b'[{"event_id":"merged"}]\n',
                    expected_dest_sha256=orig_sha,
                    backup_path=backup_path,
                    backup_bytes=orig_bytes,
                    root=root,
                    dest_dir=dest_dir,
                )

        messages = [rec.getMessage() for rec in caplog.records]
        assert f"legacy_diary_backup_cleanup_failed error_type=PermissionError errno={errno.EACCES}" in messages
        assert f"legacy_diary_temp_cleanup_failed error_type=PermissionError errno={errno.EPERM}" in messages
        joined = "\n".join(messages)
        assert "rel-owner" not in joined
        assert str(backup_path) not in joined
        assert ".legacy_merge." not in joined
        assert "denied" not in joined
    finally:
        db.conn.close()


def test_validate_manifest_rejects_invalid_pending_timeline_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, _ = _setup_env(tmp_path, monkeypatch)
    try:
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        mpath = root / MANIFEST_FILENAME
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        t_details = {f["rel_path"]: f for f in manifest["files"]}["timeline.json"]["merge_details"]
        manifest["pending_timeline_merge"] = t_details
        mpath.write_text(json.dumps(manifest) + "\n", encoding="utf-8")

        ver = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver["ok"] is False
        assert "manifest_pending_merge_on_complete:timeline.json" in ver["manifest_errors"]

        manifest.pop("merge_existing_destination")
        manifest["status"] = "in_progress"
        mpath.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        ver2 = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver2["ok"] is False
        assert "manifest_merge_without_flag:timeline.json" in ver2["manifest_errors"]
    finally:
        db.conn.close()


def test_concurrent_common_migration_first_blocks_update_timeline_and_preserves_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        # Common migration without merge flag creating a fresh destination diary.
        for name in ("profile.md", "profile_meta.json", "timeline.json"):
            (dest_dir / name).unlink()
        diary = _make_diary(db, root)
        mig_in_lock = threading.Event()
        errors: list[BaseException] = []
        timings: dict[str, float] = {}
        orig_write_bytes = mod._write_bytes_no_overwrite

        def _paused_write_bytes(data: bytes, destination: Path) -> bool:
            created = orig_write_bytes(data, destination)
            if destination == dest_dir / "timeline.json":
                mig_in_lock.set()
                time.sleep(0.2)
                timings["migration_releasing_lock"] = time.monotonic()
            return created

        monkeypatch.setattr(mod, "_write_bytes_no_overwrite", _paused_write_bytes)

        def _run_migration() -> None:
            try:
                report = migrate_legacy_agent_diary(
                    db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                    apply=True, confirm_legacy_owner=True, merge_existing_destination=False,
                )
                assert report["status"] == "complete"
                assert report["totals"]["conflict"] == 0
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def _run_writer() -> None:
            try:
                assert mig_in_lock.wait(timeout=5)
                diary.update_timeline(_runtime_snapshot("2026-12-26", 303, "Runtime Apos Comum"))
                timings["writer_done"] = time.monotonic()
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        t_mig = threading.Thread(target=_run_migration)
        t_writer = threading.Thread(target=_run_writer)
        t_mig.start()
        t_writer.start()
        t_mig.join(timeout=10)
        t_writer.join(timeout=10)
        assert not errors, f"unexpected thread errors: {errors}"
        assert timings["writer_done"] >= timings["migration_releasing_lock"]

        final_events = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        titles = [ev["title"] for ev in final_events]
        assert "Legado" in titles
        assert "Runtime Apos Comum" in titles
    finally:
        db.conn.close()


def test_concurrent_update_timeline_first_blocks_common_migration_without_overwriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        # Common migration without merge flag racing against a writer creating timeline.json.
        for name in ("profile.md", "profile_meta.json", "timeline.json"):
            (dest_dir / name).unlink()
        diary = _make_diary(db, root)
        writer_in_lock = threading.Event()
        errors: list[BaseException] = []
        timings: dict[str, float] = {}
        report_holder: dict[str, dict] = {}
        orig_atomic = diary_mod._write_timeline_atomic

        def _paused_writer_atomic(timeline_path: Path, payload: bytes) -> None:
            writer_in_lock.set()
            time.sleep(0.2)
            timings["writer_done"] = time.monotonic()
            orig_atomic(timeline_path, payload)

        monkeypatch.setattr(diary_mod, "_write_timeline_atomic", _paused_writer_atomic)

        def _run_writer() -> None:
            try:
                diary.update_timeline(_runtime_snapshot("2026-12-26", 404, "Runtime Antes Comum"))
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        def _run_migration() -> None:
            try:
                assert writer_in_lock.wait(timeout=5)
                report_holder["report"] = migrate_legacy_agent_diary(
                    db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                    apply=True, confirm_legacy_owner=True, merge_existing_destination=False,
                )
                timings["migration_done"] = time.monotonic()
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        t_writer = threading.Thread(target=_run_writer)
        t_mig = threading.Thread(target=_run_migration)
        t_writer.start()
        t_mig.start()
        t_writer.join(timeout=10)
        t_mig.join(timeout=10)
        assert not errors, f"unexpected thread errors: {errors}"
        assert timings["migration_done"] >= timings["writer_done"]

        report = report_holder["report"]
        assert report["status"] == "conflict"
        assert report["totals"]["conflict"] == 1
        final_events = json.loads((dest_dir / "timeline.json").read_text(encoding="utf-8"))
        titles = [ev["title"] for ev in final_events]
        assert "Runtime Antes Comum" in titles
        assert "Legado" not in titles
    finally:
        db.conn.close()


def test_resume_legacy_manifest_without_pending_and_missing_backup_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        real_write_json = mod.write_json_atomic
        calls = {"n": 0}

        def _crash_after_replace(path: Path, payload: dict) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("crash_after_replace")
            return real_write_json(path, payload)

        monkeypatch.setattr(mod, "write_json_atomic", _crash_after_replace)
        with pytest.raises(RuntimeError, match="crash_after_replace"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        monkeypatch.setattr(mod, "write_json_atomic", real_write_json)

        # Simulate old in_progress manifest without pending_timeline_merge and missing backup.
        mpath = root / MANIFEST_FILENAME
        mid = json.loads(mpath.read_text(encoding="utf-8"))
        mid.pop("pending_timeline_merge", None)
        real_write_json(mpath, mid)
        for backup in dest_dir.glob("timeline.pre_migration.*.json"):
            backup.unlink()

        # Dry-run must block without fabricating a backup.
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=False, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        assert list(dest_dir.glob("timeline.pre_migration.*.json")) == []

        # Resume apply must block without fabricating a backup or completing manifest.
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        assert list(dest_dir.glob("timeline.pre_migration.*.json")) == []
        assert json.loads(mpath.read_text(encoding="utf-8"))["status"] == "in_progress"

        # Verify must fail while backup is missing and manifest is still in_progress.
        ver = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver["ok"] is False
        assert ver["manifest_status"] == "in_progress"
    finally:
        db.conn.close()


def test_apply_and_verify_block_when_completed_merge_backup_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _, root, dest_dir = _setup_env(tmp_path, monkeypatch)
    try:
        report = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
        )
        assert report["status"] == "complete"
        for backup in dest_dir.glob("timeline.pre_migration.*.json"):
            backup.unlink()

        # Verify fails when backup is missing.
        ver = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver["ok"] is False
        assert "timeline.json" in ver["mismatches"]

        # Re-apply with intact merge_details blocks without fabricating backup.
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        assert list(dest_dir.glob("timeline.pre_migration.*.json")) == []

        # Re-apply with missing merge_details on a timeline_union entry also blocks without fabricating backup.
        mpath = root / MANIFEST_FILENAME
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        for entry in manifest["files"]:
            if entry["rel_path"] == "timeline.json":
                entry.pop("merge_details", None)
        mpath.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match=r"^legacy_diary_merge_resume_backup_unavailable:timeline\.json$"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, merge_existing_destination=True,
            )
        assert list(dest_dir.glob("timeline.pre_migration.*.json")) == []

        ver_after = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver_after["ok"] is False
        assert "timeline.json" in ver_after["mismatches"]
    finally:
        db.conn.close()
