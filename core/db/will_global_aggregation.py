"""Agregado global de vontade auditavel por instancia (M2, ``will_global_aggregation``).

Este modulo entrega o AGREGADO DE VONTADE GLOBAL declarado no mapa de
``core/db/cognitive_ownership`` (dominio ``will_global_aggregation``, chave de
proveniencia ``aggregate_provenance``): as contribuicoes numericas LIMITADAS
das Relations e a contagem das fontes internas globais do metabolismo de
vontade — sempre sob escopo resolvido e VALIDADO no servidor, sempre por
instancia.

Garantias (espelho do agregado de fila/indexacao de ``core/db/processing_queue``):

- **Escopo validado no servidor** — a cadeia de autorizacao e a MESMA do
  agregado da fila (``resolve_stats_scope`` / ``resolve_internal_stats_scope``,
  implementacao unica: os dois agregados nunca divergem). O ``agent_instance``
  recebido e CLAIM e so resolve igual ao vinculo confiavel do servidor; claim
  divergente recusa (``agent_instance_authentication_mismatch``).
- **Duas interfaces separadas** — a interface de PARTICIPANTE
  (``will_global_aggregate_report``) exige identidade de participante e sem
  ela recusa com a sentinela canonica (a omissao de identidade nunca concede
  privilegios); o nivel operador (total cross-Relation da instancia) so cabe
  ao admin decidido pela identidade administrativa CONFiAVEL DO SERVIDOR
  (``instance_config.ADMIN_USER_ID``) — as superficies aqui nem recebem um
  ``admin_user_id`` de chamada. A interface INTERNA PRIVILEGIADA
  (``internal_will_global_aggregate_report``) e chamada do servidor e nao
  aceita contexto de participante.
- **Isolamento entre instancias e Relations** — o nivel Relation so le as
  contribuicoes da PROPRIA Relation; nunca as de outra Relation, nunca as
  globais da instancia e nunca o legado. As fontes internas globais so saem
  no nivel operador.
- **Nada de texto privado, nada de identificadores** — o envelope carrega so
  contagens, escores numericos limitados e proveniencia text-free: nunca
  ``signal_summary``, ``source``, ``user_id``, ``relation_id`` de terceiros
  nem ``source_relation_ids``. ``text_free: True`` e verificado por teste.
- **Legado conservador** — linhas sem carimbo de instancia (NULL) ou sem
  carimbo de escopo nunca entram em conta alguma (fail-closed) e a contagem
  global de legado nunca e exposta: ``legacy_unscoped`` existe sempre como
  ``None``.
- **Falha e recusa, nunca substituicao silenciosa** — schema legado sem as
  colunas de escopo, ou falha de consulta, devolvem ``available: False`` com
  motivo estavel; o agregado e recomputado na leitura e nunca e substituido
  por uma conta global ou por uma media neutra fabricada. O motivo e sempre
  um token da lista permitida (``core/db/aggregate_reasons``): texto de
  excecao — que pode carregar conteudo do banco — nunca aparece em ``reason``
  nem no log, e o log guarda so o motivo estavel e a classe do erro.

Este modulo nao autentica o principal (contrato M0): quem expor a interface de
participante DEVE passar ``participant_user_id``. Nada e persistido aqui —
tudo e recomputado na leitura. Nenhuma politica de seguranca existente e
alterada; a autorizacao coberta aqui e a da superficie nova do agregado.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from core.db.aggregate_reasons import stable_failure_reason
from engines.will_scope import GLOBAL_SCOPE, RELATION_SCOPE, table_columns

logger = logging.getLogger(__name__)

WILL_GLOBAL_AGGREGATE_KEY = "will_global_aggregation"

# Contribuicao LIMITADA por Relation: so as N linhas mais recentes de cada
# Relation pesam (o campo agregado nunca cresce sem limite com o historico).
PER_RELATION_LIMIT = 10

SIGNALS_TABLE = "agent_will_message_signals"
INTERNAL_GLOBAL_TABLES = (
    "agent_will_states",
    "agent_will_pressure_state",
    "agent_will_pulse_events",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class WillAggregateScope:
    """Escopo JA VALIDADO do agregado de vontade global (M2).

    ``level`` e ``operator`` (total cross-Relation da instancia) ou
    ``relation`` (recorte da propria Relation). A instancia sempre veio
    conferida contra o vinculo confiavel do servidor: aqui nao ha claim, ha
    escopo resolvido — e quem consulta so enxerga o que esse escopo autoriza.
    """

    agent_instance: str
    level: str = "operator"
    relation_id: Optional[str] = None

    def where(self) -> Tuple[str, Tuple[Any, ...]]:
        """Filtro SQL fail-closed do recorte de Relation (vazio no operador)."""
        if self.relation_id:
            return " AND relation_id = ?", (str(self.relation_id),)
        return "", ()


def _adopt(scope: Any) -> WillAggregateScope:
    """Adota o escopo ja validado da cadeia canonica (mesmo nivel/Relation)."""
    return WillAggregateScope(
        agent_instance=str(scope.agent_instance),
        level=str(scope.level),
        relation_id=scope.relation_id,
    )


def resolve_will_aggregate_scope(
    db: Any,
    *,
    agent_instance: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    relation_id: Optional[str] = None,
) -> WillAggregateScope:
    """Escopo autorizado do agregado sob CONTEXTO DE PARTICIPANTE (M2).

    Reusa a cadeia canonica do agregado da fila
    (``core.db.processing_queue.resolve_stats_scope`` — implementacao unica da
    regra de autorizacao de agregados globais):

    1. instancia validada contra o vinculo confiavel do servidor — claim
       divergente recusa (``agent_instance_authentication_mismatch``), mesmo
       com a instancia alegada existindo no banco;
    2. participante obrigatorio — sem identidade, recusa com a sentinela
       canonica (``relation_scope_required_for_production``); a chamada
       interna do servidor e OUTRA interface;
    3. nivel ``operator`` (total cross-Relation) so do admin decidido pela
       identidade administrativa confiavel do servidor
       (``instance_config.ADMIN_USER_ID``), MESMO com Relation propria ativa;
    4. nivel ``relation``: claim de Relation com posse VERIFICADA sob a
       instancia validada (fail-closed, sem oraculo de existencia) — so as
       linhas da propria Relation.
    """
    from core.db.processing_queue import resolve_stats_scope

    return _adopt(
        resolve_stats_scope(
            db,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
    )


def resolve_internal_will_aggregate_scope(
    db: Any, *, bound_instance: Optional[str] = None
) -> WillAggregateScope:
    """Interface INTERNA PRIVILEGIADA do agregado (chamada do servidor).

    Separada da interface que recebe contexto de participante
    (``resolve_will_aggregate_scope``): esta funcao nao aceita NENHUM contexto
    de participante — sem ``participant_user_id``, sem ``relation_id``, sem
    ``admin_user_id``. A prova de chamada interna e estrutural: so codigo do
    servidor alcanca o total cross-Relation da instancia sem participante.
    ``bound_instance`` e vinculo de servidor, nunca claim de cliente.
    """
    from core.db.processing_queue import resolve_internal_stats_scope

    return _adopt(resolve_internal_stats_scope(db, bound_instance=bound_instance))


def _require_scope_columns(cursor: Any, table: str) -> None:
    """Exige colunas de escopo na tabela lida (schema legado e recusa).

    Fail-closed deliberado: sem carimbo de instancia/Relation a consulta nao
    garante isolamento, entao o agregado inteiro recusa — nunca uma contagem
    parcial que esconderia linhas cruzadas.
    """
    columns = table_columns(cursor, table)
    if "agent_instance" not in columns:
        raise ValueError("instance_scope_column_missing")
    if not {"scope_kind", "relation_id"}.issubset(columns):
        raise ValueError("relation_scope_column_missing")


def bounded_relation_contributions(
    db: Any,
    scope: WillAggregateScope,
    *,
    cycle_id: Optional[str] = None,
    per_relation_limit: int = PER_RELATION_LIMIT,
) -> Dict[str, Any]:
    """Contribuicoes numericas LIMITADAS das Relations sob o escopo validado.

    Mesma matematica do campo relacional agregado do Will (media por Relation
    das ``per_relation_limit`` linhas mais recentes e media entre Relations),
    agora declarada e escopada: linhas so contam quando carimbadas com a
    instancia VALIDADA, ``scope_kind = 'relation'`` e Relation NAO nula. Linhas
    sem carimbo de instancia (legado), linhas globais/legadas sem Relation e
    linhas inconsistentes ficam FORA (fail-closed) — e nada delas e exposto.

    Retorno text-free e sem identificadores: contagens, escores normalizados e
    os rotulos fixos de dominancia (vocabulario fechado). Nunca
    ``source_relation_ids``, ``signal_summary``, ``source`` ou ``user_id``.
    Sem contribuicoes no escopo, os escores sao a base neutra documentada e as
    contagens sao zero — nunca dados de outro escopo.
    """
    from will_engine import WILL_ORDER, _normalize_scores_generic, _rank_wills_generic

    cursor = db.conn.cursor()
    _require_scope_columns(cursor, SIGNALS_TABLE)
    extra, params = scope.where()
    cycle_sql = " AND cycle_id = ?" if cycle_id else ""
    query = (
        "SELECT relation_id, saber_delta, relacionar_delta, expressar_delta "
        f"FROM {SIGNALS_TABLE} "
        "WHERE agent_instance = ? AND scope_kind = ? AND relation_id IS NOT NULL"
        f"{extra}{cycle_sql} "
        "ORDER BY created_at DESC, id DESC"
    )
    bindings: Tuple[Any, ...] = (scope.agent_instance, RELATION_SCOPE, *params)
    if cycle_id:
        bindings = (*bindings, str(cycle_id))

    grouped: Dict[str, list] = {}
    for row in cursor.execute(query, bindings).fetchall():
        relation_id = str(row["relation_id"] or "")
        if not relation_id:
            continue
        entries = grouped.setdefault(relation_id, [])
        if len(entries) < per_relation_limit:
            entries.append(row)

    relation_means = [
        {
            will_name: sum(float(row[f"{will_name}_delta"] or 0.0) for row in rows)
            / len(rows)
            for will_name in WILL_ORDER
        }
        for rows in grouped.values()
    ]
    if relation_means:
        averaged = {
            will_name: sum(item[will_name] for item in relation_means)
            / len(relation_means)
            for will_name in WILL_ORDER
        }
    else:
        averaged = {will_name: 0.0 for will_name in WILL_ORDER}
    scores = _normalize_scores_generic(averaged)
    ranked = _rank_wills_generic(scores)
    return {
        "relation_count": len(grouped),
        "signal_count": sum(len(rows) for rows in grouped.values()),
        "scores": scores,
        "dominant_will": ranked[0],
        "secondary_will": ranked[1],
        "constrained_will": ranked[-1],
    }


def _internal_global_counts(db: Any, scope: WillAggregateScope) -> Dict[str, int]:
    """Contagem das fontes internas GLOBAIS da instancia (so nivel operador).

    Contagens text-free de ``agent_will_states``/``agent_will_pressure_state``/
    ``agent_will_pulse_events`` carimbados como globais da instancia — nunca
    linhas de Relation, nunca legado sem carimbo. A Relation nao le estas
    contagens: material interno da instancia nao entra no recorte dela.
    """
    cursor = db.conn.cursor()
    counts: Dict[str, int] = {}
    for table in INTERNAL_GLOBAL_TABLES:
        _require_scope_columns(cursor, table)
        cursor.execute(
            f"SELECT COUNT(*) FROM {table} "
            "WHERE agent_instance = ? AND scope_kind = ? AND relation_id IS NULL",
            (scope.agent_instance, GLOBAL_SCOPE),
        )
        counts[table] = int(cursor.fetchone()[0])
    return counts


def will_global_aggregate_report_for_scope(
    db: Any, scope: WillAggregateScope, *, cycle_id: Optional[str] = None
) -> Dict[str, Any]:
    """Envelope auditavel do agregado de vontade global sob escopo validado.

    Declara instancia, nivel (``scope``: ``instance``/``relation``, com
    ``relation_id`` no recorte), filtro de ``cycle_id``, contribuicoes
    limitadas (``counts``/``scores``), contagem das fontes internas (so
    operador), proveniencia (``aggregate_provenance``) e o tratamento do
    legado. ``legacy_unscoped`` e sempre ``None``: a contagem global do banco
    (linhas sem instancia, nao atributiveis — inclusive legado de outras
    instancias em banco compartilhado) NUNCA e exposta por nenhum escopo por
    instancia, nem pelo interno privilegiado.

    Fail-closed: schema legado sem colunas de escopo, ou falha de consulta,
    devolvem ``available: False`` com motivo estavel — nunca um agregado
    global silencioso, nunca uma media neutra no lugar do erro. O motivo vem
    SEMPRE da lista permitida de ``core/db/aggregate_reasons``: texto de
    excecao (que pode carregar conteudo do banco) nunca aparece em ``reason``
    nem no log.
    """
    base: Dict[str, Any] = {
        "aggregate_key": WILL_GLOBAL_AGGREGATE_KEY,
        "agent_instance": scope.agent_instance,
        "scope": "relation" if scope.relation_id else "instance",
        "cycle_id": str(cycle_id) if cycle_id else None,
    }
    if scope.relation_id:
        base["relation_id"] = str(scope.relation_id)
    try:
        contributions = bounded_relation_contributions(db, scope, cycle_id=cycle_id)
        internal_counts = (
            _internal_global_counts(db, scope) if scope.level == "operator" else None
        )
    except Exception as exc:
        # Motivo SO da lista permitida (``core/db/aggregate_reasons``): o
        # texto da excecao — que pode carregar conteudo do banco (ex.:
        # ``ValueError`` de conversao de um valor textual) — nunca entra em
        # ``reason`` nem no log.
        reason = stable_failure_reason(exc, "will_global_aggregate_query_failed")
        logger.warning(
            "will_global_aggregation indisponivel reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return {**base, "available": False, "reason": reason, "text_free": True}
    return {
        **base,
        "available": True,
        "counts": {
            "relation_count": contributions["relation_count"],
            "signal_count": contributions["signal_count"],
        },
        "scores": contributions["scores"],
        "dominant_will": contributions["dominant_will"],
        "secondary_will": contributions["secondary_will"],
        "constrained_will": contributions["constrained_will"],
        # Fontes internas globais so no nivel operador; a Relation nunca le
        # contagem de material interno da instancia.
        "internal_source_counts": internal_counts,
        # Contagem global de legado NUNCA exposta por escopo por instancia
        # (banco compartilhado incluiria legado de outras instancias).
        "legacy_unscoped": None,
        "text_free": True,
        "aggregate_provenance": {
            "aggregate_key": WILL_GLOBAL_AGGREGATE_KEY,
            "source_tables": [SIGNALS_TABLE, *INTERNAL_GLOBAL_TABLES],
            "scope_kind": RELATION_SCOPE if scope.relation_id else GLOBAL_SCOPE,
            "bounded_per_relation": PER_RELATION_LIMIT,
            "aggregation": "relation_mean_then_mean",
            "recomputed_on_read": True,
        },
        "captured_at": _iso(_utc_now()),
    }


def will_global_aggregate_report(
    db: Any,
    *,
    agent_instance: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    relation_id: Optional[str] = None,
    cycle_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Envelope do agregado sob CONTEXTO DE PARTICIPANTE (M2).

    Superficie de PARTICIPANTE: identidade obrigatoria (sem ela, recusa com a
    sentinela canonica — a omissao nunca concede privilegios); claim de
    instancia validado contra o vinculo confiavel do servidor; recorte de
    Relation com posse verificada. Nao ha parametro de admin nesta superficie:
    o nivel operador so cabe ao admin decidido pela identidade administrativa
    confiavel do servidor. Recusa de escopo responde ``available: False`` com a
    sentinela canonica e ``scope: "refused"``, sem ecoar o claim como se fosse
    instancia validada e sem nenhuma contagem.
    """
    try:
        scope = resolve_will_aggregate_scope(
            db,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
    except Exception as exc:
        # Mesma regra do envelope: so motivo estavel da lista permitida, sem
        # ecoar texto de excecao (nem sufixo derivado de linha do banco).
        reason = stable_failure_reason(exc, "will_global_aggregate_query_failed")
        logger.warning(
            "will_global_aggregation escopo recusado reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return {
            "aggregate_key": WILL_GLOBAL_AGGREGATE_KEY,
            "agent_instance": None,
            "cycle_id": str(cycle_id) if cycle_id else None,
            "scope": "refused",
            "available": False,
            "reason": reason,
            "text_free": True,
        }
    return will_global_aggregate_report_for_scope(db, scope, cycle_id=cycle_id)


def internal_will_global_aggregate_report(
    db: Any, *, bound_instance: Optional[str] = None, cycle_id: Optional[str] = None
) -> Dict[str, Any]:
    """Envelope do agregado da interface INTERNA PRIVILEGIADA (metabolismo).

    Chamada do servidor (campo relacional agregado da vontade global), separada
    da superficie de participante: nao aceita ``participant_user_id``,
    ``relation_id`` nem ``admin_user_id``. Mesmo envelope de
    ``will_global_aggregate_report_for_scope`` — inclusive ``legacy_unscoped``
    sempre ``None``: nem a interface interna le contagem global de legado de
    banco compartilhado.
    """
    return will_global_aggregate_report_for_scope(
        db,
        resolve_internal_will_aggregate_scope(db, bound_instance=bound_instance),
        cycle_id=cycle_id,
    )
