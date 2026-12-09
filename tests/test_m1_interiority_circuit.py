"""M1 — circuito minimo local de interioridade: fluxo completo e idempotencia.

Contrato do corte M1 (mestre, Secao 5.1): experiencia de teste autorizada ->
questao viva -> canto/contracanto/coro -> persistencia -> consulta contextual
e revisao. Reuso de R1 (`core/db/knowledge_questions`) e das ancoras de
proveniencia; geracao por modelo apenas por fluxo explicito (gerador injetado).

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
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
from core.db import interiority_elaborations as elabs  # noqa: E402
from core.db import interiority_store as store  # noqa: E402
from engines.interiority_circuit import (  # noqa: E402
    CONTRACT_VERSION,
    InteriorityCircuit,
)

_INSTANCE = "jung_m1"


def _db(tmp_path, name="circuit.db"):
    """Banco real: schema completo, mixins reais (Relations, gaps, unidades)."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / name), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE
    db._init_sqlite_schema()
    return db


def _register(db, participant="alice", *, instance=_INSTANCE, consent="granted"):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status="active",
        consent_status=consent,
    )


def _conversation(db, rel, *, num=1, instance=_INSTANCE, user="alice", bind=True):
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user, user, f"pergunta {num}", f"resposta {num}",
         rel if bind else None, instance),
    )
    db.conn.commit()
    return int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _generator_factory(mapping=None, fail_on=(), empty_on=()):
    """Gerador deterministico de vozes para os testes (sem LLM).

    ``fail_on``/``empty_on`` sao atributos mutaveis: a retentativa pode
    "consertar" o gerador entre chamadas.
    """
    calls = []

    def generator(voice, payload):
        calls.append(voice)
        if voice in generator.fail_on:
            raise RuntimeError("geracao_indisponivel")
        if voice in generator.empty_on:
            return None
        if mapping and voice in mapping:
            return mapping[voice]
        return {
            "canto": "tese sustentada pela experiencia autorizada do circuito",
            "contracanto": "objecao: a fonte sustenta menos do que a tese afirma",
            "coro": "sintese prudente: hipotese provisoria com incerteza preservada",
        }[voice]

    generator.calls = calls
    generator.fail_on = set(fail_on)
    generator.empty_on = set(empty_on)
    return generator


def _question(circuit, rel, *, num=1, user="alice"):
    return circuit.propose_question(
        participant_user_id=user,
        topic="memoria",
        the_gap="Como separar fonte de inferencia na resposta sustentada?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="orienta a fronteira entre fonte e inferencia",
        source_refs=[f"conversation#{num}"],
        relation_id=rel,
    )


def _experience(circuit, rel, *, num=1, key="exp-1", **overrides):
    kwargs = dict(
        participant_user_id="alice",
        content="Experiencia de teste autorizada para o circuito M1.",
        source_refs=[f"conversation#{num}"],
        idempotency_key=key,
        relation_id=rel,
    )
    kwargs.update(overrides)
    return circuit.intake_experience(**kwargs)


# ---------------------------------------------------------------------------
# Fluxo completo: experiencia -> questao viva -> vozes -> contexto -> revisao
# ---------------------------------------------------------------------------


def test_full_circuit_flow(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db, voice_generator=_generator_factory())

    exp = _experience(circuit, rel, num=conv)
    assert exp["contract_version"] == CONTRACT_VERSION
    assert exp["lifecycle_state"] == store.EXPERIENCE_ADMITTED
    assert exp["reused"] is False
    assert exp["version"] == 1
    events = [(e["from_state"], e["to_state"]) for e in exp["lifecycle_events"]]
    assert events == [
        (None, "received"),
        ("received", "anchored"),
        ("anchored", "admitted"),
    ]

    proposed = _question(circuit, rel, num=conv)
    assert proposed["accepted"] is True
    assert proposed["question_state"] == "active"  # questao viva

    elaboration = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        experience_id=exp["experience_id"],
        gap_id=proposed["gap_id"],
    )
    assert elaboration["status"] == "completed"
    assert elaboration["synthesis"]["present"] is True
    assert elaboration["warnings"] == []
    assert [v["voice"] for v in elaboration["voices"]] == [
        "canto", "contracanto", "coro",
    ]
    assert all(v["status"] == "recorded" for v in elaboration["voices"])
    # Proveniencia propria por voz, com duracao observavel.
    rows = elabs.voices_for(db, elaboration["elaboration_id"])
    assert all(row["provenance"]["origin_class"] == "relation_private" for row in rows)
    assert all(row["duration_ms"] is not None for row in rows)

    ctx = circuit.retrieve_context(participant_user_id="alice", relation_id=rel)
    kinds = [item["item_kind"] for item in ctx["items"]]
    assert {"question", "experience", "elaboration"} <= set(kinds)
    assert all(item["scope_label"]["origin_relation_id"] == rel for item in ctx["items"])
    assert all(item["justification"] for item in ctx["items"])
    assert "out_of_personal_scope" in ctx
    assert "NAO significa ausencia" in ctx["note"]

    revised = circuit.revise_question(
        gap_id=proposed["gap_id"],
        new_state="investigating",
        participant_user_id="alice",
        relation_id=rel,
    )
    assert revised["question_state"] == "investigating"
    assert revised["question_version"] == 2
    revisions = db.conn.execute(
        "SELECT * FROM knowledge_gap_revisions WHERE gap_id = ?",
        (proposed["gap_id"],),
    ).fetchall()
    assert len(revisions) == 2  # registro + revisao


def test_question_query_and_export_are_scoped_and_labeled(tmp_path):
    db = _db(tmp_path)
    alice_relation = _register(db, "alice")
    bob_relation = _register(db, "bob")
    alice_conv = _conversation(db, alice_relation, user="alice")
    bob_conv = _conversation(db, bob_relation, user="bob")
    alice = InteriorityCircuit(db, agent_instance=_INSTANCE)
    bob = InteriorityCircuit(db, agent_instance=_INSTANCE)
    _question(alice, alice_relation, num=alice_conv)
    _question(bob, bob_relation, num=bob_conv, user="bob")

    questions = alice.query_questions(
        participant_user_id="alice", query="fonte inferencia",
        relation_id=alice_relation,
    )
    assert questions["operation"] == "question.query"
    assert len(questions["items"]) == 1
    assert questions["items"][0]["origin_relation_id"] == alice_relation
    assert questions["correction_withheld"] == {"pending": 0, "retracted": 0}
    export = alice.export_circuit(
        participant_user_id="alice", relation_id=alice_relation,
    )
    assert export["operation"] == "export.export"
    assert all(item["scope"] == "relation" for item in export["items"])
    assert all(item["scope_label"]["origin_relation_id"] == alice_relation for item in export["items"])
    assert not any(item["scope_label"]["origin_relation_id"] == bob_relation for item in export["items"])


def test_question_query_excludes_pending_and_retracted_before_limit(tmp_path):
    db = _db(tmp_path)
    relation = _register(db)
    conv = _conversation(db, relation)
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE)
    gap_ids = []
    for index in range(3):
        result = circuit.propose_question(
            participant_user_id="alice", relation_id=relation,
            topic=f"limitword-{index}", the_gap=f"limitword question {index}",
            question_kind="sense_question", source_kind="conversation",
            relevance_justification="limitword scope test", source_refs=[f"conversation#{conv}"],
        )
        gap_ids.append(result["gap_id"])
    for index, action in enumerate(("correction", "retraction")):
        circuit.apply_correction(
            participant_user_id="alice", relation_id=relation,
            idempotency_key=f"question-block-{index}", action=action,
            target_kind="question", target_id=gap_ids[index], reason="review",
            source_refs=[f"conversation#{conv}"],
        )

    result = circuit.query_questions(
        participant_user_id="alice", relation_id=relation, query="limitword", limit=1,
    )
    assert [item["id"] for item in result["items"]] == [gap_ids[2]]
    assert result["correction_withheld"] == {"pending": 1, "retracted": 1}


def test_export_is_untruncated_and_retains_blocked_metadata(tmp_path):
    db = _db(tmp_path)
    relation = _register(db)
    conv = _conversation(db, relation)
    bob_relation = _register(db, "bob")
    bob_conv = _conversation(db, bob_relation, user="bob")
    long_text = "Long experience " * 35
    generator = _generator_factory({"canto": "C" * 450, "contracanto": "K" * 460})
    circuit = InteriorityCircuit(db, voice_generator=generator, agent_instance=_INSTANCE)
    experience = _experience(
        circuit, relation, num=conv, key="export-long", content=long_text,
    )
    refused = circuit.intake_experience(
        participant_user_id="alice", relation_id=relation,
        content="refused experience with another participant source",
        source_refs=[f"conversation#{bob_conv}"], idempotency_key="export-refused",
    )
    question_ids = []
    for index in range(3):
        proposed = circuit.propose_question(
            participant_user_id="alice", relation_id=relation, topic=f"all-states-{index}",
            the_gap=f"all states question {index}", question_kind="sense_question",
            source_kind="conversation", relevance_justification="export every state",
            source_refs=[f"conversation#{conv}"],
        )
        question_ids.append(proposed["gap_id"])
    for question_id, state in zip(question_ids, ("answered", "abandoned", "blocked")):
        db.conn.execute("UPDATE knowledge_gaps SET question_state=? WHERE id=?", (state, question_id))
    db.conn.commit()
    elaboration = circuit.elaborate(
        participant_user_id="alice", relation_id=relation, idempotency_key="export-elab",
        source_refs=[f"conversation#{conv}"], voice_generator=generator,
    )
    circuit.apply_correction(
        participant_user_id="alice", relation_id=relation,
        idempotency_key="export-correct", action="correction", target_kind="experience",
        target_id=experience["experience_id"], reason="recheck", source_refs=[f"conversation#{conv}"],
    )

    result = circuit.export_circuit(participant_user_id="alice", relation_id=relation)
    exported_exp = next(item for item in result["items"] if item["item_kind"] == "experience")
    exported_refused = next(
        item for item in result["items"]
        if item["item_kind"] == "experience" and item["item_id"] == refused["experience_id"]
    )
    exported_elab = next(item for item in result["items"] if item["item_kind"] == "elaboration")
    assert exported_exp["content"] is None and exported_exp["withheld"] is True
    assert exported_exp["item_id"] == experience["experience_id"]
    assert exported_refused["lifecycle_state"] == "refused"
    assert exported_elab["item_id"] == elaboration["elaboration_id"]
    assert len(exported_elab["voices"][0]["content"]) == 450
    assert len(exported_elab["voices"][1]["content"]) == 460
    assert result["correction_withheld"] == {"pending": 1, "retracted": 0}
    assert result["truncated"] is False
    assert {item["question_state"] for item in result["items"] if item["item_kind"] == "question"} == {
        "answered", "abandoned", "blocked",
    }


@pytest.mark.parametrize("status,consent", [("active", "pending"), ("revoked", "revoked")])
def test_query_and_export_fail_closed_for_ineligible_relation(tmp_path, status, consent):
    db = _db(tmp_path)
    relation = _register(db, consent=consent)
    if status != "active":
        db.conn.execute("UPDATE agent_relations SET status=? WHERE relation_id=?", (status, relation))
        db.conn.commit()
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE)
    query = circuit.query_questions(participant_user_id="alice", relation_id=relation)
    exported = circuit.export_circuit(participant_user_id="alice", relation_id=relation)
    for result in (query, exported):
        assert result["scope"] is None and result["items"] == []
        assert result["reason"] == "relation_scope_required_for_production"


def test_question_query_and_export_fail_closed_for_forged_scope(tmp_path):
    db = _db(tmp_path)
    alice_relation = _register(db, "alice")
    _conversation(db, alice_relation, user="alice")
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE)
    query = circuit.query_questions(
        participant_user_id="mallory", query="fonte", relation_id=alice_relation,
    )
    exported = circuit.export_circuit(
        participant_user_id="mallory", relation_id=alice_relation,
    )
    assert query["items"] == [] and query["scope"] is None
    assert exported["items"] == [] and exported["scope"] is None


def test_agent_participant_relation_can_query_and_export_its_own_records(tmp_path):
    db = _db(tmp_path)
    relation = db.register_agent_relation(
        agent_instance=_INSTANCE, participant_user_id="agent_alpha",
        relation_type="agent", status="active", consent_status="granted",
    )
    conv = _conversation(db, relation, user="agent_alpha")
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE)
    circuit.propose_question(
        participant_user_id="agent_alpha", relation_id=relation,
        topic="agency", the_gap="Como distinguir dados de comandos?",
        question_kind="sense_question", source_kind="conversation",
        relevance_justification="mantem limites", source_refs=[f"conversation#{conv}"],
    )
    result = circuit.query_questions(
        participant_user_id="agent_alpha", relation_id=relation, query="comandos",
    )
    assert len(result["items"]) == 1
    exported = circuit.export_circuit(
        participant_user_id="agent_alpha", relation_id=relation,
    )
    assert all(item["scope"] == "relation" for item in exported["items"])


def test_intake_replay_reports_pending_correction_without_content(tmp_path):
    db = _db(tmp_path)
    relation = _register(db)
    conv = _conversation(db, relation)
    circuit = InteriorityCircuit(db, agent_instance=_INSTANCE)
    first = _experience(circuit, relation, num=conv)
    circuit.apply_correction(
        participant_user_id="alice", relation_id=relation,
        idempotency_key="correction-exp-1", action="correction",
        target_kind="experience", target_id=first["experience_id"],
        reason="revisao da fonte", source_refs=[f"conversation#{conv}"],
    )
    replay = _experience(circuit, relation, num=conv)
    assert replay["reused"] is True
    assert replay["withheld"] is True and replay["content"] is None
    assert replay["correction_withheld"] == {"pending": 1, "retracted": 0}


# ---------------------------------------------------------------------------
# Idempotencia: replay e retentativa nunca duplicam
# ---------------------------------------------------------------------------


def test_intake_replay_same_key_does_not_duplicate(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)

    first = _experience(circuit, rel, num=conv)
    second = _experience(circuit, rel, num=conv)
    assert second["reused"] is True
    assert "content" not in second
    assert "withheld" not in second and "correction_withheld" not in second
    assert second["experience_id"] == first["experience_id"]
    assert second["version"] == first["version"]
    rows = db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()
    assert rows[0] == 1
    events = db.conn.execute(
        "SELECT COUNT(*) FROM interiority_experience_events"
    ).fetchone()
    assert events[0] == 3  # replay nao recria trilha


def test_elaborate_replay_completed_returns_stored_result(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator_factory()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    calls_before = list(gen.calls)
    second = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert second["reused"] is True
    assert second["retried"] is False
    assert second["elaboration_id"] == first["elaboration_id"]
    assert second["version"] == first["version"]  # replay nao regrava
    assert gen.calls == calls_before  # replay nao regenera
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_voices").fetchone()
    assert count[0] == 3


def test_elaborate_retry_completes_missing_voices_without_duplicates(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator_factory(fail_on=("contracanto",))
    circuit = InteriorityCircuit(db, voice_generator=gen)

    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert first["status"] == "partial"
    assert first["reused"] is False

    gen.fail_on = set()
    second = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert second["reused"] is True
    assert second["retried"] is True
    assert second["status"] == "completed"
    assert second["elaboration_id"] == first["elaboration_id"]
    # Retentativa atualiza linhas: nunca ha duas linhas para a mesma voz.
    rows = elabs.voices_for(db, first["elaboration_id"])
    assert len(rows) == 3
    assert len({row["voice"] for row in rows}) == 3
    canto = next(row for row in rows if row["voice"] == "canto")
    assert canto["status"] == "recorded"  # voz ja gravada permanece intacta
    contracanto = next(row for row in rows if row["voice"] == "contracanto")
    assert contracanto["status"] == "recorded"


def test_propose_question_dedup_reuses_row(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)

    first = _question(circuit, rel, num=conv)
    second = _question(circuit, rel, num=conv)
    assert first["reused"] is False
    assert second["reused"] is True
    assert second["gap_id"] == first["gap_id"]
    assert second["question_version"] == first["question_version"]


# ---------------------------------------------------------------------------
# Limites de payload (incerteza I8 do contrato M0)
# ---------------------------------------------------------------------------


def test_intake_validates_key_content_and_refs(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)

    with pytest.raises(ValueError, match="idempotency_key_required"):
        _experience(circuit, rel, num=conv, key="")
    with pytest.raises(ValueError, match="idempotency_key_too_long"):
        _experience(circuit, rel, num=conv, key="k" * 200)
    with pytest.raises(ValueError, match="experience_content_required"):
        _experience(circuit, rel, num=conv, key="exp-x", content="   ")
    with pytest.raises(ValueError, match="experience_content_too_long"):
        _experience(circuit, rel, num=conv, key="exp-y", content="x" * 5000)
    with pytest.raises(ValueError, match="source_refs_too_many"):
        _experience(
            circuit, rel, key="exp-z",
            source_refs=[f"conversation#{i}" for i in range(1, 30)],
        )
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()
    assert count[0] == 0  # validacao falha sem escrever nada
