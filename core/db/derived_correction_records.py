"""Escrita do ledger de correcoes: pedido idempotente + captura transacional.

Gravacao de `derived_corrections` e `derived_correction_impacts` (schema,
constantes e leituras em `core/db/derived_corrections.py`; extraido daqui
pelo limite de 500 linhas do AGENTS.md, sem mudanca de comportamento — os
chamadores importam estas funcoes deste modulo). Reune o pedido unico
transacional (`create_correction`), a gravacao da derivacao nova com o
bloqueio ja aplicado na mesma transacao (`create_captured_elaboration`), a
gravacao da voz nova tambem com o bloqueio ja aplicado
(`record_captured_voice`), a captura transacional de derivacoes novas
(`capture_new_derivation`) e a decisao por registro (`resolve_impacts`,
reexportada de `core/db/derived_correction_resolve.py`); a caminhada de
linhagem ficou em `core/db/derived_correction_lineage.py` (mesmo criterio de
extracao).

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
# Reexport: a decisao por registro vive em `derived_correction_resolve.py`
# (limite de 500 linhas) e os chamadores seguem importando-a daqui.
from core.db.derived_correction_resolve import resolve_impacts  # noqa: F401
from core.db.derived_corrections import (
    ACTIONS,
    ACTION_RETRACTION,
    BLOCKING_STATES,
    KIND_VOICE,
    MAX_REASON_CHARS,
    MAX_SOURCE_REFS,
    ROLE_DERIVATION,
    STATE_PENDING,
    STATE_RETAINED,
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
from core.db.interiority_records import create_elaboration, record_voice_change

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
    changed_voices: Sequence[int] = (),
) -> List[Dict[str, Any]]:
    """Escrita pura da captura: sem lock nem commit — o dono da transacao manda.

    O registro novo entra sob TODOS os pedidos que cobrem a elaboracao: o
    impacto da propria elaboracao em QUALQUER estado (`pending`/`retracted`/
    `retained`) — ou qualquer impacto bloqueante na cadeia (fonte
    experiencia/questao) — encontra o pedido, mesmo quando a reconciliacao ja
    decidiu os ancestrais como `retained` no meio da geracao (a captura final
    achava pedido nenhum e a voz nova ficava sem revisao). O papel e
    `derivation` com a fonte imediata (mesmas linhas do `_closure`) e o estado
    e PROPRIO: `retracted` quando a linhagem foi retirada (`retracted`
    prevalece), senao `pending` — registro novo nunca herda `retained`, que e
    decisao sobre o material antigo; este fica bloqueado ate a decisao dele.
    Insercao idempotente (`INSERT OR IGNORE`): o que o `_closure` ja capturou
    — ou que a revisao ja decidiu — nunca duplica nem volta a bloquear. Um
    impacto novo `pending` reabre o pedido ja `reconciled` (ha reconciliacao
    pendente de novo). `ensure_schema` e do chamador: nada commita no meio da
    transacao de quem chama.

    `changed_voices` sao as vozes cujo MATERIAL visivel foi substituido nesta
    gravacao (retentativa que trocou `status`/`content`/`error_detail` de uma
    linha `failed`/`absent`): a decisao `retained` sobre o material antigo nao
    vale para o novo — a `material_version` do impacto avanca (decisao velha
    fica amarrada a versao que nao existe mais), o impacto `retained` volta a
    `pending` e o pedido reabre, ate uma decisao sobre a versao nova do
    material. Gravacao que nao altera o material nao passa aqui
    (idempotencia): nada reabre. `retracted` nao muda — ja bloqueia e e
    decisao sobre a linhagem, nao sobre o texto.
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
    params: List[Any] = [str(agent_instance), str(origin_relation_id or "")]
    for kind, record_id in chain:
        params.extend((kind, int(record_id)))
    hits = cursor.execute(
        "SELECT correction_id, record_kind, record_id, state"
        " FROM derived_correction_impacts"
        f" WHERE agent_instance = ? AND origin_relation_id = ? AND ({marks})",
        params,
    ).fetchall()
    states: Dict[int, str] = {}
    for hit in hits:
        correction_id = int(hit["correction_id"])
        state = str(hit["state"])
        covers = state in BLOCKING_STATES or (
            str(hit["record_kind"]) == TARGET_KIND_ELABORATION
            and int(hit["record_id"]) == int(elaboration_id)
        )
        if not covers:
            continue
        if state == STATE_RETRACTED:
            states[correction_id] = STATE_RETRACTED
        elif states.get(correction_id) != STATE_RETRACTED:
            states[correction_id] = STATE_PENDING
    shapes = _closure(
        db,
        agent_instance=str(agent_instance),
        origin_relation_id=str(origin_relation_id or ""),
        target_kind=TARGET_KIND_ELABORATION,
        target_id=int(elaboration_id),
        state=STATE_PENDING,
    )
    now = _now_iso()
    reopened: List[int] = []
    for voice_id in changed_voices:
        # Material novo exige decisao nova (revisao M2): a decisao sobre o
        # material ANTIGO da voz — e sobre a versao antiga dele — nao cobre o
        # texto que a retentativa gravou no lugar dele. A versao do material
        # AVANCA em todo impacto vivo (`pending`/`retained`), o `retained`
        # volta a `pending` e o pedido reabre: so uma decisao amarrada a
        # versao nova libera o conteudo. `retracted` nao muda — ja bloqueia e
        # e decisao sobre a linhagem, nao sobre o texto.
        touched = cursor.execute(
            "SELECT id, correction_id, state FROM derived_correction_impacts"
            " WHERE agent_instance = ? AND origin_relation_id = ?"
            "  AND record_kind = ? AND record_id = ?"
            "  AND state IN (?, ?)",
            (
                str(agent_instance),
                str(origin_relation_id or ""),
                KIND_VOICE,
                int(voice_id),
                STATE_PENDING,
                STATE_RETAINED,
            ),
        ).fetchall()
        for impact in touched:
            cursor.execute(
                "UPDATE derived_correction_impacts"
                " SET state = ?, material_version = material_version + 1,"
                " updated_at = ? WHERE id = ?",
                (STATE_PENDING, now, int(impact["id"])),
            )
            if str(impact["state"]) == STATE_RETAINED:
                reopened.append(int(impact["correction_id"]))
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
                if state == STATE_PENDING:
                    reopened.append(correction_id)
    for correction_id in reopened:
        # Registro novo `pending` = reconciliacao pendente de novo: o pedido ja
        # `reconciled` reabre ate a decisao do proprio registro novo.
        cursor.execute(
            "UPDATE derived_corrections SET status = ?, version = version + 1,"
            " updated_at = ? WHERE id = ? AND status = ?",
            (
                STATUS_PENDING_RECONCILIATION,
                now,
                int(correction_id),
                STATUS_RECONCILED,
            ),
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
    retorno do conteudo (M2, item 3). A voz nova nao espera por ela:
    `record_captured_voice` ja grava voz e bloqueio no mesmo commit; esta
    captura cobre o que nasceu fora daquele caminho e reforca o fim do fluxo.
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


def record_captured_voice(
    db: Any, elaboration_id: int, voice: str, **fields: Any
) -> Dict[str, Any]:
    """Grava a voz e captura o bloqueio dela na MESMA transacao (M2).

    A voz nova nasce ja na trilha: gravacao e captura sao UM commit sob a
    guarda `core.db.db_lock` — o leitor concorrente (inclusive o
    `context.retrieve` no meio da geracao) nunca enxerga voz nova sem o
    bloqueio dela. E o bloqueio e ate a decisao DO PROPRIO REGISTRO: a
    reconciliacao que ja marcou a elaboracao (ou a fonte) como `retained`
    nao deixa a voz que nasce depois dela visivel sem revisao. Vale tambem
    para a retentativa que SUBSTITUI o material de uma voz `failed`/`absent`
    na mesma linha: a decisao sobre o material antigo nao cobre o novo — a
    `material_version` do impacto avanca e ele volta a `pending` ate uma
    decisao amarrada a versao nova (gravacao que nao altera o material e
    idempotente e nada reabre). Falha antes do commit nao deixa voz
    nem bloqueio pela metade (rollback unico). Os kwargs sao exatamente os de
    `core.db.interiority_records.record_voice`.
    """

    def _write() -> Dict[str, Any]:
        scope = db.conn.execute(
            "SELECT agent_instance, origin_relation_id"
            " FROM interiority_elaborations WHERE id = ?",
            (int(elaboration_id),),
        ).fetchone()
        if scope is None:
            raise ValueError("elaboration_not_found")
        try:
            row, changed = record_voice_change(
                db, elaboration_id, voice, commit=False, **fields
            )
            _capture_write(
                db,
                agent_instance=str(scope["agent_instance"] or ""),
                origin_relation_id=str(scope["origin_relation_id"] or ""),
                elaboration_id=int(elaboration_id),
                changed_voices=(int(row["id"]),) if changed else (),
            )
            db.conn.commit()
        except BaseException:
            # Transacao unica: falha na captura desfaz tambem a voz — nunca
            # fica voz nova sem o bloqueio cobrindo-a.
            db.conn.rollback()
            raise
        return row

    with db_lock(db):
        # Schema sob a guarda (revisao M2): o `ensure_schema` nunca roda —
        # nem commita — antes da guarda, no meio da transacao de outra
        # operacao na mesma conexao.
        ensure_schema(db)
        return _write()
