"""M2 — autenticacao efetiva: claims falsificados de instancia/Relation.

Garantia do contrato M0 (principio 2) e da Secao 5.1 do mestre: IDs
fornecidos pelo cliente sao atributos, nunca prova de acesso. Este arquivo
prova que o circuito de interioridade recusa claims falsificados de
`agent_instance` e `relation_id` em toda operacao de escrita
(`agent_instance_authentication_mismatch` /
`relation_scope_required_for_production` / posse nao verificavel
`consent_gate_unavailable_for_relation_scope`) e que a leitura devolve o
envelope fechado — nada lido, nada afirmado. A resposta externa e UNIFORME:
ID inexistente, ID de outro participante e ID de outra instancia respondem
todos a mesma sentinela, sem oraculo de existencia de Relation alheia, e a
posse so e aceita com verificacao efetiva (leitor + resolvedor canonico).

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
    INSTANCE_AUTH_MISMATCH,
)

_INSTANCE_A = "jung_m2_a"
_INSTANCE_B = "jung_m2_b"
_SCOPE_REQUIRED = "relation_scope_required_for_production"

MARK_A = "SEGREDO_DA_INSTANCIA_A_NAO_PODE_VAZAR"
MARK_B = "SEGREDO_DA_INSTANCIA_B_NAO_PODE_VAZAR"
MARK_CAROL = "SEGREDO_DA_RELACAO_DA_CAROL_NAO_PODE_VAZAR"


def _db(tmp_path):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "falsified.db"), check_same_thread=False)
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
    circuit_a = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_B)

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
    }


def _assert_nothing_written(db, before):
    after = {
        table: int(db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in before
    }
    assert after == before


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


def test_falsified_instance_claim_rejected_on_every_write(scenario):
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    before = _snapshot(db)

    for claimed in (_INSTANCE_B, "jung_m2_forjada", "qualquer_outra"):
        with pytest.raises(ValueError, match=INSTANCE_AUTH_MISMATCH):
            circuit_a.intake_experience(
                participant_user_id="alice",
                content=f"{MARK_A} experiencia com instancia forjada",
                source_refs=[f"conversation#{scenario['conv_a']}"],
                idempotency_key=f"exp-forjada-{claimed}",
                relation_id=scenario["rel_a"],
                agent_instance=claimed,
            )
        with pytest.raises(ValueError, match=INSTANCE_AUTH_MISMATCH):
            circuit_a.propose_question(
                participant_user_id="alice",
                topic="memoria",
                the_gap="questao com instancia forjada",
                question_kind="sense_question",
                source_kind="conversation",
                relevance_justification="teste de autenticacao",
                source_refs=[f"conversation#{scenario['conv_a']}"],
                relation_id=scenario["rel_a"],
                agent_instance=claimed,
            )
        with pytest.raises(ValueError, match=INSTANCE_AUTH_MISMATCH):
            circuit_a.elaborate(
                participant_user_id="alice",
                idempotency_key=f"elab-forjada-{claimed}",
                source_refs=[f"conversation#{scenario['conv_a']}"],
                relation_id=scenario["rel_a"],
                agent_instance=claimed,
                subject="assunto com instancia forjada",
            )
        with pytest.raises(ValueError, match=INSTANCE_AUTH_MISMATCH):
            circuit_a.revise_question(
                gap_id=1,
                new_state="answered",
                participant_user_id="alice",
                relation_id=scenario["rel_a"],
                agent_instance=claimed,
            )

    _assert_nothing_written(db, before)


def test_falsified_instance_claim_reads_nothing(scenario):
    circuit_a = scenario["circuit_a"]
    ctx = circuit_a.retrieve_context(
        participant_user_id="alice",
        relation_id=scenario["rel_a"],
        agent_instance=_INSTANCE_B,
    )
    assert ctx["items"] == []
    assert ctx["reason"] == _SCOPE_REQUIRED
    dump = json.dumps(ctx, ensure_ascii=False)
    assert MARK_B not in dump and MARK_A not in dump and MARK_CAROL not in dump


def test_unverified_relation_id_rejected_without_existence_oracle(scenario):
    """Claim sem cadastro recusa igual a ausencia de Relation (sem oraculo)."""
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    before = _snapshot(db)

    with pytest.raises(ValueError) as excinfo:
        circuit_a.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_A} experiencia com relation forjada",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            idempotency_key="exp-rel-forjada",
            relation_id="relation-que-nao-existe",
        )
    assert str(excinfo.value) == _SCOPE_REQUIRED

    with pytest.raises(ValueError, match=_SCOPE_REQUIRED):
        circuit_a.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-rel-forjada",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            relation_id="relation-que-nao-existe",
            subject="assunto com relation forjada",
        )

    _assert_nothing_written(db, before)
    ctx = circuit_a.retrieve_context(
        participant_user_id="alice",
        relation_id="relation-que-nao-existe",
    )
    assert ctx["items"] == [] and ctx["reason"] == _SCOPE_REQUIRED
    dump = json.dumps(ctx, ensure_ascii=False)
    assert MARK_A not in dump and MARK_B not in dump and MARK_CAROL not in dump


def test_other_participant_relation_id_rejected(scenario):
    """ID de outra pessoa responde exatamente como ID inexistente (uniforme)."""
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    before = _snapshot(db)

    with pytest.raises(ValueError) as excinfo:
        circuit_a.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_A} experiencia com relation alheia",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            idempotency_key="exp-rel-alheia",
            relation_id=scenario["rel_carol"],
        )
    assert str(excinfo.value) == _SCOPE_REQUIRED
    with pytest.raises(ValueError) as excinfo:
        circuit_a.propose_question(
            participant_user_id="alice",
            topic="memoria",
            the_gap="questao com relation alheia",
            question_kind="sense_question",
            source_kind="conversation",
            relevance_justification="teste de posse",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            relation_id=scenario["rel_carol"],
        )
    assert str(excinfo.value) == _SCOPE_REQUIRED

    _assert_nothing_written(db, before)
    ctx = circuit_a.retrieve_context(
        participant_user_id="alice",
        relation_id=scenario["rel_carol"],
    )
    assert ctx["items"] == []
    assert ctx["reason"] == _SCOPE_REQUIRED
    assert MARK_CAROL not in json.dumps(ctx, ensure_ascii=False)


def test_other_instance_relation_id_rejected(scenario):
    """A propria alice nao usa a Relation da instancia B no circuito A."""
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    before = _snapshot(db)

    with pytest.raises(ValueError) as excinfo:
        circuit_a.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_A} experiencia com relation de outra instancia",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            idempotency_key="exp-rel-outra-instancia",
            relation_id=scenario["rel_b"],
        )
    assert str(excinfo.value) == _SCOPE_REQUIRED
    with pytest.raises(ValueError) as excinfo:
        circuit_a.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-rel-outra-instancia",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            relation_id=scenario["rel_b"],
            subject="assunto com relation de outra instancia",
        )
    assert str(excinfo.value) == _SCOPE_REQUIRED

    _assert_nothing_written(db, before)
    ctx = circuit_a.retrieve_context(
        participant_user_id="alice",
        relation_id=scenario["rel_b"],
    )
    assert ctx["items"] == []
    assert ctx["reason"] == _SCOPE_REQUIRED
    assert MARK_B not in json.dumps(ctx, ensure_ascii=False)


def test_unidentified_participant_neither_produces_nor_reads(scenario):
    db, circuit_a = scenario["db"], scenario["circuit_a"]
    before = _snapshot(db)

    with pytest.raises(ValueError, match=_SCOPE_REQUIRED):
        circuit_a.intake_experience(
            participant_user_id="",
            content=f"{MARK_A} experiencia sem participante",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            idempotency_key="exp-sem-participante",
            relation_id=scenario["rel_a"],
        )

    _assert_nothing_written(db, before)
    ctx = circuit_a.retrieve_context(participant_user_id="", relation_id=scenario["rel_a"])
    assert ctx["items"] == []
    assert ctx["reason"] == _SCOPE_REQUIRED
    assert MARK_A not in json.dumps(ctx, ensure_ascii=False)
