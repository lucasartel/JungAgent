"""M2, item 5 — agregado global de estatisticas auditavel por instancia.

O agregado de observabilidade da fila (`processing_queue.stats`) e o seu
espelho de indexacao (`knowledge_unit_index_stats`) eram contagens GLOBAIS
(`GROUP BY status` sem escopo de instancia): cruzavam instancias e contavam
linhas legadas sem carimbo de instancia. Este corte isola o agregado por
instancia (escopo validado no servidor — o `agent_instance` do chamador vale
como pedido e um pedido que contradiz o vinculo confiavel e recusado; linhas
legadas nunca entram na conta)
e entrega o envelope auditavel `stats_report` /
`knowledge_unit_index_stats_report` — somente metadados, nunca `payload_json`,
`dedupe_key` ou `last_error` (campos que podem carregar texto privado).
Sem contexto de participante, as chamadas usam a interface interna
PRIVILEGIADA (`internal_stats` / `knowledge_unit_index_internal_stats`),
separada da interface de participante — que exige identidade, recusa sem ela
e so concede o total ao admin da identidade administrativa confiavel do
servidor.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import json
import logging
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
from core.db import knowledge_unit_index as kui  # noqa: E402
from core.db import processing_queue as pq  # noqa: E402

_INSTANCE_A = "jung_agg_a"
_INSTANCE_B = "jung_agg_b"
_INSTANCE_C = "jung_agg_c"
_QUEUE = "q_agg"
_ADMIN = "admin-agg-1"

# Sentinelas: texto privado em payload/dedupe_key/search_text jamais aparece
# em nenhuma saida do agregado — qualquer cruzamento e falha de teste.
MARK_A = "SEGREDO_DA_INSTANCIA_A_NO_PAYLOAD"
MARK_B = "SEGREDO_DA_INSTANCIA_B_NO_PAYLOAD"
MARK_LEGACY = "SEGREDO_LEGADO_SEM_CARIMBO_DE_INSTANCIA"
MARK_INDEX = "SEGREDO_DA_PROJECAO_DE_INDEXACAO"


def _db(tmp_path, name="agg.db", instance=_INSTANCE_A):
    """Banco real com schema completo e instancia fixa (caso de tenancy)."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / name), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = instance
    db._init_sqlite_schema()
    return db


def _enqueue(db, dedupe_key, *, instance=None, payload=None, queue_kind=_QUEUE):
    return pq.enqueue(
        db,
        queue_kind=queue_kind,
        dedupe_key=dedupe_key,
        payload=payload or {},
        agent_instance=instance,
    )


def _legacy_row(conn, dedupe_key, payload_text):
    """Linha legada sem carimbo de instancia (quarentena, nunca conta)."""
    conn.execute(
        """
        INSERT INTO processing_queue (
            queue_kind, dedupe_key, payload_json, status, retry_attempts,
            max_attempts, next_at, last_error, org_id, agent_instance,
            ownership_class, origin_class, origin_relation_id,
            created_at, updated_at
        ) VALUES (?, ?, ?, 'pending', 0, 5, NULL, NULL, NULL, NULL,
                  'instance_global', 'legacy_unscoped', NULL,
                  '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')
        """,
        (_QUEUE, dedupe_key, json.dumps({"note": payload_text})),
    )
    conn.commit()


def _no_sentinels(payload):
    dump = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    for marker in (MARK_A, MARK_B, MARK_LEGACY, MARK_INDEX):
        assert marker not in dump
    return dump


# ---------------------------------------------------------------------------
# Isolamento por instancia (o agregado nunca cruza instancias)
# ---------------------------------------------------------------------------


def test_stats_count_only_the_requested_instance(tmp_path):
    db = _db(tmp_path)
    db_b = _db(tmp_path, name="agg.db", instance=_INSTANCE_B)
    # Duas instancias sobre o MESMO banco e a mesma fila (caso mais duro).
    _enqueue(db, "a1", payload={"note": MARK_A})
    _enqueue(db, "a2", payload={"note": MARK_A})
    _enqueue(db, "b1", instance=_INSTANCE_B, payload={"note": MARK_B})

    # Cada chamada server-side so enxerga a instancia do PROPRIO vinculo
    # (interface interna privilegiada; sem contexto de participante).
    assert pq.internal_stats(db, _QUEUE) == {"pending": 2}
    assert pq.internal_stats(db_b, _QUEUE) == {"pending": 1}
    # Sem recorte de fila: mesma separacao por instancia.
    assert pq.internal_stats(db) == {"pending": 2}
    assert pq.internal_stats(db_b) == {"pending": 1}


def test_instance_claim_of_another_instance_is_refused(tmp_path):
    """Vinculo A + pedido B: recusa seca em todas as superficies do agregado.

    O claim nunca escolhe o tenancy — mesmo com a instancia B existindo e
    tendo linhas no mesmo banco, a consulta e recusada antes de qualquer
    contagem (``agent_instance_authentication_mismatch``).
    """
    db = _db(tmp_path)
    _enqueue(db, "a1", payload={"note": MARK_A})
    _enqueue(db, "b1", instance=_INSTANCE_B, payload={"note": MARK_B})
    _seed_index(db, 1, _INSTANCE_B, MARK_INDEX)

    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, agent_instance=_INSTANCE_B)
    assert str(exc.value) == "agent_instance_authentication_mismatch"

    report = pq.stats_report(db, _QUEUE, agent_instance=_INSTANCE_B)
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == "agent_instance_authentication_mismatch"
    assert report["agent_instance"] is None
    assert "counts" not in report
    assert "legacy_unscoped" not in report

    with pytest.raises(ValueError) as exc:
        db.knowledge_unit_index_stats(agent_instance=_INSTANCE_B)
    assert str(exc.value) == "agent_instance_authentication_mismatch"

    mirror = db.knowledge_unit_index_stats_report(agent_instance=_INSTANCE_B)
    assert mirror["available"] is False
    assert mirror["scope"] == "refused"
    assert mirror["reason"] == "agent_instance_authentication_mismatch"
    assert mirror["agent_instance"] is None
    assert "counts" not in mirror
    assert "projected" not in mirror
    _no_sentinels(report)
    _no_sentinels(mirror)


def test_report_declares_scope_and_never_carries_private_text(tmp_path):
    db = _db(tmp_path)
    _enqueue(db, "dedupe-secreto-a", payload={"note": MARK_A})
    _enqueue(db, "b1", instance=_INSTANCE_B, payload={"note": MARK_B})

    report = pq.internal_stats_report(db, _QUEUE)
    assert report["available"] is True
    assert report["aggregate_key"] == "processing_queue_stats"
    assert report["agent_instance"] == _INSTANCE_A
    assert report["queue_kind"] == _QUEUE
    assert report["scope"] == "instance"
    assert report["counts"] == {"pending": 1}
    assert report["counts_total"] == 1
    assert report["legacy_unscoped"] is None
    assert report["text_free"] is True
    assert report["captured_at"]

    other = pq.internal_stats_report(_db(tmp_path, name="agg.db", instance=_INSTANCE_B), _QUEUE)
    assert other["counts"] == {"pending": 1}
    assert other["agent_instance"] == _INSTANCE_B

    # Vazamento negativo: so contagens; nenhum texto privado, nenhum dedupe.
    dump = _no_sentinels(report)
    assert _no_sentinels(other)
    assert "dedupe-secreto-a" not in dump


def test_report_of_an_empty_instance_stays_empty(tmp_path):
    db = _db(tmp_path)
    _enqueue(db, "a1", payload={"note": MARK_A})
    _enqueue(db, "b1", instance=_INSTANCE_B, payload={"note": MARK_B})

    report = pq.internal_stats_report(_db(tmp_path, name="agg.db", instance=_INSTANCE_C), _QUEUE)
    assert report["available"] is True
    assert report["counts"] == {}
    assert report["counts_total"] == 0
    assert report["legacy_unscoped"] is None
    _no_sentinels(report)


# ---------------------------------------------------------------------------
# Registros legados (sem carimbo de instancia) em quarentena
# ---------------------------------------------------------------------------


def test_legacy_rows_never_enter_counts_and_are_never_exposed(tmp_path):
    db = _db(tmp_path)
    db_b = _db(tmp_path, name="agg.db", instance=_INSTANCE_B)
    _enqueue(db, "a1", payload={"note": MARK_A})
    _enqueue(db, "b1", instance=_INSTANCE_B, payload={"note": MARK_B})
    _legacy_row(db.conn, "legada-1", MARK_LEGACY)

    # Nenhuma instancia herda a linha legada (fail-closed).
    assert pq.internal_stats(db, _QUEUE) == {"pending": 1}
    assert pq.internal_stats(db_b, _QUEUE) == {"pending": 1}

    report = pq.internal_stats_report(db, _QUEUE)
    assert report["counts"] == {"pending": 1}
    assert report["counts_total"] == 1
    # A contagem GLOBAL de legado nao e exposta a NENHUM escopo por
    # instancia — nem ao interno privilegiado.
    assert report["legacy_unscoped"] is None
    _no_sentinels(report)


def test_legacy_unscoped_is_never_exposed_in_shared_database(tmp_path, monkeypatch):
    """Banco compartilhado por A e B: a contagem global de legado (que
    incluiria legado pre-tenancy de OUTRAS instancias) nao chega a nenhum
    operador vinculado a apenas uma instancia — interno ou admin — e nunca
    entra em nenhuma conta.
    """
    import instance_config

    db = _db(tmp_path)
    db_b = _db(tmp_path, name="agg.db", instance=_INSTANCE_B)
    _enqueue(db, "a1", payload={"note": MARK_A})
    _enqueue(db, "b1", instance=_INSTANCE_B, payload={"note": MARK_B})
    _legacy_row(db.conn, "legada-de-a", MARK_LEGACY)
    _legacy_row(db.conn, "legada-de-b", MARK_LEGACY)
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)

    for report in (
        pq.internal_stats_report(db, _QUEUE),
        pq.internal_stats_report(db_b, _QUEUE),
        pq.stats_report(db, _QUEUE, participant_user_id=_ADMIN),
        pq.stats_report(db_b, _QUEUE, participant_user_id=_ADMIN),
    ):
        assert report["available"] is True
        assert report["legacy_unscoped"] is None
        assert report["counts_total"] == 1
        assert report["counts"] == {"pending": 1}
        _no_sentinels(report)

    assert pq.internal_stats(db, _QUEUE) == {"pending": 1}
    assert pq.internal_stats(db_b, _QUEUE) == {"pending": 1}


# ---------------------------------------------------------------------------
# Falhas e schema legado: observaveis, sem ampliar acesso
# ---------------------------------------------------------------------------


def test_legacy_schema_without_instance_column_fails_closed(tmp_path):
    """Banco anterior ao carimbo de instancia: nunca responde contagem global."""
    db = _db(tmp_path, name="legacy.db")
    db.conn.execute("DROP TABLE processing_queue")
    db.conn.execute(
        """
        CREATE TABLE processing_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            queue_kind TEXT NOT NULL,
            dedupe_key TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            retry_attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_at TEXT,
            last_error TEXT,
            org_id TEXT,
            ownership_class TEXT NOT NULL DEFAULT 'instance_global',
            origin_class TEXT,
            origin_relation_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(queue_kind, dedupe_key)
        )
        """
    )
    db.conn.execute(
        """
        INSERT INTO processing_queue (
            queue_kind, dedupe_key, payload_json, created_at, updated_at
        ) VALUES (?, 'legada', ?, '2026-12-01T00:00:00+00:00',
                  '2026-12-01T00:00:00+00:00')
        """,
        (_QUEUE, json.dumps({"note": MARK_LEGACY})),
    )
    db.conn.commit()

    report = pq.internal_stats_report(db, _QUEUE)
    assert report["available"] is False
    assert report["reason"] == "instance_scope_column_missing"
    assert "counts" not in report
    _no_sentinels(report)

    # A superficie compativel propaga a falha — nunca degrada para global.
    with pytest.raises(sqlite3.OperationalError):
        pq.internal_stats(db, _QUEUE)


def test_query_failure_is_observable_and_never_falls_back_to_global(tmp_path):
    class _BrokenConn:
        in_transaction = False

        def cursor(self):
            raise RuntimeError("conexao indisponivel")

    class _BrokenDB:
        agent_instance = _INSTANCE_A
        conn = _BrokenConn()
        _lock = threading.Lock()

    report = pq.internal_stats_report(_BrokenDB(), _QUEUE)
    assert report["available"] is False
    assert report["reason"] == "queue_stats_query_failed"
    assert "counts" not in report
    assert report["agent_instance"] == _INSTANCE_A


# ---------------------------------------------------------------------------
# Espelho de indexacao: mesma garantia por instancia
# ---------------------------------------------------------------------------


def _seed_index(db, unit_id, instance, search_marker):
    kui.ensure_schema(db)
    db.conn.execute(
        """
        INSERT INTO knowledge_unit_index (
            id, agent_instance, unit_key, content_version, ownership_class,
            origin_relation_id, search_text, indexed_at
        ) VALUES (?, ?, ?, 1, 'instance_global', NULL, ?, ?)
        """,
        (unit_id, instance, f"unit-{unit_id}", search_marker,
         "2026-12-01T00:00:00+00:00"),
    )
    db.conn.commit()


def test_knowledge_unit_index_stats_are_scoped_per_instance(tmp_path):
    db = _db(tmp_path)
    _seed_index(db, 1, _INSTANCE_A, MARK_INDEX)
    _seed_index(db, 2, _INSTANCE_A, MARK_INDEX)
    _seed_index(db, 3, _INSTANCE_B, MARK_INDEX)
    _enqueue(db, "ia1", queue_kind=kui.QUEUE_KNOWLEDGE_UNIT_INDEX)
    _enqueue(db, "ib1", instance=_INSTANCE_B, queue_kind=kui.QUEUE_KNOWLEDGE_UNIT_INDEX)

    stats = db.knowledge_unit_index_internal_stats()
    assert stats["projected"] == 2
    assert stats == {"projected": 2, "pending": 1}

    db_b = _db(tmp_path, name="agg.db", instance=_INSTANCE_B)
    other = db_b.knowledge_unit_index_internal_stats()
    assert other == {"projected": 1, "pending": 1}

    # Instancia sem material: agregado vazio, nunca o dos vizinhos.
    empty = _db(tmp_path, name="agg.db", instance=_INSTANCE_C).knowledge_unit_index_internal_stats()
    assert empty == {"projected": 0}


def test_knowledge_unit_index_report_is_auditable_and_text_free(tmp_path):
    db = _db(tmp_path)
    _seed_index(db, 1, _INSTANCE_A, MARK_INDEX)
    _enqueue(db, "ia1", queue_kind=kui.QUEUE_KNOWLEDGE_UNIT_INDEX)

    report = db.knowledge_unit_index_internal_stats_report()
    assert report["available"] is True
    assert report["aggregate_key"] == "knowledge_unit_index_stats"
    assert report["agent_instance"] == _INSTANCE_A
    assert report["queue_kind"] == kui.QUEUE_KNOWLEDGE_UNIT_INDEX
    assert report["scope"] == "instance"
    assert report["projected"] == 1
    assert report["counts"] == {"pending": 1}
    assert report["counts_total"] == 1
    assert report["legacy_unscoped"] is None
    assert report["text_free"] is True

    other = _db(tmp_path, name="agg.db", instance=_INSTANCE_C).knowledge_unit_index_internal_stats_report()
    assert other["available"] is True
    assert other["projected"] == 0
    assert other["counts"] == {}
    _no_sentinels(report)
    _no_sentinels(other)


def test_knowledge_unit_index_report_fails_closed_on_broken_read(tmp_path):
    db = _db(tmp_path)
    _seed_index(db, 1, _INSTANCE_A, MARK_INDEX)

    class _BrokenCursor:
        def execute(self, *args, **kwargs):
            raise RuntimeError("leitura interrompida")

    class _BrokenConn:
        in_transaction = False

        def cursor(self):
            return _BrokenCursor()

    original = db.conn
    db.conn = _BrokenConn()
    try:
        report = db.knowledge_unit_index_internal_stats_report()
    finally:
        db.conn = original

    assert report["available"] is False
    assert report["reason"] == "queue_stats_query_failed"
    assert "counts" not in report
    assert "projected" not in report
    _no_sentinels(report)


# ---------------------------------------------------------------------------
# Reason/log sem texto privado: so motivos estaveis de uma lista permitida
# ---------------------------------------------------------------------------


def test_resolver_errors_with_private_text_never_reach_reason_or_logs(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)

    def _boom(*args, **kwargs):
        raise ValueError(f"falha com {MARK_A}")

    monkeypatch.setattr(pq, "resolve_stats_scope", _boom)
    with caplog.at_level(logging.WARNING):
        report = pq.stats_report(db, _QUEUE, participant_user_id="participante_a")
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == "queue_stats_query_failed"
    _no_sentinels(report)
    assert MARK_A not in caplog.text

    monkeypatch.setattr(kui, "resolve_stats_scope", _boom)
    with caplog.at_level(logging.WARNING):
        index = db.knowledge_unit_index_stats_report(
            participant_user_id="participante_a"
        )
    assert index["available"] is False
    assert index["scope"] == "refused"
    assert index["reason"] == "queue_stats_query_failed"
    _no_sentinels(index)
    assert MARK_A not in caplog.text


def test_eligibility_sentinel_never_echoes_db_text(tmp_path, caplog):
    db = _db(tmp_path)
    relation = db.register_agent_relation(
        agent_instance=_INSTANCE_A,
        participant_user_id="participante_e",
        status="active",
        consent_status="revoked",
    )
    # Valor PRIVADO gravado direto na linha do banco (dado invalido que a
    # API de cadastro nem aceita): o sufixo da sentinela ecoa esse valor.
    db.conn.execute(
        "UPDATE agent_relations SET consent_status = ? WHERE relation_id = ?",
        (f"revoked {MARK_A}", relation),
    )
    db.conn.commit()

    # Sentinela de elegibilidade com valor PRIVADO gravado no banco: a base
    # estavel preserva a sentinela autorizada e o sufixo derivado da linha
    # (status/consentimento) nunca aparece em ``reason`` nem no log.
    with caplog.at_level(logging.WARNING):
        report = pq.stats_report(
            db, _QUEUE, participant_user_id="participante_e", relation_id=relation
        )
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == "relation_not_eligible"
    _no_sentinels(report)
    assert MARK_A not in caplog.text


def test_index_projection_failure_with_db_text_falls_back(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    _seed_index(db, 1, _INSTANCE_A, MARK_INDEX)

    def _healthy(*args, **kwargs):
        return {
            "aggregate_key": "knowledge_unit_index_stats",
            "agent_instance": _INSTANCE_A,
            "queue_kind": kui.QUEUE_KNOWLEDGE_UNIT_INDEX,
            "scope": "instance",
            "available": True,
            "counts": {},
        }

    class _BrokenCursor:
        def execute(self, *args, **kwargs):
            raise ValueError(f"leitura com {MARK_INDEX}")

    class _BrokenConn:
        in_transaction = False

        def cursor(self):
            return _BrokenCursor()

    monkeypatch.setattr(kui, "stats_report_for_scope", _healthy)
    original = db.conn
    db.conn = _BrokenConn()
    try:
        with caplog.at_level(logging.WARNING):
            report = kui.knowledge_unit_index_report_for_scope(
                db, kui.AggregateStatsScope(agent_instance=_INSTANCE_A)
            )
    finally:
        db.conn = original

    assert report["available"] is False
    assert report["reason"] == "index_stats_query_failed"
    assert "counts" not in report
    _no_sentinels(report)
    assert MARK_INDEX not in caplog.text
