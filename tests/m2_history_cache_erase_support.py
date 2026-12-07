"""Helpers offline compartilhados dos testes de exclusao do cache do mem0 (M2).

Mesmos fixtures dos testes do corte: SQLite temporario com o schema real do
mem0 (``history``/``messages``) e marcador de criacao da instancia, diretorios
de cache fixados e contagem direta de conferencia. Sem mem0, Qdrant, rede ou
producao.
"""
import os
import sqlite3
import sys

# `core/__init__` importa `core.embeddings` (`from openai import OpenAI`);
# o stub do conftest nao traz o atributo. Mesmo padrao dos demais testes.
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from mem0_memory_adapter import history_cache_attest  # noqa: E402

INSTANCE_A = "jung_cache_a"
INSTANCE_B = "jung_cache_b"

MARK_MEMORY = "SEGREDO_DE_MEMORIA_DO_CACHE"
MARK_MESSAGE = "SEGREDO_DE_MENSAGEM_DO_CACHE"

_SCHEMA_SQL = (
    (
        "CREATE TABLE history (id TEXT PRIMARY KEY, memory_id TEXT,"
        " old_memory TEXT, new_memory TEXT, event TEXT, created_at DATETIME,"
        " updated_at DATETIME, is_deleted INTEGER, actor_id TEXT, role TEXT)"
    ),
    (
        "CREATE TABLE messages (id TEXT PRIMARY KEY, session_scope TEXT,"
        " role TEXT, content TEXT, name TEXT, created_at DATETIME)"
    ),
)


def _fill(conn, history_texts, message_texts):
    """Schema real do mem0 + linhas marcadas (conteudo sensivel de teste)."""
    for statement in _SCHEMA_SQL:
        conn.execute(statement)
    for index, text in enumerate(history_texts):
        conn.execute(
            "INSERT INTO history (id, memory_id, old_memory, new_memory, event,"
            " created_at, is_deleted) VALUES (?, ?, ?, ?, 'ADD', '2026-12-07', 0)",
            (f"h{index}", f"m{index}", None, text),
        )
    for index, text in enumerate(message_texts):
        conn.execute(
            "INSERT INTO messages (id, session_scope, role, content, created_at)"
            " VALUES (?, 'scope', 'user', ?, '2026-12-07')",
            (f"m{index}", text),
        )
    conn.commit()


def make_cache(path, history_texts=(), message_texts=(), instance=None):
    """Cache local do mem0 com o schema real e marcador de criacao.

    Com ``instance``, o arquivo e CRIADO pelo caminho do runtime
    (``history_cache_attest``): o marcador de criacao dentro do arquivo e a
    evidencia de origem exigida para qualquer atribuicao/remocao. Sem
    ``instance`` o arquivo nasce SEM evidencia (copia/remanescente): ele nunca
    rende atribuicao e nunca e alvo de remocao.
    """
    if instance is not None:
        attestation = history_cache_attest(path, instance)
        assert attestation["state"] == "attested", attestation
    conn = sqlite3.connect(str(path))
    try:
        _fill(conn, history_texts, message_texts)
    finally:
        conn.close()


def make_cache_wal(path, history_texts=(), message_texts=(), instance=None):
    """Cache em MODO WAL e devolve a conexao ABERTA — o teste fecha quando quiser.

    Enquanto houver conexao aberta o SQLite mantem os auxiliares
    ``-wal``/``-shm`` e as linhas continuam legiveis mesmo com o arquivo
    principal fora do caminho; no fechamento limpo da ULTIMA conexao os
    auxiliares somem junto.
    """
    if instance is not None:
        attestation = history_cache_attest(path, instance)
        assert attestation["state"] == "attested", attestation
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    _fill(conn, history_texts, message_texts)
    return conn


def cache_env(monkeypatch, tmp_path, *, legacy_dir=None):
    """Fixa os diretorios de cache: arquivo CARIMBADO por instancia + legado.

    SEM override ``MEM0_HISTORY_DB_PATH`` (o override compartilhado e recusado
    pelo expurgo e tem teste proprio). O opt-in de runtime por instancia fica
    desligado por padrao aqui.
    """
    monkeypatch.delenv("MEM0_HISTORY_DB_PATH", raising=False)
    monkeypatch.delenv("MEM0_HISTORY_DB_PER_INSTANCE", raising=False)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    legacy = legacy_dir or (tmp_path / "legacy_mem0")
    legacy.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MEM0_DIR", str(legacy))
    return legacy / "history.db"


def stamped(instance):
    """Caminho carimbado da instancia (a MESMA derivacao do adaptador)."""
    from mem0_memory_adapter import history_cache_path_for

    path = history_cache_path_for(instance)
    assert path, "instancia deve produzir carimbo verificavel"
    return path


def rows(path, table):
    """Contagem direta de uma tabela do arquivo (conferencia do teste)."""
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()
