"""M2 — retratacao e correcao de material derivado do circuito M1 (item 3).

Cobre o corte `docs/M2_CORRECAO_DERIVACOES.md`: pedido com proveniencia e
trilha de revisao proprias, propagacao rastreavel ate a fonte e suas
derivacoes, recuperacao bloqueada com reconciliacao pendente, isolamento
entre instancias e Relations, preservacao dos demais escopos, repeticao
idempotente, falhas observaveis e expurgo por Relation do ledger.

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
from core.db.derived_corrections import (  # noqa: E402
    ACTION_CORRECTION,
    ACTION_RETRACTION,
    STATE_RETRACTED,
    STATE_RETAINED,
)
from core.db.erase import (  # noqa: E402
    _ERASE_FIELDS,
    erase_relation,
    preserved_field,
    verify_relation_erase,
)
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

_INSTANCE_A = "jung_m2d_a"
_INSTANCE_B = "jung_m2d_b"

# Marcadores unicos por escopo: qualquer cruzamento aparece como texto
# literal no recorte e falha o teste.
MARK_ALICE = "SEGREDO_DA_ALICE_CORRECAO_DERIVADA"
MARK_CAROL = "SEGREDO_DA_CAROL_NAO_PODE_VAZAR"
MARK_BOB = "SEGREDO_DA_INSTANCIA_B_NAO_PODE_VAZAR"
MARK_GAP = "PERGUNTA_PRIVADA_DA_ALICE_EM_CORRECAO"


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
            "reason": reason,
        }
        for item in impacts
    ]


def _dump(value):
    return json.dumps(value, ensure_ascii=False)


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
                {
                    "record_kind": "elaboration",
                    "record_id": elab["elaboration_id"],
                    "decision": STATE_RETAINED,
                }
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
                 "record_id": source["record_id"], "decision": STATE_RETRACTED}
            ],
            relation_id=rel,
        )

    # Conclusao: derivacoes retiradas; pedido reconciliado e leitura coerente.
    rest = [
        {
            "record_kind": item["record_kind"],
            "record_id": item["record_id"],
            "decision": STATE_RETRACTED,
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
