"""Regression tests ensuring refuted sources block paraphrase approvals and applies."""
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

from core.db.fact_paraphrase_approvals import (
    compute_change_digest,
    compute_source_digest,
    insert_paraphrase_approval,
)
from core.db.fact_remediation import (
    FactRemediationError,
    apply_fact_replacement,
    approve_fact_paraphrase,
    preview_fact_remediation,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_refutation_approval_db(db_path: Path) -> None:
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
    conn.execute(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (9, 'user-a', 'Alice', 'Encerrei o vinculo empregaticio ontem.', 'Entendido.', 'rel-a1', 'inst-a')"
    )
    conn.commit()
    conn.close()


def _insert_headquarters_fact(conn: sqlite3.Connection, fact_id: int) -> None:
    conn.execute(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'TRABALHO', 'empresa', 'sede', 'Sao Paulo', 1.0, 9, 1, 1, 'rel-a1', 'inst-a')",
        (fact_id,),
    )


def _assert_refuted_source_blocks_approval_and_apply(
    db_path: Path,
    *,
    fact_id: int,
    conv_id: int,
    source_text: str,
    attestation_note: str,
) -> None:
    preview_unapproved = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=fact_id,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=conv_id,
    )
    assert preview_unapproved["eligible_for_apply"] is False
    assert preview_unapproved["reason"] == "source_contradicted"

    before_register_hash = _sha256(db_path)
    with pytest.raises(FactRemediationError) as register_exc:
        approve_fact_paraphrase(
            str(db_path),
            table="user_facts_v2",
            fact_id=fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
            approver_id="maintainer-alice",
            paraphrase_attestation=attestation_note,
        )
    assert register_exc.value.code == "source_contradicted"
    assert _sha256(db_path) == before_register_hash

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    seeded_approval = insert_paraphrase_approval(
        cursor,
        table_name="user_facts_v2",
        fact_id=fact_id,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        fact_type="empresa",
        fact_attribute="sede",
        new_value="Curitiba",
        confidence=1.0,
        context=None,
        source_conversation_id=conv_id,
        source_digest=compute_source_digest(
            source_conversation_id=conv_id,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            user_input=source_text,
            ai_response="Entendido.",
        ),
        change_digest=compute_change_digest(
            table_name="user_facts_v2",
            fact_id=fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            fact_type="empresa",
            fact_attribute="sede",
            new_value="Curitiba",
            confidence=1.0,
            context=None,
            source_conversation_id=conv_id,
            attestation_text=attestation_note,
        ),
        attestation_text=attestation_note,
        approver_id="maintainer-alice",
    )
    conn.commit()
    conn.close()
    seeded_id = seeded_approval["approval_id"]
    before_apply_hash = _sha256(db_path)

    preview = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=fact_id,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=conv_id,
        paraphrase_attestation=attestation_note,
        paraphrase_approval_id=seeded_id,
    )
    assert preview["eligible_for_apply"] is False
    assert preview["reason"] == "source_contradicted"

    with pytest.raises(FactRemediationError) as apply_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
            paraphrase_attestation=attestation_note,
            paraphrase_approval_id=seeded_id,
        )
    assert apply_exc.value.code == "source_contradicted"
    assert _sha256(db_path) == before_apply_hash

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    original_fact = dict(
        conn.execute(
            "SELECT id, fact_value, is_current, version FROM user_facts_v2 WHERE id = ?",
            (fact_id,),
        ).fetchone()
    )
    approval_row = dict(
        conn.execute(
            "SELECT status, consumed_by_fact_id FROM fact_paraphrase_approvals WHERE approval_id = ?",
            (seeded_id,),
        ).fetchone()
    )
    conn.close()
    assert original_fact == {
        "id": fact_id,
        "fact_value": "Sao Paulo",
        "is_current": 1,
        "version": 1,
    }
    assert approval_row == {"status": "approved", "consumed_by_fact_id": None}


def test_refuted_source_blocks_paraphrase_approval_and_existing_approval_apply(tmp_path: Path):
    db_path = tmp_path / "facts_refuted_paraphrase.db"
    _seed_refutation_approval_db(db_path)

    refuted_text = "É falso que a sede da empresa fica em Curitiba"
    paraphrase_text = "Mudamos nosso escritorio central para Curitiba ontem."
    conn = sqlite3.connect(str(db_path))
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'Alice', ?, 'Entendido.', 'rel-a1', 'inst-a')",
        [(30, refuted_text), (31, paraphrase_text)],
    )
    _insert_headquarters_fact(conn, 22)
    conn.commit()
    conn.close()

    _assert_refuted_source_blocks_approval_and_apply(
        db_path,
        fact_id=22,
        conv_id=30,
        source_text=refuted_text,
        attestation_note="mantenedor tenta aprovar parafrase de fonte refutada",
    )

    valid_att = "mantenedor confirma mudanca do escritorio central como sede"
    valid_approval = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=22,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=31,
        approver_id="maintainer-alice",
        paraphrase_attestation=valid_att,
    )
    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=22,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=31,
        paraphrase_attestation=valid_att,
        paraphrase_approval_id=valid_approval["approval_id"],
    )
    assert applied["status"] == "applied"
    assert applied["fact_value"] == "Curitiba"
    assert applied["source_verification"]["match_mode"] == "paraphrase_attested"


def test_clause_scoped_modality_keeps_refutation_blocking_paraphrase_approval(tmp_path: Path):
    db_path = tmp_path / "facts_modality_refuted_paraphrase.db"
    _seed_refutation_approval_db(db_path)

    refuted_with_modality = "É falso que a sede da empresa fica em Curitiba, talvez eu tenha entendido mal"
    paraphrase_text = "Mudamos nosso escritorio central para Curitiba ontem."
    conn = sqlite3.connect(str(db_path))
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'Alice', ?, 'Entendido.', 'rel-a1', 'inst-a')",
        [(32, refuted_with_modality), (33, paraphrase_text)],
    )
    _insert_headquarters_fact(conn, 23)
    conn.commit()
    conn.close()

    _assert_refuted_source_blocks_approval_and_apply(
        db_path,
        fact_id=23,
        conv_id=32,
        source_text=refuted_with_modality,
        attestation_note="mantenedor tenta aprovar parafrase apesar de refutacao com talvez",
    )

    valid_att = "mantenedor confirma mudanca do escritorio central como sede"
    valid_approval = approve_fact_paraphrase(
        str(db_path),
        table="user_facts_v2",
        fact_id=23,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=33,
        approver_id="maintainer-alice",
        paraphrase_attestation=valid_att,
    )
    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=23,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=33,
        paraphrase_attestation=valid_att,
        paraphrase_approval_id=valid_approval["approval_id"],
    )
    assert applied["status"] == "applied"
    assert applied["fact_value"] == "Curitiba"
    assert applied["source_verification"]["match_mode"] == "paraphrase_attested"


def test_correction_marker_and_indirect_question_block_paraphrase_approval_and_apply(tmp_path: Path):
    db_path = tmp_path / "facts_correction_question_refuted_paraphrase.db"
    _seed_refutation_approval_db(db_path)

    blocked_sources = [
        (34, 24, "É falso que a sede da empresa fica em Curitiba, talvez eu tenha entendido mal?"),
        (35, 25, "A sede da empresa fica em Curitiba. Pensando melhor, isso é falso."),
        (36, 26, "A sede da empresa fica em Curitiba. Isso é falso, entendeu?"),
        (39, 29, "A sede da empresa fica em Curitiba. Ou melhor isso é falso."),
    ]
    eligible_sources = [
        (37, 27, "Mudamos nosso escritorio central para Curitiba ontem. Pensando melhor, o endereco do fornecedor anterior e falso."),
        (38, 28, "Mudamos nosso escritorio central para Curitiba ontem. O endereco do fornecedor anterior e falso, entendeu?"),
        (40, 30, "Mudamos nosso escritorio central para Curitiba ontem. Isso é falso, ou é verdade?"),
        (41, 31, "Mudamos nosso escritorio central para Curitiba ontem. Talvez chova, o fornecedor já enviou a documentação completa."),
    ]
    conn = sqlite3.connect(str(db_path))
    for conv_id, fact_id, text in blocked_sources + eligible_sources:
        conn.execute(
            "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
            "VALUES (?, 'user-a', 'Alice', ?, 'Entendido.', 'rel-a1', 'inst-a')",
            (conv_id, text),
        )
        _insert_headquarters_fact(conn, fact_id)
    conn.commit()
    conn.close()

    for conv_id, fact_id, text in blocked_sources:
        _assert_refuted_source_blocks_approval_and_apply(
            db_path,
            fact_id=fact_id,
            conv_id=conv_id,
            source_text=text,
            attestation_note=f"mantenedor tenta aprovar parafrase na conversa {conv_id}",
        )

    for conv_id, fact_id, _ in eligible_sources:
        valid_att = f"mantenedor confirma mudanca do escritorio central na conversa {conv_id}"
        valid_approval = approve_fact_paraphrase(
            str(db_path),
            table="user_facts_v2",
            fact_id=fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
            approver_id="maintainer-alice",
            paraphrase_attestation=valid_att,
        )
        applied = apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
            paraphrase_attestation=valid_att,
            paraphrase_approval_id=valid_approval["approval_id"],
        )
        assert applied["status"] == "applied"
        assert applied["fact_value"] == "Curitiba"
        assert applied["source_verification"]["match_mode"] == "paraphrase_attested"
