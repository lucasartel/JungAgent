"""Persistencia e constantes do circuito minimo de interioridade (M1).

Camada de gravacao do circuito local experiencia -> questao viva ->
canto/contracanto/coro -> persistencia -> consulta contextual e revisao
(M1 da Secao 5.1 do documento mestre; contrato M0,
`docs/M0_CONTRATO_INTEGRACAO.md`). Reaproveita os contratos do inventario M0:
proveniencia (`core/db/cognitive_provenance`), ancoras
(`core/db/knowledge_question_anchors`) e ciclo de vida das questoes
(`core/db/knowledge_questions`) — nada e duplicado aqui.

Este modulo guarda as tabelas de experiencia (ciclo de vida
``received -> anchored -> admitted | refused``, Secao 3.1 do contrato M0) e o
schema completo do circuito; as tabelas de elaboracao/vozes tem operacoes em
`core/db/interiority_elaborations.py`. As tres vozes sao registros distintos
com proveniencia propria (Secao 3.3) e ausencia de sintese nunca e fabricada.

* Idempotencia: ``UNIQUE(agent_instance, idempotency_key)`` em experiencias e
  elaboracoes; ``UNIQUE(elaboration_id, voice)`` em vozes — retentativa
  atualiza a linha e nunca duplica. O ``subject`` do pedido original fica
  gravado na elaboracao e vinculado a chave (mudanca com a mesma chave e
  recusada, `engines/interiority_requests.assert_same_payload`).
* Escopo fail-closed: colunas espelham ``knowledge_gaps`` (``user_id``,
  ``origin_class``, ``origin_relation_id``, ``agent_instance``) para que o
  escopo canonico (`core/db/knowledge_questions.question_read_scope`) valide
  sem codigo novo; ``params[0]`` desse escopo e o ``agent_instance`` do
  primeiro placeholder das consultas abaixo.

Fora do escopo: geracao por modelo (fluxo explicito em
`engines/interiority_voices.py`), vontade executora, efeitos externos e
politica de seguranca.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from core.db.cognitive_provenance import json_payload, normalize_source_refs
from core.db.schema_ready import storage_prepared
from core.db.db_lock import db_lock, db_write
from core.db.interiority_anchor_eval import sync_stale_anchor_refs
from core.db.interiority_focus_index import (
    ANCHOR_ELIGIBILITY_INDEX_NAME,
    backfill_experience_anchor_refs,
    ensure_focus_index_schema,
    index_experience_anchor_refs,
)
from core.db.interiority_focus_scopes import (
    build_token_streams,
    encode_excluded_ids_json,
    fetch_recency_experiences_in_scope,
)

logger = logging.getLogger(__name__)

# Versao do contrato local, exposta em toda resposta (contrato M0, Secao 2).
# `0.1` = rascunho; o congelamento em `1.0` e proposto na revisao do corte M1,
# nunca declarado por este codigo.
CONTRACT_VERSION = "0.1"

# Fail-closed do contrato M0 (principio 5): participante sem Relation
# resolvida nao le nem produz.
SCOPE_REQUIRED = "relation_scope_required_for_production"

# Limites numericos de payload (incerteza I8 do contrato M0: definidos e
# testados neste corte).
MAX_EXPERIENCE_CONTENT_CHARS = 4000
MAX_VOICE_CONTENT_CHARS = 8000
MAX_SOURCE_REFS = 20
MAX_IDEMPOTENCY_KEY_CHARS = 128
MAX_HOST_ANCHOR_OPERATION_CHARS = 160
MAX_HOST_ANCHOR_VERSION_CHARS = 40
MAX_CONTEXT_CONTENT_CHARS = 300
MAX_CONTEXT_ITEMS = 20
DEFAULT_CONTEXT_LIMIT = 5

# Ciclo de vida da experiencia (contrato M0, Secao 3.1).
EXPERIENCE_RECEIVED = "received"
EXPERIENCE_ANCHORED = "anchored"
EXPERIENCE_ADMITTED = "admitted"
EXPERIENCE_REFUSED = "refused"
EXPERIENCE_STATES = frozenset(
    {EXPERIENCE_RECEIVED, EXPERIENCE_ANCHORED, EXPERIENCE_ADMITTED, EXPERIENCE_REFUSED}
)

# Vozes da elaboracao (contrato M0, Secao 3.3): canto=tese,
# contracanto=antitese, coro=sintese.
VOICE_CANTO = "canto"
VOICE_CONTRACANTO = "contracanto"
VOICE_CORO = "coro"
VOICE_ORDER: Sequence[str] = (VOICE_CANTO, VOICE_CONTRACANTO, VOICE_CORO)

# Status por voz: gravada, falhou (geracao interrompida) ou ausente
# (sintese legitimamente ausente — nunca fabricada).
VOICE_RECORDED = "recorded"
VOICE_FAILED = "failed"
VOICE_ABSENT = "absent"
VOICE_STATUSES = frozenset({VOICE_RECORDED, VOICE_FAILED, VOICE_ABSENT})

# Status da elaboracao derivado das vozes (nunca afirmado alem do gravado).
# ``refused`` e a recusa registrada antes de qualquer geracao (mesmo criterio
# de ``experience.refused``): ancora bloqueante nunca sustenta texto.
ELABORATION_RUNNING = "running"
ELABORATION_COMPLETED = "completed"
ELABORATION_PARTIAL = "partial"
ELABORATION_FAILED = "failed"
ELABORATION_REFUSED = "refused"
ELABORATION_STATUSES = frozenset(
    {
        ELABORATION_RUNNING,
        ELABORATION_COMPLETED,
        ELABORATION_PARTIAL,
        ELABORATION_FAILED,
        ELABORATION_REFUSED,
    }
)

_SCHEMA_STATEMENT = (
    "CREATE TABLE IF NOT EXISTS interiority_experiences ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " agent_instance TEXT NOT NULL,"
    " user_id TEXT NOT NULL,"
    " origin_relation_id TEXT,"
    " origin_class TEXT NOT NULL,"
    " idempotency_key TEXT NOT NULL,"
    " content TEXT NOT NULL,"
    " source_refs_json TEXT NOT NULL DEFAULT '[]',"
    " anchor_support_json TEXT NOT NULL DEFAULT '{}',"
    " lifecycle_state TEXT NOT NULL,"
    " refusal_reason TEXT,"
    " pending_review INTEGER NOT NULL DEFAULT 0,"
    " version INTEGER NOT NULL DEFAULT 1,"
    " created_at DATETIME NOT NULL,"
    " updated_at DATETIME NOT NULL,"
    " UNIQUE(agent_instance, idempotency_key))"
)

_EVENTS_STATEMENT = (
    # Eventos derivados da experiencia, com carimbo proprio de Relation
    # (mesmo padrao de ``rumination_fragments``): o expurgo por Relation os
    # alcanca direto (``core/db/erase.py``), sem inferencia.
    "CREATE TABLE IF NOT EXISTS interiority_experience_events ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " experience_id INTEGER NOT NULL REFERENCES interiority_experiences(id),"
    " origin_relation_id TEXT,"
    " from_state TEXT,"
    " to_state TEXT NOT NULL,"
    " reason TEXT,"
    " created_at DATETIME NOT NULL)"
)

_ELABORATIONS_STATEMENT = (
    "CREATE TABLE IF NOT EXISTS interiority_elaborations ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " agent_instance TEXT NOT NULL,"
    " user_id TEXT NOT NULL,"
    " origin_relation_id TEXT,"
    " origin_class TEXT NOT NULL,"
    " idempotency_key TEXT NOT NULL,"
    " experience_id INTEGER,"
    " gap_id INTEGER,"
    " subject TEXT NOT NULL DEFAULT '',"
    " source_refs_json TEXT NOT NULL DEFAULT '[]',"
    " anchor_support_json TEXT NOT NULL DEFAULT '{}',"
    " status TEXT NOT NULL,"
    " refusal_reason TEXT,"
    " warnings_json TEXT NOT NULL DEFAULT '[]',"
    " version INTEGER NOT NULL DEFAULT 1,"
    " created_at DATETIME NOT NULL,"
    " updated_at DATETIME NOT NULL,"
    " UNIQUE(agent_instance, idempotency_key))"
)

_VOICES_STATEMENT = (
    # Vozes derivadas da elaboracao, com carimbo proprio de Relation (mesmo
    # padrao de ``rumination_fragments``): expurgo direto por Relation
    # (``core/db/erase.py``). ``voice_kind`` e classificador de enum (canto/
    # contracanto/coro), audit-safe pelo padrao ``preserved_field``.
    "CREATE TABLE IF NOT EXISTS interiority_voices ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " elaboration_id INTEGER NOT NULL REFERENCES interiority_elaborations(id),"
    " origin_relation_id TEXT,"
    " voice_kind TEXT NOT NULL,"
    " content TEXT,"
    " status TEXT NOT NULL,"
    " error_detail TEXT,"
    " duration_ms INTEGER,"
    " source_refs_json TEXT NOT NULL DEFAULT '[]',"
    " provenance_json TEXT NOT NULL DEFAULT '{}',"
    " created_at DATETIME NOT NULL,"
    " updated_at DATETIME NOT NULL,"
    " UNIQUE(elaboration_id, voice_kind))"
)

_EXPERIENCE_TOKENS_STATEMENT = (
    # Projecao lexica indexada das experiencias admitidas para busca por foco
    # com trabalho limitado sob o bloqueio compartilhado do banco. Carimbada
    # com a Relation para expurgo direto (``core/db/erase.py``).
    "CREATE TABLE IF NOT EXISTS interiority_experience_tokens ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " experience_id INTEGER NOT NULL REFERENCES interiority_experiences(id),"
    " agent_instance TEXT NOT NULL,"
    " user_id TEXT NOT NULL,"
    " origin_class TEXT NOT NULL,"
    " origin_relation_id TEXT,"
    " token TEXT NOT NULL,"
    " anchor_eligible INTEGER NOT NULL DEFAULT 1,"
    " anchor_stale INTEGER NOT NULL DEFAULT 0,"
    " UNIQUE(experience_id, token))"
)

_INDEX_STATE_STATEMENT = (
    # Progresso persistido de cargas iniciais de indices derivados (sem dados
    # pessoais nem carimbo de Relation), permitindo retomada segura em lotes
    # apos interrupcao durante a atualizacao de bancos existentes.
    "CREATE TABLE IF NOT EXISTS interiority_index_state ("
    " index_name TEXT PRIMARY KEY,"
    " last_experience_id INTEGER NOT NULL DEFAULT 0,"
    " completed INTEGER NOT NULL DEFAULT 0,"
    " updated_at DATETIME NOT NULL)"
)

_EXPERIENCE_TOKENS_INDEX_NAME = "experience_tokens"
_TOKEN_BACKFILL_BATCH_SIZE = 200

_MAX_FOCUS_TOKENS = 12
_MAX_TOKEN_CANDIDATES = 128
_MAX_CANDIDATE_ROWS = 256
_MAX_TOKEN_SCAN_ROWS = 1024
_MAX_TOTAL_VALIDATED_ROWS = 2048
_MAX_SCAN_BATCH_ROWS = 256
_SQL_NOT_IN_LIMIT = 500


def _index_experience_tokens(
    cursor: sqlite3.Cursor,
    *,
    experience_id: int,
    agent_instance: str,
    user_id: str,
    origin_class: str,
    origin_relation_id: Optional[str],
    content: str,
    source_refs: Optional[Sequence[str]] = None,
    tables_cache: Optional[set[str]] = None,
    cols_cache: Optional[Dict[str, set[str]]] = None,
) -> None:
    """Grava termos normalizados e elegibilidade de ancoras da experiencia."""
    from core.db.knowledge_unit_index import search_tokens

    if source_refs is None:
        anchor_eligible = 1
    else:
        anchor_eligible = index_experience_anchor_refs(
            cursor,
            experience_id=int(experience_id),
            origin_relation_id=origin_relation_id,
            source_refs=source_refs,
            exp_row={
                "id": int(experience_id),
                "agent_instance": str(agent_instance),
                "user_id": str(user_id),
                "origin_relation_id": origin_relation_id,
                "origin_class": str(origin_class),
                "content": str(content or ""),
            },
            tables_cache=tables_cache,
            cols_cache=cols_cache,
        )
    tokens = search_tokens(content)
    if not tokens:
        return
    cursor.executemany(
        """
        INSERT OR IGNORE INTO interiority_experience_tokens
            (experience_id, agent_instance, user_id, origin_class,
             origin_relation_id, token, anchor_eligible)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                int(experience_id),
                str(agent_instance),
                str(user_id),
                str(origin_class),
                origin_relation_id,
                tok,
                int(anchor_eligible),
            )
            for tok in tokens
        ],
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _backfill_experience_tokens(
    conn: sqlite3.Connection,
    *,
    batch_size: Optional[int] = None,
) -> None:
    """Popula ``interiority_experience_tokens`` em lotes retomaveis.

    Persiste ``(last_experience_id, completed)`` em ``interiority_index_state``
    ao final de cada lote commitado: qualquer interrupcao durante a carga
    inicial de um banco existente retoma do ultimo ``experience_id`` concluido
    na reabertura, sem deixar experiencias antigas permanentemente fora da
    busca por foco.
    """
    step = max(1, int(batch_size or _TOKEN_BACKFILL_BATCH_SIZE))
    cursor = conn.cursor()
    state_row = cursor.execute(
        "SELECT last_experience_id, completed FROM interiority_index_state"
        " WHERE index_name = ?",
        (_EXPERIENCE_TOKENS_INDEX_NAME,),
    ).fetchone()
    if state_row is not None and int(state_row[1]) == 1:
        return
    last_id = int(state_row[0]) if state_row is not None else 0
    while True:
        rows = cursor.execute(
            "SELECT id, agent_instance, user_id, origin_class,"
            " origin_relation_id, content, source_refs_json"
            " FROM interiority_experiences"
            " WHERE lifecycle_state = ? AND id > ?"
            " ORDER BY id ASC LIMIT ?",
            (EXPERIENCE_ADMITTED, last_id, step),
        ).fetchall()
        try:
            batch_last_id = last_id
            for existing in rows:
                _index_experience_tokens(
                    cursor,
                    experience_id=int(existing[0]),
                    agent_instance=str(existing[1]),
                    user_id=str(existing[2]),
                    origin_class=str(existing[3]),
                    origin_relation_id=existing[4],
                    content=str(existing[5] or ""),
                    source_refs=json.loads(existing[6] or "[]"),
                )
                batch_last_id = int(existing[0])
            done = 1 if len(rows) < step else 0
            now = _now_iso()
            cursor.execute(
                "INSERT OR REPLACE INTO interiority_index_state"
                " (index_name, last_experience_id, completed, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (_EXPERIENCE_TOKENS_INDEX_NAME, batch_last_id, done, now),
            )
            cursor.execute(
                "INSERT OR REPLACE INTO interiority_index_state"
                " (index_name, last_experience_id, completed, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (ANCHOR_ELIGIBILITY_INDEX_NAME, batch_last_id, done, now),
            )
            conn.commit()
            last_id = batch_last_id
        except Exception:
            if getattr(conn, "in_transaction", False):
                conn.rollback()
            raise
        if done:
            break


def ensure_schema(db: Any) -> None:
    """Cria as tabelas do circuito se faltarem. Aditivo; nunca recria banco.

    INTEIRA sob a guarda compartilhada do banco (`core.db.db_lock`, exclusiva
    tambem entre processos): da verificacao de transacao ao `commit()`. A
    verificacao FORA da guarda abria a janela que a revisao apontou: a chamada
    passava pela verificacao com a conexao livre, `finalize_elaboration`
    iniciava a transacao dele sob a guarda e o `commit()` daqui confirmava
    essa transacao antes do versionamento do impacto (status novo visivel com
    a decisao ainda na versao antiga). Chamadores sem guarda propria —
    `experience_by_id`, `elaboration_by_key` — dependem desta secao.

    E nunca no meio de transacao alheia (mesmo criterio de
    `core/db/derived_corrections.ensure_schema`): com transacao aberta na
    conexao, nada e criado nem commitado — o `commit()` daqui confirmaria a
    transacao de outra operacao na mesma conexao (o fechamento da elaboracao,
    `core/db/interiority_elaborations.finalize_elaboration`, segura a guarda e
    a transacao dele nao pode ser confirmada por um leitor concorrente). O
    schema de quem transaciona ja existe (ou a propria transacao o cria) e
    DDL no meio dela desfaria junto num rollback.
    """
    if not hasattr(db, "conn") or storage_prepared(db):
        return
    from core.db.derived_corrections import ensure_schema as ensure_correction_schema

    ensure_correction_schema(db)
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        cursor = db.conn.cursor()
        cursor.execute(_SCHEMA_STATEMENT)
        cursor.execute(_EVENTS_STATEMENT)
        cursor.execute(_ELABORATIONS_STATEMENT)
        cursor.execute(_VOICES_STATEMENT)
        cursor.execute(_EXPERIENCE_TOKENS_STATEMENT)
        cursor.execute(_INDEX_STATE_STATEMENT)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_exp_tokens_relation ON "
            "interiority_experience_tokens"
            "(agent_instance, origin_relation_id, token, experience_id DESC,"
            " origin_class, user_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_exp_tokens_class ON "
            "interiority_experience_tokens"
            "(agent_instance, origin_class, token, experience_id DESC,"
            " origin_relation_id, user_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_exp_tokens_scope ON "
            "interiority_experience_tokens"
            "(agent_instance, token, experience_id DESC,"
            " origin_relation_id, origin_class, user_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_exp_tokens_erase ON "
            "interiority_experience_tokens(origin_relation_id)"
        )
        cursor.execute(
            "CREATE TABLE IF NOT EXISTS interiority_mcp_host_anchors ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " agent_instance TEXT NOT NULL, origin_relation_id TEXT NOT NULL,"
            " participant_user_id TEXT NOT NULL, origin_class TEXT NOT NULL,"
            " host_operation TEXT NOT NULL, operation_version TEXT NOT NULL,"
            " created_at DATETIME NOT NULL)"
        )
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_mcp_host_anchor_scope"
            " ON interiority_mcp_host_anchors(agent_instance, origin_relation_id,"
            " participant_user_id, host_operation, operation_version)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_experiences_scope ON "
            "interiority_experiences(agent_instance, origin_relation_id, lifecycle_state)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_elaborations_scope ON "
            "interiority_elaborations(agent_instance, origin_relation_id, status)"
        )
        # Migracao aditiva: bancos criados antes dos vereditos de ancora na
        # elaboracao ganham as colunas sem recriar tabela.
        columns = {
            row[1]
            for row in cursor.execute("PRAGMA table_info(interiority_elaborations)")
        }
        if "anchor_support_json" not in columns:
            cursor.execute(
                "ALTER TABLE interiority_elaborations"
                " ADD COLUMN anchor_support_json TEXT NOT NULL DEFAULT '{}'"
            )
        if "refusal_reason" not in columns:
            cursor.execute(
                "ALTER TABLE interiority_elaborations ADD COLUMN refusal_reason TEXT"
            )
        # Migracao aditiva: elaboracoes criadas antes do assunto vinculado a
        # chave ganham a coluna com o valor original vazio (pedido sem assunto).
        if "subject" not in columns:
            cursor.execute(
                "ALTER TABLE interiority_elaborations"
                " ADD COLUMN subject TEXT NOT NULL DEFAULT ''"
            )
        ensure_focus_index_schema(cursor)
        db.conn.commit()
        _backfill_experience_tokens(db.conn)
        backfill_experience_anchor_refs(
            db.conn,
            admitted_state=EXPERIENCE_ADMITTED,
            batch_size=_TOKEN_BACKFILL_BATCH_SIZE,
        )


def experience_item(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    item["source_refs"] = normalize_source_refs(
        json.loads(item.pop("source_refs_json") or "[]")
    )
    item["anchor_support"] = json.loads(item.pop("anchor_support_json") or "{}")
    item["pending_review"] = bool(item.get("pending_review"))
    return item


def elaboration_item(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    item["source_refs"] = normalize_source_refs(
        json.loads(item.pop("source_refs_json") or "[]")
    )
    item["anchor_support"] = json.loads(item.pop("anchor_support_json") or "{}")
    item["warnings"] = json.loads(item.pop("warnings_json") or "[]")
    return item


def voice_item(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    # A coluna e ``voice_kind`` (classificador audit-safe); a API expoe
    # ``voice``.
    if "voice_kind" in item:
        item["voice"] = item.pop("voice_kind")
    item["source_refs"] = normalize_source_refs(
        json.loads(item.pop("source_refs_json") or "[]")
    )
    item["provenance"] = json.loads(item.pop("provenance_json") or "{}")
    return item


# ---------------------------------------------------------------------------
# Idempotencia (replay nunca regrava)
# ---------------------------------------------------------------------------


def experience_by_key(
    db: Any, agent_instance: str, idempotency_key: str
) -> Optional[Dict[str, Any]]:
    ensure_schema(db)
    row = db.conn.execute(
        "SELECT * FROM interiority_experiences"
        " WHERE agent_instance = ? AND idempotency_key = ?",
        (agent_instance, idempotency_key),
    ).fetchone()
    return experience_item(dict(row)) if row is not None else None


def experience_by_id(db: Any, experience_id: int) -> Optional[Dict[str, Any]]:
    ensure_schema(db)
    row = db.conn.execute(
        "SELECT * FROM interiority_experiences WHERE id = ?", (int(experience_id),)
    ).fetchone()
    return experience_item(dict(row)) if row is not None else None


# ---------------------------------------------------------------------------
# Experiencia: ciclo de vida em uma unica transacao
# ---------------------------------------------------------------------------


def create_experience(
    db: Any,
    *,
    agent_instance: str,
    user_id: str,
    origin_relation_id: Optional[str],
    origin_class: str,
    idempotency_key: str,
    content: str,
    source_refs: Sequence[str],
    anchor_support: Dict[str, Any],
    lifecycle_state: str,
    refusal_reason: Optional[str],
    pending_review: bool,
) -> Dict[str, Any]:
    """Grava a experiencia com o ciclo de vida completo em uma transacao.

    Eventos ``received -> anchored -> admitted | refused`` ficam em
    ``interiority_experience_events``; falha de gravacao desfaz tudo (nenhum
    progresso fabricado).
    """
    if lifecycle_state not in EXPERIENCE_STATES:
        raise ValueError(f"experience_state_unknown:{lifecycle_state}")
    ensure_schema(db)
    now = _now_iso()
    def _write() -> Dict[str, Any]:
        cursor = db.conn.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO interiority_experiences
                    (agent_instance, user_id, origin_relation_id, origin_class,
                     idempotency_key, content, source_refs_json, anchor_support_json,
                     lifecycle_state, refusal_reason, pending_review,
                     version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    agent_instance,
                    user_id,
                    origin_relation_id,
                    origin_class,
                    idempotency_key,
                    content,
                    json_payload(list(source_refs), []),
                    json_payload(anchor_support, {}),
                    lifecycle_state,
                    refusal_reason,
                    1 if pending_review else 0,
                    now,
                    now,
                ),
            )
            experience_id = int(cursor.lastrowid)
            events = [
                (None, EXPERIENCE_RECEIVED, None),
                (EXPERIENCE_RECEIVED, EXPERIENCE_ANCHORED, None),
                (EXPERIENCE_ANCHORED, lifecycle_state, refusal_reason),
            ]
            for from_state, to_state, reason in events:
                cursor.execute(
                    """
                    INSERT INTO interiority_experience_events
                        (experience_id, origin_relation_id, from_state, to_state,
                         reason, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (experience_id, origin_relation_id, from_state, to_state, reason, now),
                )
            if lifecycle_state == EXPERIENCE_ADMITTED:
                _index_experience_tokens(
                    cursor,
                    experience_id=experience_id,
                    agent_instance=agent_instance,
                    user_id=user_id,
                    origin_class=origin_class,
                    origin_relation_id=origin_relation_id,
                    content=content,
                    source_refs=list(source_refs),
                )
        except sqlite3.Error:
            logger.exception(
                "interiority_store: falha ao gravar experiencia instance=%s",
                agent_instance,
            )
            raise
        row = cursor.execute(
            "SELECT * FROM interiority_experiences WHERE id = ?", (experience_id,)
        ).fetchone()
        return experience_item(dict(row))

    # Join an enclosing transaction (for example the host-turn handshake).
    # Committing here would split its anchor and experience into two writes.
    with db_write(db):
        return _write()


def experience_events(db: Any, experience_id: int) -> List[Dict[str, Any]]:
    ensure_schema(db)
    rows = db.conn.execute(
        "SELECT * FROM interiority_experience_events WHERE experience_id = ?"
        " ORDER BY id",
        (int(experience_id),),
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Recorte contextual (leitura por escopo fail-closed)
# ---------------------------------------------------------------------------


def _top_k_floor(valid_ids: set[int], k: int) -> Optional[int]:
    """Retorna o k-esimo maior ID valido (limite inferior para corte seguro)."""
    if len(valid_ids) < k:
        return None
    return sorted(valid_ids, reverse=True)[k - 1]


def _fetch_admitted_experiences_by_ids(
    conn: sqlite3.Connection,
    visibility: str,
    params: Sequence[Any],
    experience_ids: Sequence[int],
) -> Dict[int, Dict[str, Any]]:
    """Carrega experiencias admitidas no escopo por ID em lotes limitados."""
    fetched: Dict[int, Dict[str, Any]] = {}
    for start in range(0, len(experience_ids), _SQL_NOT_IN_LIMIT):
        chunk = experience_ids[start : start + _SQL_NOT_IN_LIMIT]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT * FROM interiority_experiences
            WHERE agent_instance = ? AND ({visibility})
              AND lifecycle_state = ? AND id IN ({placeholders})
            """,
            (*params, EXPERIENCE_ADMITTED, *chunk),
        ).fetchall()
        for row in rows:
            item = experience_item(dict(row))
            fetched[int(item["id"])] = item
    return fetched


def _select_focus_candidate_hits(
    conn: sqlite3.Connection,
    visibility: str,
    params: Sequence[Any],
    *,
    relation_id: Optional[str],
    tokens: Sequence[str],
    per_token_limit: int,
    excluded: set[int],
    focus_validator: Optional[Callable[[Dict[str, Any]], bool]] = None,
    validated_items: Optional[Dict[int, Dict[str, Any]]] = None,
    sync_stale: bool = True,
) -> Dict[int, int]:
    """Coleta IDs candidatos autorizados via indice coberto (trabalho limitado).

    Aplica o escopo efetivo (``visibility``), exclusoes de correcao
    (``excluded``) e validacao de ancora (``focus_validator``) ANTES dos
    limites ``per_token_limit`` e ``_MAX_CANDIDATE_ROWS``, paginando por
    chave (``experience_id < cursor``) sob teto estrito de varredura para que
    conteudo retido nunca desloque nem altere a ordem dos resultados
    autorizados.
    """
    unique_tokens: List[str] = []
    seen_tokens: set[str] = set()
    for tok in tokens:
        if tok not in seen_tokens:
            seen_tokens.add(tok)
            unique_tokens.append(tok)
            if len(unique_tokens) >= _MAX_FOCUS_TOKENS:
                break

    scan_cap = max(1, int(_MAX_TOKEN_SCAN_ROWS))
    val_cap = max(1, int(_MAX_TOTAL_VALIDATED_ROWS))
    if focus_validator is not None and sync_stale and unique_tokens:
        sync_stale_anchor_refs(
            conn,
            visibility=visibility,
            params=params,
            tokens=unique_tokens,
            max_experiences=min(scan_cap, val_cap),
        )
    instance = params[0]
    vis_params = tuple(params[1:])
    excluded_json = encode_excluded_ids_json(sorted(excluded)) if excluded else None
    excluded_clause = (
        " AND experience_id NOT IN (SELECT CAST(value AS INTEGER) FROM json_each(?))"
        if excluded_json is not None
        else ""
    )

    token_states: List[Dict[str, Any]] = []
    for tok in unique_tokens:
        streams = build_token_streams(
            visibility,
            instance,
            vis_params,
            relation_id=relation_id,
            token=tok,
            require_anchor_eligible=focus_validator is not None,
        )
        token_states.append(
            {
                "tok": tok,
                "streams": streams,
                "valid_ids": set(),
                "rows_scanned": 0,
                "validated_count": 0,
            }
        )

    valid_cache: Dict[int, bool] = {}
    items_cache = validated_items if validated_items is not None else {}
    total_validated = 0
    effective_per_token = min(per_token_limit, scan_cap, val_cap)
    token_count = max(1, len(token_states))
    fair_share = max(1, val_cap // token_count)
    initial_batch = min(_MAX_SCAN_BATCH_ROWS, max(1, effective_per_token))
    for tstate in token_states:
        for stream in tstate["streams"]:
            stream["batch_size"] = initial_batch

    # Hard work caps: `scan_cap` bounds ALL token-index rows read per token and
    # `val_cap` bounds ALL distinct experiences fetched/validated (valid or
    # invalid) across the call while holding the shared DB lock. Invalid-anchor
    # and excluded candidates still never consume result slots (`per_token_limit`
    # / `_MAX_CANDIDATE_ROWS`), and each active token reserves a fair share of
    # `val_cap` so one token cannot starve another.
    while total_validated < val_cap:
        active_tokens = [
            ts for ts in token_states
            if ts["rows_scanned"] < scan_cap
            and any(not s["exhausted"] for s in ts["streams"])
        ]
        if not active_tokens:
            break

        any_progress = False
        for tstate in active_tokens:
            remaining_val = val_cap - total_validated
            if remaining_val <= 0:
                break
            reserved_others = sum(
                max(0, fair_share - other["validated_count"])
                for other in active_tokens
                if other is not tstate
            )
            token_val_allowance = min(
                remaining_val,
                max(
                    remaining_val - reserved_others,
                    max(0, fair_share - tstate["validated_count"]),
                ),
            )
            if token_val_allowance <= 0:
                continue

            active_streams = [s for s in tstate["streams"] if not s["exhausted"]]
            n_streams = len(active_streams)
            for idx, stream in enumerate(active_streams):
                remaining_scan = scan_cap - tstate["rows_scanned"]
                remaining_val = val_cap - total_validated
                if (
                    remaining_scan <= 0
                    or remaining_val <= 0
                    or token_val_allowance <= 0
                ):
                    break
                floor = _top_k_floor(tstate["valid_ids"], effective_per_token)
                if (
                    floor is not None
                    and stream["cursor_id"] is not None
                    and stream["cursor_id"] <= floor
                ):
                    stream["exhausted"] = True
                    continue

                streams_left = n_streams - idx
                budget_now = min(remaining_scan, token_val_allowance, remaining_val)
                fair_stream_budget = (
                    max(1, budget_now // streams_left)
                    if streams_left > 1
                    else budget_now
                )
                batch_limit = min(
                    _MAX_SCAN_BATCH_ROWS,
                    max(1, stream["batch_size"]),
                    fair_stream_budget,
                )
                cursor_clause = (
                    " AND experience_id < ?"
                    if stream["cursor_id"] is not None
                    else ""
                )
                query_params: List[Any] = list(stream["base_params"])
                if stream["cursor_id"] is not None:
                    query_params.append(stream["cursor_id"])
                if excluded_json is not None:
                    query_params.append(excluded_json)
                query_params.append(batch_limit)
                rows = conn.execute(
                    f"""
                    SELECT experience_id FROM interiority_experience_tokens
                    WHERE {stream["base_where"]}{cursor_clause}{excluded_clause}
                    ORDER BY experience_id DESC LIMIT ?
                    """,
                    query_params,
                ).fetchall()
                row_ids = [int(row[0]) for row in rows]
                tstate["rows_scanned"] += len(row_ids)
                any_progress = True
                if len(row_ids) < batch_limit:
                    stream["exhausted"] = True
                if not row_ids:
                    continue

                stream["cursor_id"] = row_ids[-1]
                eligible_ids: List[int] = []
                uncached_ids: List[int] = []
                seen_uncached: set[int] = set()
                for exp_id in row_ids:
                    if exp_id in excluded:
                        continue
                    eligible_ids.append(exp_id)
                    if exp_id not in valid_cache and exp_id not in seen_uncached:
                        seen_uncached.add(exp_id)
                        uncached_ids.append(exp_id)

                val_room = min(token_val_allowance, val_cap - total_validated)
                if uncached_ids and val_room > 0:
                    to_check = uncached_ids[:val_room]
                    fetched_by_id = _fetch_admitted_experiences_by_ids(
                        conn, visibility, params, to_check
                    )
                    for exp_id in to_check:
                        total_validated += 1
                        tstate["validated_count"] += 1
                        token_val_allowance -= 1
                        item = fetched_by_id.get(exp_id)
                        if item is None:
                            valid_cache[exp_id] = False
                        elif focus_validator is not None and not focus_validator(item):
                            valid_cache[exp_id] = False
                        else:
                            valid_cache[exp_id] = True
                            items_cache[exp_id] = item

                valid_in_batch = 0
                for exp_id in eligible_ids:
                    if valid_cache.get(exp_id) is True:
                        tstate["valid_ids"].add(exp_id)
                        valid_in_batch += 1
                if not stream["exhausted"] and valid_in_batch * 2 < len(row_ids):
                    stream["batch_size"] = min(
                        _MAX_SCAN_BATCH_ROWS, max(stream["batch_size"] * 2, 16)
                    )
                floor = _top_k_floor(tstate["valid_ids"], effective_per_token)
                if floor is not None:
                    for other_stream in tstate["streams"]:
                        if (
                            other_stream["cursor_id"] is not None
                            and other_stream["cursor_id"] <= floor
                        ):
                            other_stream["exhausted"] = True

        if not any_progress:
            break

    hits: Dict[int, int] = {}
    for tstate in token_states:
        for exp_id in sorted(tstate["valid_ids"], reverse=True)[:effective_per_token]:
            hits[exp_id] = hits.get(exp_id, 0) + 1
    return hits


def list_experiences_in_scope(
    db: Any,
    visibility: str,
    params: Sequence[Any],
    limit: int,
    *,
    focus: str = "",
    relation_id: Optional[str] = None,
    exclude_ids: Optional[Iterable[int]] = None,
    focus_validator: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> List[Dict[str, Any]]:
    """Lista experiencias admitidas no escopo com busca indexada por foco.

    Mesmo formato de ``question_read_scope``: ``params[0]`` e o
    ``agent_instance`` do primeiro placeholder, depois os parametros da
    clausula ``visibility``. Quando ``focus`` traz termos, seleciona um conjunto
    limitado de candidatos ja filtrados por escopo, exclusoes e
    ``focus_validator`` pelo indice ``interiority_experience_tokens`` (evitando
    que conteudo retido ocupe vagas nos limites ou altere ordem/inclusao). As
    vagas restantes sao preenchidas por recencia pura (``id DESC``), sem
    inspecionar conteudo.
    """
    ensure_schema(db)
    max_limit = max(1, int(limit))
    excluded = {int(item) for item in (exclude_ids or ())}
    selected: List[Dict[str, Any]] = []
    selected_ids: set[int] = set()

    focus_text = str(focus or "").strip()
    if focus_text:
        from core.db.knowledge_unit_index import search_tokens

        ordered_query_tokens = search_tokens(focus_text)
        query_tokens = set(ordered_query_tokens)
        ordered_sig = [tok for tok in ordered_query_tokens if len(tok) >= 3]
        lookup_tokens = ordered_sig or ordered_query_tokens
        if lookup_tokens:
            deduped_tokens = list(dict.fromkeys(lookup_tokens))[:_MAX_FOCUS_TOKENS]
            if focus_validator is not None:
                reconcile_cap = max(
                    1, min(int(_MAX_TOKEN_SCAN_ROWS), int(_MAX_TOTAL_VALIDATED_ROWS))
                )
                sync_stale_anchor_refs(
                    db,
                    visibility=visibility,
                    params=params,
                    tokens=deduped_tokens,
                    max_experiences=reconcile_cap,
                )
            per_token_limit = min(_MAX_TOKEN_CANDIDATES, max(32, max_limit * 4))
            validated_items: Dict[int, Dict[str, Any]] = {}
            candidate_hits = _select_focus_candidate_hits(
                db.conn,
                visibility,
                params,
                relation_id=relation_id,
                tokens=deduped_tokens,
                per_token_limit=per_token_limit,
                excluded=excluded,
                focus_validator=focus_validator,
                validated_items=validated_items,
                sync_stale=False,
            )
            ranked_ids = sorted(
                candidate_hits,
                key=lambda eid: (-candidate_hits[eid], -eid),
            )[:_MAX_CANDIDATE_ROWS]
            if ranked_ids:
                missing_ids = [eid for eid in ranked_ids if eid not in validated_items]
                if missing_ids:
                    validated_items.update(
                        _fetch_admitted_experiences_by_ids(
                            db.conn, visibility, params, missing_ids
                        )
                    )
                lookup_token_set = set(lookup_tokens)
                scored: List[tuple[tuple[int, int, int, int], Dict[str, Any]]] = []
                for exp_id in ranked_ids:
                    if exp_id in excluded:
                        continue
                    item = validated_items.get(exp_id)
                    if item is None:
                        continue
                    item_tokens = set(search_tokens(item.get("content") or ""))
                    rank_key = (
                        -len(lookup_token_set & item_tokens),
                        -len(query_tokens & item_tokens),
                        -candidate_hits.get(exp_id, 0),
                        -exp_id,
                    )
                    scored.append((rank_key, item))
                scored.sort(key=lambda pair: pair[0])
                for _, item in scored:
                    selected.append(item)
                    selected_ids.add(int(item["id"]))
                    if len(selected) >= max_limit:
                        return selected

    remaining = max_limit - len(selected)
    if remaining <= 0:
        return selected

    rows = fetch_recency_experiences_in_scope(
        db.conn,
        visibility,
        params,
        admitted_state=EXPERIENCE_ADMITTED,
        excluded_ids=sorted(excluded | selected_ids),
        fetch_limit=remaining,
    )
    for row in rows:
        item = experience_item(dict(row))
        exp_id = int(item["id"])
        if exp_id in selected_ids or exp_id in excluded:
            continue
        selected.append(item)
        selected_ids.add(exp_id)
        if len(selected) >= max_limit:
            break
    return selected
