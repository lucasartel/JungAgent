"""Regression tests for PR #210 review blockers: verify integrity & scope checks."""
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
    _SOURCE_TABLE_MAP,
    _verify_source_provenance,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _VerifyTestDB(RelationsDatabaseMixin):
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


def _setup_migration_fixture(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = sqlite3.connect(str(tmp_path / "verify.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);
        CREATE TABLE agent_development (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);
        INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', NULL);
        INSERT INTO agent_development VALUES (1, 'admin-main', 'jung_v1', NULL);
        INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2');
        """
    )
    conn.commit()
    db = _VerifyTestDB(conn)
    conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """
    )
    conn.commit()
    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True)
    (root / "profile.md").write_text("Perfil conversation#1 agent_development#1.\n", encoding="utf-8")
    (root / "timeline.json").write_text(
        json.dumps([
            {"event_id": "ok-1", "source": "conversation#1"},
            {"event_id": "bad-1", "source": "agent_development#31", "summary": "SECRET-V2"},
        ]),
        encoding="utf-8",
    )
    (root / "sessions" / "2026-12-20.md").write_text(
        "- Valid (conversation#1)\n- Conflict (agent_development#31)\n", encoding="utf-8"
    )
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert res["status"] == "complete"
    dest = root / "instances" / "jung_v1" / "relations" / "rel-owner"
    return conn, db, root, dest


def test_verify_rejects_removed_sanitized_entry_and_restored_conflict(monkeypatch, tmp_path: Path):
    conn, db, root, dest = _setup_migration_fixture(monkeypatch, tmp_path)
    mpath = root / MANIFEST_FILENAME
    manifest = json.loads(mpath.read_text(encoding="utf-8"))

    # Remove timeline.json from manifest files + omissions and overwrite copy with conflicting original.
    manifest["files"] = [e for e in manifest["files"] if e["rel_path"] != "timeline.json"]
    manifest["omissions"] = [o for o in manifest["omissions"] if o["rel_path"] != "timeline.json"]
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    (dest / "timeline.json").write_bytes((root / "timeline.json").read_bytes())

    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is False
    assert "timeline.json" in ver["missing_from_manifest"]
    assert "timeline.json" in ver["unaccounted_conflicts"]
    assert "timeline.json" in ver["mismatches"]
    conn.close()


def test_verify_rejects_unsanitized_downgrade_with_matching_original_hash(monkeypatch, tmp_path: Path):
    conn, db, root, dest = _setup_migration_fixture(monkeypatch, tmp_path)
    mpath = root / MANIFEST_FILENAME
    manifest = json.loads(mpath.read_text(encoding="utf-8"))

    raw = (root / "timeline.json").read_bytes()
    (dest / "timeline.json").write_bytes(raw)
    manifest["omissions"] = [o for o in manifest["omissions"] if o["rel_path"] != "timeline.json"]
    for entry in manifest["files"]:
        if entry["rel_path"] == "timeline.json":
            entry["sanitized"] = False
            entry["sha256"] = sha256_bytes(raw)
            entry["bytes"] = len(raw)
    mpath.write_text(json.dumps(manifest), encoding="utf-8")

    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is False
    assert "timeline.json" in ver["unaccounted_conflicts"]
    assert "timeline.json" in ver["mismatches"]
    conn.close()


def test_verify_rejects_deleted_sources_and_destinations_and_empty_manifest(monkeypatch, tmp_path: Path):
    conn, db, root, dest = _setup_migration_fixture(monkeypatch, tmp_path)
    mpath = root / MANIFEST_FILENAME
    orig_manifest = json.loads(mpath.read_text(encoding="utf-8"))

    # Case 1: Delete all source and destination files while manifest remains complete.
    for rel in ("profile.md", "timeline.json", "sessions/2026-12-20.md"):
        (root / rel).unlink()
        (dest / rel).unlink()
    ver_deleted = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_deleted["ok"] is False
    assert set(ver_deleted["missing_sources"]) == {"profile.md", "timeline.json", "sessions/2026-12-20.md"}
    assert set(ver_deleted["missing"]) == {"profile.md", "timeline.json", "sessions/2026-12-20.md"}

    # Case 2: Clear manifest files/omissions too -> zero files must still fail closed.
    empty_manifest = dict(orig_manifest)
    empty_manifest["files"] = []
    empty_manifest["omissions"] = []
    empty_manifest["conflicting_sources_omitted"] = []
    mpath.write_text(json.dumps(empty_manifest), encoding="utf-8")
    ver_empty = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_empty["ok"] is False
    assert "manifest_files_empty" in ver_empty["manifest_errors"]
    conn.close()


def test_verify_rejects_missing_single_source_and_manifest_tampering(monkeypatch, tmp_path: Path):
    conn, db, root, dest = _setup_migration_fixture(monkeypatch, tmp_path)
    mpath = root / MANIFEST_FILENAME
    orig_manifest = json.loads(mpath.read_text(encoding="utf-8"))

    # Missing single source (destination still present).
    saved_profile = (root / "profile.md").read_bytes()
    (root / "profile.md").unlink()
    ver_src = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_src["ok"] is False
    assert ver_src["missing_sources"] == ["profile.md"]
    (root / "profile.md").write_bytes(saved_profile)

    # Tampered byte count / status / hash.
    for mut_key, mut_val in (("bytes", 999999), ("status", "would_copy"), ("sha256", "0" * 64)):
        bad = json.loads(json.dumps(orig_manifest))
        for entry in bad["files"]:
            if entry["rel_path"] == "profile.md":
                entry[mut_key] = mut_val
        mpath.write_text(json.dumps(bad), encoding="utf-8")
        ver_mut = verify_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
        )
        assert ver_mut["ok"] is False
        assert "profile.md" in ver_mut["mismatches"]

    # Duplicate manifest entry.
    dup = json.loads(json.dumps(orig_manifest))
    dup["files"].append(dict(dup["files"][0]))
    mpath.write_text(json.dumps(dup), encoding="utf-8")
    ver_dup = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_dup["ok"] is False
    assert "manifest_file_duplicate:profile.md" in ver_dup["manifest_errors"]

    # Sanitized manifest with drop_conflicting_sources flipped off.
    no_drop = json.loads(json.dumps(orig_manifest))
    no_drop["drop_conflicting_sources"] = False
    mpath.write_text(json.dumps(no_drop), encoding="utf-8")
    ver_flag = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_flag["ok"] is False
    assert "manifest_sanitized_without_drop_flag" in ver_flag["manifest_errors"]

    # Missing omission audit entry for sanitized file.
    no_om = json.loads(json.dumps(orig_manifest))
    no_om["omissions"] = [o for o in no_om["omissions"] if o["rel_path"] != "timeline.json"]
    mpath.write_text(json.dumps(no_om), encoding="utf-8")
    ver_om = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver_om["ok"] is False
    assert "manifest_omissions_mismatch" in ver_om["manifest_errors"]

    # Untouched manifest passes.
    mpath.write_text(json.dumps(orig_manifest), encoding="utf-8")
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True
    conn.close()


def test_verify_allows_drop_flag_on_clean_root_with_zero_conflicts(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = sqlite3.connect(str(tmp_path / "clean.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);
        INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', 'rel-owner');
        """
    )
    db = _VerifyTestDB(conn)
    conn.execute(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """
    )
    conn.commit()
    root = tmp_path / "agent"
    root.mkdir()
    (root / "profile.md").write_text("Clean conversation#1.\n", encoding="utf-8")
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert res["status"] == "complete"
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True
    conn.close()


def _run_prov(conn: sqlite3.Connection, handle: str) -> dict:
    raw = f"Ref {handle}.\n".encode("utf-8")
    snap = LegacyFileSnapshot("profile.md", Path("profile.md"), raw, sha256_bytes(raw), len(raw))
    return _verify_source_provenance(
        conn, [snap], instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )


def _create_source_table(
    conn: sqlite3.Connection, table: str, cols: list[tuple[str, str]], row: dict
) -> None:
    extra_cols = list(cols)
    insert_row = dict(row)
    if table == "consciousness_loop_phase_results":
        extra_cols.append(("source_refs", '["conversation#1"]'))
        insert_row["source_refs"] = '["conversation#1"]'
        conn.execute(
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT)"
        )
        conn.execute(
            "INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', 'rel-owner')"
        )
    col_defs = ", ".join(["id INTEGER PRIMARY KEY"] + [f"{c} TEXT" for c, _ in extra_cols])
    conn.execute(f"CREATE TABLE {table} ({col_defs})")
    names = ["id"] + list(insert_row.keys())
    vals = [1] + [insert_row[k] for k in insert_row]
    placeholders = ", ".join("?" for _ in names)
    conn.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({placeholders})", vals)
    conn.commit()


@pytest.mark.parametrize("kind", sorted(_SOURCE_TABLE_MAP))
def test_provenance_scope_matrix_all_source_kinds(kind: str):
    table, user_col, inst_col, rel_col = _SOURCE_TABLE_MAP[kind]
    declared = [
        (user_col, "admin-main", "user_column_missing", "user_id_empty"),
        (inst_col, "jung_v1", "instance_column_missing", "instance_empty"),
        (rel_col, "rel-owner", "relation_column_missing", "relation_id_empty"),
    ]
    active = [(c, exp, miss, emp) for c, exp, miss, emp in declared if c]
    full_row = {c: exp for c, exp, _, _ in active}

    # 1. Exact full match -> verified, not legacy null.
    conn = sqlite3.connect(":memory:")
    _create_source_table(conn, table, [(c, exp) for c, exp, _, _ in active], full_row)
    res = _run_prov(conn, f"{kind}#1")
    assert res["matched"] == 1
    assert res["unverified_rows"] == []
    assert res["legacy_null_rows"] == []
    assert res["conflicts"] == []
    conn.close()

    # 2. Missing each declared scope column -> unverified with exact reason.
    for col, _, miss_reason, _ in active:
        conn = sqlite3.connect(":memory:")
        kept = [(c, exp) for c, exp, _, _ in active if c != col]
        _create_source_table(conn, table, kept, {c: exp for c, exp in kept})
        res = _run_prov(conn, f"{kind}#1")
        assert res["matched"] == 0, f"{kind} should not verify without {col}"
        assert any(i["reason"] == miss_reason for i in res["unverified_rows"]), (kind, col, res)
        conn.close()

    # 3. Empty/whitespace value on every declared scope column -> unverified.
    for col, _, _, emp_reason in active:
        conn = sqlite3.connect(":memory:")
        bad_row = dict(full_row)
        bad_row[col] = "   "
        _create_source_table(conn, table, [(c, exp) for c, exp, _, _ in active], bad_row)
        res = _run_prov(conn, f"{kind}#1")
        assert res["matched"] == 0, f"{kind} should not verify with empty {col}"
        assert any(i["reason"] == emp_reason for i in res["unverified_rows"]), (kind, col, res)
        conn.close()

    # 4. SQL NULL: allowed ONLY on Relation column; forbidden on user_id and agent_instance.
    for col, _, _, emp_reason in active:
        conn = sqlite3.connect(":memory:")
        null_row = dict(full_row)
        null_row[col] = None
        _create_source_table(conn, table, [(c, exp) for c, exp, _, _ in active], null_row)
        res = _run_prov(conn, f"{kind}#1")
        if col in ("relation_id", "origin_relation_id"):
            assert res["matched"] == 1
            assert res["legacy_null_rows"] == [f"{kind}#1"]
            assert res["unverified_rows"] == []
        else:
            assert res["matched"] == 0, f"{kind} must reject NULL {col}"
            assert any(i["reason"] == emp_reason for i in res["unverified_rows"]), (kind, col, res)
        conn.close()

    # 5. Mismatch on any scope column -> conflict (even if Relation is missing/NULL).
    for col, _, _, _ in active:
        conn = sqlite3.connect(":memory:")
        conflict_row = dict(full_row)
        conflict_row[col] = "other-scope-value"
        _create_source_table(conn, table, [(c, exp) for c, exp, _, _ in active], conflict_row)
        res = _run_prov(conn, f"{kind}#1")
        assert res["matched"] == 0
        assert len(res["conflicts"]) == 1
        assert res["conflicts"][0]["source"] == f"{kind}#1"
        conn.close()


def test_missing_instance_or_relation_column_blocks_apply_and_marks_dry_run(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    for case, schema_sql, expected_gap in (
        (
            "no_inst_col",
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, relation_id TEXT);"
            "INSERT INTO conversations VALUES (1, 'admin-main', 'rel-owner');",
            "instance_column_missing:conversation#1",
        ),
        (
            "no_rel_col",
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT);"
            "INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1');",
            "relation_column_missing:conversation#1",
        ),
        (
            "null_inst",
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);"
            "INSERT INTO conversations VALUES (1, 'admin-main', NULL, 'rel-owner');",
            "instance_empty:conversation#1",
        ),
        (
            "empty_rel",
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);"
            "INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', '');",
            "relation_id_empty:conversation#1",
        ),
    ):
        conn = sqlite3.connect(str(tmp_path / f"{case}.sqlite"))
        conn.row_factory = sqlite3.Row
        conn.executescript(schema_sql)
        db = _VerifyTestDB(conn)
        conn.execute(
            """
            INSERT INTO agent_relations (
                relation_id, agent_instance, participant_user_id, relation_type,
                status, consent_status, created_at, updated_at
            ) VALUES ('rel-owner', 'jung_v1', 'admin-main', 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
            """
        )
        conn.commit()
        root = tmp_path / f"root_{case}"
        root.mkdir()
        (root / "profile.md").write_text("Ref conversation#1.\n", encoding="utf-8")

        dry = migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main", apply=False
        )
        assert dry["status"] == "unverified"
        for drop in (False, True):
            with pytest.raises(ValueError, match=f"legacy_diary_source_provenance_unverified:.*{expected_gap}"):
                migrate_legacy_agent_diary(
                    db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                    apply=True, confirm_legacy_owner=True, drop_conflicting_sources=drop,
                )
            assert not (root / MANIFEST_FILENAME).exists()
            assert not (root / "instances").exists()
        conn.close()
