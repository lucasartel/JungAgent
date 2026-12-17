"""Regression tests for scoped V2 fact remediation preview, isolation, and apply."""
from __future__ import annotations

import hashlib
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db.fact_remediation import (
    FactRemediationError,
    apply_fact_replacement,
    connect_read_write,
    preview_fact_remediation,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    conn.executescript(
        """
        CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT NOT NULL);
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            org_id TEXT,
            participant_user_id TEXT NOT NULL,
            participant_kind TEXT NOT NULL DEFAULT 'human',
            relation_type TEXT NOT NULL DEFAULT 'participant',
            role TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            consent_status TEXT NOT NULL DEFAULT 'pending',
            consented_at DATETIME,
            revoked_at DATETIME,
            scope_json TEXT NOT NULL DEFAULT '{}',
            cadence_baseline_hours REAL,
            last_interaction_at DATETIME,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            UNIQUE(agent_instance, participant_user_id)
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            user_name TEXT NOT NULL,
            user_input TEXT NOT NULL,
            ai_response TEXT NOT NULL,
            relation_id TEXT,
            agent_instance TEXT
        );
        CREATE TABLE user_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            fact_category TEXT NOT NULL,
            fact_subcategory TEXT,
            fact_key TEXT NOT NULL,
            fact_value TEXT NOT NULL,
            first_mentioned_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            source_conversation_id INTEGER,
            confidence REAL DEFAULT 1.0,
            version INTEGER DEFAULT 1,
            is_current BOOLEAN DEFAULT 1,
            relation_id TEXT,
            agent_instance TEXT
        );
        CREATE TABLE user_facts_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            fact_category TEXT NOT NULL,
            fact_type TEXT NOT NULL,
            fact_attribute TEXT NOT NULL,
            fact_value TEXT NOT NULL,
            confidence REAL DEFAULT 1.0,
            extraction_method TEXT DEFAULT 'llm',
            context TEXT,
            source_conversation_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            is_current BOOLEAN DEFAULT 1,
            version INTEGER DEFAULT 1,
            replaced_by INTEGER,
            relation_id TEXT,
            agent_instance TEXT
        );
        CREATE UNIQUE INDEX idx_facts_v2_unique
        ON user_facts_v2(user_id, fact_category, fact_type, fact_attribute, is_current)
        WHERE is_current = 1;
        """
    )
    conn.executemany(
        "INSERT INTO users (user_id, user_name) VALUES (?, ?)",
        [("user-a", "Alice"), ("user-b", "Bob")],
    )
    conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, status,
            consent_status, consented_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("rel-a1", "inst-a", "user-a", "active", "granted", now, now, now),
            ("rel-a2", "inst-a", "user-b", "active", "granted", now, now, now),
            ("rel-b1", "inst-b", "user-a", "active", "granted", now, now, now),
            ("rel-revoked", "inst-a", "user-rev", "active", "revoked", None, now, now),
        ],
    )
    conn.executemany(
        """
        INSERT INTO conversations (
            id, user_id, user_name, user_input, ai_response, relation_id, agent_instance
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (1, "user-a", "Alice", "O status do contrato foi revogado ontem.", "Entendido.", "rel-a1", "inst-a"),
            (2, "user-a", "Alice", "O status do contrato esta ativo e valido.", "Registrado.", "rel-a1", "inst-a"),
            (3, "user-b", "Bob", "Trabalho como designer em outro escopo.", "Certo.", "rel-a2", "inst-a"),
            (4, "user-a", "Alice", "Conversa de outra instancia.", "Ok.", "rel-b1", "inst-b"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO user_facts_v2 (
            id, user_id, fact_category, fact_type, fact_attribute, fact_value,
            confidence, source_conversation_id, version, is_current, relation_id, agent_instance
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (10, "user-a", "TRABALHO", "contrato", "status", "contrato ativo", 1.0, 1, 1, 1, "rel-a1", "inst-a"),
            (11, "user-b", "TRABALHO", "profissao", "cargo", "SEGREDO_REL_A2", 1.0, 3, 1, 1, "rel-a2", "inst-a"),
            (12, "user-a", "TRABALHO", "profissao", "cargo", "SEGREDO_INST_B", 1.0, 4, 1, 1, "rel-b1", "inst-b"),
            (14, "user-rev", "TRABALHO", "contrato", "status", "pendente", 1.0, None, 1, 1, "rel-revoked", "inst-a"),
        ],
    )
    conn.execute(
        """
        INSERT INTO user_facts (
            id, user_id, fact_category, fact_key, fact_value,
            source_conversation_id, version, is_current, relation_id, agent_instance
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (20, "user-a", "TRABALHO", "profissao", "professor", 1, 1, 1, "rel-a1", "inst-a"),
    )
    conn.commit()
    conn.close()


def test_preview_is_read_only_and_apply_creates_transactional_replacement(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_db(db_path)
    before_hash = _sha256(db_path)

    preview = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert preview["mode"] == "preview"
    assert preview["status"] == "ready"
    assert preview["eligible_for_apply"] is True
    assert preview["planned_replacement"]["new_version"] == 2
    assert preview["v1_summary"]["table_present"] is True
    assert preview["v1_summary"]["scoped_current_count"] == 1
    assert _sha256(db_path) == before_hash

    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
        context="corrigido pelo mantenedor",
    )
    assert applied["mode"] == "apply"
    assert applied["status"] == "applied"
    assert applied["old_version"] == 1
    assert applied["new_version"] == 2
    new_id = applied["new_fact_id"]

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, fact_value, version, is_current, replaced_by, extraction_method, relation_id, agent_instance "
        "FROM user_facts_v2 WHERE id IN (10, ?) ORDER BY id",
        (new_id,),
    ).fetchall()
    assert len(rows) == 2
    assert dict(rows[0])["is_current"] == 0
    assert dict(rows[0])["replaced_by"] == new_id
    assert dict(rows[1])["fact_value"] == "contrato revogado"
    assert dict(rows[1])["version"] == 2
    assert dict(rows[1])["is_current"] == 1
    assert dict(rows[1])["replaced_by"] is None
    assert dict(rows[1])["extraction_method"] == "manual"
    other = conn.execute("SELECT fact_value, is_current FROM user_facts_v2 WHERE id IN (11, 12)").fetchall()
    assert [(r["fact_value"], r["is_current"]) for r in other] == [
        ("SEGREDO_REL_A2", 1),
        ("SEGREDO_INST_B", 1),
    ]
    conn.close()


def test_isolation_between_instances_relations_and_participants(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_db(db_path)

    with pytest.raises(FactRemediationError) as exc_rel:
        preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=11,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
        )
    assert exc_rel.value.code == "fact_out_of_scope"
    assert "SEGREDO_REL_A2" not in str(exc_rel.value)

    with pytest.raises(FactRemediationError) as exc_inst:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=12,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="alterado",
            source_conversation_id=2,
        )
    assert exc_inst.value.code == "fact_out_of_scope"
    assert "SEGREDO_INST_B" not in str(exc_inst.value)

    with pytest.raises(FactRemediationError) as exc_claim:
        preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=12,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-b1",
            participant_user_id="user-a",
        )
    assert exc_claim.value.code == "relation_scope_required_for_production"


def test_revoked_consent_blocks_preview_and_apply(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_db(db_path)
    before_hash = _sha256(db_path)

    for fn in (preview_fact_remediation, apply_fact_replacement):
        kwargs = dict(
            table="user_facts_v2",
            fact_id=14,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-revoked",
            participant_user_id="user-rev",
        )
        if fn is apply_fact_replacement:
            kwargs["new_value"] = "novo"
        with pytest.raises(FactRemediationError) as exc:
            fn(str(db_path), **kwargs)
        assert exc.value.code.startswith("relation_not_eligible:")
    assert _sha256(db_path) == before_hash


def test_concurrent_version_conflict_is_rejected_without_partial_write(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_db(db_path)

    apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )

    with pytest.raises(FactRemediationError) as stale_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="outro valor",
            source_conversation_id=2,
        )
    assert stale_exc.value.code == "fact_not_current"

    conn = sqlite3.connect(str(db_path))
    current = conn.execute(
        "SELECT id, version FROM user_facts_v2 WHERE user_id='user-a' AND relation_id='rel-a1' AND fact_attribute='status' AND is_current=1"
    ).fetchone()
    conn.close()
    assert current is not None
    with pytest.raises(FactRemediationError) as ver_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=int(current[0]),
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="contrato ativo",
            source_conversation_id=2,
        )
    assert ver_exc.value.code == "fact_version_conflict"

    def _racing_connect(path: str) -> sqlite3.Connection:
        conn_rw = connect_read_write(path)

        class _RacingCursor:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, item):
                return getattr(self._inner, item)

            def execute(self, sql, params=()):
                if "UPDATE user_facts_v2" in sql and "SET is_current = 0" in sql:
                    self._inner.execute(
                        "UPDATE user_facts_v2 SET version = version + 1 WHERE id = ?",
                        (int(current[0]),),
                    )
                return self._inner.execute(sql, params)

        class _RacingConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, item):
                return getattr(self._inner, item)

            def cursor(self):
                return _RacingCursor(self._inner.cursor())

        return _RacingConn(conn_rw)

    with pytest.raises(FactRemediationError) as race_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=int(current[0]),
            expected_version=2,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="contrato ativo",
            source_conversation_id=2,
            connect=_racing_connect,
        )
    assert race_exc.value.code == "fact_version_conflict"


def test_transactional_rollback_leaves_original_row_current_on_insert_failure(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_db(db_path)

    conn = sqlite3.connect(str(db_path))
    before_count_a = conn.execute("SELECT COUNT(*) FROM user_facts_v2 WHERE relation_id = 'rel-a1'").fetchone()[0]
    conn.execute(
        """
        CREATE TRIGGER trg_fail_fact_v2_insert
        BEFORE INSERT ON user_facts_v2
        BEGIN
            SELECT RAISE(ABORT, 'simulated_insert_failure');
        END;
        """
    )
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.DatabaseError, match="simulated_insert_failure"):
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="contrato revogado",
            source_conversation_id=1,
        )

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    row = dict(conn.execute("SELECT * FROM user_facts_v2 WHERE id = 10").fetchone())
    count_a = conn.execute("SELECT COUNT(*) FROM user_facts_v2 WHERE relation_id = 'rel-a1'").fetchone()[0]
    conn.close()
    assert row["is_current"] == 1
    assert row["replaced_by"] is None
    assert row["fact_value"] == "contrato ativo"
    assert count_a == before_count_a
