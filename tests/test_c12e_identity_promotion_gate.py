"""C12e/M2 — Consolidação de identidade fechada sobre o veredito R3a.

Texto incompleto ou hipótese sem evidência corroboradora não chega à
identidade nuclear (`agent_identity_core`); cada decisão fica na trilha de
revisão (`agent_identity_promotion_reviews`), com proveniência, isolamento por
instância/Relation e fail-closed quando o veredito falha.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import types
from pathlib import Path

import pytest

openai_stub = types.ModuleType("openai")
openai_stub.OpenAI = object
if not hasattr(sys.modules.get("openai"), "OpenAI"):
    sys.modules["openai"] = openai_stub
anthropic_stub = types.ModuleType("anthropic")
anthropic_stub.Anthropic = object
if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
    sys.modules["anthropic"] = anthropic_stub

import agent_identity_extractor  # noqa: E402
from agent_identity_extractor import AgentIdentityExtractor  # noqa: E402
from core.database import HybridDatabaseManager  # noqa: E402
from core.db.cognitive_ownership import (  # noqa: E402
    EPISTEMIC_DOMAIN_CONCEPT,
    EPISTEMIC_EPISODIC_SYMBOL,
    EPISTEMIC_HEURISTIC_PROMOTED,
    EPISTEMIC_INCOMPLETE,
    EPISTEMIC_SUSTAINED_IDENTITY,
    IDENTITY_CONSOLIDATION_POLICY,
)

CLAIM = "Eu valorizo sustentar uma escuta rigorosa e honesta nas interacoes."
TRUNCATED_CLAIM = "Eu tendo a sustentar o intervalo de"
SYMBOL_CLAIM = "Um relogio de areia submerso na neblina silenciosa da madrugada."
DOMAIN_CLAIM = "Para Bergson, a duracao real distingue o tempo vivido da espacializacao mecanica."


def _db(tmp_path: Path, agent_instance: str = "instance_a") -> HybridDatabaseManager:
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "promotion_gate.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.RLock()
    db.agent_instance = agent_instance
    db._init_sqlite_schema()
    migration = Path(__file__).resolve().parents[1] / "migrations" / "006_agent_identity_nuclear.sql"
    db.conn.executescript(migration.read_text(encoding="utf-8"))
    db._init_sqlite_schema()
    return db


def _extractor(db: HybridDatabaseManager) -> AgentIdentityExtractor:
    extractor = AgentIdentityExtractor.__new__(AgentIdentityExtractor)
    extractor.db = db
    return extractor


def _nuclear_payload(conversation_id: str, participant: str, content: str, certainty: float = 0.9):
    return {
        "conversation_id": conversation_id,
        "participant_user_id": participant,
        "nuclear": [{"type": "value", "content": content, "certainty": certainty}],
    }


def _reviews(conn: sqlite3.Connection, content: str):
    return conn.execute(
        """
        SELECT decision, reason, epistemic_status, policy_version, evidence_count,
               source_ref, agent_instance, origin_relation_id, origin_participant_user_id
        FROM agent_identity_promotion_reviews
        WHERE content = ?
        ORDER BY id ASC
        """,
        (content,),
    ).fetchall()


def _core_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM agent_identity_core").fetchone()[0]


def test_incomplete_text_never_reaches_nuclear_core_and_stays_audited(tmp_path):
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)

    for conversation_id in ("100", "101"):
        assert extractor.store_extracted_identity(
            _nuclear_payload(conversation_id, "user_a", TRUNCATED_CLAIM)
        ) is True

    assert _core_count(db.conn) == 0
    rows = _reviews(db.conn, TRUNCATED_CLAIM)
    assert [row["decision"] for row in rows] == ["deferred", "deferred"]
    assert {row["reason"] for row in rows} == {"incomplete_content:missing_terminal_punctuation"}
    assert {row["epistemic_status"] for row in rows} == {EPISTEMIC_INCOMPLETE}
    assert {row["policy_version"] for row in rows} == {IDENTITY_CONSOLIDATION_POLICY.policy_version}
    assert {row["source_ref"] for row in rows} == {"conversation#100", "conversation#101"}


def test_single_source_hypothesis_defers_until_corroborated_then_promotes(tmp_path):
    db = _db(tmp_path)
    relation_a = db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)

    # Primeira observação: hipótese com uma única fonte não vira núcleo.
    assert extractor.store_extracted_identity(_nuclear_payload("200", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 0
    first = _reviews(db.conn, CLAIM)[-1]
    assert first["decision"] == "deferred"
    assert first["reason"] == "insufficient_supporting_evidence"
    assert first["epistemic_status"] == EPISTEMIC_SUSTAINED_IDENTITY
    assert first["evidence_count"] == 1

    # Segunda conversa distinta corrobora e promove com proveniência completa.
    assert extractor.store_extracted_identity(_nuclear_payload("201", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 1
    row = db.conn.execute(
        """
        SELECT attribute_type, certainty, source_refs_json, provenance_json,
               ownership_class, origin_class, origin_relation_id,
               origin_participant_user_id, supporting_conversation_ids
        FROM agent_identity_core WHERE content = ?
        """,
        (CLAIM,),
    ).fetchone()
    assert row["attribute_type"] == "value"
    assert row["certainty"] == IDENTITY_CONSOLIDATION_POLICY.compute_certainty(
        depth_score=0.0, novelty_score=0.0, evidence_count=2, maturation_days=0
    )
    assert row["ownership_class"] == "instance_global"
    assert row["origin_class"] == "relation_private"
    assert row["origin_relation_id"] == relation_a
    assert row["origin_participant_user_id"] == "user_a"
    assert sorted(json.loads(row["source_refs_json"])) == [
        "conversation#200",
        "conversation#201",
    ]
    assert sorted(json.loads(row["supporting_conversation_ids"])) == ["200", "201"]

    provenance = json.loads(row["provenance_json"])
    assert provenance["epistemic_status"] == EPISTEMIC_HEURISTIC_PROMOTED
    assert provenance["confidence_policy"] == IDENTITY_CONSOLIDATION_POLICY.policy_version
    assert provenance["promotion_reason"] == "sustained_identity_claim_verified"
    assert provenance["evidence_count"] == 2

    promoted = _reviews(db.conn, CLAIM)[-1]
    assert promoted["decision"] == "promoted"
    assert promoted["reason"] == "sustained_identity_claim_verified"
    assert promoted["evidence_count"] == 2


def test_replay_of_same_conversation_reaffirms_without_duplicating_row_or_origin(tmp_path):
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)
    extractor.store_extracted_identity(_nuclear_payload("210", "user_a", CLAIM))
    extractor.store_extracted_identity(_nuclear_payload("211", "user_a", CLAIM))

    # Replay da mesma conversa: reafirma sem duplicar linha nem origem.
    assert extractor.store_extracted_identity(_nuclear_payload("211", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 1
    row = db.conn.execute(
        "SELECT source_refs_json, supporting_conversation_ids FROM agent_identity_core"
    ).fetchone()
    assert sorted(json.loads(row["source_refs_json"])) == [
        "conversation#210",
        "conversation#211",
    ]
    assert sorted(json.loads(row["supporting_conversation_ids"])) == ["210", "211"]


@pytest.mark.parametrize(
    "content,expected_reason,expected_epistemic",
    [
        (SYMBOL_CLAIM, "episodic_symbol_not_identity_claim", EPISTEMIC_EPISODIC_SYMBOL),
        (DOMAIN_CLAIM, "domain_concept_not_identity_claim", EPISTEMIC_DOMAIN_CONCEPT),
    ],
)
def test_episodic_symbol_and_domain_concept_are_not_promoted(
    tmp_path, content, expected_reason, expected_epistemic
):
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)
    for conversation_id in ("300", "301"):
        extractor.store_extracted_identity(_nuclear_payload(conversation_id, "user_a", content))

    assert _core_count(db.conn) == 0
    rows = _reviews(db.conn, content)
    assert [row["decision"] for row in rows] == ["deferred", "deferred"]
    assert {row["reason"] for row in rows} == {expected_reason}
    assert {row["epistemic_status"] for row in rows} == {expected_epistemic}


def test_low_certainty_extraction_stays_deferred_and_audited(tmp_path):
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)
    assert extractor.store_extracted_identity(
        _nuclear_payload("320", "user_a", CLAIM, certainty=0.4)
    ) is True

    assert _core_count(db.conn) == 0
    row = _reviews(db.conn, CLAIM)[-1]
    assert row["decision"] == "deferred"
    assert row["reason"] == "extraction_certainty_below_floor"


def test_evidence_and_reviews_stay_inside_instance_and_relation(tmp_path):
    db = _db(tmp_path)
    relation_a = db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    relation_b = db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_b",
        consent_status="granted",
    )
    db.register_agent_relation(
        agent_instance="instance_b", participant_user_id="user_a",
        consent_status="granted",
    )
    db_other = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db_other.conn = db.conn
    db_other._lock = threading.RLock()
    db_other.agent_instance = "instance_b"

    extractor_a = _extractor(db)
    extractor_b = _extractor(db_other)

    # Mesmo claim em escopos distintos: cada escopo só vê a própria evidência.
    assert extractor_a.store_extracted_identity(_nuclear_payload("400", "user_a", CLAIM)) is True
    assert extractor_a.store_extracted_identity(_nuclear_payload("401", "user_b", CLAIM)) is True
    assert extractor_b.store_extracted_identity(_nuclear_payload("402", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 0
    for participant, source_ref in (("user_a", "conversation#400"), ("user_b", "conversation#401")):
        row = db.conn.execute(
            """
            SELECT decision, reason, evidence_count, agent_instance, origin_relation_id,
                   origin_participant_user_id
            FROM agent_identity_promotion_reviews
            WHERE content = ? AND source_ref = ?
            """,
            (CLAIM, source_ref),
        ).fetchone()
        assert row["decision"] == "deferred"
        assert row["reason"] == "insufficient_supporting_evidence"
        assert row["evidence_count"] == 1
        assert row["origin_participant_user_id"] == participant
    other_instance = db.conn.execute(
        """
        SELECT decision, reason, evidence_count, agent_instance
        FROM agent_identity_promotion_reviews
        WHERE content = ? AND source_ref = 'conversation#402'
        """,
        (CLAIM,),
    ).fetchone()
    assert other_instance["decision"] == "deferred"
    assert other_instance["reason"] == "insufficient_supporting_evidence"
    assert other_instance["evidence_count"] == 1
    assert other_instance["agent_instance"] == "instance_b"

    # Nova observação em relation_a corrobora APENAS o escopo dela.
    assert extractor_a.store_extracted_identity(_nuclear_payload("403", "user_a", CLAIM)) is True
    rows = db.conn.execute(
        "SELECT agent_instance, origin_relation_id, origin_participant_user_id FROM agent_identity_core"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["agent_instance"] == "instance_a"
    assert rows[0]["origin_relation_id"] == relation_a
    assert rows[0]["origin_participant_user_id"] == "user_a"
    assert relation_b != relation_a


def test_gate_failure_fails_closed_without_writing_nuclear(tmp_path, monkeypatch):
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)

    def _boom(**_kwargs):
        raise RuntimeError("gate_offline")

    monkeypatch.setattr(agent_identity_extractor, "assess_identity_promotion", _boom)
    payload = _nuclear_payload("500", "user_a", CLAIM)
    payload["relational"] = [
        {"relation_type": "stance", "target": "user_a", "content": "facet-a", "salience": 0.99},
    ]
    assert extractor.store_extracted_identity(payload) is True

    # Fail-closed: sem veredito não há promoção, e a falha fica auditável.
    assert _core_count(db.conn) == 0
    row = _reviews(db.conn, CLAIM)[-1]
    assert row["decision"] == "refused"
    assert row["reason"] == "promotion_gate_unavailable"
    # A falha do gate nuclear não derruba as demais categorias.
    facet = db.conn.execute(
        "SELECT ownership_class FROM agent_relational_identity WHERE identity_content = ?",
        ("facet-a",),
    ).fetchone()
    assert facet["ownership_class"] == "relation_private"


def test_gate_failure_refusal_is_not_evidence_for_a_single_valid_observation(tmp_path, monkeypatch):
    """Revisão da PR #126: recusa por falha do gate não conta como evidência —
    uma recusa seguida de UMA observação válida não promove o claim."""
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)

    def _boom(**_kwargs):
        raise RuntimeError("gate_offline")

    with monkeypatch.context() as m:
        m.setattr(agent_identity_extractor, "assess_identity_promotion", _boom)
        assert extractor.store_extracted_identity(_nuclear_payload("800", "user_a", CLAIM)) is True
    assert _reviews(db.conn, CLAIM)[-1]["reason"] == "promotion_gate_unavailable"

    # A recusa não corrobora: UMA observação válida dá evidência 1, sem núcleo.
    assert extractor.store_extracted_identity(_nuclear_payload("801", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 0
    single = _reviews(db.conn, CLAIM)[-1]
    assert single["decision"] == "deferred"
    assert single["reason"] == "insufficient_supporting_evidence"
    assert single["evidence_count"] == 1

    # Observações elegíveis seguem contando: a segunda válida promove.
    assert extractor.store_extracted_identity(_nuclear_payload("802", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 1
    promoted = _reviews(db.conn, CLAIM)[-1]
    assert promoted["decision"] == "promoted"
    assert promoted["evidence_count"] == 2


def test_below_floor_refusal_is_not_evidence_for_a_single_valid_observation(tmp_path):
    """Revisão da PR #126: extração com certeza abaixo do piso é recusa e não
    conta como evidência — uma recusa seguida de UMA observação válida não
    promove o claim."""
    db = _db(tmp_path)
    db.register_agent_relation(
        agent_instance="instance_a", participant_user_id="user_a",
        consent_status="granted",
    )
    extractor = _extractor(db)

    assert extractor.store_extracted_identity(
        _nuclear_payload("810", "user_a", CLAIM, certainty=0.4)
    ) is True
    assert _reviews(db.conn, CLAIM)[-1]["reason"] == "extraction_certainty_below_floor"

    assert extractor.store_extracted_identity(_nuclear_payload("811", "user_a", CLAIM)) is True
    assert _core_count(db.conn) == 0
    single = _reviews(db.conn, CLAIM)[-1]
    assert single["decision"] == "deferred"
    assert single["reason"] == "insufficient_supporting_evidence"
    assert single["evidence_count"] == 1
