"""M1 — revisao do corte M1: idempotencia vinculada ao pedido e recuperacao.

Correcoes de revisao do circuito minimo de interioridade:

1. A `idempotency_key` pertence ao pedido original: mudanca de dados
   (conteudo, ``source_refs``, vinculos) com a mesma chave e recusada.
2. Chamadas concorrentes com a mesma chave nunca duplicam registro (corrida
   perdida cai no replay original).
3. Replay finaliza uma elaboracao interrompida com as tres vozes gravadas,
   sem regerar vozes.
4. O ``subject`` do pedido fica gravado e vinculado a chave: outro assunto com
   a mesma chave e recusado, inclusive na retomada de elaboracao parcial.
5. Corrida real entre duas conexoes: a voz concluida nunca e sobrescrita e a
   cadeia de cada conexao parte do texto persistido, nunca do texto gerado e
   descartado.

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
from engines import interiority_circuit as circuit_mod  # noqa: E402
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


def _generator_factory(fail_on=()):
    """Gerador deterministico de vozes para os testes (sem LLM).

    ``fail_on`` e mutavel: a retentativa pode "consertar" o gerador.
    """
    calls = []
    payloads = {}

    def generator(voice, payload):
        calls.append(voice)
        payloads[voice] = payload
        if voice in generator.fail_on:
            raise RuntimeError("geracao_indisponivel")
        return {
            "canto": "tese sustentada pela experiencia autorizada do circuito",
            "contracanto": "objecao: a fonte sustenta menos do que a tese afirma",
            "coro": "sintese prudente: hipotese provisoria com incerteza preservada",
        }[voice]

    generator.calls = calls
    generator.payloads = payloads
    generator.fail_on = set(fail_on)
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
# A chave pertence ao pedido original: mudanca de dados e recusada
# ---------------------------------------------------------------------------


def test_intake_replay_rejects_changed_payload(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)

    first = _experience(circuit, rel, num=conv)
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        _experience(
            circuit, rel, num=conv,
            content="outro conteudo para a MESMA chave de idempotencia",
        )
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        _experience(circuit, rel, num=conv, source_refs=["conversation#99999"])
    assert first["lifecycle_state"] == store.EXPERIENCE_ADMITTED
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()
    assert count[0] == 1  # mudanca de dados nunca duplica nem sobrescreve


def test_elaborate_replay_rejects_changed_payload(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv1 = _conversation(db, rel, num=1)
    conv2 = _conversation(db, rel, num=2)
    gen = _generator_factory()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv1}"],
        relation_id=rel,
    )
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-1",
            source_refs=[f"conversation#{conv2}"],
            relation_id=rel,
        )
    exp = _experience(circuit, rel, num=conv1, key="exp-1")
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-1",
            source_refs=[f"conversation#{conv1}"],
            relation_id=rel,
            experience_id=exp["experience_id"],
        )
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_elaborations").fetchone()
    assert count[0] == 1
    voices = elabs.voices_for(db, first["elaboration_id"])
    assert len(voices) == 3  # registro original intacto


# ---------------------------------------------------------------------------
# Corrida perdida com a mesma chave: replay do registro original
# ---------------------------------------------------------------------------


def test_intake_lost_race_falls_back_to_replay(tmp_path, monkeypatch):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    circuit = InteriorityCircuit(db)
    first = _experience(circuit, rel, num=conv)

    real = circuit_mod.experience_by_key
    state = {"calls": 0}

    def lost_race(db_arg, instance, key):
        state["calls"] += 1
        if state["calls"] == 1:
            return None  # corrida perdida: o vencedor ainda nao era visivel
        return real(db_arg, instance, key)

    monkeypatch.setattr("engines.interiority_circuit.experience_by_key", lost_race)
    second = _experience(circuit, rel, num=conv)
    assert second["reused"] is True
    assert second["experience_id"] == first["experience_id"]
    assert second["version"] == first["version"]  # a corrida nao regrava nada
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()
    assert count[0] == 1


def test_elaborate_lost_race_falls_back_to_replay(tmp_path, monkeypatch):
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

    real = circuit_mod.elaboration_by_key
    state = {"calls": 0}

    def lost_race(db_arg, instance, key):
        state["calls"] += 1
        if state["calls"] == 1:
            return None  # corrida perdida: o vencedor ainda nao era visivel
        return real(db_arg, instance, key)

    monkeypatch.setattr("engines.interiority_circuit.elaboration_by_key", lost_race)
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
    assert second["version"] == first["version"]
    assert gen.calls == calls_before  # a corrida nao regenera vozes
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_elaborations").fetchone()
    assert count[0] == 1


# ---------------------------------------------------------------------------
# Chamadas concorrentes com a mesma chave: um unico registro
# ---------------------------------------------------------------------------


def test_intake_concurrent_same_key_writes_single_row(tmp_path):
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: corrida real
    rel = _register(db_a)
    conv = _conversation(db_a, rel)
    results: list = []
    errors: list = []
    start = threading.Barrier(2)

    def worker(db_handle):
        try:
            start.wait(timeout=5)
            results.append(_experience(InteriorityCircuit(db_handle), rel, num=conv))
        except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(db_a,)),
        threading.Thread(target=worker, args=(db_b,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert errors == []
    assert len(results) == 2
    assert len({r["experience_id"] for r in results}) == 1
    assert sorted(r["reused"] for r in results) == [False, True]
    count = db_a.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()
    assert count[0] == 1  # concorrencia com a mesma chave nunca duplica


def test_elaborate_concurrent_same_key_single_row(tmp_path):
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: corrida real
    rel = _register(db_a)
    conv = _conversation(db_a, rel)
    gen = _generator_factory()
    results: list = []
    errors: list = []
    start = threading.Barrier(2)

    def worker(db_handle):
        try:
            start.wait(timeout=5)
            results.append(
                InteriorityCircuit(db_handle, voice_generator=gen).elaborate(
                    participant_user_id="alice",
                    idempotency_key="elab-1",
                    source_refs=[f"conversation#{conv}"],
                    relation_id=rel,
                )
            )
        except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(db_a,)),
        threading.Thread(target=worker, args=(db_b,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert errors == []
    assert len(results) == 2
    elaboration_ids = {r["elaboration_id"] for r in results}
    assert len(elaboration_ids) == 1
    assert sorted(r["reused"] for r in results) == [False, True]
    assert all(r["status"] in ("completed", "partial") for r in results)
    count = db_a.conn.execute("SELECT COUNT(*) FROM interiority_elaborations").fetchone()
    assert count[0] == 1
    voices = elabs.voices_for(db_a, elaboration_ids.pop())
    assert sorted(v["voice"] for v in voices) == ["canto", "contracanto", "coro"]


# ---------------------------------------------------------------------------
# Recuperacao: replay finaliza o que ficou gravado sem regerar vozes
# ---------------------------------------------------------------------------


def test_elaborate_replay_finalizes_interrupted_elaboration(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    gen = _generator_factory()
    circuit = InteriorityCircuit(db, voice_generator=gen)

    # Interrupcao antes da finalizacao: as tres vozes gravadas e a elaboracao
    # ainda em `running`.
    row = elabs.create_elaboration(
        db,
        agent_instance=_INSTANCE,
        user_id="alice",
        origin_relation_id=rel,
        origin_class="relation_private",
        idempotency_key="elab-1",
        experience_id=None,
        gap_id=None,
        source_refs=[f"conversation#{conv}"],
    )
    assert row["status"] == store.ELABORATION_RUNNING
    for voice in ("canto", "contracanto", "coro"):
        elabs.record_voice(
            db,
            int(row["id"]),
            voice,
            status=store.VOICE_RECORDED,
            content=f"voz {voice} gravada antes da interrupcao",
            error_detail=None,
            duration_ms=5,
            source_refs=[f"conversation#{conv}"],
            provenance={"origin_class": "relation_private"},
            origin_relation_id=rel,
        )

    result = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert result["reused"] is True
    assert result["retried"] is False
    assert gen.calls == []  # replay nunca regenera vozes ja gravadas
    assert result["status"] == "completed"
    assert result["version"] == 2  # somente o fechamento foi registrado (CAS)
    assert [v["status"] for v in result["voices"]] == ["recorded"] * 3


# ---------------------------------------------------------------------------
# O assunto do pedido fica gravado e vinculado a chave
# ---------------------------------------------------------------------------


def test_elaborate_replay_rejects_changed_subject(tmp_path):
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
        subject="tema original do pedido",
    )
    # O assunto chega ao gerador e fica gravado no registro original.
    assert gen.payloads["canto"]["subject"] == "tema original do pedido"
    stored = elabs.elaboration_by_key(db, _INSTANCE, "elab-1")
    assert stored["subject"] == "tema original do pedido"

    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-1",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
            subject="outro assunto para a MESMA chave",
        )
    replay = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        subject="tema original do pedido",
    )
    assert replay["reused"] is True
    assert replay["elaboration_id"] == first["elaboration_id"]
    count = db.conn.execute("SELECT COUNT(*) FROM interiority_elaborations").fetchone()
    assert count[0] == 1  # mudanca de assunto nunca duplica nem sobrescreve


def test_elaborate_partial_resume_keeps_original_subject(tmp_path):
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
        subject="tema persistido na elaboracao parcial",
    )
    assert first["status"] == "partial"
    assert gen.calls == ["canto", "contracanto", "coro"]

    # Retomada com outro assunto: a chave continua do pedido original.
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        circuit.elaborate(
            participant_user_id="alice",
            idempotency_key="elab-1",
            source_refs=[f"conversation#{conv}"],
            relation_id=rel,
            subject="outro tema na retomada",
        )

    gen.fail_on = set()
    resumed = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
        subject="tema persistido na elaboracao parcial",
    )
    assert resumed["reused"] is True
    assert resumed["retried"] is True
    assert resumed["status"] == "completed"
    # A retomada executa so a voz faltante, com o assunto original persistido.
    assert gen.calls == ["canto", "contracanto", "coro", "contracanto"]
    assert gen.payloads["contracanto"]["subject"] == "tema persistido na elaboracao parcial"
    stored = elabs.elaboration_by_key(db, _INSTANCE, "elab-1")
    assert stored["subject"] == "tema persistido na elaboracao parcial"


# ---------------------------------------------------------------------------
# Corrida entre conexoes: voz concluida nunca e sobrescrita
# ---------------------------------------------------------------------------


def test_record_voice_never_overwrites_completed_voice(tmp_path):
    db = _db(tmp_path)
    rel = _register(db)
    conv = _conversation(db, rel)
    row = elabs.create_elaboration(
        db,
        agent_instance=_INSTANCE,
        user_id="alice",
        origin_relation_id=rel,
        origin_class="relation_private",
        idempotency_key="elab-1",
        experience_id=None,
        gap_id=None,
        source_refs=[f"conversation#{conv}"],
    )
    first = elabs.record_voice(
        db,
        int(row["id"]),
        "canto",
        status=store.VOICE_RECORDED,
        content="texto do primeiro gravador",
        error_detail=None,
        duration_ms=5,
        source_refs=[f"conversation#{conv}"],
        provenance={"origin_class": "relation_private"},
        origin_relation_id=rel,
    )
    assert first["content"] == "texto do primeiro gravador"

    # Voz concluida e do primeiro gravador: chamada posterior nunca sobrescreve
    # e devolve a linha gravada (base honesta para a voz seguinte).
    late = elabs.record_voice(
        db,
        int(row["id"]),
        "canto",
        status=store.VOICE_RECORDED,
        content="texto tardio que nunca sobrescreve",
        error_detail=None,
        duration_ms=5,
        source_refs=[f"conversation#{conv}"],
        provenance={"origin_class": "relation_private"},
        origin_relation_id=rel,
    )
    assert late["content"] == "texto do primeiro gravador"
    voices = elabs.voices_for(db, int(row["id"]))
    assert [item["content"] for item in voices] == ["texto do primeiro gravador"]

    # Linha nao concluida continua atualizavel pela retentativa.
    elabs.record_voice(
        db,
        int(row["id"]),
        "coro",
        status=store.VOICE_FAILED,
        content=None,
        error_detail="geracao_indisponivel",
        duration_ms=5,
        source_refs=[f"conversation#{conv}"],
        provenance={"origin_class": "relation_private"},
        origin_relation_id=rel,
    )
    retried = elabs.record_voice(
        db,
        int(row["id"]),
        "coro",
        status=store.VOICE_RECORDED,
        content="sintese gravada na retentativa",
        error_detail=None,
        duration_ms=5,
        source_refs=[f"conversation#{conv}"],
        provenance={"origin_class": "relation_private"},
        origin_relation_id=rel,
    )
    assert retried["status"] == "recorded"
    assert retried["content"] == "sintese gravada na retentativa"


def test_concurrent_voices_chain_from_persisted_text(tmp_path):
    """Corrida real: duas conexoes, geradores distintos, sincronizados.

    As duas conexoes geram cada voz ao mesmo tempo (barreira por voz); uma
    unica gravacao vence por voz e a cadeia de cada conexao parte do texto
    persistido — nunca do texto gerado e descartado.
    """
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: corrida real
    rel = _register(db_a)
    conv = _conversation(db_a, rel)
    barrier = threading.Barrier(2)
    results: list = []
    errors: list = []

    def _make_generator(tag):
        payloads = {}

        def generator(voice, payload):
            payloads[voice] = payload
            # Sincroniza as duas conexoes na geracao de cada voz.
            barrier.wait(timeout=10)
            return f"{tag}: texto de {voice} gerado na corrida"

        generator.payloads = payloads
        return generator

    gen_a = _make_generator("A")
    gen_b = _make_generator("B")

    def worker(db_handle, generator):
        try:
            results.append(
                InteriorityCircuit(db_handle, voice_generator=generator).elaborate(
                    participant_user_id="alice",
                    idempotency_key="elab-1",
                    source_refs=[f"conversation#{conv}"],
                    relation_id=rel,
                )
            )
        except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(db_a, gen_a)),
        threading.Thread(target=worker, args=(db_b, gen_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []
    assert len(results) == 2

    voices = elabs.voices_for(db_a, results[0]["elaboration_id"])
    stored = {item["voice"]: item for item in voices}
    assert sorted(stored) == ["canto", "contracanto", "coro"]
    for voice, item in stored.items():
        # Uma unica gravacao vence por voz; nada e sobrescrito em corrida.
        assert item["status"] == "recorded"
        assert item["content"] in {
            f"A: texto de {voice} gerado na corrida",
            f"B: texto de {voice} gerado na corrida",
        }

    # Cadeia honesta: toda voz seguinte usou o texto que ficou persistido.
    for generator in (gen_a, gen_b):
        assert generator.payloads["contracanto"]["canto"] == stored["canto"]["content"]
        assert generator.payloads["coro"]["canto"] == stored["canto"]["content"]
        assert (
            generator.payloads["coro"]["contracanto"]
            == stored["contracanto"]["content"]
        )

    # As duas respostas descrevem o mesmo estado gravado, sem contradicao.
    for result in results:
        assert result["status"] == "completed"
        by_voice = {v["voice"]: v for v in result["voices"]}
        for voice, item in stored.items():
            assert by_voice[voice]["content"] == item["content"]
