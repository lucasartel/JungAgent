"""Regression tests for relative Work attachment paths and cwd mismatch (PR #207).

Verifies that:
- New uploads under the local fallback (no RAILWAY_VOLUME_MOUNT_PATH and no
  /data) always persist a resolved absolute path anchored to the app directory,
  even when cwd differs from the code directory, and are cleanly purged on
  expired cleanup and account deletion.
- Historical relative stored_path entries are NEVER guessed/resolved against
  code dir or cwd: with different code dir and cwd holding same-named files,
  neither file is deleted, stored_path/rows/account are preserved, and
  files_clean/clean remain False.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from tests.semantic_memory_flag_review_support import (
    _EraseDB,
    _FakeVectorAdapter,
    _ensure_stub_modules,
    _make_full_scoped_erase_conn,
)


def _ensure_work_attachment_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS work_project_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER,
            origin_relation_id TEXT,
            filename TEXT NOT NULL,
            stored_path TEXT NOT NULL,
            extracted_text TEXT,
            expires_at TEXT
        );
        CREATE TABLE IF NOT EXISTS work_experience_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            origin_relation_id TEXT,
            summary TEXT,
            metadata_json TEXT,
            event_key TEXT UNIQUE,
            event_type TEXT,
            source_kind TEXT,
            agent_instance TEXT
        );
        """
    )
    conn.commit()


def _simulate_local_fallback_env(monkeypatch) -> None:
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    real_exists = os.path.exists

    def _no_slash_data(path):
        if str(path) == "/data":
            return False
        return real_exists(path)

    monkeypatch.setattr(os.path, "exists", _no_slash_data)


def test_historical_relative_path_never_deletes_wrong_file_across_cwd_mismatch(
    monkeypatch, tmp_path
):
    """When code dir and runtime cwd both have data/work_attachments/same.pdf,
    a historical relative stored_path must be refused as unverified without
    touching either file and while preserving stored_path and the account."""
    from work import retention
    from work.retention import cleanup_expired_attachments

    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    code_dir = tmp_path / "code_dir"
    runtime_cwd = tmp_path / "runtime_cwd"
    code_att = code_dir / "data" / "work_attachments" / "mesmo_nome.pdf"
    cwd_att = runtime_cwd / "data" / "work_attachments" / "mesmo_nome.pdf"
    code_att.parent.mkdir(parents=True)
    cwd_att.parent.mkdir(parents=True)
    code_att.write_bytes(b"arquivo-do-codigo")
    cwd_att.write_bytes(b"arquivo-do-cwd")

    monkeypatch.setattr(retention, "_data_root", lambda: code_dir / "data")
    monkeypatch.chdir(runtime_cwd)

    conn = _make_full_scoped_erase_conn(tmp_path / "cwd_mismatch.sqlite")
    _ensure_work_attachment_tables(conn)
    rel_stored = "data/work_attachments/mesmo_nome.pdf"
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text, expires_at)"
        " VALUES (1, 'rel-u1-v1', 'mesmo_nome.pdf', ?, 'texto', '2000-01-01 00:00:00')",
        (rel_stored,),
    )
    conn.commit()

    # 1) Expired cleanup must refuse relative path and preserve the DB row.
    cleanup = cleanup_expired_attachments(conn, apply=True)
    assert cleanup["files_clean"] is False
    assert cleanup["removed_files"] == 0
    assert cleanup["deleted_rows"] == 0
    assert cleanup["preserved_rows"] == 1
    assert cleanup["files"][0]["status"] == "relative_path"
    assert code_att.read_bytes() == b"arquivo-do-codigo"
    assert cwd_att.read_bytes() == b"arquivo-do-cwd"
    assert conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()[0] == 1

    # 2) Account deletion must refuse relative path and preserve both files & account.
    store = {"relation:rel-u1-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)
    rep = db.delete_user_with_report("u1", users_root=tmp_path / "users_cwd")
    assert rep["clean"] is False
    assert rep["files_clean"] is False
    assert rep["sqlite_clean"] is False
    assert code_att.read_bytes() == b"arquivo-do-codigo"
    assert cwd_att.read_bytes() == b"arquivo-do-cwd"
    assert db.get_user("u1") is not None
    row = conn.execute("SELECT stored_path FROM work_project_attachments").fetchone()
    assert row["stored_path"] == rel_stored
    assert any(
        item.get("scope") == "work_attachments"
        and item.get("files_relative_path") == 1
        and item["files"][0]["status"] == "relative_path"
        for item in rep["files_remaining"]
    )
    conn.close()


def test_new_fallback_upload_saves_absolute_path_and_purges_cleanly(
    monkeypatch, tmp_path
):
    """New uploads without RAILWAY_VOLUME_MOUNT_PATH or /data must write a
    resolved absolute path anchored to the app directory even from a different
    cwd, and both expired cleanup and account deletion must succeed cleanly."""
    from core.db.schema import SchemaDatabaseMixin
    from work import attachments
    from work.engine import WorkEngine
    from work.retention import cleanup_expired_attachments
    from work.tenancy import WorkTenancyDatabaseMixin

    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    _simulate_local_fallback_env(monkeypatch)
    runtime_cwd = tmp_path / "other_cwd"
    runtime_cwd.mkdir()
    monkeypatch.chdir(runtime_cwd)

    expected_fallback_dir = (
        Path(attachments.__file__).resolve().parents[1] / "data" / "work_attachments"
    ).resolve()

    class _FullSchemaDB(SchemaDatabaseMixin, WorkTenancyDatabaseMixin, _EraseDB):
        def __init__(self, conn):
            super().__init__(conn, agent_instance="jung_v1", mem0=None)
            self._init_sqlite_schema()

    conn = sqlite3.connect(str(tmp_path / "abs_fallback.sqlite"))
    conn.row_factory = sqlite3.Row
    db = _FullSchemaDB(conn)
    db.get_agent_relation = lambda rid: (
        {"relation_id": rid, "org_id": "org-1"} if rid == "rel-u1-v1" else None
    )
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_organization_mapping (user_id TEXT, org_id TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            consent_status TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO users (user_id, user_name, platform) VALUES ('u1', 'Alice', 'telegram')"
    )
    conn.execute(
        "INSERT INTO user_organization_mapping (user_id, org_id, status) VALUES ('u1', 'org-1', 'active')"
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)"
        " VALUES ('rel-u1-v1', 'jung_v1', 'u1', 'active', 'granted')"
    )
    conn.commit()

    work_engine = WorkEngine.__new__(WorkEngine)
    work_engine.db = db
    work_engine.admin_user_id = "admin"
    project = work_engine.create_project(name="Projeto abs fallback")
    conn.execute(
        "UPDATE work_projects SET origin_relation_id = 'rel-u1-v1', org_id = 'org-1',"
        " origin_class = 'relation_scoped' WHERE id = ?",
        (project["id"],),
    )
    conn.commit()

    created_paths = []
    try:
        # 1) Expired upload from another cwd -> absolute path under app dir, cleanly expired.
        expired = work_engine.save_project_attachment(
            project_id=project["id"],
            filename="pr207_abs_expirado.pdf",
            content=b"velho",
            uploaded_by="admin",
            extract_text=False,
        )
        expired_path = Path(expired["stored_path"])
        created_paths.append(expired_path)
        assert expired_path.is_absolute()
        assert expired_path.parent == expected_fallback_dir
        assert not (runtime_cwd / "data" / "work_attachments").exists()

        conn.execute(
            "UPDATE work_project_attachments SET expires_at = '2000-01-01 00:00:00' WHERE id = ?",
            (expired["id"],),
        )
        conn.commit()
        cleanup = cleanup_expired_attachments(db, apply=True)
        assert cleanup["files_clean"] is True
        assert cleanup["removed_files"] == 1
        assert cleanup["deleted_rows"] == 1
        assert cleanup["preserved_rows"] == 0
        assert not expired_path.exists()

        # 2) Active upload from another cwd -> absolute path, cleanly purged on account delete.
        active = work_engine.save_project_attachment(
            project_id=project["id"],
            filename="pr207_abs_ativo.pdf",
            content=b"atual",
            uploaded_by="admin",
            extract_text=False,
        )
        active_path = Path(active["stored_path"])
        created_paths.append(active_path)
        assert active_path.is_absolute()
        assert active_path.parent == expected_fallback_dir

        store = {"relation:rel-u1-v1": 1, "u1": 0}
        monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
        monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
        monkeypatch.setattr(
            mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
        )
        rep = db.delete_user_with_report("u1", users_root=tmp_path / "users_abs")
        assert rep["clean"] is True
        assert rep["files_clean"] is True
        assert rep["sqlite_clean"] is True
        assert not active_path.exists()
        assert db.get_user("u1") is None
    finally:
        for p in created_paths:
            if p.exists():
                p.unlink()
        conn.close()


def test_historical_relative_variants_blocked_without_inference(monkeypatch, tmp_path):
    """Historical ./data/work_attachments/..., data/work_attachments/..., and
    traversal paths must all fail closed as relative_path on purge."""
    from work import retention
    from work.retention import (
        purge_is_clean,
        purge_work_for_relation_with_report,
        verify_work_purge,
    )

    monkeypatch.setattr(retention, "_data_root", lambda: tmp_path / "data")
    att_dir = tmp_path / "data" / "work_attachments"
    att_dir.mkdir(parents=True)
    existing = att_dir / "legacy.pdf"
    existing.write_bytes(b"historico")

    for raw in (
        "data/work_attachments/legacy.pdf",
        "./data/work_attachments/legacy.pdf",
        "data/work_attachments/sub/../legacy.pdf",
        "./data/work_attachments/../../outside.pdf",
    ):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _ensure_work_attachment_tables(conn)
        conn.execute(
            "INSERT INTO work_project_attachments"
            " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
            " VALUES (1, 'rel-1', 'legacy.pdf', ?, 'texto')",
            (raw,),
        )
        conn.commit()
        rep = purge_work_for_relation_with_report(conn, "rel-1")
        assert rep["files_clean"] is False
        assert rep["files_relative_path"] == 1
        assert rep["files"][0]["status"] == "relative_path"
        assert existing.exists()
        assert not purge_is_clean(verify_work_purge(conn, "rel-1"))
        conn.close()
