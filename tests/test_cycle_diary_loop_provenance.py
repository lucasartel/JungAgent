"""Regression tests for recursive ``loop#id`` provenance verification (PR #210)."""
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
from scripts.legacy_diary_fs import MANIFEST_FILENAME, LegacyFileSnapshot, sha256_bytes
from scripts.migrate_legacy_agent_diary import (
    _verify_source_provenance,
    main as migrate_cli,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _LoopTestDB(RelationsDatabaseMixin):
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


def _make_env(monkeypatch, tmp_path: Path, name: str = "loop.sqlite"):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / name
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT
        );
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY, agent_instance TEXT, source_refs TEXT
        );
        """
    )
    db = _LoopTestDB(conn)
    conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """,
        [
            ("rel-owner", "jung_v1", "admin-main"),
            ("rel-other", "jung_v1", "other-user"),
        ],
    )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True, exist_ok=True)
    return db_path, conn, db, root


def _prov(conn: sqlite3.Connection, text: str = "Resumo loop#1.\n") -> dict:
    raw = text.encode("utf-8")
    snap = LegacyFileSnapshot("profile.md", Path("profile.md"), raw, sha256_bytes(raw), len(raw))
    return _verify_source_provenance(
        conn, [snap], instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )


def test_loop_with_verified_relation_and_legacy_null_sources_passes(monkeypatch, tmp_path: Path):
    db_path, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', 'rel-owner')")
    conn.execute("INSERT INTO conversations VALUES (2, 'admin-main', 'jung_v1', NULL)")
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', ?)",
        (json.dumps(["conversation#1"]),),
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', ?)",
        (json.dumps(["conversation#2"]),),
    )
    conn.commit()

    p1 = _prov(conn, "Ref loop#1.\n")
    assert p1["matched"] == 1
    assert p1["legacy_null_rows"] == []
    assert p1["unverified_rows"] == []
    assert p1["conflicts"] == []

    p2 = _prov(conn, "Ref loop#2.\n")
    assert p2["matched"] == 1
    assert p2["legacy_null_rows"] == ["loop#2"]

    (root / "profile.md").write_text("Ref loop#1 e loop#2.\n", encoding="utf-8")
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True,
    )
    assert res["status"] == "complete"
    assert res["db_provenance"]["matched"] == 2
    assert res["db_provenance"]["legacy_null_rows"] == ["loop#2"]
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True
    assert migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
        "--verify",
    ]) == 0

    # Tampering after migration invalidates --verify immediately.
    conn.execute("UPDATE consciousness_loop_phase_results SET source_refs = NULL WHERE id = 1")
    conn.commit()
    ver_null = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_null["ok"] is False
    assert "loop_source_refs_missing:loop#1" in ver_null["provenance_gaps"]
    assert migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
        "--verify",
    ]) == 1
    conn.close()


@pytest.mark.parametrize(
    ("conv_row", "expected_reason"),
    [
        ((1, "admin-main", "jung_v1", "rel-other"), "relation_mismatch:rel-other"),
        ((1, "other-user", "jung_v1", "rel-owner"), "user_mismatch:other-user"),
        ((1, "admin-main", "jung_openbot", "rel-owner"), "instance_mismatch:jung_openbot"),
    ],
    ids=["other-relation", "other-user", "other-instance"],
)
def test_loop_pointing_to_conflicting_source_blocks_apply_and_verify(
    monkeypatch, tmp_path: Path, conv_row, expected_reason: str
):
    db_path, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO conversations VALUES (?, ?, ?, ?)", conv_row)
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', ?)",
        (json.dumps(["conversation#1"]),),
    )
    conn.commit()

    prov = _prov(conn)
    assert prov["matched"] == 0
    assert len(prov["conflicts"]) == 1
    assert prov["conflicts"][0]["source"] == "loop#1"
    assert any(expected_reason in r for r in prov["conflicts"][0]["reasons"])

    (root / "sessions" / "2026-12-20.md").write_text("- loop#1\n", encoding="utf-8")

    # --apply without --drop-conflicting-sources refuses.
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:loop#1"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()

    # --apply with --drop-conflicting-sources omits the tainted loop#1 line safely.
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert res["status"] == "complete"
    assert res["conflicting_sources_omitted"] == ["loop#1"]
    dest_md = root / "instances" / "jung_v1" / "relations" / "rel-owner" / "sessions" / "2026-12-20.md"
    assert "loop#1" not in dest_md.read_text(encoding="utf-8")
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True

    # Restoring the conflicting loop#1 line in destination must fail --verify.
    dest_md.write_text("- loop#1\n", encoding="utf-8")
    ver_bad = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_bad["ok"] is False
    assert "sessions/2026-12-20.md" in ver_bad["mismatches"]
    conn.close()


def test_loop_missing_or_unverified_child_source_blocks_apply_and_verify(monkeypatch, tmp_path: Path):
    db_path, conn, db, root = _make_env(monkeypatch, tmp_path)
    # conversation#1 is valid, conversation#2 has NULL user_id (unverified), conversation#99 is missing.
    conn.execute("INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', 'rel-owner')")
    conn.execute("INSERT INTO conversations VALUES (2, NULL, 'jung_v1', 'rel-owner')")
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', ?)",
        (json.dumps(["conversation#1", "conversation#99"]),),
    )
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (2, 'jung_v1', ?)",
        (json.dumps(["conversation#2"]),),
    )
    conn.commit()

    p_miss = _prov(conn, "Ref loop#1.\n")
    assert p_miss["matched"] == 0
    assert any(i["reason"] == "loop_source_row_missing:conversation#99" for i in p_miss["unverified_rows"])

    p_unv = _prov(conn, "Ref loop#2.\n")
    assert p_unv["matched"] == 0
    assert any(
        i["reason"] == "loop_source_unverified:conversation#2:user_id_empty"
        for i in p_unv["unverified_rows"]
    )

    (root / "profile.md").write_text("Ref loop#1 e loop#2.\n", encoding="utf-8")
    for drop in (False, True):
        dry = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=False, drop_conflicting_sources=drop,
        )
        assert dry["status"] == "unverified"
        with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:.*loop#1"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, drop_conflicting_sources=drop,
            )
        assert not (root / MANIFEST_FILENAME).exists()

    assert migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
        "--verify",
    ]) == 1
    conn.close()


@pytest.mark.parametrize(
    ("source_refs", "expected_gap"),
    [
        (None, "loop_source_refs_missing:loop#1"),
        ("", "loop_source_refs_empty:loop#1"),
        ("   ", "loop_source_refs_empty:loop#1"),
        ("[]", "loop_source_refs_empty:loop#1"),
        ("not-json", "loop_source_refs_invalid:loop#1"),
        ("{}", "loop_source_refs_invalid:loop#1"),
        ("[123]", "loop_source_refs_invalid:loop#1"),
        ('[""]', "loop_source_refs_invalid:loop#1"),
        ('["world_state_cache"]', "loop_source_ref_unverifiable:world_state_cache:loop#1"),
        ('["rumination_fragment#1"]', "loop_source_ref_unverifiable:rumination_fragment#1:loop#1"),
        ('["loop#1"]', "loop_source_cycle:loop#1:loop#1"),
    ],
    ids=[
        "null", "empty-str", "whitespace", "empty-list", "invalid-json",
        "dict-json", "non-string", "blank-item", "bare-token", "unsupported-kind", "self-cycle",
    ],
)
def test_loop_insufficient_source_refs_fail_closed(
    monkeypatch, tmp_path: Path, source_refs: Optional[str], expected_gap: str
):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', ?)",
        (source_refs,),
    )
    conn.commit()
    (root / "profile.md").write_text("Ref loop#1.\n", encoding="utf-8")

    dry = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main", apply=False
    )
    assert dry["status"] == "unverified"
    assert dry["db_provenance"]["matched"] == 0
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:.*loop#1"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is False
    assert expected_gap in ver["provenance_gaps"]
    conn.close()


def test_loop_missing_source_refs_column_and_missing_child_table(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    # Case 1: table lacks source_refs column altogether.
    conn1 = sqlite3.connect(str(tmp_path / "no_col.sqlite"))
    conn1.row_factory = sqlite3.Row
    conn1.execute("CREATE TABLE consciousness_loop_phase_results (id INTEGER PRIMARY KEY, agent_instance TEXT)")
    conn1.execute("INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1')")
    db1 = _LoopTestDB(conn1)
    conn1.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, "
        "relation_type, status, consent_status, created_at, updated_at) "
        "VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')"
    )
    conn1.commit()
    root1 = tmp_path / "root1"
    root1.mkdir()
    (root1 / "profile.md").write_text("Ref loop#1.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="loop_source_refs_column_missing:loop#1"):
        migrate_legacy_agent_diary(
            db1, root1, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    ver1 = verify_legacy_agent_diary(
        db1, root1, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver1["ok"] is False
    assert "loop_source_refs_column_missing:loop#1" in ver1["provenance_gaps"]
    conn1.close()

    # Case 2: child table (conversations) does not exist in SQLite.
    conn2 = sqlite3.connect(str(tmp_path / "no_tbl.sqlite"))
    conn2.row_factory = sqlite3.Row
    conn2.execute(
        "CREATE TABLE consciousness_loop_phase_results (id INTEGER PRIMARY KEY, agent_instance TEXT, source_refs TEXT)"
    )
    conn2.execute(
        "INSERT INTO consciousness_loop_phase_results VALUES (1, 'jung_v1', ?)",
        (json.dumps(["conversation#1"]),),
    )
    conn2.commit()
    p2 = _prov(conn2)
    assert p2["matched"] == 0
    assert any(i["reason"] == "loop_source_table_missing:conversations" for i in p2["unverified_rows"])
    conn2.close()


def test_loop_nested_dag_cycle_and_mixed_conflict_with_missing_source(monkeypatch, tmp_path: Path):
    _, conn, db, root = _make_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', 'rel-owner')")
    conn.execute("INSERT INTO conversations VALUES (2, 'admin-main', 'jung_v1', 'rel-other')")
    conn.executemany(
        "INSERT INTO consciousness_loop_phase_results VALUES (?, 'jung_v1', ?)",
        [
            (10, json.dumps(["loop#11", "loop#12"])),
            (11, json.dumps(["conversation#1"])),
            (12, json.dumps(["conversation#1"])),
            (20, json.dumps(["loop#21"])),
            (21, json.dumps(["loop#20"])),
            (30, json.dumps(["conversation#2", "conversation#99"])),
        ],
    )
    conn.commit()

    # Diamond DAG sharing verified conversation#1 passes.
    p_dag = _prov(conn, "Ref loop#10.\n")
    assert p_dag["matched"] == 1
    assert p_dag["conflicts"] == []
    assert p_dag["unverified_rows"] == []

    # Mutual cycle loop#20 <-> loop#21 fails closed.
    p_cyc = _prov(conn, "Ref loop#20.\n")
    assert p_cyc["matched"] == 0
    assert any("loop_source_cycle:loop#20" in i["reason"] for i in p_cyc["unverified_rows"])

    # Loop with BOTH conflict (conversation#2) AND missing source (conversation#99)
    # must fail closed even when --drop-conflicting-sources is passed.
    (root / "sessions" / "2026-12-20.md").write_text("- loop#30\n", encoding="utf-8")
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_unverified:.*conversation#99"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    conn.close()


def test_loop_depth_limit_fails_closed(monkeypatch, tmp_path: Path):
    _, conn, _, _ = _make_env(monkeypatch, tmp_path)
    conn.execute("INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', 'rel-owner')")
    for idx in range(1, 20):
        nxt = f"loop#{idx + 1}" if idx < 19 else "conversation#1"
        conn.execute(
            "INSERT INTO consciousness_loop_phase_results VALUES (?, 'jung_v1', ?)",
            (idx, json.dumps([nxt])),
        )
    conn.commit()

    prov = _prov(conn, "Ref loop#1.\n")
    assert prov["matched"] == 0
    assert any("loop_source_depth_exceeded" in i["reason"] for i in prov["unverified_rows"])
    conn.close()
