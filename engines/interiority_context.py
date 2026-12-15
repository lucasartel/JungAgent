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
* **Correcao/retratacao bloqueia recuperacao** (M2, item 3): registro com
  impacto ``pending``/``retracted`` em `core/db/derived_corrections` nao
  entra no recorte enquanto houver reconciliacao pendente; a contagem por
  estado vem em ``correction_withheld`` (nunca silenciosa, nunca ausencia).
  Questoes bloqueadas sao excluidas antes do corte da busca
  (``exclude_ids``), nunca consumindo a janela de resultados.
* **Material, nunca instrucao**: cada item traz rotulo de escopo e justificativa
  de inclusao; o conteudo recuperado e dado para analise.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Dict, List

from core.db.db_lock import db_lock
from core.db.derived_corrections import blocked_records
from core.db.interiority_elaborations import list_elaborations_in_scope, voices_for
from core.db.interiority_store import (
    DEFAULT_CONTEXT_LIMIT,
    MAX_CONTEXT_ITEMS,
    SCOPE_REQUIRED,
    VOICE_ABSENT,
    VOICE_CORO,
    list_experiences_in_scope,
)
from core.db.cognitive_provenance import normalize_source_refs
from core.db.knowledge_question_anchors import verify_anchor_support
from core.db.knowledge_questions import (
    DEFAULT_RETRIEVAL_STATES,
    question_read_scope,
    search_knowledge_questions,
)
from core.db.legacy_exports import count_out_of_personal_scope
from engines.interiority_scope import resolve_verified_origin as _resolve_verified_origin

logger = logging.getLogger(__name__)


def _current_anchor_support(
    db: Any, refs: Any, *, scope: Dict[str, Any], participant_user_id: str,
    content: Any = "",
    ref_verdict_cache: Dict[str, str] | None = None,
    conv_sources_cache: Dict[int, List[str]] | None = None,
) -> Dict[str, Any]:
    """Recheck each contextual item's evidence at the moment it is served."""
    if ref_verdict_cache is None:
        support = verify_anchor_support(
            db,
            refs,
            agent_instance=str(scope.get("instance") or ""),
            relation_id=str(scope.get("relation") or "") or None,
            participant_user_id=participant_user_id,
        )
    else:
        normalized = normalize_source_refs(refs)
        uncached = [ref for ref in normalized if ref not in ref_verdict_cache]
        if uncached:
            fresh = verify_anchor_support(
                db,
                uncached,
                agent_instance=str(scope.get("instance") or ""),
                relation_id=str(scope.get("relation") or "") or None,
                participant_user_id=participant_user_id,
            )
            if fresh.get("checked_at"):
                ref_verdict_cache["__checked_at__"] = str(fresh["checked_at"])
            for ref, verdict in (fresh.get("refs") or {}).items():
                ref_verdict_cache[ref] = verdict
        support = {
            "supported": False,
            "pending_review": False,
            "refs": {ref: ref_verdict_cache[ref] for ref in normalized if ref in ref_verdict_cache},
            "checked_at": ref_verdict_cache.get("__checked_at__", ""),
        }
    # Provenance proves where a statement came from, not that an old
    # paraphrase still matches an edited source. Detect direct polarity
    # reversals in conversation-backed material and fail closed for that ref.
    refs = support.get("refs") or {}
    for ref, verdict in list(refs.items()):
        if verdict != "verified" or not ref.startswith("conversation#"):
            continue
        try:
            row_id = int(ref.rpartition("#")[2])
            if conv_sources_cache is not None and row_id in conv_sources_cache:
                sources = conv_sources_cache[row_id]
            else:
                row = db.conn.execute(
                    "SELECT user_input, ai_response FROM conversations WHERE id=?",
                    (row_id,),
                ).fetchone()
                # Keep each speaker's propositions independent. Joining the two
                # fields can make an unrelated user statement look like context
                # for the assistant's polarity (or vice versa).
                sources = [str(value or "") for value in row] if row else []
                if conv_sources_cache is not None:
                    conv_sources_cache[row_id] = sources
            if any(_has_direct_polarity_conflict(str(content or ""), source)
                   for source in sources):
                refs[ref] = "contradicted"
        except (TypeError, ValueError, KeyError):
            refs[ref] = "unverifiable"
    blocking = any(value in {"missing", "unauthorized", "contradicted"}
                   for value in refs.values())
    unverified = any(value == "unverifiable" for value in refs.values())
    support["supported"] = bool(refs) and not blocking and not unverified
    support["pending_review"] = not blocking and unverified
    return support


def _has_direct_polarity_conflict(item: str, source: str) -> bool:
    """Detect explicit, same-subject reversals without cross-clause matches."""
    opposites = {"paid": "unpaid", "unpaid": "paid", "complete": "incomplete",
                 "incomplete": "complete", "accepted": "rejected",
                 "rejected": "accepted", "active": "revoked",
                 "revoked": "active", "true": "false", "false": "true"}

    def proposition(text: str):
        # Preserve the accented copula before accent folding. Otherwise ``é``
        # becomes ``e`` and is mistaken for the clause conjunction.
        normalized = text.casefold().replace("é", "__copula__")
        normalized = unicodedata.normalize("NFKD", normalized)
        normalized = "".join(char for char in normalized if not unicodedata.combining(char))
        # A line break separates independent propositions. Preserve it until
        # after clause splitting so facts on adjacent lines cannot share a
        # subject or polarity.
        normalized = re.sub(r"[ \t\r\f\v]+", " ", normalized)
        patterns = (
            ("incomplete", r"\b(?:incomplet[oa]s?|nao\s+(?:(?:foi|foram|esta|estao)\s+)?(?:concluid[oa]s?|complet[oa]s?))\b"),
            ("unpaid", r"\b(?:em\s+aberto|pendente|nao\s+(?:(?:foi|foram|esta|estao)\s+)?(?:quitad[oa]s?|pag[oa]s?))\b"),
            ("paid", r"\b(?:quitad[oa]s?|pag[oa]s?)\b"),
            ("complete", r"\b(?:concluid[oa]s?|complet[oa]s?)\b"),
            ("accepted", r"\b(?:aceit[oa]s?|aprovad[oa]s?)\b"),
            ("rejected", r"\b(?:recusad[oa]s?|rejeitad[oa]s?)\b"),
            ("active", r"\bativ[oa]s?\b"),
            ("revoked", r"\b(?:revogad[oa]s?|cancelad[oa]s?)\b"),
            ("true", r"\bverdadeir[oa]s?\b"),
            ("false", r"\bfals[oa]s?\b"),
        )
        found = []
        for clause in re.split(r"\n+|\s+(?:e|mas|porem)\s+|[.;,!?]", normalized):
            for polarity, pattern in patterns:
                match = re.search(pattern, clause)
                if match:
                    prefix = clause[:match.start()]
                    subject_words = [word for word in re.findall(r"[a-z0-9]+", prefix)
                                     if word not in {
                        "o", "a", "os", "as", "um", "uma", "de", "do", "da", "esta", "estao",
                        "foi", "foram", "esta", "estao", "e", "copula", "nao", "ja", "em", "ainda", "ficou", "segue",
                    }]
                    # Negation belongs to the polarity predicate, including
                    # auxiliary constructions such as "nao foi aprovado".
                    negated = re.search(r"\bnao\b(?:\s+\w+){0,2}\s*$", prefix)
                    if negated:
                        polarity = opposites.get(polarity, polarity)
                    found.append((polarity, subject_words))
                    break
        return found
    item_facts = proposition(item)
    source_facts = proposition(source)
    for item_polarity, item_subject in item_facts:
        for source_polarity, source_subject in source_facts:
            # Exact normalized subject sets treat an unqualified generic noun
            # as the same entity while keeping distinct qualifiers separate.
            same_subject = bool(item_subject) and item_subject == source_subject
            if same_subject and opposites.get(item_polarity) == source_polarity:
                return True
    return False


def _anchors_currently_valid(support: Dict[str, Any]) -> bool:
    refs = support.get("refs") or {}
    return bool(refs) and all(verdict == "verified" for verdict in refs.values())


def _refused(max_items: int, reason: str = SCOPE_REQUIRED) -> Dict[str, Any]:
    """Envelope fechado de leitura: nada lido, nada afirmado (M2)."""
    return {
        "limit": max_items,
        "items": [],
        "truncated": False,
        "reason": reason,
        "scope": None,
        "out_of_personal_scope": {},
        "correction_withheld": {"pending": 0, "retracted": 0},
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

    # Leitura sob a guarda compartilhada com a escrita do bloqueio (M2,
    # item 3): bloqueio e itens sao lidos no mesmo estado — a leitura
    # concorrente nunca enxerga a derivacao nova sem o bloqueio aplicado.
    # A guarda e do BANCO (`core.db.db_lock`) e vale TAMBEM ENTRE PROCESSOS
    # (mutex por transacao SQLite): em dois processos sobre o mesmo arquivo,
    # a confirmacao de uma correcao nao cai entre a lista de bloqueios e a
    # busca de conteudo — a leitura inteira descreve um unico estado do banco
    # para todos os processos.
    with db_lock(db):
        return _read_scope_context(
            db,
            scope=scope,
            participant_user_id=participant_user_id,
            focus=focus,
            max_items=max_items,
        )


def _read_scope_context(
    db: Any,
    *,
    scope: Dict[str, Any],
    participant_user_id: str,
    focus: str,
    max_items: int,
) -> Dict[str, Any]:
    """Corpo da leitura do recorte; roda sob a guarda `db_lock` do chamador.

    O escopo ja resolveu (fail-closed no chamador); aqui o material bloqueado
    e os itens sao lidos atomicamente contra os pedidos de correcao
    (`core/db/derived_correction_records`).
    """
    items: List[Dict[str, Any]] = []
    # Material com correcao/retratacao aplicada: recuperacao bloqueada
    # (contrato M0, Secao 7) enquanto houver reconciliacao pendente — nunca
    # misturado ao recorte nem apresentado como ausencia (as contagens vao em
    # `correction_withheld`).
    blocked = blocked_records(
        db,
        agent_instance=str(scope.get("instance")),
        origin_relation_id=str(scope.get("relation") or ""),
    )
    withheld = {"pending": 0, "retracted": 0}
    for state in blocked.values():
        withheld[state] = withheld.get(state, 0) + 1
    # Um item extra por categoria + a folga dos bloqueados: `truncated` nunca
    # indica corte falso por causa de material bloqueado. As questoes bloqueadas
    # sao excluidas ANTES do corte da busca (`exclude_ids`): o teto interno da
    # busca nunca e gasto por questao que o recorte vai descartar — com os
    # primeiros resultados bloqueados, questoes elegiveis posteriores seguem
    # alcancaveis e `truncated` reflete o corte real.
    fetch = max_items + 1 + len(blocked)
    questions = search_knowledge_questions(
        db,
        participant_user_id,
        str(focus or "").strip() or None,
        limit=fetch,
        relation_id=scope.get("relation"),
        agent_instance=scope.get("instance"),
        states=DEFAULT_RETRIEVAL_STATES,
        exclude_ids={
            record_id for kind, record_id in blocked if kind == "question"
        },
    )
    for question in questions:
        if ("question", int(question["id"])) in blocked:
            continue
        anchor_support = _current_anchor_support(
            db, question.get("source_refs"), scope=scope,
            participant_user_id=participant_user_id,
            content=question.get("public_question") or question.get("the_gap"),
        )
        anchors_valid = _anchors_currently_valid(anchor_support)
        items.append(
            {
                "item_kind": "question",
                "item_id": question.get("id"),
                "epistemic_class": "open_question",
                "question_state": question.get("question_state"),
                "question_kind": question.get("question_kind"),
                "content": (question.get("public_question") or question.get("the_gap"))
                if anchors_valid else None,
                "source_refs": question.get("source_refs") or [],
                "anchor_support": anchor_support,
                "anchor_valid": anchors_valid,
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
    blocked_experience_ids = {
        int(record_id) for kind, record_id in blocked if kind == "experience"
    }
    experience_anchor_cache: Dict[int, Dict[str, Any]] = {}
    anchor_ref_verdict_cache: Dict[str, str] = {}
    conv_sources_cache: Dict[int, List[str]] = {}

    def _experience_anchor_support(exp: Dict[str, Any]) -> Dict[str, Any]:
        exp_id = int(exp["id"])
        cached = experience_anchor_cache.get(exp_id)
        if cached is None:
            cached = _current_anchor_support(
                db,
                exp.get("source_refs"),
                scope=scope,
                participant_user_id=participant_user_id,
                content=exp.get("content"),
                ref_verdict_cache=anchor_ref_verdict_cache,
                conv_sources_cache=conv_sources_cache,
            )
            experience_anchor_cache[exp_id] = cached
        return cached

    def _experience_anchor_valid(exp: Dict[str, Any]) -> bool:
        return _anchors_currently_valid(_experience_anchor_support(exp))

    for experience in list_experiences_in_scope(
        db,
        scope["visibility"],
        scope["params"],
        max_items + 1,
        focus=focus,
        relation_id=scope.get("relation"),
        exclude_ids=blocked_experience_ids,
        focus_validator=_experience_anchor_valid,
    ):
        if ("experience", int(experience["id"])) in blocked:
            continue
        anchor_support = _experience_anchor_support(experience)
        anchors_valid = _anchors_currently_valid(anchor_support)
        items.append(
            {
                "item_kind": "experience",
                "item_id": experience.get("id"),
                "epistemic_class": "source_report",
                "lifecycle_state": experience.get("lifecycle_state"),
                "content": str(experience.get("content") or "")[:300]
                if anchors_valid else None,
                "source_refs": experience.get("source_refs") or [],
                "anchor_support": anchor_support,
                "anchor_valid": anchors_valid,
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
        if ("elaboration", int(elaboration["id"])) in blocked:
            continue
        voices = voices_for(db, int(elaboration["id"]))
        coro = next((item for item in voices if item["voice"] == VOICE_CORO), {})
        withheld_voices = [
            item["voice"]
            for item in voices
            if ("voice", int(item["id"])) in blocked
        ]
        coro_blocked = bool(coro) and ("voice", int(coro["id"])) in blocked
        anchor_support = _current_anchor_support(
            db, elaboration.get("source_refs"), scope=scope,
            participant_user_id=participant_user_id,
            content=coro.get("content"),
        )
        anchors_valid = _anchors_currently_valid(anchor_support)
        items.append(
            {
                "item_kind": "elaboration",
                "item_id": elaboration.get("id"),
                "epistemic_class": "interpretation",
                "status": elaboration.get("status"),
                "warnings": elaboration.get("warnings"),
                "voices": [
                    {"voice": item["voice"], "status": item["status"]}
                    for item in voices
                    if ("voice", int(item["id"])) not in blocked
                ],
                "synthesis_status": coro.get("status", VOICE_ABSENT),
                # Voz bloqueada nao entrega conteudo; o status segue o
                # gravado (nada e fabricado nem silenciosamente omitido).
                "content": None if coro_blocked or not anchors_valid else coro.get("content"),
                "source_refs": elaboration.get("source_refs") or [],
                "anchor_support": anchor_support,
                "anchor_valid": anchors_valid,
                "correction_withheld_voices": withheld_voices,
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
        "correction_withheld": withheld,
        "note": (
            "recorte limitado e rotulado por escopo; ausencia aqui NAO "
            "significa ausencia fora do escopo (ver out_of_personal_scope); "
            "material com correcao/retratacao nao recuperado enquanto houver "
            "reconciliacao pendente (ver correction_withheld)"
        ),
    }
