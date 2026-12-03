"""M2 — verificacao efetiva de posse de Relation e resposta externa uniforme.

Complemento de `tests/test_m2_falsified_scope_ids.py` (correcoes de revisao):
prova que um `relation_id` de cliente so resolve escopo com POSSE provada —
cadastro existente e (participante, instancia) confirmados pelo resolvedor
canonico (`resolve_relation_id`) — e que, quando a posse nao pode ser provada
(leitor presente, resolvedor ausente), o claim e recusado: nao verificavel
nunca e consentimento.

Prova tambem que a resposta externa e UNIFORME, sem oraculo de existencia de
Relation alheia: ID inexistente, ID de outro participante e ID de outra
instancia respondem exatamente a mesma sentinela em toda operacao de escrita
(`relation_scope_required_for_production`) — intake, propose, revise e
elaborate — sem gravar nada e sem chamar o gerador de vozes, e devolvem o
mesmo envelope fechado na leitura. E que `question.revise` exige Relation
resolvida e elegivel: participante sem Relation nao altera a questao global
sem Relation, e a recusa nao escreve nada.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import json
import sqlite3
import sys
import threading

import pytest

# `core/__init__` importa `core.embeddings` (`from openai import OpenAI`);
# o stub do conftest nao traz o atributo. Mesmo padrao dos demais testes.
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.database import HybridDatabaseManager  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402
from engines.interiority_scope import (  # noqa: E402
    resolve_verified_origin,
    verify_relation_claim,
)

_INSTANCE_A = "jung_m2_v_a"
_INSTANCE_B = "jung_m2_v_b"
_SCOPE_REQUIRED = "relation_scope_required_for_production"
_CONSENT_UNAVAILABLE = "consent_gate_unavailable_for_relation_scope"

MARK_A = "SEGREDO_DA_INSTANCIA_A_NAO_PODE_VAZAR"
MARK_B = "SEGREDO_DA_INSTANCIA_B_NAO_PODE_VAZAR"
MARK_CAROL = "SEGREDO_DA_RELACAO_DA_CAROL_NAO_PODE_VAZAR"


def _db(tmp_path):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "scope_verification.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    return db


def _register(db, participant, *, instance):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status="active",
        consent_status="granted",
    )


def _conversation(db, rel, *, instance, user):
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user, user, "pergunta", "resposta", rel, instance),
    )
    db.conn.commit()
    return int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _generator(voice, payload):
    return f"voz {voice} gerada no escopo verificado"


class _RecordingGenerator:
    """Gerador de vozes que registra chamadas (prova de que nada foi gerado)."""

    def __init__(self) -> None:
        self.calls = []

    def __call__(self, voice, payload):
        self.calls.append(str(voice))
        return f"voz {voice} gerada no escopo verificado"


@pytest.fixture()
def scenario(tmp_path):
    """Duas instancias no mesmo banco: alice participa das duas, carol so da A."""
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    conv_b = _conversation(db, rel_b, instance=_INSTANCE_B, user="alice")
    conv_carol = _conversation(db, rel_carol, instance=_INSTANCE_A, user="carol")
    recorder = _RecordingGenerator()
    circuit_a = InteriorityCircuit(db, recorder, agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, recorder, agent_instance=_INSTANCE_B)

    # Material real em cada escopo: o que um claim falsificado tenta alcancar.
    circuit_a.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_A} experiencia de alice na instancia A",
        source_refs=[f"conversation#{conv_a}"],
        idempotency_key="exp-a",
        relation_id=rel_a,
    )
    circuit_b.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_B} experiencia de alice na instancia B",
        source_refs=[f"conversation#{conv_b}"],
        idempotency_key="exp-b",
        relation_id=rel_b,
    )
    circuit_a.intake_experience(
        participant_user_id="carol",
        content=f"{MARK_CAROL} experiencia de carol na instancia A",
        source_refs=[f"conversation#{conv_carol}"],
        idempotency_key="exp-carol",
        relation_id=rel_carol,
    )
    return {
        "db": db,
        "rel_a": rel_a,
        "rel_b": rel_b,
        "rel_carol": rel_carol,
        "conv_a": conv_a,
        "conv_carol": conv_carol,
        "circuit_a": circuit_a,
        "circuit_b": circuit_b,
        "generator": recorder,
    }


def _snapshot(db):
    return {
        table: int(db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in (
            "interiority_experiences",
            "interiority_elaborations",
            "interiority_voices",
            "knowledge_gaps",
        )
    }


def _assert_nothing_written(db, before):
    after = {
        table: int(db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in before
    }
    assert after == before


class _ReaderWithoutResolver:
    """Banco com leitor de cadastro e SEM resolvedor canonico de posse."""

    resolve_relation_id = None

    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)


def _global_question(db, *, instance):
    """Questao global do R1 (sem Relation) registrada direto no schema."""
    cursor = db.conn.execute(
        "INSERT INTO knowledge_gaps"
        " (user_id, agent_instance, ownership_class, origin_class,"
        "  origin_relation_id, origin_participant_user_id, source_refs_json,"
        "  provenance_json, topic, the_gap, importance_score, question_kind,"
        "  question_state, question_version, question_support_json)"
        " VALUES (?, ?, 'instance_global', 'instance_global', NULL, NULL,"
        "  '[]', '{}', 'memoria', 'questao global sem Relation', 0.5,"
        "  'sense_question', 'active', 1, '{}')",
        ("ghost", instance),
    )
    db.conn.commit()
    return int(cursor.lastrowid)


def _question_row(db, gap_id):
    row = db.conn.execute(
        "SELECT question_state, question_version, question_state_reason,"
        "       question_interpretation_json, relevance_justification,"
        "       origin_relation_id"
        " FROM knowledge_gaps WHERE id = ?",
        (gap_id,),
    ).fetchone()
    return tuple(row) if row is not None else None


def _revisions_count(db, gap_id):
    return int(
        db.conn.execute(
            "SELECT COUNT(*) FROM knowledge_gap_revisions WHERE gap_id = ?",
            (gap_id,),
        ).fetchone()[0]
    )


def test_relation_claim_responses_uniform_without_existence_oracle(scenario):
    """Inexistente, alheio e de outra instancia respondem IGUAL (sem oraculo)."""
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    claims = {
        "inexistente": "relation-que-nao-existe",
        "de_outro_participante": scenario["rel_carol"],
        "de_outra_instancia": scenario["rel_b"],
    }
    before = _snapshot(db)

    write_refusals = {}
    read_envelopes = {}
    for label, claim in claims.items():
        messages = []
        for operation in (
            lambda claim_id: circuit_a.intake_experience(
                participant_user_id="alice",
                content=f"{MARK_A} experiencia com claim {label}",
                source_refs=[f"conversation#{scenario['conv_a']}"],
                idempotency_key=f"exp-uniforme-{label}",
                relation_id=claim_id,
            ),
            lambda claim_id: circuit_a.propose_question(
                participant_user_id="alice",
                topic="memoria",
                the_gap=f"questao com claim {label}",
                question_kind="sense_question",
                source_kind="conversation",
                relevance_justification="teste de uniformidade",
                source_refs=[f"conversation#{scenario['conv_a']}"],
                relation_id=claim_id,
            ),
            lambda claim_id: circuit_a.revise_question(
                gap_id=1,
                new_state="investigating",
                participant_user_id="alice",
                relation_id=claim_id,
            ),
            lambda claim_id: circuit_a.elaborate(
                participant_user_id="alice",
                idempotency_key=f"elab-uniforme-{label}",
                source_refs=[f"conversation#{scenario['conv_a']}"],
                relation_id=claim_id,
                subject=f"assunto com claim {label}",
            ),
        ):
            with pytest.raises(ValueError) as excinfo:
                operation(claim)
            messages.append(str(excinfo.value))
        write_refusals[label] = messages
        read_envelopes[label] = circuit_a.retrieve_context(
            participant_user_id="alice", relation_id=claim
        )

    # Toda escrita (intake, propose, revise, elaborate) responde a MESMA
    # sentinela canonica, em toda operacao.
    assert all(msgs == [_SCOPE_REQUIRED] * 4 for msgs in write_refusals.values())
    assert len({tuple(msgs) for msgs in write_refusals.values()}) == 1
    # Toda leitura devolve o MESMO envelope fechado (byte a byte).
    assert len({json.dumps(env, sort_keys=True) for env in read_envelopes.values()}) == 1
    for env in read_envelopes.values():
        assert env["items"] == []
        assert env["reason"] == _SCOPE_REQUIRED

    _assert_nothing_written(db, before)
    # Nada gravado e nenhuma voz gerada: o gerador nunca e alcancado.
    assert scenario["generator"].calls == []
    dump = json.dumps(read_envelopes, ensure_ascii=False)
    assert MARK_A not in dump and MARK_B not in dump and MARK_CAROL not in dump


def test_relation_claim_requires_effective_verification(scenario):
    """Leitor presente e resolvedor ausente: posse nao provavel — recusa."""
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    reader_only = _ReaderWithoutResolver(db)
    before = _snapshot(db)

    # Sem o resolvedor canonico nao ha como conferir participante/instancia,
    # e nao verificavel nunca e consentimento: ate o claim da PROPRIA
    # Relation e recusado, com a mesma resposta dos demais (sem oraculo).
    refusals = set()
    for claim in (scenario["rel_a"], scenario["rel_carol"], "relation-que-nao-existe"):
        with pytest.raises(ValueError) as excinfo:
            verify_relation_claim(
                reader_only,
                participant_user_id="alice",
                instance=_INSTANCE_A,
                relation_id=claim,
            )
        refusals.add(str(excinfo.value))
    assert refusals == {_CONSENT_UNAVAILABLE}

    with pytest.raises(ValueError) as excinfo:
        resolve_verified_origin(
            reader_only,
            participant_user_id="alice",
            relation_id=scenario["rel_a"],
            bound_instance=_INSTANCE_A,
        )
    assert str(excinfo.value) == _CONSENT_UNAVAILABLE

    # E a escrita do circuito sobre esse banco tambem e recusada.
    circuit = InteriorityCircuit(reader_only, _generator, agent_instance=_INSTANCE_A)
    with pytest.raises(ValueError) as excinfo:
        circuit.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_A} experiencia sem resolvedor de posse",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            idempotency_key="exp-sem-resolvedor",
            relation_id=scenario["rel_a"],
        )
    assert str(excinfo.value) == _CONSENT_UNAVAILABLE

    _assert_nothing_written(db, before)


def test_revise_question_requires_resolved_eligible_relation(scenario):
    """Sem Relation resolvida e elegivel, nenhuma questao e alterada."""
    db, circuit_a = scenario["db"], scenario["circuit_a"]

    # Participante sem Relation nenhuma nao altera a questao global sem Relation.
    gap_global = _global_question(db, instance=_INSTANCE_A)
    before_global = _question_row(db, gap_global)
    before_global_revisions = _revisions_count(db, gap_global)
    with pytest.raises(ValueError) as excinfo:
        circuit_a.revise_question(
            gap_id=gap_global,
            new_state="investigating",
            participant_user_id="ghost",
        )
    assert str(excinfo.value) == _SCOPE_REQUIRED
    assert _question_row(db, gap_global) == before_global
    assert _revisions_count(db, gap_global) == before_global_revisions

    # Relation revogada nao e elegivel: a questao propria tambem fica intacta.
    proposed = circuit_a.propose_question(
        participant_user_id="alice",
        topic="memoria",
        the_gap="questao propria antes da revogacao",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="teste de elegibilidade",
        source_refs=[f"conversation#{scenario['conv_a']}"],
        relation_id=scenario["rel_a"],
    )
    gap_relation = proposed["gap_id"]
    db.conn.execute(
        "UPDATE agent_relations SET consent_status = 'revoked' WHERE relation_id = ?",
        (scenario["rel_a"],),
    )
    db.conn.commit()
    before_relation = _question_row(db, gap_relation)
    before_relation_revisions = _revisions_count(db, gap_relation)

    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit_a.revise_question(
            gap_id=gap_relation,
            new_state="investigating",
            participant_user_id="alice",
            relation_id=scenario["rel_a"],
        )
    assert _question_row(db, gap_relation) == before_relation
    assert _revisions_count(db, gap_relation) == before_relation_revisions
