"""M1 — resposta em leitura consistente (status, warnings e vozes juntos).

Correcao de revisao: outra conexao pode concluir o coro entre o fechamento e a
leitura das vozes. A resposta nunca pode misturar dois estados — trazer
``status: partial`` com aviso de sintese ausente junto com as tres vozes
concluidas — e o replay nunca pode devolver um status antigo com vozes mais
recentes. Duas conexoes reais, ordem de execucao sincronizada em cada janela:

1. entre o fechamento e a resposta (`test_response_never_mixes_close_with_
   newer_voices`);
2. entre a leitura do registro e a leitura das vozes no replay
   (`test_replay_never_returns_old_status_with_newer_voices`).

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
from core.db import interiority_store as store  # noqa: E402
from engines import interiority_voices  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

_INSTANCE = "jung_m1"
_OTHER_SYNTHESIS = "sintese concluida pela conexao B"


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


def _generator_factory(voice_text=None):
    """Gerador deterministico (sem LLM); ``None`` em uma voz = ausencia."""
    calls = []

    def generator(voice, payload):
        calls.append(voice)
        if voice_text and voice in voice_text:
            return voice_text[voice]
        if voice == "coro":
            return None  # ausencia legitima: nunca fabrica sintese
        return f"{voice} sustentado pela experiencia autorizada"

    generator.calls = calls
    return generator


def _conclude_coro(db_b, rel, conv, elaboration_id):
    """A outra conexao conclui o coro e fecha a elaboracao (CAS)."""
    voice = elabs.record_voice(
        db_b,
        elaboration_id,
        "coro",
        status=store.VOICE_RECORDED,
        content=_OTHER_SYNTHESIS,
        error_detail=None,
        duration_ms=5,
        source_refs=[f"conversation#{conv}"],
        provenance={"origin_class": "relation_private"},
        origin_relation_id=rel,
    )
    closed = elabs.finalize_elaboration(db_b, elaboration_id)
    return voice, closed


def _run_in_thread(results, errors):
    def worker(circuit, **kwargs):
        try:
            results.append(circuit.elaborate(**kwargs))
        except Exception as exc:  # noqa: BLE001 — a corrida nao pode sumir
            errors.append(exc)

    return worker


def _assert_single_state(result):
    """A resposta inteira descreve um unico estado persistido."""
    status, warnings = elabs.elaboration_status(result["voices"])
    assert result["status"] == status
    assert result["warnings"] == warnings
    coro = next(v for v in result["voices"] if v["voice"] == "coro")
    assert result["synthesis"]["status"] == coro["status"]
    assert result["synthesis"]["present"] is (coro["status"] == "recorded")
    assert result["synthesis"]["reason"] == coro["error_detail"]
    assert ("synthesis_absent" in warnings) is (coro["status"] != "recorded")


def _assert_matches_persisted(db, result):
    stored = elabs.elaboration_result(db, result["elaboration_id"])
    assert stored["status"] == result["status"]
    assert stored["warnings"] == result["warnings"]
    assert stored["version"] == result["version"]


# ---------------------------------------------------------------------------
# Janela 1: entre o fechamento e a resposta
# ---------------------------------------------------------------------------


def test_response_never_mixes_close_with_newer_voices(tmp_path, monkeypatch):
    """Duas conexoes sincronizadas entre o fechamento e a leitura da resposta.

    A conexao A fecha ``partial`` com o coro ausente; antes de A descrever o
    estado, a conexao B conclui o coro e fecha ``completed``. A resposta de A
    descreve um unico estado: ``completed`` com as tres vozes concluidas —
    nunca ``partial`` com ``synthesis_absent`` junto com as tres vozes.
    """
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: corrida real
    rel = _register(db_a)
    conv = _conversation(db_a, rel)

    reading = threading.Event()
    release = threading.Event()
    results: list = []
    errors: list = []
    real_snapshot = interiority_voices.state_snapshot

    def synced_snapshot(db_arg, elaboration_id):
        if threading.current_thread().name == "fluxo_a":
            reading.set()
            assert release.wait(timeout=10)
        return real_snapshot(db_arg, elaboration_id)

    monkeypatch.setattr(interiority_voices, "state_snapshot", synced_snapshot)

    worker = _run_in_thread(results, errors)
    thread_a = threading.Thread(
        target=worker,
        name="fluxo_a",
        args=(InteriorityCircuit(db_a, voice_generator=_generator_factory()),),
        kwargs={
            "participant_user_id": "alice",
            "idempotency_key": "elab-1",
            "source_refs": [f"conversation#{conv}"],
            "relation_id": rel,
        },
    )
    thread_a.start()
    assert reading.wait(timeout=10)  # A ja fechou com o coro ausente

    row = elabs.elaboration_by_key(db_a, _INSTANCE, "elab-1")
    elaboration_id = int(row["id"])
    other_voice, closed_by_other = _conclude_coro(db_b, rel, conv, elaboration_id)
    assert other_voice["status"] == "recorded"
    assert closed_by_other["status"] == "completed"
    release.set()
    thread_a.join(timeout=15)
    assert not thread_a.is_alive()
    assert errors == []
    assert len(results) == 1

    result = results[0]
    _assert_single_state(result)
    assert result["status"] == "completed"
    assert result["warnings"] == []  # nenhum aviso de um estado anterior
    assert [v["status"] for v in result["voices"]] == ["recorded"] * 3
    coro = next(v for v in result["voices"] if v["voice"] == "coro")
    assert coro["content"] == _OTHER_SYNTHESIS
    assert result["synthesis"] == {
        "status": "recorded",
        "present": True,
        "reason": None,
    }
    _assert_matches_persisted(db_a, result)


# ---------------------------------------------------------------------------
# Janela 2: entre a leitura do registro e a leitura das vozes (replay)
# ---------------------------------------------------------------------------


def test_replay_never_returns_old_status_with_newer_voices(tmp_path, monkeypatch):
    """Duas conexoes sincronizadas entre o registro lido e as vozes lidas.

    O replay le o registro (``partial``, coro ausente) e, antes de ler as
    vozes, a conexao B conclui o coro e fecha ``completed``. A resposta do
    replay nunca devolve o status antigo com as vozes mais recentes: ela
    descreve ``completed`` com as tres vozes concluidas e nada regrava.
    """
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: corrida real
    rel = _register(db_a)
    conv = _conversation(db_a, rel)
    circuit = InteriorityCircuit(db_a, voice_generator=_generator_factory())

    # Estado anterior: canto e contracanto gravados, coro ausente (`partial`).
    first = circuit.elaborate(
        participant_user_id="alice",
        idempotency_key="elab-1",
        source_refs=[f"conversation#{conv}"],
        relation_id=rel,
    )
    assert first["status"] == "partial"
    assert first["warnings"] == ["coro_absent", "synthesis_absent"]

    reading = threading.Event()
    release = threading.Event()
    results: list = []
    errors: list = []
    real_voices_for = interiority_voices.voices_for

    def synced_voices_for(db_arg, elaboration_id):
        if threading.current_thread().name == "replay_a":
            reading.set()
            assert release.wait(timeout=10)
        return real_voices_for(db_arg, elaboration_id)

    monkeypatch.setattr(interiority_voices, "voices_for", synced_voices_for)

    worker = _run_in_thread(results, errors)
    replay_generator = _generator_factory(
        {"coro": "sintese gerada no replay — nao deve ser chamada"}
    )
    thread_a = threading.Thread(
        target=worker,
        name="replay_a",
        args=(InteriorityCircuit(db_a, voice_generator=replay_generator),),
        kwargs={
            "participant_user_id": "alice",
            "idempotency_key": "elab-1",
            "source_refs": [f"conversation#{conv}"],
            "relation_id": rel,
        },
    )
    thread_a.start()
    assert reading.wait(timeout=10)  # o replay ja leu o registro antigo

    row = elabs.elaboration_by_key(db_a, _INSTANCE, "elab-1")
    assert row["status"] == "partial"  # o registro que o replay carregou
    other_voice, closed_by_other = _conclude_coro(db_b, rel, conv, int(row["id"]))
    assert other_voice["status"] == "recorded"
    assert closed_by_other["status"] == "completed"
    release.set()
    thread_a.join(timeout=15)
    assert not thread_a.is_alive()
    assert errors == []
    assert len(results) == 1

    result = results[0]
    _assert_single_state(result)
    assert result["reused"] is True
    assert result["retried"] is False  # nenhuma voz reexecutada
    assert replay_generator.calls == []
    assert result["status"] == "completed"  # nunca o status antigo
    assert result["warnings"] == []
    assert [v["status"] for v in result["voices"]] == ["recorded"] * 3
    coro = next(v for v in result["voices"] if v["voice"] == "coro")
    assert coro["content"] == _OTHER_SYNTHESIS
    # O replay nada regravou: a versao e a do fechamento da outra conexao.
    assert result["version"] == closed_by_other["version"]
    _assert_matches_persisted(db_a, result)
