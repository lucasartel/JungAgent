"""Reconciliacao do ledger de correcoes: decisao por registro, CAS versionado.

A decisao sobre os impactos de um pedido (`resolve_impacts`) vive aqui, junto
da regra de status derivada dos impactos pendentes; extraido de
`core/db/derived_correction_records.py` pelo limite de 500 linhas do
AGENTS.md, sem mudanca de comportamento — os chamadores seguem importando
`resolve_impacts` de `core.db.derived_correction_records`, que o reexporta.
Unica variacao da revisao: o CAS do status confere contra o estado lido
DENTRO da propria transacao, porque a captura de um registro novo `pending`
pode reabrir o pedido ja `reconciled` (o recorte antigo do chamador deixaria
`reconciled` convivendo com impacto pendente).

Falha nunca fabrica progresso: toda decisao e conferida antes de qualquer
escrita, a gravacao e UMA transacao com rollback (inclusive em recusa de
CAS/decisao apos gravacao parcial) e a repeticao da mesma decisao e no-op
idempotente. Cada decisao e amarrada a `material_version` do material que o
revisor leu: decisao sobre versao antiga (repeticao atrasada ou material
trocado no meio da decisao) e recusada e nada fica visivel sem revisao.
Escrita e leitura compartilham a guarda `core.db.db_lock`
(reentrante por thread e exclusiva TAMBEM ENTRE PROCESSOS).
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Sequence

from core.db.db_lock import db_lock
from core.db.derived_corrections import (
    RECORD_KINDS,
    RESOLUTION_DECISIONS,
    STATE_PENDING,
    STATUS_PENDING_RECONCILIATION,
    STATUS_RECONCILED,
    correction_item,
    ensure_schema,
    impacts_for,
)

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def resolve_impacts(
    db: Any,
    *,
    correction: Dict[str, Any],
    decisions: Sequence[Dict[str, Any]],
    reviewer_id: str,
) -> Dict[str, Any]:
    """Reconcilia decisao por registro, com CAS e repeticao idempotente.

    Toda decisao e conferida ANTES de qualquer escrita (falha observavel,
    nada pela metade): registro desconhecido (`correction_impact_unknown`),
    decisao sem a versao do material revisado
    (`correction_impact_material_version_required`), decisao amarrada a
    material que ja mudou (`correction_impact_material_changed`), decisao ja
    registrada diferente (`correction_impact_already_resolved`) e pedido sem
    decisoes (`correction_decisions_required`). Cada decisao carrega a
    `material_version` que o revisor LEU: versao que nao e mais a vigente e
    recusada — a repeticao atrasada de uma decisao velha nunca decide sobre o
    material novo — e a gravacao reconfere a versao (CAS) contra a mudanca
    concorrente entre a leitura e a escrita. A mesma decisao repetida sobre a
    versao vigente e no-op que devolve o estado registrado (idempotencia).
    Quando nenhum impacto resta `pending`, o pedido fecha como `reconciled`
    (CAS versionado).
    """
    if not decisions:
        raise ValueError("correction_decisions_required")
    impacts = impacts_for(db, int(correction["id"]))
    by_record = {(item["record_kind"], int(item["record_id"])): item for item in impacts}
    normalized: List[Dict[str, Any]] = []
    for decision in decisions or ():
        kind = str(decision.get("record_kind") or "")
        record_id = decision.get("record_id")
        verdict = str(decision.get("decision") or "")
        if kind not in RECORD_KINDS or record_id is None:
            raise ValueError("correction_impact_unknown")
        if verdict not in RESOLUTION_DECISIONS:
            raise ValueError(f"correction_decision_unknown:{verdict}")
        key = (kind, int(record_id))
        impact = by_record.get(key)
        if impact is None:
            raise ValueError("correction_impact_unknown")
        raw_version = decision.get("material_version")
        if raw_version is None:
            raise ValueError("correction_impact_material_version_required")
        try:
            material_version = int(raw_version)
        except (TypeError, ValueError):
            raise ValueError(
                "correction_impact_material_version_required"
            ) from None
        if material_version != int(impact["material_version"]):
            # Decisao sobre material que ja mudou (repeticao atrasada ou
            # alteracao concorrente): recusa observavel e o bloqueio segue ate
            # uma decisao amarrada a versao vigente.
            raise ValueError("correction_impact_material_changed")
        if impact["state"] != STATE_PENDING:
            if impact["state"] == verdict:
                continue  # repeticao da mesma decisao: no-op idempotente
            raise ValueError("correction_impact_already_resolved")
        normalized.append(
            {
                "impact": impact,
                "decision": verdict,
                "reason": str(decision.get("reason") or "").strip() or None,
            }
        )

    if not normalized:
        # Replay completo das mesmas decisoes: estado registrado devolvido,
        # nada regravado (repeticao idempotente, versao preservada).
        return {"correction": correction, "impacts": impacts, "resolved": []}

    now = _now_iso()

    def _write() -> Dict[str, Any]:
        cursor = db.conn.cursor()
        try:
            for item in normalized:
                cursor.execute(
                    """
                    UPDATE derived_correction_impacts
                    SET state = ?, resolution_reason = ?, reviewer_id = ?,
                        decided_at = ?, updated_at = ?
                    WHERE id = ? AND state = ? AND material_version = ?
                    """,
                    (
                        item["decision"],
                        item["reason"],
                        str(reviewer_id),
                        now,
                        now,
                        item["impact"]["id"],
                        STATE_PENDING,
                        item["impact"]["material_version"],
                    ),
                )
                if cursor.rowcount != 1:
                    # Corrida entre a conferencia e a gravacao (o material
                    # mudou no meio da decisao): nada avanca silenciosamente e
                    # a causa e a versao do material, nao a decisao repetida.
                    current = cursor.execute(
                        "SELECT material_version FROM derived_correction_impacts"
                        " WHERE id = ?",
                        (int(item["impact"]["id"]),),
                    ).fetchone()
                    if current is None or int(current["material_version"]) != int(
                        item["impact"]["material_version"]
                    ):
                        raise ValueError("correction_impact_material_changed")
                    raise ValueError("correction_impact_already_resolved")
            remaining = cursor.execute(
                "SELECT COUNT(*) FROM derived_correction_impacts"
                " WHERE correction_id = ? AND state = ?",
                (int(correction["id"]), STATE_PENDING),
            ).fetchone()[0]
            status = STATUS_RECONCILED if not int(remaining) else STATUS_PENDING_RECONCILIATION
            # CAS contra o status lido DENTRO da transacao: a captura de uma
            # derivacao nova pode reabrir o pedido entre a carga do chamador e
            # aqui — o status segue o que esta pendente AGORA, nunca o recorte
            # antigo (que deixaria `reconciled` convivendo com impacto novo).
            current = cursor.execute(
                "SELECT status FROM derived_corrections WHERE id = ?",
                (int(correction["id"]),),
            ).fetchone()
            if current is None:
                raise ValueError("correction_not_found")
            current_status = str(current["status"])
            if status != current_status:
                cursor.execute(
                    "UPDATE derived_corrections SET status = ?,"
                    " version = version + 1, updated_at = ?"
                    " WHERE id = ? AND status = ?",
                    (status, now, int(correction["id"]), current_status),
                )
                if cursor.rowcount != 1:
                    raise ValueError("correction_cas_conflict")
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            logger.exception(
                "derived_corrections: falha ao reconciliar pedido id=%s",
                correction.get("id"),
            )
            raise
        except ValueError:
            # Recusa de CAS/decisao apos gravacao parcial: desfaz tudo —
            # nada avanca pela metade.
            db.conn.rollback()
            raise
        refreshed = correction_item(
            dict(
                cursor.execute(
                    "SELECT * FROM derived_corrections WHERE id = ?",
                    (int(correction["id"]),),
                ).fetchone()
            )
        )
        return {
            "correction": refreshed,
            "impacts": impacts_for(db, int(correction["id"])),
            "resolved": [
                {
                    "record_kind": item["impact"]["record_kind"],
                    "record_id": item["impact"]["record_id"],
                    "state": item["decision"],
                    "material_version": item["impact"]["material_version"],
                }
                for item in normalized
            ],
        }

    with db_lock(db):
        # Schema sob a guarda (revisao M2): o `ensure_schema` nunca roda —
        # nem commita — antes da guarda, no meio da transacao de outra
        # operacao na mesma conexao.
        ensure_schema(db)
        return _write()
