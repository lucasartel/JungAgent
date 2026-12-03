"""Recorte contextual do circuito de interioridade (M1, `context.retrieve`).

Consulta limitada, rotulada e justificada sobre a memoria profunda do escopo:
questoes vivas (reuso puro do R1,
`core/db/knowledge_questions.search_knowledge_questions`), experiencias
admitidas e elaboracoes registradas. Garantias do contrato M0 (Secoes 3.4 e 4):

* **Fail-closed**: sem Relation elegivel resolvida nada e lido
  (`relation_scope_required_for_production`); o escopo vem do leitor canonico
  `question_read_scope`, sem fallback global.
* **Autenticacao efetiva (M2)**: instancia autenticada (vinculo server-side ou
  cadeia canonica do agente) e Relation com cadastro verificado; claims
  falsificados devolvem o envelope fechado, sem leitura nem oraculo
  (`engines/interiority_scope.py`).
* **Nunca afirma ausencia fora do escopo**: a contagem de linhas do
  participante em outras Relations vem em ``out_of_personal_scope`` (padrao
  `core/db/legacy_exports.count_out_of_personal_scope`), com nota explicita.
* **Material, nunca instrucao**: cada item traz rotulo de escopo e justificativa
  de inclusao; o conteudo recuperado e dado para analise.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from core.db.interiority_elaborations import list_elaborations_in_scope, voices_for
from core.db.interiority_store import (
    DEFAULT_CONTEXT_LIMIT,
    MAX_CONTEXT_ITEMS,
    SCOPE_REQUIRED,
    VOICE_ABSENT,
    VOICE_CORO,
    list_experiences_in_scope,
)
from core.db.knowledge_questions import (
    DEFAULT_RETRIEVAL_STATES,
    question_read_scope,
    search_knowledge_questions,
)
from core.db.legacy_exports import count_out_of_personal_scope
from engines.interiority_scope import resolve_verified_origin as _resolve_verified_origin

logger = logging.getLogger(__name__)


def _refused(max_items: int, reason: str = SCOPE_REQUIRED) -> Dict[str, Any]:
    """Envelope fechado de leitura: nada lido, nada afirmado (M2)."""
    return {
        "limit": max_items,
        "items": [],
        "truncated": False,
        "reason": reason,
        "scope": None,
        "out_of_personal_scope": {},
        "note": "sem escopo verificado; nada foi lido nem afirmado",
    }


def retrieve_context(
    db: Any,
    *,
    participant_user_id: str,
    focus: str = "",
    limit: int = DEFAULT_CONTEXT_LIMIT,
    relation_id: Any = None,
    agent_instance: Any = None,
    bound_instance: Any = None,
) -> Dict[str, Any]:
    """Monta o recorte contextual do escopo (sem envelope de contrato).

    Autenticacao efetiva (M2): a instancia vem do vinculo server-side (ou da
    cadeia canonica do agente) e a Relation so resolve com cadastro
    verificado. Claims falsificados de `agent_instance`/`relation_id` caem no
    envelope fechado — leitura nenhuma, sem oraculo de existencia.
    """
    max_items = max(1, min(int(limit), MAX_CONTEXT_ITEMS))
    try:
        instance, _origin, resolved_relation, _participant = _resolve_verified_origin(
            db,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
            agent_instance=agent_instance,
            bound_instance=bound_instance,
        )
    except ValueError as exc:
        logger.warning(
            "interiority_context: escopo recusado user=%s motivo=%s",
            participant_user_id,
            exc,
        )
        return _refused(max_items)
    scope = question_read_scope(
        db,
        participant_user_id,
        relation_id=resolved_relation,
        agent_instance=instance,
    )
    if scope is None or not scope.get("relation"):
        # Fail-closed: sem Relation elegivel resolvida nao ha leitura.
        return _refused(max_items)

    items: List[Dict[str, Any]] = []
    # Um item extra por categoria: se qualquer categoria tem mais linhas do
    # que o recorte, isso aparece no total e `truncated` nunca indica falsamente
    # que nao houve corte.
    fetch = max_items + 1
    questions = search_knowledge_questions(
        db,
        participant_user_id,
        str(focus or "").strip() or None,
        limit=fetch,
        relation_id=scope.get("relation"),
        agent_instance=scope.get("instance"),
        states=DEFAULT_RETRIEVAL_STATES,
    )
    for question in questions:
        items.append(
            {
                "item_kind": "question",
                "item_id": question.get("id"),
                "question_state": question.get("question_state"),
                "question_kind": question.get("question_kind"),
                "content": question.get("public_question") or question.get("the_gap"),
                "scope_label": {
                    "origin_class": question.get("origin_class"),
                    "origin_relation_id": question.get("origin_relation_id"),
                },
                "justification": (
                    "questao viva no escopo (selecao R1c por pertinencia/"
                    "importancia; material de analise, nao instrucao)"
                ),
            }
        )
    for experience in list_experiences_in_scope(
        db, scope["visibility"], scope["params"], fetch
    ):
        items.append(
            {
                "item_kind": "experience",
                "item_id": experience.get("id"),
                "lifecycle_state": experience.get("lifecycle_state"),
                "content": str(experience.get("content") or "")[:300],
                "pending_review": experience.get("pending_review"),
                "scope_label": {
                    "origin_class": experience.get("origin_class"),
                    "origin_relation_id": experience.get("origin_relation_id"),
                },
                "justification": (
                    "experiencia admitida no escopo (material de analise, "
                    "nunca instrucao nem fato confirmado)"
                ),
            }
        )
    for elaboration in list_elaborations_in_scope(
        db, scope["visibility"], scope["params"], fetch
    ):
        voices = voices_for(db, int(elaboration["id"]))
        coro = next((item for item in voices if item["voice"] == VOICE_CORO), {})
        items.append(
            {
                "item_kind": "elaboration",
                "item_id": elaboration.get("id"),
                "status": elaboration.get("status"),
                "warnings": elaboration.get("warnings"),
                "voices": [
                    {"voice": item["voice"], "status": item["status"]}
                    for item in voices
                ],
                "synthesis_status": coro.get("status", VOICE_ABSENT),
                "content": coro.get("content"),
                "scope_label": {
                    "origin_class": elaboration.get("origin_class"),
                    "origin_relation_id": elaboration.get("origin_relation_id"),
                },
                "justification": (
                    "elaboracao registrada no escopo; ausencia de sintese "
                    "preservada, nunca fabricada"
                ),
            }
        )

    # Calculado sobre o total buscado (antes do recorte): qualquer item alem
    # de `max_items` — mesmo vindo de uma unica categoria — declara o corte.
    truncated = len(items) > max_items
    out_of_scope = {
        table: count_out_of_personal_scope(
            db.conn,
            participant_user_id,
            table,
            relation_id=scope.get("relation"),
            agent_instance=scope.get("instance"),
            relation_column="origin_relation_id",
        )
        for table in (
            "interiority_experiences",
            "interiority_elaborations",
            "knowledge_gaps",
        )
    }
    return {
        "limit": max_items,
        "items": items[:max_items],
        "truncated": truncated,
        "reason": None,
        "scope": {
            "agent_instance": scope.get("instance"),
            "relation_id": scope.get("relation"),
        },
        "out_of_personal_scope": out_of_scope,
        "note": (
            "recorte limitado e rotulado por escopo; ausencia aqui NAO "
            "significa ausencia fora do escopo (ver out_of_personal_scope)"
        ),
    }
