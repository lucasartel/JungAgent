"""Fila de processamento de material autorizado (R1a-2).

Fila explicita e duravel para material global autorizado, separada do
material privado (Relation). Cada item carrega tenancy/ownership proprio
(``ownership_class``, ``origin_class``, ``origin_relation_id``) — a fila
nao promove origem: quem enfileira decide a classe de propriedade.

Contrato de retry: claim atomico por ``UPDATE`` com guarda de ``rowcount``,
teto de tentativas (``retry_attempts >= max_attempts`` → ``exhausted``) e backoff
exponencial — mesmo vocabulario de ``consciousness_loop`` e mesmo molde de
``engines/loop_post_commit_integration.py``.

Nunca silencie exceções: ``drain`` loga cada falha com contexto e devolve
contadores; falha de handler vira ``failed``/``exhausted`` com ``last_error``.

Concorrência: toda escrita é uma seção COMPLETA sob a guarda compartilhada do
banco (``core.db.db_write``) — o agendador drena em outra thread sobre
``bot_state.db`` e um ``commit`` solto confirmava a transação de um fechamento
de elaboração no meio dele. Com transação já aberta na conexão, nada é
confirmado aqui.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.db.aggregate_reasons import stable_failure_reason
from core.db.db_lock import db_lock, db_write

logger = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_MINUTES = 5
DEFAULT_BATCH_LIMIT = 25

# Filas canonicas do corte R1a-2.
QUEUE_ATTACHMENT_EXTRACTION = "attachment_extraction"
QUEUE_MATURATION_INBOX = "maturation_inbox"

# pending   → nunca tentado;
# running   → claim ativo; se o processo morre, ``next_at`` vence e o item
#             volta a ficar elegível (recuperação de interrupção);
# failed    → handler falhou, aguarda backoff;
# done      → processado com sucesso;
# skipped   → descarte deliberado (nada a fazer: anexo já extraído, linha
#             apagada, payload sem fonte). Terminal, sem retry;
# exhausted → esgotou ``max_attempts``. Terminal, sem retry automático.
VALID_QUEUE_STATUS = (
    "pending", "running", "done", "failed", "exhausted", "skipped",
)

# Estados que podem ser (re)ivindicados. ``running`` entra porque um claim
# interrompido só se recupera pelo vencimento do ``next_at`` gravado no claim.
RECOVERABLE_STATUS_SQL = "'pending', 'failed', 'running'"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def ensure_schema(db: Any) -> None:
    """Cria a fila se não existir. Additive; nunca derruba schema.

    INTEIRA sob a guarda compartilhada do banco (``core.db.db_lock``): da
    criação do cursor ao ``commit()``. Os chamadores — o dreno da indexação
    (``core/db/knowledge_unit_index``) e o agendador de ``main.py``, que drena
    em OUTRA thread sobre ``bot_state.db`` — chamam sem guarda própria, e o
    ``commit()`` fora da guarda confirmava a transação de um fechamento de
    elaboração na mesma conexão no MEIO do fechamento: ``status`` novo
    commitado antes do versionamento do impacto e, no caminho de falha, o
    ``rollback`` do fechamento sem o que desfazer.

    E nunca no meio de transação alheia (mesmo critério de
    ``core/db/derived_corrections.ensure_schema``): com transação aberta na
    conexão, nada é criado nem commitado — o ``commit()`` daqui confirmaria a
    transação de quem transaciona.
    """
    if not hasattr(db, "conn"):
        return
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        cursor = db.conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS processing_queue (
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
                agent_instance TEXT,
                ownership_class TEXT NOT NULL DEFAULT 'instance_global',
                origin_class TEXT,
                origin_relation_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(queue_kind, dedupe_key)
            )
            """
        )
        cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_processing_queue_due
            ON processing_queue(queue_kind, status, next_at)
            """
        )
        db.conn.commit()


def enqueue(
    db: Any,
    *,
    queue_kind: str,
    dedupe_key: str,
    payload: Optional[Dict[str, Any]] = None,
    agent_instance: Optional[str] = None,
    org_id: Optional[str] = None,
    ownership_class: str = "instance_global",
    origin_class: Optional[str] = None,
    origin_relation_id: Optional[str] = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    now: Optional[datetime] = None,
) -> Optional[int]:
    """Enfileira um item de forma idempotente (``UNIQUE(queue_kind, dedupe_key)``).

    Retorna o ``id`` quando criou; ``None`` quando já existia (dedupe) ou
    quando o item está ``exhausted`` (não re-enfileira material esgotado).

    ``agent_instance`` é obrigatório na prática: ``None`` resolve para a
    instância do processo, porque item sem instância não é atribuível e o
    dreno o recusa — deixar NULL seria criar material indrenável.
    """
    ensure_schema(db)
    if not agent_instance:
        agent_instance = _worker_instance(db, None)
    moment = now or _utc_now()
    stamp = _iso(moment)
    # Escrita COMPLETA sob a guarda compartilhada (`core.db.db_write`): a
    # insercao e o `commit` nunca caem no meio da transacao de outra operacao
    # na mesma conexao (o dreno roda em outra thread sobre `bot_state.db`), e
    # com transacao ja aberta nada e confirmado aqui — a insercao entra na
    # transacao de quem transaciona.
    with db_write(db):
        cursor = db.conn.cursor()
        try:
            cursor.execute(
                """
                INSERT OR IGNORE INTO processing_queue (
                    queue_kind, dedupe_key, payload_json, status, retry_attempts,
                    max_attempts, next_at, last_error, org_id, agent_instance,
                    ownership_class, origin_class, origin_relation_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 'pending', 0, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(queue_kind),
                    str(dedupe_key),
                    json.dumps(payload or {}, ensure_ascii=False),
                    max(1, int(max_attempts)),
                    org_id,
                    agent_instance,
                    str(ownership_class),
                    origin_class,
                    origin_relation_id,
                    stamp,
                    stamp,
                ),
            )
        except Exception as exc:
            logger.warning(
                "processing_queue.enqueue failed queue=%s key=%s error=%s",
                queue_kind,
                dedupe_key,
                exc,
            )
            raise
        if cursor.rowcount != 1:
            return None
        return int(cursor.lastrowid)


def _due_rows(
    db: Any,
    *,
    queue_kind: str,
    agent_instance: str,
    now: datetime,
    limit: int,
) -> List[int]:
    cursor = db.conn.cursor()
    cursor.execute(
        f"""
        SELECT id FROM processing_queue
        WHERE queue_kind = ? AND agent_instance = ?
          AND status IN ({RECOVERABLE_STATUS_SQL})
          AND retry_attempts < max_attempts
          AND (next_at IS NULL OR julianday(next_at) <= julianday(?))
        ORDER BY id
        LIMIT ?
        """,
        (str(queue_kind), agent_instance, _iso(now), int(limit)),
    )
    return [int(row[0]) for row in cursor.fetchall()]


def _worker_instance(db: Any, agent_instance: Optional[str]) -> str:
    """Instância do executor. Materiál de outra instância nunca é drenado."""
    if agent_instance:
        return str(agent_instance)
    from work.tenancy import current_agent_instance

    return str(current_agent_instance(db))


def _reconcile_exhausted_running(
    db: Any, *, queue_kind: str, agent_instance: str, now: datetime
) -> int:
    """Move ``running`` interrompido já sem tentativas para ``exhausted``.

    Sem isso, uma interrupção na última tentativa deixa o item em ``running``
    para sempre: a seleção exige ``retry_attempts < max_attempts`` e nunca mais
    o alcança. ``exhausted`` é terminal e visível para revisão.
    """
    # Seccao COMPLETA sob a guarda compartilhada (`core.db.db_write`): o
    # sqlite3 do Python inicia transacao em QUALQUER DML, inclusive um UPDATE
    # sem correspondencia, e a secao a fecha mesmo sem match — sem deixá-la
    # aberta segurando o lock de escrita nem confirmar a transacao alheia que
    # esteja aberta na mesma conexao.
    with db_write(db):
        cursor = db.conn.cursor()
        cursor.execute(
            """
            UPDATE processing_queue
            SET status = 'exhausted',
                last_error = COALESCE(last_error, 'interrupted_attempts_exhausted'),
                next_at = NULL,
                updated_at = ?
            WHERE queue_kind = ? AND agent_instance = ? AND status = 'running'
              AND retry_attempts >= max_attempts
              AND next_at IS NOT NULL AND julianday(next_at) <= julianday(?)
            """,
            (_iso(now), str(queue_kind), agent_instance, _iso(now)),
        )
        moved = cursor.rowcount
    if moved:
        logger.warning(
            "processing_queue: %s item(ns) interrompido(s) sem tentativas "
            "restantes em queue_kind=%s -> exhausted",
            moved, queue_kind,
        )
    return moved


def claim_due(
    db: Any,
    *,
    queue_kind: str,
    agent_instance: Optional[str] = None,
    now: Optional[datetime] = None,
    limit: int = DEFAULT_BATCH_LIMIT,
) -> List[Dict[str, Any]]:
    """Reivindica atomicamente itens vencidos (``rowcount == 1`` por item).

    Só reivindica material da **instância do executor** — uma fila compartilhada
    não pode misturar instâncias. Cada claim incrementa ``retry_attempts`` e
    agenda ``next_at`` (backoff). Um ``running`` cujo ``next_at`` venceu é um
    claim interrompido (processo morreu no meio): ele volta a ficar elegível e
    consome uma tentativa — sem isso o item ficaria preso em ``running`` para
    sempre. Quando não há tentativas restantes, é reconciliado para ``exhausted``.

    O valor de ``retry_attempts`` retornado é a **identidade da tentativa**:
    o executor deve devolvê-lo em ``mark_done``/``mark_failed``/``mark_skipped``
    para que finalizações de um executor antigo sejam rejeitadas.
    """
    ensure_schema(db)
    moment = now or _utc_now()
    instance = _worker_instance(db, agent_instance)
    _reconcile_exhausted_running(
        db, queue_kind=queue_kind, agent_instance=instance, now=moment
    )
    claimed: List[Dict[str, Any]] = []
    for item_id in _due_rows(
        db, queue_kind=queue_kind, agent_instance=instance, now=moment, limit=limit
    ):
        backoff = timedelta(minutes=DEFAULT_BACKOFF_MINUTES)
        # Um claim por secao COMPLETA (`core.db.db_write`): o UPDATE e o
        # `commit` juntos sob a guarda, e a secao fecha a transacao do UPDATE
        # mesmo sem match. O claim nunca cai no meio da transacao de outra
        # operacao na mesma conexao nem confirma uma transacao alheia aberta.
        with db_write(db):
            cursor = db.conn.cursor()
            cursor.execute(
                f"""
                UPDATE processing_queue
                SET status = 'running',
                    retry_attempts = retry_attempts + 1,
                    next_at = ?,
                    updated_at = ?
                WHERE id = ? AND queue_kind = ? AND agent_instance = ?
                  AND status IN ({RECOVERABLE_STATUS_SQL})
                  AND retry_attempts < max_attempts
                  AND (next_at IS NULL OR julianday(next_at) <= julianday(?))
                """,
                (
                    _iso(moment + backoff), _iso(moment), item_id,
                    str(queue_kind), instance, _iso(moment),
                ),
            )
            applied = cursor.rowcount == 1
        if not applied:
            continue
        row = _fetch(db, item_id)
        if row:
            claimed.append(row)
    return claimed


def _fetch(db: Any, item_id: int) -> Optional[Dict[str, Any]]:
    cursor = db.conn.cursor()
    cursor.execute("SELECT * FROM processing_queue WHERE id = ?", (int(item_id),))
    row = cursor.fetchone()
    if not row:
        return None
    cols = [d[0] for d in cursor.description]
    data = dict(zip(cols, row))
    try:
        data["payload"] = json.loads(data.pop("payload_json") or "{}")
    except (TypeError, ValueError):
        data["payload"] = {}
    return data


def _finalize(
    db: Any,
    item_id: int,
    *,
    expected_attempt: int,
    status: str,
    last_error: Optional[str],
    now: datetime,
) -> bool:
    """Aplica um destino final SOMENTE se a tentativa ainda for a proprietária.

    Duas condições, ambas obrigatórias:
    - ``retry_attempts`` é a identidade da tentativa: o claim o incrementa e o
      executor carrega o valor. Se outro executor reivindicou o item (o
      ``next_at`` venceu), a finalização antiga vira no-op;
    - o item precisa ainda estar ``running``. Sem isso, a MESMA tentativa
      poderia sobrescrever um destino terminal (``exhausted`` → ``done``).

    A atualização e o ``commit`` são uma seção COMPLETA sob a guarda
    compartilhada (``core.db.db_write``): a finalização nunca cai no meio da
    transação de outra operação na mesma conexão e nunca confirma uma
    transação alheia já aberta (o dreno roda em outra thread sobre
    ``bot_state.db``).
    """
    with db_write(db):
        cursor = db.conn.cursor()
        cursor.execute(
            """
            UPDATE processing_queue
            SET status = ?, next_at = ?, last_error = ?, updated_at = ?
            WHERE id = ? AND retry_attempts = ? AND status = 'running'
            """,
            (
                status,
                None,
                last_error,
                _iso(now),
                int(item_id),
                int(expected_attempt),
            ),
        )
        applied = cursor.rowcount == 1
    if not applied:
        logger.warning(
            "processing_queue: finalização obsoleta rejeitada item_id=%s "
            "tentativa_esperada=%s status_desejado=%s",
            item_id, expected_attempt, status,
        )
    return applied


def mark_done(
    db: Any,
    item_id: int,
    *,
    expected_attempt: int,
    now: Optional[datetime] = None,
) -> bool:
    """Sucesso. Retorna ``False`` quando a tentativa já foi superada."""
    return _finalize(
        db,
        item_id,
        expected_attempt=expected_attempt,
        status="done",
        last_error=None,
        now=now or _utc_now(),
    )


def mark_skipped(
    db: Any,
    item_id: int,
    *,
    expected_attempt: int,
    now: Optional[datetime] = None,
) -> bool:
    """Descarte deliberado: terminal, sem retry e sem ``last_error``.

    Diferente de ``done``, nada foi produzido; diferente de ``failed``, não é
    erro. Sem este destino o item ficaria preso em ``running`` para sempre.
    """
    return _finalize(
        db,
        item_id,
        expected_attempt=expected_attempt,
        status="skipped",
        last_error=None,
        now=now or _utc_now(),
    )


def mark_failed(
    db: Any,
    item_id: int,
    *,
    error: str,
    expected_attempt: int,
    now: Optional[datetime] = None,
    backoff_minutes: Optional[int] = None,
) -> Dict[str, Any]:
    """Registra falha; esgota quando ``retry_attempts >= max_attempts``.

    Retorna o estado resultante. ``status='stale'`` significa que a tentativa
    já foi superada por outro executor e nada foi alterado.
    """
    moment = now or _utc_now()
    row = _fetch(db, item_id)
    if row is None:
        raise ValueError("processing_queue_item_missing")
    retry_attempts = int(row.get("retry_attempts") or 0)
    max_attempts = int(row.get("max_attempts") or DEFAULT_MAX_ATTEMPTS)
    if retry_attempts != int(expected_attempt):
        logger.warning(
            "processing_queue: falha obsoleta rejeitada item_id=%s "
            "tentativa_esperada=%s tentativa_atual=%s",
            item_id, expected_attempt, retry_attempts,
        )
        return {
            "status": "stale",
            "retry_attempts": retry_attempts,
            "max_attempts": max_attempts,
        }
    if str(row.get("status") or "") != "running":
        # Destino terminal já aplicado (ex.: reconciliado para ``exhausted``):
        # a mesma tentativa não pode sobrescrevê-lo.
        logger.warning(
            "processing_queue: falha tardia rejeitada item_id=%s status_atual=%s",
            item_id, row.get("status"),
        )
        return {
            "status": "stale",
            "retry_attempts": retry_attempts,
            "max_attempts": max_attempts,
        }
    exhausted = retry_attempts >= max_attempts
    minutes = (
        backoff_minutes
        if backoff_minutes is not None
        else DEFAULT_BACKOFF_MINUTES * (2 ** max(0, retry_attempts - 1))
    )
    next_at = None if exhausted else _iso(moment + timedelta(minutes=int(minutes)))
    status = "exhausted" if exhausted else "failed"
    # Atualização e `commit` numa seção COMPLETA (`core.db.db_write`): mesma
    # guarda da finalização, sem cair no meio da transação de outra operação
    # na mesma conexão nem confirmar uma transação alheia já aberta.
    with db_write(db):
        cursor = db.conn.cursor()
        cursor.execute(
            """
            UPDATE processing_queue
            SET status = ?, last_error = ?, next_at = ?, updated_at = ?
            WHERE id = ? AND retry_attempts = ? AND status = 'running'
            """,
            (status, str(error)[:500], next_at, _iso(moment), int(item_id), int(expected_attempt)),
        )
        applied = cursor.rowcount == 1
    if not applied:
        return {
            "status": "stale",
            "retry_attempts": retry_attempts,
            "max_attempts": max_attempts,
        }
    return {"status": status, "retry_attempts": retry_attempts, "max_attempts": max_attempts}


def drain(
    db: Any,
    *,
    queue_kind: str,
    handler: Callable[[Any, Dict[str, Any]], Any],
    agent_instance: Optional[str] = None,
    now: Optional[datetime] = None,
    limit: int = DEFAULT_BATCH_LIMIT,
) -> Dict[str, int]:
    """Executa o ``handler`` sobre itens vencidos com retry/backoff.

    Drena somente o material da instância do executor. Sucesso → ``done``;
    falha → ``failed`` com backoff exponencial e ``exhausted`` após
    ``max_attempts``; ``{"skip": True}`` → ``skipped`` (terminal, para o item
    não ficar preso em ``running``).

    Cada finalização carrega a identidade da tentativa (``retry_attempts`` no
    momento do claim). Se outro executor reivindicou o item nesse meio, a
    finalização vira no-op e é contada em ``stale`` — um executor antigo
    nunca sobrescreve o resultado de um mais novo.
    """
    moment = now or _utc_now()
    instance = _worker_instance(db, agent_instance)
    counts = {
        "processed": 0, "done": 0, "failed": 0, "exhausted": 0,
        "skipped": 0, "stale": 0,
    }
    for item in claim_due(
        db, queue_kind=queue_kind, agent_instance=instance, now=moment, limit=limit
    ):
        counts["processed"] += 1
        attempt = int(item.get("retry_attempts") or 0)
        try:
            outcome = handler(db, item) or {}
        except Exception as exc:
            logger.warning(
                "processing_queue.drain handler failed queue=%s item_id=%s error=%s",
                queue_kind,
                item.get("id"),
                exc,
            )
            state = mark_failed(
                db,
                int(item["id"]),
                error=str(exc),
                expected_attempt=attempt,
                now=moment,
            )
            if state["status"] == "stale":
                counts["stale"] += 1
            elif state["status"] == "exhausted":
                counts["exhausted"] += 1
            else:
                counts["failed"] += 1
            continue
        if isinstance(outcome, dict) and outcome.get("skip"):
            applied = mark_skipped(
                db, int(item["id"]), expected_attempt=attempt, now=moment
            )
            counts["skipped" if applied else "stale"] += 1
            continue
        if isinstance(outcome, dict) and outcome.get("finalized"):
            # O handler já gravou anexo + fila na mesma transação, sob
            # validação de posse. Não finalizar de novo.
            if outcome.get("stale"):
                counts["stale"] += 1
            else:
                counts["done"] += 1
            continue
        applied = mark_done(db, int(item["id"]), expected_attempt=attempt, now=moment)
        counts["done" if applied else "stale"] += 1
    return counts


# ---------------------------------------------------------------------------
# Agregados globais auditaveis por instancia (M2, item 5)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AggregateStatsScope:
    """Escopo JA VALIDADO de um agregado global (M2, item 5).

    ``level`` e ``operator`` (total cross-Relation da instancia) ou
    ``relation`` (recorte da propria Relation). A instancia sempre veio
    conferida contra o vinculo confiavel do servidor: aqui nao ha claim,
    ha escopo resolvido — e quem consulta so enxerga o que esse escopo
    autoriza.
    """

    agent_instance: str
    level: str = "operator"
    relation_id: Optional[str] = None

    def where(self) -> Tuple[str, Tuple[Any, ...]]:
        """Filtro SQL fail-closed do recorte de Relation (vazio no operador)."""
        if self.relation_id:
            return " AND origin_relation_id = ?", (str(self.relation_id),)
        return "", ()


SCOPE_REQUIRED = "relation_scope_required_for_production"


def _trusted_admin_user_id() -> Optional[str]:
    """Identidade administrativa CONFiAVEL do servidor (config da instalacao).

    Nunca vem da chamada: e a identidade configurada da instancia
    (``instance_config.ADMIN_USER_ID``). Indisponivel = sem admin
    (fail-closed) — a regra legada nunca abre por claim do chamador.
    """
    try:
        from instance_config import ADMIN_USER_ID
    except ImportError:  # pragma: no cover - config ausente e fail-closed.
        return None
    return str(ADMIN_USER_ID)


def resolve_stats_scope(
    db: Any,
    *,
    agent_instance: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> AggregateStatsScope:
    """Escopo autorizado do agregado sob CONTEXTO DE PARTICIPANTE (M2, item 5).

    Regra de autorizacao do agregado global (M2, item 5):

    1. **Instancia validada** — o ``agent_instance`` recebido e CLAIM e so
       resolve quando igual ao vinculo confiavel do servidor
       (``engines.interiority_scope.bind_instance`` +
       ``authenticated_instance``, mesma cadeia de
       ``core/db/relation_scope``). Claim de outra instancia recusa com
       ``agent_instance_authentication_mismatch``: a instancia alegada nunca
       e consultada, nem quando ela existe no banco.
    2. **Participante obrigatorio** — esta interface RECEBE contexto de
       participante e nada concede sem ele: sem participante nao ha posse a
       conferir e o pedido recusa com a sentinela canonica
       (``relation_scope_required_for_production``). A chamada interna do
       servidor tem interface PROPRIA e privilegiada
       (``resolve_internal_stats_scope`` / ``internal_stats*``), que nao
       aceita contexto de participante: omitir identidade aqui nunca a
       alcanca.
    3. **Nivel operador** (``level="operator"``) — total cross-Relation da
       instancia: so o ADMIN da instancia, decidido pela identidade
       administrativa CONFiAVEL DO SERVIDOR (``_trusted_admin_user_id`` =
       ``instance_config.ADMIN_USER_ID``), nunca por um ``admin_user_id``
       informado na chamada — as superficies do agregado nem recebem esse
       parametro. Uma Relation nunca le o total. A DECISAO DE ESCOPO escolhe
       o nivel operador ANTES do nivel Relation: o admin com Relation propria
       ativa (ou inelegivel) continua lendo o total da instancia, como
       documentado — a Relation do admin nunca rebaixa o operador ao recorte.
    4. **Nivel Relation** (``level="relation"``) — claim de Relation com
       posse VERIFICADA sob a instancia validada (mesma verificacao de
       ``core/db/relation_scope``: fail-closed, sem oraculo de existencia).
       O recorte conta apenas as linhas carimbadas com a propria Relation:
       nunca as de outra Relation, nunca as globais da instancia e nunca o
       legado.

    ``participant_user_id`` sem ``relation_id`` resolve a Relation do
    proprio participante (ou recusa), EXCETO o admin confiavel, que sem
    claim recebe o nivel operador mesmo com Relation propria. Um
    ``relation_id`` EXPLICITO continua sendo claim sempre VERIFICADO (tambem
    do admin): posse comprovada recorta a Relation pedida — o admin estreita
    por pedido proprio, nunca por resolucao implicita — e claim de Relation
    alheia, de outra instancia ou inexistente recusa com a sentinela canonica.
    ``relation_id`` sem participante recusa — sem participante nao ha posse a
    conferir. Participante sem Relation resolvida e sem regra de legado tambem
    recusa: nunca o total.
    """
    from engines.interiority_scope import authenticated_instance, bind_instance

    bound = bind_instance(db, None)
    instance = authenticated_instance(db, claimed=agent_instance, bound=bound)
    claim = str(relation_id or "").strip()
    participant = str(participant_user_id or "").strip()
    if not participant:
        # Omissao de identidade nunca concede privilegios: sem participante
        # nao ha posse a conferir, e o caminho interno e OUTRA interface.
        raise ValueError(SCOPE_REQUIRED)
    admin = _trusted_admin_user_id()
    if not claim and admin is not None and participant == admin:
        # Nivel operador ANTES do nivel Relation: o admin decidido pela
        # identidade administrativa CONFIAVEL DO SERVIDOR le o total da
        # instancia mesmo tendo Relation propria ativa (ou inelegivel) — a
        # regra documentada. Sem claim de Relation nao ha o que validar: a
        # instancia ja veio conferida e a identidade comparada e a da
        # configuracao do servidor, nunca um claim de chamada. So um claim
        # EXPLICITO de relation_id segue para a verificacao de posse abaixo.
        return AggregateStatsScope(agent_instance=instance)
    from core.db.relation_scope import resolve_relation_query_scope

    scope = resolve_relation_query_scope(
        db,
        participant,
        relation_id=claim or None,
        agent_instance=instance,
        admin_user_id=_trusted_admin_user_id(),
        bound_instance=bound,
    )
    if not scope.allowed:
        raise ValueError(str(scope.denied))
    if scope.relation_id:
        return AggregateStatsScope(
            agent_instance=instance,
            level="relation",
            relation_id=str(scope.relation_id),
        )
    if scope.legacy_admin:
        return AggregateStatsScope(agent_instance=instance)
    # Fail-closed defensivo: participante sem Relation resolvida nunca cai
    # no total cross-Relation.
    raise ValueError(SCOPE_REQUIRED)


def resolve_internal_stats_scope(
    db: Any, *, bound_instance: Optional[str] = None
) -> AggregateStatsScope:
    """Interface INTERNA PRIVILEGIADA do agregado (chamada do servidor).

    Separada da interface que recebe contexto de participante
    (``resolve_stats_scope``): esta funcao nao aceita NENHUM contexto de
    participante — sem ``participant_user_id``, sem ``relation_id``, sem
    ``admin_user_id``. A prova de chamada interna e estrutural: so codigo do
    servidor alcanca o total cross-Relation da instancia sem participante;
    quem tem contexto de participante usa a outra interface, que sem
    identidade recusa e so concede o total ao admin decidido pela
    identidade administrativa confiavel do servidor.

    ``bound_instance`` e vinculo de servidor (``bind_instance``), nunca
    claim de cliente.
    """
    from engines.interiority_scope import authenticated_instance, bind_instance

    bound = bind_instance(db, bound_instance)
    instance = authenticated_instance(db, claimed=None, bound=bound)
    return AggregateStatsScope(agent_instance=instance)


def stats_for_scope(
    db: Any, scope: AggregateStatsScope, queue_kind: Optional[str] = None
) -> Dict[str, int]:
    """Contagem por status DENTRO do escopo ja validado (fila e projecao
    consultam o MESMO escopo). Linhas sem carimbo de instancia nunca entram
    (o filtro e sempre por ``agent_instance``)."""
    ensure_schema(db)
    extra, params = scope.where()
    cursor = db.conn.cursor()
    if queue_kind:
        cursor.execute(
            "SELECT status, COUNT(*) FROM processing_queue "
            f"WHERE agent_instance = ? AND queue_kind = ?{extra} GROUP BY status",
            (scope.agent_instance, str(queue_kind), *params),
        )
    else:
        cursor.execute(
            "SELECT status, COUNT(*) FROM processing_queue "
            f"WHERE agent_instance = ?{extra} GROUP BY status",
            (scope.agent_instance, *params),
        )
    return {str(status): int(n) for status, n in cursor.fetchall()}


QUEUE_STATS_AGGREGATE_KEY = "processing_queue_stats"


def stats_report_for_scope(
    db: Any, scope: AggregateStatsScope, queue_kind: Optional[str] = None
) -> Dict[str, Any]:
    """Envelope auditavel do agregado sob o escopo ja validado (M2, item 5).

    Declara instancia, nivel (``scope``: ``instance``/``relation``),
    ``relation_id`` quando e o recorte de uma Relation, recorte
    (``queue_kind``) e o tratamento do legado ao lado das contagens. Somente
    metadados: nunca ``payload_json``, ``dedupe_key`` nem ``last_error``.

    ``legacy_unscoped`` e sempre ``None``: a contagem GLOBAL do banco (linhas
    sem instancia, nao atributiveis — inclusive legado de outras instancias
    em banco compartilhado) NAO e exposta por nenhum escopo por instancia,
    nem pelo interno privilegiado — um operador vinculado a UMA instancia
    nunca le contagem de legado que possa incluir a de outra. A chave fica
    explicitamente vazia em todos os escopos e nunca e somada a nenhuma
    conta; o legado tambem nunca entra nas contagens.

    Fail-closed: schema legado sem as colunas de escopo, ou falha de
    consulta, devolvem ``available: False`` com motivo estavel — nunca uma
    contagem global silenciosa.
    """
    base: Dict[str, Any] = {
        "aggregate_key": QUEUE_STATS_AGGREGATE_KEY,
        "agent_instance": scope.agent_instance,
        "queue_kind": str(queue_kind) if queue_kind else None,
        "scope": "relation" if scope.relation_id else "instance",
    }
    if scope.relation_id:
        base["relation_id"] = str(scope.relation_id)
    try:
        ensure_schema(db)
        cursor = db.conn.cursor()
        columns = {
            row[1] for row in cursor.execute("PRAGMA table_info(processing_queue)")
        }
        if "agent_instance" not in columns:
            raise ValueError("instance_scope_column_missing")
        if scope.relation_id and "origin_relation_id" not in columns:
            raise ValueError("relation_scope_column_missing")
        counts = stats_for_scope(db, scope, queue_kind)
    except Exception as exc:
        # Motivo SO da lista permitida: texto de excecao (que pode carregar
        # conteudo do banco) nunca entra em ``reason`` nem no log.
        reason = stable_failure_reason(exc, "queue_stats_query_failed")
        logger.warning(
            "processing_queue.stats_report indisponivel reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return {**base, "available": False, "reason": reason}
    return {
        **base,
        "available": True,
        "counts": counts,
        "counts_total": sum(counts.values()),
        # Contagem global de legado NUNCA exposta por escopo por instancia
        # (banco compartilhado incluiria legado de outras instancias): a
        # chave fica explicitamente vazia para todos os niveis.
        "legacy_unscoped": None,
        "text_free": True,
        "captured_at": _iso(_utc_now()),
    }


def stats(
    db: Any,
    queue_kind: Optional[str] = None,
    *,
    agent_instance: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> Dict[str, int]:
    """Contagem por status sob escopo AUTORIZADO (M2, item 5).

    Superficie de PARTICIPANTE: exige identidade de participante e nunca
    concede o total sem ela (sem participante, ``ValueError`` com a sentinela
    canonica — a omissao de identidade nao concede privilegios; a chamada
    interna do servidor usa ``internal_stats``). A contagem nunca cruza
    instancias e nunca cruza Relations sem autorizacao: o escopo e resolvido
    e validado no servidor (``resolve_stats_scope``) — o ``agent_instance``
    do chamador vale como pedido, e um pedido que contradiz o vinculo
    confiavel e recusado (``ValueError("agent_instance_authentication_mismatch")``),
    mesmo quando a instancia alegada existe no banco. Relacoes distintas
    recebem recortes distintos: o nivel Relation conta so a propria Relation.

    Nao ha parametro de admin nesta superficie: o nivel operador so cabe ao
    admin decidido pela identidade administrativa confiavel do servidor — e
    cabe a ele MESMO tendo Relation propria ativa (sem claim explicito de
    ``relation_id``, o admin le o total da instancia; o claim explicito,
    sempre verificado, recorta a Relation pedida).
    Linhas sem carimbo de instancia (legado) ficam FORA da conta
    (fail-closed). A forma do retorno (``status -> contagem``) e a mesma de
    sempre; recusa de escopo e falha de consulta propagam — nunca viram
    contagem global silenciosa.
    """
    scope = resolve_stats_scope(
        db,
        agent_instance=agent_instance,
        participant_user_id=participant_user_id,
        relation_id=relation_id,
    )
    return stats_for_scope(db, scope, queue_kind)


def internal_stats(
    db: Any,
    queue_kind: Optional[str] = None,
    *,
    bound_instance: Optional[str] = None,
) -> Dict[str, int]:
    """Contagem por status da interface INTERNA PRIVILEGIADA (M2, item 5).

    Chamada do servidor (observabilidade da propria instancia), separada da
    superficie de participante: nao aceita ``participant_user_id``,
    ``relation_id`` nem ``admin_user_id`` — so codigo do servidor alcanca o
    total cross-Relation sem participante (``resolve_internal_stats_scope``).
    Linhas sem carimbo de instancia (legado) continuam FORA da conta.
    """
    return stats_for_scope(
        db, resolve_internal_stats_scope(db, bound_instance=bound_instance), queue_kind
    )


def stats_report(
    db: Any,
    queue_kind: Optional[str] = None,
    *,
    agent_instance: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Envelope auditavel do agregado de estatisticas da fila (M2, item 5).

    Superficie de PARTICIPANTE: mesmo escopo autorizado de ``stats`` (identidade
    de participante obrigatoria, claim de instancia validado contra o vinculo
    do servidor; recorte de Relation verificado; admin confiavel do servidor
    lendo o total da instancia mesmo com Relation propria ativa), declarado no
    envelope junto
    das contagens. Recusa de escopo responde ``available: False`` com a
    sentinela canonica e ``scope: "refused"``, sem ecoar o claim como se fosse
    instancia validada e sem nenhuma contagem — a recusa e observavel, o dado
    nao.
    """
    try:
        scope = resolve_stats_scope(
            db,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
    except Exception as exc:
        # Motivo SO da lista permitida: texto de excecao (que pode carregar
        # conteudo do banco) nunca entra em ``reason`` nem no log.
        reason = stable_failure_reason(exc, "queue_stats_query_failed")
        logger.warning(
            "processing_queue.stats_report escopo recusado reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return {
            "aggregate_key": QUEUE_STATS_AGGREGATE_KEY,
            "agent_instance": None,
            "queue_kind": str(queue_kind) if queue_kind else None,
            "scope": "refused",
            "available": False,
            "reason": reason,
            "text_free": True,
        }
    return stats_report_for_scope(db, scope, queue_kind)


def internal_stats_report(
    db: Any,
    queue_kind: Optional[str] = None,
    *,
    bound_instance: Optional[str] = None,
) -> Dict[str, Any]:
    """Envelope auditavel do agregado da interface INTERNA PRIVILEGIADA.

    Chamada do servidor (observabilidade da propria instancia), separada da
    superficie de participante: nao aceita ``participant_user_id``,
    ``relation_id`` nem ``admin_user_id``. Mesmo envelope de
    ``stats_report_for_scope`` — inclusive ``legacy_unscoped`` sempre ``None``:
    nem a interface interna le contagem global de legado de banco
    compartilhado.
    """
    return stats_report_for_scope(
        db, resolve_internal_stats_scope(db, bound_instance=bound_instance), queue_kind
    )
