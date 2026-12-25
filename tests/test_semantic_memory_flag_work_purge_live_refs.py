"""Regression tests for uncomparable live Work attachment references (PR #207).

Verifies that ANY live ``work_project_attachments.stored_path`` that cannot be
safely canonicalized without guessing ``cwd`` — relative paths, ``..``
traversal, whitespace/null bytes, symlink loops, or unresolvable paths — blocks
physical deletion (``status='ambiguous_live_ref'``, ``clean=False``) in both
``purge_work_for_relation_with_report`` (and ``delete_user_with_report``) and
``cleanup_expired_attachments``, as well as ``reconcile_attachment_files``
orphan removal. Also checks cross-process write serialization under the lock.
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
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


def _setup_volume_file(monkeypatch, tmp_path: Path, name: str = "compartilhado.pdf") -> Path:
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    att_dir = volume / "work_attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    target = att_dir / name
    target.write_bytes(b"dados-compartilhados")
    return target


def test_purge_and_delete_user_block_when_other_relation_has_relative_ref_after_cwd_change(
    monkeypatch, tmp_path
):
    """Reproduced bug: rel-1 stores an absolute path and rel-2 stores a
    historical relative path recorded under another cwd. After changing cwd,
    rel-1 purge/delete MUST block removal instead of resolving rel-2 against
    the current cwd."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    orig_cwd = tmp_path / "orig_cwd"
    other_cwd = tmp_path / "other_cwd"
    (orig_cwd / "data" / "work_attachments").mkdir(parents=True)
    other_cwd.mkdir(parents=True)
    shared = _setup_volume_file(monkeypatch, tmp_path, "shared.pdf")
    rel_stored = "data/work_attachments/shared.pdf"

    monkeypatch.chdir(other_cwd)

    conn = _make_full_scoped_erase_conn(tmp_path / "rel_live_ref.sqlite")
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO users (user_id, user_name, platform) VALUES ('u2', 'Bob', 'telegram')"
    )
    conn.execute(
        "INSERT INTO agent_relations"
        " (relation_id, agent_instance, participant_user_id, status, consent_status)"
        " VALUES ('rel-u2-v1', 'jung_v1', 'u2', 'active', 'granted')"
    )
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-u1-v1', 'shared.pdf', ?, 'texto u1')",
        (str(shared.resolve()),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (2, 'rel-u2-v1', 'shared.pdf', ?, 'texto u2')",
        (rel_stored,),
    )
    conn.commit()

    store = {"relation:rel-u1-v1": 1, "relation:rel-u2-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)
    rep = db.delete_user_with_report("u1", users_root=tmp_path / "users_rel")

    try:
        assert rep["clean"] is False
        assert rep["files_clean"] is False
        assert rep["sqlite_clean"] is False
        assert shared.exists(), "arquivo nao pode ser apagado com ref relativa viva"
        assert db.get_user("u1") is not None
        assert db.get_user("u2") is not None
        u1_row = conn.execute(
            "SELECT stored_path FROM work_project_attachments WHERE origin_relation_id = 'rel-u1-v1'"
        ).fetchone()
        u2_row = conn.execute(
            "SELECT stored_path FROM work_project_attachments WHERE origin_relation_id = 'rel-u2-v1'"
        ).fetchone()
        assert u1_row["stored_path"] == str(shared.resolve())
        assert u2_row["stored_path"] == rel_stored
        assert any(
            item.get("scope") == "work_attachments"
            and item.get("files_ambiguous_live_ref") == 1
            and item.get("files_unverified") == 1
            and item["files"][0]["status"] == "ambiguous_live_ref"
            and "data/work_attachments/shared.pdf" not in str(item["files"][0])
            for item in rep["files_remaining"]
        )
    finally:
        conn.close()


def test_cleanup_expired_blocks_when_active_row_has_relative_ref_after_cwd_change(
    monkeypatch, tmp_path
):
    """Expired cleanup must block removing an absolute file when another live
    (non-expired) row carries a relative path whose origin cannot be proven."""
    from work.retention import cleanup_expired_attachments

    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)
    shared = _setup_volume_file(monkeypatch, tmp_path, "expirado_vs_relativo.pdf")

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text, expires_at)"
        " VALUES (1, 'rel-1', 'exp.pdf', ?, 'velho', '2000-01-01 00:00:00')",
        (str(shared.resolve()),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text, expires_at)"
        " VALUES (2, 'rel-2', 'exp.pdf', 'data/work_attachments/expirado_vs_relativo.pdf', 'ativo', '2099-01-01 00:00:00')"
    )
    conn.commit()

    report = cleanup_expired_attachments(conn, apply=True)
    assert report["files_clean"] is False
    assert report["removed_files"] == 0
    assert report["deleted_rows"] == 0
    assert report["preserved_rows"] == 1
    assert report["files_ambiguous_live_ref"] == 1
    assert report["files_unverified"] == 1
    assert report["files"][0]["status"] == "ambiguous_live_ref"
    assert shared.exists()
    assert conn.execute("SELECT COUNT(*) FROM work_project_attachments").fetchone()[0] == 2
    conn.close()


def test_same_batch_absolute_and_relative_blocks_both_in_purge_and_cleanup(
    monkeypatch, tmp_path
):
    """If the target batch itself contains both an absolute path and a
    relative path (same Relation or both expired), deleting the absolute file
    would risk leaving the preserved relative row dangling."""
    from work.retention import (
        cleanup_expired_attachments,
        purge_is_clean,
        purge_work_for_relation_with_report,
        verify_work_purge,
    )

    shared = _setup_volume_file(monkeypatch, tmp_path, "mesmo_lote.pdf")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text, expires_at)"
        " VALUES (1, 'rel-1', 'a.pdf', ?, 'abs', '2000-01-01 00:00:00')",
        (str(shared.resolve()),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text, expires_at)"
        " VALUES (1, 'rel-1', 'b.pdf', 'data/work_attachments/mesmo_lote.pdf', 'rel', '2000-01-01 00:00:00')"
    )
    conn.commit()

    cleanup = cleanup_expired_attachments(conn, apply=True)
    assert cleanup["files_clean"] is False
    assert cleanup["removed_files"] == 0
    assert cleanup["deleted_rows"] == 0
    assert cleanup["preserved_rows"] == 2
    assert cleanup["files_ambiguous_live_ref"] == 1
    assert shared.exists()

    purge = purge_work_for_relation_with_report(conn, "rel-1")
    assert purge["files_clean"] is False
    assert purge["files_removed"] == 0
    assert purge["files_ambiguous_live_ref"] == 1
    assert purge["files_relative_path"] == 1
    assert shared.exists()
    assert not purge_is_clean(verify_work_purge(conn, "rel-1"))
    conn.close()


def test_other_uncomparable_live_refs_block_deletion(monkeypatch, tmp_path):
    """Absolute traversal ('..'), symlink loops, whitespace-only, null-byte,
    and PermissionError-unresolvable live references must all block deletion."""
    from work.retention import purge_work_for_relation_with_report

    shared = _setup_volume_file(monkeypatch, tmp_path, "alvo.pdf")
    att_dir = shared.parent
    loop_a = att_dir / "loop_a.pdf"
    loop_b = att_dir / "loop_b.pdf"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    traversal_abs = str(att_dir / "sub" / ".." / "alvo.pdf")
    unresolvable_abs = str(att_dir / "nao_resolvivel.pdf")

    cases = [
        ("traversal_abs", traversal_abs),
        ("symlink_loop", str(loop_a)),
        ("whitespace", "   "),
        ("null_byte", f"{att_dir}/bad\x00.pdf"),
        ("permission_error", unresolvable_abs),
    ]

    real_resolve = Path.resolve

    def _deny_resolve(self, *args, **kwargs):
        if str(self) == unresolvable_abs:
            raise PermissionError("sem permissao de resolve")
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _deny_resolve)

    for label, live_ref in cases:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _ensure_work_attachment_tables(conn)
        conn.execute(
            "INSERT INTO work_project_attachments"
            " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
            " VALUES (1, 'rel-1', 'alvo.pdf', ?, 'texto 1')",
            (str(real_resolve(shared)),),
        )
        conn.execute(
            "INSERT INTO work_project_attachments"
            " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
            " VALUES (2, 'rel-2', 'other.pdf', ?, 'texto 2')",
            (live_ref,),
        )
        conn.commit()
        rep = purge_work_for_relation_with_report(conn, "rel-1")
        assert rep["files_clean"] is False, label
        assert rep["files_removed"] == 0, label
        assert rep["files_ambiguous_live_ref"] == 1, label
        assert rep["files"][0]["status"] == "ambiguous_live_ref", label
        assert shared.exists(), label
        conn.close()


def test_cross_process_lock_blocks_concurrent_writer_and_sees_committed_relative_ref(
    monkeypatch, tmp_path
):
    """Two-process test:
    (a) While Process A holds immediate_sqlite_write_lock (covering live-ref
        check + unlink), Process B cannot insert a row into SQLite.
    (b) Once Process B commits a relative ref before Process A runs purge,
        Process A sees it under the lock and blocks deletion."""
    from work.attachments import immediate_sqlite_write_lock
    from work.retention import purge_work_for_relation_with_report

    shared = _setup_volume_file(monkeypatch, tmp_path, "concorrente.pdf")
    db_path = tmp_path / "cross_proc.sqlite"
    conn = sqlite3.connect(str(db_path), timeout=2.0)
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'concorrente.pdf', ?, 'texto 1')",
        (str(shared.resolve()),),
    )
    conn.commit()

    writer_script = (
        "import sqlite3, sys; "
        "c = sqlite3.connect(sys.argv[1], timeout=0.25); "
        "c.execute(\"INSERT INTO work_project_attachments "
        "(project_id, origin_relation_id, filename, stored_path, extracted_text) "
        "VALUES (2, 'rel-2', 'concorrente.pdf', ?, 'texto 2')\", (sys.argv[2],)); "
        "c.commit(); c.close()"
    )
    rel_ref = "data/work_attachments/concorrente.pdf"

    # (a) Lock held by Process A blocks Process B's insert.
    with immediate_sqlite_write_lock(conn):
        proc_blocked = subprocess.run(
            [sys.executable, "-c", writer_script, str(db_path), rel_ref],
            capture_output=True,
            text=True,
        )
        assert proc_blocked.returncode != 0
        assert "locked" in (proc_blocked.stderr + proc_blocked.stdout).lower()

    # (b) After Process B commits the relative ref, purge blocks removal cleanly.
    proc_ok = subprocess.run(
        [sys.executable, "-c", writer_script, str(db_path), rel_ref],
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0

    rep = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep["files_clean"] is False
    assert rep["files_removed"] == 0
    assert rep["files_ambiguous_live_ref"] == 1
    assert shared.exists()
    conn.close()

    # (c) Verify purge itself holds the SQLite write lock across live-ref check and unlink.
    clean_shared = _setup_volume_file(monkeypatch, tmp_path, "lock_durante_unlink.pdf")
    lock_db_path = tmp_path / "cross_proc_unlink.sqlite"
    lock_conn = sqlite3.connect(str(lock_db_path), timeout=2.0)
    lock_conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(lock_conn)
    lock_conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-lock', 'lock_durante_unlink.pdf', ?, 'texto')",
        (str(clean_shared.resolve()),),
    )
    lock_conn.commit()
    real_unlink = Path.unlink
    probe_result = {}

    def _probe_writer_during_unlink(self, *args, **kwargs):
        if self.resolve() == clean_shared.resolve():
            probe = subprocess.run(
                [sys.executable, "-c", writer_script, str(lock_db_path), rel_ref],
                capture_output=True,
                text=True,
            )
            probe_result["rc"] = probe.returncode
            probe_result["out"] = probe.stderr + probe.stdout
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _probe_writer_during_unlink)
    lock_rep = purge_work_for_relation_with_report(lock_conn, "rel-lock")
    assert lock_rep["files_clean"] is True
    assert probe_result["rc"] != 0
    assert "locked" in probe_result["out"].lower()
    assert not clean_shared.exists()
    lock_conn.close()


def test_reconcile_refuses_orphan_deletion_with_uncomparable_live_ref(
    monkeypatch, tmp_path
):
    """reconcile_attachment_files(apply=True) must not unlink apparent orphans
    while an uncomparable live reference exists in the table."""
    from work.retention import reconcile_attachment_files

    target = _setup_volume_file(monkeypatch, tmp_path, "possivel_ativo.pdf")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'possivel_ativo.pdf', 'data/work_attachments/possivel_ativo.pdf', 'texto')"
    )
    conn.commit()

    rep = reconcile_attachment_files(conn, apply=True)
    assert rep["removed_orphans"] == 0
    assert rep["ambiguous_live_refs"] == 1
    assert target.exists()
    conn.close()


def test_absolute_plus_absolute_shared_remains_retained_and_clean(monkeypatch, tmp_path):
    """Regression guard: two comparable absolute refs still yield
    retained_live_ref with files_clean=True and keep the shared file."""
    from work.retention import purge_work_for_relation_with_report

    shared = _setup_volume_file(monkeypatch, tmp_path, "abs_abs.pdf")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'abs_abs.pdf', ?, 'texto 1')",
        (str(shared.resolve()),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments"
        " (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (2, 'rel-2', 'abs_abs.pdf', ?, 'texto 2')",
        (str(shared.resolve()),),
    )
    conn.commit()

    rep = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep["files_clean"] is True
    assert rep["files_retained"] == 1
    assert rep["files_ambiguous_live_ref"] == 0
    assert rep["files"][0]["status"] == "retained_live_ref"
    assert shared.exists()
    conn.close()
