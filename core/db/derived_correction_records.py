"""Escrita do ledger de correcoes: pedido idempotente + reconciliacao CAS.

Gravacao de `derived_corrections` e `derived_correction_impacts` (schema,
constantes e leituras em `core/db/derived_corrections.py`; extraido daqui
pelo limite de 500 linhas do AGENTS.md, sem mudanca de comportamento — os
chamadores importam estas funcoes deste modulo). Reune o pedido unico
transacional (`create_correction`), a gravacao da derivacao nova com o
bloqueio ja aplicado na mesma transacao (`create_captured_elaboration`), a
captura transacional de derivacoes novas (`capture_new_derivation`) e a
decisao por registro (`resolve_impacts`); a caminhada de linhagem ficou em
`core/db/derived_correction_lineage.py` (mesmo criterio de extracao).

Falha nunca fabrica progresso: transacao unica com rollback (inclusive em
recusa de CAS/decisao apos gravacao parcial) e retentativa idempotente
pelo par (`agent_instance`, `idempotency_key`) e pela decisao repetida.
Escrita e leitura compartilham a guarda `core.db.db_lock` (reentrante por
thread e exclusiva TAMBEM ENTRE PROCESSOS): o leitor concorrente nunca
enxerga a derivacao nova sem o bloqueio (M2, item 3).
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Sequence

from core.db.cognitive_provenance import json_payload, normalize_source_refs
from core.db.db_lock import db_lock
from core.db.derived_correction_lineage import closure as _closure
from core.db.derived_corrections import (
    ACTIONS,
    ACTION_RETRACTION,
    MAX_REASON_CHARS,
    MAX_SOURCE_REFS,
    RECORD_KINDS,
    RESOLUTION_DECISIONS,
    ROLE_DERIVATION,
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
from core.db.interiority_records import create_elaboration

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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

    resolved_state = STATE_RETRACTED if action == ACTION_RETRACTION else STATE_PENDING
    status = (
        STATUS_RECONCILED
        if action == ACTION_RETRACTION
        else STATUS_PENDING_RECONCILIATION
    )
    now = _now_iso()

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

    with db_lock(db):
        # Schema sob a guarda (revisao M2): o `ensure_schema` nunca roda —
        # nem commita — antes da guarda, no meio da transacao de outra
        # operacao na mesma conexao.
        ensure_schema(db)
        return _write()


def _capture_write(
    db: Any,
    *,
    agent_instance: str,
    origin_relation_id: str,
    elaboration_id: int,
) -> List[Dict[str, Any]]:
    """Escrita pura da captura: sem lock nem commit — o dono da transacao manda.

    A derivacao nova entra sob TODOS os pedidos cuja fonte
    (experiencia/questao) ou a propria elaboracao estao bloqueados
    (`pending`/`retracted`), com papel `derivation` e fonte imediata (mesmas
    linhas do `_closure`); o estado segue o impacto bloqueador (`retracted`
    prevalece). Insercao idempotente (`INSERT OR IGNORE`): o que o `_closure`
    ja capturou — ou que a revisao ja decidiu — nunca duplica nem volta a
    bloquear. `ensure_schema` e do chamador: nada commita no meio da transacao
    de quem chama.
    """
    row = db.conn.execute(
        "SELECT experience_id, gap_id FROM interiority_elaborations WHERE id = ?",
        (int(elaboration_id),),
    ).fetchone()
    if row is None:
        raise ValueError("elaboration_not_found")
    chain = [(TARGET_KIND_ELABORATION, int(elaboration_id))]
    if row["experience_id"] is not None:
        chain.append((TARGET_KIND_EXPERIENCE, int(row["experience_id"])))
    if row["gap_id"] is not None:
        chain.append((TARGET_KIND_QUESTION, int(row["gap_id"])))
    cursor = db.conn.cursor()
    captured: List[Dict[str, Any]] = []
    marks = " OR ".join("(record_kind = ? AND record_id = ?)" for _ in chain)
    params: List[Any] = [
        str(agent_instance),
        str(origin_relation_id or ""),
        STATE_PENDING,
        STATE_RETRACTED,
    ]
    for kind, record_id in chain:
        params.extend((kind, int(record_id)))
    hits = cursor.execute(
        "SELECT correction_id, state FROM derived_correction_impacts"
        " WHERE agent_instance = ? AND origin_relation_id = ?"
        f" AND state IN (?, ?) AND ({marks})",
        params,
    ).fetchall()
    states: Dict[int, str] = {}
    for hit in hits:
        correction_id = int(hit["correction_id"])
        if states.get(correction_id) != STATE_RETRACTED:
            states[correction_id] = str(hit["state"])
    shapes = _closure(
        db,
        agent_instance=str(agent_instance),
        origin_relation_id=str(origin_relation_id or ""),
        target_kind=TARGET_KIND_ELABORATION,
        target_id=int(elaboration_id),
        state=STATE_PENDING,
    )
    now = _now_iso()
    for correction_id, state in states.items():
        for shape in shapes:
            cursor.execute(
                "INSERT OR IGNORE INTO derived_correction_impacts"
                " (correction_id, agent_instance, origin_relation_id,"
                "  record_kind, record_id, role, upstream_kind, upstream_id,"
                "  state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    correction_id,
                    str(agent_instance),
                    str(origin_relation_id or ""),
                    shape["record_kind"],
                    shape["record_id"],
                    ROLE_DERIVATION,
                    shape["upstream_kind"],
                    shape["upstream_id"],
                    state,
                    now,
                    now,
                ),
            )
            if cursor.rowcount:
                captured.append(
                    {
                        "correction_id": correction_id,
                        "record_kind": shape["record_kind"],
                        "record_id": shape["record_id"],
                        "state": state,
                    }
                )
    return captured


def capture_new_derivation(
    db: Any,
    *,
    agent_instance: str,
    origin_relation_id: str,
    elaboration_id: int,
) -> List[Dict[str, Any]]:
    """Propaga o bloqueio para a elaboracao nova e suas vozes, transacional.

    O `_closure` do pedido so enxerga derivacoes existentes no momento do
    pedido: uma elaboracao criada depois — inclusive durante o proprio pedido
    (a corrida entre correcao e elaboracao) — ficaria fora da trilha e
    apareceria em `context.retrieve`. Aqui as derivacoes novas entram na
    trilha (`_capture_write`), em UMA transacao com rollback: falha nunca
    propaga o bloqueio pela metade. O chamador do fluxo executa esta captura
    tambem quando a geracao falha: bloqueio antes de qualquer leitura ou
    retorno do conteudo (M2, item 3).
    """

    def _write() -> List[Dict[str, Any]]:
        try:
            captured = _capture_write(
                db,
                agent_instance=str(agent_instance),
                origin_relation_id=str(origin_relation_id or ""),
                elaboration_id=int(elaboration_id),
            )
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            logger.exception(
                "derived_corrections: falha ao propagar derivacao nova elaboration=%s",
                elaboration_id,
            )
            raise
        return captured

    with db_lock(db):
        # Schema sob a guarda (revisao M2): o `ensure_schema` nunca roda —
        # nem commita — antes da guarda, no meio da transacao de outra
        # operacao na mesma conexao.
        ensure_schema(db)
        return _write()


def create_captured_elaboration(db: Any, **elaboration: Any) -> Dict[str, Any]:
    """Cria a elaboracao e captura o bloqueio dela na MESMA transacao (M2).

    A derivacao nova nunca fica visivel sem o bloqueio ja aplicado: gravacao
    da elaboracao e propagacao do bloqueio sao UM commit — leitor concorrente
    enxerga as duas coisas ou nada. E a gravacao do par com a verificacao da
    fonte feita pelo chamador sob a mesma guarda (`core.db.db_lock`): o pedido
    que chega entre a verificacao e a gravacao e coberto aqui. Falha antes do
    commit nao deixa derivacao nem bloqueio pela metade (rollback unico).
    Os kwargs sao exatamente os de `core.db.interiority_records.create_elaboration`.
    """
    instance = str(elaboration.get("agent_instance") or "")
    relation = str(elaboration.get("origin_relation_id") or "")

    def _write() -> Dict[str, Any]:
        try:
            row = create_elaboration(db, commit=False, **elaboration)
            _capture_write(
                db,
                agent_instance=instance,
                origin_relation_id=relation,
                elaboration_id=int(row["id"]),
            )
            db.conn.commit()
        except BaseException:
            # Transacao unica: falha na captura desfaz tambem a elaboracao —
            # nunca fica derivacao nova sem o bloqueio cobrindo-a.
            db.conn.rollback()
            raise
        return row

    with db_lock(db):
        # Schema sob a guarda (revisao M2): o `ensure_schema` nunca roda —
        # nem commita — antes da guarda, no meio da transacao de outra
        # operacao na mesma conexao.
        ensure_schema(db)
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

    with db_lock(db):
        # Schema sob a guarda (revisao M2): o `ensure_schema` nunca roda —
        # nem commita — antes da guarda, no meio da transacao de outra
        # operacao na mesma conexao.
        ensure_schema(db)
        return _write()
