"""Orquestracao da elaboracao (`elaboration.elaborate`) do circuito M1.

Fluxo explicito de canto/contracanto/coro (`engines/interiority_voices.py`)
com as garantias do contrato local (versao `0.1`, Secao 5.1 do documento
mestre):

* **Idempotencia vinculada ao pedido**: a `idempotency_key` pertence ao pedido
  original — mudanca de dados (conteudo, `subject`, `source_refs`, vinculos)
  com a mesma chave e recusada (`idempotency_key_payload_mismatch`) e
  chamadas concorrentes nunca duplicam.
* **Politica de replay** (ancoras): a decisao registrada no primeiro pedido e
  a decisao do replay — a recusa registrada e final (nunca gera vozes depois
  dela, mesmo com a referencia depois valida) e nenhuma recusa e devolvida
  sem estar registrada (referencia que deixa de ser valida nao transforma o
  replay em recusa). Nova geracao exige veredito atual nao bloqueante; o
  estado devolvido e sempre o registrado.
* **Referencias verificadas antes do texto**: a elaboracao confere as ancoras
  antes de qualquer geracao e preserva os vereditos (`anchor_support`);
  ancora bloqueante recusa sem gerar nenhuma voz (`refused` com motivo
  auditavel), `unverifiable` segue com `pending_review`.
* **Fonte bloqueada nunca gera derivado (M2, item 3)**: experiencia/questao
  sob correcao/retratacao pendente recusa a geracao (`refused`, motivo
  auditavel) e derivacoes nascidas depois do pedido — inclusive na corrida
  entre pedido e geracao — sao capturadas de forma transacional na trilha do
  pedido (`core/db/derived_correction_records.capture_new_derivation`).
* **Fail-closed**: sem Relation elegivel resolvida nao ha leitura nem escrita
  (`relation_scope_required_for_production`); IDs do cliente nunca provam
  escopo.

Fora do escopo deste corte: vontade executora, efeitos externos, alteracao de
politica de seguranca, adaptador do hospedeiro e qualquer acao em producao.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List, Optional

from core.db.derived_correction_records import capture_new_derivation
from core.db.derived_corrections import blocked_records
from core.db.interiority_elaborations import (
    create_elaboration,
    elaboration_by_key,
)
from core.db.interiority_store import (
    ELABORATION_REFUSED,
    ELABORATION_RUNNING,
    EXPERIENCE_ADMITTED,
    SCOPE_REQUIRED,
)
from core.db.knowledge_question_anchors import (
    BLOCKING_VERDICTS,
    support_reason,
    verify_anchor_support,
)
from core.db.relations import require_eligible_relation
from engines.interiority_requests import (
    assert_same_payload as _assert_same_payload,
    assert_same_scope as _assert_same_scope,
    check_idempotency_key as _check_key,
    check_source_refs as _check_refs,
    load_experience as _load_experience,
    load_question as _load_question,
    recorded_outcome as _recorded_outcome,
)
from engines.interiority_scope import resolve_verified_origin as _resolve_verified_origin
from engines.interiority_voices import VoiceGenerator, run_voice_flow

logger = logging.getLogger(__name__)


def run_elaboration(
    db: Any,
    *,
    generator: VoiceGenerator,
    participant_user_id: str,
    idempotency_key: str,
    source_refs: Any,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    bound_instance: Optional[str] = None,
    experience_id: Optional[int] = None,
    gap_id: Optional[int] = None,
    subject: str = "",
) -> Dict[str, Any]:
    """Orquestra canto, contracanto e coro em fluxo explicito.

    As tres vozes sao registros distintos com proveniencia propria. O coro
    so recebe base do canto; sem canto gravado nao ha geracao e a
    elaboracao fecha ``failed``. Falha do coro (ou retorno vazio) nunca
    fabrica sintese: ``synthesis_absent`` e declarado. Retentativa com a
    mesma `idempotency_key` executa apenas vozes nao gravadas.

    As referencias sao verificadas **antes de qualquer geracao de texto**
    e os vereditos ficam preservados na elaboracao (``anchor_support``):
    ancora bloqueante (``missing``/``unauthorized``) recusa com motivo
    auditavel (``refused``) sem gerar nenhuma voz; ``unverifiable`` segue
    com ``pending_review`` (amostra revisavel, nunca consentimento).

    O ``subject`` do pedido e normalizado, persistido na elaboracao e
    vinculado a chave: retomada e replay exigem o mesmo assunto
    (``idempotency_key_payload_mismatch``).

    Politica de replay (ancoras): a decisao registrada no primeiro pedido
    e a decisao do replay. Recusa registrada e final — o replay devolve a
    recusa original e nunca gera vozes, mesmo com a referencia depois
    valida; e nenhuma recusa e devolvida sem estar registrada — referencia
    que deixa de ser valida nao transforma o replay em recusa. Retomada de
    elaboracao nao finalizada so gera texto com veredito atual nao
    bloqueante; em qualquer caso o estado devolvido e o registrado.
    """
    key = _check_key(idempotency_key)
    refs = _check_refs(source_refs)
    subject_text = str(subject or "").strip()

    instance, resolved_origin, resolved_relation, participant = (
        _resolve_verified_origin(
            db,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
            agent_instance=agent_instance,
            bound_instance=bound_instance,
        )
    )
    if not resolved_relation:
        raise ValueError(SCOPE_REQUIRED)
    require_eligible_relation(db, str(resolved_relation))

    linked_experience = int(experience_id) if experience_id is not None else None
    linked_gap = int(gap_id) if gap_id is not None else None

    experience = None
    if linked_experience is not None:
        experience = _load_experience(
            db, linked_experience, instance, resolved_relation
        )
        if experience["lifecycle_state"] != EXPERIENCE_ADMITTED:
            raise ValueError("experience_not_admitted")
        refs = list(
            dict.fromkeys(refs + list(experience.get("source_refs") or ()))
        )

    question = None
    if linked_gap is not None:
        question = _load_question(
            db, linked_gap, instance, resolved_relation
        )
        gap_ref = f"knowledge_gap#{linked_gap}"
        if gap_ref not in refs:
            refs = refs + [gap_ref]

    # M2, item 3: fonte sob correcao/retratacao nunca gera material derivado
    # novo — a recusa e registrada e auditavel. A corrida com um pedido que
    # chega durante a geracao e resolvida pela captura transacional no fim do
    # fluxo (`capture_new_derivation`).
    blocked = blocked_records(
        db, agent_instance=instance, origin_relation_id=str(resolved_relation or "")
    )
    blocked_refs: List[str] = []
    if linked_experience is not None and ("experience", linked_experience) in blocked:
        blocked_refs.append(f"experience#{linked_experience}")
    if linked_gap is not None and ("question", linked_gap) in blocked:
        blocked_refs.append(f"knowledge_gap#{linked_gap}")

    existing = elaboration_by_key(db, instance, key)
    reused = False
    if existing is not None:
        _assert_same_scope(existing, resolved_relation, participant)
        _assert_same_payload(
            existing,
            refs,
            experience_id=linked_experience,
            gap_id=linked_gap,
            subject=subject_text,
        )
        row = existing
        reused = True
        # Reaproveitamento de elaboracao ja bloqueada tambem nao gera texto.
        if ("elaboration", int(existing["id"])) in blocked:
            blocked_refs.append(f"elaboration#{int(existing['id'])}")
    else:
        row = None

    # Verificacao das referencias antes de qualquer geracao de texto;
    # os vereditos (inclusive o motivo de recusa) ficam preservados.
    support = verify_anchor_support(
        db, refs, agent_instance=instance, relation_id=resolved_relation
    )
    blocking = [
        ref for ref, verdict in support["refs"].items() if verdict in BLOCKING_VERDICTS
    ]
    refusal_reason = support_reason(support["refs"]) if blocking else None
    source_blocked = bool(blocked_refs)
    blocked_reason = ";".join(
        f"fonte_bloqueada_por_correcao:{ref}" for ref in blocked_refs
    ) or None
    if blocked_reason:
        refusal_reason = ";".join(
            part for part in (refusal_reason, blocked_reason) if part
        )

    if row is None:
        try:
            row = create_elaboration(
                db,
                agent_instance=instance,
                user_id=participant,
                origin_relation_id=resolved_relation,
                origin_class=resolved_origin,
                idempotency_key=key,
                experience_id=linked_experience,
                gap_id=linked_gap,
                source_refs=refs,
                anchor_support={**support, "reason": refusal_reason},
                status=ELABORATION_REFUSED
                if (blocking or source_blocked)
                else ELABORATION_RUNNING,
                refusal_reason=refusal_reason,
                warnings=[
                    name
                    for name, active in (
                        ("source_refs_blocking", blocking),
                        ("source_blocked_by_correction", source_blocked),
                    )
                    if active
                ],
                subject=subject_text,
            )
        except sqlite3.IntegrityError:
            # Corrida de concorrencia com a mesma chave: o vencedor gravou
            # primeiro e o replay devolve o resultado original, sem duplicar.
            existing = elaboration_by_key(db, instance, key)
            if existing is None:
                raise
            _assert_same_scope(existing, resolved_relation, participant)
            _assert_same_payload(
                existing,
                refs,
                experience_id=linked_experience,
                gap_id=linked_gap,
                subject=subject_text,
            )
            row = existing
            reused = True

    if reused and (
        str(row.get("status")) == ELABORATION_REFUSED
        or blocking
        or source_blocked
    ):
        # Politica de replay: a decisao registrada decide. Recusa gravada e
        # final (nunca gera vozes depois dela) e nenhuma recusa e devolvida
        # sem estar registrada — com veredito atual bloqueante (ancora ou
        # fonte sob correcao/retratacao), nada e gerado e o estado gravado e
        # devolvido como esta.
        outcome = _recorded_outcome(
            db, row, row.get("refusal_reason"), reused=True
        )
    elif blocking or source_blocked:
        # Ancora bloqueante ou fonte bloqueada em pedido novo nunca gera
        # texto: a recusa e registrada e devolvida com os vereditos.
        outcome = _recorded_outcome(
            db, row, refusal_reason, reused=False
        )
    else:
        outcome = run_voice_flow(
            db,
            row=row,
            refs=refs,
            generator=generator,
            participant=participant,
            instance=instance,
            relation_id=resolved_relation,
            origin_class=resolved_origin,
            experience=experience,
            question=question,
            subject=subject_text,
            reused=reused,
        )
    # M2, item 3: derivacoes nascidas depois do pedido (inclusive na corrida
    # entre pedido e geracao) entram na trilha do pedido sobre a fonte; o que
    # ficar `pending`/`retracted` nao aparece em `context.retrieve`.
    capture_new_derivation(
        db,
        agent_instance=instance,
        origin_relation_id=str(resolved_relation or ""),
        elaboration_id=int(row["id"]),
    )
    anchor_support = row.get("anchor_support") or {}
    return {
        **outcome,
        "anchor_support": anchor_support,
        "refusal_reason": row.get("refusal_reason"),
        "pending_review": bool(anchor_support.get("pending_review")),
    }
