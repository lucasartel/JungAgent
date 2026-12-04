"""M1 — recuperacao pelo gravado e corridas reais entre duas conexoes.

Correcoes de revisao do circuito minimo de interioridade:

1. Replay finaliza uma elaboracao interrompida com as tres vozes gravadas,
   sem regerar vozes.
2. Corrida real entre duas conexoes: a voz concluida nunca e sobrescrita e a
   cadeia de cada conexao parte do texto persistido, nunca do texto gerado e
   descartado.
3. Fechamento concorrente: o status gravado reflete as vozes persistidas —
   um fechamento que calculou ``partial`` nunca sobrescreve o ``completed``
   ja gravado por outra conexao (duas conexoes, ordem de execucao
   sincronizada).

Idempotencia vinculada ao pedido fica em `tests/test_m1_interiority_idempotency.py`.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import sqlite3
import sys
import threading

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
from core.db import interiority_records as records  # noqa: E402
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


# ---------------------------------------------------------------------------
# Fechamento concorrente: o status reflete as vozes persistidas
# ---------------------------------------------------------------------------


def _interrupted_elaboration(db, rel, conv):
    """Elaboracao com canto e contracanto gravados e coro ausente (``partial``)."""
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
    for voice in ("canto", "contracanto"):
        elabs.record_voice(
            db,
            int(row["id"]),
            voice,
            status=store.VOICE_RECORDED,
            content=f"voz {voice} persistida antes da corrida",
            error_detail=None,
            duration_ms=5,
            source_refs=[f"conversation#{conv}"],
            provenance={"origin_class": "relation_private"},
            origin_relation_id=rel,
        )
    return row


def _sync_finalize_race(tmp_path, monkeypatch, *, close_by_other):
    """Corrida do fechamento entre duas conexoes com ordem de execucao travada.

    A conexao A calcula o resultado com o coro ainda ausente e so grava depois
    que a conexao B concluir o coro (e, quando ``close_by_other``, fechar a
    elaboracao). O fechamento inteiro roda sob a guarda do banco (M2) e o
    ``ensure_schema`` da gravacao tambem: a gravacao de B passa pela guarda
    ANTES de A abrir a janela dele e a escrita cai no meio do fechamento de A —
    a janela que o CAS do fechamento cobre. O fechamento de B nao cai no meio do
    de A — roda em thread propria e fica retido ate A entregar a guarda. Devolve
    os calculos de A, o resultado gravado por A e o registrado pela conexao B.
    """
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: corrida real
    rel = _register(db_a)
    conv = _conversation(db_a, rel)
    row = _interrupted_elaboration(db_a, rel, conv)
    elaboration_id = int(row["id"])

    computed: list = []
    outcome: list = []
    errors: list = []
    other: list = []
    computed_event = threading.Event()
    release = threading.Event()
    real_status = elabs.elaboration_status

    def synced_status(voices):
        status, _warnings = real_status(voices)
        if threading.current_thread().name == "fechador_a":
            computed.append(status)
            computed_event.set()
            assert release.wait(timeout=10)
        return status, _warnings

    monkeypatch.setattr(elabs, "elaboration_status", synced_status)

    real_ensure = records.ensure_schema
    schema_passed = threading.Event()
    release_writer = threading.Event()

    def early_schema(db_):
        # O `ensure_schema` da gravacao faz parte da guarda (M2): roda antes de
        # A abrir a janela dele e a gravacao so grava depois — a escrita entra
        # no meio do fechamento de A, exatamente o que o CAS dele detecta.
        real_ensure(db_)
        if threading.current_thread().name == "gravador_b":
            schema_passed.set()
            assert release_writer.wait(timeout=10)

    monkeypatch.setattr(records, "ensure_schema", early_schema)

    def close():
        try:
            outcome.append(elabs.finalize_elaboration(db_a, elaboration_id))
        except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
            errors.append(exc)

    def record_b():
        try:
            other.append(
                elabs.record_voice(
                    db_b,
                    elaboration_id,
                    "coro",
                    status=store.VOICE_RECORDED,
                    content="sintese concluida pela conexao B",
                    error_detail=None,
                    duration_ms=5,
                    source_refs=[f"conversation#{conv}"],
                    provenance={"origin_class": "relation_private"},
                    origin_relation_id=rel,
                )
            )
        except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
            errors.append(exc)

    writer_b = threading.Thread(target=record_b, name="gravador_b")
    writer_b.start()
    assert schema_passed.wait(timeout=10)  # B ja passou pela guarda do schema

    thread_a = threading.Thread(target=close, name="fechador_a")
    thread_a.start()
    assert computed_event.wait(timeout=10)  # A ja calculou com o coro ausente

    release_writer.set()  # a gravacao de B cai na janela do fechamento de A
    writer_b.join(timeout=15)
    assert not writer_b.is_alive()
    assert errors == [] and len(other) == 1

    closed: list = []
    closer_b = None
    if close_by_other:

        def close_b():
            try:
                closed.append(elabs.finalize_elaboration(db_b, elaboration_id))
            except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
                errors.append(exc)

        closer_b = threading.Thread(target=close_b, name="fechador_b")
        closer_b.start()
        closer_b.join(timeout=0.5)
        assert closer_b.is_alive(), "o fechamento de B caiu no meio do de A"
        assert closed == []

    release.set()
    thread_a.join(timeout=15)
    assert not thread_a.is_alive()
    if closer_b is not None:
        closer_b.join(timeout=15)
        assert not closer_b.is_alive()
    closed_by_other = closed[0] if close_by_other else None
    return {
        "db": db_a,
        "elaboration_id": elaboration_id,
        "computed": computed,
        "errors": errors,
        "outcome": outcome,
        "other_voice": other[0],
        "closed_by_other": closed_by_other,
    }


def test_finalize_never_downgrades_completed_close(tmp_path, monkeypatch):
    """Duas conexoes, ordem sincronizada: quem calculou ``partial`` nao
    sobrescreve o ``completed``.

    A conexao A calcula o fechamento com o coro ausente; a conexao B conclui o
    coro e tenta fechar no meio do fechamento de A. Com a guarda do banco
    durante todo o fechamento, o de B fica retido ate A entregar a guarda: A
    detecta a mudanca das vozes (CAS), recalcula pelo persistido e grava
    ``completed`` — o calculado ``partial`` nunca aterrissa — e o fechamento de
    B, que ja nasce ``completed``, registra a versao seguinte.
    """
    race = _sync_finalize_race(tmp_path, monkeypatch, close_by_other=True)
    assert race["errors"] == []
    assert race["computed"] == ["partial", "completed"]
    assert race["closed_by_other"]["status"] == "completed"

    final = race["outcome"][0]
    assert final["status"] == "completed"  # nunca regrava o resultado antigo
    stored = elabs.elaboration_result(race["db"], race["elaboration_id"])
    assert stored["status"] == "completed"
    # A guarda serializa os dois fechamentos: A recalculou pelo coro gravado
    # por B (CAS) e gravou primeiro; o fechamento de B veio depois.
    assert final["version"] == 2
    assert race["closed_by_other"]["version"] == 3


def test_finalize_reflects_voices_persisted_by_other_connection(tmp_path, monkeypatch):
    """O fechamento reflete as vozes persistidas por outra conexao.

    Sem fechamento concorrente: A calcula ``partial`` com o coro ausente, B
    grava o coro e, mesmo com a versao inalterada, o fechamento de A nao grava
    o resultado antigo — recalcula e grava ``completed``.
    """
    race = _sync_finalize_race(tmp_path, monkeypatch, close_by_other=False)
    assert race["errors"] == []
    assert race["computed"] == ["partial", "completed"]
    assert race["other_voice"]["status"] == "recorded"

    final = race["outcome"][0]
    assert final["status"] == "completed"  # derivado das vozes persistidas
    stored = elabs.elaboration_result(race["db"], race["elaboration_id"])
    assert stored["status"] == "completed"
    assert final["version"] == 2  # somente o fechamento de A foi registrado
