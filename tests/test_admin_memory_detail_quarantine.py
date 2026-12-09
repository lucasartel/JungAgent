"""L1 — a leitura administrativa obedece o marcador de quarentena.

Uma lacuna recusada pela admissao (F-5a..c) tem ``origin_quarantined = 1``.
A rota admin de detalhe de memoria precisava servir o material pessoal com
escopo preservado (C12c6) e, ao mesmo tempo, **não** devolver o que esta em
quarentena — o marcador vale para todos os leitores.
"""
import os
import sqlite3
import sys
import threading
from pathlib import Path
import types

# O conftest stuba `fastapi` sem atributos; este modulo importa HTTPException.
if "fastapi" not in sys.modules:
    sys.modules["fastapi"] = types.ModuleType("fastapi")
_fastapi = sys.modules["fastapi"]
if not hasattr(_fastapi, "HTTPException"):
    class _HTTPException(Exception):
        def __init__(self, status_code=500, detail=""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    _fastapi.HTTPException = _HTTPException

# `core/__init__` importa `core.embeddings` (`from openai import OpenAI`).
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = types.ModuleType("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

import importlib.util  # noqa: E402

from core.database import HybridDatabaseManager  # noqa: E402

# Carga ISOLADA: importar o pacote `admin_web.routes` puxaria
# `admin_core_routes` (e o resto das rotas) com atributos de fastapi que o
# stub do conftest nao fornece.
_spec = importlib.util.spec_from_file_location(
    "research_lab_memory_under_test",
    Path(__file__).resolve().parents[1]
    / "admin_web" / "routes" / "research_lab_memory.py",
)
_module = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_module)
_fetch_user_memory_detail = _module._fetch_user_memory_detail
_build_memory_metrics_payload = _module._build_memory_metrics_payload

# A rota usa `instance_config.AGENT_INSTANCE` no escopo; os dados
# precisam estar na MESMA instancia senao a clausula os exclui.
_INSTANCE = os.environ["AGENT_INSTANCE"]
_USER = os.environ["ADMIN_USER_ID"]

_INSERT = """
    INSERT INTO knowledge_gaps (
        user_id, agent_instance, ownership_class, origin_class, topic, the_gap,
        importance_score, status, source_kind, dedup_key, observation_count,
        last_observed_at, origin_quarantined
    ) VALUES (?, ?, 'instance_global', 'instance_global', ?, ?, 0.9,
              'open', 'world', ?, 1, '2026-11-01T00:00:00', ?)
"""


def _db():
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:")
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE
    db._init_sqlite_schema()
    # A rota devolve 404 se o usuario nao existe; o dono dos dados precisa
    # estar registrado para o escopo pessoal (C12c6) ser exercitado.
    db.conn.execute(
        "INSERT INTO users (user_id, user_name) VALUES (?, 'Admin')",
        (_USER,),
    )
    db.conn.commit()
    return db


def test_quarantined_gap_is_not_served_by_admin_route():
    """Lacuna em quarentena nao aparece; a normal continua aparecendo."""
    db = _db()
    db.conn.execute(
        _INSERT, (_USER, _INSTANCE, "topico-visivel", "pergunta visivel", "k1", 0)
    )
    db.conn.execute(
        _INSERT, (_USER, _INSTANCE, "topico-oculto", "pergunta oculta", "k2", 1)
    )
    db.conn.commit()

    detail = _fetch_user_memory_detail(db, _USER)
    topics = {row["topic"] for row in (detail.get("knowledge_gaps") or [])}

    assert "topico-visivel" in topics, topics
    assert "topico-oculto" not in topics, topics


def test_admin_route_still_serves_open_unquarantined_gaps(db=None):
    """Controle: o filtro nao derruba a rota — continua servindo o legitimo."""
    database = _db()
    database.conn.execute(
        _INSERT, (_USER, _INSTANCE, "unico-topico", "pergunta", "k3", 0)
    )
    database.conn.commit()

    detail = _fetch_user_memory_detail(database, _USER)
    gaps = detail.get("knowledge_gaps") or []
    assert len(gaps) == 1
    assert gaps[0]["topic"] == "unico-topico"
    assert gaps[0]["status"] == "open"


def test_admin_metrics_only_count_conversations_from_bound_instance():
    database = _db()
    database.conn.execute("INSERT INTO users (user_id, user_name) VALUES ('other', 'Other')")
    relation_id = database.register_agent_relation(
        agent_instance=_INSTANCE, participant_user_id=_USER, consent_status="granted"
    )
    database.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES (?, 'Admin', ?, ?, '2026-11-01', 'same', 'same')",
        (_USER, _INSTANCE, relation_id),
    )
    database.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, timestamp, user_input, ai_response) VALUES (?, 'Admin', ?, '2026-11-02', 'unscoped', 'unscoped')",
        (_USER, _INSTANCE),
    )
    database.conn.execute(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response) VALUES ('other', 'Other', 'another_instance', 'other-rel', '2026-11-02', 'other', 'other')"
    )
    database.conn.commit()

    metrics = _build_memory_metrics_payload(database, admin={"role": "master"})
    rows = {row["user_id"]: row for row in metrics["users"]}
    assert _USER in rows
    assert rows[_USER]["conversation_count"] == 1
    assert "other" not in rows


def test_recent_conversation_metrics_fail_closed_and_isolate_org_admins():
    database = _db()
    database.conn.executescript(
        """
        CREATE TABLE user_organization_mapping (
            user_id TEXT, org_id TEXT, status TEXT
        );
        INSERT INTO users (user_id, user_name) VALUES ('org-a-user', 'Org A');
        INSERT INTO users (user_id, user_name) VALUES ('org-b-user', 'Org B');
        INSERT INTO user_organization_mapping VALUES ('org-a-user', 'org_a', 'active');
        INSERT INTO user_organization_mapping VALUES ('org-b-user', 'org_b', 'active');
        INSERT INTO conversations
            (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response)
            VALUES ('org-a-user', 'Org A', 'test_jung_ci', 'rel-a', datetime('now'), 'a', 'a');
        INSERT INTO conversations
            (user_id, user_name, agent_instance, relation_id, timestamp, user_input, ai_response)
            VALUES ('org-b-user', 'Org B', 'test_jung_ci', 'rel-b', datetime('now'), 'b', 'b');
        """
    )
    database.conn.commit()

    assert _build_memory_metrics_payload(database, admin=None)["overview"]["recent_conversations_30d"] == 0
    assert _build_memory_metrics_payload(
        database, admin={"role": "org_admin", "org_id": "org_a"}
    )["overview"]["recent_conversations_30d"] == 1
    assert _build_memory_metrics_payload(
        database, admin={"role": "org_admin", "org_id": "org_b"}
    )["overview"]["recent_conversations_30d"] == 1


def test_semantic_memories_are_not_read_without_resolved_relation():
    database = _db()
    database.conn.execute("INSERT INTO users (user_id, user_name) VALUES ('unbound', 'Unbound')")
    database.conn.commit()

    class FakeMem0:
        calls = []

        def get_all_memories(self, user_id, **kwargs):
            self.calls.append((user_id, kwargs))
            return [{"memory": "should not be read"}]

    database.mem0 = FakeMem0()
    detail = _fetch_user_memory_detail(database, "unbound")
    assert database.mem0.calls == []
    assert detail["mem0"]["memories"] == []
    assert detail["mem0"]["error"] == "relation_scope_required_for_semantic_memory"


def test_semantic_memories_use_only_the_resolved_relation_namespace():
    database = _db()
    database.conn.execute("INSERT INTO users (user_id, user_name) VALUES ('bound', 'Bound')")
    database.conn.commit()
    relation_id = database.register_agent_relation(
        agent_instance=_INSTANCE, participant_user_id="bound", consent_status="granted"
    )

    class FakeMem0:
        calls = []

        def get_all_memories(self, user_id, **kwargs):
            self.calls.append((user_id, kwargs))
            return [{"memory": "same relation"}]

    database.mem0 = FakeMem0()
    detail = _fetch_user_memory_detail(database, "bound")
    assert database.mem0.calls == [("bound", {"relation_id": relation_id})]
    assert detail["mem0"]["memories"] == [{"memory": "same relation"}]
