"""Regression tests for verifiable paraphrase approvals and persisted attestations."""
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

from core.db.erase import erase_relation, verify_relation_erase
from core.db.fact_remediation import (
    FactRemediationError,
    apply_fact_replacement,
    approve_fact_paraphrase,
    preview_fact_remediation,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_approval_db(db_path: Path) -> None:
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
    conn.execute("INSERT INTO users VALUES ('user-a', 'Alice')")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        ("rel-a1", "inst-a", "user-a", now, now, now),
    )
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (8, "user-a", "Alice", "   ", "O contrato foi revogado ontem.", "rel-a1", "inst-a"),
            (9, "user-a", "Alice", "Encerrei o vinculo empregaticio ontem.", "Entendido.", "rel-a1", "inst-a"),
        ],
    )
    conn.executemany(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (10, "user-a", "TRABALHO", "contrato", "status", "contrato ativo", 1.0, 9, 1, 1, "rel-a1", "inst-a"),
            (15, "user-a", "TRABALHO", "contrato", "zero_conf", "contrato ativo", 0.0, 9, 1, 1, "rel-a1", "inst-a"),
        ],
    )
    conn.commit()
    conn.close()


def test_paraphrase_attestation_requires_verifiable_bound_approval_and_persists_it(tmp_path: Path):
    db_path = tmp_path / "facts_approvals.db"
    _seed_approval_db(db_path)
    before_hash = _sha256(db_path)

    with pytest.raises(FactRemediationError) as silent_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="contrato revogado",
            source_conversation_id=8,
            paraphrase_attestation="mantenedor confirma parafrase",
        )
    assert silent_exc.value.code == "source_unconfirmed"
    assert _sha256(db_path) == before_hash

    with pytest.raises(FactRemediationError) as bad_att_exc:
        preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="sem emprego formal",
            source_conversation_id=9,
            paraphrase_attestation="ok",
        )
    assert bad_att_exc.value.code == "invalid_paraphrase_attestation"

    unattested = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal",
        source_conversation_id=9,
    )
    assert unattested["eligible_for_apply"] is False
    assert unattested["reason"] == "source_unconfirmed"

    # Free-text attestation without verifiable approval must refuse in preview and apply.
    free_text_preview = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal",
        source_conversation_id=9,
        paraphrase_attestation="mantenedor confirma encerramento como sem emprego formal",
    )
    assert free_text_preview["eligible_for_apply"] is False
    assert free_text_preview["reason"] == "paraphrase_approval_required"
    with pytest.raises(FactRemediationError) as free_text_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="sem emprego formal",
            source_conversation_id=9,
            paraphrase_attestation="mantenedor confirma encerramento como sem emprego formal",
        )
    assert free_text_exc.value.code == "paraphrase_approval_required"
    assert _sha256(db_path) == before_hash

    attestation_note = "mantenedor confirma encerramento como sem emprego formal"
    approval = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal",
        source_conversation_id=9,
        approver_id="maintainer-alice",
        paraphrase_attestation=attestation_note,
    )
    assert approval["status"] == "approved"
    approval_id = approval["approval_id"]

    for mismatch_kwargs in (
        {"new_value": "valor adulterado"},
        {"fact_id": 15},
        {"confidence": 0.25},
        {"paraphrase_attestation": "outro texto qualquer"},
        {"paraphrase_approval_id": "fpa_inexistente"},
    ):
        kwargs = dict(
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="sem emprego formal",
            source_conversation_id=9,
            paraphrase_attestation=attestation_note,
            paraphrase_approval_id=approval_id,
        )
        kwargs.update(mismatch_kwargs)
        with pytest.raises(FactRemediationError) as mismatch_exc:
            apply_fact_replacement(str(db_path), **kwargs)
        assert mismatch_exc.value.code == "paraphrase_approval_unverified"

    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal",
        source_conversation_id=9,
        paraphrase_attestation=attestation_note,
        paraphrase_approval_id=approval_id,
    )
    assert applied["status"] == "applied"
    assert applied["attestation_preserved"] is True
    assert applied["source_verification"]["match_mode"] == "paraphrase_attested"
    assert applied["source_verification"]["paraphrase_attested"] is True
    assert applied["source_verification"]["paraphrase_approval_id"] == approval_id
    assert applied["source_verification"]["approver_id"] == "maintainer-alice"

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    att_row = conn.execute(
        "SELECT * FROM fact_remediation_attestations WHERE fact_id = ?",
        (applied["new_fact_id"],),
    ).fetchone()
    app_row = conn.execute(
        "SELECT consumed_by_fact_id FROM fact_paraphrase_approvals WHERE approval_id = ?",
        (approval_id,),
    ).fetchone()
    conn.close()
    assert att_row is not None
    assert att_row["approval_id"] == approval_id
    assert att_row["approver_id"] == "maintainer-alice"
    assert att_row["paraphrase_attestation"] == attestation_note
    assert att_row["source_digest"] == approval["source_digest"]
    assert att_row["change_digest"] == approval["change_digest"]
    assert app_row is not None
    assert app_row["consumed_by_fact_id"] == applied["new_fact_id"]

    # Consumed approval cannot be reused even if expected_version advances.
    with pytest.raises(FactRemediationError) as reuse_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=applied["new_fact_id"],
            expected_version=2,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="sem emprego formal",
            source_conversation_id=9,
            paraphrase_attestation=attestation_note,
            paraphrase_approval_id=approval_id,
        )
    assert reuse_exc.value.code == "paraphrase_approval_unverified"


def test_paraphrase_approval_binds_effective_confidence_and_preserves_fact_on_mismatch(tmp_path: Path):
    db_path = tmp_path / "facts_conf_approvals.db"
    _seed_approval_db(db_path)

    attestation_note = "mantenedor confirma parafrase com confianca ajustada"
    approval = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal",
        source_conversation_id=9,
        approver_id="maintainer-alice",
        paraphrase_attestation=attestation_note,
        confidence=0.4,
    )
    assert approval["confidence"] == 0.4
    approval_id = approval["approval_id"]

    before_hash = _sha256(db_path)
    for bad_conf in (None, 0.9, 0.0):
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=10,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="sem emprego formal",
            source_conversation_id=9,
            confidence=bad_conf,
            paraphrase_attestation=attestation_note,
            paraphrase_approval_id=approval_id,
        )
        assert preview["eligible_for_apply"] is False
        assert preview["reason"] == "paraphrase_approval_unverified"

        with pytest.raises(FactRemediationError) as exc:
            apply_fact_replacement(
                str(db_path),
                table="user_facts_v2",
                fact_id=10,
                expected_version=1,
                agent_instance="inst-a",
                relation_id="rel-a1",
                participant_user_id="user-a",
                new_value="sem emprego formal",
                source_conversation_id=9,
                confidence=bad_conf,
                paraphrase_attestation=attestation_note,
                paraphrase_approval_id=approval_id,
            )
        assert exc.value.code == "paraphrase_approval_unverified"
    assert _sha256(db_path) == before_hash

    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="sem emprego formal",
        source_conversation_id=9,
        confidence=0.4,
        paraphrase_attestation=attestation_note,
        paraphrase_approval_id=approval_id,
    )
    assert applied["status"] == "applied"
    assert applied["confidence"] == 0.4


def test_erase_relation_redacts_paraphrase_approvals_and_attestations_preserving_sibling(tmp_path: Path):
    db_path = tmp_path / "facts_erase.db"
    _seed_approval_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO users VALUES ('user-b', 'Bob')")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        ("rel-b2", "inst-a", "user-b", now, now, now),
    )
    conn.execute(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (20, 'user-b', 'Bob', 'Troquei de cidade ontem.', 'Entendido.', 'rel-b2', 'inst-a')"
    )
    conn.execute(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, context, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (30, 'user-b', 'VIDA', 'moradia', 'cidade', 'Recife', 1.0, 'ctx-b', 20, 1, 1, 'rel-b2', 'inst-a')"
    )
    conn.commit()
    conn.close()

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
    assert counts.get("fact_paraphrase_approvals", 0) > 0
    assert counts.get("fact_remediation_attestations", 0) > 0
    assert verify_relation_erase(conn, "rel-a1") == {}

    erased_apps = conn.execute(
        "SELECT table_name, fact_type, fact_attribute, new_value, context, confidence, "
        "attestation_text, source_digest, change_digest "
        "FROM fact_paraphrase_approvals WHERE relation_id = 'rel-a1'"
    ).fetchall()
    assert len(erased_apps) == 2
    for row in erased_apps:
        assert row["table_name"] == ""
        assert row["fact_type"] == ""
        assert row["fact_attribute"] == ""
        assert row["new_value"] == ""
        assert row["context"] is None
        assert row["confidence"] is None
        assert row["attestation_text"] == ""
        assert row["source_digest"] == ""
        assert row["change_digest"] == ""

    erased_atts = conn.execute(
        "SELECT table_name, match_mode, paraphrase_attestation, source_digest, change_digest "
        "FROM fact_remediation_attestations WHERE relation_id = 'rel-a1'"
    ).fetchall()
    assert len(erased_atts) == 1
    assert erased_atts[0]["table_name"] == ""
    assert erased_atts[0]["match_mode"] == ""
    assert erased_atts[0]["paraphrase_attestation"] is None
    assert erased_atts[0]["source_digest"] is None
    assert erased_atts[0]["change_digest"] is None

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
