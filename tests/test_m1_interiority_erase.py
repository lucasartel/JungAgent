"""M1 — revogacao por Relation alcanca o circuito de interioridade.

Complemento de cobertura da garantia de revogacao/exclusao (contrato M0,
Secao 7): experiencias, elaboracoes, vozes e eventos do circuito sao
registros sob responsabilidade do JungAgent e o expurgo verificavel
(`core/db/erase.py`) os alcanca campo a campo, com a Relation vizinha intacta.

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
from core.db.erase import erase_relation, verify_relation_erase  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402

_INSTANCE = "jung_m1"


def _db(tmp_path, name="erase.db"):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / name), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE
    db._init_sqlite_schema()
    return db


def _register(db, participant):
    return db.register_agent_relation(
        agent_instance=_INSTANCE,
        participant_user_id=participant,
        status="active",
        consent_status="granted",
    )


def _conversation(db, rel, *, user):
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user, user, "pergunta", "resposta", rel, _INSTANCE),
    )
    db.conn.commit()
    return int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _generator(voice, payload):
    return f"voz {voice} gerada a partir do material privado da Relation"


def _circuit_rows(circuit, *, user, rel, conv, key):
    """Experiencia admitida + elaboracao completa para uma Relation."""
    exp = circuit.intake_experience(
        participant_user_id=user,
        content=f"conteudo privado de {user}",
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
        subject=f"assunto privado de {user}",
    )
    return exp, elab


def test_revocation_erases_circuit_records_and_keeps_other_relations(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice")
    rel_b = _register(db, "bob")
    conv_a = _conversation(db, rel_a, user="alice")
    conv_b = _conversation(db, rel_b, user="bob")
    circuit = InteriorityCircuit(db, voice_generator=_generator)

    exp_a, elab_a = _circuit_rows(circuit, user="alice", rel=rel_a, conv=conv_a, key="a")
    exp_b, elab_b = _circuit_rows(circuit, user="bob", rel=rel_b, conv=conv_b, key="b")

    counts = erase_relation(db.conn, rel_a)
    assert counts.get("interiority_experiences", 0) >= 1
    assert counts.get("interiority_elaborations", 0) >= 1
    assert counts.get("interiority_voices", 0) >= 1
    assert counts.get("interiority_experience_events", 0) >= 1
    assert verify_relation_erase(db.conn, rel_a) == {}

    # Experiencia: conteudo, ancoras, estado e motivo redigidos.
    row = db.conn.execute(
        "SELECT * FROM interiority_experiences WHERE id = ?",
        (exp_a["experience_id"],),
    ).fetchone()
    assert row["content"] == ""
    assert row["source_refs_json"] == ""
    assert row["anchor_support_json"] == ""
    assert row["lifecycle_state"] == ""
    assert row["refusal_reason"] is None

    # Elaboracao: warnings redigidos; vozes derivadas alcancadas via pai.
    elab_row = db.conn.execute(
        "SELECT * FROM interiority_elaborations WHERE id = ?",
        (elab_a["elaboration_id"],),
    ).fetchone()
    assert elab_row["warnings_json"] == ""
    # Assunto do pedido (vinculado a chave) tambem e conteudo privado.
    assert elab_row["subject"] == ""
    # Vereditos de ancora e motivo de recusa tambem sao conteudo privado.
    assert elab_row["anchor_support_json"] == ""
    assert elab_row["refusal_reason"] is None
    voices = elabs.voices_for(db, elab_a["elaboration_id"])
    assert voices
    for voice in voices:
        assert voice["content"] is None
        assert voice["error_detail"] is None
        assert voice["duration_ms"] is None
        assert voice["source_refs"] == []

    # Eventos de ciclo de vida derivados: carimbo proprio de Relation,
    # alcancados diretamente pelo expurgo.
    events = db.conn.execute(
        "SELECT * FROM interiority_experience_events WHERE experience_id = ?",
        (exp_a["experience_id"],),
    ).fetchall()
    assert events
    for event in events:
        assert event["to_state"] == ""
        assert event["from_state"] is None
        assert event["reason"] is None

    # Relation B intacta: nada alem da Relation alvo foi tocado.
    row_b = db.conn.execute(
        "SELECT * FROM interiority_experiences WHERE id = ?",
        (exp_b["experience_id"],),
    ).fetchone()
    assert row_b["content"] == "conteudo privado de bob"
    assert row_b["lifecycle_state"] == "admitted"
    elab_b_row = db.conn.execute(
        "SELECT warnings_json, subject FROM interiority_elaborations WHERE id = ?",
        (elab_b["elaboration_id"],),
    ).fetchone()
    assert elab_b_row["warnings_json"] == "[]"
    assert elab_b_row["subject"] == "assunto privado de bob"
    voices_b = elabs.voices_for(db, elab_b["elaboration_id"])
    assert all(voice["content"] for voice in voices_b)
