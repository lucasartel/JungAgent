"""Synthetic regression tests for --attest-sole-relation-owner (PR #212)."""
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
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.legacy_diary_sole_history import SOLE_REQUIRED_USER_COLS
from tests.diary_attest_schema_helper import create_required_history_tables
from scripts.migrate_legacy_agent_diary import (
    main as cli_main,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _SoleDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.agent_instance = "jung_v1"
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


def _base_env(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "sole.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, org_id TEXT,
            host_kind TEXT NOT NULL DEFAULT 'native', description TEXT,
            status TEXT NOT NULL DEFAULT 'active', is_default INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL
        );
        CREATE TABLE agent_dreams (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            origin_relation_id TEXT, origin_participant_user_id TEXT,
            created_at TEXT, dream_content TEXT
        );
        CREATE TABLE agent_meta_consciousness (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            created_at TEXT, dominant_form TEXT
        );
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY, agent_instance TEXT, source_refs TEXT,
            created_at TEXT, output_summary TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            relation_id TEXT, last_updated TEXT
        );
        """
    )
    create_required_history_tables(conn)
    for tbl, user_cols in SOLE_REQUIRED_USER_COLS.items():
        existing_cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()}
        for col in user_cols:
            if col not in existing_cols:
                conn.execute(f'ALTER TABLE "{tbl}" ADD COLUMN "{col}" TEXT')
    db = _SoleDB(conn)
    conn.executemany(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES (?, ?, 'active', ?, ?, ?)",
        [
            ("jung_v1", "Jung v1", 1, "2026-10-01T00:00:00+00:00", "2026-10-01T00:00:00+00:00"),
            ("jung_openbot", "Jung OpenBot", 0, "2026-12-15T14:58:21+00:00", "2026-12-15T14:58:21+00:00"),
        ],
    )
    conn.executemany(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES (?, ?, ?, 'operator', ?, ?, ?, ?)",
        [
            ("rel-owner", "jung_v1", "admin-main", "active", "granted", "2026-11-01T10:00:00+00:00", "2026-11-01T10:00:00+00:00"),
            ("rel-v2", "jung_openbot", "admin-main", "active", "granted", "2026-12-15T14:59:04+00:00", "2026-12-15T14:59:04+00:00"),
        ],
    )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    return db_path, conn, db, root


def _write_timeline(root: Path, handles: list[str]) -> None:
    (root / "timeline.json").write_text(
        json.dumps([{"source": h} for h in handles]),
        encoding="utf-8",
    )


def _run(
    db, root: Path, *,
    apply: bool = False, confirm: bool = True, drop: bool = False,
    pre: bool = True, sole: bool = True,
    relation_id: str = "rel-owner", user_id: str = "admin-main",
):
    return migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id=relation_id, user_id=user_id,
        apply=apply, confirm_legacy_owner=confirm, drop_conflicting_sources=drop,
        attest_pre_multiinstance_owner=pre, attest_sole_relation_owner=sole,
    )


def _verify(db, root: Path, *, relation_id: str = "rel-owner", user_id: str = "admin-main"):
    return verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id=relation_id, user_id=user_id,
    )


def test_flag_dependencies_and_verify_cli_rejection(monkeypatch, tmp_path: Path):
    db_path, _, db, root = _base_env(monkeypatch, tmp_path)
    _write_timeline(root, [])
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_requires_confirmation"):
        _run(db, root, confirm=False, pre=True, sole=True)
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_requires_pre_multiinstance_attestation"):
        _run(db, root, confirm=True, pre=False, sole=True)
    with pytest.raises(ValueError, match="legacy_diary_verify_does_not_accept_attestation_flag"):
        cli_main([
            "--root-dir", str(root), "--db-path", str(db_path),
            "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
            "--verify", "--attest-sole-relation-owner",
        ])


def test_happy_path_three_formats_and_flag_off_unchanged(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-10 08:00:00', 'pre')")
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', NULL, '2026-12-15 15:00:00', 'post-null')")
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (3, 'jung_v1', '[]', '2026-12-18 12:00:00', 'post-empty')")
    conn.execute("INSERT INTO agent_meta_consciousness VALUES (1, 'admin-main', 'jung_v1', '2026-12-17 09:00:00', 'post-meta')")
    conn.commit()
    _write_timeline(root, ["loop#1", "loop#2", "loop#3", "meta#1"])

    # Flag off leaves post-cutoff rows unverified (only loop#1 attested pre-cutoff).
    off = _run(db, root, apply=False, pre=True, sole=False)
    assert off["status"] == "unverified"
    assert off["db_provenance"]["attested_total"] == 1
    assert len(off["db_provenance"]["unverified_rows"]) == 3
    assert off["sole_relation_attestation"] is None

    # Flag on attests only post-cutoff rows under sole_relation_attestation (separate counts).
    dry = _run(db, root, apply=False, pre=True, sole=True)
    assert dry["status"] == "dry_run"
    assert dry["db_provenance"]["unverified_rows"] == []
    assert dry["db_provenance"]["attested_total"] == 1
    assert dry["db_provenance"]["attested_by_table"] == {"consciousness_loop_phase_results": 1}
    assert dry["db_provenance"]["sole_relation_attested_total"] == 3
    assert dry["db_provenance"]["sole_relation_attested_by_table"] == {
        "agent_meta_consciousness": 1,
        "consciousness_loop_phase_results": 2,
    }
    applied = _run(db, root, apply=True, pre=True, sole=True)
    assert applied["status"] == "complete"
    assert _verify(db, root)["ok"] is True


def test_second_relation_before_aborts_but_after_passes(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-16 10:00:00', 'loop')")
    # Second relation strictly AFTER the row (even revoked) does NOT block.
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-later', 'jung_v1', 'u2', 'participant', 'revoked', 'revoked', '2026-12-20T00:00:00+00:00', '2026-12-20T00:00:00+00:00')"
    )
    conn.commit()
    _write_timeline(root, ["loop#1"])
    assert _run(db, root, apply=False)["status"] == "dry_run"

    # Second relation BEFORE (or equal to) row timestamp (even revoked) ABORTS.
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-early', 'jung_v1', 'u3', 'participant', 'revoked', 'revoked', '2026-12-16T10:00:00+00:00', '2026-12-16T10:00:00+00:00')"
    )
    conn.commit()
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_proof_failed:sole_relation_count_invalid:loop#1:count=2"):
        _run(db, root, apply=False)


def test_rejects_empty_padded_foreign_instance_wrong_user_wrong_rel_bad_ts(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    # Empty or whitespace-padded agent_instance post-cutoff is NOT attested.
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, '', NULL, '2026-12-16 10:00:00', 'empty')")
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2, ' jung_v1 ', NULL, '2026-12-16 10:00:00', 'pad')")
    conn.commit()
    _write_timeline(root, ["loop#1", "loop#2"])
    res = _run(db, root, apply=False)
    assert res["status"] == "unverified"
    assert {r["source"] for r in res["db_provenance"]["unverified_rows"]} == {"loop#1", "loop#2"}
    assert res["sole_relation_attestation"]["attested_total"] == 0

    # Foreign instance conflict takes precedence.
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (3, 'jung_openbot', NULL, '2026-12-16 10:00:00', 'foreign')")
    conn.commit()
    _write_timeline(root, ["loop#3"])
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:loop#3"):
        _run(db, root, apply=False)

    # Divergent user_id on meta is a conflict (never attested, also caught by cross-table history scan).
    conn.execute("DELETE FROM consciousness_loop_phase_results")
    conn.execute("INSERT INTO agent_meta_consciousness VALUES (1, 'other-user', 'jung_v1', '2026-12-16 10:00:00', 'm')")
    conn.commit()
    _write_timeline(root, ["meta#1"])
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_history_conflict:agent_meta_consciousness:unregistered_user=1"):
        _run(db, root, apply=False)
    conn.execute("DELETE FROM agent_meta_consciousness")

    # Relation passed differs from sole Relation in DB -> aborts.
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-other-owner', 'jung_v1', 'other-user', 'operator', 'active', 'granted', '2026-12-25T00:00:00+00:00', '2026-12-25T00:00:00+00:00')"
    )
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (4, 'jung_v1', NULL, '2026-12-16 10:00:00', 'loop')")
    conn.commit()
    _write_timeline(root, ["loop#4"])
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_proof_failed:sole_relation_id_mismatch:loop#4"):
        _run(db, root, apply=False, relation_id="rel-other-owner", user_id="other-user")

    # Invalid (date-only) row timestamp aborts fail-closed.
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (5, 'jung_v1', NULL, '2026-12-16', 'bad-date')")
    conn.commit()
    _write_timeline(root, ["loop#5"])
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_proof_failed:sole_relation_row_timestamp_invalid:loop#5"):
        _run(db, root, apply=False)


def test_invalid_agent_relations_timestamp_aborts(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-16 10:00:00', 'loop')")
    conn.commit()
    _write_timeline(root, ["loop#1"])
    assert _run(db, root, apply=True)["status"] == "complete"

    conn.execute("UPDATE agent_relations SET created_at = '2026-11-01' WHERE relation_id = 'rel-owner'")
    conn.commit()
    with pytest.raises(ValueError) as exc_info:
        _run(db, root, apply=False)
    msg = str(exc_info.value)
    assert msg == "legacy_diary_sole_relation_unavailable:invalid_relation_created_at"
    assert "rel-owner" not in msg

    ver = _verify(db, root)
    assert ver["ok"] is False
    ver_text = json.dumps(ver)
    assert "legacy_diary_sole_relation_unavailable:invalid_relation_created_at" in ver["provenance_gaps"]
    assert "rel-owner" not in ver_text


def test_non_eligible_gaps_and_loop_recursion_never_attested(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    # Post-cutoff unlabeled dream (not eligible table for sole-relation).
    conn.execute("INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, NULL, '2026-12-16 10:00:00', 'dream')")
    # Post-cutoff loop pointing to unverified dream#1 -> child must still fail!
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', '[\"dream#1\"]', '2026-12-16 10:00:00', 'loop-ref')")
    # Post-cutoff loop with invalid JSON source_refs -> not eligible!
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', '{bad', '2026-12-16 10:00:00', 'loop-bad')")
    conn.commit()
    _write_timeline(root, ["dream#1", "loop#1", "loop#2"])

    res = _run(db, root, apply=False)
    assert res["status"] == "unverified"
    assert res["sole_relation_attestation"]["attested_total"] == 0
    reasons = {row["source"] for row in res["db_provenance"]["unverified_rows"]}
    assert {"dream#1", "loop#1", "loop#2"} <= reasons


def test_manifest_tampering_db_drift_and_resume_without_flag(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-16 10:00:00', 'l1')")
    conn.execute("INSERT INTO agent_meta_consciousness VALUES (1, 'admin-main', 'jung_v1', '2026-12-17 10:00:00', 'm1')")
    conn.commit()
    _write_timeline(root, ["loop#1", "meta#1"])

    assert _run(db, root, apply=True)["status"] == "complete"
    mpath = root / MANIFEST_FILENAME
    original = mpath.read_text(encoding="utf-8")

    # 1. Tamper manifest counts -> verify fails.
    tampered = json.loads(original)
    tampered["sole_relation_attestation"]["attested_total"] = 99
    mpath.write_text(json.dumps(tampered), encoding="utf-8")
    ver = _verify(db, root)
    assert ver["ok"] is False
    assert any("manifest_sole_relation_total_mismatch" in e for e in ver["manifest_errors"])

    # 2. Tamper manifest by adding extra key -> verify fails.
    tampered2 = json.loads(original)
    tampered2["sole_relation_attestation"]["extra"] = 1
    mpath.write_text(json.dumps(tampered2), encoding="utf-8")
    assert _verify(db, root)["ok"] is False

    # 3. Restore manifest, simulate interrupted resume without flag -> fails.
    interrupted = json.loads(original)
    interrupted["status"] = "in_progress"
    mpath.write_text(json.dumps(interrupted), encoding="utf-8")
    with pytest.raises(ValueError, match="legacy_diary_sole_relation_flag_required_on_resume"):
        _run(db, root, apply=True, pre=True, sole=False)
    # Resume WITH flag succeeds idempotently.
    assert _run(db, root, apply=True, pre=True, sole=True)["status"] == "complete"

    # 4. DB drift: second Relation created before row -> verify fails.
    mpath.write_text(original, encoding="utf-8")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES "
        "('rel-drift', 'jung_v1', 'u2', 'participant', 'active', 'granted', '2026-12-16T09:00:00+00:00', '2026-12-16T09:00:00+00:00')"
    )
    conn.commit()
    ver_drift = _verify(db, root)
    assert ver_drift["ok"] is False
    assert any("sole_relation_count_invalid" in g for g in ver_drift["provenance_gaps"])


def test_production_shape_62_loops_9_meta_plus_conflict_yields_zero_unverified(monkeypatch, tmp_path: Path):
    _, conn, db, root = _base_env(monkeypatch, tmp_path)
    handles: list[str] = []

    # 2 loops on 2026-12-15 after cutoff 14:58:21 + 60 loops from Dec 16 to Dec 24.
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2239, 'jung_v1', NULL, '2026-12-15 15:30:00', 'l')")
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (2240, 'jung_v1', NULL, '2026-12-15 19:10:00', 'l')")
    handles.extend(["loop#2239", "loop#2240"])
    for idx in range(60):
        lid = 2302 + idx
        day = 16 + (idx % 9)
        conn.execute(
            "INSERT INTO consciousness_loop_phase_results VALUES (?, 'jung_v1', NULL, ?, 'l')",
            (lid, f"2026-12-{day:02d} 10:00:00"),
        )
        handles.append(f"loop#{lid}")

    # 9 meta rows (Dec 16 to Dec 24) with agent_instance='jung_v1', no relation_id column.
    for mid in (252, 253, 254, 255, 256, 260, 262, 264, 266):
        day = 16 + (mid % 9)
        conn.execute(
            "INSERT INTO agent_meta_consciousness VALUES (?, 'admin-main', 'jung_v1', ?, 'm')",
            (mid, f"2026-12-{day:02d} 11:00:00"),
        )
        handles.append(f"meta#{mid}")

    # Pre-cutoff unlabeled rows (handled by pre-multiinstance attestation).
    conn.execute("INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, NULL, '2026-12-10 08:00:00', 'd')")
    conn.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-11 08:00:00', 'l')")
    handles.extend(["dream#1", "loop#1"])

    # 1 conflicting row on foreign instance (matches test_cycle_diary_drop_conflicts.py),
    # omitted by --drop-conflicting-sources and does not contradict jung_v1 history.
    conn.execute("INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-20 10:00:00')")
    handles.append("agent_development#31")
    conn.commit()
    _write_timeline(root, handles)

    dry = _run(db, root, apply=False, drop=True, pre=True, sole=True)
    assert dry["status"] == "dry_run"
    assert dry["db_provenance"]["unverified_rows"] == []
    assert dry["db_provenance"]["attested_total"] == 2
    assert dry["db_provenance"]["attested_by_table"] == {
        "agent_dreams": 1,
        "consciousness_loop_phase_results": 1,
    }
    assert dry["db_provenance"]["sole_relation_attested_total"] == 71
    assert dry["db_provenance"]["sole_relation_attested_by_table"] == {
        "agent_meta_consciousness": 9,
        "consciousness_loop_phase_results": 62,
    }
    assert dry["conflicting_sources_omitted"] == ["agent_development#31"]
    assert _run(db, root, apply=True, drop=True, pre=True, sole=True)["status"] == "complete"
    assert _verify(db, root)["ok"] is True
