"""Account-preservation guard and concurrency tests for PR #207 user deletion."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading

from tests.semantic_memory_flag_review_support import (
    _EraseDB,
    _FakeVectorAdapter,
    _ensure_stub_modules,
    _make_full_scoped_erase_conn,
)


def test_delete_user_preserves_account_on_remote_failure_and_allows_retry(
    monkeypatch, tmp_path
):
    """Remote vector failure must preserve global account tables (users and
    user_organization_mapping) so the deletion can be retried cleanly once the
    remote service recovers."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    class _FailingAdapter:
        def relation_state(self, _rel_id):
            raise RuntimeError("SECRET_QDRANT_RETRY_TOKEN")

        def delete_relation(self, _rel_id):
            raise AssertionError("delete_relation must not run after failed preflight")

        def namespace_state(self, _ns):
            raise RuntimeError("SECRET_QDRANT_RETRY_TOKEN")

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FailingAdapter()
    )

    users_root = tmp_path / "users_retry_remote"
    conn = _make_full_scoped_erase_conn(tmp_path / "retry_remote.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    rep_fail = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_fail["clean"] is False
    assert rep_fail["sqlite_clean"] is False
    assert rep_fail["vectors_clean"] is False
    assert "SECRET_QDRANT_RETRY_TOKEN" not in repr(rep_fail)
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )

    # Retry once remote adapter is healthy.
    store = {"relation:rel-u1-v1": 2, "u1": 0}
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )
    rep_ok = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_ok["clean"] is True
    assert rep_ok["sqlite_clean"] is True
    assert rep_ok["files_clean"] is True
    assert rep_ok["vectors_clean"] is True
    assert rep_ok["reason"] is None
    assert store["relation:rel-u1-v1"] == 0
    assert db.get_user("u1") is None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_delete_user_preserves_account_on_legacy_files_and_allows_retry(
    monkeypatch, tmp_path
):
    """Pending legacy files must preserve global account tables (users and
    user_organization_mapping) and avoid deleting the account until the legacy
    files are resolved and a retry confirms all surfaces are clean."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    users_root = tmp_path / "users_retry_legacy"
    legacy_file = users_root / "u1" / "profile.md"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("perfil legado", encoding="utf-8")

    store = {"relation:rel-u1-v1": 1, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    conn = _make_full_scoped_erase_conn(tmp_path / "retry_legacy.sqlite")
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    rep_blocked = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_blocked["clean"] is False
    assert rep_blocked["sqlite_clean"] is False
    assert rep_blocked["files_clean"] is False
    assert rep_blocked["reason"] == "legacy_files_present"
    assert legacy_file.exists()
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )

    # Remove legacy file and retry deletion.
    legacy_file.unlink()
    rep_ok = db.delete_user_with_report("u1", users_root=users_root)
    assert rep_ok["clean"] is True
    assert rep_ok["sqlite_clean"] is True
    assert rep_ok["files_clean"] is True
    assert rep_ok["vectors_clean"] is True
    assert rep_ok["reason"] is None
    assert db.get_user("u1") is None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 0
    )
    conn.close()


def test_delete_user_preserves_unscoped_inventory_table_without_other_instance(
    monkeypatch, tmp_path
):
    """Inventory tables lacking relation_id/origin_relation_id and agent_instance
    must never be deleted by user_id even when no other instance exists; both
    their rows and global account tables must be preserved."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    store = {"relation:rel-u1-v1": 0, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store)
    )

    conn = sqlite3.connect(str(tmp_path / "unscoped_table.sqlite"))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            user_name TEXT,
            platform TEXT
        );
        CREATE TABLE user_organization_mapping (
            user_id TEXT,
            org_id TEXT,
            status TEXT
        );
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            consent_status TEXT NOT NULL
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            user_input TEXT,
            ai_response TEXT
        );
        INSERT INTO users (user_id, user_name, platform) VALUES ('u1', 'Alice', 'telegram');
        INSERT INTO users (user_id, user_name, platform) VALUES ('u2', 'Bob', 'telegram');
        INSERT INTO user_organization_mapping (user_id, org_id, status) VALUES ('u1', 'org-1', 'active');
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u1-v1', 'jung_v1', 'u1', 'active', 'granted');
        INSERT INTO conversations (user_id, user_input, ai_response) VALUES ('u1', 'legado u1', 'resp u1');
        INSERT INTO conversations (user_id, user_input, ai_response) VALUES ('u2', 'legado u2', 'resp u2');
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users_unscoped")
    assert report["clean"] is False
    assert report["sqlite_clean"] is False
    assert report["reason"] == "legacy_sqlite_remaining"
    assert report["legacy_sqlite_remaining"] == {"conversations": 1}

    # Unscoped rows and global account records are preserved.
    assert (
        conn.execute(
            "SELECT user_input FROM conversations WHERE user_id = 'u1'"
        ).fetchone()[0]
        == "legado u1"
    )
    assert (
        conn.execute(
            "SELECT user_input FROM conversations WHERE user_id = 'u2'"
        ).fetchone()[0]
        == "legado u2"
    )
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn.close()


def _make_threaded_erase_conn(db_path):
    conn = _make_full_scoped_erase_conn(db_path)
    conn.close()
    conn = sqlite3.connect(str(db_path), timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def test_delete_user_preserves_account_when_other_instance_relation_inserted_during_vector_erase(
    monkeypatch, tmp_path
):
    """If another connection inserts a jung_v2 Relation while vectors erase,
    delete_user_with_report must revalidate under BEGIN IMMEDIATE and preserve
    the global account rows."""
    db_path = tmp_path / "race_other_instance.db"
    conn = _make_threaded_erase_conn(db_path)
    original_isolation = conn.isolation_level
    users_root = tmp_path / "users"
    users_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.local")

    race_errors: list[BaseException] = []

    class _RacingAdapter(_FakeVectorAdapter):
        def delete_relation(self, relation_id: str):
            super().delete_relation(relation_id)

            def _writer():
                try:
                    wconn = sqlite3.connect(str(db_path), timeout=10)
                    try:
                        wconn.execute(
                            "INSERT INTO agent_relations "
                            "(relation_id, agent_instance, participant_user_id, status, consent_status) "
                            "VALUES ('rel-u1-v2-race', 'jung_v2', 'u1', 'active', 'granted')"
                        )
                        wconn.commit()
                    finally:
                        wconn.close()
                except BaseException as exc:  # pragma: no cover - surfaced by assert
                    race_errors.append(exc)

            t = threading.Thread(target=_writer)
            t.start()
            t.join(timeout=5)
            assert not t.is_alive()

    adapter = _RacingAdapter({"relation:rel-u1-v1": 2, "u1": 0})
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=adapter)

    try:
        report = db.delete_user_with_report("u1", users_root=users_root)
        assert not race_errors, f"concurrent writer failed: {race_errors}"
        assert conn.isolation_level == original_isolation
        assert report["clean"] is False
        assert report["sqlite_clean"] is False
        assert report["reason"] == "other_instance_relations_present"
        assert conn.execute("SELECT COUNT(*) FROM users WHERE user_id='u1'").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id='u1'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM agent_relations WHERE relation_id='rel-u1-v2-race'"
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()


def test_delete_user_preserves_account_when_same_instance_relation_inserted_during_vector_erase(
    monkeypatch, tmp_path
):
    """If a new Relation for the same instance appears during vector erase,
    delete_user_with_report must preserve the account and flag it incomplete."""
    db_path = tmp_path / "race_same_instance.db"
    conn = _make_threaded_erase_conn(db_path)
    original_isolation = conn.isolation_level
    users_root = tmp_path / "users"
    users_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.local")

    class _RacingAdapter(_FakeVectorAdapter):
        def delete_relation(self, relation_id: str):
            super().delete_relation(relation_id)
            wconn = sqlite3.connect(str(db_path), timeout=10)
            try:
                wconn.execute(
                    "INSERT INTO agent_relations "
                    "(relation_id, agent_instance, participant_user_id, status, consent_status) "
                    "VALUES ('rel-u1-v1-new', 'jung_v1', 'u1', 'active', 'granted')"
                )
                wconn.commit()
            finally:
                wconn.close()

    adapter = _RacingAdapter({"relation:rel-u1-v1": 1, "u1": 0})
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=adapter)

    try:
        report = db.delete_user_with_report("u1", users_root=users_root)
        assert conn.isolation_level == original_isolation
        assert report["clean"] is False
        assert report["sqlite_clean"] is False
        assert report["reason"] == "sqlite_relation_erase_incomplete"
        assert report["sqlite_remaining"]["agent_relations"] == ["rel-u1-v1-new"]
        assert conn.execute("SELECT COUNT(*) FROM users WHERE user_id='u1'").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id='u1'"
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()


def test_delete_user_preserves_account_when_other_process_links_during_vector_erase(
    monkeypatch, tmp_path
):
    """Cross-process writer creating a jung_v2 link while the lock is released
    must cause delete_user_with_report to preserve the global account."""
    db_path = tmp_path / "race_subprocess.db"
    conn = _make_threaded_erase_conn(db_path)
    original_isolation = conn.isolation_level
    users_root = tmp_path / "users"
    users_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.local")

    class _SubprocessRacingAdapter(_FakeVectorAdapter):
        def delete_relation(self, relation_id: str):
            super().delete_relation(relation_id)
            script = (
                "import sqlite3, sys; "
                "c = sqlite3.connect(sys.argv[1], timeout=10); "
                "c.execute('INSERT INTO agent_relations "
                "(relation_id, agent_instance, participant_user_id, status, consent_status) "
                "VALUES (?, ?, ?, ?, ?)', "
                "('rel-u1-v2-proc', 'jung_v2', 'u1', 'active', 'granted')); "
                "c.commit(); c.close()"
            )
            subprocess.run([sys.executable, "-c", script, str(db_path)], check=True)

    adapter = _SubprocessRacingAdapter({"relation:rel-u1-v1": 1, "u1": 0})
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=adapter)

    try:
        report = db.delete_user_with_report("u1", users_root=users_root)
        assert conn.isolation_level == original_isolation
        assert report["clean"] is False
        assert report["sqlite_clean"] is False
        assert report["reason"] == "other_instance_relations_present"
        assert conn.execute("SELECT COUNT(*) FROM users WHERE user_id='u1'").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM agent_relations WHERE relation_id='rel-u1-v2-proc'"
            ).fetchone()[0]
            == 1
        )
    finally:
        conn.close()
