"""M2 — retratacao e correcao de material derivado do circuito M1 (item 3).

Cobre o corte `docs/M2_CORRECAO_DERIVACOES.md`: pedido com proveniencia e
trilha de revisao proprias, propagacao rastreavel ate a fonte e suas
derivacoes, recuperacao bloqueada com reconciliacao pendente, isolamento
entre instancias e Relations, preservacao dos demais escopos, repeticao
idempotente, falhas observaveis e expurgo por Relation do ledger.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time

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
from core.db import (  # noqa: E402
    derived_correction_records,
    derived_correction_resolve,
    derived_corrections,
    interiority_elaborations,
    interiority_store,
    knowledge_question_links,
    knowledge_questions,
    knowledge_unit_index,
    processing_queue,
)
from core.db.derived_correction_records import (  # noqa: E402
    create_captured_elaboration,
    record_captured_voice,
)
from core.db.derived_corrections import (  # noqa: E402
    ACTION_CORRECTION,
    ACTION_RETRACTION,
    STATE_PENDING,
    STATE_RETRACTED,
    STATE_RETAINED,
)
from core.db.erase import (  # noqa: E402
    _ERASE_FIELDS,
    erase_relation,
    preserved_field,
    verify_relation_erase,
)
from core.db.interiority_records import record_voice  # noqa: E402
from engines import interiority_context, interiority_elaborate, interiority_voices  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

_INSTANCE_A = "jung_m2d_a"
_INSTANCE_B = "jung_m2d_b"

# Marcadores unicos por escopo: qualquer cruzamento aparece como texto
# literal no recorte e falha o teste.
MARK_ALICE = "SEGREDO_DA_ALICE_CORRECAO_DERIVADA"
MARK_CAROL = "SEGREDO_DA_CAROL_NAO_PODE_VAZAR"
MARK_BOB = "SEGREDO_DA_INSTANCIA_B_NAO_PODE_VAZAR"
MARK_GAP = "PERGUNTA_PRIVADA_DA_ALICE_EM_CORRECAO"
MARK_RETIRADA = "EXPERIENCIA_RETRATADA_NAO_PODE_VAZAR"


def _db(tmp_path):
    """Um banco, duas instancias: tenancy so pelas colunas de escopo."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "m2d.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    return db


def _register(db, participant, *, instance, consent="granted", status="active"):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status=status,
        consent_status=consent,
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


def _generator(tag):
    def generator(voice, payload):
        return f"voz {voice} da {tag}"

    return generator


def _write(circuit, *, user, rel, conv, key, marker, tag):
    """Experiencia admitida + elaboracao completa, com marcador por escopo."""
    exp = circuit.intake_experience(
        participant_user_id=user,
        content=f"{marker}: experiencia privada de {user}",
        source_refs=[f"conversation#{conv}"],
        idempotency_key=f"exp-{key}",
        relation_id=rel,
    )
    elab = circuit.elaborate(
        participant_user_id=user,
        idempotency_key=f"elab-{key}",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp["experience_id"],
        subject=f"assunto privado de {user} em {tag}",
    )
    return exp, elab


def _count(db, table, **filters):
    clauses = " AND ".join(f"{col} = ?" for col in filters)
    where = f" WHERE {clauses}" if clauses else ""
    row = db.conn.execute(
        f"SELECT COUNT(*) FROM {table}{where}", tuple(filters.values())
    ).fetchone()
    return int(row[0])


def _decisions(impacts, decision, reason="revisao do material derivado"):
    return [
        {
            "record_kind": item["record_kind"],
            "record_id": item["record_id"],
            "decision": decision,
            "material_version": item["material_version"],
            "reason": reason,
        }
        for item in impacts
    ]


def _decision(db, record_kind, record_id, decision, reason=None):
    """Decisao amarrada a `material_version` VIGENTE do registro no ledger."""
    row = db.conn.execute(
        "SELECT material_version FROM derived_correction_impacts"
        " WHERE record_kind = ? AND record_id = ?",
        (record_kind, int(record_id)),
    ).fetchone()
    assert row is not None, f"impacto ausente: {record_kind}#{record_id}"
    payload = {
        "record_kind": record_kind,
        "record_id": int(record_id),
        "decision": decision,
        "material_version": int(row["material_version"]),
    }
    if reason is not None:
        payload["reason"] = reason
    return payload


def _dump(value):
    return json.dumps(value, ensure_ascii=False)


def _reader(tmp_path):
    """Leitor concorrente: outra conexao, enxerga apenas o commitado (M2)."""
    conn = sqlite3.connect(f"file:{tmp_path / 'm2d.db'}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _exposed_derivations(reader, experience_id):
    """Derivacoes COMMITADAS da fonte ja bloqueada por pedido, sem impacto.

    A garantia M2, item 3: a derivacao nunca fica visivel a outro leitor sem
    o bloqueio aplicado — a janela entre gravar e capturar nao existe.
    """
    return [
        int(row["id"])
        for row in reader.execute(
            "SELECT e.id FROM interiority_elaborations e"
            " WHERE e.experience_id = ?"
            "   AND EXISTS (SELECT 1 FROM derived_correction_impacts c"
            "               WHERE c.record_kind = 'experience'"
            "                 AND c.record_id = e.experience_id"
            "                 AND c.state IN ('pending', 'retracted'))"
            "   AND NOT EXISTS (SELECT 1 FROM derived_correction_impacts i"
            "                   WHERE i.record_kind = 'elaboration'"
            "                     AND i.record_id = e.id"
            "                     AND i.state IN ('pending', 'retracted'))",
            (int(experience_id),),
        ).fetchall()
    ]


def _exposed_voices(reader, experience_id):
    """Vozes COMMITADAS que nunca entraram na trilha do pedido que as cobre.

    A garantia da revisao: toda voz criada enquanto o pedido cobre a
    elaboracao nasce na trilha do pedido e fica bloqueada (`pending`) ate a
    decisao DELA — inclusive durante a geracao e mesmo com a revisao tendo
    marcado a elaboracao (ou a fonte) como `retained`. A voz commitada sem
    nenhum impacto esta visivel sem revisao: a janela entre gravar a voz e a
    captura final nao pode existir.
    """
    return [
        int(row["id"])
        for row in reader.execute(
            "SELECT v.id FROM interiority_voices v"
            " JOIN interiority_elaborations e ON e.id = v.elaboration_id"
            " WHERE e.experience_id = ?"
            "   AND EXISTS (SELECT 1 FROM derived_correction_impacts c"
            "               WHERE c.record_kind = 'elaboration'"
            "                 AND c.record_id = e.id)"
            "   AND NOT EXISTS (SELECT 1 FROM derived_correction_impacts i"
            "                   WHERE i.record_kind = 'voice'"
            "                     AND i.record_id = v.id)",
            (int(experience_id),),
        ).fetchall()
    ]


def _impact_states(db):
    """Estado de cada impacto do ledger, por registro (kind + id)."""
    return {
        (row["record_kind"], int(row["record_id"])): row["state"]
        for row in db.conn.execute(
            "SELECT record_kind, record_id, state FROM derived_correction_impacts"
        ).fetchall()
    }


# ---------------------------------------------------------------------------
# Correcao: bloqueio de recuperacao ate a reconciliacao
# ---------------------------------------------------------------------------


def test_correction_blocks_reads_until_reconciliation_then_resumes(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice", instance=_INSTANCE_A)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    conv_alice = _conversation(db, rel_alice, instance=_INSTANCE_A, user="alice")
    conv_carol = _conversation(db, rel_carol, instance=_INSTANCE_A, user="carol")
    circuit = InteriorityCircuit(
        db, _generator("ALICE"), agent_instance=_INSTANCE_A
    )

    exp, elab = _write(
        circuit, user="alice", rel=rel_alice, conv=conv_alice, key="alice",
        marker=MARK_ALICE, tag="A",
    )
    _write(
        circuit, user="carol", rel=rel_carol, conv=conv_carol, key="carol",
        marker=MARK_CAROL, tag="A",
    )

    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-alice-1",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp["experience_id"],
        reason="conteudo atribuido a fonte errada; revisar derivacoes",
        source_refs=[f"conversation#{conv_alice}"],
        relation_id=rel_alice,
    )
    assert applied["reused"] is False
    assert applied["status"] == "pending_reconciliation"
    kinds = {(item["record_kind"], item["record_id"]) for item in applied["impacts"]}
    assert ("experience", exp["experience_id"]) in kinds
    assert ("elaboration", elab["elaboration_id"]) in kinds
    assert sum(1 for i in applied["impacts"] if i["record_kind"] == "voice") == 3
    assert all(item["state"] == "pending" for item in applied["impacts"])
    # Trilha: cada derivacao aponta a fonte imediata no circuito M1.
    elab_impact = next(
        item for item in applied["impacts"] if item["record_kind"] == "elaboration"
    )
    assert elab_impact["role"] == "derivation"
    assert elab_impact["upstream_kind"] == "experience"
    assert elab_impact["upstream_id"] == exp["experience_id"]

    # Leitura segura: nada do material pendente aparece, sem afirmar ausencia.
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel_alice)
    dump = _dump(ctx)
    assert MARK_ALICE not in dump
    assert "voz coro da ALICE" not in dump
    assert ctx["correction_withheld"] == {"pending": 5, "retracted": 0}

    # Escopo vizinho preservado.
    ctx_carol = circuit.retrieve_context(
        participant_user_id="carol", relation_id=rel_carol
    )
    dump_carol = _dump(ctx_carol)
    assert MARK_CAROL in dump_carol
    assert ctx_carol["correction_withheld"] == {"pending": 0, "retracted": 0}

    # Reconciliacao decidindo tudo como mantido: leitura volta.
    resolved = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=_decisions(applied["impacts"], STATE_RETAINED),
        relation_id=rel_alice,
    )
    assert resolved["status"] == "reconciled"
    assert resolved["pending"] == []

    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel_alice)
    dump2 = _dump(ctx2)
    assert MARK_ALICE in dump2
    assert "voz coro da ALICE" in dump2
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 0}


# ---------------------------------------------------------------------------
# Retratacao: material derivado retirado em definitivo, de forma idempotente
# ---------------------------------------------------------------------------


def test_retraction_withdraws_derived_material_and_is_idempotent(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)

    exp, elab = _write(
        circuit, user="alice", rel=rel, conv=conv, key="alice",
        marker=MARK_ALICE, tag="A",
    )
    request = dict(
        participant_user_id="alice",
        idempotency_key="retr-alice-1",
        action=ACTION_RETRACTION,
        target_kind="elaboration",
        target_id=elab["elaboration_id"],
        reason="retratacao: a elaboracao nao representa a fonte",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    applied = circuit.apply_correction(**request)

    # So o derivado: elaboracao (fonte do pedido) + 3 vozes; a experiencia
    # permanece e a trilha aponta a fonte imediata.
    assert applied["status"] == "reconciled"
    assert len(applied["impacts"]) == 4
    assert all(item["state"] == STATE_RETRACTED for item in applied["impacts"])
    source = next(item for item in applied["impacts"] if item["role"] == "source")
    assert source["record_kind"] == "elaboration"
    assert source["upstream_kind"] == "experience"
    assert source["upstream_id"] == exp["experience_id"]

    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert "voz coro da ALICE" not in dump
    assert MARK_ALICE in dump  # a FONTE permanece: so o derivado foi retratado
    assert ctx["correction_withheld"] == {"pending": 0, "retracted": 4}

    # Repeticao idempotente: mesma chave devolve o pedido original, sem
    # regravar nem recriar impactos.
    replay = circuit.apply_correction(**request)
    assert replay["reused"] is True
    assert replay["correction_id"] == applied["correction_id"]
    assert len(replay["impacts"]) == 4
    assert _count(db, "derived_corrections") == 1
    assert _count(db, "derived_correction_impacts") == 4

    # Retratacao ja resolvida: decisao conflitante e recusa observavel.
    with pytest.raises(ValueError, match="correction_impact_already_resolved"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                _decision(db, "elaboration", elab["elaboration_id"], STATE_RETAINED)
            ],
            relation_id=rel,
        )


# ---------------------------------------------------------------------------
# Reconciliacao: idempotencia, decisao parcial e falhas observaveis
# ---------------------------------------------------------------------------


def test_reconcile_replay_is_noop_and_failures_are_observable(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)

    exp, elab = _write(
        circuit, user="alice", rel=rel, conv=conv, key="alice",
        marker=MARK_ALICE, tag="A",
    )
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-alice-2",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp["experience_id"],
        reason="correcao alegada sobre a experiencia",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    impacts = applied["impacts"]
    source = next(item for item in impacts if item["role"] == "source")
    partial_decision = [
        {
            "record_kind": source["record_kind"],
            "record_id": source["record_id"],
            "decision": STATE_RETAINED,
            "material_version": source["material_version"],
            "reason": "fonte validada na revisao",
        }
    ]

    with pytest.raises(ValueError, match="correction_decisions_required"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[],
            relation_id=rel,
        )
    with pytest.raises(ValueError, match="correction_impact_unknown"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                {"record_kind": "experience", "record_id": 999999,
                 "decision": STATE_RETAINED}
            ],
            relation_id=rel,
        )
    with pytest.raises(ValueError, match="correction_decision_unknown"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                {"record_kind": source["record_kind"],
                 "record_id": source["record_id"], "decision": "manter"}
            ],
            relation_id=rel,
        )

    # Decisao parcial: fonte mantida volta a ser lida; derivacoes seguem
    # bloqueadas e o pedido continua pendente.
    partial = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=partial_decision,
        relation_id=rel,
    )
    assert partial["status"] == "pending_reconciliation"
    assert len(partial["pending"]) == 4
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert MARK_ALICE in dump
    assert "voz coro da ALICE" not in dump
    assert ctx["correction_withheld"] == {"pending": 4, "retracted": 0}

    # Repetir a MESMA decisao e no-op idempotente (nada regravado).
    again = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=partial_decision,
        relation_id=rel,
    )
    assert again["reused"] is True
    assert again["status"] == "pending_reconciliation"

    # Decisao conflitante sobre registro ja decidido: recusa observavel.
    with pytest.raises(ValueError, match="correction_impact_already_resolved"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                {"record_kind": source["record_kind"],
                 "record_id": source["record_id"], "decision": STATE_RETRACTED,
                 "material_version": source["material_version"]}
            ],
            relation_id=rel,
        )

    # Conclusao: derivacoes retiradas; pedido reconciliado e leitura coerente.
    rest = [
        {
            "record_kind": item["record_kind"],
            "record_id": item["record_id"],
            "decision": STATE_RETRACTED,
            "material_version": item["material_version"],
        }
        for item in impacts
        if item["role"] == "derivation"
    ]
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=rest,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert done["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump2 = _dump(ctx2)
    assert MARK_ALICE in dump2
    assert "voz coro da ALICE" not in dump2
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 4}


# ---------------------------------------------------------------------------
# Isolamento de instancias/Relations e fail-closed
# ---------------------------------------------------------------------------


def test_scope_isolation_and_fail_closed(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice", instance=_INSTANCE_A)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    rel_bob = _register(db, "bob", instance=_INSTANCE_B)
    rel_erin = _register(db, "erin", instance=_INSTANCE_A, consent="pending")
    conv_alice = _conversation(db, rel_alice, instance=_INSTANCE_A, user="alice")
    conv_carol = _conversation(db, rel_carol, instance=_INSTANCE_A, user="carol")
    conv_bob = _conversation(db, rel_bob, instance=_INSTANCE_B, user="bob")
    circuit_a = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator("B"), agent_instance=_INSTANCE_B)

    exp_alice, _ = _write(
        circuit_a, user="alice", rel=rel_alice, conv=conv_alice, key="alice",
        marker=MARK_ALICE, tag="A",
    )
    exp_carol, _ = _write(
        circuit_a, user="carol", rel=rel_carol, conv=conv_carol, key="carol",
        marker=MARK_CAROL, tag="A",
    )
    exp_bob, _ = _write(
        circuit_b, user="bob", rel=rel_bob, conv=conv_bob, key="bob",
        marker=MARK_BOB, tag="B",
    )

    base = dict(
        participant_user_id="alice",
        action=ACTION_CORRECTION,
        target_kind="experience",
        reason="tentativa sobre material alheio",
        source_refs=[f"conversation#{conv_alice}"],
        relation_id=rel_alice,
    )

    # Alvo de outra Relation: recusa observavel, nada gravado.
    with pytest.raises(ValueError, match="correction_target_out_of_scope"):
        circuit_a.apply_correction(
            idempotency_key="x-rel", target_id=exp_carol["experience_id"], **base
        )
    # Alvo de outra instancia: idem.
    with pytest.raises(ValueError, match="correction_target_out_of_scope"):
        circuit_a.apply_correction(
            idempotency_key="x-inst", target_id=exp_bob["experience_id"], **base
        )
    # Alvo inexistente.
    with pytest.raises(ValueError, match="correction_target_not_found"):
        circuit_a.apply_correction(
            idempotency_key="x-none", target_id=424242, **base
        )
    assert _count(db, "derived_corrections") == 0

    # Claim de instancia falsificado nunca amplia o tenancy.
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        circuit_a.apply_correction(
            idempotency_key="x-claim", target_id=exp_alice["experience_id"],
            agent_instance=_INSTANCE_B, **base,
        )
    # Participante sem Relation resolvida nao altera nada (fail-closed).
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        circuit_a.apply_correction(
            idempotency_key="x-part", target_id=exp_alice["experience_id"],
            participant_user_id="mallory",
            action=ACTION_CORRECTION, target_kind="experience",
            reason="tentativa sem Relation", source_refs=[f"conversation#{conv_alice}"],
            relation_id=rel_alice,
        )
    assert _count(db, "derived_corrections") == 0

    # Opt-in: Relation sem consentimento elegivel nao aplica correcao (o
    # gate de elegibilidade dispara antes de qualquer escrita).
    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit_a.apply_correction(
            idempotency_key="x-consent", target_id=exp_alice["experience_id"],
            participant_user_id="erin", action=ACTION_CORRECTION,
            target_kind="experience", reason="correcao sem opt-in",
            source_refs=[f"conversation#{conv_alice}"], relation_id=rel_erin,
        )
    # Revogacao fecha aplicacao e reconciliacao (fail-closed).
    revoked = _register(
        db, "alice", instance=_INSTANCE_A, consent="revoked", status="revoked"
    )
    assert revoked == rel_alice
    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit_a.apply_correction(
            idempotency_key="x-revog", target_id=exp_alice["experience_id"],
            **base,
        )
    assert _count(db, "derived_corrections") == 0


# ---------------------------------------------------------------------------
# Idempotencia: a chave pertence ao pedido original
# ---------------------------------------------------------------------------


def test_idempotency_key_binds_the_original_request(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp, _ = _write(
        circuit, user="alice", rel=rel, conv=conv, key="alice",
        marker=MARK_ALICE, tag="A",
    )
    request = dict(
        participant_user_id="alice",
        idempotency_key="corr-1",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp["experience_id"],
        reason="primeiro motivo registrado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    first = circuit.apply_correction(**request)
    replay = circuit.apply_correction(**request)
    assert replay["reused"] is True
    assert replay["correction_id"] == first["correction_id"]
    assert _count(db, "derived_corrections") == 1
    assert _count(db, "derived_correction_impacts") == 5

    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        circuit.apply_correction(**{**request, "reason": "OUTRO motivo"})
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        circuit.apply_correction(**{**request, "action": ACTION_RETRACTION})
    assert _count(db, "derived_corrections") == 1


# ---------------------------------------------------------------------------
# Alvo questao viva: derivacoes alcancadas pela linhagem explicita
# ---------------------------------------------------------------------------


def test_question_target_traces_derived_elaborations(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)

    question = circuit.propose_question(
        participant_user_id="alice",
        topic="memoria",
        the_gap=f"{MARK_GAP}: como separar fonte de inferencia?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="orienta a fronteira entre fonte e inferencia",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    gap_id = int(question["gap_id"])
    circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-gap-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        gap_id=gap_id,
        subject="questao viva em correcao",
    )

    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-gap-1",
        action=ACTION_CORRECTION,
        target_kind="question",
        target_id=gap_id,
        reason="a questao foi derivada de material corrigido",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    kinds = {(item["record_kind"], item["record_id"]) for item in applied["impacts"]}
    assert ("question", gap_id) in kinds
    assert sum(1 for i in applied["impacts"] if i["record_kind"] == "elaboration") == 1
    assert sum(1 for i in applied["impacts"] if i["record_kind"] == "voice") == 3
    elab_impact = next(
        item for item in applied["impacts"] if item["record_kind"] == "elaboration"
    )
    assert elab_impact["upstream_kind"] == "question"
    assert elab_impact["upstream_id"] == gap_id

    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert MARK_GAP not in dump
    assert "voz coro da ALICE" not in dump
    assert ctx["correction_withheld"] == {"pending": 5, "retracted": 0}


# ---------------------------------------------------------------------------
# Derivacao nova sob fonte bloqueada: recusa registrada, nunca material novo
# ---------------------------------------------------------------------------


def test_late_elaboration_from_blocked_source_never_generates(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    generated = []

    def generator(voice, payload):
        generated.append(voice)
        return f"voz {voice} da ALICE"

    circuit = InteriorityCircuit(db, generator, agent_instance=_INSTANCE_A)
    exp_pending = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia em correcao",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-pendente",
        relation_id=rel,
    )
    exp_retracted = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_RETIRADA}: experiencia retratada",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-retratada",
        relation_id=rel,
    )
    circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-pendente",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp_pending["experience_id"],
        reason="correcao pendente sobre a fonte",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-retratada",
        action=ACTION_RETRACTION,
        target_kind="experience",
        target_id=exp_retracted["experience_id"],
        reason="retratacao da fonte",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )

    # Elaboracoes criadas DEPOIS dos pedidos: recusa registrada, sem voz.
    late_pending = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-tardia-p",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp_pending["experience_id"],
        subject="derivacao tardia de fonte pendente",
    )
    late_retracted = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-tardia-r",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp_retracted["experience_id"],
        subject="derivacao tardia de fonte retratada",
    )
    for late, exp in ((late_pending, exp_pending), (late_retracted, exp_retracted)):
        assert late["status"] == "refused"
        assert late["voices"] == []
        assert f"experience#{exp['experience_id']}" in (late["refusal_reason"] or "")
    assert generated == []  # nenhuma voz gerada a partir de fonte bloqueada

    # Replay devolve a recusa registrada (final), sem gerar nada.
    replay = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-tardia-p",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp_pending["experience_id"],
        subject="derivacao tardia de fonte pendente",
    )
    assert replay["reused"] is True
    assert replay["status"] == "refused"
    assert generated == []

    # As recusas entram na trilha do pedido sobre a fonte: em cada pedido,
    # 1 impacto da fonte + 1 da derivacao tardia.
    assert _count(db, "derived_correction_impacts") == 4
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert MARK_ALICE not in dump
    assert MARK_RETIRADA not in dump
    assert ctx["correction_withheld"] == {"pending": 2, "retracted": 2}


# ---------------------------------------------------------------------------
# Corrida entre correcao e elaboracao: bloqueio propagado de forma transacional
# ---------------------------------------------------------------------------


def test_correction_during_generation_captures_new_derived_material(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-corrida",
        relation_id=rel,
    )
    calls = []
    raced = {}

    def racing_generator(voice, payload):
        calls.append(voice)
        if len(calls) == 1:
            # Corrida: o pedido chega no meio da geracao, com a elaboracao ja
            # criada mas ainda sem nenhuma voz gravada.
            raced["applied"] = circuit.apply_correction(
                participant_user_id="alice",
                idempotency_key="corr-corrida",
                action=ACTION_CORRECTION,
                target_kind="experience",
                target_id=exp["experience_id"],
                reason="correcao concorrente a geracao",
                source_refs=[f"conversation#{conv}"],
                relation_id=rel,
            )
        return f"voz {voice} da ALICE"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-corrida",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp["experience_id"],
        subject="elaboracao em corrida com a correcao",
        voice_generator=racing_generator,
    )
    assert len(calls) == 3
    assert elab["synthesis"]["present"] is True
    # Bloqueio antes do retorno (M2): a sintese gerada durante a correcao
    # EXISTE (ausencia nunca e fabricada) mas o conteudo nao volta no resultado.
    assert elab["synthesis"]["withheld"] is True
    assert all(
        voice["content"] is None and voice["withheld"] is True
        for voice in elab["voices"]
    )
    assert elab["correction_withheld"] == {"pending": 4, "retracted": 0}
    # O pedido, no meio da geracao, so enxergou fonte + elaboracao...
    raced_kinds = {
        (item["record_kind"], item["record_id"])
        for item in raced["applied"]["impacts"]
    }
    assert raced_kinds == {
        ("experience", exp["experience_id"]),
        ("elaboration", elab["elaboration_id"]),
    }
    # ...e a captura transacional levou as vozes nascidas depois para a trilha.
    assert _count(db, "derived_correction_impacts") == 5

    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert MARK_ALICE not in dump
    assert "voz coro da ALICE" not in dump
    assert ctx["correction_withheld"] == {"pending": 5, "retracted": 0}

    # Revisao parcial: a fonte mantida volta; as vozes seguem na fila. A
    # decisao carrega a `material_version` VIGENTE: o fechamento da elaboracao
    # trocou o `status` visivel dela (`running` -> `completed`) depois que o
    # pedido leu os impactos, e a decisao amarrada a versao ANTIGA e recusada.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=raced["applied"]["correction_id"],
            decisions=_decisions(raced["applied"]["impacts"], STATE_RETAINED),
            relation_id=rel,
        )
    partial = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=raced["applied"]["correction_id"],
        decisions=[
            _decision(db, item["record_kind"], int(item["record_id"]), STATE_RETAINED)
            for item in raced["applied"]["impacts"]
        ],
        relation_id=rel,
    )
    assert partial["status"] == "pending_reconciliation"
    assert len(partial["pending"]) == 3
    assert all(item["record_kind"] == "voice" for item in partial["pending"])

    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=raced["applied"]["correction_id"],
        decisions=_decisions(partial["pending"], STATE_RETAINED),
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump2 = _dump(ctx2)
    assert MARK_ALICE in dump2
    assert "voz coro da ALICE" in dump2


# ---------------------------------------------------------------------------
# Janela entre a verificacao da fonte e a gravacao: nada exposto
# ---------------------------------------------------------------------------


def test_correction_in_the_creation_window_never_exposes_the_derivation(
    tmp_path, monkeypatch
):
    """A correcao chega DEPOIS da verificacao e ANTES da gravacao.

    Pontos de interrupcao controlados — apos a correcao, dentro da transacao
    de criacao, durante cada geracao e no fim — com leitura concorrente por
    OUTRA conexao em todos eles: a derivacao nunca aparece commitada sem o
    bloqueio aplicado (gravacao + captura sao UM commit) e o resultado do
    `elaborate` nunca devolve o conteudo bloqueado.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-janela",
        relation_id=rel,
    )
    reader = _reader(tmp_path)
    leaks: list = []
    state = {"checks": 0, "captures": 0}

    def _observe(label):
        leaks.extend(
            (label, item) for item in _exposed_derivations(reader, exp["experience_id"])
        )

    real_blocked = interiority_elaborate.blocked_records

    def racing_blocked(db_, *, agent_instance, origin_relation_id):
        result = real_blocked(
            db_, agent_instance=agent_instance, origin_relation_id=origin_relation_id
        )
        state["checks"] += 1
        if state["checks"] == 1:
            # Correcao na janela: depois da verificacao, antes da gravacao.
            circuit.apply_correction(
                participant_user_id="alice",
                idempotency_key="corr-janela",
                action=ACTION_CORRECTION,
                target_kind="experience",
                target_id=exp["experience_id"],
                reason="correcao entre a verificacao e a gravacao",
                source_refs=[f"conversation#{conv}"],
                relation_id=rel,
            )
            _observe("apos-correcao")
        return result

    real_capture = derived_correction_records._capture_write

    def observing_capture(db_, **kwargs):
        state["captures"] += 1
        # Ponto de interrupcao DENTRO da transacao que grava a derivacao e o
        # bloqueio: o leitor concorrente enxerga as duas coisas ou nada.
        _observe(f"captura-{state['captures']}")
        return real_capture(db_, **kwargs)

    monkeypatch.setattr(interiority_elaborate, "blocked_records", racing_blocked)
    monkeypatch.setattr(
        derived_correction_records, "_capture_write", observing_capture
    )

    def generator(voice, payload):
        # Leitura concorrente durante a geracao: a derivacao ja gravada ja
        # nasceu bloqueada pela captura atomica.
        _observe(f"geracao-{voice}")
        return f"voz {voice} da ALICE"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-janela",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp["experience_id"],
        subject="elaboracao na janela da correcao",
        voice_generator=generator,
    )
    _observe("fim-do-fluxo")

    assert leaks == []  # nunca uma derivacao commitada sem o bloqueio
    assert state["captures"] >= 2  # gravacao + captura apos a geracao
    # O fluxo gerou (a correcao chegou depois da verificacao) mas o conteudo
    # nao volta: bloqueio antes de qualquer retorno.
    assert elab["status"] == "completed"
    assert elab["synthesis"] == {
        "status": "recorded",
        "present": True,
        "reason": None,
        "withheld": True,
    }
    assert all(
        voice["content"] is None and voice["withheld"] is True
        for voice in elab["voices"]
    )
    assert elab["correction_withheld"] == {"pending": 4, "retracted": 0}
    assert _count(db, "derived_correction_impacts") == 5

    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert MARK_ALICE not in dump
    assert "voz coro da ALICE" not in dump
    assert ctx["correction_withheld"] == {"pending": 5, "retracted": 0}
    assert _exposed_derivations(reader, exp["experience_id"]) == []


# ---------------------------------------------------------------------------
# Falha antes da captura final: o bloqueio entra mesmo assim
# ---------------------------------------------------------------------------


def test_failure_mid_generation_still_blocks_the_material(tmp_path, monkeypatch):
    """O fluxo falha DEPOIS da correcao e de gravar uma voz nova.

    O pedido so enxergou fonte + elaboracao; a voz nascida depois dele e o
    proprio material ficam bloqueados pelo caminho de falha (a captura roda
    ANTES do erro sair) e a leitura concorrente nunca enxerga o material sem
    bloqueio em nenhum ponto de interrupcao.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-falha",
        relation_id=rel,
    )
    reader = _reader(tmp_path)
    leaks: list = []
    state = {"captures": 0}

    def _observe():
        leaks.extend(_exposed_derivations(reader, exp["experience_id"]))

    real_capture = derived_correction_records._capture_write

    def observing_capture(db_, **kwargs):
        state["captures"] += 1
        _observe()
        return real_capture(db_, **kwargs)

    monkeypatch.setattr(
        derived_correction_records, "_capture_write", observing_capture
    )

    def failing_flow(db_, **kwargs):
        row = kwargs["row"]
        elaboration_id = int(row["id"])
        refs = [f"conversation#{conv}"]
        record_voice(
            db_,
            elaboration_id,
            "canto",
            status="recorded",
            content="tese privada da alice",
            error_detail=None,
            duration_ms=1,
            source_refs=refs,
            provenance={},
            origin_relation_id=rel,
        )
        # Correcao no meio da geracao: enxerga fonte + elaboracao + canto.
        circuit.apply_correction(
            participant_user_id="alice",
            idempotency_key="corr-falha",
            action=ACTION_CORRECTION,
            target_kind="experience",
            target_id=exp["experience_id"],
            reason="correcao no meio de uma geracao que falha",
            source_refs=refs,
            relation_id=rel,
        )
        record_voice(
            db_,
            elaboration_id,
            "contracanto",
            status="recorded",
            content="antitese privada da alice",
            error_detail=None,
            duration_ms=1,
            source_refs=refs,
            provenance={},
            origin_relation_id=rel,
        )
        _observe()  # leitura concorrente durante a geracao
        raise RuntimeError("falha_de_gravacao")

    monkeypatch.setattr(interiority_elaborate, "run_voice_flow", failing_flow)

    with pytest.raises(RuntimeError, match="falha_de_gravacao"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-falha",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
            experience_id=exp["experience_id"],
            subject="elaboracao que falha depois da correcao",
        )

    assert leaks == []
    assert state["captures"] == 2  # gravacao da abertura + captura na falha
    row = db.conn.execute(
        "SELECT id FROM interiority_elaborations WHERE idempotency_key = ?",
        ("elab-falha",),
    ).fetchone()
    elab_id = int(row["id"])
    voices = {
        item["voice_kind"]: int(item["id"])
        for item in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices WHERE elaboration_id = ?",
            (elab_id,),
        ).fetchall()
    }
    traced = {
        (item["record_kind"], int(item["record_id"]))
        for item in db.conn.execute(
            "SELECT record_kind, record_id FROM derived_correction_impacts"
        ).fetchall()
    }
    # O pedido (no meio) capturou fonte + elaboracao + canto; a voz nascida
    # depois dele so entra pelo caminho de falha — sem ele, ficaria sem bloqueio.
    assert ("experience", exp["experience_id"]) in traced
    assert ("elaboration", elab_id) in traced
    assert ("voice", voices["canto"]) in traced
    assert ("voice", voices["contracanto"]) in traced
    assert _count(db, "derived_correction_impacts") == 4

    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert "tese privada da alice" not in dump
    assert "antitese privada da alice" not in dump
    assert ctx["correction_withheld"] == {"pending": 4, "retracted": 0}


# ---------------------------------------------------------------------------
# Corrida entre geracao e reconciliacao: a voz nova nasce ja na trilha
# ---------------------------------------------------------------------------


def test_partial_reconciliation_mid_generation_blocks_new_voices_at_birth(
    tmp_path,
):
    """Geracao continua enquanto a revisao decide a elaboracao `retained`.

    A geracao comeca ANTES do pedido; no meio dela o pedido chega (so ve
    fonte + elaboracao) e a revisao decide a ELABORACAO como `retained`, com a
    fonte ainda pendente. As vozes que nascem depois — antes da captura
    final — entram na trilha no NASCIMENTO e ficam bloqueadas ate a decisao
    DELAS: o leitor concorrente nao enxerga nenhuma sem revisao em nenhum
    ponto de interrupcao da geracao. O fechamento final troca o estado
    visivel da elaboracao (`running` -> `completed`) e devolve a decisao DELA
    a `pending`, ate a decisao amarrada a versao nova.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-corrida-revisao",
        relation_id=rel,
    )
    reader = _reader(tmp_path)
    applied: dict = {}
    observed: list = []

    def racing_generator(voice, payload):
        if voice == "canto":
            # A geracao ja comecou (elaboracao gravada); o pedido chega agora.
            applied.update(
                circuit.apply_correction(
                    participant_user_id="alice",
                    idempotency_key="corr-corrida-revisao",
                    action=ACTION_CORRECTION,
                    target_kind="experience",
                    target_id=int(exp["experience_id"]),
                    reason="revisao no meio de uma geracao em curso",
                    source_refs=[f"conversation#{conv}"],
                    relation_id=rel,
                )
            )
        elif voice == "contracanto":
            # Reconciliacao no meio da geracao: a ELABORACAO e mantida e a
            # fonte segue pendente.
            applied["partial"] = circuit.reconcile_correction(
                participant_user_id="alice",
                correction_id=applied["correction_id"],
                decisions=_decisions(
                    [
                        item
                        for item in applied["impacts"]
                        if item["record_kind"] == "elaboration"
                    ],
                    STATE_RETAINED,
                ),
                relation_id=rel,
            )
        # Pontos de interrupcao: leitura concorrente por OUTRA conexao e pelo
        # caminho real (`context.retrieve`) durante a geracao.
        observed.append(
            {
                "voice": voice,
                "leaks": _exposed_voices(reader, exp["experience_id"]),
                "ctx": circuit.retrieve_context(
                    participant_user_id="alice", relation_id=rel
                ),
            }
        )
        return f"voz {voice} de ALICE_CORRIDA"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-corrida-revisao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="geracao que continua durante a reconciliacao",
        voice_generator=racing_generator,
    )

    # Nenhuma voz nasceu visivel sem revisao em ponto algum da geracao.
    assert [item["leaks"] for item in observed] == [[], [], []]
    snapshots = {item["voice"]: item["ctx"] for item in observed}
    # Durante a geracao a elaboracao ainda nao e recortavel (`running`); o que
    # a leitura concorrente mostra e o bloqueio contado em
    # `correction_withheld` — a voz ja gravada conta como bloqueada, nunca
    # some da trilha. Antes da captura no nascimento, as vozes nascidas depois
    # da revisao nao contavam (visiveis sem revisao).
    assert snapshots["canto"]["correction_withheld"] == {
        "pending": 2,
        "retracted": 0,
    }
    assert snapshots["contracanto"]["correction_withheld"] == {
        "pending": 2,
        "retracted": 0,
    }
    assert snapshots["coro"]["correction_withheld"] == {"pending": 3, "retracted": 0}
    for ctx in snapshots.values():
        assert MARK_ALICE not in _dump(ctx)  # fonte pendente: fora do recorte
        assert "voz canto de ALICE_CORRIDA" not in _dump(ctx)
        assert "voz coro de ALICE_CORRIDA" not in _dump(ctx)

    # Revisao parcial registrada: elaboracao mantida; fonte e a voz nascida
    # antes dela seguem ate a propria decisao.
    assert applied["partial"]["status"] == "pending_reconciliation"
    assert len(applied["partial"]["pending"]) == 2

    # Resultado: nenhuma voz bloqueada devolve conteudo; a voz existe.
    assert elab["status"] == "completed"
    assert elab["synthesis"]["present"] is True
    assert elab["synthesis"]["withheld"] is True
    assert all(
        voice["content"] is None and voice["withheld"] is True
        for voice in elab["voices"]
    )
    assert elab["correction_withheld"] == {"pending": 4, "retracted": 0}

    # Estado final: cada voz esta na trilha com estado proprio `pending` — a
    # decisao da elaboracao nao serve de decisao para elas. E o fechamento
    # (`running` -> `completed`) trocou o estado visivel da elaboracao: a
    # decisao `retained` sobre o estado ANTIGO nao cobra o novo, ela volta a
    # `pending` e a `material_version` avanca.
    voice_rows = {
        row["voice_kind"]: int(row["id"])
        for row in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices"
        ).fetchall()
    }
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_PENDING,
        ("elaboration", int(elab["elaboration_id"])): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_PENDING,
        ("voice", voice_rows["contracanto"]): STATE_PENDING,
        ("voice", voice_rows["coro"]): STATE_PENDING,
    }
    assert _elaboration_material_version(db, int(elab["elaboration_id"])) == 1
    assert _exposed_voices(reader, exp["experience_id"]) == []

    # O recorte nao mostra a elaboracao enquanto o estado visivel novo dela
    # nao for decidido — as tres vozes tambem seguem bloqueadas ate a decisao
    # delas.
    ctx_blocked = circuit.retrieve_context(
        participant_user_id="alice", relation_id=rel
    )
    assert all(
        row.get("item_kind") != "elaboration" for row in ctx_blocked["items"]
    )
    assert "voz coro de ALICE_CORRIDA" not in _dump(ctx_blocked)
    assert ctx_blocked["correction_withheld"] == {"pending": 5, "retracted": 0}

    # Decisao dos registros restantes: so ela devolve o material.
    pending_now = [
        {
            "record_kind": row["record_kind"],
            "record_id": int(row["record_id"]),
            "decision": STATE_RETAINED,
            "material_version": int(row["material_version"]),
        }
        for row in db.conn.execute(
            "SELECT record_kind, record_id, material_version"
            " FROM derived_correction_impacts"
            " WHERE state = ?",
            (STATE_PENDING,),
        ).fetchall()
    ]
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=pending_now,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert done["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump2 = _dump(ctx2)
    assert MARK_ALICE in dump2
    assert "voz coro de ALICE_CORRIDA" in dump2
    item2 = next(row for row in ctx2["items"] if row.get("item_kind") == "elaboration")
    assert item2["correction_withheld_voices"] == []
    assert {row["voice"] for row in item2["voices"]} == {
        "canto",
        "contracanto",
        "coro",
    }


def test_reconciled_mid_generation_new_voice_is_captured_and_reopens_the_request(
    tmp_path, monkeypatch
):
    """Fonte e elaboracao ja `retained`: a voz nova entra na trilha do mesmo jeito.

    A geracao comecou ANTES do pedido; a reconciliacao decide TODOS os
    impactos existentes (fonte + elaboracao) como `retained` e o pedido fecha
    `reconciled` — e a captura final nao achava mais pedido nenhum. A voz que
    nasce depois entra na trilha pela elaboracao ja decidida, com estado
    proprio `pending` (bloqueada ate a decisao DELA) e reabre a reconciliacao.
    A geracao e interrompida em seguida: nem a leitura concorrente nem o
    estado final deixam a voz visivel sem revisao.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-revisao-total",
        relation_id=rel,
    )
    reader = _reader(tmp_path)
    applied: dict = {}
    collected: dict = {}

    def interrupted_flow(db_, **kwargs):
        row = kwargs["row"]
        elaboration_id = int(row["id"])
        # O pedido chega no meio da geracao (so ve fonte + elaboracao) e a
        # reconciliacao decide os DOIS como `retained`: o pedido fecha.
        applied.update(
            circuit.apply_correction(
                participant_user_id="alice",
                idempotency_key="corr-revisao-total",
                action=ACTION_CORRECTION,
                target_kind="experience",
                target_id=int(exp["experience_id"]),
                reason="revisao que decide tudo no meio da geracao",
                source_refs=[f"conversation#{conv}"],
                relation_id=rel,
            )
        )
        collected["reconciled"] = circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=_decisions(applied["impacts"], STATE_RETAINED),
            relation_id=rel,
        )
        # A voz nasce DEPOIS da reconciliacao total e antes de qualquer
        # captura final: ela precisa entrar na trilha no nascimento.
        record_captured_voice(
            db_,
            elaboration_id,
            "canto",
            status="recorded",
            content="tese privada de ALICE_CORRIDA",
            error_detail=None,
            duration_ms=1,
            source_refs=[f"conversation#{conv}"],
            provenance={},
            origin_relation_id=rel,
        )
        # Leitura concorrente no meio da geracao interrompida.
        collected["leaks"] = _exposed_voices(reader, exp["experience_id"])
        collected["ctx"] = circuit.retrieve_context(
            participant_user_id="alice", relation_id=rel
        )
        raise RuntimeError("geracao_interrompida")

    monkeypatch.setattr(
        interiority_elaborate, "run_voice_flow", interrupted_flow
    )

    with pytest.raises(RuntimeError, match="geracao_interrompida"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-revisao-total",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
            experience_id=int(exp["experience_id"]),
            subject="geracao interrompida apos a reconciliacao total",
        )

    # A reconciliacao total fechou o pedido antes da voz nova...
    assert collected["reconciled"]["status"] == "reconciled"
    assert collected["reconciled"]["pending"] == []
    # ...e a voz que nasceu depois entrou na trilha no nascimento: o leitor
    # concorrente nao a enxerga sem revisao nem no meio da geracao.
    assert collected["leaks"] == []
    ctx = collected["ctx"]
    assert MARK_ALICE in _dump(ctx)  # a fonte `retained` volta a ser lida
    # A elaboracao interrompida ainda nao e recortavel (`running`); o que a
    # leitura concorrente mostra e a voz nova ja CONTADA como bloqueada —
    # nunca visivel sem revisao.
    assert ctx["correction_withheld"] == {"pending": 1, "retracted": 0}
    assert "tese privada de ALICE_CORRIDA" not in _dump(ctx)

    # Estado final apos a interrupcao: a voz esta na trilha com estado
    # proprio `pending` e o pedido REABRIU — ha reconciliacao pendente de novo.
    elab_row = db.conn.execute(
        "SELECT id FROM interiority_elaborations WHERE idempotency_key = ?",
        ("elab-revisao-total",),
    ).fetchone()
    voice_row = db.conn.execute(
        "SELECT id FROM interiority_voices WHERE elaboration_id = ? AND voice_kind = ?",
        (int(elab_row["id"]), "canto"),
    ).fetchone()
    assert _count(db, "derived_correction_impacts") == 3
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_RETAINED,
        ("elaboration", int(elab_row["id"])): STATE_RETAINED,
        ("voice", int(voice_row["id"])): STATE_PENDING,
    }
    assert (
        db.conn.execute("SELECT status FROM derived_corrections").fetchone()[0]
        == "pending_reconciliation"
    )
    assert _exposed_voices(reader, exp["experience_id"]) == []

    # A decisao do PROPRIO registro fecha o pedido de novo.
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=[_decision(db, "voice", int(voice_row["id"]), STATE_RETAINED)],
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert done["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 0}
    assert _exposed_voices(reader, exp["experience_id"]) == []


def test_retry_that_replaces_failed_voice_material_demands_a_new_decision(
    tmp_path, monkeypatch
):
    """Retentativa troca o material de uma voz `failed`: decisao nova ou nada.

    A voz falhou (`failed`) e a revisao decidiu o REGISTRO dela como
    `retained` — decisao sobre a falha gravada, nao sobre texto nenhum. A
    retentativa da geracao grava o conteudo novo na MESMA linha: o que ficou
    decidido sobre o material antigo nao cobre o novo. O impacto volta a
    `pending`, o pedido reabre e o conteudo novo nao aparece em nenhuma leitura
    — nem no meio da geracao, nem depois dela — ate a decisao DELE. O
    fechamento da retentativa tambem troca o estado visivel da elaboracao
    (`partial` -> `completed`): ela volta a `pending` junto, ate a decisao da
    versao nova do estado dela.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-material-falho",
        relation_id=rel,
    )
    reader = _reader(tmp_path)

    def failing_contracanto(voice, payload):
        if voice == "contracanto":
            raise ValueError("geracao_indisponivel")
        return f"voz {voice} de ALICE_MATERIAL"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-material-falho",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada depois",
        voice_generator=failing_contracanto,
    )
    assert {item["voice"]: item["status"] for item in elab["voices"]} == {
        "canto": "recorded",
        "contracanto": "failed",
        "coro": "recorded",
    }
    voice_rows = {
        row["voice_kind"]: int(row["id"])
        for row in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices"
        ).fetchall()
    }

    # A revisao decide TODOS os registros — inclusive a voz `failed` — como
    # `retained` e o pedido fecha.
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-material-falho",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=int(exp["experience_id"]),
        reason="revisao do material derivado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=_decisions(applied["impacts"], STATE_RETAINED),
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_RETAINED,
        ("elaboration", int(elab["elaboration_id"])): STATE_RETAINED,
        ("voice", voice_rows["canto"]): STATE_RETAINED,
        ("voice", voice_rows["contracanto"]): STATE_RETAINED,
        ("voice", voice_rows["coro"]): STATE_RETAINED,
    }

    # Retomada da geracao: a voz falha reexecuta e o conteudo novo nasce na
    # MESMA linha. Leitura concorrente em cima da gravacao (o ponto critico:
    # o conteudo novo ja esta commitado) comprova o bloqueio durante o fluxo.
    observed: dict = {}
    real_seam = interiority_voices.record_voice

    def observing_seam(db_, elaboration_id_, voice_, **fields_):
        row = real_seam(db_, elaboration_id_, voice_, **fields_)
        observed[voice_] = {
            "leaks": _exposed_voices(reader, exp["experience_id"]),
            "impacts": _impact_states(db),
            "ctx": circuit.retrieve_context(
                participant_user_id="alice", relation_id=rel
            ),
        }
        return row

    monkeypatch.setattr(interiority_voices, "record_voice", observing_seam)

    def retry_generator(voice, payload):
        return f"texto novo de {voice} na retomada"

    retried = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-material-falho",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada depois",
        voice_generator=retry_generator,
    )
    assert retried["retried"] is True  # a retentativa regravou de fato a voz
    row_now = db.conn.execute(
        "SELECT status, content FROM interiority_voices WHERE id = ?",
        (voice_rows["contracanto"],),
    ).fetchone()
    assert (row_now["status"], row_now["content"]) == (
        "recorded",
        "texto novo de contracanto na retomada",
    )

    # Durante a geracao: gravado e bloqueado ao mesmo tempo — o leitor nunca
    # enxerga o conteudo novo sem revisao.
    mid = observed["contracanto"]
    assert mid["leaks"] == []
    assert mid["impacts"][("voice", voice_rows["contracanto"])] == STATE_PENDING
    assert "texto novo de contracanto na retomada" not in _dump(mid["ctx"])
    assert mid["ctx"]["correction_withheld"] == {"pending": 1, "retracted": 0}

    # Estado final da retomada: o material novo da voz E o estado visivel da
    # elaboracao (o fechamento trocou `partial` -> `completed`) voltaram a
    # `pending`, e o pedido reabriu.
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_RETAINED,
        ("elaboration", int(elab["elaboration_id"])): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_RETAINED,
        ("voice", voice_rows["contracanto"]): STATE_PENDING,
        ("voice", voice_rows["coro"]): STATE_RETAINED,
    }
    assert _elaboration_material_version(db, int(elab["elaboration_id"])) == 1
    assert (
        db.conn.execute("SELECT status FROM derived_corrections").fetchone()[0]
        == "pending_reconciliation"
    )
    assert _exposed_voices(reader, exp["experience_id"]) == []
    # O resultado da retentativa tambem entrega a voz nova MASCARADA: o
    # conteudo novo nao sai sem revisao em nenhum caminho de leitura.
    dump = _dump(retried)
    assert "texto novo de contracanto na retomada" not in dump
    voice_outcomes = {item["voice"]: item for item in retried["voices"]}
    assert voice_outcomes["contracanto"]["content"] is None
    assert voice_outcomes["contracanto"]["withheld"] is True
    assert retried["correction_withheld"] == {"pending": 2, "retracted": 0}
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert "texto novo de contracanto na retomada" not in _dump(ctx)
    # A elaboracao cujo estado visivel mudou tambem sai do recorte ate a
    # decisao da versao nova: nada do que mudou aparece sem revisao.
    assert "voz coro de ALICE_MATERIAL" not in _dump(ctx)
    assert all(row.get("item_kind") != "elaboration" for row in ctx["items"])
    assert ctx["correction_withheld"] == {"pending": 2, "retracted": 0}

    # A decisao NOVA sobre o material novo (voz e estado visivel da elaboracao)
    # e so a que devolve o texto.
    done2 = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=[
            _decision(db, "voice", voice_rows["contracanto"], STATE_RETAINED),
            _decision(db, "elaboration", int(elab["elaboration_id"]), STATE_RETAINED),
        ],
        relation_id=rel,
    )
    assert done2["status"] == "reconciled"
    assert done2["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    item2 = next(row for row in ctx2["items"] if row.get("item_kind") == "elaboration")
    assert item2["correction_withheld_voices"] == []
    assert {row["voice"] for row in item2["voices"]} == {
        "canto",
        "contracanto",
        "coro",
    }
    assert _exposed_voices(reader, exp["experience_id"]) == []
    # Decidido o material novo, ele volta a ser entregue.
    final = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-material-falho",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada depois",
        voice_generator=retry_generator,
    )
    final_voices = {item["voice"]: item for item in final["voices"]}
    assert (
        final_voices["contracanto"]["content"] == "texto novo de contracanto na retomada"
    )
    assert final_voices["contracanto"].get("withheld") is not True
    assert final["correction_withheld"] == {"pending": 0, "retracted": 0}


def test_retry_that_keeps_the_voice_material_is_a_noop_for_the_decision(
    tmp_path,
):
    """Retentativa que nao troca o material nao reabre decisao nenhuma.

    A voz ficou `absent` e a revisao decidiu o registro dela como `retained`.
    A retentativa reexecuta a voz e grava o MESMO material (mesmo status,
    mesmo conteudo, mesmo motivo): a decisao continua valendo, nada volta a
    bloquear e o pedido segue `reconciled` — a idempotencia das gravacoes que
    nao alteram o material. So a troca efetiva dele exige decisao de novo.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-material-ausente",
        relation_id=rel,
    )
    reader = _reader(tmp_path)

    def empty_contracanto(voice, payload):
        if voice == "contracanto":
            return ""
        return f"voz {voice} de ALICE_AUSENTE"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-material-ausente",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz ausente que e retomada sem mudar o material",
        voice_generator=empty_contracanto,
    )
    assert {item["voice"]: item["status"] for item in elab["voices"]} == {
        "canto": "recorded",
        "contracanto": "absent",
        "coro": "recorded",
    }
    voice_rows = {
        row["voice_kind"]: int(row["id"])
        for row in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices"
        ).fetchall()
    }
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-material-ausente",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=int(exp["experience_id"]),
        reason="revisao do material derivado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=_decisions(applied["impacts"], STATE_RETAINED),
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    before = _impact_states(db)

    # Retentativa com o MESMO material (mesmo status/conteudo/motivo): a
    # gravacao reexecutou, mas nada do que o leitor ve mudou.
    retried = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-material-ausente",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz ausente que e retomada sem mudar o material",
        voice_generator=empty_contracanto,
    )
    assert retried["retried"] is True  # a voz foi reexecutada e regravada
    assert _impact_states(db) == before  # decisao intacta, nada reaberto
    assert (
        db.conn.execute("SELECT status FROM derived_corrections").fetchone()[0]
        == "reconciled"
    )
    retried_voices = {item["voice"]: item for item in retried["voices"]}
    assert retried_voices["contracanto"]["status"] == "absent"
    assert retried_voices["contracanto"].get("withheld") is not True
    assert retried["correction_withheld"] == {"pending": 0, "retracted": 0}
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert ctx["correction_withheld"] == {"pending": 0, "retracted": 0}
    assert _exposed_voices(reader, exp["experience_id"]) == []

    # A troca efetiva do material e que exige decisao de novo.
    def recovered_contracanto(voice, payload):
        return f"texto novo de {voice} na retomada"

    changed = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-material-ausente",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz ausente que e retomada sem mudar o material",
        voice_generator=recovered_contracanto,
    )
    # A troca efetiva muda o material da voz E o estado visivel da elaboracao
    # (`partial` -> `completed`): os dois voltam a `pending` e o pedido reabre.
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_RETAINED,
        ("elaboration", int(elab["elaboration_id"])): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_RETAINED,
        ("voice", voice_rows["contracanto"]): STATE_PENDING,
        ("voice", voice_rows["coro"]): STATE_RETAINED,
    }
    assert _elaboration_material_version(db, int(elab["elaboration_id"])) == 1
    assert (
        db.conn.execute("SELECT status FROM derived_corrections").fetchone()[0]
        == "pending_reconciliation"
    )
    assert _exposed_voices(reader, exp["experience_id"]) == []
    changed_voices = {item["voice"]: item for item in changed["voices"]}
    assert changed_voices["contracanto"]["content"] is None
    assert changed_voices["contracanto"]["withheld"] is True
    assert changed["correction_withheld"] == {"pending": 2, "retracted": 0}
    assert "texto novo de contracanto na retomada" not in _dump(changed)
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert "texto novo de contracanto na retomada" not in _dump(ctx2)
    assert all(row.get("item_kind") != "elaboration" for row in ctx2["items"])


# ---------------------------------------------------------------------------
# Decisao amarrada a versao do material: decisao velha nunca decide material novo
# ---------------------------------------------------------------------------


def test_late_replay_of_an_old_decision_never_unveils_the_new_material(tmp_path):
    """Repeticao atrasada da decisao antiga nao decide o material novo.

    A revisao decide o material da voz `failed` como `retained` — decisao
    amarrada a versao 0 do material, lida pelo revisor — e o pedido fecha. A
    retomada grava texto novo na MESMA linha: a versao do material avanca e o
    impacto volta a `pending`. A repeticao ATRASADA do payload decidido
    (mesma decisao, versao antiga) e recusada
    (`correction_impact_material_changed`): o texto novo continua bloqueado
    ate uma decisao amarrada a versao nova, que e idempotente quando
    repetida. Decisao sem versao tambem e recusada.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-replay-atrasado",
        relation_id=rel,
    )
    reader = _reader(tmp_path)

    def failing_contracanto(voice, payload):
        if voice == "contracanto":
            raise ValueError("geracao_indisponivel")
        return f"voz {voice} de ALICE_REPLAY"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-replay-atrasado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada depois do replay",
        voice_generator=failing_contracanto,
    )
    voice_rows = {
        row["voice_kind"]: int(row["id"])
        for row in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices"
        ).fetchall()
    }
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-replay-atrasado",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=int(exp["experience_id"]),
        reason="revisao do material derivado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    # Payload decidido, COM a versao do material que o revisor leu (0).
    decided_payload = _decisions(applied["impacts"], STATE_RETAINED)
    assert {item["material_version"] for item in decided_payload} == {0}
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=decided_payload,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    # Repeticao VALIDA (material intocado): no-op idempotente, nada muda.
    replay = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=decided_payload,
        relation_id=rel,
    )
    assert replay["reused"] is True
    assert replay["status"] == "reconciled"

    # Retomada grava texto novo na linha da voz `failed`: a versao do material
    # avanca e a decisao antiga deixa de cobrir o material novo.
    retried = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-replay-atrasado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada depois do replay",
        voice_generator=lambda voice, payload: f"texto novo de {voice} na retomada",
    )
    assert retried["retried"] is True
    assert _impact_states(db)[("voice", voice_rows["contracanto"])] == STATE_PENDING
    assert (
        db.conn.execute(
            "SELECT status FROM derived_corrections WHERE id = ?",
            (int(applied["correction_id"]),),
        ).fetchone()[0]
        == "pending_reconciliation"
    )
    # O resultado da retentativa entrega a voz nova MASCARADA: o texto novo
    # nao sai sem revisao em nenhum caminho de leitura. O fechamento tambem
    # trocou o estado visivel da elaboracao (`partial` -> `completed`): os dois
    # registros voltaram a `pending`.
    retried_voices = {item["voice"]: item for item in retried["voices"]}
    assert retried_voices["contracanto"]["content"] is None
    assert retried_voices["contracanto"]["withheld"] is True
    assert retried["correction_withheld"] == {"pending": 2, "retracted": 0}

    # Repeticao ATRASADA do payload decidido: recusa observavel — a decisao
    # `retained` antiga nao pode decidir o texto novo.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=decided_payload,
            relation_id=rel,
        )
    # Decisao sem a versao do material revisado tambem e recusada.
    with pytest.raises(
        ValueError, match="correction_impact_material_version_required"
    ):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                {
                    "record_kind": "voice",
                    "record_id": voice_rows["contracanto"],
                    "decision": STATE_RETAINED,
                }
            ],
            relation_id=rel,
        )

    # Bloqueio intacto depois das recusas: o texto novo nao aparece em nenhuma
    # leitura e a elaboracao cujo estado visivel mudou segue fora do recorte.
    assert _exposed_voices(reader, int(exp["experience_id"])) == []
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert "texto novo de contracanto na retomada" not in _dump(ctx)
    assert all(row.get("item_kind") != "elaboration" for row in ctx["items"])
    assert ctx["correction_withheld"] == {"pending": 2, "retracted": 0}

    # A decisao amarrada a versao NOVA (voz e estado da elaboracao) e so a que
    # devolve o texto.
    fresh = [
        _decision(db, "voice", voice_rows["contracanto"], STATE_RETAINED),
        _decision(db, "elaboration", int(elab["elaboration_id"]), STATE_RETAINED),
    ]
    assert [item["material_version"] for item in fresh] == [1, 1]
    done2 = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert done2["status"] == "reconciled"
    assert done2["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 0}
    item2 = next(row for row in ctx2["items"] if row.get("item_kind") == "elaboration")
    assert item2["correction_withheld_voices"] == []
    assert {row["voice"] for row in item2["voices"]} == {
        "canto",
        "contracanto",
        "coro",
    }
    # Decidida a versao nova, o texto volta a ser entregue pelo fluxo.
    final = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-replay-atrasado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada depois do replay",
        voice_generator=lambda voice, payload: f"texto novo de {voice} na retomada",
    )
    final_voices = {item["voice"]: item for item in final["voices"]}
    assert (
        final_voices["contracanto"]["content"]
        == "texto novo de contracanto na retomada"
    )
    assert final_voices["contracanto"].get("withheld") is not True
    assert final["correction_withheld"] == {"pending": 0, "retracted": 0}

    # Repeticao da decisao NOVA sobre o MESMO material: no-op idempotente.
    again = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert again["reused"] is True
    assert again["status"] == "reconciled"
    # ...e a decisao antiga segue recusada, mesmo com o material ja decidido.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                item_
                for item_ in decided_payload
                if int(item_["record_id"]) == voice_rows["contracanto"]
            ],
            relation_id=rel,
        )


def test_material_change_during_a_decision_is_refused_and_keeps_the_block(
    tmp_path, monkeypatch
):
    """Material trocado no meio da decisao: recusa e nada decidido pela metade.

    A revisao le os impactos (versao 0) e manda decidir tudo como `retained`.
    Na JANELA entre a leitura e a gravacao da decisao, a retomada grava texto
    novo na linha da voz `failed` e a versao do material avanca. A decisao e
    recusada na gravacao (CAS da `material_version`) e o rollback garante que
    NADA dela ficou registrado. O texto novo segue bloqueado ate uma decisao
    amarrada a versao nova.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-corrida-decisao",
        relation_id=rel,
    )
    reader = _reader(tmp_path)

    def failing_contracanto(voice, payload):
        if voice == "contracanto":
            raise ValueError("geracao_indisponivel")
        return f"voz {voice} de ALICE_CORRIDA_DECISAO"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-corrida-decisao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada no meio da decisao",
        voice_generator=failing_contracanto,
    )
    voice_rows = {
        row["voice_kind"]: int(row["id"])
        for row in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices"
        ).fetchall()
    }
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-corrida-decisao",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=int(exp["experience_id"]),
        reason="revisao do material derivado",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    stale = _decisions(applied["impacts"], STATE_RETAINED)
    assert {item["material_version"] for item in stale} == {0}

    real_impacts_for = derived_correction_resolve.impacts_for
    raced = {"fired": False}

    def racing_impacts_for(db_, correction_id):
        rows = real_impacts_for(db_, int(correction_id))
        if not raced["fired"]:
            raced["fired"] = True
            # Janela EXATA: material trocado DEPOIS da leitura da revisao e
            # ANTES da gravacao da decisao.
            record_captured_voice(
                db_,
                int(elab["elaboration_id"]),
                "contracanto",
                status="recorded",
                content="texto novo de contracanto na corrida",
                error_detail=None,
                duration_ms=1,
                source_refs=[f"conversation#{conv}"],
                provenance={},
                origin_relation_id=rel,
            )
        return rows

    monkeypatch.setattr(
        derived_correction_resolve, "impacts_for", racing_impacts_for
    )
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=stale,
            relation_id=rel,
        )
    monkeypatch.setattr(
        derived_correction_resolve, "impacts_for", real_impacts_for
    )
    assert raced["fired"] is True

    # Rollback: a decisao inteira foi recusada e nada ficou decidido pela
    # metade — nem o primeiro impacto da lista, que ja tinha passado pela
    # conferencia.
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_PENDING,
        ("elaboration", int(elab["elaboration_id"])): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_PENDING,
        ("voice", voice_rows["contracanto"]): STATE_PENDING,
        ("voice", voice_rows["coro"]): STATE_PENDING,
    }
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM derived_correction_impacts"
            " WHERE decided_at IS NOT NULL OR reviewer_id IS NOT NULL"
        ).fetchone()[0]
        == 0
    )
    assert (
        db.conn.execute(
            "SELECT status FROM derived_corrections WHERE id = ?",
            (int(applied["correction_id"]),),
        ).fetchone()[0]
        == "pending_reconciliation"
    )

    # Bloqueio ate a decisao da versao nova: nada do material aparece — a
    # propria elaboracao segue fora do recorte com os cinco impactos pendentes.
    assert _exposed_voices(reader, int(exp["experience_id"])) == []
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    dump = _dump(ctx)
    assert "texto novo de contracanto na corrida" not in dump
    assert "voz canto de ALICE_CORRIDA_DECISAO" not in dump
    assert all(row.get("item_kind") != "elaboration" for row in ctx["items"])
    assert ctx["correction_withheld"] == {"pending": 5, "retracted": 0}

    # Decisao amarrada a versao vigente: e so ela que fecha o pedido.
    fresh = [
        _decision(db, row["record_kind"], int(row["record_id"]), STATE_RETAINED)
        for row in db.conn.execute(
            "SELECT record_kind, record_id FROM derived_correction_impacts"
            " WHERE correction_id = ? AND state = ?",
            (int(applied["correction_id"]), STATE_PENDING),
        ).fetchall()
    ]
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert done["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 0}
    item2 = next(row for row in ctx2["items"] if row.get("item_kind") == "elaboration")
    assert item2["correction_withheld_voices"] == []
    assert {row["voice"] for row in item2["voices"]} == {
        "canto",
        "contracanto",
        "coro",
    }
    # O fechamento da retentativa convergiu o registro e trocou o estado
    # visivel da elaboracao (`partial` -> `completed`): a decisao sobre o
    # estado ANTIGO nao cobra o novo, ela volta a `pending` e o texto segue
    # mascarado ate a decisao da versao nova.
    final = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-corrida-decisao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada no meio da decisao",
        voice_generator=lambda voice, payload: f"texto novo de {voice} na corrida",
    )
    final_voices = {item["voice"]: item for item in final["voices"]}
    assert final_voices["contracanto"]["content"] is None
    assert final_voices["contracanto"]["withheld"] is True
    assert _impact_states(db) == {
        ("experience", int(exp["experience_id"])): STATE_RETAINED,
        ("elaboration", int(elab["elaboration_id"])): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_RETAINED,
        ("voice", voice_rows["contracanto"]): STATE_RETAINED,
        ("voice", voice_rows["coro"]): STATE_RETAINED,
    }
    assert _elaboration_material_version(db, int(elab["elaboration_id"])) == 1
    assert final["correction_withheld"] == {"pending": 1, "retracted": 0}

    # Decisao amarrada a versao nova do estado visivel: so ela entrega o texto.
    done2 = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=[
            _decision(db, "elaboration", int(elab["elaboration_id"]), STATE_RETAINED)
        ],
        relation_id=rel,
    )
    assert done2["status"] == "reconciled"
    assert done2["pending"] == []
    final2 = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-corrida-decisao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="voz que falha e e retomada no meio da decisao",
        voice_generator=lambda voice, payload: f"texto novo de {voice} na corrida",
    )
    final2_voices = {item["voice"]: item for item in final2["voices"]}
    assert (
        final2_voices["contracanto"]["content"]
        == "texto novo de contracanto na corrida"
    )
    assert final2_voices["contracanto"].get("withheld") is not True
    assert final2["correction_withheld"] == {"pending": 0, "retracted": 0}


# ---------------------------------------------------------------------------
# `question.revise` troca material decidido: versao avanca, decisao reabre
# ---------------------------------------------------------------------------


def _question_material_version(db, gap_id):
    row = db.conn.execute(
        "SELECT material_version FROM derived_correction_impacts"
        " WHERE record_kind = 'question' AND record_id = ?",
        (int(gap_id),),
    ).fetchone()
    assert row is not None, f"impacto ausente: question#{gap_id}"
    return int(row[0])


def test_question_change_after_retained_demands_a_new_decision(tmp_path):
    """`question.revise` apos decisao `retained`: material novo, decisao nova.

    A revisao decide a questao como `retained` e o pedido fecha. A
    `question.revise` troca depois o estado, a interpretacao e a justificativa
    dela: a decisao sobre o material ANTIGO nao cobra o novo. O impacto volta
    a `pending` (a `material_version` avanca), o pedido reabre e a questao sai
    do recorte — a repeticao ATRASADA da decisao `retained` antiga e recusada
    (`correction_impact_material_changed`) e so uma decisao amarrada a versao
    nova devolve a questao, ja com o estado novo visivel.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    question = circuit.propose_question(
        participant_user_id="alice",
        topic="memoria",
        the_gap=f"{MARK_GAP}: como separar fonte de inferencia?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="justificativa original da questao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    gap_id = int(question["gap_id"])

    # A revisao decide a questao como mantida e o pedido fecha.
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-revisao-questao",
        action=ACTION_CORRECTION,
        target_kind="question",
        target_id=gap_id,
        reason="a questao foi derivada de material corrigido",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert {(i["record_kind"], i["record_id"]) for i in applied["impacts"]} == {
        ("question", gap_id)
    }
    decided_payload = _decisions(applied["impacts"], STATE_RETAINED)
    assert {item["material_version"] for item in decided_payload} == {0}
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=decided_payload,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_GAP in _dump(ctx)

    # `question.revise` troca o MATERIAL da questao decidida.
    revised = knowledge_questions.transition_question_state(
        db,
        gap_id,
        "investigating",
        interpretation={"hipotese": "fonte separada por ancoras"},
        relevance_justification="justificativa nova da questao",
        relation_id=rel,
        agent_instance=_INSTANCE_A,
    )
    assert revised["question_state"] == "investigating"

    # A decisao antiga nao cobre o material novo: impacto de volta a
    # `pending`, versao do material avancada e pedido reaberto.
    assert _impact_states(db) == {("question", gap_id): STATE_PENDING}
    assert _question_material_version(db, gap_id) == 1
    assert (
        db.conn.execute("SELECT status FROM derived_corrections").fetchone()[0]
        == "pending_reconciliation"
    )
    assert derived_corrections.blocked_records(
        db, agent_instance=_INSTANCE_A, origin_relation_id=rel
    ) == {("question", gap_id): STATE_PENDING}

    # Repeticao ATRASADA da decisao antiga: recusa observavel, bloqueio intacto.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=decided_payload,
            relation_id=rel,
        )
    assert _impact_states(db) == {("question", gap_id): STATE_PENDING}
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_GAP not in _dump(ctx2)
    assert ctx2["correction_withheld"] == {"pending": 1, "retracted": 0}

    # A decisao amarrada a versao NOVA e so a que devolve a questao.
    fresh = _decision(db, "question", gap_id, STATE_RETAINED)
    assert fresh["material_version"] == 1
    done2 = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=[fresh],
        relation_id=rel,
    )
    assert done2["status"] == "reconciled"
    assert done2["pending"] == []
    ctx3 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_GAP in _dump(ctx3)
    assert ctx3["correction_withheld"] == {"pending": 0, "retracted": 0}
    item = next(row for row in ctx3["items"] if row.get("item_kind") == "question")
    assert item["question_state"] == "investigating"

    # Repeticao VALIDA da decisao nova: no-op idempotente (idem).
    again = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=[fresh],
        relation_id=rel,
    )
    assert again["reused"] is True
    assert again["status"] == "reconciled"
    # ...e a decisao antiga segue recusada, mesmo com o material ja decidido.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=decided_payload,
            relation_id=rel,
        )


def test_question_change_during_pending_rejects_the_stale_decision(tmp_path):
    """`question.revise` com impacto `pending`: decisao da versao antiga recusada.

    A revisao le os impactos (versao 0 do material) e manda decidir a questao
    como `retained`. ANTES da gravacao da decisao, a `question.revise` troca o
    estado, a interpretacao e a justificativa dela: a `material_version`
    avanca MESMO com o impacto `pending`, e a decisao amarrada a versao antiga
    e recusada (`correction_impact_material_changed`). Nada fica decidido pela
    metade e a questao segue bloqueada ate uma decisao sobre a versao nova.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    question = circuit.propose_question(
        participant_user_id="alice",
        topic="memoria",
        the_gap=f"{MARK_GAP}: como separar fonte de inferencia?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="justificativa original da questao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    gap_id = int(question["gap_id"])
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-corrida-questao",
        action=ACTION_CORRECTION,
        target_kind="question",
        target_id=gap_id,
        reason="a questao foi derivada de material corrigido",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    # Payload que o revisor montou sobre a versao 0 do material.
    stale = _decisions(applied["impacts"], STATE_RETAINED)
    assert {item["material_version"] for item in stale} == {0}
    assert _question_material_version(db, gap_id) == 0

    # `question.revise` troca o material ANTES da decisao ser gravada.
    knowledge_questions.transition_question_state(
        db,
        gap_id,
        "investigating",
        interpretation={"hipotese": "fonte separada por ancoras"},
        relevance_justification="justificativa nova da questao",
        relation_id=rel,
        agent_instance=_INSTANCE_A,
    )

    # O impacto segue `pending`, mas a versao do material ja avancou: a
    # decisao montada sobre a versao antiga nao decide o material novo.
    assert _impact_states(db) == {("question", gap_id): STATE_PENDING}
    assert _question_material_version(db, gap_id) == 1
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=stale,
            relation_id=rel,
        )

    # Rollback: nada ficou decidido pela metade e o pedido segue aberto.
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM derived_correction_impacts"
            " WHERE decided_at IS NOT NULL OR reviewer_id IS NOT NULL"
        ).fetchone()[0]
        == 0
    )
    assert (
        db.conn.execute("SELECT status FROM derived_corrections").fetchone()[0]
        == "pending_reconciliation"
    )
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_GAP not in _dump(ctx)
    assert ctx["correction_withheld"] == {"pending": 1, "retracted": 0}

    # A decisao amarrada a versao VIGENTE e so a que fecha o pedido.
    fresh = _decision(db, "question", gap_id, STATE_RETAINED)
    assert fresh["material_version"] == 1
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=[fresh],
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert done["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_GAP in _dump(ctx2)
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 0}
    item = next(row for row in ctx2["items"] if row.get("item_kind") == "question")
    assert item["question_state"] == "investigating"


# ---------------------------------------------------------------------------
# Fechamento da elaboracao troca `status`/`warnings`: versao avanca
# ---------------------------------------------------------------------------


def _elaboration_material_version(db, elaboration_id):
    row = db.conn.execute(
        "SELECT material_version FROM derived_correction_impacts"
        " WHERE record_kind = 'elaboration' AND record_id = ?",
        (int(elaboration_id),),
    ).fetchone()
    assert row is not None, f"impacto ausente: elaboration#{elaboration_id}"
    return int(row[0])


def test_elaboration_status_change_after_retained_demands_a_new_decision(tmp_path):
    """Fechamento apos decisao `retained`: estado novo, decisao nova.

    A revisao decide a elaboracao `partial` como `retained` e o pedido fecha. A
    retentativa grava a voz que faltava e o FECHAMENTO troca o `status` visivel
    (`partial` -> `completed`) e os `warnings` — o que o `context.retrieve`
    mostra da elaboracao. A decisao sobre o material ANTIGO nao cobra o novo: o
    impacto da elaboracao volta a `pending` (a `material_version` avanca), o
    pedido reabre e a repeticao ATRASADA da decisao `retained` antiga e
    recusada (`correction_impact_material_changed`). So uma decisao amarrada a
    versao nova devolve a elaboracao, ja com o estado novo visivel.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-status-elaboracao",
        relation_id=rel,
    )

    def failing_contracanto(voice, payload):
        if voice == "contracanto":
            raise ValueError("geracao_indisponivel")
        return f"voz {voice} de ALICE_STATUS_ELABORACAO"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-status-elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="elaboracao que muda de estado visivel depois da decisao",
        voice_generator=failing_contracanto,
    )
    assert elab["status"] == "partial"
    assert elab["warnings"] == ["contracanto_failed"]
    elaboration_id = int(elab["elaboration_id"])
    voice_rows = {
        row["voice_kind"]: int(row["id"])
        for row in db.conn.execute(
            "SELECT id, voice_kind FROM interiority_voices"
        ).fetchall()
    }

    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-status-elaboracao",
        action=ACTION_CORRECTION,
        target_kind="elaboration",
        target_id=elaboration_id,
        reason="revisao do estado visivel da elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert {(i["record_kind"], i["record_id"]) for i in applied["impacts"]} == {
        ("elaboration", elaboration_id),
        ("voice", voice_rows["canto"]),
        ("voice", voice_rows["contracanto"]),
        ("voice", voice_rows["coro"]),
    }
    decided_payload = _decisions(applied["impacts"], STATE_RETAINED)
    assert {item["material_version"] for item in decided_payload} == {0}
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=decided_payload,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    item = next(row for row in ctx["items"] if row.get("item_kind") == "elaboration")
    assert item["status"] == "partial"
    assert item["warnings"] == ["contracanto_failed"]

    # Retomada grava a voz que faltava e o fechamento troca o estado visivel da
    # elaboracao: `partial` -> `completed`, warnings vazios.
    retried = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-status-elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
        subject="elaboracao que muda de estado visivel depois da decisao",
        voice_generator=lambda voice, payload: f"texto novo de {voice} na retomada",
    )
    assert retried["retried"] is True
    assert retried["status"] == "completed"
    assert retried["warnings"] == []

    # A decisao `retained` antiga nao cobre o estado novo: o impacto da
    # elaboracao volta a `pending` com a `material_version` avancada (a voz
    # retomada tambem — cada registro com a propria versao) e o pedido reabre.
    assert _impact_states(db) == {
        ("elaboration", elaboration_id): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_RETAINED,
        ("voice", voice_rows["contracanto"]): STATE_PENDING,
        ("voice", voice_rows["coro"]): STATE_RETAINED,
    }
    assert _elaboration_material_version(db, elaboration_id) == 1
    assert (
        db.conn.execute(
            "SELECT status FROM derived_corrections WHERE id = ?",
            (int(applied["correction_id"]),),
        ).fetchone()[0]
        == "pending_reconciliation"
    )

    # Bloqueio: a elaboracao cujo estado visivel mudou nao entra no recorte e o
    # texto novo tambem nao — nada fica visivel sem revisao.
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert all(row.get("item_kind") != "elaboration" for row in ctx2["items"])
    assert "voz coro de ALICE_STATUS_ELABORACAO" not in _dump(ctx2)
    assert "texto novo de contracanto na retomada" not in _dump(ctx2)
    assert ctx2["correction_withheld"] == {"pending": 2, "retracted": 0}

    # Repeticao ATRASADA da decisao antiga: recusa observavel — a decisao
    # `retained` sobre o estado antigo nao decide o estado novo.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=decided_payload,
            relation_id=rel,
        )
    # A decisao antiga SO do registro da elaboracao tambem e recusada.
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=[
                {
                    "record_kind": "elaboration",
                    "record_id": elaboration_id,
                    "decision": STATE_RETAINED,
                    "material_version": 0,
                }
            ],
            relation_id=rel,
        )

    # A decisao amarrada a versao NOVA e so a que devolve a elaboracao.
    fresh = [
        _decision(db, "elaboration", elaboration_id, STATE_RETAINED),
        _decision(db, "voice", voice_rows["contracanto"], STATE_RETAINED),
    ]
    assert fresh[0]["material_version"] == 1
    done2 = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert done2["status"] == "reconciled"
    assert done2["pending"] == []
    ctx3 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert ctx3["correction_withheld"] == {"pending": 0, "retracted": 0}
    item3 = next(row for row in ctx3["items"] if row.get("item_kind") == "elaboration")
    assert item3["status"] == "completed"
    assert item3["warnings"] == []
    assert {row["voice"] for row in item3["voices"]} == {
        "canto",
        "contracanto",
        "coro",
    }

    # Repeticao VALIDA da decisao nova: no-op idempotente; a antiga segue
    # recusada, mesmo com o material ja decidido.
    again = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert again["reused"] is True
    assert again["status"] == "reconciled"
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=decided_payload,
            relation_id=rel,
        )


def test_elaboration_status_change_during_pending_rejects_the_stale_decision(
    tmp_path,
):
    """Fechamento com impacto `pending`: decisao da versao antiga recusada.

    A revisao le os impactos (versao 0 do material) e manda decidir a
    elaboracao como `retained`. ANTES da gravacao da decisao, o fechamento
    converge o registro para as vozes gravadas e troca o `status` visivel
    (`running` -> `completed`) e os `warnings` — sem nenhuma troca de material
    de voz. A `material_version` avanca MESMO com o impacto `pending` e a
    decisao amarrada a versao antiga e recusada
    (`correction_impact_material_changed`): nada fica decidido pela metade e a
    elaboracao segue bloqueada ate uma decisao sobre a versao nova. O
    fechamento que nao altera o material e idempotente e nao avanca versao.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-status-pendente",
        relation_id=rel,
    )
    # Elaboracao interrompida ANTES do fechamento: as tres vozes estao
    # gravadas e o registro ainda diz `running` (o fechamento nao aconteceu).
    row = create_captured_elaboration(
        db,
        agent_instance=_INSTANCE_A,
        user_id="alice",
        origin_relation_id=rel,
        origin_class="conversation",
        idempotency_key="elab-status-pendente",
        experience_id=int(exp["experience_id"]),
        gap_id=None,
        source_refs=[f"conversation#{conv}"],
        subject="elaboracao interrompida antes do fechamento",
    )
    elaboration_id = int(row["id"])
    assert row["status"] == "running"
    voice_rows = {}
    for voice in ("canto", "contracanto", "coro"):
        stored = record_captured_voice(
            db,
            elaboration_id,
            voice,
            status="recorded",
            content=f"voz {voice} gravada antes do fechamento",
            error_detail=None,
            duration_ms=1,
            source_refs=[f"conversation#{conv}"],
            provenance={},
            origin_relation_id=rel,
        )
        voice_rows[voice] = int(stored["id"])

    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-status-pendente",
        action=ACTION_CORRECTION,
        target_kind="elaboration",
        target_id=elaboration_id,
        reason="revisao do estado visivel da elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert len(applied["impacts"]) == 4
    # Payload que o revisor montou sobre a versao 0 do material.
    stale = _decisions(applied["impacts"], STATE_RETAINED)
    assert {item["material_version"] for item in stale} == {0}
    assert _elaboration_material_version(db, elaboration_id) == 0

    # O fechamento troca o material visivel da elaboracao ANTES da decisao ser
    # gravada — o que muda e so o dela (`status`/`warnings`), nao o das vozes.
    closed = interiority_elaborations.finalize_elaboration(db, elaboration_id)
    assert closed["status"] == "completed"
    assert closed["warnings"] == []
    assert _elaboration_material_version(db, elaboration_id) == 1
    assert {
        int(item["material_version"])
        for item in db.conn.execute(
            "SELECT material_version FROM derived_correction_impacts"
            " WHERE record_kind = 'voice'"
        ).fetchall()
    } == {0}

    # O impacto segue `pending`, mas a versao do material ja avancou: a decisao
    # montada sobre a versao antiga nao decide o material novo.
    assert _impact_states(db) == {
        ("elaboration", elaboration_id): STATE_PENDING,
        ("voice", voice_rows["canto"]): STATE_PENDING,
        ("voice", voice_rows["contracanto"]): STATE_PENDING,
        ("voice", voice_rows["coro"]): STATE_PENDING,
    }
    with pytest.raises(ValueError, match="correction_impact_material_changed"):
        circuit.reconcile_correction(
            participant_user_id="alice",
            correction_id=applied["correction_id"],
            decisions=stale,
            relation_id=rel,
        )

    # Rollback: nada ficou decidido pela metade e o pedido segue aberto.
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM derived_correction_impacts"
            " WHERE decided_at IS NOT NULL OR reviewer_id IS NOT NULL"
        ).fetchone()[0]
        == 0
    )
    assert (
        db.conn.execute(
            "SELECT status FROM derived_corrections WHERE id = ?",
            (int(applied["correction_id"]),),
        ).fetchone()[0]
        == "pending_reconciliation"
    )
    # Bloqueio intacto: a elaboracao sai do recorte (a experiencia, nao
    # impactada, segue visivel) e a sintese gravada nao aparece.
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_ALICE in _dump(ctx)
    assert all(row.get("item_kind") != "elaboration" for row in ctx["items"])
    assert "voz coro gravada antes do fechamento" not in _dump(ctx)
    assert ctx["correction_withheld"] == {"pending": 4, "retracted": 0}

    # A decisao amarrada a versao VIGENTE e so a que fecha o pedido.
    fresh = [
        _decision(db, row["record_kind"], int(row["record_id"]), STATE_RETAINED)
        for row in db.conn.execute(
            "SELECT record_kind, record_id FROM derived_correction_impacts"
            " WHERE correction_id = ? AND state = ?",
            (int(applied["correction_id"]), STATE_PENDING),
        ).fetchall()
    ]
    versions = {
        (item["record_kind"], item["record_id"]): item["material_version"]
        for item in fresh
    }
    assert versions[("elaboration", elaboration_id)] == 1
    assert {version for (kind, _), version in versions.items() if kind == "voice"} == {
        0
    }
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert done["pending"] == []
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert ctx2["correction_withheld"] == {"pending": 0, "retracted": 0}
    item2 = next(row for row in ctx2["items"] if row.get("item_kind") == "elaboration")
    assert item2["status"] == "completed"
    assert item2["warnings"] == []
    assert "voz coro gravada antes do fechamento" in _dump(ctx2)

    # Fechamento repetido sobre o MESMO material: nada muda, versao preservada
    # e a decisao segue valendo (idempotencia).
    again_closed = interiority_elaborations.ensure_finalized(db, elaboration_id)
    assert again_closed[0]["status"] == "completed"
    assert _elaboration_material_version(db, elaboration_id) == 1
    again = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=fresh,
        relation_id=rel,
    )
    assert again["reused"] is True
    assert again["status"] == "reconciled"


# ---------------------------------------------------------------------------
# Janela gravacao -> captura: commit de outra operacao nao confirma nada
# ---------------------------------------------------------------------------


def test_shared_connection_commit_cannot_confirm_between_write_and_capture(
    tmp_path, monkeypatch
):
    """`ensure_schema` concorrente na MESMA conexao nao confirma a elaboracao.

    Ponto de interrupcao exato: depois de gravar a elaboracao e antes de
    capturar o bloqueio dela. Uma chamada concorrente que commita nessa
    conexao (o `ensure_schema` do ledger, que rodava antes da guarda)
    confirmaria a elaboracao no meio — visivel a OUTRA conexao sem o bloqueio.
    Aqui a chamada concorrente nao poe nada: a gravacao e a captura viram
    visiveis juntas, ou nada.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-confirma-alheia",
        relation_id=rel,
    )
    circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-confirma-alheia",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp["experience_id"],
        reason="experiencia sob correcao antes da elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    reader = _reader(tmp_path)
    written = threading.Event()
    release = threading.Event()
    real_create = derived_correction_records.create_elaboration

    def paused_create(db_, **kwargs):
        row = real_create(db_, **kwargs)
        # Janela EXATA: elaboracao gravada, bloqueio ainda nao capturado.
        written.set()
        assert release.wait(timeout=10)
        return row

    monkeypatch.setattr(
        derived_correction_records, "create_elaboration", paused_create
    )

    outcome: dict = {}

    def _open():
        try:
            outcome["row"] = derived_correction_records.create_captured_elaboration(
                db,
                agent_instance=_INSTANCE_A,
                user_id="alice",
                origin_relation_id=rel,
                origin_class="experience",
                idempotency_key="elab-confirma-alheia",
                experience_id=int(exp["experience_id"]),
                gap_id=None,
                source_refs=[f"conversation#{conv}"],
                subject="elaboracao na janela gravacao-captura",
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    opener = threading.Thread(target=_open)
    opener.start()
    assert written.wait(timeout=10)

    # Chamada concorrente que, sem guarda, commitaria a transacao alheia.
    def _ensure():
        derived_corrections.ensure_schema(db)
        outcome["ensured"] = True

    racer = threading.Thread(target=_ensure)
    racer.start()
    racer.join(timeout=0.5)

    # Nada foi confirmado no meio da janela: a outra conexao nao enxerga a
    # elaboracao — nem ela sem o bloqueio.
    assert _exposed_derivations(reader, exp["experience_id"]) == []
    assert (
        int(
            reader.execute(
                "SELECT COUNT(*) FROM interiority_elaborations"
            ).fetchone()[0]
        )
        == 0
    )

    release.set()
    opener.join(timeout=15)
    racer.join(timeout=15)
    assert not opener.is_alive() and not racer.is_alive()
    assert "error" not in outcome and "row" in outcome

    # Gravacao + captura viram visiveis juntas; nada fica sem bloqueio.
    assert _exposed_derivations(reader, exp["experience_id"]) == []
    assert _count(db, "interiority_elaborations") == 1
    assert _count(db, "derived_correction_impacts") == 2  # fonte + derivacao


def test_failure_in_the_capture_window_rolls_back_despite_concurrent_commit(
    tmp_path, monkeypatch
):
    """Falha EXATAMENTE entre gravar e capturar: o rollback desfaz tudo.

    Com a chamada concorrente (`ensure_schema`) rodando na mesma janela e a
    operacao falhando antes da captura, nada pode sobrar commitado: sem
    elaboracao orfa e sem derivacao sem bloqueio. Sem a protecao, o commit
    da chamada concorrente confirmaria a elaboracao gravada e o rollback
    seguinte ja nao teria o que desfazer.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-falha-janela",
        relation_id=rel,
    )
    circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-falha-janela",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp["experience_id"],
        reason="experiencia sob correcao antes da elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    reader = _reader(tmp_path)
    written = threading.Event()
    release = threading.Event()
    real_create = derived_correction_records.create_elaboration

    def failing_create(db_, **kwargs):
        row = real_create(db_, **kwargs)
        # Mesma janela do teste anterior, terminando em FALHA antes da captura.
        written.set()
        assert release.wait(timeout=10)
        raise RuntimeError("falha_entre_gravacao_e_captura")

    monkeypatch.setattr(
        derived_correction_records, "create_elaboration", failing_create
    )

    outcome: dict = {}

    def _open():
        try:
            derived_correction_records.create_captured_elaboration(
                db,
                agent_instance=_INSTANCE_A,
                user_id="alice",
                origin_relation_id=rel,
                origin_class="experience",
                idempotency_key="elab-falha-janela",
                experience_id=int(exp["experience_id"]),
                gap_id=None,
                source_refs=[f"conversation#{conv}"],
                subject="elaboracao que falha entre gravar e capturar",
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    opener = threading.Thread(target=_open)
    opener.start()
    assert written.wait(timeout=10)

    def _ensure():
        derived_corrections.ensure_schema(db)
        outcome["ensured"] = True

    racer = threading.Thread(target=_ensure)
    racer.start()
    racer.join(timeout=0.5)
    assert _exposed_derivations(reader, exp["experience_id"]) == []

    release.set()
    opener.join(timeout=15)
    racer.join(timeout=15)
    assert not opener.is_alive() and not racer.is_alive()

    assert isinstance(outcome.get("error"), RuntimeError)
    # Rollback real mesmo com a chamada concorrente na janela: a elaboracao
    # gravada antes da falha nao fica commitada nem sem bloqueio.
    assert _count(db, "interiority_elaborations") == 0
    assert _count(db, "derived_correction_impacts") == 1  # so o pedido
    assert _exposed_derivations(reader, exp["experience_id"]) == []


# ---------------------------------------------------------------------------
# Janela do `ensure_schema`: nada de transacao alheia confirmada
# ---------------------------------------------------------------------------


class _HookedCursor:
    """Cursor que dispara um gancho UMA vez na primeira execucao.

    O ponto de interrupcao da revisao e logo APOS a criacao do cursor: a
    primeira execucao e a proxima primitiva depois dela — exatamente a
    janela em que o schema soltava a guarda antes do DDL e do `commit()`.
    """

    def __init__(self, cursor, hook, state):
        self._cursor = cursor
        self._hook = hook
        self._state = state

    def execute(self, *args, **kwargs):
        if not self._state["fired"]:
            self._state["fired"] = True
            self._hook()
        return self._cursor.execute(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _HookedConn:
    """Proxy de conexao: o cursor criado por `cursor()` leva o gancho."""

    def __init__(self, conn, hook):
        self._conn = conn
        self._hook = hook
        self._state = {"fired": False}

    def cursor(self, *args, **kwargs):
        return _HookedCursor(
            self._conn.cursor(*args, **kwargs), self._hook, self._state
        )

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_ensure_schema_window_cannot_touch_a_concurrent_transaction(tmp_path):
    """`ensure_schema` inteiro sob a guarda: nao confirma a transacao alheia.

    Interrupcao exata: logo apos a criacao do cursor. Nela uma operacao REAL
    (`transaction`) inicia a transacao dela na conexao compartilhada, grava
    e termina em rollback. O `commit()` do schema nunca pode confirmar essa
    gravacao: o rollback dela desfaz tudo, sem progresso fabricado.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    armed = threading.Event()
    release = threading.Event()
    written = threading.Event()
    release_racer = threading.Event()

    def _pause():
        # Janela EXATA: cursor criado, DDL e commit ainda nao rodaram.
        armed.set()
        assert release.wait(timeout=10)

    db.conn = _HookedConn(db.conn, _pause)
    outcome: dict = {}

    def _ensure():
        try:
            derived_corrections.ensure_schema(db)
            outcome["ensured"] = True
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["ensure_error"] = exc

    def _racer():
        # Operacao real com gravacao e rollback na mesma conexao.
        try:
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO conversations"
                    " (user_id, user_name, user_input, ai_response,"
                    "  relation_id, agent_instance)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "janela",
                        "janela",
                        "escrita concorrente na janela do schema",
                        "resposta",
                        rel,
                        _INSTANCE_A,
                    ),
                )
                written.set()
                assert release_racer.wait(timeout=10)
                raise RuntimeError("falha_apos_gravacao_na_janela")
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["racer_error"] = exc

    opener = threading.Thread(target=_ensure)
    opener.start()
    assert armed.wait(timeout=10)

    racer = threading.Thread(target=_racer)
    racer.start()
    wrote_in_window = written.wait(timeout=0.5)

    release.set()
    opener.join(timeout=15)
    release_racer.set()
    racer.join(timeout=15)
    assert not opener.is_alive() and not racer.is_alive()

    assert "ensure_error" not in outcome and outcome.get("ensured") is True
    # Sob a guarda, a gravacao concorrente nem comeca na janela...
    assert not wrote_in_window
    # ...e o rollback dela e real: nada sobra commitado.
    assert isinstance(outcome.get("racer_error"), RuntimeError)
    assert _count(db, "conversations", user_id="janela") == 0
    # Schema criado inteiro, sem tocar em transacao de terceiros.
    assert _count(db, "derived_corrections") == 0
    assert _count(db, "derived_correction_impacts") == 0


# ---------------------------------------------------------------------------
# Dois objetos, duas conexoes: a leitura descreve um unico estado
# ---------------------------------------------------------------------------


def test_two_db_objects_two_connections_read_one_consistent_state(
    tmp_path, monkeypatch
):
    """A confirmacao nao cai entre a lista de bloqueios e o conteudo.

    Sequencia da revisao com DOIS objetos `db` e DUAS conexoes reais sobre o
    mesmo arquivo: a leitura (conexao A) le a lista de bloqueios; no meio, a
    OUTRA conexao confirma uma correcao; a leitura segue para o conteudo. A
    guarda e do banco (`core.db.db_lock`), nao do objeto: a confirmacao nao
    poe na janela e o recorte devolve um unico estado — nunca conteudo novo
    com lista de bloqueios velha.
    """
    db_a = _db(tmp_path)
    rel = _register(db_a, "alice", instance=_INSTANCE_A)
    conv = _conversation(db_a, rel, instance=_INSTANCE_A, user="alice")
    circuit_a = InteriorityCircuit(
        db_a, _generator("ALICE"), agent_instance=_INSTANCE_A
    )
    exp = circuit_a.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-estado-unico",
        relation_id=rel,
    )

    # Segundo objeto `db` com CONEXAO e guarda proprias sobre o MESMO banco.
    db_b = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db_b.conn = sqlite3.connect(str(tmp_path / "m2d.db"), check_same_thread=False)
    db_b.conn.row_factory = sqlite3.Row
    db_b._lock = threading.Lock()
    db_b.agent_instance = _INSTANCE_A
    circuit_b = InteriorityCircuit(
        db_b, _generator("ALICE"), agent_instance=_INSTANCE_A
    )

    listed = threading.Event()
    release = threading.Event()
    real_blocked = interiority_context.blocked_records
    state = {"reads": 0}

    def pausing_blocked(db_, *, agent_instance, origin_relation_id):
        result = real_blocked(
            db_, agent_instance=agent_instance, origin_relation_id=origin_relation_id
        )
        state["reads"] += 1
        if state["reads"] == 1:
            # Janela exata: lista de bloqueios ja lida, conteudo ainda nao.
            listed.set()
            assert release.wait(timeout=10)
        return result

    monkeypatch.setattr(interiority_context, "blocked_records", pausing_blocked)

    outcome: dict = {}

    def _read():
        outcome["ctx"] = circuit_a.retrieve_context(
            participant_user_id="alice", relation_id=rel
        )

    reader = threading.Thread(target=_read)
    reader.start()
    assert listed.wait(timeout=10)

    # A outra conexao "confirma uma correcao" no meio da leitura.
    def _confirm():
        circuit_b.apply_correction(
            participant_user_id="alice",
            idempotency_key="corr-no-meio-da-leitura",
            action=ACTION_CORRECTION,
            target_kind="experience",
            target_id=int(exp["experience_id"]),
            reason="correcao confirmada entre a lista de bloqueios e o conteudo",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
        )
        outcome["confirmed"] = True

    writer = threading.Thread(target=_confirm)
    writer.start()
    writer.join(timeout=0.5)

    probe = _reader(tmp_path)
    landed = int(
        probe.execute("SELECT COUNT(*) FROM derived_corrections").fetchone()[0]
    )
    # A confirmacao nao poe no meio da leitura.
    assert landed == 0

    release.set()
    reader.join(timeout=15)
    writer.join(timeout=15)
    assert not reader.is_alive() and not writer.is_alive()

    # O recorte nunca mistura estados: ou reflete a confirmacao (material
    # bloqueado) ou o estado anterior inteiro (material presente, nada
    # withholdido).
    ctx = outcome["ctx"]
    if landed:
        assert MARK_ALICE not in _dump(ctx)
        assert ctx["correction_withheld"] == {"pending": 1, "retracted": 0}
    else:
        assert MARK_ALICE in _dump(ctx)
        assert ctx["correction_withheld"] == {"pending": 0, "retracted": 0}

    # Depois da confirmacao, a proxima leitura ja reflete o novo estado.
    ctx2 = circuit_a.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_ALICE not in _dump(ctx2)
    assert ctx2["correction_withheld"] == {"pending": 1, "retracted": 0}


def test_second_object_own_lock_commit_cannot_confirm_the_capture_window(
    tmp_path, monkeypatch
):
    """No segundo objeto, `commit()` sob `self._lock` nao cai na janela.

    A guarda registrada por banco era do primeiro objeto; para o segundo, o
    proprio `_lock` era outra trava — e operacoes REAIS que usam
    `self._lock` diretamente (`create_user`) faziam `commit()` na mesma
    conexao no meio da transacao protegida: a elaboracao gravada virava
    visivel sem o bloqueio dela. Com a guarda unificada por banco, o
    `commit()` sob `self._lock` espera a janela fechar — gravacao e captura
    seguem juntas.
    """
    db_a = _db(tmp_path)
    rel = _register(db_a, "alice", instance=_INSTANCE_A)
    conv = _conversation(db_a, rel, instance=_INSTANCE_A, user="alice")
    circuit_a = InteriorityCircuit(
        db_a, _generator("ALICE"), agent_instance=_INSTANCE_A
    )
    exp = circuit_a.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-segundo-objeto",
        relation_id=rel,
    )
    circuit_a.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-segundo-objeto",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp["experience_id"],
        reason="experiencia sob correcao antes da elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )

    # Segundo objeto com CONEXAO e `_lock` proprios sobre o MESMO arquivo.
    db_b = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db_b.conn = sqlite3.connect(str(tmp_path / "m2d.db"), check_same_thread=False)
    db_b.conn.row_factory = sqlite3.Row
    db_b._lock = threading.Lock()
    db_b.agent_instance = _INSTANCE_A

    probe = _reader(tmp_path)
    written = threading.Event()
    release = threading.Event()
    real_create = derived_correction_records.create_elaboration

    def paused_create(db_, **kwargs):
        row = real_create(db_, **kwargs)
        # Janela EXATA: elaboracao gravada no objeto B, bloqueio ainda nao.
        written.set()
        assert release.wait(timeout=10)
        return row

    monkeypatch.setattr(
        derived_correction_records, "create_elaboration", paused_create
    )

    outcome: dict = {}

    def _open():
        try:
            outcome["row"] = derived_correction_records.create_captured_elaboration(
                db_b,
                agent_instance=_INSTANCE_A,
                user_id="alice",
                origin_relation_id=rel,
                origin_class="experience",
                idempotency_key="elab-segundo-objeto",
                experience_id=int(exp["experience_id"]),
                gap_id=None,
                source_refs=[f"conversation#{conv}"],
                subject="elaboracao capturada pelo segundo objeto",
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    opener = threading.Thread(target=_open)
    opener.start()
    assert written.wait(timeout=10)

    # Operacao REAL do segundo objeto que commita sob `self._lock` direto,
    # na mesma conexao, no meio da janela gravacao-captura.
    def _commit():
        db_b.create_user("janela-objeto-b", "Usuario B")
        outcome["user"] = True

    racer = threading.Thread(target=_commit)
    racer.start()
    racer.join(timeout=0.5)

    # Nada cai no meio: a derivacao nunca aparece sem o bloqueio e o
    # `commit()` sob `self._lock` nao confirmou a transacao protegida.
    assert _exposed_derivations(probe, exp["experience_id"]) == []
    assert (
        int(
            probe.execute(
                "SELECT COUNT(*) FROM users WHERE user_id = ?",
                ("janela-objeto-b",),
            ).fetchone()[0]
        )
        == 0
    )

    release.set()
    opener.join(timeout=15)
    racer.join(timeout=15)
    assert not opener.is_alive() and not racer.is_alive()
    assert "error" not in outcome and "row" in outcome

    # Depois da janela: gravacao + captura viram visiveis juntas e a
    # operacao sob `self._lock` conclui.
    assert _exposed_derivations(probe, exp["experience_id"]) == []
    assert _count(db_a, "interiority_elaborations") == 1
    assert _count(db_a, "derived_correction_impacts") == 2  # fonte + derivacao
    assert outcome.get("user") is True
    assert (
        int(
            probe.execute(
                "SELECT COUNT(*) FROM users WHERE user_id = ?",
                ("janela-objeto-b",),
            ).fetchone()[0]
        )
        == 1
    )


# ---------------------------------------------------------------------------
# Busca de questoes: bloqueadas nao consomem a janela de corte
# ---------------------------------------------------------------------------


def test_context_search_keeps_eligible_questions_beyond_blocked_window(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)

    # 56 questoes vivas no mesmo escopo; as 46 primeiras (mesmo ranking,
    # desempate por id) vao ficar bloqueadas por correcao — mais do que o
    # teto interno de 50 da busca pode devolver de uma vez.
    gap_ids = []
    for i in range(1, 57):
        question = circuit.propose_question(
            participant_user_id="alice",
            topic=f"topico {i}",
            the_gap=(
                f"{MARK_GAP} {i}: como separar fonte de inferencia?"
                if i <= 46
                else f"pergunta elegivel {i}: como separar fonte de inferencia?"
            ),
            question_kind="sense_question",
            source_kind="conversation",
            relevance_justification=f"justificativa {i}",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
        )
        assert question["accepted"] is True
        gap_ids.append(int(question["gap_id"]))
    blocked_ids, eligible_ids = gap_ids[:46], gap_ids[46:]
    for i, gap_id in enumerate(blocked_ids, start=1):
        circuit.apply_correction(
            participant_user_id="alice",
            idempotency_key=f"corr-questao-{i}",
            action=ACTION_CORRECTION,
            target_kind="question",
            target_id=gap_id,
            reason=f"correcao da questao {i}",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
        )

    # Recorte curto: corte REAL declarado, nada de material bloqueado.
    ctx = circuit.retrieve_context(
        participant_user_id="alice", relation_id=rel, limit=5
    )
    ids_out = [item["item_id"] for item in ctx["items"]]
    assert len(ids_out) == 5
    assert set(ids_out) <= set(eligible_ids)
    assert ctx["truncated"] is True
    assert MARK_GAP not in _dump(ctx)
    assert ctx["correction_withheld"] == {"pending": 46, "retracted": 0}

    # Recorte largo: TODAS as elegiveis aparecem — inclusive as que estavam
    # alem do teto interno da busca quando as bloqueadas ocupavam a janela.
    ctx2 = circuit.retrieve_context(
        participant_user_id="alice", relation_id=rel, limit=20
    )
    ids_out2 = [item["item_id"] for item in ctx2["items"]]
    assert set(ids_out2) == set(eligible_ids)
    assert ctx2["truncated"] is False


# ---------------------------------------------------------------------------
# Expurgo por Relation alcanca o ledger, preservando os demais escopos
# ---------------------------------------------------------------------------


def test_erase_reaches_correction_ledger_and_preserves_other_relations(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice", instance=_INSTANCE_A)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    conv_alice = _conversation(db, rel_alice, instance=_INSTANCE_A, user="alice")
    conv_carol = _conversation(db, rel_carol, instance=_INSTANCE_A, user="carol")
    circuit = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)

    exp_alice, _ = _write(
        circuit, user="alice", rel=rel_alice, conv=conv_alice, key="alice",
        marker=MARK_ALICE, tag="A",
    )
    exp_carol, _ = _write(
        circuit, user="carol", rel=rel_carol, conv=conv_carol, key="carol",
        marker=MARK_CAROL, tag="A",
    )
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key="corr-alice-3",
        action=ACTION_CORRECTION,
        target_kind="experience",
        target_id=exp_alice["experience_id"],
        reason=f"{MARK_ALICE}: motivo privado da correcao",
        source_refs=[f"conversation#{conv_alice}"],
        relation_id=rel_alice,
    )
    circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=_decisions(
            applied["impacts"], STATE_RETAINED, reason=f"{MARK_ALICE}: decisao privada"
        ),
        relation_id=rel_alice,
    )
    circuit.apply_correction(
        participant_user_id="carol",
        idempotency_key="corr-carol-1",
        action=ACTION_RETRACTION,
        target_kind="experience",
        target_id=exp_carol["experience_id"],
        reason=f"{MARK_CAROL}: motivo da carol",
        source_refs=[f"conversation#{conv_carol}"],
        relation_id=rel_carol,
    )

    # Mesmo criterio do inventario do expurgo: toda coluna das tabelas novas
    # tem decisao explicita (conteudo redigido ou audit-safe).
    for table in ("derived_corrections", "derived_correction_impacts"):
        columns = [
            row[1]
            for row in db.conn.execute(f"PRAGMA table_info({table})")
        ]
        mapped = set(_ERASE_FIELDS.get(table, []))
        undecided = [
            col for col in columns if col not in mapped and not preserved_field(col)
        ]
        assert not undecided, f"{table}: colunas sem decisao: {undecided}"

    erase_relation(db.conn, rel_alice)
    assert verify_relation_erase(db.conn, rel_alice) == {}

    row = db.conn.execute(
        "SELECT action, reason, source_refs_json FROM derived_corrections"
        " WHERE origin_relation_id = ?",
        (rel_alice,),
    ).fetchone()
    assert row["action"] == "" and row["reason"] == ""
    assert row["source_refs_json"] == ""
    for impact in db.conn.execute(
        "SELECT state, resolution_reason FROM derived_correction_impacts"
        " WHERE origin_relation_id = ?",
        (rel_alice,),
    ).fetchall():
        assert impact["state"] == "" and impact["resolution_reason"] is None

    # A outra Relation permanece intacta.
    carol_row = db.conn.execute(
        "SELECT reason FROM derived_corrections WHERE origin_relation_id = ?",
        (rel_carol,),
    ).fetchone()
    assert MARK_CAROL in carol_row["reason"]
    carol_impact = db.conn.execute(
        "SELECT state FROM derived_correction_impacts WHERE origin_relation_id = ?",
        (rel_carol,),
    ).fetchone()
    assert carol_impact["state"] == STATE_RETRACTED


# ---------------------------------------------------------------------------
# Guarda entre processos: as janelas nao abrem para OUTRO processo
# ---------------------------------------------------------------------------

# Segundo processo = interpretador NOVO com conexao propria sobre o MESMO
# arquivo. `multiprocessing` com `fork` nao serve: o filho herda conexoes
# abertas e a exclusao do SQLite nao se sustenta entre os dois. O filho aplica
# o MESMO isolamento do `tests/conftest.py` (os stubs de dependencias pesadas
# vivem so no processo do pytest; sem eles o import do `core` morre em CI).
_RACER_SCRIPT = """
import importlib.util
import json
import os
import sqlite3
import sys
import threading

args = json.loads(sys.argv[1])
sys.path.insert(0, args["repo"])

_spec = importlib.util.spec_from_file_location(
    "jungagent_test_conftest", os.path.join(args["repo"], "tests", "conftest.py")
)
_conftest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_conftest)

# `core/__init__` importa `from openai import OpenAI`; o stub do conftest nao
# traz o atributo — mesmo ajuste da capa deste arquivo de teste.
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.database import HybridDatabaseManager  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

db = HybridDatabaseManager.__new__(HybridDatabaseManager)
db.conn = sqlite3.connect(args["db_path"], check_same_thread=False)
db.conn.row_factory = sqlite3.Row
db._lock = threading.RLock()
db.agent_instance = args["instance"]

with open(args["attempt"], "w", encoding="utf-8") as handle:
    handle.write("1")
result = {"ok": False, "error": "nao chegou a confirmar"}
try:
    if args.get("op") == "finalize":
        import time

        import core.db.interiority_elaborations as _iel

        if args.get("midway"):
            _real_change = _iel.material_change_write

            def _paused_change(db_, **kwargs):
                # Janela EXATA: registro atualizado, versionamento e commit ainda nao.
                with open(args["midway"], "w", encoding="utf-8") as handle:
                    handle.write("1")
                deadline = time.time() + 30.0
                while not os.path.exists(args["release"]):
                    if time.time() >= deadline:
                        raise RuntimeError("janela do fechamento nao liberada")
                    time.sleep(0.02)
                return _real_change(db_, **kwargs)

            _iel.material_change_write = _paused_change
        closed = _iel.finalize_elaboration(db, int(args["elaboration_id"]))
        result = {"ok": True, "status": str(closed.get("status"))}
    else:
        circuit = InteriorityCircuit(db, agent_instance=args["instance"])
        applied = circuit.apply_correction(
            participant_user_id=args["user"],
            idempotency_key=args["key"],
            action=args["action"],
            target_kind="experience",
            target_id=int(args["experience_id"]),
            reason=args["reason"],
            source_refs=[args["ref"]],
            relation_id=args["relation_id"],
        )
        result = {"ok": True, "correction_id": int(applied["correction_id"])}
except BaseException as exc:  # noqa: BLE001 — o erro volta para o teste
    result = {"ok": False, "error": repr(exc)}
with open(args["done"], "w", encoding="utf-8") as handle:
    handle.write(json.dumps(result))
"""


def _spawn_racer(tmp_path, **fields):
    """Segundo PROCESSO pronto para confirmar uma correcao no mesmo banco."""
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    payload = {
        "repo": repo,
        "db_path": str(tmp_path / "m2d.db"),
        "attempt": str(tmp_path / "racer-attempt.json"),
        "done": str(tmp_path / "racer-done.json"),
        "instance": _INSTANCE_A,
        "user": "alice",
        "action": ACTION_CORRECTION,
    }
    payload.update(fields)
    return subprocess.Popen(
        [sys.executable, "-c", _RACER_SCRIPT, json.dumps(payload)],
        cwd=repo,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_marker(path, proc, timeout=60.0):
    """Espera o marcador do processo filho; sem ele, o erro dele vira assert."""
    deadline = time.time() + timeout
    while time.time() < deadline and not os.path.exists(path):
        time.sleep(0.05)
    if os.path.exists(path):
        return
    detail = ""
    if proc.poll() is not None:
        _out, err = proc.communicate(timeout=10)
        detail = (err or "")[-2000:]
    raise AssertionError(f"marcador {path} nao chegou rc={proc.poll()}: {detail}")


def _landed_corrections(conn):
    return int(
        conn.execute("SELECT COUNT(*) FROM derived_corrections").fetchone()[0]
    )


def _assert_window_closed(racer, done, probe, grace=2.0):
    """Com a janela aberta, a confirmacao do outro processo nao acontece.

    Ate a janela fechar nada aterrissa no banco nem conclui no outro processo
    — sem a guarda entre processos, a confirmacao cai no meio e o contador
    para de ser zero.
    """
    deadline = time.time() + grace
    while time.time() < deadline:
        assert _landed_corrections(probe) == 0
        assert not os.path.exists(done)
        time.sleep(0.05)
    assert racer.poll() is None, "o outro processo concluiu dentro da janela"


def test_second_process_confirmation_cannot_land_inside_the_read_window(
    tmp_path, monkeypatch
):
    """Dois processos, conexoes reais: a janela de leitura nao abre.

    A leitura pausa na janela exata — lista de bloqueios ja lida, conteudo
    ainda nao — e OUTRO processo (interpretador novo, conexao propria sobre o
    MESMO arquivo) tenta confirmar a correcao ali. A guarda do banco
    (`core.db.db_lock`) e exclusiva TAMBEM entre processos (mutex por
    transacao SQLite): a confirmacao nao aterrissa nem conclui com a janela
    aberta e o recorte nunca busca conteudo com lista de bloqueios antiga.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-processo-leitura",
        relation_id=rel,
    )

    listed = threading.Event()
    release = threading.Event()
    real_blocked = interiority_context.blocked_records
    state = {"reads": 0}

    def pausing_blocked(db_, *, agent_instance, origin_relation_id):
        result = real_blocked(
            db_, agent_instance=agent_instance, origin_relation_id=origin_relation_id
        )
        state["reads"] += 1
        if state["reads"] == 1:
            # Janela exata: lista de bloqueios ja lida, conteudo ainda nao.
            listed.set()
            assert release.wait(timeout=30)
        return result

    monkeypatch.setattr(interiority_context, "blocked_records", pausing_blocked)

    outcome: dict = {}

    def _read():
        outcome["ctx"] = circuit.retrieve_context(
            participant_user_id="alice", relation_id=rel
        )

    reader = threading.Thread(target=_read)
    reader.start()
    assert listed.wait(timeout=30)

    # OUTRO PROCESSO tenta confirmar a correcao no meio da leitura.
    attempt = tmp_path / "racer-attempt.json"
    done = tmp_path / "racer-done.json"
    racer = _spawn_racer(
        tmp_path,
        key="corr-processo-leitura",
        reason="correcao confirmada por outro processo na janela de leitura",
        ref=f"conversation#{conv}",
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
    )
    _wait_marker(attempt, racer)
    probe = _reader(tmp_path)
    _assert_window_closed(racer, done, probe)

    release.set()
    reader.join(timeout=30)
    assert not reader.is_alive()
    _wait_marker(done, racer)
    _out, err = racer.communicate(timeout=30)
    assert racer.returncode == 0, err
    payload = json.loads(done.read_text(encoding="utf-8"))
    assert payload["ok"] is True, payload

    # O recorte descreveu o estado ANTERIOR inteiro — nunca uma mistura de
    # lista de bloqueios antiga com conteudo novo.
    ctx = outcome["ctx"]
    assert MARK_ALICE in _dump(ctx)
    assert ctx["correction_withheld"] == {"pending": 0, "retracted": 0}

    # Depois da janela, a proxima leitura ja reflete a confirmacao inteira.
    ctx2 = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_ALICE not in _dump(ctx2)
    assert ctx2["correction_withheld"] == {"pending": 1, "retracted": 0}
    assert _exposed_derivations(probe, exp["experience_id"]) == []


def test_second_process_correction_cannot_land_inside_the_source_verification_window(
    tmp_path, monkeypatch
):
    """Dois processos: verificacao da fonte e gravacao nao se entreabrem.

    A elaboracao pausa DEPOIS da verificacao da fonte (ancoras verificadas,
    gravacao pendente) sob a guarda, e OUTRO processo tenta confirmar a
    correcao da fonte ali. A confirmacao nao cai no meio: ou e anterior a
    guarda (e a recusa fica registrada) ou posterior a secao (e a captura
    cobre a derivacao) — nunca entre a verificacao e a gravacao.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    exp = circuit.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_ALICE}: experiencia privada de alice",
        source_refs=[f"conversation#{conv}"],
        idempotency_key="exp-processo-fonte",
        relation_id=rel,
    )

    verified = threading.Event()
    release = threading.Event()
    real_verify = interiority_elaborate.verify_anchor_support
    state = {"verifies": 0}

    def pausing_verify(db_, refs, **kwargs):
        support = real_verify(db_, refs, **kwargs)
        state["verifies"] += 1
        if state["verifies"] == 1:
            # Janela exata: fonte ja verificada, gravacao ainda pendente.
            verified.set()
            assert release.wait(timeout=30)
        return support

    monkeypatch.setattr(
        interiority_elaborate, "verify_anchor_support", pausing_verify
    )

    outcome: dict = {}

    def _open():
        outcome["elab"] = circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-processo-fonte",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
            experience_id=int(exp["experience_id"]),
            subject="elaboracao com correcao em outro processo",
        )

    worker = threading.Thread(target=_open)
    worker.start()
    assert verified.wait(timeout=30)

    # OUTRO PROCESSO tenta confirmar a correcao no meio da abertura.
    attempt = tmp_path / "racer-attempt.json"
    done = tmp_path / "racer-done.json"
    racer = _spawn_racer(
        tmp_path,
        key="corr-processo-fonte",
        reason="correcao da fonte entre a verificacao e a gravacao",
        ref=f"conversation#{conv}",
        relation_id=rel,
        experience_id=int(exp["experience_id"]),
    )
    _wait_marker(attempt, racer)
    probe = _reader(tmp_path)
    _assert_window_closed(racer, done, probe)

    release.set()
    worker.join(timeout=30)
    assert not worker.is_alive()
    _wait_marker(done, racer)
    _out, err = racer.communicate(timeout=30)
    assert racer.returncode == 0, err
    payload = json.loads(done.read_text(encoding="utf-8"))
    assert payload["ok"] is True, payload

    # A confirmacao entrou DEPOIS da janela: gravacao + captura vieram antes e
    # o pedido cobre a derivacao gravada — nada fica exposto.
    assert _exposed_derivations(probe, exp["experience_id"]) == []
    assert _count(db, "interiority_elaborations") == 1
    assert "elab" in outcome
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    assert MARK_ALICE not in _dump(ctx)
    assert ctx["correction_withheld"]["pending"] >= 1


# ---------------------------------------------------------------------------
# Fechamento inteiro sob a guarda: leitura e commit alheio nao entram no meio
# ---------------------------------------------------------------------------


def _stale_partial_decided(db, circuit, rel, conv, tag):
    """Elaboracao `partial` decidida `retained` com o fechamento pendente.

    O registro guarda o estado do fechamento interrompido (`partial`, com
    `contracanto_failed`) enquanto as tres vozes ja derivam `completed` — a
    retentativa gravou a voz que faltava e ninguem fechou depois. O fechamento
    que falta e o que TROCA o material visivel (`status`/`warnings`) e devolve
    o impacto da elaboracao a `pending`. Devolve o id da elaboracao.
    """

    def failing_contracanto(voice, payload):
        if voice == "contracanto":
            raise ValueError("geracao_indisponivel")
        return f"voz {voice} de ALICE_{tag}"

    elab = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key=f"elab-{tag.lower()}",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        subject="elaboracao com o fechamento pendente",
        voice_generator=failing_contracanto,
    )
    assert elab["status"] == "partial"
    assert elab["warnings"] == ["contracanto_failed"]
    elaboration_id = int(elab["elaboration_id"])
    # Retentativa grava a voz que faltava; o fechamento continua pendente e o
    # registro segue `partial` com as tres vozes ja gravadas.
    record_captured_voice(
        db,
        elaboration_id,
        "contracanto",
        status="recorded",
        content=f"texto novo de contracanto de ALICE_{tag}",
        error_detail=None,
        duration_ms=1,
        source_refs=[f"conversation#{conv}"],
        provenance={},
        origin_relation_id=rel,
    )
    applied = circuit.apply_correction(
        participant_user_id="alice",
        idempotency_key=f"corr-{tag.lower()}",
        action=ACTION_CORRECTION,
        target_kind="elaboration",
        target_id=elaboration_id,
        reason="revisao do estado visivel da elaboracao",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert len(applied["impacts"]) == 4
    done = circuit.reconcile_correction(
        participant_user_id="alice",
        correction_id=applied["correction_id"],
        decisions=_decisions(applied["impacts"], STATE_RETAINED),
        relation_id=rel,
    )
    assert done["status"] == "reconciled"
    assert _elaboration_material_version(db, elaboration_id) == 0
    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    item = next(row for row in ctx["items"] if row.get("item_kind") == "elaboration")
    assert item["status"] == "partial"
    assert item["warnings"] == ["contracanto_failed"]
    return elaboration_id


def _finalize_window_state(reader, elaboration_id):
    """(status, estado do impacto, `material_version`) commitados da elaboracao."""
    row = reader.execute(
        "SELECT status FROM interiority_elaborations WHERE id = ?",
        (int(elaboration_id),),
    ).fetchone()
    impact = reader.execute(
        "SELECT state, material_version FROM derived_correction_impacts"
        " WHERE record_kind = 'elaboration' AND record_id = ?",
        (int(elaboration_id),),
    ).fetchone()
    return row["status"], impact["state"], int(impact["material_version"])


def test_second_process_finalize_cannot_land_inside_the_read_window(
    tmp_path, monkeypatch
):
    """Dois processos: a leitura nao cai no meio do fechamento em voo.

    O OUTRO processo (interpretador novo, conexao propria sobre o MESMO
    arquivo) entra no `finalize_elaboration` que troca o material visivel da
    elaboracao (`partial` -> `completed`) e devolve o impacto dela a `pending`,
    e pausa DENTRO da transacao do fechamento (registro atualizado, versionamento
    e commit ainda nao). A leitura do recorte — lista de bloqueios e busca de
    conteudo — acontece nessa janela: com a guarda `core.db.db_lock` durante
    TODO o fechamento (leitura, atualizacao, versionamento e commit), ela nem
    comeca com o fechamento aberto e so roda depois do commit. Sem a guarda, a
    leitura lia a lista de bloqueios antes do fechamento e buscava o material
    alterado depois dele — expondo o material que voltou a `pending`.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "JANELA_FECHAMENTO"
    )

    # O outro processo entra no fechamento e pausa dentro da transacao dele.
    attempt = tmp_path / "racer-attempt.json"
    midway = tmp_path / "racer-midway.json"
    release_file = tmp_path / "racer-release.json"
    done = tmp_path / "racer-done.json"
    racer = _spawn_racer(
        tmp_path,
        op="finalize",
        elaboration_id=elaboration_id,
        midway=str(midway),
        release=str(release_file),
    )
    _wait_marker(attempt, racer)
    _wait_marker(midway, racer)

    # A leitura entra agora: com a janela do fechamento aberta no outro
    # processo, ela nao chega nem a ler a lista de bloqueios.
    listed = threading.Event()
    release = threading.Event()
    real_blocked = interiority_context.blocked_records
    state = {"reads": 0}

    def pausing_blocked(db_, *, agent_instance, origin_relation_id):
        result = real_blocked(
            db_, agent_instance=agent_instance, origin_relation_id=origin_relation_id
        )
        state["reads"] += 1
        if state["reads"] == 1:
            listed.set()
            assert release.wait(timeout=30)
        return result

    monkeypatch.setattr(interiority_context, "blocked_records", pausing_blocked)

    outcome: dict = {}

    def _read():
        outcome["ctx"] = circuit.retrieve_context(
            participant_user_id="alice", relation_id=rel
        )

    reader = threading.Thread(target=_read)
    reader.start()
    deadline = time.time() + 2.0
    while time.time() < deadline:
        assert not listed.is_set(), "a leitura entrou na janela do fechamento"
        assert not os.path.exists(done)
        time.sleep(0.05)
    assert reader.is_alive(), "a leitura concluiu no meio do fechamento"

    # O fechamento conclui e so entao a leitura acontece: nunca a lista de
    # bloqueios de antes do fechamento com o material de depois dele.
    release_file.write_text("1", encoding="utf-8")
    _wait_marker(done, racer)
    _out, err = racer.communicate(timeout=30)
    assert racer.returncode == 0, err
    payload = json.loads(done.read_text(encoding="utf-8"))
    assert payload["ok"] is True, payload
    assert payload["status"] == "completed"

    release.set()
    reader.join(timeout=30)
    assert not reader.is_alive()
    assert state["reads"] == 1

    # O recorte nunca expoe o material que voltou a `pending`: descreve o
    # estado pos-fechamento inteiro, com a elaboracao fora ate a decisao da
    # versao nova.
    ctx = outcome["ctx"]
    assert all(row.get("item_kind") != "elaboration" for row in ctx["items"])
    assert "voz coro de ALICE_JANELA_FECHAMENTO" not in _dump(ctx)
    assert "texto novo de contracanto de ALICE_JANELA_FECHAMENTO" not in _dump(ctx)
    assert ctx["correction_withheld"] == {"pending": 1, "retracted": 0}
    assert _finalize_window_state(_reader(tmp_path), elaboration_id) == (
        "completed",
        STATE_PENDING,
        1,
    )


def test_finalize_window_shared_connection_commit_cannot_interfere(
    tmp_path, monkeypatch
):
    """`commit` concorrente na MESMA conexao nao confirma o fechamento pela metade.

    Interrupcao exata: depois de atualizar o registro e antes do versionamento
    e do `commit` — a transacao do fechamento aberta. Duas chamadas reais que
    commitam nessa conexao disputam a MESMA guarda e ficam de fora da janela:
    `db.transaction` (gravacao + `commit` sob `db._lock`, unificado a guarda do
    banco) e o `ensure_schema` do circuito (DDL + `commit`, que os leitores
    concorrentes rodam — tambem inteiro sob a guarda desde a verificacao,
    revisao M2). Sem a protecao, o `commit` de qualquer uma delas confirmaria a
    atualizacao no meio — `status` novo visivel com o impacto ainda decidido na
    versao antiga, exatamente o material que voltou a `pending` exposto. Com a
    guarda em todo o fechamento, as duas chamadas ESPERAM e a gravacao + o
    versionamento viram visiveis juntos.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(db, circuit, rel, conv, "COMMIT_ALHEIO")

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()
    real_change = interiority_elaborations.material_change_write

    def pausing_change(db_, **kwargs):
        # Janela EXATA: registro atualizado, versionamento e commit ainda nao.
        window.set()
        assert release.wait(timeout=10)
        return real_change(db_, **kwargs)

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", pausing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    # Chamadas concorrentes reais que commitam na mesma conexao.
    guarded = threading.Event()

    def _transaction():
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO conversations"
                " (user_id, user_name, user_input, ai_response, relation_id,"
                "  agent_instance) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "janela",
                    "janela",
                    "commit concorrente na janela do fechamento",
                    "resposta",
                    rel,
                    _INSTANCE_A,
                ),
            )
        guarded.set()

    ensured = threading.Event()

    def _ensure():
        interiority_store.ensure_schema(db)
        ensured.set()

    racer = threading.Thread(target=_transaction)
    schema_racer = threading.Thread(target=_ensure)
    racer.start()
    schema_racer.start()
    racer.join(timeout=0.5)
    assert racer.is_alive() and not guarded.is_set(), (
        "o `commit` sob `db._lock` caiu no meio da transacao do fechamento"
    )
    schema_racer.join(timeout=0.5)
    assert not ensured.is_set(), (
        "o `commit` do `ensure_schema` caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    racer.join(timeout=15)
    schema_racer.join(timeout=15)
    assert (
        not closer.is_alive() and not racer.is_alive() and not schema_racer.is_alive()
    )
    assert ensured.is_set()  # as duas chamadas rodaram depois do fechamento
    assert "error" not in outcome and "closed" in outcome
    assert outcome["closed"]["status"] == "completed"

    # Gravacao e versionamento viram visiveis juntos — nada decidido pela
    # metade — e a chamada concorrente rodou depois, sem quebrar nada.
    assert _finalize_window_state(probe, elaboration_id) == (
        "completed",
        STATE_PENDING,
        1,
    )
    assert _elaboration_material_version(db, elaboration_id) == 1
    assert _count(db, "conversations", user_id="janela") == 1


def test_finalize_failure_rolls_back_inside_the_guard_window(tmp_path, monkeypatch):
    """Falha EXATAMENTE no meio do fechamento: rollback real, nada confirmado.

    Com o `commit` concorrente (`db.transaction`, sob `db._lock` unificado a
    guarda) tentando entrar na mesma janela e o fechamento falhando antes do
    versionamento, nada pode sobrar commitado: sem `status` novo sem a versao
    nova e sem decisao que passe a cobrir material trocado. Sem a protecao, o
    commit da chamada concorrente confirmaria a atualizacao e o rollback
    seguinte ja nao teria o que desfazer.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(db, circuit, rel, conv, "ROLLBACK_GUARDADO")

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()

    def failing_change(db_, **kwargs):
        # Mesma janela do teste anterior, terminando em FALHA antes do commit.
        window.set()
        assert release.wait(timeout=10)
        raise sqlite3.OperationalError("falha_no_meio_do_fechamento")

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", failing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    guarded = threading.Event()

    def _transaction():
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO conversations"
                " (user_id, user_name, user_input, ai_response, relation_id,"
                "  agent_instance) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "janela",
                    "janela",
                    "commit concorrente na janela da falha",
                    "resposta",
                    rel,
                    _INSTANCE_A,
                ),
            )
        guarded.set()

    racer = threading.Thread(target=_transaction)
    racer.start()
    racer.join(timeout=0.5)
    assert racer.is_alive() and not guarded.is_set()
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    racer.join(timeout=15)
    assert not closer.is_alive() and not racer.is_alive()

    assert isinstance(outcome.get("error"), sqlite3.OperationalError)
    # Rollback real mesmo com a chamada concorrente na janela: nada da
    # atualizacao fica commitado e a decisao continua cobrindo o material
    # que ela de fato revisou.
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _elaboration_material_version(db, elaboration_id) == 0
    assert _impact_states(db)[("elaboration", elaboration_id)] == STATE_RETAINED


def test_ensure_schema_check_window_cannot_open_a_close_before_the_commit(
    tmp_path,
):
    """Janela EXATA da revisao: verificacao passada, `commit` ainda nao.

    Com a conexao livre, o `ensure_schema` do circuito passava pela verificacao
    de `in_transaction` sem guarda e o fechamento iniciava a transacao dele na
    mesma conexao antes do `commit()` daqui — o `commit` concorrente confirmava
    a transacao do fechamento antes do versionamento do impacto (chamadores sem
    guarda propria, `experience_by_id` e `elaboration_by_key`, vivem nessa
    janela). Com a guarda em todo o `ensure_schema`, o fechamento iniciado
    nessa janela ESPERA: a transacao dele so nasce depois do `commit`, e o
    fechamento termina inteiro — gravacao e versionamento visiveis juntos.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "JANELA_DA_VERIFICACAO"
    )

    probe = _reader(tmp_path)
    armed = threading.Event()
    release = threading.Event()

    def _pause():
        # Janela EXATA: verificacao de `in_transaction` ja passou, DDL e
        # `commit` ainda nao rodaram.
        armed.set()
        assert release.wait(timeout=10)

    db.conn = _HookedConn(db.conn, _pause)
    outcome: dict = {}

    def _ensure():
        try:
            interiority_store.ensure_schema(db)
            outcome["ensured"] = True
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["ensure_error"] = exc

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["close_error"] = exc

    opener = threading.Thread(target=_ensure)
    opener.start()
    assert armed.wait(timeout=10)

    closer = threading.Thread(target=_close)
    closer.start()
    closer.join(timeout=0.5)
    # O fechamento iniciado na janela espera a guarda: nada de transacao dele
    # aberta antes do `commit` do schema e nada decidido pela metade.
    assert closer.is_alive() and "closed" not in outcome, (
        "o fechamento entrou entre a verificacao e o `commit` do `ensure_schema`"
    )
    assert not db.conn.in_transaction
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    opener.join(timeout=15)
    closer.join(timeout=15)
    assert not opener.is_alive() and not closer.is_alive()
    assert "ensure_error" not in outcome and outcome.get("ensured") is True
    assert "close_error" not in outcome and outcome["closed"]["status"] == "completed"
    assert _finalize_window_state(probe, elaboration_id) == (
        "completed",
        STATE_PENDING,
        1,
    )
    assert _elaboration_material_version(db, elaboration_id) == 1


def test_ensure_schema_commit_waits_for_a_close_failure_rollback(tmp_path, monkeypatch):
    """Falha no fechamento com rollback: o `commit` do `ensure_schema` espera.

    Mesma janela do fechamento terminando em FALHA antes do versionamento, com
    o `ensure_schema` do circuito (DDL + `commit`, que os leitores concorrentes
    rodam) chamado de forma concorrente na mesma conexao. O `commit` dele tem
    de esperar a guarda ate o rollback do fechamento — sem a protecao, ele
    confirmaria a atualizacao antes do rollback e o rollback ja nao teria o que
    desfazer: `status` novo sem a versao nova e com a decisao ainda na versao
    antiga ficaria gravado.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "ROLLBACK_COMMIT_ALHEIO"
    )

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()

    def failing_change(db_, **kwargs):
        # Janela EXATA: registro atualizado, versionamento e commit ainda nao,
        # terminando em FALHA — o rollback do fechamento vem em seguida.
        window.set()
        assert release.wait(timeout=10)
        raise sqlite3.OperationalError("falha_no_meio_do_fechamento")

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", failing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    ensured = threading.Event()

    def _ensure():
        interiority_store.ensure_schema(db)
        ensured.set()

    schema_racer = threading.Thread(target=_ensure)
    schema_racer.start()
    schema_racer.join(timeout=0.5)
    assert not ensured.is_set(), (
        "o `commit` do `ensure_schema` caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    schema_racer.join(timeout=15)
    assert not closer.is_alive() and not schema_racer.is_alive()

    assert isinstance(outcome.get("error"), sqlite3.OperationalError)
    assert ensured.is_set()  # o `commit` so rodou depois do rollback
    # Rollback real mesmo com o `commit` concorrente na janela: nada da
    # atualizacao fica commitado e a decisao continua cobrindo o material
    # que ela de fato revisou.
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _elaboration_material_version(db, elaboration_id) == 0
    assert _impact_states(db)[("elaboration", elaboration_id)] == STATE_RETAINED


# ---------------------------------------------------------------------------
# `ensure_schema` dos vinculos da questao: o `commit` nunca cai no meio do
# fechamento da elaboracao
# ---------------------------------------------------------------------------


def _linked_question(db, rel, conv, tag):
    """Questao candidata com UMA unidade vinculada (R1c).

    Da trabalho real ao chamador do schema dos vinculos
    (`refresh_question_links_for_unit` / `rebuild_question_unit_links`).
    Devolve `(gap_id, unit_id)`.
    """
    unit = db.consolidate_knowledge_unit(
        content=f"unidade vinculada de ALICE em {tag}",
        unit_kind="distinction",
        epistemic_status="source_claim",
        source_kind="conversation",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    registered = knowledge_questions.register_candidate_question(
        db,
        user_id="alice",
        topic="memoria",
        the_gap=f"como a unidade de {tag} sustenta a resposta?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="orienta o suporte da questao na resposta",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        linked_unit_ids=[int(unit["unit_id"])],
    )
    assert registered is not None
    return int(registered["gap_id"]), int(unit["unit_id"])


def test_links_ensure_schema_commit_waits_for_a_close_in_the_same_connection(
    tmp_path, monkeypatch
):
    """`commit` do schema dos vinculos espera o fechamento inteiro.

    O `ensure_schema` de `core/db/knowledge_question_links` commitava FORA da
    guarda compartilhada (`rebuild_question_unit_links` e
    `refresh_question_links_for_unit` chamam antes da guarda deles): com um
    `finalize_elaboration` em transacao na MESMA conexao, esse `commit`
    confirmava o fechamento pela metade — `status` novo visivel antes do
    versionamento do impacto. Aqui o chamador dos vinculos entra na janela
    exata (registro do fechamento atualizado, versionamento e commit ainda
    nao) e nada do fechamento fica commitado antes da hora: o fechamento
    termina INTEIRO e gravacao e versionamento viram visiveis juntos.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "VINCULOS_NO_MEIO_DO_FECHAMENTO"
    )
    gap_id, unit_id = _linked_question(
        db, rel, conv, "VINCULOS_NO_MEIO_DO_FECHAMENTO"
    )

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()
    real_change = interiority_elaborations.material_change_write

    def pausing_change(db_, **kwargs):
        # Janela EXATA: registro atualizado, versionamento e commit ainda nao.
        window.set()
        assert release.wait(timeout=10)
        return real_change(db_, **kwargs)

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", pausing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["close_error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    refreshed = threading.Event()

    def _refresh():
        knowledge_question_links.refresh_question_links_for_unit(db, unit_id)
        refreshed.set()

    racer = threading.Thread(target=_refresh)
    racer.start()
    racer.join(timeout=0.5)
    # O `commit` do schema dos vinculos ESPERA o fechamento inteiro: nada da
    # atualizacao do fechamento aparece commitado e o chamador nao termina no
    # meio da transacao dele.
    assert not refreshed.is_set(), (
        "o `commit` do schema dos vinculos caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    racer.join(timeout=15)
    assert not closer.is_alive() and not racer.is_alive()
    assert "close_error" not in outcome and outcome["closed"]["status"] == "completed"
    assert refreshed.is_set()
    # Fechamento inteiro junto: gravacao e versionamento visiveis juntos.
    assert _finalize_window_state(probe, elaboration_id) == (
        "completed",
        STATE_PENDING,
        1,
    )
    assert _elaboration_material_version(db, elaboration_id) == 1


def test_links_ensure_schema_commit_waits_for_a_close_failure_rollback(
    tmp_path, monkeypatch
):
    """Falha no fechamento: o `commit` dos vinculos espera e o rollback desfaz.

    Mesma janela do fechamento terminando em FALHA antes do versionamento,
    com o chamador do schema dos vinculos (`rebuild_question_unit_links`)
    concorrente na MESMA conexao. O `commit` dele tem de esperar o rollback
    do fechamento: sem a guarda no `ensure_schema`, ele confirmaria a
    atualizacao no meio e o rollback ja nao teria o que desfazer — `status`
    novo ficaria gravado sem a versao nova do impacto. Com a guarda, o
    rollback desfaz a alteracao inteira e a decisao continua cobrindo o
    material que ela de fato revisou.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "ROLLBACK_DOS_VINCULOS"
    )
    gap_id, unit_id = _linked_question(db, rel, conv, "ROLLBACK_DOS_VINCULOS")

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()

    def failing_change(db_, **kwargs):
        # Janela EXATA: registro atualizado, versionamento e commit ainda nao,
        # terminando em FALHA — o rollback do fechamento vem em seguida.
        window.set()
        assert release.wait(timeout=10)
        raise sqlite3.OperationalError("falha_no_meio_do_fechamento")

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", failing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    rebuilt = threading.Event()

    def _rebuild():
        knowledge_question_links.rebuild_question_unit_links(db, gap_id)
        rebuilt.set()

    racer = threading.Thread(target=_rebuild)
    racer.start()
    racer.join(timeout=0.5)
    assert not rebuilt.is_set(), (
        "o `commit` do schema dos vinculos caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    racer.join(timeout=15)
    assert not closer.is_alive() and not racer.is_alive()

    assert isinstance(outcome.get("error"), sqlite3.OperationalError)
    assert rebuilt.is_set()  # o `commit` so rodou depois do rollback
    # Rollback real mesmo com a chamada concorrente na janela: nada da
    # atualizacao fica commitado e a decisao continua cobrindo o material
    # que ela de fato revisou.
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _elaboration_material_version(db, elaboration_id) == 0
    assert _impact_states(db)[("elaboration", elaboration_id)] == STATE_RETAINED


# ---------------------------------------------------------------------------
# `rebuild_question_unit_links`: confirma ou desfaz APENAS a transacao que
# ele proprio iniciou — a transacao do chamador e do chamador
# ---------------------------------------------------------------------------


_STAMP_2033 = "2033-01-01T00:00:00+00:00"


def _links_rows(db, gap_id):
    """Linhas da projecao de uma questao, em ordem estavel de unidade."""
    return [
        dict(row)
        for row in db.conn.execute(
            "SELECT * FROM knowledge_question_unit_links WHERE gap_id = ?"
            " ORDER BY unit_id",
            (int(gap_id),),
        ).fetchall()
    ]


def _marker_insert(db, rel, tag):
    """Insercao ANTERIOR do chamador, sem commit: a transacao e dele."""
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id,"
        " agent_instance)"
        " VALUES ('alice', 'alice', ?, 'marcador', ?, ?)",
        (f"marcador {tag}", rel, _INSTANCE_A),
    )


def _marker_count(db, rel, tag):
    return int(
        db.conn.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_input = ?"
            " AND relation_id = ?",
            (f"marcador {tag}", rel),
        ).fetchone()[0]
    )


def _two_unit_question(db, rel, conv, tag):
    """Questao candidata com DUAS unidades vinculadas (R1c).

    Da trabalho real ao rebuild com mais de uma escrita no laco: a falha
    injetada no meio (segunda unidade) alcanca a primeira ja gravada.
    Devolve `(gap_id, unit_id_1, unit_id_2)`.
    """
    first = db.consolidate_knowledge_unit(
        content=f"primeira unidade de ALICE em {tag}",
        unit_kind="distinction",
        epistemic_status="source_claim",
        source_kind="conversation",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    second = db.consolidate_knowledge_unit(
        content=f"segunda unidade de ALICE em {tag}",
        unit_kind="distinction",
        epistemic_status="source_claim",
        source_kind="conversation",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    registered = knowledge_questions.register_candidate_question(
        db,
        user_id="alice",
        topic="memoria",
        the_gap=f"como as unidades de {tag} sustentam a resposta?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="orienta o suporte da questao na resposta",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        linked_unit_ids=[int(first["unit_id"]), int(second["unit_id"])],
    )
    assert registered is not None
    return (
        int(registered["gap_id"]),
        int(first["unit_id"]),
        int(second["unit_id"]),
    )


def _fail_on_second_unit(monkeypatch):
    """Falha no MEIO do rebuild: primeira unidade ja gravada, segunda nao."""
    calls: list = []
    real_unit_row = knowledge_question_links._unit_row

    def failing_unit_row(db_, unit_id):
        calls.append(int(unit_id))
        if len(calls) >= 2:
            raise sqlite3.OperationalError("falha_no_meio_do_rebuild")
        return real_unit_row(db_, unit_id)

    monkeypatch.setattr(knowledge_question_links, "_unit_row", failing_unit_row)


def test_rebuild_links_respects_caller_commit_in_the_same_connection(tmp_path):
    """Chamador que transaciona commita: projecao e gravacao juntas.

    O rebuild entra na transacao do chamador (a insercao anterior ja esta
    la) e NADA confirma por conta propria: o `commit()` incondicional que
    havia fechava a transacao do chamador no MEIO dela. Com a posse certa,
    a transacao continua aberta depois do rebuild e o `commit` do chamador
    leva projecao e insercao juntas.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, unit_id = _linked_question(db, rel, conv, "COMMIT_DO_CHAMADOR")
    before = _links_rows(db, gap_id)

    _marker_insert(db, rel, "COMMIT_DO_CHAMADOR")
    result = knowledge_question_links.rebuild_question_unit_links(
        db, gap_id, now=_STAMP_2033
    )
    # O rebuild nao terminou a transacao de quem transaciona.
    assert db.conn.in_transaction, (
        "o rebuild confirmou a transacao do chamador pela metade"
    )
    db.conn.commit()

    assert result["links"] == 1
    assert _marker_count(db, rel, "COMMIT_DO_CHAMADOR") == 1
    rows = _links_rows(db, gap_id)
    assert rows and all(row["refreshed_at"] == _STAMP_2033 for row in rows)
    assert [row["id"] for row in rows] == [row["id"] for row in before]


def test_rebuild_links_respects_caller_rollback_in_the_same_connection(tmp_path):
    """Rollback do chamador desfaz TUDO — tambem a projecao regravada.

    Reproducao da revisao: insercao anterior do chamador + rebuild na MESMA
    transacao + `rollback`. O `commit()` incondicional do rebuild confirmava
    a insercao pela metade e o `rollback` ja nao tinha o que desfazer — a
    insercao ficava gravada. Com a posse certa, o `rollback` desfaz a
    insercao E a projecao: o estado volta ao snapshot anterior.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, unit_id = _linked_question(db, rel, conv, "ROLLBACK_DO_CHAMADOR")
    before = _links_rows(db, gap_id)

    _marker_insert(db, rel, "ROLLBACK_DO_CHAMADOR")
    knowledge_question_links.rebuild_question_unit_links(
        db, gap_id, now=_STAMP_2033
    )
    assert db.conn.in_transaction, (
        "o rebuild confirmou a transacao do chamador pela metade"
    )
    db.conn.rollback()

    assert _marker_count(db, rel, "ROLLBACK_DO_CHAMADOR") == 0
    assert _links_rows(db, gap_id) == before
    assert not db.conn.in_transaction


def test_rebuild_links_nested_under_guard_respects_caller_commit(tmp_path):
    """Chamada aninhada sob a guarda: commit do chamador leva tudo junto.

    Mesmo desenho do registro da questao (`register_candidate_question`),
    que chama o rebuild DENTRO da secao guardada dele: a guarda e
    reentrante e nao protege a transacao preexistente do `commit` do
    rebuild. Aqui o chamador segura a guarda, transaciona, chama o rebuild
    e commita — projecao e insercao aparecem juntas.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, unit_id = _linked_question(db, rel, conv, "SOB_A_GUARDA_COMMIT")

    with knowledge_question_links._db_lock(db):
        _marker_insert(db, rel, "SOB_A_GUARDA_COMMIT")
        knowledge_question_links.rebuild_question_unit_links(
            db, gap_id, now=_STAMP_2033
        )
        assert db.conn.in_transaction, (
            "o rebuild confirmou a transacao do chamador pela metade"
        )
        db.conn.commit()

    assert _marker_count(db, rel, "SOB_A_GUARDA_COMMIT") == 1
    rows = _links_rows(db, gap_id)
    assert rows and all(row["refreshed_at"] == _STAMP_2033 for row in rows)
    assert not db.conn.in_transaction


def test_rebuild_links_nested_under_guard_respects_caller_rollback(tmp_path):
    """Chamada aninhada sob a guarda: rollback do chamador desfaz tudo.

    Mesmo desenho do teste anterior terminando em `rollback`: nada da
    insercao anterior nem da projecao pode sobrar commitado. Sem a posse
    certa da transacao, o `commit` do rebuild confirmava os dois e o
    rollback nao tinha o que desfazer — a insercao anterior ficava gravada.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, unit_id = _linked_question(db, rel, conv, "SOB_A_GUARDA_ROLLBACK")
    before = _links_rows(db, gap_id)

    with knowledge_question_links._db_lock(db):
        _marker_insert(db, rel, "SOB_A_GUARDA_ROLLBACK")
        knowledge_question_links.rebuild_question_unit_links(
            db, gap_id, now=_STAMP_2033
        )
        assert db.conn.in_transaction, (
            "o rebuild confirmou a transacao do chamador pela metade"
        )
        db.conn.rollback()

    assert _marker_count(db, rel, "SOB_A_GUARDA_ROLLBACK") == 0
    assert _links_rows(db, gap_id) == before
    assert not db.conn.in_transaction


def test_rebuild_links_rolls_back_only_the_transaction_it_started(
    tmp_path, monkeypatch
):
    """Falha no meio: a transacao PROPRIA do rebuild e desfeita inteira.

    Sem transacao do chamador, a transacao que a primeira escrita abriu e
    DESTA reconstrucao — e so ela e confirmada (ou desfeita) por ela. A
    falha injetada na segunda unidade alcanca a primeira ja gravada: o
    resultado desfeito nao pode ficar nem pendente na conexao.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, _first, _second = _two_unit_question(
        db, rel, conv, "FALHA_PROPRIA_DO_REBUILD"
    )
    before = _links_rows(db, gap_id)
    _fail_on_second_unit(monkeypatch)

    with pytest.raises(sqlite3.OperationalError):
        knowledge_question_links.rebuild_question_unit_links(
            db, gap_id, now=_STAMP_2033
        )

    assert _links_rows(db, gap_id) == before
    assert not db.conn.in_transaction, (
        "a transacao propria do rebuild ficou pendurada apos a falha"
    )


def test_rebuild_links_failure_never_rolls_back_the_caller_transaction(
    tmp_path, monkeypatch
):
    """Falha no meio com chamador que transaciona: a transacao dele fica.

    A reconstrucao confirma ou desfaz APENAS a transacao que ela iniciou —
    com a transacao do chamador ja aberta ela nao iniciou nenhuma e a falha
    nao pode desfazer a de quem transaciona: o marcador anterior continua
    la e o chamador decide o fim (aqui, rollback desfaz tudo).
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, _first, _second = _two_unit_question(
        db, rel, conv, "ROLLBACK_NAO_E_DO_REBUILD"
    )
    before = _links_rows(db, gap_id)
    _fail_on_second_unit(monkeypatch)

    _marker_insert(db, rel, "ROLLBACK_NAO_E_DO_REBUILD")
    with pytest.raises(sqlite3.OperationalError):
        knowledge_question_links.rebuild_question_unit_links(
            db, gap_id, now=_STAMP_2033
        )

    assert db.conn.in_transaction
    assert _marker_count(db, rel, "ROLLBACK_NAO_E_DO_REBUILD") == 1
    db.conn.rollback()
    assert _marker_count(db, rel, "ROLLBACK_NAO_E_DO_REBUILD") == 0
    assert _links_rows(db, gap_id) == before


# ---------------------------------------------------------------------------
# Registro da questao candidata: `commit`/`rollback` sob a guarda compartilhada
# ---------------------------------------------------------------------------


def test_register_question_commit_waits_for_a_close_in_the_same_connection(
    tmp_path, monkeypatch
):
    """`commit` da questao nao confirma o fechamento pela metade.

    Interrupcao exata: o registro passa por `add_knowledge_gap` (admissao e
    dedup ja commitados) e chega ao trecho da atualizacao enquanto o
    `finalize_elaboration` esta com a transacao dele aberta na MESMA conexao
    (registro do fechamento atualizado, versionamento e commit ainda nao).
    Sem a guarda no trecho, o `commit` da questao confirmava o fechamento
    antes do versionamento do impacto. Com a guarda, ele ESPERA o fechamento
    inteiro — gravacao e versionamento viram visiveis juntos — e so entao
    registra a questao.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "REGISTRO_JUNTO_AO_FECHAMENTO"
    )

    probe = _reader(tmp_path)
    reached = threading.Event()
    reg_release = threading.Event()
    window = threading.Event()
    release = threading.Event()
    real_add = db.add_knowledge_gap

    def pausing_add(*args, **kwargs):
        gap_id = real_add(*args, **kwargs)
        # Janela EXATA: admissao e dedup commitados, atualizacao da questao
        # ainda nao — o registro chega ao trecho com o fechamento em curso.
        reached.set()
        assert reg_release.wait(timeout=10)
        return gap_id

    monkeypatch.setattr(db, "add_knowledge_gap", pausing_add)
    real_change = interiority_elaborations.material_change_write

    def pausing_change(db_, **kwargs):
        # Janela EXATA: registro do fechamento atualizado, versionamento e
        # commit ainda nao.
        window.set()
        assert release.wait(timeout=10)
        return real_change(db_, **kwargs)

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", pausing_change
    )

    outcome: dict = {}

    def _register_question():
        try:
            outcome["registered"] = knowledge_questions.register_candidate_question(
                db,
                user_id="alice",
                topic="memoria",
                the_gap="O que a fonte sustenta sobre a conclusao apresentada?",
                question_kind="sense_question",
                source_kind="conversation",
                relevance_justification="orienta a fronteira entre fonte e inferencia",
                source_refs=[f"conversation#{conv}"],
                relation_id=rel,
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["register_error"] = exc

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["close_error"] = exc

    registrar = threading.Thread(target=_register_question)
    registrar.start()
    assert reached.wait(timeout=10)

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    # Registro no trecho com a transacao do fechamento aberta: o `commit` da
    # questao tem de esperar o fechamento inteiro.
    reg_release.set()
    registrar.join(timeout=0.5)
    assert registrar.is_alive() and "registered" not in outcome, (
        "o `commit` da questao caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    registrar.join(timeout=15)
    assert not closer.is_alive() and not registrar.is_alive()
    assert "close_error" not in outcome and outcome["closed"]["status"] == "completed"
    assert "register_error" not in outcome and outcome["registered"]["reused"] is False
    # Gravacao e versionamento do fechamento viram visiveis juntos; a questao
    # so nasce depois, ja commitada.
    assert _finalize_window_state(probe, elaboration_id) == (
        "completed",
        STATE_PENDING,
        1,
    )
    assert _elaboration_material_version(db, elaboration_id) == 1
    row = probe.execute(
        "SELECT question_kind, question_state, question_version"
        " FROM knowledge_gaps WHERE id = ?",
        (outcome["registered"]["gap_id"],),
    ).fetchone()
    assert (
        row["question_kind"],
        row["question_state"],
        int(row["question_version"]),
    ) == ("sense_question", "active", 1)


def test_register_question_commit_waits_for_a_close_failure_rollback(
    tmp_path, monkeypatch
):
    """Falha no fechamento com rollback: o `commit` da questao espera.

    Mesma janela do fechamento terminando em FALHA antes do versionamento,
    com o registro da questao chegando ao trecho na MESMA conexao. Sem a
    guarda, o `commit` da questao confirmava a atualizacao antes do rollback
    e o rollback ja nao teria o que desfazer: `status` novo gravado sem a
    versao nova e com a decisao ainda na versao antiga. Com a guarda, o
    `commit` espera o rollback e so roda depois dele.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "ROLLBACK_REGISTRO_ALHEIO"
    )

    probe = _reader(tmp_path)
    reached = threading.Event()
    reg_release = threading.Event()
    window = threading.Event()
    release = threading.Event()
    real_add = db.add_knowledge_gap

    def pausing_add(*args, **kwargs):
        gap_id = real_add(*args, **kwargs)
        # Janela EXATA: admissao e dedup commitados, atualizacao da questao
        # ainda nao — o registro chega ao trecho com o fechamento em curso.
        reached.set()
        assert reg_release.wait(timeout=10)
        return gap_id

    monkeypatch.setattr(db, "add_knowledge_gap", pausing_add)

    def failing_change(db_, **kwargs):
        # Janela EXATA: registro do fechamento atualizado, versionamento e
        # commit ainda nao — terminando em FALHA, com rollback em seguida.
        window.set()
        assert release.wait(timeout=10)
        raise sqlite3.OperationalError("falha_no_meio_do_fechamento")

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", failing_change
    )

    outcome: dict = {}

    def _register_question():
        try:
            outcome["registered"] = knowledge_questions.register_candidate_question(
                db,
                user_id="alice",
                topic="memoria",
                the_gap="O que a fonte sustenta sobre o recorte revisado?",
                question_kind="sense_question",
                source_kind="conversation",
                relevance_justification="orienta a fronteira entre fonte e inferencia",
                source_refs=[f"conversation#{conv}"],
                relation_id=rel,
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["register_error"] = exc

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["close_error"] = exc

    registrar = threading.Thread(target=_register_question)
    registrar.start()
    assert reached.wait(timeout=10)

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    # Registro no trecho com a transacao do fechamento aberta e terminando em
    # falha: o `commit` da questao tem de esperar o rollback.
    reg_release.set()
    registrar.join(timeout=0.5)
    assert registrar.is_alive() and "registered" not in outcome, (
        "o `commit` da questao caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )

    release.set()
    closer.join(timeout=15)
    registrar.join(timeout=15)
    assert not closer.is_alive() and not registrar.is_alive()

    assert isinstance(outcome.get("close_error"), sqlite3.OperationalError)
    # Rollback real ANTES do `commit` da questao: nada da atualizacao fica
    # commitado e a decisao continua cobrindo o material que ela revisou.
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _elaboration_material_version(db, elaboration_id) == 0
    assert _impact_states(db)[("elaboration", elaboration_id)] == STATE_RETAINED
    # A questao so se registra depois do rollback, ja commitada.
    assert "register_error" not in outcome and outcome["registered"]["reused"] is False
    row = probe.execute(
        "SELECT question_kind, question_state, question_version"
        " FROM knowledge_gaps WHERE id = ?",
        (outcome["registered"]["gap_id"],),
    ).fetchone()
    assert (
        row["question_kind"],
        row["question_state"],
        int(row["question_version"]),
    ) == ("sense_question", "active", 1)


def _memory_db():
    """Banco so em memoria com `threading.Lock` simples (contrato dos fixtures).

    Sem arquivo, a guarda compartilhada e o proprio `_lock` do objeto
    (`core.db.db_lock.guard_for`) — aqui uma trava NAO reentrante.
    """
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:", check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    return db


def test_register_question_never_self_locks_on_a_memory_db():
    """Registro termina num banco so em memoria: o rebuild entra na guarda.

    O registro chama o rebuild da projecao de vinculos (`_refresh_question_links_
    quietly`) DENTRO da secao guardada dele. Com a trava local dos links
    (`core/db/knowledge_question_links._db_lock`) pegando `db._lock` direto, o
    rebuild se travava dentro da propria guarda em banco so em memoria —
    `threading.Lock` simples nao e reentrante — e o registro nunca terminava.
    Participando da guarda compartilhada (reentrante por thread), o rebuild
    roda na mesma secao e o registro conclui.
    """
    db = _memory_db()
    rel = _register(db, "alice", instance=_INSTANCE_A)
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id,"
        "  agent_instance) VALUES (?, ?, ?, ?, ?, ?)",
        ("alice", "alice", "pergunta", "resposta", rel, _INSTANCE_A),
    )
    db.conn.commit()
    conv_id = int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])

    outcome: dict = {}

    def _register_question():
        try:
            outcome["registered"] = knowledge_questions.register_candidate_question(
                db,
                user_id="alice",
                topic="memoria",
                the_gap="O que a fonte sustenta sobre a pergunta de sentido?",
                question_kind="sense_question",
                source_kind="conversation",
                relevance_justification="orienta a fronteira entre fonte e inferencia",
                source_refs=[f"conversation#{conv_id}"],
                relation_id=rel,
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    # daemon: um travamento nunca segura o processo de teste no fim.
    worker = threading.Thread(target=_register_question, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), (
        "o registro travou dentro da propria guarda (rebuild dos vinculos)"
    )
    assert "error" not in outcome and outcome["registered"]["reused"] is False


# ---------------------------------------------------------------------------
# Fila e indice de unidades (R1a-2/R1c-1): o dreno do agendador nunca cai no
# meio do fechamento da elaboracao
# ---------------------------------------------------------------------------


def _index_gap(db):
    """Unidade SEM projecao e SEM item na fila: o dreno tem trabalho real."""
    db.conn.execute("DELETE FROM knowledge_unit_index")
    db.conn.execute(
        "DELETE FROM processing_queue WHERE queue_kind = ?",
        (knowledge_unit_index.QUEUE_KNOWLEDGE_UNIT_INDEX,),
    )
    db.conn.commit()


def _index_state(probe):
    """(projecoes commitadas, itens `done` commitados) do dreno do indice."""
    projected = int(
        probe.execute("SELECT COUNT(*) FROM knowledge_unit_index").fetchone()[0]
    )
    done = int(
        probe.execute(
            "SELECT COUNT(*) FROM processing_queue WHERE queue_kind = ?"
            " AND status = 'done'",
            (knowledge_unit_index.QUEUE_KNOWLEDGE_UNIT_INDEX,),
        ).fetchone()[0]
    )
    return projected, done


def test_index_drain_waits_for_a_close_in_the_same_connection(tmp_path, monkeypatch):
    """O dreno do agendador ESPERA o fechamento inteiro (sucesso).

    O agendador de `main.py` drena a fila do indice em OUTRA thread sobre
    `bot_state.db` — a mesma conexao do `finalize_elaboration`. O `ensure_schema`
    da fila/indice e as escritas do dreno davam `commit` fora da guarda: com o
    fechamento em transacao na conexao, esse `commit` confirmava o fechamento
    pela metade — `status` novo visivel antes do versionamento do impacto. Aqui
    o dreno entra na janela exata (registro do fechamento atualizado,
    versionamento e commit ainda nao) e nada dele aparece commitado: o
    fechamento termina INTEIRO, gravacao e versionamento viram visiveis juntos
    e so depois o dreno grava a projecao e finaliza o item.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "DRENAGEM_NO_MEIO_DO_FECHAMENTO"
    )
    gap_id, unit_id = _linked_question(
        db, rel, conv, "DRENAGEM_NO_MEIO_DO_FECHAMENTO"
    )
    _index_gap(db)

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()
    real_change = interiority_elaborations.material_change_write

    def pausing_change(db_, **kwargs):
        # Janela EXATA: registro atualizado, versionamento e commit ainda nao.
        window.set()
        assert release.wait(timeout=10)
        return real_change(db_, **kwargs)

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", pausing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["close_error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    drained = threading.Event()

    def _drain():
        knowledge_unit_index.run_knowledge_unit_index_drain(db)
        drained.set()

    racer = threading.Thread(target=_drain)
    racer.start()
    racer.join(timeout=0.5)
    # O dreno ESPERA a guarda do fechamento: nada da atualizacao dele aparece
    # commitado e a projecao do dreno ainda nao nasce commitada.
    assert not drained.is_set(), (
        "o dreno caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _index_state(probe) == (0, 0)

    release.set()
    closer.join(timeout=15)
    racer.join(timeout=15)
    assert not closer.is_alive() and not racer.is_alive()
    assert "close_error" not in outcome and outcome["closed"]["status"] == "completed"
    assert drained.is_set()
    # Fechamento inteiro junto: gravacao e versionamento visiveis juntos.
    assert _finalize_window_state(probe, elaboration_id) == (
        "completed",
        STATE_PENDING,
        1,
    )
    assert _elaboration_material_version(db, elaboration_id) == 1
    # O dreno so gravou DEPOIS do fechamento inteiro: projecao e fila juntas.
    assert _index_state(probe) == (1, 1)
    assert _impact_states(db)[("elaboration", elaboration_id)] == STATE_PENDING


def test_index_drain_waits_for_a_close_failure_rollback(tmp_path, monkeypatch):
    """Falha no fechamento: o dreno espera e o rollback desfaz INTEIRO.

    Mesma janela do fechamento terminando em FALHA antes do versionamento,
    com o dreno da fila/indice do agendador concorrente na MESMA conexao. O
    `commit` do dreno tem de esperar o rollback do fechamento: sem a guarda,
    ele confirmaria a atualizacao no meio e o rollback ja nao teria o que
    desfazer — `status` novo ficaria gravado sem a versao nova do impacto.
    Com a guarda, o rollback desfaz a alteracao inteira, a decisao continua
    cobrindo o material que ela de fato revisou e o dreno so grava depois.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    circuit = InteriorityCircuit(db, _generator("ALICE"), agent_instance=_INSTANCE_A)
    elaboration_id = _stale_partial_decided(
        db, circuit, rel, conv, "ROLLBACK_DA_DRENAGEM"
    )
    gap_id, unit_id = _linked_question(db, rel, conv, "ROLLBACK_DA_DRENAGEM")
    _index_gap(db)

    probe = _reader(tmp_path)
    window = threading.Event()
    release = threading.Event()

    def failing_change(db_, **kwargs):
        # Janela EXATA: registro atualizado, versionamento e commit ainda nao,
        # terminando em FALHA — o rollback do fechamento vem em seguida.
        window.set()
        assert release.wait(timeout=10)
        raise sqlite3.OperationalError("falha_no_meio_do_fechamento")

    monkeypatch.setattr(
        interiority_elaborations, "material_change_write", failing_change
    )

    outcome: dict = {}

    def _close():
        try:
            outcome["closed"] = interiority_elaborations.finalize_elaboration(
                db, elaboration_id
            )
        except BaseException as exc:  # noqa: BLE001 — a corrida nao pode sumir
            outcome["error"] = exc

    closer = threading.Thread(target=_close)
    closer.start()
    assert window.wait(timeout=10)

    drained = threading.Event()

    def _drain():
        knowledge_unit_index.run_knowledge_unit_index_drain(db)
        drained.set()

    racer = threading.Thread(target=_drain)
    racer.start()
    racer.join(timeout=0.5)
    assert not drained.is_set(), (
        "o dreno caiu no meio da transacao do fechamento"
    )
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _index_state(probe) == (0, 0)

    release.set()
    closer.join(timeout=15)
    racer.join(timeout=15)
    assert not closer.is_alive() and not racer.is_alive()

    assert isinstance(outcome.get("error"), sqlite3.OperationalError)
    assert drained.is_set()  # o dreno so rodou depois do rollback
    # Rollback real mesmo com o dreno na janela: nada da atualizacao fica
    # commitado e a decisao continua cobrindo o material que ela revisou.
    assert _finalize_window_state(probe, elaboration_id) == (
        "partial",
        STATE_RETAINED,
        0,
    )
    assert _elaboration_material_version(db, elaboration_id) == 0
    assert _impact_states(db)[("elaboration", elaboration_id)] == STATE_RETAINED
    # O dreno, so depois do rollback, grava a projecao dele por inteiro.
    assert _index_state(probe) == (1, 1)


def test_queue_drain_never_confirms_a_foreign_open_transaction(tmp_path):
    """Com transacao aberta na conexao, o dreno nao confirma NADA.

    `ensure_schema` da fila/indice e as escritas do dreno davam `commit`
    incondicional: na mesma conexao, esse `commit` confirmava a transacao de
    quem transaciona — o fechamento da elaboracao pela metade e, aqui, a
    propria transacao do chamador sem ele querer. Com o criterio do ledger
    (`core/db/derived_corrections.ensure_schema`), a escrita do dreno entra na
    transacao de quem transaciona e so o DONO commita ou desfaz — o rollback
    do chamador desfaz junto, e o `commit` do chamador confirma junto.
    """
    db = _db(tmp_path)
    rel = _register(db, "alice", instance=_INSTANCE_A)
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="alice")
    gap_id, unit_id = _linked_question(db, rel, conv, "TRANSACAO_DO_CHAMADOR")
    _index_gap(db)
    # O schema ja existe em producao (init do banco): a criacao espera a
    # conexao livre e aqui o banco esta pronto antes da transacao do chamador.
    processing_queue.ensure_schema(db)
    knowledge_unit_index.ensure_schema(db)

    probe = _reader(tmp_path)
    marker = "transacao_aberta_do_chamador"

    def _foreign_open():
        db.conn.execute(
            "INSERT INTO conversations"
            " (user_id, user_name, user_input, ai_response, relation_id,"
            "  agent_instance) VALUES (?, ?, ?, ?, ?, ?)",
            ("alice", "alice", marker, "resposta", rel, _INSTANCE_A),
        )
        assert db.conn.in_transaction

    _foreign_open()
    knowledge_unit_index.run_knowledge_unit_index_drain(db)
    # Nada confirmado pelo dreno: a transacao do chamador continua aberta e
    # nem a linha do chamador nem as escritas do dreno estao commitadas.
    assert db.conn.in_transaction
    assert int(
        probe.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_input = ?", (marker,)
        ).fetchone()[0]
    ) == 0
    assert _index_state(probe) == (0, 0)

    db.conn.rollback()
    assert not db.conn.in_transaction
    # O rollback do chamador desfez as escritas do dreno junto com as dele.
    assert int(
        probe.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_input = ?", (marker,)
        ).fetchone()[0]
    ) == 0
    assert _index_state(probe) == (0, 0)

    # E o commit do chamador confirma tudo junto — nunca o `commit` do dreno.
    _foreign_open()
    knowledge_unit_index.run_knowledge_unit_index_drain(db)
    assert db.conn.in_transaction
    assert _index_state(probe) == (0, 0)
    db.conn.commit()
    assert int(
        probe.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_input = ?", (marker,)
        ).fetchone()[0]
    ) == 1
    assert _index_state(probe) == (1, 1)
