"""Regression tests for verifiable Work attachment purge and ref locking (PR #207)."""
from __future__ import annotations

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


def _setup_volume_attachment(monkeypatch, tmp_path: Path, name: str, content: bytes = b"conteudo") -> Path:
    volume = tmp_path / "volume"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(volume))
    att_dir = volume / "work_attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    target = att_dir / name
    target.write_bytes(content)
    return target


def test_delete_user_preserves_account_on_attachment_permission_error_and_allows_retry(
    monkeypatch, tmp_path
):
    """When unlink fails with PermissionError, delete_user_with_report must
    keep stored_path, mark files_clean and sqlite_clean False, preserve the
    global account rows, and succeed on retry once unlink works."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    pdf = _setup_volume_attachment(monkeypatch, tmp_path, "anexo-privado.pdf", b"%PDF-1.4")
    users_root = tmp_path / "users_root"
    conn = _make_full_scoped_erase_conn(tmp_path / "perm_retry.sqlite")
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-u1-v1', 'anexo-privado.pdf', ?, 'texto extraido')",
        (str(pdf),),
    )
    conn.commit()

    store = {"relation:rel-u1-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    real_unlink = Path.unlink

    def _deny_target_unlink(self, *args, **kwargs):
        if self.resolve() == pdf.resolve():
            raise PermissionError("acesso negado de teste")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _deny_target_unlink)
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    rep_fail = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_fail["clean"] is False
    assert rep_fail["files_clean"] is False
    assert rep_fail["sqlite_clean"] is False
    assert pdf.exists(), "arquivo fisico ainda esta no disco apos PermissionError"
    row = conn.execute(
        "SELECT filename, stored_path, extracted_text FROM work_project_attachments WHERE origin_relation_id = 'rel-u1-v1'"
    ).fetchone()
    assert row["stored_path"] == str(pdf), "stored_path precisa ser preservado para retry"
    assert row["filename"] == ""
    assert row["extracted_text"] is None
    assert rep_fail["sqlite_remaining"]["rel-u1-v1:work"]["work_project_attachments"]["stored_path"] == 1
    assert any(
        item.get("scope") == "work_attachments"
        and item.get("files_failed") == 1
        and item["files"][0]["status"] == "failed"
        and item["files"][0]["error"] == "PermissionError"
        for item in rep_fail["files_remaining"]
    )
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )

    # Retry once filesystem permission is restored.
    monkeypatch.setattr(Path, "unlink", real_unlink)
    rep_ok = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_ok["clean"] is True
    assert rep_ok["files_clean"] is True
    assert rep_ok["sqlite_clean"] is True
    assert rep_ok["vectors_clean"] is True
    assert rep_ok["reason"] is None
    assert not pdf.exists()
    row_after = conn.execute(
        "SELECT stored_path FROM work_project_attachments WHERE origin_relation_id = 'rel-u1-v1'"
    ).fetchone()
    assert row_after["stored_path"] == ""
    assert db.get_user("u1") is None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_purge_work_preserves_shared_file_referenced_by_another_relation(monkeypatch, tmp_path):
    """Purging rel-1 must preserve a physical attachment still referenced by
    rel-2, then remove it once rel-2 is also purged."""
    from work.retention import (
        purge_is_clean,
        purge_work_for_relation_with_report,
        verify_work_purge,
    )

    shared = _setup_volume_attachment(monkeypatch, tmp_path, "compartilhado.pdf", b"dados")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'compartilhado.pdf', ?, 'texto 1')",
        (str(shared),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (2, 'rel-2', 'compartilhado.pdf', ?, 'texto 2')",
        (str(shared),),
    )
    conn.commit()

    rep1 = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep1["files_clean"] is True
    assert rep1["files_removed"] == 0
    assert rep1["files_retained"] == 1
    assert rep1["files"][0]["status"] == "retained_live_ref"
    assert shared.exists(), "arquivo compartilhado com rel-2 nao pode ser apagado"
    assert purge_is_clean(verify_work_purge(conn, "rel-1"))
    assert verify_work_purge(conn, "rel-2")["work_project_attachments"]["stored_path"] == 1

    rep2 = purge_work_for_relation_with_report(conn, "rel-2")
    assert rep2["files_clean"] is True
    assert rep2["files_removed"] == 1
    assert rep2["files_retained"] == 0
    assert rep2["files"][0]["status"] == "removed"
    assert not shared.exists(), "arquivo deve sair quando a ultima referencia for expurgada"
    assert purge_is_clean(verify_work_purge(conn, "rel-2"))
    conn.close()


def test_purge_work_preserves_file_on_concurrent_upload_reusing_path(monkeypatch, tmp_path):
    """If a new row reusing the same path lands before the locked recheck,
    even for the same relation_id, exclude_row_ids protects the new file."""
    from work import retention
    from work.retention import purge_work_for_relation_with_report

    shared = _setup_volume_attachment(monkeypatch, tmp_path, "reenviado.pdf", b"antigo")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'reenviado.pdf', ?, 'antigo')",
        (str(shared),),
    )
    conn.commit()

    orig_remove = retention._remove_attached_files_with_report

    def _remove_after_upload(paths, **kwargs):
        shared.write_bytes(b"novo")
        conn.execute(
            "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
            " VALUES (1, 'rel-1', 'reenviado.pdf', ?, 'novo')",
            (str(shared),),
        )
        conn.commit()
        return orig_remove(paths, **kwargs)

    monkeypatch.setattr(retention, "_remove_attached_files_with_report", _remove_after_upload)

    rep = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep["files_clean"] is True
    assert rep["files_removed"] == 0
    assert rep["files_retained"] == 1
    assert shared.exists()
    assert shared.read_bytes() == b"novo"
    rows = conn.execute(
        "SELECT id, stored_path, extracted_text FROM work_project_attachments ORDER BY id"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0]["stored_path"] == ""
    assert rows[1]["stored_path"] == str(shared)
    assert rows[1]["extracted_text"] == "novo"
    conn.close()


def test_purge_work_preserves_stored_path_on_unlink_failure_and_retries(monkeypatch, tmp_path):
    """Direct purge_work_for_relation reports files_failed and keeps
    stored_path intact until a retry successfully unlinks the file."""
    from work.retention import purge_is_clean, purge_work_for_relation, verify_work_purge

    pdf = _setup_volume_attachment(monkeypatch, tmp_path, "retry.pdf", b"bytes")
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'retry.pdf', ?, 'texto')",
        (str(pdf),),
    )
    conn.commit()

    real_unlink = Path.unlink

    def _deny(self, *args, **kwargs):
        if self.resolve() == pdf.resolve():
            raise PermissionError("sem permissao")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _deny)
    counts_fail = purge_work_for_relation(conn, "rel-1")
    assert counts_fail["files_failed"] == 1
    assert "files_removed" not in counts_fail
    rem_fail = verify_work_purge(conn, "rel-1")
    assert not purge_is_clean(rem_fail)
    assert rem_fail["work_project_attachments"]["stored_path"] == 1
    assert pdf.exists()

    monkeypatch.setattr(Path, "unlink", real_unlink)
    counts_ok = purge_work_for_relation(conn, "rel-1")
    assert counts_ok["files_removed"] == 1
    assert "files_failed" not in counts_ok
    assert purge_is_clean(verify_work_purge(conn, "rel-1"))
    assert not pdf.exists()
    conn.close()


def test_purge_work_fails_closed_when_target_is_directory(monkeypatch, tmp_path):
    """A directory stored in stored_path cannot be silently treated as removed."""
    from work.retention import (
        purge_is_clean,
        purge_work_for_relation_with_report,
        verify_work_purge,
    )

    dir_target = _setup_volume_attachment(monkeypatch, tmp_path, "placeholder.pdf", b"x").parent / "pasta"
    dir_target.mkdir()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-1', 'pasta', ?, 'texto')",
        (str(dir_target),),
    )
    conn.commit()

    rep = purge_work_for_relation_with_report(conn, "rel-1")
    assert rep["files_clean"] is False
    assert rep["files_failed"] == 1
    assert rep["files"][0]["status"] == "failed"
    assert rep["files"][0]["error"] == "not_a_file"
    assert dir_target.is_dir()
    assert not purge_is_clean(verify_work_purge(conn, "rel-1"))
    conn.close()


def test_delete_user_preserves_shared_work_attachment_owned_by_other_relation(
    monkeypatch, tmp_path
):
    """Deleting u1 must succeed for u1 without deleting a shared attachment
    file still referenced by u2's Relation."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    shared = _setup_volume_attachment(monkeypatch, tmp_path, "shared-u1-u2.pdf", b"compartilhado")
    users_root = tmp_path / "users_shared"
    conn = _make_full_scoped_erase_conn(tmp_path / "shared_rel.sqlite")
    _ensure_work_attachment_tables(conn)
    conn.execute(
        "INSERT INTO users (user_id, user_name, platform) VALUES ('u2', 'Bob', 'telegram')"
    )
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)"
        " VALUES ('rel-u2-v1', 'jung_v1', 'u2', 'active', 'granted')"
    )
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (1, 'rel-u1-v1', 'shared-u1-u2.pdf', ?, 'texto u1')",
        (str(shared),),
    )
    conn.execute(
        "INSERT INTO work_project_attachments (project_id, origin_relation_id, filename, stored_path, extracted_text)"
        " VALUES (2, 'rel-u2-v1', 'shared-u1-u2.pdf', ?, 'texto u2')",
        (str(shared),),
    )
    conn.commit()

    store = {"relation:rel-u1-v1": 1, "relation:rel-u2-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)
    rep = db.delete_user_with_report("u1", users_root=users_root)

    assert rep["clean"] is True
    assert rep["files_clean"] is True
    assert rep["sqlite_clean"] is True
    assert shared.exists(), "arquivo ainda referenciado por u2 deve ser preservado"
    assert db.get_user("u1") is None
    assert db.get_user("u2") is not None
    u1_row = conn.execute(
        "SELECT stored_path FROM work_project_attachments WHERE origin_relation_id = 'rel-u1-v1'"
    ).fetchone()
    u2_row = conn.execute(
        "SELECT stored_path FROM work_project_attachments WHERE origin_relation_id = 'rel-u2-v1'"
    ).fetchone()
    assert u1_row["stored_path"] == ""
    assert u2_row["stored_path"] == str(shared)
    conn.close()
