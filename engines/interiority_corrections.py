"""Correcao e retratacao de material derivado do circuito de interioridade (M2).

Operacao `correction.apply` / `correction.reconcile` do contrato M0 (Secao 4)
sobre o menor circuito completo do M1 (ver `docs/M2_CORRECAO_DERIVACOES.md`):
pedido com proveniencia e trilha de revisao proprias, propagacao traceavel
ate a fonte e suas derivacoes, recuperacao bloqueada enquanto houver
reconciliacao pendente e decisao final por registro.

Garantias (contrato M0, principios 2-5):

* **Escopo antes de conteudo**: instancia vinculada server-side e Relation
  com cadastro verificado (`engines/interiority_scope.py`); o alvo so aceita
  se pertencer ao MESMO escopo (instancia + Relation), nunca de outra
  Relation ou instancia (`correction_target_out_of_scope`).
* **Idempotencia**: toda escrita exige `idempotency_key` vinculada ao pedido
  original (mudanca de dados com a mesma chave e recusada,
  `idempotency_key_payload_mismatch`); replay devolve o resultado original
  sem regravar nem recriar impactos.
* **Falhas observaveis**: codigos por `ValueError`, transacao unica com
  rollback — nada e gravado pela metade e nenhuma excecao e silenciada.

Fora do escopo: reescrita de conteudo da fonte, caches/indices vetoriais,
leitores legados do prompt e autenticacao de transporte (abertos no doc do
corte).
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Optional, Sequence

# `ACTION_*` ficam reexportadas para os chamadores do circuito (noqa de
# reexport, mesmo padrao de `core/db/interiority_elaborations.py`).
from core.db.derived_correction_records import (
    create_correction,
    resolve_impacts,
)
from core.db.derived_corrections import (  # noqa: F401
    ACTION_CORRECTION,
    ACTION_RETRACTION,
    ACTIONS,
    RECORD_KINDS,
    RESOLUTION_DECISIONS,
    STATE_PENDING,
    correction_by_id,
    correction_by_key,
    impacts_for,
    load_target,
)
from core.db.interiority_store import CONTRACT_VERSION
from core.db.relations import require_eligible_relation
from engines.interiority_requests import (
    assert_same_payload,
    assert_same_scope,
    check_idempotency_key,
    check_source_refs,
)
from engines.interiority_scope import (
    SCOPE_REQUIRED,
    resolve_verified_origin,
)

logger = logging.getLogger(__name__)

__all__ = ["apply_correction", "reconcile_correction"]


def _resolve_scope(
    db: Any,
    *,
    participant_user_id: str,
    relation_id: Optional[str],
    agent_instance: Optional[str],
    bound_instance: Optional[str],
):
    instance, _origin, resolved_relation, participant = resolve_verified_origin(
        db,
        participant_user_id=participant_user_id,
        relation_id=relation_id,
        agent_instance=agent_instance,
        bound_instance=bound_instance,
    )
    if not resolved_relation:
        # Correcao/retratacao so opera sobre material de Relation elegivel;
        # participante sem Relation resolvida nao altera nada.
        raise ValueError(SCOPE_REQUIRED)
    require_eligible_relation(db, str(resolved_relation))
    return instance, str(resolved_relation), participant


def _impact_envelope(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "record_kind": item.get("record_kind"),
        "record_id": item.get("record_id"),
        "role": item.get("role"),
        "upstream_kind": item.get("upstream_kind"),
        "upstream_id": item.get("upstream_id"),
        "state": item.get("state"),
        # Versao do material revisado: o chamador a devolve na decisao
        # (`material_version`) para a decisao valer so sobre o que foi lido.
        "material_version": item.get("material_version"),
    }


def _apply_envelope(result: Dict[str, Any], *, reused: bool, action: str) -> Dict[str, Any]:
    correction = result["correction"]
    return {
        "contract_version": CONTRACT_VERSION,
        "operation": "correction.apply",
        "reused": reused,
        "correction_id": int(correction["id"]),
        "action": action,
        "status": correction.get("status"),
        "target": {
            "kind": correction.get("target_kind"),
            "id": correction.get("target_id"),
        },
        "reason": correction.get("reason"),
        "source_refs": correction.get("source_refs"),
        "impacts": [_impact_envelope(item) for item in result["impacts"]],
        "version": correction.get("version"),
    }


def apply_correction(
    db: Any,
    *,
    participant_user_id: str,
    idempotency_key: str,
    action: str,
    target_kind: str,
    target_id: int,
    reason: str,
    source_refs: Any,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> Dict[str, Any]:
    """Aplica pedido de correcao (`correction`) ou retratacao (`retraction`).

    Propaga alvo -> derivacoes deterministicas com papel e fonte imediata em
    cada impacto; retratacao nasce resolvida (`retracted`), correcao nasce
    `pending` com recuperacao bloqueada ate `reconcile_correction`.
    """
    key = check_idempotency_key(idempotency_key)
    refs = check_source_refs(source_refs)
    if action not in ACTIONS:
        raise ValueError(f"correction_action_unknown:{action}")
    instance, resolved_relation, participant = _resolve_scope(
        db,
        participant_user_id=participant_user_id,
        relation_id=relation_id,
        agent_instance=agent_instance,
        bound_instance=bound_instance,
    )
    load_target(
        db,
        str(target_kind),
        int(target_id),
        agent_instance=instance,
        origin_relation_id=resolved_relation,
    )

    existing = correction_by_key(db, instance, key)
    if existing is not None:
        assert_same_scope(existing, resolved_relation, participant)
        assert_same_payload(
            existing,
            refs,
            action=action,
            target_kind=str(target_kind),
            target_id=int(target_id),
            reason=str(reason or "").strip(),
        )
        return _apply_envelope(
            {"correction": existing, "impacts": impacts_for(db, int(existing["id"]))},
            reused=True,
            action=action,
        )

    try:
        result = create_correction(
            db,
            agent_instance=instance,
            origin_relation_id=resolved_relation,
            user_id=participant,
            idempotency_key=key,
            action=action,
            target_kind=str(target_kind),
            target_id=int(target_id),
            reason=reason,
            source_refs=refs,
        )
    except sqlite3.IntegrityError:
        # Corrida com a mesma chave: o vencedor gravou primeiro e o replay
        # devolve o resultado original, sem duplicar impactos.
        existing = correction_by_key(db, instance, key)
        if existing is None:
            raise
        assert_same_scope(existing, resolved_relation, participant)
        assert_same_payload(
            existing,
            refs,
            action=action,
            target_kind=str(target_kind),
            target_id=int(target_id),
            reason=str(reason or "").strip(),
        )
        return _apply_envelope(
            {"correction": existing, "impacts": impacts_for(db, int(existing["id"]))},
            reused=True,
            action=action,
        )
    return _apply_envelope(result, reused=False, action=action)


def _decision_envelope(result: Dict[str, Any], *, reused: bool) -> Dict[str, Any]:
    correction = result["correction"]
    pending = [
        _impact_envelope(item)
        for item in result["impacts"]
        if item.get("state") == STATE_PENDING
    ]
    return {
        "contract_version": CONTRACT_VERSION,
        "operation": "correction.reconcile",
        "reused": reused,
        "correction_id": int(correction["id"]),
        "status": correction.get("status"),
        "resolved": result.get("resolved") or [],
        "pending": pending,
        "version": correction.get("version"),
    }


def reconcile_correction(
    db: Any,
    *,
    participant_user_id: str,
    correction_id: int,
    decisions: Sequence[Dict[str, Any]],
    reviewer_id: Optional[str] = None,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> Dict[str, Any]:
    """Reconcilia um pedido de correcao, decisao por registro afetado.

    ``decisions``: lista de ``{"record_kind", "record_id", "decision",
    "material_version", "reason?"}`` com ``decision`` em ``retracted``/
    ``retained``. ``material_version`` e a versao do material que o revisor
    LEU (vem em cada impacto do envelope); decisao sobre versao que ja mudou
    e recusada (`correction_impact_material_changed`) e decisao sem versao e
    recusada (`correction_impact_material_version_required`). Decisoes
    parciais mantem o pedido pendente (recuperacao segue bloqueada nos
    registros restantes); repeticao da mesma decisao sobre a versao vigente e
    idempotente e decisao conflitante e recusada de forma observavel.
    """
    instance, resolved_relation, participant = _resolve_scope(
        db,
        participant_user_id=participant_user_id,
        relation_id=relation_id,
        agent_instance=agent_instance,
        bound_instance=bound_instance,
    )
    if not decisions:
        raise ValueError("correction_decisions_required")
    for decision in decisions:
        if str(decision.get("record_kind") or "") not in RECORD_KINDS:
            raise ValueError("correction_impact_unknown")
        if str(decision.get("decision") or "") not in RESOLUTION_DECISIONS:
            raise ValueError(
                f"correction_decision_unknown:{decision.get('decision')}"
            )
    correction = correction_by_id(
        db,
        int(correction_id),
        agent_instance=instance,
        origin_relation_id=resolved_relation,
    )
    result = resolve_impacts(
        db,
        correction=correction,
        decisions=decisions,
        reviewer_id=str(reviewer_id or participant),
    )
    return _decision_envelope(result, reused=not result.get("resolved"))
