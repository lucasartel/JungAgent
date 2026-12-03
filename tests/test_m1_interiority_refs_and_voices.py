"""M1 — revisao do corte M1: referencias verificadas e vozes honestas.

Correcoes de revisao do circuito minimo de interioridade:

1. ``propose_question`` exige Relation elegivel (fail-closed): ausencia de
   Relation e origem global explicita nunca registram nada.
2. ``elaborate`` verifica as referencias **antes de gerar texto** e preserva
   os vereditos (``anchor_support``): ancora bloqueante recusa sem gerar,
   ``unverifiable`` segue com ``pending_review``.
3. Uma voz so alimenta a proxima apos a propria persistencia confirmada —
   falha de banco em cada voz nunca fabrica progresso.
4. ``context.retrieve`` declara o truncamento mesmo quando uma unica
   categoria excede o limite.
5. Politica de replay das ancoras: a decisao registrada decide — recusa
   gravada e final (nunca gera vozes depois) e nenhuma recusa e devolvida sem
   estar registrada; retomada so gera texto com veredito atual nao bloqueante.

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
from engines import interiority_voices as voices_mod  # noqa: E402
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


def _conversation(db, rel, *, num=1, user="alice", bind=True):
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user, user, f"pergunta {num}", f"resposta {num}",
         rel if bind else None, _INSTANCE),
    )
    db.conn.commit()
    return int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _generator(calls=None, payloads=None):
    """Gerador deterministico de vozes (sem LLM): registra chamadas e payloads."""
    tracked_calls = [] if calls is None else calls
    tracked_payloads = {} if payloads is None else payloads

    def generator(voice, payload):
        tracked_calls.append(voice)
        tracked_payloads[voice] = payload
        return f"voz {voice} gerada a partir do material autorizado do circuito M1"

    generator.calls = tracked_calls
    generator.payloads = tracked_payloads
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


# ---------------------------------------------------------------------------
# 1. Questao viva: Relation elegivel obrigatoria (fail-closed)
# ---------------------------------------------------------------------------


def test_propose_question_requires_eligible_relation_scope(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)
    base = dict(
        topic="memoria",
        the_gap="Como separar fonte de inferencia na resposta sustentada?",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="orienta a fronteira entre fonte e inferencia",
        source_refs=[f"conversation#{conv}"],
    )

    # Participante sem Relation resolvida: nenhuma questao e registrada.
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        circuit.propose_question(participant_user_id="carol", **base)

    # Origem global explicita: o circuito M1 so produz sob Relation elegivel.
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        circuit.propose_question(
            participant_user_id="alice", origin_class="instance_global", **base
        )
    with pytest.raises(ValueError, match="relation_origin_class_mismatch"):
        circuit.propose_question(
            participant_user_id="alice",
            relation_id=rel,
            origin_class="instance_global",
            **base,
        )
    count = db.conn.execute("SELECT COUNT(*) FROM knowledge_gaps").fetchone()
    assert count[0] == 0  # recusa sem escrever nada


# ---------------------------------------------------------------------------
# 2. Elaboracao: referencias verificadas antes de qualquer geracao de texto
# ---------------------------------------------------------------------------


def test_elaborate_missing_anchor_refuses_without_generating(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=["conversation#99999"],
        relation_id=rel,
    )
    assert result["status"] == "refused"
    assert result["reused"] is False
    assert "ancora_indisponivel" in result["refusal_reason"]
    assert result["anchor_support"]["refs"]["conversation#99999"] == "missing"
    assert gen.calls == []  # nada e gerado antes/contra a verificacao
    assert result["voices"] == []
    assert result["synthesis"]["present"] is False
    voices = db.conn.execute("SELECT COUNT(*) FROM interiority_voices").fetchone()
    assert voices[0] == 0

    # Replay devolve a recusa original, sem gerar nem regravar.
    replay = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=["conversation#99999"],
        relation_id=rel,
    )
    assert replay["reused"] is True
    assert replay["status"] == "refused"
    assert replay["refusal_reason"] == result["refusal_reason"]
    assert gen.calls == []


def test_elaborate_foreign_relation_anchor_refuses(tmp_path):
    db = _db(tmp_path)
    rel_alice = _register(db, "alice")
    rel_bob = _register(db, "bob")
    conv_bob = _conversation(db, rel_bob, user="bob")
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv_bob}"],
        relation_id=rel_alice,
    )
    assert result["status"] == "refused"
    assert "ancora_nao_autorizada" in result["refusal_reason"]
    verdicts = result["anchor_support"]["refs"]
    assert verdicts[f"conversation#{conv_bob}"] == "unauthorized"
    assert gen.calls == []  # material de outra Relation nunca gera texto


def test_elaborate_unverifiable_anchor_proceeds_with_pending_review(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    # Linha legada sem instancia/Relation: veredito `unverifiable` nunca vira
    # consentimento — a elaboracao segue com amostra revisavel.
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES ('alice', 'alice', 'legado', 'legado', NULL, NULL)",
    )
    db.conn.commit()
    legacy_id = int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{legacy_id}"],
        relation_id=rel,
    )
    assert result["status"] == "completed"
    assert result["pending_review"] is True
    assert result["refusal_reason"] is None
    ref = f"conversation#{legacy_id}"
    assert result["anchor_support"]["refs"][ref] == "unverifiable"
    # Vereditos preservados no registro original (replay os devolve igual).
    stored = elabs.elaboration_by_key(db, _INSTANCE, "elab-1")
    assert stored["anchor_support"]["refs"][ref] == "unverifiable"
    assert stored["anchor_support"]["pending_review"] is True


# ---------------------------------------------------------------------------
# 3. Vozes: persistencia confirmada antes de alimentar a proxima voz
# ---------------------------------------------------------------------------


def _flaky_record_voice(monkeypatch, target):
    """Falha de banco uma unica vez na persistencia da voz alvo."""
    real = voices_mod.record_voice
    state = {"armed": True}

    def flaky(db, elaboration_id, voice, **kwargs):
        if voice == target and state["armed"]:
            state["armed"] = False
            raise sqlite3.OperationalError("db_indisponivel")
        return real(db, elaboration_id, voice, **kwargs)

    monkeypatch.setattr(voices_mod, "record_voice", flaky)


def test_db_failure_on_canto_persistence_never_feeds_next_voice(tmp_path, monkeypatch):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)
    _flaky_record_voice(monkeypatch, "canto")

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    # Geracao sem persistencia nunca vira base: so o canto foi orquestrado.
    assert gen.calls == ["canto"]
    by_voice = {v["voice"]: v for v in result["voices"]}
    assert by_voice["canto"]["status"] == "failed"
    assert by_voice["canto"]["error_detail"] == "voice_persistence_failed"
    assert by_voice["canto"]["content"] is None
    assert by_voice["contracanto"]["status"] == "absent"
    assert by_voice["contracanto"]["error_detail"] == "canto_unavailable"
    assert by_voice["coro"]["status"] == "absent"
    assert result["status"] == "failed"
    assert result["synthesis"]["present"] is False


def test_db_failure_on_contracanto_persistence_keeps_coro_honest(
    tmp_path, monkeypatch
):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)
    _flaky_record_voice(monkeypatch, "contracanto")

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert gen.calls == ["canto", "contracanto", "coro"]
    # O coro so recebe o contracanto persistido de fato: nunca texto perdido.
    assert gen.payloads["coro"]["contracanto"] is None
    assert gen.payloads["coro"]["canto"] is not None
    by_voice = {v["voice"]: v for v in result["voices"]}
    assert by_voice["contracanto"]["status"] == "failed"
    assert by_voice["contracanto"]["error_detail"] == "voice_persistence_failed"
    assert by_voice["coro"]["status"] == "recorded"
    assert result["status"] == "partial"
    assert "contracanto_failed" in result["warnings"]


def test_db_failure_on_coro_persistence_declares_synthesis_absent(
    tmp_path, monkeypatch
):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)
    _flaky_record_voice(monkeypatch, "coro")

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert gen.calls == ["canto", "contracanto", "coro"]
    by_voice = {v["voice"]: v for v in result["voices"]}
    assert by_voice["coro"]["status"] == "failed"
    assert by_voice["coro"]["error_detail"] == "voice_persistence_failed"
    assert by_voice["coro"]["content"] is None  # nada fabricado em vez do coro
    assert result["synthesis"]["present"] is False
    assert "synthesis_absent" in result["warnings"]
    assert result["status"] == "partial"


# ---------------------------------------------------------------------------
# 4. Recorte contextual: truncamento declarado mesmo em uma unica categoria
# ---------------------------------------------------------------------------


def test_retrieve_context_truncates_honestly_within_single_category(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)
    for index in range(5):
        _experience(circuit, rel, num=conv, key=f"exp-{index}")

    result = circuit.retrieve_context(
        participant_user_id="alice", relation_id=rel, limit=2
    )
    # Uma unica categoria acima do limite: o corte e declarado, nunca omitido.
    assert result["truncated"] is True
    assert len(result["items"]) == 2
    assert {item["item_kind"] for item in result["items"]} == {"experience"}

    exact = circuit.retrieve_context(
        participant_user_id="alice", relation_id=rel, limit=5
    )
    assert exact["truncated"] is False  # nada cortado: sem falso positivo
    assert len(exact["items"]) == 5


# ---------------------------------------------------------------------------
# 5. Politica de replay: a decisao registrada decide (vereditos que mudam)
# ---------------------------------------------------------------------------


def test_replay_never_generates_from_recorded_refusal(tmp_path):
    """Refusa gravada e final: referencia que passa a existir nao gera vozes."""
    db = _db(tmp_path)
    rel = _register(db)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=["conversation#99999"],
        relation_id=rel,
    )
    assert result["status"] == "refused"

    # Mudanca de veredito: a referencia deixa de faltar e o veredito atual
    # deixa de bloquear — a decisao registrada, no entanto, continua valendo.
    db.conn.execute(
        "INSERT INTO conversations"
        " (id, user_id, user_name, user_input, ai_response, relation_id,"
        "  agent_instance)"
        " VALUES (99999, 'alice', 'alice', 'recuperada', 'recuperada', ?, ?)",
        (rel, _INSTANCE),
    )
    db.conn.commit()

    replay = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=["conversation#99999"],
        relation_id=rel,
    )
    assert replay["reused"] is True
    assert replay["status"] == "refused"  # recusa gravada e final
    assert replay["refusal_reason"] == result["refusal_reason"]
    assert replay["anchor_support"]["refs"]["conversation#99999"] == "missing"
    assert gen.calls == []  # nunca gera vozes a partir de uma recusa anterior
    assert replay["voices"] == []
    voices = db.conn.execute("SELECT COUNT(*) FROM interiority_voices").fetchone()
    assert voices[0] == 0


def test_replay_keeps_recorded_decision_when_anchor_becomes_invalid(tmp_path):
    """Referencia que deixa de ser valida nao transforma o replay em recusa."""
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    ref = f"conversation#{conv}"
    assert first["status"] == "completed"
    assert first["anchor_support"]["refs"][ref] == "verified"

    # Mudanca de veredito: a referencia deixa de existir e o veredito atual
    # passa a bloquear.
    db.conn.execute("DELETE FROM conversations WHERE id = ?", (conv,))
    db.conn.commit()

    replay = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[ref],
        relation_id=rel,
    )
    # Estado contraditorio nunca: o replay devolve o registrado — sem recusa
    # que nao esta registrada e com os vereditos originais preservados.
    assert replay["reused"] is True
    assert replay["status"] == "completed"
    assert replay["refusal_reason"] is None
    assert replay["anchor_support"]["refs"][ref] == "verified"
    assert replay["version"] == first["version"]  # replay nao regrava
    assert gen.calls == ["canto", "contracanto", "coro"]  # nada regenerado
    by_voice = {v["voice"]: v for v in replay["voices"]}
    assert all(item["status"] == "recorded" for item in by_voice.values())


def test_replay_does_not_resume_generation_when_anchor_becomes_invalid(
    tmp_path, monkeypatch
):
    """Retomada exige veredito atual nao bloqueante; sem ele, nada e gerado."""
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator()
    circuit = InteriorityCircuit(db, voice_generator=gen)
    _flaky_record_voice(monkeypatch, "contracanto")

    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert first["status"] == "partial"  # contracanto ficou sem persistencia

    db.conn.execute("DELETE FROM conversations WHERE id = ?", (conv,))
    db.conn.commit()

    calls_before = list(gen.calls)
    replay = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    # Veredito atual bloqueante: nenhuma voz e gerada e o estado devolvido e
    # o registrado, sem recusa inventada e sem progresso fabricado.
    assert gen.calls == calls_before
    assert replay["reused"] is True
    assert replay["retried"] is False
    assert replay["status"] == "partial"
    assert replay["refusal_reason"] is None
    by_voice = {v["voice"]: v for v in replay["voices"]}
    assert by_voice["contracanto"]["status"] == "failed"
