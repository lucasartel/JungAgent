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
from core.db.db_lock import db_lock, db_write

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
    " UNIQUE(experience_id, token))"
)

_MAX_FOCUS_TOKENS = 12
_MAX_TOKEN_CANDIDATES = 128
_MAX_CANDIDATE_ROWS = 256


def _index_experience_tokens(
    cursor: sqlite3.Cursor,
    *,
    experience_id: int,
    agent_instance: str,
    user_id: str,
    origin_class: str,
    origin_relation_id: Optional[str],
    content: str,
) -> None:
    """Grava os termos normalizados da experiencia na tabela indexada."""
    from core.db.knowledge_unit_index import search_tokens

    tokens = search_tokens(content)
    if not tokens:
        return
    cursor.executemany(
        """
        INSERT OR IGNORE INTO interiority_experience_tokens
            (experience_id, agent_instance, user_id, origin_class,
             origin_relation_id, token)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (
                int(experience_id),
                str(agent_instance),
                str(user_id),
                str(origin_class),
                origin_relation_id,
                tok,
            )
            for tok in tokens
        ],
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    if not hasattr(db, "conn"):
        return
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        cursor = db.conn.cursor()
        cursor.execute(_SCHEMA_STATEMENT)
        cursor.execute(_EVENTS_STATEMENT)
        cursor.execute(_ELABORATIONS_STATEMENT)
        cursor.execute(_VOICES_STATEMENT)
        had_token_index = bool(
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='interiority_experience_tokens'"
            ).fetchone()
        )
        cursor.execute(_EXPERIENCE_TOKENS_STATEMENT)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_exp_tokens_relation ON "
            "interiority_experience_tokens"
            "(agent_instance, origin_relation_id, token, experience_id DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_interiority_exp_tokens_class ON "
            "interiority_experience_tokens"
            "(agent_instance, origin_class, token, experience_id DESC)"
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
        if not had_token_index:
            for existing in cursor.execute(
                "SELECT id, agent_instance, user_id, origin_class,"
                " origin_relation_id, content"
                " FROM interiority_experiences WHERE lifecycle_state = ?",
                (EXPERIENCE_ADMITTED,),
            ).fetchall():
                _index_experience_tokens(
                    cursor,
                    experience_id=int(existing[0]),
                    agent_instance=str(existing[1]),
                    user_id=str(existing[2]),
                    origin_class=str(existing[3]),
                    origin_relation_id=existing[4],
                    content=str(existing[5] or ""),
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
        db.conn.commit()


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


def _select_focus_candidate_hits(
    conn: sqlite3.Connection,
    visibility: str,
    params: Sequence[Any],
    *,
    relation_id: Optional[str],
    tokens: Sequence[str],
    per_token_limit: int,
    excluded: set[int],
) -> Dict[int, int]:
    """Coleta IDs candidatos via indice coberto de termos (trabalho limitado)."""
    instance = params[0]
    hits: Dict[int, int] = {}
    for tok in tokens[:_MAX_FOCUS_TOKENS]:
        matched_ids: set[int] = set()
        if relation_id:
            rel_rows = conn.execute(
                """
                SELECT experience_id FROM interiority_experience_tokens
                WHERE agent_instance = ? AND origin_relation_id = ? AND token = ?
                ORDER BY experience_id DESC LIMIT ?
                """,
                (instance, relation_id, tok, per_token_limit),
            ).fetchall()
            matched_ids.update(int(row[0]) for row in rel_rows)
            for origin_cls in ("instance_global", "authorized_aggregate"):
                cls_rows = conn.execute(
                    """
                    SELECT experience_id FROM interiority_experience_tokens
                    WHERE agent_instance = ? AND origin_class = ? AND token = ?
                    ORDER BY experience_id DESC LIMIT ?
                    """,
                    (instance, origin_cls, tok, per_token_limit),
                ).fetchall()
                matched_ids.update(int(row[0]) for row in cls_rows)
        else:
            scope_rows = conn.execute(
                f"""
                SELECT experience_id FROM interiority_experience_tokens
                WHERE agent_instance = ? AND token = ? AND ({visibility})
                ORDER BY experience_id DESC LIMIT ?
                """,
                (instance, tok, *params[1:], per_token_limit),
            ).fetchall()
            matched_ids.update(int(row[0]) for row in scope_rows)
        for exp_id in matched_ids:
            if exp_id not in excluded:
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
    limitado de candidatos pelo indice ``interiority_experience_tokens`` e so
    promove itens aprovados por ``focus_validator`` (evitando que texto retido
    por ancora invalida influencie ordem ou inclusao). As vagas restantes sao
    preenchidas por recencia pura (``id DESC``), sem inspecionar conteudo.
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
            per_token_limit = min(_MAX_TOKEN_CANDIDATES, max(32, max_limit * 4))
            candidate_hits = _select_focus_candidate_hits(
                db.conn,
                visibility,
                params,
                relation_id=relation_id,
                tokens=lookup_tokens,
                per_token_limit=per_token_limit,
                excluded=excluded,
            )
            ranked_ids = sorted(
                candidate_hits,
                key=lambda eid: (-candidate_hits[eid], -eid),
            )[:_MAX_CANDIDATE_ROWS]
            if ranked_ids:
                placeholders = ",".join("?" for _ in ranked_ids)
                rows = db.conn.execute(
                    f"""
                    SELECT * FROM interiority_experiences
                    WHERE agent_instance = ? AND {visibility}
                      AND lifecycle_state = ? AND id IN ({placeholders})
                    """,
                    (*params, EXPERIENCE_ADMITTED, *ranked_ids),
                ).fetchall()
                scored: List[tuple[tuple[int, int, int], Dict[str, Any]]] = []
                for row in rows:
                    item = experience_item(dict(row))
                    exp_id = int(item["id"])
                    if exp_id in excluded:
                        continue
                    item_tokens = set(search_tokens(item.get("content") or ""))
                    rank_key = (
                        -candidate_hits.get(exp_id, 0),
                        -len(query_tokens & item_tokens),
                        -exp_id,
                    )
                    scored.append((rank_key, item))
                scored.sort(key=lambda pair: pair[0])
                for _, item in scored:
                    if focus_validator is not None and not focus_validator(item):
                        continue
                    selected.append(item)
                    selected_ids.add(int(item["id"]))
                    if len(selected) >= max_limit:
                        return selected

    remaining = max_limit - len(selected)
    if remaining <= 0:
        return selected

    recency_fetch = max_limit + len(selected_ids) + len(excluded)
    rows = db.conn.execute(
        f"""
        SELECT * FROM interiority_experiences
        WHERE agent_instance = ? AND {visibility} AND lifecycle_state = ?
        ORDER BY id DESC LIMIT ?
        """,
        (*params, EXPERIENCE_ADMITTED, recency_fetch),
    ).fetchall()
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
