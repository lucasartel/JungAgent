"""Regression tests for relation-scoped erase of paraphrase approvals and attestations."""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db.erase import erase_relation, verify_relation_erase
from core.db.fact_remediation import apply_fact_replacement, approve_fact_paraphrase


def _seed_erase_approval_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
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
        CREATE TABLE user_facts_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            fact_category TEXT NOT NULL, fact_type TEXT NOT NULL,
            fact_attribute TEXT NOT NULL, fact_value TEXT NOT NULL,
            confidence REAL DEFAULT 1.0, extraction_method TEXT DEFAULT 'llm',
            context TEXT, source_conversation_id INTEGER,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            is_current BOOLEAN DEFAULT 1, version INTEGER DEFAULT 1,
            replaced_by INTEGER, relation_id TEXT, agent_instance TEXT
        );
        """
    )
    conn.executemany(
        "INSERT INTO users VALUES (?, ?)",
        [("user-a", "Alice"), ("user-b", "Bob")],
    )
    conn.executemany(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        [
            ("rel-a1", "inst-a", "user-a", now, now, now),
            ("rel-b2", "inst-a", "user-b", now, now, now),
        ],
    )
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (9, "user-a", "Alice", "Encerrei o vinculo empregaticio ontem.", "Entendido.", "rel-a1", "inst-a"),
            (20, "user-b", "Bob", "Troquei de cidade ontem.", "Entendido.", "rel-b2", "inst-a"),
        ],
    )
    conn.executemany(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, context, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (10, "user-a", "TRABALHO", "contrato", "status", "contrato ativo", 1.0, None, 9, 1, 1, "rel-a1", "inst-a"),
            (30, "user-b", "VIDA", "moradia", "cidade", "Recife", 1.0, "ctx-b", 20, 1, 1, "rel-b2", "inst-a"),
        ],
    )
    conn.commit()
    conn.close()


def test_erase_relation_redacts_paraphrase_approvals_and_attestations_preserving_sibling(tmp_path: Path):
    db_path = tmp_path / "facts_erase.db"
    _seed_erase_approval_db(db_path)

    att_a = "mantenedor confirma parafrase privada de Alice"
    app_a_consumed = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal privado",
        source_conversation_id=9,
        approver_id="maintainer-alice",
        paraphrase_attestation=att_a,
        context="contexto privado Alice",
        confidence=0.8,
    )
    applied_a = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal privado",
        source_conversation_id=9,
        context="contexto privado Alice",
        confidence=0.8,
        paraphrase_attestation=att_a,
        paraphrase_approval_id=app_a_consumed["approval_id"],
    )
    app_a_pending = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=applied_a["new_fact_id"],
        expected_version=2,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="ainda sem emprego privado",
        source_conversation_id=9,
        approver_id="maintainer-alice",
        paraphrase_attestation="atestado pendente Alice",
        context="contexto pendente Alice",
    )

    att_b = "mantenedor confirma parafrase privada de Bob"
    app_b = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=30,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-b2",
        participant_user_id="user-b",
        new_value="mudou de domicilio",
        source_conversation_id=20,
        approver_id="maintainer-bob",
        paraphrase_attestation=att_b,
        context="contexto privado Bob",
        confidence=0.9,
    )
    apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=30,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-b2",
        participant_user_id="user-b",
        new_value="mudou de domicilio",
        source_conversation_id=20,
        context="contexto privado Bob",
        confidence=0.9,
        paraphrase_attestation=att_b,
        paraphrase_approval_id=app_b["approval_id"],
    )

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    counts = erase_relation(conn, "rel-a1")
    assert counts.get("fact_paraphrase_approvals") == 2
    assert counts.get("fact_remediation_attestations") == 1
    assert verify_relation_erase(conn, "rel-a1") == {}

    remaining_apps_a1 = conn.execute(
        "SELECT COUNT(*) FROM fact_paraphrase_approvals WHERE relation_id = 'rel-a1'"
    ).fetchone()[0]
    assert remaining_apps_a1 == 0

    remaining_atts_a1 = conn.execute(
        "SELECT COUNT(*) FROM fact_remediation_attestations WHERE relation_id = 'rel-a1'"
    ).fetchone()[0]
    assert remaining_atts_a1 == 0

    # Sibling relation remains completely intact.
    sibling_remaining = verify_relation_erase(conn, "rel-b2")
    assert "fact_paraphrase_approvals" in sibling_remaining
    assert "fact_remediation_attestations" in sibling_remaining
    sib_app = conn.execute(
        "SELECT new_value, context, confidence, attestation_text FROM fact_paraphrase_approvals WHERE approval_id = ?",
        (app_b["approval_id"],),
    ).fetchone()
    sib_att = conn.execute(
        "SELECT paraphrase_attestation FROM fact_remediation_attestations WHERE relation_id = 'rel-b2'"
    ).fetchone()
    conn.close()
    assert tuple(sib_app) == ("mudou de domicilio", "contexto privado Bob", 0.9, att_b)
    assert sib_att["paraphrase_attestation"] == att_b
    assert app_a_pending["approval_id"] != app_b["approval_id"]
