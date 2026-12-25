"""Regression tests for fail-closed Work attachment purge statuses (PR #207).

Verifies that every unverifiable attachment status — ``outside_root``,
``missing``, ``relative_path``, path traversal (``..``), ``symlink_refused``
(leaf and intermediate symlink, targeting inside or outside allowed roots), and
unreadable/permission errors — marks ``files_clean=False`` / ``clean=False``,
never unlinks outside or through a symlink, preserves ``stored_path``, and
keeps global account rows intact until safely resolved.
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
            extracted_text TEXT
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


def _setup_volume(monkeypatch, tmp_path: Path) -> Path:
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    att_dir = volume / "work_attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    return att_dir


def _run_delete_with_attachment(monkeypatch, tmp_path: Path, stored_path: str, name: str):
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    users_root = tmp_path / f"users_{name}"
    conn = _make_full_scoped_erase_conn(tmp_path / f"{name}.sqlite")
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-u1-v1', 'doc.pdf', ?, 'texto privado')",
        (stored_path,),
    )
    conn.commit()

    store = {"relation:rel-u1-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)
    rep = db.delete_user_with_report("u1", users_root=users_root)
    return conn, db, rep


def test_delete_user_blocks_outside_root_and_preserves_file_and_account(
    monkeypatch, tmp_path
):
    """Historical attachment stored outside allowed roots must never be
    deleted, must keep stored_path, and must block account deletion."""
    _setup_volume(monkeypatch, tmp_path)
    external = tmp_path / "legacy_external" / "historico.pdf"
    external.parent.mkdir(parents=True)
    external.write_bytes(b"dados fora da raiz")

    conn, db, rep = _run_delete_with_attachment(
        monkeypatch, tmp_path, str(external), "outside_root"
    )
    try:
        assert rep["clean"] is False
        assert rep["files_clean"] is False
        assert rep["sqlite_clean"] is False
        assert external.exists(), "arquivo fora da raiz nunca pode ser apagado"
        row = conn.execute(
            "SELECT stored_path, filename, extracted_text FROM work_project_attachments"
        ).fetchone()
        assert row["stored_path"] == str(external)
        assert row["filename"] == ""
        assert row["extracted_text"] is None
        assert db.get_user("u1") is not None
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
            ).fetchone()[0]
            == 1
        )
        assert any(
            item.get("scope") == "work_attachments"
            and item.get("files_outside_root") == 1
            and item.get("files_unverified") == 1
            and item["files"][0]["status"] == "outside_root"
            for item in rep["files_remaining"]
        )
    finally:
        conn.close()


def test_delete_user_blocks_missing_attachment_and_preserves_account(
    monkeypatch, tmp_path
):
    """A missing attachment path (e.g. unmounted volume) cannot be treated as
    verified deletion: preserve stored_path and keep the account."""
    att_dir = _setup_volume(monkeypatch, tmp_path)
    missing = att_dir / "ausente.pdf"

    conn, db, rep = _run_delete_with_attachment(
        monkeypatch, tmp_path, str(missing), "missing"
    )
    try:
        assert rep["clean"] is False
        assert rep["files_clean"] is False
        assert rep["sqlite_clean"] is False
        row = conn.execute(
            "SELECT stored_path FROM work_project_attachments"
        ).fetchone()
        assert row["stored_path"] == str(missing)
        assert db.get_user("u1") is not None
        assert any(
            item.get("scope") == "work_attachments"
            and item.get("files_missing") == 1
            and item.get("files_unverified") == 1
            and item["files"][0]["status"] == "missing"
            for item in rep["files_remaining"]
        )
    finally:
        conn.close()


def test_delete_user_blocks_relative_and_traversal_paths(monkeypatch, tmp_path):
    """Relative paths and '..' traversal segments must fail closed without
    resolving against cwd or unlinking any target file."""
    att_dir = _setup_volume(monkeypatch, tmp_path)
    victim = att_dir / "victim.pdf"
    victim.write_bytes(b"intacto")
    traversal = str(att_dir / "sub" / ".." / "victim.pdf")

    for name, raw in (
        ("relative", "other_dir/victim.pdf"),
        ("traversal", traversal),
        ("fallback_traversal", "data/work_attachments/sub/../victim.pdf"),
        ("fallback_escape", "./data/work_attachments/../../outside.pdf"),
    ):
        conn, db, rep = _run_delete_with_attachment(monkeypatch, tmp_path, raw, name)
        try:
            assert rep["clean"] is False
            assert rep["files_clean"] is False
            assert rep["sqlite_clean"] is False
            assert victim.exists()
            row = conn.execute(
                "SELECT stored_path FROM work_project_attachments"
            ).fetchone()
            assert row["stored_path"] == raw
            assert db.get_user("u1") is not None
            assert any(
                item.get("scope") == "work_attachments"
                and item.get("files_relative_path") == 1
                and item.get("files_unverified") == 1
                and item["files"][0]["status"] == "relative_path"
                for item in rep["files_remaining"]
            )
        finally:
            conn.close()


def test_delete_user_refuses_symlinks_inside_or_outside_root(monkeypatch, tmp_path):
    """Leaf symlinks (targeting inside or outside allowed roots) and symlinked
    parent directories must never be followed or unlinked."""
    att_dir = _setup_volume(monkeypatch, tmp_path)
    outside_target = tmp_path / "outside_target.pdf"
    outside_target.write_bytes(b"externo")
    inside_target = att_dir / "inside_target.pdf"
    inside_target.write_bytes(b"interno")

    leaf_outside = att_dir / "link_outside.pdf"
    leaf_outside.symlink_to(outside_target)
    leaf_inside = att_dir / "link_inside.pdf"
    leaf_inside.symlink_to(inside_target)

    real_sub = tmp_path / "real_sub"
    real_sub.mkdir()
    sub_target = real_sub / "sub.pdf"
    sub_target.write_bytes(b"sub")
    sub_link = att_dir / "sub_link"
    sub_link.symlink_to(real_sub)
    via_parent_link = sub_link / "sub.pdf"

    for name, raw in (
        ("leaf_out", str(leaf_outside)),
        ("leaf_in", str(leaf_inside)),
        ("parent_link", str(via_parent_link)),
    ):
        conn, db, rep = _run_delete_with_attachment(monkeypatch, tmp_path, raw, name)
        try:
            assert rep["clean"] is False
            assert rep["files_clean"] is False
            assert rep["sqlite_clean"] is False
            assert outside_target.exists()
            assert inside_target.exists()
            assert sub_target.exists()
            assert leaf_outside.is_symlink()
            assert leaf_inside.is_symlink()
            assert sub_link.is_symlink()
            row = conn.execute(
                "SELECT stored_path FROM work_project_attachments"
            ).fetchone()
            assert row["stored_path"] == raw
            assert db.get_user("u1") is not None
            assert any(
                item.get("scope") == "work_attachments"
                and item.get("files_symlink_refused") == 1
                and item.get("files_unverified") == 1
                and item["files"][0]["status"] == "symlink_refused"
                for item in rep["files_remaining"]
            )
        finally:
            conn.close()


def test_purge_work_blocks_on_unreadable_lstat_error(monkeypatch, tmp_path):
    """Permission/unreadable error during path inspection must fail closed and
    preserve stored_path."""
    from work.retention import (
        purge_is_clean,
        purge_work_for_relation_with_report,
        verify_work_purge,
    )

    att_dir = _setup_volume(monkeypatch, tmp_path)
    target = att_dir / "ilegivel.pdf"
    target.write_bytes(b"privado")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'ilegivel.pdf', ?, 'texto')",
        (str(target),),
    )
    conn.commit()

    real_lstat = os.lstat

    def _deny_lstat(path, *args, **kwargs):
        if str(path) == str(target):
            raise PermissionError("sem leitura")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _deny_lstat)
    rep = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep["files_clean"] is False
    assert rep["files_failed"] == 1
    assert rep["files_unverified"] == 1
    assert rep["files"][0]["status"] == "failed"
    assert rep["files"][0]["error"] == "PermissionError"
    assert target.exists()
    assert not purge_is_clean(verify_work_purge(conn, "rel-1"))
    conn.close()


def test_real_fallback_relative_upload_purge_and_expired_cleanup(monkeypatch, tmp_path):
    """Real save_project_attachment under fallback ./data/work_attachments
    (no RAILWAY_VOLUME_MOUNT_PATH and no /data) must be cleanly purged on
    account deletion and cleanly expired by cleanup_expired_attachments."""
    from core.db.schema import SchemaDatabaseMixin
    from work import retention
    from work.engine import WorkEngine
    from work.retention import cleanup_expired_attachments
    from work.tenancy import WorkTenancyDatabaseMixin

    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    # Simulate an install with neither RAILWAY_VOLUME_MOUNT_PATH nor /data.
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    real_exists = os.path.exists

    def _no_slash_data(path):
        if str(path) == "/data":
            return False
        return real_exists(path)

    monkeypatch.setattr(os.path, "exists", _no_slash_data)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(retention, "_data_root", lambda: tmp_path / "data")

    class _FullSchemaDB(SchemaDatabaseMixin, WorkTenancyDatabaseMixin, _EraseDB):
        def __init__(self, conn):
            super().__init__(conn, agent_instance="jung_v1", mem0=None)
            self._init_sqlite_schema()

    conn = sqlite3.connect(str(tmp_path / "fallback.sqlite"))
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
    project = work_engine.create_project(name="Projeto fallback")
    conn.execute(
        "UPDATE work_projects SET origin_relation_id = 'rel-u1-v1', org_id = 'org-1',"
        " origin_class = 'relation_scoped' WHERE id = ?",
        (project["id"],),
    )
    conn.commit()

    # 1) Expired attachment via real fallback upload -> removed & row deleted.
    expired = work_engine.save_project_attachment(
        project_id=project["id"],
        filename="expirado.pdf",
        content=b"velho",
        uploaded_by="admin",
        extract_text=False,
    )
    assert not Path(expired["stored_path"]).is_absolute()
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
    assert not (tmp_path / expired["stored_path"]).exists()

    # 2) Active attachment via real fallback upload -> purged on account delete.
    active = work_engine.save_project_attachment(
        project_id=project["id"],
        filename="ativo.pdf",
        content=b"atual",
        uploaded_by="admin",
        extract_text=False,
    )
    assert not Path(active["stored_path"]).is_absolute()
    store = {"relation:rel-u1-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )
    rep = db.delete_user_with_report("u1", users_root=tmp_path / "users_fallback")
    assert rep["clean"] is True
    assert rep["files_clean"] is True
    assert rep["sqlite_clean"] is True
    assert not (tmp_path / active["stored_path"]).exists()
    assert db.get_user("u1") is None
    conn.close()


def test_cleanup_expired_preserves_row_when_removal_fails(monkeypatch, tmp_path):
    """cleanup_expired_attachments must NOT delete the DB row when physical
    removal fails (PermissionError) or is unverifiable (outside_root)."""
    from work.retention import cleanup_expired_attachments

    att_dir = _setup_volume(monkeypatch, tmp_path)
    locked = att_dir / "locked.pdf"
    locked.write_bytes(b"travado")
    outside = tmp_path / "external" / "ext.pdf"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"externo")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE work_project_attachments ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, stored_path TEXT, expires_at TEXT)"
    )
    conn.execute(
        "INSERT INTO work_project_attachments (stored_path, expires_at) VALUES (?, '2000-01-01 00:00:00')",
        (str(locked),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments (stored_path, expires_at) VALUES (?, '2000-01-01 00:00:00')",
        (str(outside),),
    )
    conn.commit()

    real_unlink = Path.unlink

    def _deny_locked(self, *args, **kwargs):
        if self.resolve() == locked.resolve():
            raise PermissionError("negado")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _deny_locked)
    report = cleanup_expired_attachments(conn, apply=True)
    assert report["files_clean"] is False
    assert report["removed_files"] == 0
    assert report["deleted_rows"] == 0
    assert report["preserved_rows"] == 2
    assert report["files_failed"] == 1
    assert report["files_unverified"] == 2
    assert locked.exists()
    assert outside.exists()
    assert conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()[0] == 2

    # Retry once permission is restored: only locked.pdf row is deleted; outside stays preserved.
    monkeypatch.setattr(Path, "unlink", real_unlink)
    retry = cleanup_expired_attachments(conn, apply=True)
    assert retry["files_clean"] is False
    assert retry["removed_files"] == 1
    assert retry["deleted_rows"] == 1
    assert retry["preserved_rows"] == 1
    assert not locked.exists()
    assert outside.exists()
    remaining = conn.execute("SELECT stored_path FROM work_project_attachments").fetchall()
    assert [r["stored_path"] for r in remaining] == [str(outside)]
    conn.close()


def test_fallback_relative_symlink_is_refused(monkeypatch, tmp_path):
    """A symlink inside data/work_attachments must still be refused even when
    referenced via the app fallback relative path."""
    from work import retention
    from work.retention import purge_is_clean, purge_work_for_relation_with_report, verify_work_purge

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(retention, "_data_root", lambda: tmp_path / "data")
    att_dir = tmp_path / "data" / "work_attachments"
    att_dir.mkdir(parents=True)
    outside = tmp_path / "segredo_externo.pdf"
    outside.write_bytes(b"nao tocar")
    link = att_dir / "link.pdf"
    link.symlink_to(outside)

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'link.pdf', 'data/work_attachments/link.pdf', 'texto')"
    )
    conn.commit()

    rep = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep["files_clean"] is False
    assert rep["files_symlink_refused"] == 1
    assert outside.exists()
    assert link.is_symlink()
    assert not purge_is_clean(verify_work_purge(conn, "rel-1"))
    conn.close()
