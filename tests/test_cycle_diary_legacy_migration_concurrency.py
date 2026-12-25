"""Concurrency and crash-recovery tests for legacy jung_v1 diary migration (PR #209)."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import instance_config
from scripts.migrate_legacy_agent_diary import (
    LOCK_FILENAME,
    MANIFEST_FILENAME,
    _copy_file_no_overwrite,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


def _setup_shared_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            org_id TEXT,
            participant_user_id TEXT NOT NULL,
            participant_kind TEXT NOT NULL DEFAULT 'human',
            relation_type TEXT NOT NULL DEFAULT 'operator',
            role TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            consent_status TEXT NOT NULL DEFAULT 'granted',
            consented_at DATETIME,
            revoked_at DATETIME,
            scope_json TEXT NOT NULL DEFAULT '{}',
            cadence_baseline_hours REAL,
            last_interaction_at DATETIME,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            UNIQUE(agent_instance, participant_user_id)
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT, agent_instance TEXT, relation_id TEXT,
            timestamp TEXT, user_input TEXT, ai_response TEXT,
            platform TEXT
        );
        INSERT INTO agent_relations
            (relation_id, agent_instance, participant_user_id, created_at, updated_at)
        VALUES
            ('rel-a', 'jung_v1', 'user-a', '2026-12-01', '2026-12-01'),
            ('rel-b', 'jung_v1', 'user-b', '2026-12-01', '2026-12-01');
        """
    )
    conn.commit()
    conn.close()


def _seed_legacy(root: Path) -> None:
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "profile.md").write_text("## Quem eu era\nLEGACY-CONCURRENT-PROFILE\n", encoding="utf-8")
    (root / "profile_meta.json").write_text('{"cycle_id":"2026-12-20"}\n', encoding="utf-8")
    (root / "timeline.json").write_text('[{"event_id":"e1"}]\n', encoding="utf-8")
    (root / "sessions" / "2026-12-20.md").write_text("# Diario 2026-12-20\nLEGACY-SESSION\n", encoding="utf-8")


def test_concurrent_migrations_across_processes_allow_exactly_one_claim(tmp_path: Path):
    """Two subprocesses migrating the same legacy root simultaneously for distinct
    Relations must allow exactly one winner; the loser copies zero files."""
    repo_root = str(Path(__file__).resolve().parents[1])
    db_path = tmp_path / "concurrent.sqlite"
    root = tmp_path / "agent"
    _setup_shared_db(db_path)
    _seed_legacy(root)

    env = os.environ.copy()
    env["AGENT_INSTANCE"] = "jung_v1"
    env["INSTANCE_ID"] = "jung_v1"
    env["ADMIN_USER_ID"] = "user-a"

    def _spawn(rel_id: str, user_id: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [
                sys.executable,
                "scripts/migrate_legacy_agent_diary.py",
                "--root-dir", str(root),
                "--db-path", str(db_path),
                "--instance", "jung_v1",
                "--relation-id", rel_id,
                "--user-id", user_id,
                "--apply",
                "--confirm-legacy-owner",
            ],
            cwd=repo_root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    proc_a = _spawn("rel-a", "user-a")
    proc_b = _spawn("rel-b", "user-b")
    out_a, err_a = proc_a.communicate(timeout=20)
    out_b, err_b = proc_b.communicate(timeout=20)

    results = sorted([(proc_a.returncode, "rel-a", out_a, err_a), (proc_b.returncode, "rel-b", out_b, err_b)])
    winner_rc, winner_rel, winner_out, _ = results[0]
    loser_rc, loser_rel, _, loser_err = results[1]

    assert winner_rc == 0, f"expected one winner, got {results}"
    assert loser_rc != 0, f"expected one loser, got {results}"
    assert "legacy_diary_already_claimed_by_other_relation" in loser_err

    manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    assert manifest["relation_id"] == winner_rel
    assert json.loads(winner_out)["totals"]["copied"] == 4

    winner_dir = root / "instances" / "jung_v1" / "relations" / winner_rel
    loser_dir = root / "instances" / "jung_v1" / "relations" / loser_rel
    assert (winner_dir / "profile.md").is_file()
    assert not loser_dir.exists()


def test_claim_persists_before_copy_and_recovers_after_interruption(monkeypatch, tmp_path: Path):
    """If copying fails midway, the durable in_progress manifest stays on disk:
    another Relation is blocked, verify reports not ok, and the same owner
    resumes safely to completion without overwriting already-copied files."""
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "recover.sqlite"
    root = tmp_path / "agent"
    _setup_shared_db(db_path)
    _seed_legacy(root)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    import scripts.migrate_legacy_agent_diary as mod

    real_copy = mod._write_bytes_no_overwrite
    calls = {"n": 0}

    def _fail_second_copy(data: bytes, destination: Path) -> bool:
        calls["n"] += 1
        # Verify durable claim already exists on disk BEFORE the very first copy.
        if calls["n"] == 1:
            claimed = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
            assert claimed["status"] == "in_progress"
            assert claimed["relation_id"] == "rel-a"
        if calls["n"] == 2:
            raise RuntimeError("simulated_crash_mid_copy")
        return real_copy(data, destination)

    monkeypatch.setattr(mod, "_write_bytes_no_overwrite", _fail_second_copy)
    with pytest.raises(RuntimeError, match="simulated_crash_mid_copy"):
        migrate_legacy_agent_diary(
            conn, root, instance="jung_v1", relation_id="rel-a", user_id="user-a",
            apply=True, confirm_legacy_owner=True,
        )

    manifest_mid = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert manifest_mid["status"] == "in_progress"
    assert manifest_mid["relation_id"] == "rel-a"

    assert verify_legacy_agent_diary(
        conn, root, instance="jung_v1", relation_id="rel-a", user_id="user-a"
    )["ok"] is False

    # Other Relation remains blocked even while the claim is in_progress.
    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        migrate_legacy_agent_diary(
            conn, root, instance="jung_v1", relation_id="rel-b", user_id="user-b",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / "instances" / "jung_v1" / "relations" / "rel-b").exists()

    # Same owner resumes cleanly and finishes.
    monkeypatch.setattr(mod, "_write_bytes_no_overwrite", real_copy)
    resumed = migrate_legacy_agent_diary(
        conn, root, instance="jung_v1", relation_id="rel-a", user_id="user-a",
        apply=True, confirm_legacy_owner=True,
    )
    assert resumed["status"] == "complete"
    assert resumed["totals"]["identical"] == 1
    assert resumed["totals"]["copied"] == 3
    assert verify_legacy_agent_diary(
        conn, root, instance="jung_v1", relation_id="rel-a", user_id="user-a"
    )["ok"] is True
    conn.close()


def test_migration_rejects_symlink_lock_and_symlink_manifest(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "symlink.sqlite"
    root = tmp_path / "agent"
    _setup_shared_db(db_path)
    _seed_legacy(root)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    target = tmp_path / "outside"
    target.write_text("{}", encoding="utf-8")
    (root / LOCK_FILENAME).symlink_to(target)
    with pytest.raises(ValueError, match="legacy_diary_symlink_rejected"):
        migrate_legacy_agent_diary(
            conn, root, instance="jung_v1", relation_id="rel-a", user_id="user-a",
            apply=True, confirm_legacy_owner=True,
        )
    (root / LOCK_FILENAME).unlink()

    (root / MANIFEST_FILENAME).symlink_to(target)
    with pytest.raises(ValueError, match="legacy_diary_symlink_rejected"):
        migrate_legacy_agent_diary(
            conn, root, instance="jung_v1", relation_id="rel-a", user_id="user-a",
            apply=True, confirm_legacy_owner=True,
        )
    conn.close()
