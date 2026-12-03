"""M1 — circuito minimo de interioridade: casos de falha e fail-closed.

Garantias do corte M1 (mestre, Secao 5.1; contrato M0, Secoes 1 e 3):
falha nunca fabrica progresso; retentativa nunca duplica registro; escopo
fail-closed (sem Relation elegivel nao ha leitura nem escrita); ausencia de
sintese e declarada, nunca substituida por texto de outra voz.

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
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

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


def _register(db, participant="alice", *, consent="granted"):
    return db.register_agent_relation(
        agent_instance=_INSTANCE,
        participant_user_id=participant,
        status="active",
        consent_status=consent,
    )


def _conversation(db, rel, *, num=1, user="alice", bind=True, instance=_INSTANCE):
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user, user, f"pergunta {num}", f"resposta {num}",
         rel if bind else None, instance),
    )
    db.conn.commit()
    return int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _generator(fail_on=(), empty_on=()):
    """Gerador deterministico de vozes (sem LLM), com falhas controlaveis."""
    calls = []

    def generator(voice, payload):
        calls.append(voice)
        if voice in generator.fail_on:
            raise RuntimeError("geracao_indisponivel")
        if voice in generator.empty_on:
            return None
        return f"voz {voice} gerada a partir do material autorizado do circuito M1"

    generator.calls = calls
    generator.fail_on = set(fail_on)
    generator.empty_on = set(empty_on)
    return generator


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


# ---------------------------------------------------------------------------
# Experiencia: recusa, ancoras e ciclo de vida honesto
# ---------------------------------------------------------------------------


def test_intake_without_refs_writes_nothing(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    circuit = InteriorityCircuit(db)
    with pytest.raises(ValueError, match="source_refs_required"):
        _experience(circuit, rel, source_refs=[])
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()
    assert count[0] == 0


def test_intake_missing_anchor_records_refused(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    circuit = InteriorityCircuit(db)

    result = _experience(circuit, rel, source_refs=["conversation#99999"])
    assert result["lifecycle_state"] == "refused"
    assert "ancora_indisponivel" in result["refusal_reason"]
    events = [(e["from_state"], e["to_state"]) for e in result["lifecycle_events"]]
    assert events[-1] == ("anchored", "refused")  # recusa registrada, nunca admitida


def test_intake_foreign_relation_anchor_records_refused(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice")
    rel_bob = _register(db, "bob")
    conv_bob = _conversation(db, rel_bob, user="bob")
    circuit = InteriorityCircuit(db)

    result = _experience(circuit, rel_alice, source_refs=[f"conversation#{conv_bob}"])
    assert result["lifecycle_state"] == "refused"
    assert "ancora_nao_autorizada" in result["refusal_reason"]


def test_intake_legacy_anchor_admits_with_pending_review(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    # Linha legada sem instancia/Relation: veredito `unverifiable` nunca vira
    # consentimento — fica como amostra revisavel.
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES ('alice', 'alice', 'legado', 'legado', NULL, NULL)",
    )
    db.conn.commit()
    legacy_id = int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    circuit = InteriorityCircuit(db)

    result = _experience(circuit, rel, source_refs=[f"conversation#{legacy_id}"])
    assert result["lifecycle_state"] == "admitted"
    assert result["pending_review"] is True


def test_intake_requires_relation_scope(tmp_path):
    db = _db(tmp_path)
    circuit = InteriorityCircuit(db)
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        _experience(circuit, None, key="exp-x")


# ---------------------------------------------------------------------------
# Elaboracao: falha nao fabrica progresso
# ---------------------------------------------------------------------------


def test_elaborate_requires_explicit_generator(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)  # nenhum gerador: nenhuma geracao implicita
    with pytest.raises(ValueError, match="voice_generator_required"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-1",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
        )


def test_canto_failure_marks_failed_without_fabrication(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator(fail_on=("canto",))
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert result["status"] == "failed"
    assert gen.calls == ["canto"]  # sem base, nenhuma outra voz e orquestrada
    by_voice = {v["voice"]: v for v in result["voices"]}
    assert by_voice["canto"]["status"] == "failed"
    assert by_voice["canto"]["content"] is None
    assert by_voice["contracanto"]["status"] == "absent"
    assert by_voice["contracanto"]["error_detail"] == "canto_unavailable"
    assert by_voice["coro"]["status"] == "absent"
    assert result["synthesis"]["present"] is False
    assert "synthesis_absent" in result["warnings"]


def test_chorus_failure_declares_synthesis_absent(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator(fail_on=("coro",))
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert result["status"] == "partial"
    by_voice = {v["voice"]: v for v in result["voices"]}
    assert by_voice["canto"]["status"] == "recorded"
    assert by_voice["contracanto"]["status"] == "recorded"
    assert by_voice["coro"]["status"] == "failed"
    assert by_voice["coro"]["content"] is None  # nada fabricado em vez do coro
    assert result["synthesis"] == {
        "status": "failed",
        "present": False,
        "reason": "RuntimeError: geracao_indisponivel",
    }
    assert "coro_failed" in result["warnings"]
    assert "synthesis_absent" in result["warnings"]


def test_chorus_empty_return_records_absent_not_fabricated(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator(empty_on=("coro",))
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    by_voice = {v["voice"]: v for v in result["voices"]}
    # Ausencia legitima de sintese: registrada como `absent`, sem texto
    # emprestado de canto/contracanto.
    assert by_voice["coro"]["status"] == "absent"
    assert by_voice["coro"]["error_detail"] == "no_synthesis"
    assert by_voice["coro"]["content"] is None
    assert result["synthesis"]["present"] is False
    assert result["status"] == "partial"


def test_retry_updates_voice_rows_without_duplicates(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator(fail_on=("coro",))
    circuit = InteriorityCircuit(db, voice_generator=gen)

    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    rows_before = elabs.voices_for(db, first["elaboration_id"])
    canto_before = next(r for r in rows_before if r["voice"] == "canto")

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
    rows_after = elabs.voices_for(db, first["elaboration_id"])
    assert len(rows_after) == 3  # nenhuma linha duplicada
    canto_after = next(r for r in rows_after if r["voice"] == "canto")
    assert canto_after["content"] == canto_before["content"]  # voz intacta
    coro_after = next(r for r in rows_after if r["voice"] == "coro")
    assert coro_after["status"] == "recorded"


# ---------------------------------------------------------------------------
# Fail-closed e isolamento de escopo
# ---------------------------------------------------------------------------


def test_retrieve_context_fail_closed_without_relation(tmp_path):
    db = _db(tmp_path)
    circuit = InteriorityCircuit(db)
    result = circuit.retrieve_context(participant_user_id="carol")
    assert result["items"] == []
    assert result["reason"] == "relation_scope_required_for_production"
    assert result["scope"] is None


def test_retrieve_context_never_leaks_other_relation(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice")
    rel_bob = _register(db, "bob")
    conv_bob = _conversation(db, rel_bob, user="bob")
    circuit = InteriorityCircuit(db, voice_generator=_generator())

    bob_exp = _experience(
        circuit, rel_bob, num=conv_bob, key="exp-bob", participant_user_id="bob"
    )
    # Registro "orfa" de alice fora da Relation visivel (fixture direta):
    # deve ficar fora do recorte e aparecer apenas na contagem honesta.
    db.conn.execute(
        "INSERT INTO interiority_experiences"
        " (agent_instance, user_id, origin_relation_id, origin_class,"
        "  idempotency_key, content, source_refs_json, anchor_support_json,"
        "  lifecycle_state, refusal_reason, pending_review, version,"
        "  created_at, updated_at)"
        " VALUES (?, 'alice', 'rel-fora-do-escopo', 'relation_private',"
        "  'exp-hidden', 'conteudo fora do escopo', '[]', '{}',"
        "  'admitted', NULL, 0, 1, '2026-12-02', '2026-12-02')",
        (_INSTANCE,),
    )
    db.conn.commit()

    result = circuit.retrieve_context(participant_user_id="alice", relation_id=rel_alice)
    contents = [str(item.get("content") or "") for item in result["items"]]
    assert all("fora do escopo" not in text for text in contents)
    assert all(item["item_id"] != bob_exp["experience_id"] for item in result["items"])
    assert result["out_of_personal_scope"]["interiority_experiences"] >= 1
    assert "NAO significa ausencia" in result["note"]


def test_revise_question_requires_reason_and_writes_nothing(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)
    proposed = _question(circuit, rel, num=conv)

    with pytest.raises(ValueError, match="question_state_reason_required"):
        circuit.revise_question(
            gap_id=proposed["gap_id"],
            new_state="postponed",
            participant_user_id="alice",
            relation_id=rel,
        )
    revisions = db.conn.execute(
        "SELECT COUNT(*) FROM knowledge_gap_revisions WHERE gap_id = ?",
        (proposed["gap_id"],),
    ).fetchone()
    assert revisions[0] == 1  # apenas o registro: falha nao fabrica revisao

    revised = circuit.revise_question(
        gap_id=proposed["gap_id"],
        new_state="postponed",
        participant_user_id="alice",
        relation_id=rel,
        reason="aguarda fonte primaria",
    )
    assert revised["question_state"] == "postponed"
    assert revised["reason"] == "aguarda fonte primaria"


def test_elaborate_rejects_foreign_and_refused_material(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice")
    rel_bob = _register(db, "bob")
    conv_bob = _conversation(db, rel_bob, user="bob")
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    bob_exp = _experience(
        circuit, rel_bob, num=conv_bob, key="exp-bob", participant_user_id="bob"
    )
    bob_question = _question(circuit, rel_bob, num=conv_bob, user="bob")

    with pytest.raises(ValueError, match="experience_out_of_scope"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-1",
            source_refs=["conversation#1"],
            relation_id=rel_alice,
            experience_id=bob_exp["experience_id"],
        )
    with pytest.raises(ValueError, match="question_out_of_scope"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-2",
            source_refs=["conversation#1"],
            relation_id=rel_alice,
            gap_id=bob_question["gap_id"],
        )

    # Experiencia recusada nunca vira material de elaboracao admitida.
    conv_alice = _conversation(db, rel_alice, num=2)
    refused = _experience(
        circuit, rel_alice, num=99999, key="exp-refused"
    )
    assert refused["lifecycle_state"] == "refused"
    with pytest.raises(ValueError, match="experience_not_admitted"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-3",
            source_refs=[f"conversation#{conv_alice}"],
            relation_id=rel_alice,
            experience_id=refused["experience_id"],
        )


def test_idempotency_key_scope_mismatch(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice")
    rel_bob = _register(db, "bob")
    conv_bob = _conversation(db, rel_bob, user="bob")
    circuit = InteriorityCircuit(db)

    _experience(circuit, rel_bob, num=conv_bob, key="exp-1", participant_user_id="bob")
    with pytest.raises(ValueError, match="idempotency_key_scope_mismatch"):
        _experience(circuit, rel_alice, num=conv_bob, key="exp-1")
