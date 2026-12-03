"""M1 — `ensure_finalized` com uma unica tentativa (`attempts=1`).

Correcao de revisao: o estado e relido e re-verificado **apos** cada chamada a
`finalize_elaboration`, inclusive apos a ultima. O fechamento que concluiu a
gravacao e sucesso — nunca `elaboration_cas_conflict`, nem quando nao resta
tentativa — e o conflito so e declarado quando a releitura ainda mostra
registro e vozes divergentes (sem convergencia).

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

import pytest  # noqa: E402
from core.database import HybridDatabaseManager  # noqa: E402
from core.db import interiority_elaborations as elabs  # noqa: E402
from core.db import interiority_store as store  # noqa: E402

_INSTANCE = "jung_m1"
_OTHER_SYNTHESIS = "sintese concluida pela conexao B"


def _db(tmp_path):
    """Banco real: schema completo, mesmo padrao dos demais testes M1."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "finalize.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE
    db._init_sqlite_schema()
    return db


def _create(db, key="elab-1"):
    return elabs.create_elaboration(
        db,
        agent_instance=_INSTANCE,
        user_id="alice",
        origin_relation_id=None,
        origin_class="relation_private",
        idempotency_key=key,
        experience_id=None,
        gap_id=None,
        source_refs=["conversation#1"],
    )


def _record(db, elaboration_id, voice, content):
    return elabs.record_voice(
        db,
        elaboration_id,
        voice,
        status=store.VOICE_RECORDED,
        content=content,
        error_detail=None,
        duration_ms=5,
        source_refs=["conversation#1"],
        provenance={"origin_class": "relation_private"},
    )


def test_single_attempt_converges_after_last_voice_written_before_close(tmp_path):
    """`attempts=1`: rele apos a ultima tentativa — sucesso nunca vira conflito.

    A conexao B grava a ultima voz e e interrompida antes do fechamento; a
    conexao A converge com uma unica tentativa. Antes da correcao, o
    `finalize_elaboration` que concluia a gravacao era seguido de
    `elaboration_cas_conflict` — aqui o estado relido apos a tentativa devolve
    registro e vozes descritos um pelo outro.
    """
    db_a = _db(tmp_path)
    db_b = _db(tmp_path)  # segunda conexao no mesmo banco: janela real
    elaboration_id = int(_create(db_a)["id"])
    _record(db_a, elaboration_id, "canto", "canto persistido")
    _record(db_a, elaboration_id, "contracanto", "contracanto persistido")
    # A conexao B grava a ultima voz e nao chega ao fechamento.
    other = _record(db_b, elaboration_id, "coro", _OTHER_SYNTHESIS)
    assert other["status"] == store.VOICE_RECORDED

    row, voices = elabs.ensure_finalized(db_a, elaboration_id, attempts=1)

    assert row["status"] == store.ELABORATION_COMPLETED
    assert row["warnings"] == []
    assert [v["status"] for v in voices] == [store.VOICE_RECORDED] * 3
    assert row["version"] == 2  # create=1, fechamento convergente=2
    stored = elabs.elaboration_result(db_a, elaboration_id)
    assert stored["status"] == store.ELABORATION_COMPLETED  # descreve as vozes
    assert stored["version"] == row["version"]


def test_conflict_declared_when_state_never_converges(tmp_path, monkeypatch):
    """Sem convergencia, `attempts=1` declara o conflito — nunca sucesso.

    O fechamento nao conclui a gravacao (CAS esgotado por gravacoes
    concorrentes) e a releitura ainda mostra registro e vozes divergentes:
    `elaboration_cas_conflict` e declarado, com o registro intocado.
    """
    db_a = _db(tmp_path)
    elaboration_id = int(_create(db_a)["id"])
    _record(db_a, elaboration_id, "canto", "canto persistido")
    # Registro `running` com a voz gravada: estado divergente.

    def exhausted(*_args, **_kwargs):
        raise ValueError(f"elaboration_cas_conflict:{elaboration_id}")

    monkeypatch.setattr(elabs, "finalize_elaboration", exhausted)

    with pytest.raises(ValueError, match="elaboration_cas_conflict"):
        elabs.ensure_finalized(db_a, elaboration_id, attempts=1)

    stored = elabs.elaboration_result(db_a, elaboration_id)
    assert stored["status"] == store.ELABORATION_RUNNING  # nada foi gravado
