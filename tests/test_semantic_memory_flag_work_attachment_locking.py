"""Regression tests for SQLite write-lock promotion and atomic upload (PR #207).

Verifies that:
- When a deferred SQLite transaction is already open, ``immediate_sqlite_write_lock``
  promotes it to a real write lock BEFORE acquiring ``ATTACHMENT_FILE_LOCK`` and
  BEFORE touching any file on disk (never deadlocking against a concurrent purge
  on another connection).
- Failed promotion (lock held by purge or stale WAL snapshot) raises cleanly
  without overwriting existing files or leaving temp artifacts.
- Failed ``INSERT``, ``os.replace``, or ``commit()`` preserves/restores the
  existing file and leaves no dangling DB row or temp/backup files.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest


def _make_engine_db(db_path: Path, *, timeout: float = 0.25, wal: bool = False):
    from core.db.schema import SchemaDatabaseMixin
    from work.engine import WorkEngine
    from work.tenancy import WorkTenancyDatabaseMixin

    class _DB(SchemaDatabaseMixin, WorkTenancyDatabaseMixin):
        def __init__(self, path: Path):
            self.conn = sqlite3.connect(
                str(path), timeout=timeout, check_same_thread=False
            )
            self.conn.row_factory = sqlite3.Row
            self._lock = threading.Lock()
            if wal:
                self.conn.execute("PRAGMA journal_mode=WAL")
            self._init_sqlite_schema()

        def get_agent_relation(self, rid):
            return {"relation_id": rid, "org_id": "org-1"} if rid == "rel-1" else None

    db = _DB(db_path)
    engine = WorkEngine.__new__(WorkEngine)
    engine.db = db
    engine.admin_user_id = "admin"
    return db, engine


def _seed_project(db, engine) -> int:
    project = engine.create_project(name="Projeto lock")
    db.conn.execute(
        "UPDATE work_projects SET origin_relation_id = 'rel-1', org_id = 'org-1',"
        " origin_class = 'relation_scoped' WHERE id = ?",
        (project["id"],),
    )
    db.conn.commit()
    return int(project["id"])


def _tmp_artifacts(att_dir: Path) -> list:
    return [
        p.name
        for p in att_dir.iterdir()
        if p.name.startswith((".tmp_", ".bak_")) or ".bak" in p.name
    ]


def test_deferred_txn_upload_vs_concurrent_purge_never_deadlocks_or_overwrites(
    monkeypatch, tmp_path
):
    """Two connections, no deadlock, short timeout:
    - conn_purge acquires write lock and runs purge_work_for_relation_with_report
      while paused inside unlink (after acquiring SQLite lock, holding
      ATTACHMENT_FILE_LOCK).
    - conn_upload already has an open deferred transaction (BEGIN + SELECT).
    - save_project_attachment MUST fail at write-lock promotion BEFORE
      acquiring ATTACHMENT_FILE_LOCK or touching the existing file."""
    from work.retention import purge_work_for_relation_with_report

    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db_path = tmp_path / "deferred_vs_purge.sqlite"
    db_upload, engine = _make_engine_db(db_path, timeout=0.2, wal=True)
    project_id = _seed_project(db_upload, engine)

    # Keep contrato.pdf on a different project/relation (rel-2) so purging rel-1
    # deletes outro.pdf while contrato.pdf must stay intact (never overwritten).
    other_project = engine.create_project(name="Projeto lock rel-2")
    other_project_id = int(other_project["id"])
    db_upload.conn.execute(
        "UPDATE work_projects SET origin_relation_id = 'rel-2', org_id = 'org-1',"
        " origin_class = 'relation_scoped' WHERE id = ?",
        (other_project_id,),
    )
    db_upload.conn.commit()

    first = engine.save_project_attachment(
        project_id=other_project_id,
        filename="contrato.pdf",
        content=b"versao-original",
        uploaded_by="admin",
        extract_text=False,
    )
    stored_path = Path(first["stored_path"])
    assert stored_path.read_bytes() == b"versao-original"

    # Keep another file referenced by rel-1 so purge exercises the locked unlink path.
    other = engine.save_project_attachment(
        project_id=project_id,
        filename="outro.pdf",
        content=b"outro",
        uploaded_by="admin",
        extract_text=False,
    )
    other_path = Path(other["stored_path"])

    # Open a second connection for purge.
    purge_conn = sqlite3.connect(str(db_path), timeout=0.2, check_same_thread=False)
    purge_conn.row_factory = sqlite3.Row

    # Put upload connection into an explicit deferred transaction (no write lock yet).
    orig_iso = db_upload.conn.isolation_level
    db_upload.conn.isolation_level = None
    db_upload.conn.execute("BEGIN")
    db_upload.conn.execute("SELECT id FROM work_projects WHERE id = ?", (project_id,)).fetchall()
    assert db_upload.conn.in_transaction

    entered_unlink = threading.Event()
    allow_unlink = threading.Event()
    purge_box = {}
    real_unlink = Path.unlink

    def _paused_unlink(self, *args, **kwargs):
        if self.resolve() == other_path.resolve():
            entered_unlink.set()
            allow_unlink.wait(timeout=2.0)
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _paused_unlink)

    def _run_purge():
        try:
            purge_box["rep"] = purge_work_for_relation_with_report(purge_conn, "rel-1")
        except BaseException as exc:
            purge_box["exc"] = exc

    t = threading.Thread(target=_run_purge)
    t.start()
    try:
        assert entered_unlink.wait(timeout=2.0), "purge deveria alcancar unlink com lock"
        t0 = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            engine.save_project_attachment(
                project_id=other_project_id,
                filename="contrato.pdf",
                content=b"sobrescrita-indevida",
                uploaded_by="admin",
                extract_text=False,
            )
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5, "nao pode travar indefinidamente"
        assert stored_path.read_bytes() == b"versao-original"
        assert _tmp_artifacts(stored_path.parent) == []
        # Release purge while upload connection is still cleanly in its deferred txn.
        allow_unlink.set()
    finally:
        allow_unlink.set()
        t.join(timeout=3.0)
        if db_upload.conn.in_transaction:
            db_upload.conn.execute("ROLLBACK")
        db_upload.conn.isolation_level = orig_iso
        purge_conn.close()
        db_upload.conn.close()

    assert "exc" not in purge_box, purge_box.get("exc")
    assert purge_box["rep"]["files_clean"] is True


def test_deferred_txn_promotion_blocks_second_connection_purge(monkeypatch, tmp_path):
    """Once a deferred transaction is promoted via immediate_sqlite_write_lock,
    a second connection attempting purge gets 'database is locked' cleanly."""
    from work.attachments import immediate_sqlite_write_lock
    from work.retention import purge_work_for_relation_with_report

    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db_path = tmp_path / "promo_blocks.sqlite"
    db, engine = _make_engine_db(db_path, timeout=0.2)
    project_id = _seed_project(db, engine)
    att = engine.save_project_attachment(
        project_id=project_id,
        filename="ativo.pdf",
        content=b"protegido",
        uploaded_by="admin",
        extract_text=False,
    )
    target = Path(att["stored_path"])

    conn2 = sqlite3.connect(str(db_path), timeout=0.2)
    conn2.row_factory = sqlite3.Row
    db.conn.isolation_level = None
    db.conn.execute("BEGIN")
    db.conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()

    try:
        with immediate_sqlite_write_lock(db.conn):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                purge_work_for_relation_with_report(conn2, "rel-1")
            assert target.exists()
            assert target.read_bytes() == b"protegido"
    finally:
        if db.conn.in_transaction:
            db.conn.execute("ROLLBACK")
        conn2.close()
        db.conn.close()


def test_wal_stale_deferred_snapshot_refuses_upload_without_touching_file(
    monkeypatch, tmp_path
):
    """In WAL mode, a deferred SELECT followed by a commit on another
    connection causes promotion to fail BEFORE ATTACHMENT_FILE_LOCK or disk I/O."""
    from work import attachments

    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db_path = tmp_path / "wal_stale.sqlite"
    db, engine = _make_engine_db(db_path, timeout=0.2, wal=True)
    project_id = _seed_project(db, engine)
    att = engine.save_project_attachment(
        project_id=project_id,
        filename="wal.pdf",
        content=b"original-wal",
        uploaded_by="admin",
        extract_text=False,
    )
    stored_path = Path(att["stored_path"])

    # Open deferred snapshot on upload conn, then commit from a second conn.
    db.conn.isolation_level = None
    db.conn.execute("BEGIN")
    db.conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()

    writer = sqlite3.connect(str(db_path), timeout=0.2)
    writer.execute(
        "UPDATE work_projects SET name = 'Outro' WHERE id = ?", (project_id,)
    )
    writer.commit()
    writer.close()

    # Spy that ATTACHMENT_FILE_LOCK is never even entered when promotion fails.
    class _ForbiddenLock:
        def __enter__(self):
            raise AssertionError("nao deveria adquirir trava de arquivo sem lock SQLite")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(attachments, "ATTACHMENT_FILE_LOCK", _ForbiddenLock())
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            engine.save_project_attachment(
                project_id=project_id,
                filename="wal.pdf",
                content=b"stale-overwrite",
                uploaded_by="admin",
                extract_text=False,
            )
        assert stored_path.read_bytes() == b"original-wal"
        assert _tmp_artifacts(stored_path.parent) == []
    finally:
        if db.conn.in_transaction:
            db.conn.execute("ROLLBACK")
        db.conn.close()


def test_insert_failure_preserves_existing_file_and_cleans_temp(monkeypatch, tmp_path):
    """If the INSERT fails (e.g. DB error/trigger), existing stored_path is
    never overwritten and temp files are removed."""
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db, engine = _make_engine_db(tmp_path / "insert_fail.sqlite", timeout=0.2)
    project_id = _seed_project(db, engine)
    first = engine.save_project_attachment(
        project_id=project_id,
        filename="seguro.pdf",
        content=b"intacto",
        uploaded_by="admin",
        extract_text=False,
    )
    stored_path = Path(first["stored_path"])

    db.conn.execute(
        """
        CREATE TRIGGER block_second_attachment
        BEFORE INSERT ON work_project_attachments
        BEGIN
            SELECT RAISE(ABORT, 'insert_bloqueado');
        END
        """
    )
    db.conn.commit()

    try:
        with pytest.raises(sqlite3.IntegrityError, match="insert_bloqueado"):
            engine.save_project_attachment(
                project_id=project_id,
                filename="seguro.pdf",
                content=b"novo-nao-gravado",
                uploaded_by="admin",
                extract_text=False,
            )
        assert stored_path.read_bytes() == b"intacto"
        assert db.conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()[0] == 1
        assert _tmp_artifacts(stored_path.parent) == []
    finally:
        db.conn.close()


def test_replace_failure_rolls_back_insert_and_preserves_existing_file(
    monkeypatch, tmp_path
):
    """If os.replace fails after INSERT, the INSERT savepoint rolls back and
    existing stored_path stays untouched."""
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db, engine = _make_engine_db(tmp_path / "replace_fail.sqlite", timeout=0.2)
    project_id = _seed_project(db, engine)
    first = engine.save_project_attachment(
        project_id=project_id,
        filename="replace.pdf",
        content=b"antes-replace",
        uploaded_by="admin",
        extract_text=False,
    )
    stored_path = Path(first["stored_path"])

    real_replace = os.replace

    def _fail_replace(src, dst):
        if Path(dst).resolve() == stored_path.resolve():
            raise PermissionError("replace negado")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _fail_replace)
    try:
        with pytest.raises(PermissionError, match="replace negado"):
            engine.save_project_attachment(
                project_id=project_id,
                filename="replace.pdf",
                content=b"depois-replace",
                uploaded_by="admin",
                extract_text=False,
            )
        assert stored_path.read_bytes() == b"antes-replace"
        assert db.conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()[0] == 1
        assert _tmp_artifacts(stored_path.parent) == []
    finally:
        db.conn.close()


def _failing_commit_conn(real_conn):
    class _FailingCommitConn:
        def __getattr__(self, name):
            return getattr(real_conn, name)

        @property
        def isolation_level(self):
            return real_conn.isolation_level

        @isolation_level.setter
        def isolation_level(self, value):
            real_conn.isolation_level = value

        def commit(self):
            raise sqlite3.OperationalError("commit_falhou")

    return _FailingCommitConn()


def test_commit_failure_restores_existing_file_and_unlinks_new_file(
    monkeypatch, tmp_path
):
    """If commit() fails after os.replace, existing file is restored from
    backup and newly created file is removed."""
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db, engine = _make_engine_db(tmp_path / "commit_fail.sqlite", timeout=0.2)
    project_id = _seed_project(db, engine)
    first = engine.save_project_attachment(
        project_id=project_id,
        filename="commit.pdf",
        content=b"backup-original",
        uploaded_by="admin",
        extract_text=False,
    )
    stored_path = Path(first["stored_path"])
    real_conn = db.conn
    db.conn = _failing_commit_conn(real_conn)
    try:
        # Existing file restored on commit failure.
        with pytest.raises(sqlite3.OperationalError, match="commit_falhou"):
            engine.save_project_attachment(
                project_id=project_id,
                filename="commit.pdf",
                content=b"tentativa-nova",
                uploaded_by="admin",
                extract_text=False,
            )
        assert stored_path.read_bytes() == b"backup-original"
        assert _tmp_artifacts(stored_path.parent) == []

        # New file removed on commit failure.
        new_path = stored_path.parent / f"project{project_id}_novo.pdf"
        with pytest.raises(sqlite3.OperationalError, match="commit_falhou"):
            engine.save_project_attachment(
                project_id=project_id,
                filename="novo.pdf",
                content=b"sem-commit",
                uploaded_by="admin",
                extract_text=False,
            )
        assert not new_path.exists()
        assert _tmp_artifacts(stored_path.parent) == []
    finally:
        db.conn = real_conn
        real_conn.close()


def test_commit_failure_and_restore_failure_preserves_backup_and_reports_path(
    monkeypatch, tmp_path
):
    """If commit() fails AND restoring backup via os.replace also fails, the
    backup MUST stay intact next to stored_path with a predictable name and the
    raised error MUST explicitly report the restore failure and backup path."""
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    db, engine = _make_engine_db(tmp_path / "double_fail.sqlite", timeout=0.2)
    project_id = _seed_project(db, engine)
    first = engine.save_project_attachment(
        project_id=project_id,
        filename="dupla_falha.pdf",
        content=b"copia-unica-original",
        uploaded_by="admin",
        extract_text=False,
    )
    stored_path = Path(first["stored_path"])
    expected_backup = stored_path.with_name(f"{stored_path.name}.bak")
    real_conn = db.conn
    real_replace = os.replace

    def _fail_restore_replace(src, dst):
        if Path(src).resolve() == expected_backup.resolve():
            raise OSError("restore_negado")
        return real_replace(src, dst)

    db.conn = _failing_commit_conn(real_conn)
    monkeypatch.setattr(os, "replace", _fail_restore_replace)
    try:
        with pytest.raises(RuntimeError) as exc_info:
            engine.save_project_attachment(
                project_id=project_id,
                filename="dupla_falha.pdf",
                content=b"nova-sem-commit",
                uploaded_by="admin",
                extract_text=False,
            )
        msg = str(exc_info.value)
        assert "commit_falhou" in msg and "restore_negado" in msg and str(expected_backup) in msg
        assert isinstance(exc_info.value.__cause__, sqlite3.OperationalError)
        assert expected_backup.read_bytes() == b"copia-unica-original"
        # Normal overwrite after restoring cleans its own backup without clobbering the preserved one.
        monkeypatch.setattr(os, "replace", real_replace)
        db.conn = real_conn
        updated = engine.save_project_attachment(
            project_id=project_id,
            filename="dupla_falha.pdf",
            content=b"atualizado-ok",
            uploaded_by="admin",
            extract_text=False,
        )
        assert Path(updated["stored_path"]).read_bytes() == b"atualizado-ok"
        assert expected_backup.read_bytes() == b"copia-unica-original"
        assert not stored_path.with_name(f"{stored_path.name}.bak.1").exists()
    finally:
        db.conn = real_conn
        real_conn.close()
