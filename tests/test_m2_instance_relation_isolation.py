"""M2 — isolamento de instancias e relacoes no circuito M1.

Corte M2 da Secao 5.1 do documento mestre (garantias C12 adaptadas ao
contrato M0): duas instancias, pelo menos duas relacoes e agentes
participantes sobre o mesmo banco — o caso mais duro de isolamento. Cobre
isolamento e vazamento negativo, opt-in (consentimento pendente), revogacao
e expurgo das derivacoes envolvidas.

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
from core.db.erase import erase_relation, verify_relation_erase  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

_INSTANCE_A = "jung_m2_a"
_INSTANCE_B = "jung_m2_b"

# Marcadores unicos por instancia/relacao: qualquer cruzamento aparece como
# texto literal no recorte e falha o teste.
MARK_A = "SEGREDO_DA_INSTANCIA_A_NAO_PODE_VAZAR"
MARK_B = "SEGREDO_DA_INSTANCIA_B_NAO_PODE_VAZAR"
MARK_CAROL = "SEGREDO_DA_RELACAO_DA_CAROL_NAO_PODE_VAZAR"
MARK_DAVE = "SEGREDO_DO_DAVE_SEM_OPT_IN"


def _db(tmp_path):
    """Um banco, duas instancias: tenancy so pelas colunas de escopo."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "m2.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    return db


def _register(db, participant, *, instance, consent="granted", status="active", relation_type="participant"):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        relation_type=relation_type,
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


def _write(circuit, *, user, rel, conv, key, marker, tag, instance):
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


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _count(db, table, **filters):
    clauses = " AND ".join(f"{col} = ?" for col in filters)
    where = f" WHERE {clauses}" if clauses else ""
    row = db.conn.execute(
        f"SELECT COUNT(*) FROM {table}{where}", tuple(filters.values())
    ).fetchone()
    return int(row[0])


def test_same_participant_two_instances_never_share_content(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    conv_b = _conversation(db, rel_b, instance=_INSTANCE_B, user="alice")
    circuit_a = InteriorityCircuit(db, _generator("INSTANCIA_A"), agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator("INSTANCIA_B"), agent_instance=_INSTANCE_B)

    exp_a, _elab_a = _write(circuit_a, user="alice", rel=rel_a, conv=conv_a, key="a",
                            marker=MARK_A, tag="A", instance=_INSTANCE_A)
    exp_b, _elab_b = _write(circuit_b, user="alice", rel=rel_b, conv=conv_b, key="b",
                            marker=MARK_B, tag="B", instance=_INSTANCE_B)
    question_a = circuit_a.propose_question(
        participant_user_id="alice", relation_id=rel_a, topic="isolation-a",
        the_gap=f"question {MARK_A}", question_kind="sense_question",
        source_kind="conversation", relevance_justification="A", source_refs=[f"conversation#{conv_a}"],
    )
    question_b = circuit_b.propose_question(
        participant_user_id="alice", relation_id=rel_b, topic="isolation-b",
        the_gap=f"question {MARK_B}", question_kind="sense_question",
        source_kind="conversation", relevance_justification="B", source_refs=[f"conversation#{conv_b}"],
    )

    ctx_a = circuit_a.retrieve_context(participant_user_id="alice", relation_id=rel_a)
    ctx_b = circuit_b.retrieve_context(participant_user_id="alice", relation_id=rel_b)

    dump_a, dump_b = _dump(ctx_a), _dump(ctx_b)
    assert MARK_A in dump_a and "INSTANCIA_A" in dump_a
    assert MARK_B not in dump_a and "INSTANCIA_B" not in dump_a
    assert MARK_B in dump_b and "INSTANCIA_B" in dump_b
    assert MARK_A not in dump_b and "INSTANCIA_A" not in dump_b
    # Todo item do recorte carrega o escopo real da propria instancia.
    for item in ctx_a["items"]:
        assert item["scope_label"]["origin_relation_id"] == rel_a
    for item in ctx_b["items"]:
        assert item["scope_label"]["origin_relation_id"] == rel_b

    # New M2 operations share the same two-tenant SQLite isolation boundary.
    query_a = circuit_a.query_questions(participant_user_id="alice", relation_id=rel_a)
    export_a = circuit_a.export_circuit(participant_user_id="alice", relation_id=rel_a)
    export_b = circuit_b.export_circuit(participant_user_id="alice", relation_id=rel_b)
    assert [row["id"] for row in query_a["items"]] == [question_a["gap_id"]]
    assert all(item["scope_label"]["origin_relation_id"] == rel_a for item in export_a["items"])
    assert all(item["scope_label"]["origin_relation_id"] == rel_b for item in export_b["items"])
    assert MARK_B not in _dump(export_a) and MARK_A not in _dump(export_b)
    assert question_b["gap_id"] not in [item["item_id"] for item in export_a["items"]]

    # A server-bound circuit refuses forged relation and instance claims.
    forged_relation = circuit_a.export_circuit(participant_user_id="alice", relation_id=rel_b)
    forged_instance = circuit_a.query_questions(
        participant_user_id="alice", relation_id=rel_a, agent_instance=_INSTANCE_B,
    )
    assert forged_relation["scope"] is None and forged_relation["items"] == []
    assert forged_instance["scope"] is None and forged_instance["items"] == []

    # Include an agent participant alongside the human participant.
    rel_agent = _register(db, "agent_alpha", instance=_INSTANCE_A, relation_type="agent")
    conv_agent = _conversation(db, rel_agent, instance=_INSTANCE_A, user="agent_alpha")
    agent_question = circuit_a.propose_question(
        participant_user_id="agent_alpha", relation_id=rel_agent, topic="agent-boundary",
        the_gap="agent participant scoped question", question_kind="sense_question",
        source_kind="conversation", relevance_justification="agent fixture",
        source_refs=[f"conversation#{conv_agent}"],
    )
    agent_export = circuit_a.export_circuit(participant_user_id="agent_alpha", relation_id=rel_agent)
    assert any(item["item_id"] == agent_question["gap_id"] for item in agent_export["items"])
    assert all(item["scope_label"]["origin_relation_id"] == rel_agent for item in agent_export["items"])

    circuit_b.apply_correction(
        participant_user_id="alice", relation_id=rel_b, idempotency_key="pending-q-b",
        action="correction", target_kind="question", target_id=question_b["gap_id"],
        reason="recheck question", source_refs=[f"conversation#{conv_b}"],
    )
    circuit_b.apply_correction(
        participant_user_id="alice", relation_id=rel_b, idempotency_key="retract-exp-b",
        action="retraction", target_kind="experience", target_id=exp_b["experience_id"],
        reason="retract source", source_refs=[f"conversation#{conv_b}"],
    )
    blocked_query_b = circuit_b.query_questions(
        participant_user_id="alice", relation_id=rel_b,
    )
    blocked_export_b = circuit_b.export_circuit(
        participant_user_id="alice", relation_id=rel_b,
    )
    assert question_b["gap_id"] not in [row["id"] for row in blocked_query_b["items"]]
    assert blocked_query_b["correction_withheld"]["pending"] == 1
    assert blocked_export_b["correction_withheld"]["pending"] == 1
    assert blocked_export_b["correction_withheld"]["retracted"] >= 1
    assert MARK_A not in _dump(blocked_export_b)
    assert exp_a["experience_id"] not in [item["item_id"] for item in blocked_export_b["items"]]


def test_negative_leakage_between_relations_of_same_instance(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice", instance=_INSTANCE_A)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    conv_alice = _conversation(db, rel_alice, instance=_INSTANCE_A, user="alice")
    conv_carol = _conversation(db, rel_carol, instance=_INSTANCE_A, user="carol")
    circuit = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)

    _write(circuit, user="alice", rel=rel_alice, conv=conv_alice, key="alice",
           marker=MARK_A, tag="A", instance=_INSTANCE_A)
    _write(circuit, user="carol", rel=rel_carol, conv=conv_carol, key="carol",
           marker=MARK_CAROL, tag="A", instance=_INSTANCE_A)

    ctx_alice = circuit.retrieve_context(participant_user_id="alice", relation_id=rel_alice)
    ctx_carol = circuit.retrieve_context(participant_user_id="carol", relation_id=rel_carol)

    dump_alice, dump_carol = _dump(ctx_alice), _dump(ctx_carol)
    assert MARK_CAROL not in dump_alice
    assert MARK_A not in dump_carol
    assert MARK_A in dump_alice and MARK_CAROL in dump_carol
    for item in ctx_alice["items"]:
        assert item["scope_label"]["origin_relation_id"] == rel_alice
    for item in ctx_carol["items"]:
        assert item["scope_label"]["origin_relation_id"] == rel_carol


def test_out_of_personal_scope_counts_stay_inside_the_instance(tmp_path):
    """O agregado de escopo nunca cruza instancias (mesmo participante)."""
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    conv_b = _conversation(db, rel_b, instance=_INSTANCE_B, user="alice")
    circuit_a = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator("B"), agent_instance=_INSTANCE_B)

    for num in range(2):
        circuit_a.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_A} experiencia {num}",
            source_refs=[f"conversation#{conv_a}"],
            idempotency_key=f"exp-a-{num}",
            relation_id=rel_a,
        )
    for num in range(3):
        circuit_b.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_B} experiencia {num}",
            source_refs=[f"conversation#{conv_b}"],
            idempotency_key=f"exp-b-{num}",
            relation_id=rel_b,
        )

    # As linhas da outra instancia EXISTEM no mesmo banco...
    assert _count(db, "interiority_experiences", agent_instance=_INSTANCE_B) == 3
    assert _count(db, "interiority_experiences", agent_instance=_INSTANCE_A) == 2

    # ...mas nunca entram na contagem de escopo pessoal da instancia atual.
    ctx_a = circuit_a.retrieve_context(participant_user_id="alice", relation_id=rel_a)
    ctx_b = circuit_b.retrieve_context(participant_user_id="alice", relation_id=rel_b)
    assert ctx_a["out_of_personal_scope"]["interiority_experiences"] == 0
    assert ctx_b["out_of_personal_scope"]["interiority_experiences"] == 0
    assert MARK_B not in _dump(ctx_a) and MARK_A not in _dump(ctx_b)


def test_opt_in_required_pending_consent_neither_produces_nor_reads(tmp_path):
    db = _db(tmp_path)
    rel = _register(db, "dave", instance=_INSTANCE_A, consent="pending")
    conv = _conversation(db, rel, instance=_INSTANCE_A, user="dave")
    circuit = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)

    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit.intake_experience(
            participant_user_id="dave",
            content=f"{MARK_DAVE} experiencia sem opt-in",
            source_refs=[f"conversation#{conv}"],
            idempotency_key="exp-dave",
            relation_id=rel,
        )
    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit.propose_question(
            participant_user_id="dave",
            topic="memoria",
            the_gap="questao sem opt-in",
            question_kind="sense_question",
            source_kind="conversation",
            relevance_justification="teste de opt-in",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
        )
    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit.elaborate(
            participant_user_id="dave",
            idempotency_key="elab-dave",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
            subject="assunto sem opt-in",
        )

    assert _count(db, "interiority_experiences") == 0
    assert _count(db, "interiority_elaborations") == 0
    ctx = circuit.retrieve_context(participant_user_id="dave", relation_id=rel)
    assert ctx["items"] == []
    assert ctx["reason"] == "relation_scope_required_for_production"
    assert MARK_DAVE not in _dump(ctx)
    assert circuit.query_questions(participant_user_id="dave", relation_id=rel)["scope"] is None
    assert circuit.export_circuit(participant_user_id="dave", relation_id=rel)["scope"] is None


def test_revocation_blocks_reads_and_writes_but_not_the_other_instance(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    conv_b = _conversation(db, rel_b, instance=_INSTANCE_B, user="alice")
    circuit_a = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator("B"), agent_instance=_INSTANCE_B)

    _write(circuit_a, user="alice", rel=rel_a, conv=conv_a, key="a",
           marker=MARK_A, tag="A", instance=_INSTANCE_A)

    # Revogacao do consentimento na instancia A (upsert preserva o relation_id).
    revoked = _register(db, "alice", instance=_INSTANCE_A,
                        consent="revoked", status="revoked")
    assert revoked == rel_a

    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit_a.intake_experience(
            participant_user_id="alice",
            content=f"{MARK_A} depois da revogacao",
            source_refs=[f"conversation#{conv_a}"],
            idempotency_key="exp-a-pos",
            relation_id=rel_a,
        )
    with pytest.raises(ValueError, match="relation_not_eligible"):
        circuit_a.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-a-pos",
            source_refs=[f"conversation#{conv_a}"],
            relation_id=rel_a,
            subject="assunto pos-revogacao",
        )
    # Leitura fail-closed: nada do material revogado aparece nem e afirmado.
    ctx_a = circuit_a.retrieve_context(participant_user_id="alice", relation_id=rel_a)
    assert ctx_a["items"] == []
    assert ctx_a["reason"] == "relation_scope_required_for_production"
    assert MARK_A not in _dump(ctx_a)
    assert circuit_a.query_questions(participant_user_id="alice", relation_id=rel_a)["scope"] is None
    assert circuit_a.export_circuit(participant_user_id="alice", relation_id=rel_a)["scope"] is None
    assert _count(db, "interiority_experiences", idempotency_key="exp-a-pos") == 0

    # A vizinha da outra instancia continua operante.
    exp_b = circuit_b.intake_experience(
        participant_user_id="alice",
        content=f"{MARK_B} depois da revogacao da vizinha",
        source_refs=[f"conversation#{conv_b}"],
        idempotency_key="exp-b-pos",
        relation_id=rel_b,
    )
    assert exp_b["lifecycle_state"] == "admitted"
    ctx_b = circuit_b.retrieve_context(participant_user_id="alice", relation_id=rel_b)
    assert MARK_B in _dump(ctx_b) and MARK_A not in _dump(ctx_b)


def test_erasure_of_derivations_keeps_other_instance_and_relation(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    conv_carol = _conversation(db, rel_carol, instance=_INSTANCE_A, user="carol")
    conv_b = _conversation(db, rel_b, instance=_INSTANCE_B, user="alice")
    circuit_a = InteriorityCircuit(db, _generator("A"), agent_instance=_INSTANCE_A)
    circuit_b = InteriorityCircuit(db, _generator("B"), agent_instance=_INSTANCE_B)

    _write(circuit_a, user="alice", rel=rel_a, conv=conv_a, key="a",
           marker=MARK_A, tag="A", instance=_INSTANCE_A)
    _write(circuit_a, user="carol", rel=rel_carol, conv=conv_carol, key="carol",
           marker=MARK_CAROL, tag="A", instance=_INSTANCE_A)
    _write(circuit_b, user="alice", rel=rel_b, conv=conv_b, key="b",
           marker=MARK_B, tag="B", instance=_INSTANCE_B)

    counts = erase_relation(db.conn, rel_a)
    assert counts.get("interiority_experiences", 0) >= 1
    assert counts.get("interiority_elaborations", 0) >= 1
    assert counts.get("interiority_voices", 0) >= 1
    assert counts.get("interiority_experience_events", 0) >= 1
    assert verify_relation_erase(db.conn, rel_a) == {}

    rows_a = _dump(
        [dict(row) for row in db.conn.execute(
            "SELECT * FROM interiority_experiences WHERE origin_relation_id = ?",
            (rel_a,)).fetchall()]
    )
    assert MARK_A not in rows_a
    rows_rest = _dump(
        [dict(row) for row in db.conn.execute(
            "SELECT * FROM interiority_experiences WHERE origin_relation_id != ?",
            (rel_a,)).fetchall()]
    )
    assert MARK_CAROL in rows_rest and MARK_B in rows_rest

    ctx_b = circuit_b.retrieve_context(participant_user_id="alice", relation_id=rel_b)
    assert MARK_B in _dump(ctx_b) and MARK_A not in _dump(ctx_b)
