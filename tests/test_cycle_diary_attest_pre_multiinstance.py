"""Regression tests for ``--attest-pre-multiinstance-owner`` (continuation of PR #210)."""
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
from scripts.legacy_diary_attest import derive_pre_multiinstance_cutoff, parse_utc_timestamp
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.migrate_legacy_agent_diary import (
    main as migrate_cli,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)
from tests.diary_attest_schema_helper import create_required_history_tables


class _AttestDB(RelationsDatabaseMixin):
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


def _make_env(monkeypatch, tmp_path: Path, *, second_created_at: Optional[str] = "2026-12-15T14:59:04"):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / "attest.sqlite"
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
            origin_relation_id TEXT, created_at TEXT, dream_content TEXT
        );
        CREATE TABLE agent_meta_consciousness (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            created_at TEXT, dominant_form TEXT
        );
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY, agent_instance TEXT, source_refs TEXT,
            created_at TEXT, output_summary TEXT
        );
        CREATE TABLE consciousness_loop_events (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
            started_at TEXT, completed_at TEXT, created_at TEXT, output_summary TEXT
        );
        CREATE TABLE consciousness_loop_artifacts (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
            created_at TEXT, summary TEXT
        );
        CREATE TABLE consciousness_loop_state (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL UNIQUE,
            phase_started_at TEXT, phase_deadline_at TEXT,
            last_cycle_completed_at TEXT, updated_at TEXT, notes TEXT
        );
        CREATE TABLE consciousness_phase_pulses (
            id INTEGER PRIMARY KEY, agent_instance TEXT NOT NULL,
            scheduled_at TEXT, executed_at TEXT, created_at TEXT,
            updated_at TEXT, last_error TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT,
            relation_id TEXT, last_updated DATETIME
        );
        """
    )
    create_required_history_tables(conn)
    db = _AttestDB(conn)
    conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', ?, ?)
        """,
        [
            ("rel-owner", "jung_v1", "admin-main", "2026-11-01T10:00:00", "2026-11-01T10:00:00"),
            ("rel-other", "jung_v1", "other-user", "2026-11-02T10:00:00", "2026-11-02T10:00:00"),
        ],
    )
    conn.execute(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES ('jung_v1', 'Jung v1', 'active', 1, '2026-10-01T00:00:00+00:00', '2026-10-01T00:00:00+00:00')"
    )
    if second_created_at is not None:
        conn.execute(
            "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
            "VALUES ('jung_openbot', 'Jung OpenBot', 'active', 0, ?, ?)",
            (second_created_at, second_created_at),
        )
        conn.execute(
            "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
            "status, consent_status, created_at, updated_at) VALUES (?, ?, ?, 'operator', 'active', 'granted', ?, ?)",
            ("rel-v2", "jung_openbot", "admin-main", second_created_at, second_created_at),
        )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    return db_path, conn, db, root


def _seed_pre_cutoff_unlabeled(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO agent_dreams VALUES (1, 'admin-main', NULL, NULL, '2026-12-10 08:00:00', 'SECRET_DREAM')"
    )
    conn.execute(
        "INSERT INTO agent_dreams VALUES (2, 'admin-main', '   ', 'rel-owner', '2026-12-14T23:59:59Z', 'SECRET_DREAM_2')"
    )
    conn.execute(
        "INSERT INTO agent_meta_consciousness VALUES (1, 'admin-main', 'jung_v1', '2026-12-11 09:00:00', 'SECRET_META')"
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', NULL, '2026-12-12 10:00:00', 'SECRET_LOOP')"
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', '[]', '2026-12-13T10:00:00', 'SECRET_LOOP_2')"
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (3, 'jung_v1', '[\"dream#1\",\"meta#1\"]', '2026-12-20 10:00:00', 'POST_REF_LOOP')"
    )
    conn.commit()


def _write_files(root: Path, *, include_conflict: bool = False) -> dict[str, bytes]:
    timeline = [
        {"kind": "dream", "source": "dream#1", "summary": "d1"},
        {"kind": "dream", "source": "dream#2", "summary": "d2"},
        {"kind": "meta", "source": "meta#1", "summary": "m1"},
        {"kind": "loop", "source": "loop#1", "summary": "l1"},
        {"kind": "loop", "source": "loop#2", "summary": "l2"},
        {"kind": "loop", "source": "loop#3", "summary": "l3"},
    ]
    if include_conflict:
        timeline.append({"kind": "development", "source": "agent_development#31", "summary": "dev31"})
    tl_bytes = (json.dumps(timeline, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    sess_lines = ["- dream#1", "- meta#1", "- loop#1"]
    if include_conflict:
        sess_lines.append("- agent_development#31")
    sess_bytes = ("\n".join(sess_lines) + "\n").encode("utf-8")
    (root / "timeline.json").write_bytes(tl_bytes)
    (root / "sessions" / "2026-12-20.md").write_bytes(sess_bytes)
    return {"timeline.json": tl_bytes, "sessions/2026-12-20.md": sess_bytes}


def test_default_off_and_confirmation_guard(monkeypatch, tmp_path: Path):
    db_path, conn, db, root = _make_env(monkeypatch, tmp_path)
    _seed_pre_cutoff_unlabeled(conn)
    _write_files(root)

    dry = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main", apply=False
    )
    assert dry["status"] == "unverified"
    assert dry["pre_multiinstance_attestation"] is None
    unverified_sources = {item["source"] for item in dry["db_provenance"]["unverified_rows"]}
    assert unverified_sources == {"dream#1", "dream#2", "meta#1", "loop#1", "loop#2", "loop#3"}
    assert len(dry["db_provenance"]["unverified_rows"]) == 7

    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )

    with pytest.raises(ValueError, match="legacy_diary_attestation_requires_confirmation"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=False, confirm_legacy_owner=False, attest_pre_multiinstance_owner=True,
        )

    assert migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
    ]) == 1

    with pytest.raises(ValueError, match="legacy_diary_verify_does_not_accept_attestation_flag"):
        migrate_cli([
            "--root-dir", str(root), "--db-path", str(db_path),
            "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
            "--verify", "--attest-pre-multiinstance-owner",
        ])


def test_attest_pre_cutoff_with_drop_conflicts_manifest_and_verify(monkeypatch, tmp_path: Path):
    db_path, conn, db, root = _make_env(monkeypatch, tmp_path)
    _seed_pre_cutoff_unlabeled(conn)
    conn.execute(
        "INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-20T12:00:00')"
    )
    conn.commit()
    originals = _write_files(root, include_conflict=True)

    rc = migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
        "--apply", "--confirm-legacy-owner",
        "--drop-conflicting-sources", "--attest-pre-multiinstance-owner",
    ])
    assert rc == 0

    manifest = json.loads((root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    att = manifest["pre_multiinstance_attestation"]
    assert att == {
        "attested_by_operator": True,
        "canonical_instance": "jung_v1",
        "cutoff_created_at": "2026-12-15T14:59:04+00:00",
        "cutoff_source_table": "agent_instances",
        "cutoff_source_id": "jung_openbot",
        "attested_total": 5,
        "attested_by_table": {
            "agent_dreams": 2,
            "agent_meta_consciousness": 1,
            "consciousness_loop_phase_results": 2,
        },
    }
    raw_manifest = json.dumps(manifest)
    for secret in ("SECRET_DREAM", "SECRET_META", "SECRET_LOOP"):
        assert secret not in raw_manifest
    assert manifest["conflicting_sources_omitted"] == ["agent_development#31"]
    assert "dream#1" in manifest["db_provenance"]["legacy_null_rows"]

    for rel, raw in originals.items():
        assert (root / rel).read_bytes() == raw

    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is True
    assert ver["provenance_gaps"] == []
    assert ver["manifest_errors"] == []

    # Another Relation remains blocked from claiming the root.
    with pytest.raises(ValueError, match="legacy_diary_already_claimed_by_other_relation"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-other", user_id="other-user",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )


def test_cutoff_derivation_and_fail_closed_cases(monkeypatch, tmp_path: Path):
    _, conn, _, _ = _make_env(monkeypatch, tmp_path, second_created_at=None)
    with pytest.raises(ValueError, match="no_other_instance"):
        derive_pre_multiinstance_cutoff(conn, canonical_instance="jung_v1")

    conn.executemany(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES (?, ?, ?, 0, ?, ?)",
        [
            ("jung_third", "Third", "archived", "2026-12-15T10:00:00-05:00", "2026-12-15T10:00:00-05:00"),
            ("jung_openbot", "OpenBot", "active", "2026-12-15T16:00:00Z", "2026-12-15T16:00:00Z"),
        ],
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES ('rel-v3', 'jung_third', 'u1', 'operator', "
        "'revoked', 'revoked', '2026-12-15T10:00:00-05:00', '2026-12-15T10:00:00-05:00')"
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES ('rel-v2', 'jung_openbot', 'u1', 'operator', "
        "'active', 'granted', '2026-12-15T14:00:00Z', '2026-12-15T14:00:00Z')"
    )
    conn.commit()
    iso, dt, src_table, src_id = derive_pre_multiinstance_cutoff(conn, canonical_instance="jung_v1")
    # 14:00:00Z is earlier than 10:00:00-05:00 (15:00:00Z) and agent_instances (16:00:00Z).
    assert src_table == "agent_relations"
    assert src_id == "rel-v2"
    assert iso == "2026-12-15T14:00:00+00:00"
    assert dt == parse_utc_timestamp("2026-12-15T14:00:00Z")

    conn.execute(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES ('jung_fourth', 'Fourth', 'active', 0, '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES ('rel-bad-ts', 'jung_fourth', 'u1', 'operator', "
        "'active', 'granted', '2026-12-10', '2026-12-10')"
    )
    conn.commit()
    with pytest.raises(ValueError, match="invalid_created_at:rel-bad-ts"):
        derive_pre_multiinstance_cutoff(conn, canonical_instance="jung_v1")


_UNVERIFIED = "legacy_diary_source_provenance_unverified"
_CONFLICT = "legacy_diary_source_provenance_conflict"
_FOREIGN_PRE_CUTOFF = "legacy_diary_attestation_foreign_pre_cutoff"


@pytest.mark.parametrize(
    ("row_sql", "handle", "expected_err"),
    [
        ("INSERT INTO agent_dreams VALUES (1,'admin-main',NULL,NULL,'2026-12-15T14:59:04','x')", "dream#1", _UNVERIFIED),
        ("INSERT INTO agent_dreams VALUES (1,'admin-main',NULL,NULL,'2026-12-16 00:00:00','x')", "dream#1", _UNVERIFIED),
        ("INSERT INTO agent_dreams VALUES (1,'admin-main',NULL,NULL,NULL,'x')", "dream#1", _UNVERIFIED),
        ("INSERT INTO agent_dreams VALUES (1,'admin-main',NULL,NULL,'2026-12-10','x')", "dream#1", _UNVERIFIED),
        ("INSERT INTO agent_dreams VALUES (1,'other-user',NULL,NULL,'2026-12-10 08:00:00','x')", "dream#1", _CONFLICT),
        ("INSERT INTO agent_dreams VALUES (1,'admin-main','jung_openbot',NULL,'2026-12-10 08:00:00','x')", "dream#1", _FOREIGN_PRE_CUTOFF),
        ("INSERT INTO agent_dreams VALUES (1,'admin-main',NULL,'rel-other','2026-12-10 08:00:00','x')", "dream#1", _CONFLICT),
        ("INSERT INTO agent_dreams VALUES (1,'',NULL,NULL,'2026-12-10 08:00:00','x')", "dream#1", _UNVERIFIED),
        ("INSERT INTO agent_meta_consciousness VALUES (1,'admin-main','jung_v1','2026-12-15T14:59:04Z','x')", "meta#1", _UNVERIFIED),
        ("INSERT INTO agent_meta_consciousness VALUES (1,'admin-main','jung_v1',NULL,'x')", "meta#1", _UNVERIFIED),
        ("INSERT INTO agent_meta_consciousness VALUES (1,'other-user','jung_v1','2026-12-10 08:00:00','x')", "meta#1", _CONFLICT),
        ("INSERT INTO agent_meta_consciousness VALUES (1,'admin-main','jung_openbot','2026-12-10 08:00:00','x')", "meta#1", _FOREIGN_PRE_CUTOFF),
        ("INSERT INTO agent_meta_consciousness VALUES (1,NULL,'jung_v1','2026-12-10 08:00:00','x')", "meta#1", _UNVERIFIED),
        ("INSERT INTO consciousness_loop_phase_results VALUES (1,'jung_v1',NULL,'2026-12-15T15:00:00','x')", "loop#1", _UNVERIFIED),
        ("INSERT INTO consciousness_loop_phase_results VALUES (1,'jung_v1',NULL,'','x')", "loop#1", _UNVERIFIED),
        ("INSERT INTO consciousness_loop_phase_results VALUES (1,'jung_openbot',NULL,'2026-12-10 08:00:00','x')", "loop#1", _FOREIGN_PRE_CUTOFF),
        ("INSERT INTO consciousness_loop_phase_results VALUES (1,'jung_v1','{bad','2026-12-10 08:00:00','x')", "loop#1", _UNVERIFIED),
        ("INSERT INTO consciousness_loop_phase_results VALUES (1,'jung_v1','[\"dream#99\"]','2026-12-10 08:00:00','x')", "loop#1", _UNVERIFIED),
    ],
)
def test_rejects_post_cutoff_missing_ts_and_foreign_scope(
    monkeypatch, tmp_path: Path, row_sql: str, handle: str, expected_err: str
):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute(row_sql)
    conn.commit()
    (root / "profile.md").write_text(f"Resumo {handle}.\n", encoding="utf-8")

    with pytest.raises(ValueError, match=expected_err):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()


def test_loop_pointing_to_conflicting_source_is_never_attested(monkeypatch, tmp_path: Path):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', '2026-12-20 08:00:00')"
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', '[\"agent_development#31\"]', '2026-12-10 08:00:00', 'x')"
    )
    conn.commit()
    (root / "profile.md").write_text("Resumo loop#1.\n", encoding="utf-8")

    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:loop#1"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )


def test_verify_detects_manifest_tampering_and_live_db_drift(monkeypatch, tmp_path: Path):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    _seed_pre_cutoff_unlabeled(conn)
    _write_files(root)

    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )
    assert res["status"] == "complete"
    mpath = root / MANIFEST_FILENAME
    original_manifest = json.loads(mpath.read_text(encoding="utf-8"))

    # 1. Tamper cutoff forward -> rejected.
    bad = json.loads(json.dumps(original_manifest))
    bad["pre_multiinstance_attestation"]["cutoff_created_at"] = "2099-01-01T00:00:00+00:00"
    mpath.write_text(json.dumps(bad), encoding="utf-8")
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert any("attestation_cutoff_mismatch" in g for g in ver["provenance_gaps"])

    # 2. Tamper operator flag -> rejected.
    bad = json.loads(json.dumps(original_manifest))
    bad["pre_multiinstance_attestation"]["attested_by_operator"] = False
    mpath.write_text(json.dumps(bad), encoding="utf-8")
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert "manifest_attestation_operator_flag_invalid" in ver["manifest_errors"]

    # 3. Tamper count -> rejected.
    bad = json.loads(json.dumps(original_manifest))
    bad["pre_multiinstance_attestation"]["attested_total"] = 999
    mpath.write_text(json.dumps(bad), encoding="utf-8")
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert "manifest_attestation_total_mismatch" in ver["manifest_errors"]

    # 4. Drop attestation section -> unlabeled rows fail verification.
    bad = json.loads(json.dumps(original_manifest))
    del bad["pre_multiinstance_attestation"]
    mpath.write_text(json.dumps(bad), encoding="utf-8")
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert ver["provenance_gaps"]

    # 5. Restore manifest, then insert an earlier second instance + relation in DB -> rejected.
    mpath.write_text(json.dumps(original_manifest), encoding="utf-8")
    conn.execute(
        "INSERT INTO agent_instances (instance_id, display_name, status, is_default, created_at, updated_at) "
        "VALUES ('jung_early', 'Early', 'active', 0, '2026-12-11T00:00:00', '2026-12-11T00:00:00')"
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, relation_type, "
        "status, consent_status, created_at, updated_at) VALUES ('rel-earlier', 'jung_early', 'admin-main', "
        "'operator', 'active', 'granted', '2026-12-11T00:00:00', '2026-12-11T00:00:00')"
    )
    conn.commit()
    ver = verify_legacy_agent_diary(db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main")
    assert ver["ok"] is False
    assert any("attestation_cutoff_mismatch" in g for g in ver["provenance_gaps"])


def test_resume_rejects_changed_cutoff_and_succeeds_same_cutoff(monkeypatch, tmp_path: Path):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    _seed_pre_cutoff_unlabeled(conn)
    _write_files(root)

    first = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )
    assert first["status"] == "complete"
    mpath = root / MANIFEST_FILENAME
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    manifest["status"] = "in_progress"
    mpath.write_text(json.dumps(manifest), encoding="utf-8")

    # Resuming with same cutoff completes idempotently.
    resumed = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
    )
    assert resumed["status"] == "complete"
    assert resumed["totals"]["identical"] == 2

    # Changing cutoff in DB aborts resume.
    conn.execute(
        "UPDATE agent_instances SET created_at = '2026-12-14T00:00:00' WHERE instance_id = 'jung_openbot'"
    )
    conn.commit()
    with pytest.raises(ValueError, match="legacy_diary_attestation_cutoff_mismatch"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )


def test_dream_missing_relation_column_and_blank_relation_instance_fail_closed(monkeypatch, tmp_path: Path):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute("DROP TABLE agent_dreams")
    conn.execute(
        "CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, created_at TEXT)"
    )
    conn.execute("INSERT INTO agent_dreams VALUES (1, 'admin-main', 'jung_v1', '2026-12-10 08:00:00')")
    conn.commit()
    (root / "profile.md").write_text("Resumo dream#1.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="relation_column_missing"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, attest_pre_multiinstance_owner=True,
        )
    conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES ('rel-blank', '', 'u1', 'operator', 'active', 'granted',
                  '2026-12-10T00:00:00', '2026-12-10T00:00:00')
        """
    )
    conn.commit()
    with pytest.raises(ValueError, match="blank_instance:rel-blank"):
        derive_pre_multiinstance_cutoff(conn, canonical_instance="jung_v1")
