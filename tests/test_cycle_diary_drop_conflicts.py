"""Regression tests for --drop-conflicting-sources in legacy jung_v1 migration."""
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
import scripts.migrate_legacy_agent_diary as mod
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_fs import MANIFEST_FILENAME, sha256_file
from scripts.migrate_legacy_agent_diary import (
    main as migrate_cli,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _DropTestDB(RelationsDatabaseMixin):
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


def _setup_db(tmp_path: Path, name: str = "drop.sqlite") -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / name))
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
        INSERT INTO agent_development VALUES (1, 'admin-main', 'jung_v1', NULL, 2);
        INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', 1);
        """
    )
    conn.commit()
    return conn


def _register_relations(db: _DropTestDB) -> None:
    db.conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """,
        [
            ("rel-owner", "jung_v1", "admin-main"),
            ("rel-other", "jung_v1", "other-user"),
            ("rel-v2", "jung_openbot", "admin-main"),
        ],
    )
    db.conn.commit()


def _seed_contaminated_root(root: Path) -> None:
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    (root / "profile.md").write_text(
        "## Perfil\nMemória legítima do v1 (conversation#1, agent_development#1).\n",
        encoding="utf-8",
    )
    (root / "profile_meta.json").write_text('{"cycle_id":"2026-12-20"}\n', encoding="utf-8")
    (root / "timeline.json").write_text(
        json.dumps(
            [
                {"event_id": "ok-1", "kind": "conversation", "title": "OK", "source": "conversation#1"},
                {"event_id": "bad-1", "kind": "development", "title": "V2-SECRET-1", "source": "agent_development#31"},
                {"event_id": "bad-2", "kind": "development", "title": "V2-SECRET-2", "source": "agent_development#31"},
            ],
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "sessions" / "2026-12-20.md").write_text(
        "# Diário 2026-12-20\n"
        "- Desenvolvimento atual: INTIMO-V2 phase=1 Fonte: agent_development#31.\n"
        "- Conversa válida (conversation#1).\n"
        "- [development] V2-LINE (agent_development#31)\n"
        "### Fontes\n"
        "- conversation#1\n"
        "- agent_development#31\n",
        encoding="utf-8",
    )


def test_drop_conflicting_sources_sanitizes_copy_keeps_originals_and_verifies(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    dest = root / "instances" / "jung_v1" / "relations" / "rel-owner"
    conn = _setup_db(tmp_path)
    db = _DropTestDB(conn)
    _register_relations(db)
    _seed_contaminated_root(root)

    orig_timeline = (root / "timeline.json").read_bytes()
    orig_session = (root / "sessions" / "2026-12-20.md").read_bytes()

    # Default (flag off) still aborts fail-closed.
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:agent_development#31"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()

    # Dry-run with flag reports omissions without writing anything.
    dry = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        drop_conflicting_sources=True,
    )
    assert dry["status"] == "dry_run"
    assert dry["drop_conflicting_sources"] is True
    assert dry["conflicting_sources_omitted"] == ["agent_development#31"]
    assert {item["rel_path"]: item["omitted_count"] for item in dry["omissions"]} == {
        "timeline.json": 2,
        "sessions/2026-12-20.md": 3,
    }
    assert not (root / MANIFEST_FILENAME).exists()
    assert not dest.exists()

    # Apply with flag requires --confirm-legacy-owner.
    with pytest.raises(ValueError, match="legacy_diary_confirmation_required"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, drop_conflicting_sources=True,
        )

    applied = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert applied["status"] == "complete"
    assert applied["totals"]["copied"] == 4

    # Originals are completely untouched.
    assert (root / "timeline.json").read_bytes() == orig_timeline
    assert (root / "sessions" / "2026-12-20.md").read_bytes() == orig_session

    # Copy omits ONLY the conflicting items and keeps all valid ones.
    copied_tl = json.loads((dest / "timeline.json").read_text(encoding="utf-8"))
    assert [item["event_id"] for item in copied_tl] == ["ok-1"]
    copied_session = (dest / "sessions" / "2026-12-20.md").read_text(encoding="utf-8")
    assert "agent_development#31" not in copied_session
    assert "INTIMO-V2" not in copied_session
    assert "conversation#1" in copied_session

    # Manifest records file/count/handle only, with zero intimate text.
    manifest_raw = (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    assert "INTIMO-V2" not in manifest_raw
    assert "V2-SECRET-1" not in manifest_raw
    assert "V2-LINE" not in manifest_raw
    manifest = json.loads(manifest_raw)
    assert manifest["drop_conflicting_sources"] is True
    assert manifest["conflicting_sources_omitted"] == ["agent_development#31"]

    # Untouched files remain byte-identical.
    assert sha256_file(root / "profile.md") == sha256_file(dest / "profile.md")
    assert sha256_file(root / "profile_meta.json") == sha256_file(dest / "profile_meta.json")

    # Verify accepts manifest-explained omissions and rejects tampering.
    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is True
    assert ver["sanitized_verified"] == 2
    assert ver["mismatches"] == []

    # Idempotent rerun reports identical files.
    rerun = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert rerun["totals"]["identical"] == 4
    assert rerun["totals"]["copied"] == 0

    # Other Relation remains strictly blocked.
    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-other", user_id="other-user",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )

    # Tampering with a sanitized destination file fails --verify.
    (dest / "sessions" / "2026-12-20.md").write_text("# tampered\n", encoding="utf-8")
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is False

    # Restoring copy and tampering manifest to omit a valid handle also fails --verify.
    (dest / "sessions" / "2026-12-20.md").write_text(copied_session, encoding="utf-8")
    bad_manifest = json.loads(manifest_raw)
    bad_manifest["conflicting_sources_omitted"].append("conversation#1")
    for entry in bad_manifest["files"]:
        if entry["rel_path"] == "sessions/2026-12-20.md":
            entry["omitted_sources"].append("conversation#1")
    (root / MANIFEST_FILENAME).write_text(json.dumps(bad_manifest), encoding="utf-8")
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is False
    conn.close()


def test_drop_conflicting_sources_aborts_on_mixed_line_entry_and_profile(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = _setup_db(tmp_path)
    db = _DropTestDB(conn)
    _register_relations(db)

    # 1. Mixed session line (valid + conflicting) -> abort before claim/copy.
    r1 = tmp_path / "mixed_session"
    (r1 / "sessions").mkdir(parents=True)
    (r1 / "sessions" / "2026-12-20.md").write_text(
        "- Misturado (conversation#1 e agent_development#31).\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="legacy_diary_mixed_source_line:sessions/2026-12-20.md:1"):
        migrate_legacy_agent_diary(
            db, r1, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert not (r1 / MANIFEST_FILENAME).exists()
    assert not (r1 / "instances").exists()

    # 2. Mixed timeline entry (valid + conflicting) -> abort before claim/copy.
    r2 = tmp_path / "mixed_timeline"
    r2.mkdir()
    (r2 / "timeline.json").write_text(
        json.dumps([{"event_id": "m1", "summary": "conversation#1", "source": "agent_development#31"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="legacy_diary_mixed_source_entry:timeline.json:0"):
        migrate_legacy_agent_diary(
            db, r2, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert not (r2 / MANIFEST_FILENAME).exists()
    assert not (r2 / "instances").exists()

    # 3. Conflict inside profile.md -> abort (never infer/strip profile prose).
    r3 = tmp_path / "bad_profile"
    r3.mkdir()
    (r3 / "profile.md").write_text("Citação conflitante agent_development#31.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="legacy_diary_unsanitizable_conflict:profile.md"):
        migrate_legacy_agent_diary(
            db, r3, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert not (r3 / MANIFEST_FILENAME).exists()
    conn.close()


def test_drop_conflicting_sources_recovers_after_crash_and_cli_flag(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    root = tmp_path / "agent"
    db_path = tmp_path / "recover.sqlite"
    conn = _setup_db(tmp_path, name="recover.sqlite")
    db = _DropTestDB(conn)
    _register_relations(db)
    _seed_contaminated_root(root)

    real_write_bytes = mod._write_bytes_no_overwrite
    calls = {"n": 0}

    def _fail_second_sanitized(data: bytes, destination: Path) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            claimed = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
            assert claimed["status"] == "in_progress"
            assert claimed["drop_conflicting_sources"] is True
        if calls["n"] == 2:
            raise RuntimeError("simulated_crash_during_sanitized_copy")
        return real_write_bytes(data, destination)

    monkeypatch.setattr(mod, "_write_bytes_no_overwrite", _fail_second_sanitized)
    with pytest.raises(RuntimeError, match="simulated_crash_during_sanitized_copy"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is False

    # Other Relation remains blocked mid-crash.
    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-other", user_id="other-user",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )

    # Resume via CLI flag finishes cleanly and passes --verify.
    monkeypatch.setattr(mod, "_write_bytes_no_overwrite", real_write_bytes)
    rc = migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
        "--apply", "--confirm-legacy-owner", "--drop-conflicting-sources",
    ])
    assert rc == 0
    assert migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
        "--verify",
    ]) == 0
    conn.close()
