"""Suporte compartilhado dos testes de autenticacao de transporte (M2, item 4).

Concentra o que os dois arquivos de teste compartilham — o cenario offline
(SQLite temporario, sem LLM, Qdrant, rede ou producao), os helpers de
cadastro/conferencia e a fixture `scenario` — respeitando o limite do
AGENTS.md de 500 linhas por arquivo:

* `test_m2_transport_identity.py` — a fronteira fail-closed de identidade;
* `test_m2_transport_identity_claims.py` — valores de claim nunca
  persistidos nem logados.

Nao ha testes neste modulo.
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
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402
from engines.transport_identity import issue_transport_credential  # noqa: E402

_INSTANCE_A = "jung_m2_a"
_INSTANCE_B = "jung_m2_b"

_CONTENT_TABLES = (
    "interiority_experiences",
    "interiority_elaborations",
    "interiority_voices",
    "knowledge_gaps",
)


def _db(tmp_path):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "transport.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    return db


def _register(db, participant, *, instance):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status="active",
        consent_status="granted",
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


def _generator(voice, payload):
    return f"voz {voice} gerada no escopo admitido"


def _snapshot(db):
    return {
        table: int(db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in _CONTENT_TABLES
    }


def _denials(db):
    rows = db.conn.execute(
        "SELECT * FROM transport_access_events WHERE outcome = 'denied'"
        " ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def _issued(db, participant, relation, *, instance=_INSTANCE_A, **kwargs):
    return issue_transport_credential(
        db,
        agent_instance=instance,
        participant_user_id=participant,
        relation_id=relation,
        **kwargs,
    )


@pytest.fixture()
def scenario(tmp_path):
    """Duas instancias no MESMO banco: alice nas duas, carol so na A."""
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    circuit_a = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)
    return {
        "db": db,
        "rel_a": rel_a,
        "rel_b": rel_b,
        "rel_carol": rel_carol,
        "conv_a": conv_a,
        "circuit_a": circuit_a,
    }
