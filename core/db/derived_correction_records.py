"""Escrita do ledger de correcoes: pedido idempotente + reconciliacao CAS.

Gravacao de `derived_corrections` e `derived_correction_impacts` (schema,
constantes e leituras em `core/db/derived_corrections.py`; extraido daqui
pelo limite de 500 linhas do AGENTS.md, sem mudanca de comportamento — os
chamadores importam estas funcoes deste modulo). Reune a propagacao
fonte->derivacoes (`_closure`), o pedido unico transacional
(`create_correction`) e a decisao por registro (`resolve_impacts`).

Falha nunca fabrica progresso: transacao unica com rollback (inclusive em
recusa de CAS/decisao apos gravacao parcial) e retentativa idempotente
pelo par (`agent_instance`, `idempotency_key`) e pela decisao repetida.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.db.cognitive_provenance import json_payload, normalize_source_refs
from core.db.derived_corrections import (
    ACTIONS,
    ACTION_RETRACTION,
    KIND_VOICE,
    MAX_REASON_CHARS,
    MAX_SOURCE_REFS,
    RECORD_KINDS,
    RESOLUTION_DECISIONS,
    ROLE_DERIVATION,
    ROLE_SOURCE,
    STATE_PENDING,
    STATE_RETRACTED,
    STATUS_PENDING_RECONCILIATION,
    STATUS_RECONCILED,
    TARGET_KIND_ELABORATION,
    TARGET_KIND_EXPERIENCE,
    TARGET_KIND_QUESTION,
    TARGET_KINDS,
    correction_item,
    ensure_schema,
    impacts_for,
)

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _upstream_of_elaboration(row: Dict[str, Any]) -> Tuple[Optional[str], Optional[int]]:
    if row.get("experience_id") is not None:
        return TARGET_KIND_EXPERIENCE, int(row["experience_id"])
    if row.get("gap_id") is not None:
        return TARGET_KIND_QUESTION, int(row["gap_id"])
    return None, None


def _closure(
    db: Any,
    *,
    agent_instance: str,
    origin_relation_id: str,
    target_kind: str,
    target_id: int,
    state: str,
) -> List[Dict[str, Any]]:
    """Registros afetados: o alvo pedido + derivacoes deterministicas.

    Linhagem por referencias explicitas do circuito M1 (experiencia ->
    elaboracoes (`experience_id`) -> vozes; questao -> elaboracoes
    (`gap_id`) -> vozes; elaboracao -> vozes). Historico proprio da fonte
    (eventos de ciclo de vida, revisoes/ancoras da questao) nao e material
    derivado e nao entra. So linhas do MESMO escopo (instancia + Relation)
    sao alcancadas.
    """
    now = _now_iso()
    cursor = db.conn.execute
    impacts: List[Dict[str, Any]] = []
    seen = set()

    def add(
        kind: str,
        record_id: int,
        role: str,
        upstream_kind: Optional[str],
        upstream_id: Optional[int],
    ) -> None:
        key = (kind, int(record_id))
        if key in seen:
            return
        seen.add(key)
        impacts.append(
            {
                "record_kind": kind,
                "record_id": int(record_id),
                "role": role,
                "upstream_kind": upstream_kind,
                "upstream_id": upstream_id,
                "state": state,
                "created_at": now,
                "updated_at": now,
            }
        )

    source_upstream: Tuple[Optional[str], Optional[int]] = (None, None)
    if target_kind == TARGET_KIND_ELABORATION:
        row = cursor(
            "SELECT experience_id, gap_id FROM interiority_elaborations"
            " WHERE id = ?",
            (int(target_id),),
        ).fetchone()
        if row is not None:
            source_upstream = _upstream_of_elaboration(dict(row))
    add(target_kind, target_id, ROLE_SOURCE, *source_upstream)

    elaborations: List[Tuple[int, Optional[str], Optional[int]]] = []
    if target_kind in (TARGET_KIND_EXPERIENCE, TARGET_KIND_QUESTION):
        column = "experience_id" if target_kind == TARGET_KIND_EXPERIENCE else "gap_id"
        rows = cursor(
            "SELECT id, experience_id, gap_id FROM interiority_elaborations"
            f" WHERE {column} = ? AND agent_instance = ? AND origin_relation_id = ?",
            (int(target_id), str(agent_instance), str(origin_relation_id or "")),
        ).fetchall()
        for row in rows:
            up_kind, up_id = target_kind, int(target_id)
            elaborations.append((int(row["id"]), up_kind, up_id))
            add(TARGET_KIND_ELABORATION, int(row["id"]), ROLE_DERIVATION, up_kind, up_id)
    elif target_kind == TARGET_KIND_ELABORATION:
        elaborations.append(
            (int(target_id), source_upstream[0], source_upstream[1])
        )

    for elaboration_id, _up_kind, _up_id in elaborations:
        rows = cursor(
            "SELECT id FROM interiority_voices WHERE elaboration_id = ?",
            (elaboration_id,),
        ).fetchall()
        for row in rows:
            add(
                KIND_VOICE,
                int(row["id"]),
                ROLE_DERIVATION,
                TARGET_KIND_ELABORATION,
                elaboration_id,
            )
    return impacts


# ---------------------------------------------------------------------------
# Escrita: pedido idempotente + reconciliacao CAS
# ---------------------------------------------------------------------------


def create_correction(
    db: Any,
    *,
    agent_instance: str,
    origin_relation_id: str,
    user_id: str,
    idempotency_key: str,
    action: str,
    target_kind: str,
    target_id: int,
    reason: str,
    source_refs: Sequence[str],
) -> Dict[str, Any]:
    """Grava pedido + impactos em UMA transacao (falha nao fabrica progresso).

    Retratacao nasce resolvida (`retracted` em todos os impactos); correcao
    nasce com todos os impactos `pending` (recuperacao bloqueada ate a
    reconciliacao). Corrida de chave unica levanta `sqlite3.IntegrityError`
    para o chamador devolver o replay do vencedor.
    """
    if action not in ACTIONS:
        raise ValueError(f"correction_action_unknown:{action}")
    if target_kind not in TARGET_KINDS:
        raise ValueError(f"correction_target_kind_unknown:{target_kind}")
    reason_text = str(reason or "").strip()
    if not reason_text:
        raise ValueError("correction_reason_required")
    if len(reason_text) > MAX_REASON_CHARS:
        raise ValueError("correction_reason_too_long")
    refs = normalize_source_refs(source_refs)
    if not refs:
        raise ValueError("source_refs_required")
    if len(refs) > MAX_SOURCE_REFS:
        raise ValueError("source_refs_too_many")
    ensure_schema(db)

    resolved_state = STATE_RETRACTED if action == ACTION_RETRACTION else STATE_PENDING
    status = (
        STATUS_RECONCILED
        if action == ACTION_RETRACTION
        else STATUS_PENDING_RECONCILIATION
    )
    now = _now_iso()
    lock = getattr(db, "_lock", None)

    def _write() -> Dict[str, Any]:
        cursor = db.conn.cursor()
        try:
            cursor.execute(
                """
                INSERT INTO derived_corrections
                    (agent_instance, origin_relation_id, user_id, idempotency_key,
                     action, target_kind, target_id, reason, source_refs_json,
                     status, version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    str(agent_instance),
                    str(origin_relation_id or ""),
                    str(user_id),
                    str(idempotency_key),
                    action,
                    target_kind,
                    int(target_id),
                    reason_text,
                    json_payload(refs, []),
                    status,
                    now,
                    now,
                ),
            )
            correction_id = int(cursor.lastrowid)
            for impact in _closure(
                db,
                agent_instance=str(agent_instance),
                origin_relation_id=str(origin_relation_id or ""),
                target_kind=target_kind,
                target_id=int(target_id),
                state=resolved_state,
            ):
                cursor.execute(
                    """
                    INSERT INTO derived_correction_impacts
                        (correction_id, agent_instance, origin_relation_id,
                         record_kind, record_id, role, upstream_kind, upstream_id,
                         state, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        correction_id,
                        str(agent_instance),
                        str(origin_relation_id or ""),
                        impact["record_kind"],
                        impact["record_id"],
                        impact["role"],
                        impact["upstream_kind"],
                        impact["upstream_id"],
                        impact["state"],
                        impact["created_at"],
                        impact["updated_at"],
                    ),
                )
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            logger.exception(
                "derived_corrections: falha ao gravar pedido instance=%s",
                agent_instance,
            )
            raise
        return {
            "correction": correction_item(
                dict(
                    cursor.execute(
                        "SELECT * FROM derived_corrections WHERE id = ?",
                        (correction_id,),
                    ).fetchone()
                )
            ),
            "impacts": impacts_for(db, correction_id),
        }

    if lock is None:
        return _write()
    with lock:
        return _write()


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
    decisao ja registrada diferente (`correction_impact_already_resolved`) e
    pedido sem decisoes (`correction_decisions_required`). A mesma decisao
    repetida e no-op que devolve o estado registrado. Quando nenhum impacto
    resta `pending`, o pedido fecha como `reconciled` (CAS versionado).
    """
    ensure_schema(db)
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
    lock = getattr(db, "_lock", None)

    def _write() -> Dict[str, Any]:
        cursor = db.conn.cursor()
        try:
            for item in normalized:
                cursor.execute(
                    """
                    UPDATE derived_correction_impacts
                    SET state = ?, resolution_reason = ?, reviewer_id = ?,
                        decided_at = ?, updated_at = ?
                    WHERE id = ? AND state = ?
                    """,
                    (
                        item["decision"],
                        item["reason"],
                        str(reviewer_id),
                        now,
                        now,
                        item["impact"]["id"],
                        STATE_PENDING,
                    ),
                )
                if cursor.rowcount != 1:
                    # Corrida entre a conferencia e a gravacao: nada avanca
                    # silenciosamente.
                    raise ValueError("correction_impact_already_resolved")
            remaining = cursor.execute(
                "SELECT COUNT(*) FROM derived_correction_impacts"
                " WHERE correction_id = ? AND state = ?",
                (int(correction["id"]), STATE_PENDING),
            ).fetchone()[0]
            status = STATUS_RECONCILED if not int(remaining) else STATUS_PENDING_RECONCILIATION
            if status != str(correction.get("status")):
                cursor.execute(
                    "UPDATE derived_corrections SET status = ?,"
                    " version = version + 1, updated_at = ?"
                    " WHERE id = ? AND status = ?",
                    (status, now, int(correction["id"]), str(correction.get("status"))),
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
                }
                for item in normalized
            ],
        }

    if lock is None:
        return _write()
    with lock:
        return _write()
