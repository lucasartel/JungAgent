"""CLI and SQLite URI path-preservation tests for remote_db_probe mcp_scope."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db.derived_corrections import ensure_schema as ensure_corrections_schema
from core.db.interiority_store import ensure_schema as ensure_interiority_schema
from core.db.relations import RelationsDatabaseMixin
from engines.transport_identity import issue_transport_credential, revoke_transport_credential
from scripts.remote_db_probe import PROBES, connect_read_only


class _TestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_cli_db(db_path: Path, *, question_count: int = 12) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    conn.executescript(
        """
        CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT NOT NULL);
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY, agent_instance TEXT NOT NULL, org_id TEXT,
            participant_user_id TEXT NOT NULL, participant_kind TEXT NOT NULL DEFAULT 'human',
            relation_type TEXT NOT NULL DEFAULT 'participant', role TEXT,
            status TEXT NOT NULL DEFAULT 'active', consent_status TEXT NOT NULL DEFAULT 'pending',
            consented_at DATETIME, revoked_at DATETIME, scope_json TEXT NOT NULL DEFAULT '{}',
            cadence_baseline_hours REAL, last_interaction_at DATETIME,
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL, UNIQUE(agent_instance, participant_user_id)
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            user_name TEXT NOT NULL, user_input TEXT NOT NULL, ai_response TEXT NOT NULL,
            relation_id TEXT, agent_instance TEXT
        );
        CREATE TABLE agent_identity_core (
            id INTEGER PRIMARY KEY AUTOINCREMENT, agent_instance TEXT NOT NULL,
            attribute_type TEXT NOT NULL, content TEXT NOT NULL, certainty REAL NOT NULL,
            stability_score REAL, first_crystallized_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_reaffirmed_at TIMESTAMP, last_challenged_at TIMESTAMP,
            contradiction_count INTEGER DEFAULT 0, supporting_conversation_ids TEXT,
            emerged_in_relation_to TEXT, version INTEGER DEFAULT 1,
            is_current INTEGER DEFAULT 1, replaced_by INTEGER,
            origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped', origin_relation_id TEXT,
            origin_participant_user_id TEXT, origin_quarantined INTEGER NOT NULL DEFAULT 0,
            source_kind TEXT, source_refs_json TEXT NOT NULL DEFAULT '[]',
            provenance_json TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE knowledge_gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            agent_instance TEXT, ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
            origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped', origin_relation_id TEXT,
            origin_participant_user_id TEXT, origin_quarantined INTEGER NOT NULL DEFAULT 0,
            source_refs_json TEXT NOT NULL DEFAULT '[]', provenance_json TEXT NOT NULL DEFAULT '{}',
            topic TEXT NOT NULL, the_gap TEXT NOT NULL, importance_score REAL DEFAULT 0.5,
            public_question TEXT, status TEXT DEFAULT 'open', source_kind TEXT,
            question_kind TEXT, question_state TEXT, question_state_reason TEXT,
            question_version INTEGER DEFAULT 1, relevance_justification TEXT,
            question_interpretation_json TEXT NOT NULL DEFAULT '{}',
            linked_unit_ids TEXT NOT NULL DEFAULT '[]', question_support_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    db = _TestDB(conn, "inst-a")
    ensure_interiority_schema(db)
    ensure_corrections_schema(db)

    conn.execute("INSERT INTO users (user_id, user_name) VALUES ('user-a', 'Alice')")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        ("rel-a1", "inst-a", "user-a", now, now, now),
    )
    conn.execute(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (1, 'user-a', 'Alice', 'Conversa 1.', 'Ok.', 'rel-a1', 'inst-a')"
    )
    conn.executemany(
        """
        INSERT INTO knowledge_gaps (
            user_id, agent_instance, ownership_class, origin_class, origin_relation_id,
            origin_participant_user_id, origin_quarantined, source_refs_json,
            topic, the_gap, public_question, source_kind, question_kind,
            question_state, relevance_justification
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
                '["conversation#1"]', f"topic {i}", f"gap {i}", f"pub {i}",
                "conversation", "factual_absence", "active", f"just {i}",
            )
            for i in range(question_count)
        ],
    )
    conn.commit()
    conn.close()


def _cli_env(tmp_path: Path) -> dict[str, str]:
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    (stubs / "openai.py").write_text("class OpenAI:\n    pass\n", encoding="utf-8")
    (stubs / "dotenv.py").write_text("def load_dotenv(*a, **kw):\n    return False\n", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(stubs), str(ROOT)])
    return env


def test_remote_db_probe_uri_escaping_trailing_space_and_huge_digit_limit(tmp_path: Path):
    assert "mcp_scope" not in PROBES
    sibling = tmp_path / "db.sqlite"
    sib_conn = sqlite3.connect(str(sibling))
    sib_conn.executescript("CREATE TABLE marker (name TEXT); INSERT INTO marker VALUES ('SIBLING');")
    sib_conn.close()
    sib_hash = _sha256(sibling)

    db_path = tmp_path / "db.sqlite?mode=rw#frag%25.db"
    _seed_cli_db(db_path, question_count=12)
    before_hash = _sha256(db_path)

    ro = connect_read_only(str(db_path))
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("CREATE TABLE should_fail (x INT)")
    finally:
        ro.close()

    env = _cli_env(tmp_path)
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--scope-mode", "declared",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--db-path", str(db_path),
            "--context-limit", "4",
            "--question-query-limit", "8",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["probe"] == "mcp_scope"
    assert payload["questions"]["mcp_window"]["in_mcp_context_window"] == 4
    assert payload["questions"]["mcp_window"]["in_mcp_question_query_window"] == 8
    assert _sha256(db_path) == before_hash
    assert _sha256(sibling) == sib_hash

    # Trailing space filename coexisting with unsuffixed sibling must query exact file.
    plain_db = tmp_path / "facts.db"
    _seed_cli_db(plain_db, question_count=1)
    plain_hash = _sha256(plain_db)

    spaced_db = tmp_path / "facts.db "
    _seed_cli_db(spaced_db, question_count=6)
    spaced_hash = _sha256(spaced_db)

    spaced_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--scope-mode", "declared",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--db-path", str(spaced_db),
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert spaced_proc.returncode == 0
    spaced_payload = json.loads(spaced_proc.stdout)
    assert spaced_payload["questions"]["counts_by_scope"]["target_relation"]["total"] == 6
    assert _sha256(plain_db) == plain_hash
    assert _sha256(spaced_db) == spaced_hash

    missing_spaced = tmp_path / "absent.db "
    with pytest.raises(sqlite3.OperationalError):
        connect_read_only(str(missing_spaced))
    assert not missing_spaced.exists()

    for flag, value, err_code in (
        ("--context-limit", "21", "invalid_context_limit"),
        ("--context-limit", "9" * 5000, "invalid_context_limit"),
        ("--question-query-limit", "9" * 5000, "invalid_question_query_limit"),
    ):
        bad_limit = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "remote_db_probe.py"),
                "mcp_scope",
                "--scope-mode", "declared",
                "--agent-instance", "inst-a",
                "--relation-id", "rel-a1",
                "--participant-user-id", "user-a",
                "--db-path", str(db_path),
                flag, value,
            ],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            env=env,
            timeout=60,
        )
        assert bad_limit.returncode == 1
        assert json.loads(bad_limit.stdout)["error"] == err_code


def test_remote_db_probe_resolves_symlink_parent_traversal(tmp_path: Path):
    home_dir = tmp_path / "home"
    target_dir = tmp_path / "target"
    child_dir = target_dir / "child"
    home_dir.mkdir()
    child_dir.mkdir(parents=True)
    (home_dir / "linked").symlink_to(child_dir, target_is_directory=True)

    home_db = home_dir / "facts.db"
    _seed_cli_db(home_db, question_count=1)
    home_hash = _sha256(home_db)

    target_db = target_dir / "facts.db"
    _seed_cli_db(target_db, question_count=6)
    target_hash = _sha256(target_db)

    via_symlink = str(home_dir / "linked" / ".." / "facts.db")
    ro = connect_read_only(via_symlink)
    try:
        cnt = ro.execute("SELECT COUNT(*) FROM knowledge_gaps").fetchone()[0]
    finally:
        ro.close()
    assert cnt == 6

    env = _cli_env(tmp_path)
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--scope-mode", "declared",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--db-path", via_symlink,
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["questions"]["counts_by_scope"]["target_relation"]["total"] == 6
    assert _sha256(home_db) == home_hash
    assert _sha256(target_db) == target_hash

    target_db.unlink()
    with pytest.raises(sqlite3.OperationalError):
        connect_read_only(via_symlink)
    missing_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--scope-mode", "declared",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--db-path", via_symlink,
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert missing_proc.returncode == 1
    assert json.loads(missing_proc.stdout)["error"] == "database_not_found"
    assert not target_db.exists()
    assert _sha256(home_db) == home_hash


def test_remote_db_probe_authenticated_mode_requires_valid_bound_credential(tmp_path: Path):
    db_path = tmp_path / "auth_cli.db"
    _seed_cli_db(db_path, question_count=7)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    db = _TestDB(conn, "inst-a")
    valid = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    revoked = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    assert revoke_transport_credential(db, revoked["credential_id"]) is True
    conn.close()

    env = _cli_env(tmp_path)
    missing_cred = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--db-path", str(db_path),
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert missing_cred.returncode == 1
    assert json.loads(missing_cred.stdout)["error"] == "transport_identity_required"

    rev_env = dict(env)
    rev_env["TEST_PROBE_SECRET"] = revoked["secret"]
    revoked_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--db-path", str(db_path),
            "--credential-env", "TEST_PROBE_SECRET",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=rev_env,
        timeout=60,
    )
    assert revoked_proc.returncode == 1
    rev_payload = json.loads(revoked_proc.stdout)
    assert rev_payload["refused"] is True
    assert rev_payload["reason"] == "transport_identity_unproven"

    ok_env = dict(env)
    ok_env["TEST_PROBE_SECRET"] = valid["secret"]
    ok_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--db-path", str(db_path),
            "--credential-env", "TEST_PROBE_SECRET",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=ok_env,
        timeout=60,
    )
    assert ok_proc.returncode == 0
    ok_payload = json.loads(ok_proc.stdout)
    assert ok_payload["refused"] is False
    assert ok_payload["scope"]["verification_mode"] == "transport_credential"
    assert ok_payload["scope"]["credential_verified"] is True
    assert ok_payload["questions"]["counts_by_scope"]["target_relation"]["total"] == 7
    assert valid["secret"] not in ok_proc.stdout
    assert valid["secret"] not in ok_proc.stderr

    # Legacy --credential CLI flag must be rejected without echoing the secret.
    secret_marker = valid["secret"]
    legacy_flag_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--db-path", str(db_path),
            "--credential", secret_marker,
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert legacy_flag_proc.returncode == 2
    assert secret_marker not in legacy_flag_proc.stdout
    assert secret_marker not in legacy_flag_proc.stderr

    # Protected stdin credential flow succeeds and keeps secret out of args and outputs.
    stdin_cmd = [
        sys.executable,
        str(ROOT / "scripts" / "remote_db_probe.py"),
        "mcp_scope",
        "--db-path", str(db_path),
        "--credential-stdin",
    ]
    assert all(secret_marker not in arg for arg in stdin_cmd)
    stdin_proc = subprocess.run(
        stdin_cmd,
        input=secret_marker + "\n",
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert stdin_proc.returncode == 0
    stdin_payload = json.loads(stdin_proc.stdout)
    assert stdin_payload["refused"] is False
    assert stdin_payload["scope"]["verification_mode"] == "transport_credential"
    assert stdin_payload["scope"]["credential_verified"] is True
    assert stdin_payload["questions"]["counts_by_scope"]["target_relation"]["total"] == 7
    assert secret_marker not in stdin_proc.stdout
    assert secret_marker not in stdin_proc.stderr

    empty_stdin_proc = subprocess.run(
        stdin_cmd,
        input="   \n",
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert empty_stdin_proc.returncode == 1
    assert json.loads(empty_stdin_proc.stdout)["error"] == "transport_identity_required"

    ambiguous_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--db-path", str(db_path),
            "--credential-env", "TEST_PROBE_SECRET",
            "--credential-stdin",
        ],
        input=secret_marker,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=ok_env,
        timeout=60,
    )
    assert ambiguous_proc.returncode == 1
    assert json.loads(ambiguous_proc.stdout)["error"] == "ambiguous_credential_source"

    declared_stdin_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "remote_db_probe.py"),
            "mcp_scope",
            "--scope-mode", "declared",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--db-path", str(db_path),
            "--credential-stdin",
        ],
        input=secret_marker,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert declared_stdin_proc.returncode == 1
    assert json.loads(declared_stdin_proc.stdout)["error"] == "credential_not_allowed_in_declared_mode"


def test_mcp_scope_probe_tty_getpass_protected_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    from scripts.diagnostics import mcp_scope_probe

    db_path = tmp_path / "tty_auth.db"
    _seed_cli_db(db_path, question_count=3)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    db = _TestDB(conn, "inst-a")
    valid = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    conn.close()

    class _FakeTTY:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", _FakeTTY())
    monkeypatch.setattr(mcp_scope_probe.getpass, "getpass", lambda _prompt="": valid["secret"])

    argv = ["--db-path", str(db_path), "--credential-stdin"]
    assert all(valid["secret"] not in part for part in argv)
    rc = mcp_scope_probe.main(argv, connect=connect_read_only)
    assert rc == 0
    captured = capsys.readouterr()
    assert valid["secret"] not in captured.out
    assert valid["secret"] not in captured.err
    payload = json.loads(captured.out)
    assert payload["refused"] is False
    assert payload["scope"]["credential_verified"] is True
    assert payload["questions"]["counts_by_scope"]["target_relation"]["total"] == 3


def test_mcp_scope_probe_tty_getpass_warning_aborts_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    from scripts.diagnostics import mcp_scope_probe

    db_path = tmp_path / "tty_unsafe.db"
    _seed_cli_db(db_path, question_count=3)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    db = _TestDB(conn, "inst-a")
    valid = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    conn.close()

    read_called = False

    class _FakeUnsafeTTY:
        def isatty(self) -> bool:
            return True

        def fileno(self) -> int:
            raise ValueError("no file descriptor")

        def readline(self) -> str:
            nonlocal read_called
            read_called = True
            return f"{valid['secret']}\n"

    real_open = mcp_scope_probe.getpass.os.open

    def _fail_tty_open(path, *args, **kwargs):
        if path == "/dev/tty":
            raise OSError("no tty")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sys, "stdin", _FakeUnsafeTTY())
    monkeypatch.setattr(mcp_scope_probe.getpass.os, "open", _fail_tty_open)

    rc = mcp_scope_probe.main(
        ["--db-path", str(db_path), "--credential-stdin"],
        connect=connect_read_only,
    )
    assert rc == 1
    assert read_called is False
    captured = capsys.readouterr()
    assert valid["secret"] not in captured.out
    assert valid["secret"] not in captured.err
    assert "Password input may be echoed" not in captured.err
    payload = json.loads(captured.out)
    assert payload == {
        "probe": "mcp_scope",
        "error": "unprotected_tty_input",
        "field": "credential_stdin",
    }
