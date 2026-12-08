"""Motivos ESTAVEIS de recusa/falha dos agregados auditaveis (M2).

Os envelopes dos agregados (``processing_queue.stats``,
``knowledge_unit_index_stats``, ``will_global_aggregation``) respondem
``available: False`` com ``reason`` e registram o caso em log. A garantia de
resposta sem texto privado vale TAMBEM ali: o texto de uma excecao pode
carregar CONTEUDO DO BANCO — um ``ValueError`` de conversao ecoa o valor que
nao converteu (ex.: um ``saber_delta`` textual) — e jamais pode aparecer em
``reason`` nem no log.

Regra: o motivo so vem de uma LISTA PERMITIDA de tokens estaveis (fixos, sem
nenhum dado). Qualquer outro texto — inclusive mensagem de excecao com valor
de banco ou com sufixo derivado de linha — vira o motivo de fallback da
superficie (ex.: ``will_global_aggregate_query_failed``). O log registra
apenas o motivo estavel e a CLASSE da excecao (``error=ValueError``), nunca o
conteudo da excecao.
"""
from __future__ import annotations

from typing import Any

# Lista permitida de motivos estaveis: sentinela canonica de escopo/identidade
# (espelho de ``engines/interiority_scope``/``core/db/relation_scope``),
# motivos proprios de schema dos agregados e os proprios motivos de fallback.
STABLE_REASONS = frozenset(
    {
        "agent_instance_authentication_mismatch",
        "cache_path_binding_unverifiable",
        "cache_rows_not_relation_attributable",
        "cache_schema_unexpected",
        "cockpit_identity_aggregate_query_failed",
        "cockpit_identity_scope_column_missing",
        "consent_gate_unavailable_for_relation_scope",
        "index_stats_query_failed",
        "instance_scope_column_missing",
        "legacy_cache_shared_unscoped",
        "mem0_cache_query_failed",
        "processing_queue_item_missing",
        "queue_stats_query_failed",
        "registry_unavailable",
        "relation_agent_instance_mismatch",
        "relation_id_required_for_relation_scope",
        "relation_not_eligible",
        "relation_participant_mismatch",
        "relation_scope_column_missing",
        "relation_scope_required_for_production",
        "vector_cache_inventory_query_failed",
        "vector_store_unavailable",
        "will_global_aggregate_query_failed",
    }
)

# Familia de elegibilidade (``relation_not_eligible:status=...,consent=...``):
# o sufixo vem de LINHAS DO BANCO (status/consentimento da Relation) e nunca e
# ecoado — so a base estavel entra em ``reason``/log.
_ELIGIBILITY_SENTINEL = "relation_not_eligible"


def stable_reason(value: Any, default: str) -> str:
    """``value`` quando for exatamente um token da lista permitida, senao ``default``.

    A familia de elegibilidade colapsa para a base estavel: o sufixo
    ``:status=...,consent=...`` e derivado de dados do banco e nunca e
    exposto. Nada fora da lista e devolvido.
    """
    if isinstance(value, str):
        if value in STABLE_REASONS:
            return value
        if value == _ELIGIBILITY_SENTINEL or value.startswith(
            _ELIGIBILITY_SENTINEL + ":"
        ):
            return _ELIGIBILITY_SENTINEL
    return default


def stable_failure_reason(exc: BaseException, default: str) -> str:
    """Motivo estavel para a falha ``exc``: nunca o texto da excecao.

    ``ValueError`` so rende motivo proprio quando a mensagem e EXATAMENTE um
    token da lista permitida (ou a base da familia de elegibilidade); qualquer
    outra mensagem — incluindo conversao com valor do banco — vira ``default``.
    """
    if isinstance(exc, ValueError) and exc.args:
        return stable_reason(exc.args[0], default)
    return default
