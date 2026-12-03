"""Elaboracoes e vozes do circuito minimo de interioridade (M1).

Persistencia de ``interiority_elaborations`` e ``interiority_voices`` (schema
em `core/db/interiority_store.py`): as tres vozes do contrato M0 (Secao 3.3) —
``canto`` (tese), ``contracanto`` (antitese) e ``coro`` (sintese) — sao
registros distintos com proveniencia propria, duracao observavel e status
proprio (``recorded``/``failed``/``absent``). Ausencia de sintese nunca e
fabricada: o status derivado (`elaboration_status`) apenas descreve o que foi
gravado.

Retentativas nunca duplicam: ``UNIQUE(elaboration_id, voice)`` com
``ON CONFLICT DO UPDATE`` na voz e ``UNIQUE(agent_instance, idempotency_key)``
na elaboracao. Voz concluida (``recorded``) e imutavel: primeiro gravador
vence e processamento concorrente nunca sobrescreve o texto persistido. O
fechamento (`finalize_elaboration`) deriva o status das vozes persistidas
dentro da propria tentativa CAS: nunca grava resultado calculado sobre vozes
mais antigas que as gravadas.

A resposta usa `state_snapshot`: status, warnings, vozes e versao vem do
mesmo estado verificado — nunca o status de um fechamento com vozes de outra
leitura, nem no replay. `ensure_finalized` converge o registro para as vozes
persistidas em toda janela — inclusive a janela em que a ultima voz foi
gravada e o fechamento ainda nao aconteceu (ou o gravador foi interrompido
antes dele) — e nada grava quando o registro ja as descreve: replay coerente
preserva a versao.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from core.db.cognitive_provenance import json_payload
from core.db.interiority_store import (
    ELABORATION_COMPLETED,
    ELABORATION_FAILED,
    ELABORATION_PARTIAL,
    ELABORATION_REFUSED,
    ELABORATION_RUNNING,
    ELABORATION_STATUSES,
    VOICE_ABSENT,
    VOICE_CANTO,
    VOICE_CORO,
    VOICE_ORDER,
    VOICE_RECORDED,
    VOICE_STATUSES,
    elaboration_item,
    ensure_schema,
    voice_item,
)

logger = logging.getLogger(__name__)

# Tentativas de fechamento CAS antes de declarar conflito de versao
# (mesmo padrao de ``knowledge_questions._MAX_TRANSITION_ATTEMPTS``).
_MAX_FINALIZE_ATTEMPTS = 3


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def elaboration_by_key(
    db: Any, agent_instance: str, idempotency_key: str
) -> Optional[Dict[str, Any]]:
    ensure_schema(db)
    row = db.conn.execute(
        "SELECT * FROM interiority_elaborations"
        " WHERE agent_instance = ? AND idempotency_key = ?",
        (agent_instance, idempotency_key),
    ).fetchone()
    return elaboration_item(dict(row)) if row is not None else None


def create_elaboration(
    db: Any,
    *,
    agent_instance: str,
    user_id: str,
    origin_relation_id: Optional[str],
    origin_class: str,
    idempotency_key: str,
    experience_id: Optional[int],
    gap_id: Optional[int],
    source_refs: Sequence[str],
    anchor_support: Optional[Dict[str, Any]] = None,
    status: str = ELABORATION_RUNNING,
    refusal_reason: Optional[str] = None,
    warnings: Optional[Sequence[str]] = None,
    subject: str = "",
) -> Dict[str, Any]:
    """Cria a elaboracao; as vozes sao gravadas depois.

    ``anchor_support`` preserva os vereditos de sustentacao verificados antes
    de qualquer geracao de texto. ``status='refused'`` registra a recusa de
    ancora bloqueante (mesmo criterio de ``experience.refused``): nada e
    gerado e ``refusal_reason`` traz o motivo auditavel. ``subject`` guarda o
    assunto do pedido original, vinculado a chave de idempotencia.
    """
    if status not in ELABORATION_STATUSES:
        raise ValueError(f"elaboration_status_unknown:{status}")
    ensure_schema(db)
    now = _now_iso()
    cursor = db.conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO interiority_elaborations
                (agent_instance, user_id, origin_relation_id, origin_class,
                 idempotency_key, experience_id, gap_id, subject,
                 source_refs_json, anchor_support_json, status, refusal_reason,
                 warnings_json, version, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                agent_instance,
                user_id,
                origin_relation_id,
                origin_class,
                idempotency_key,
                experience_id,
                gap_id,
                str(subject or ""),
                json_payload(list(source_refs), []),
                json_payload(anchor_support, {}),
                status,
                refusal_reason,
                json_payload(list(warnings or ()), []),
                now,
                now,
            ),
        )
        elaboration_id = int(cursor.lastrowid)
        db.conn.commit()
    except sqlite3.Error:
        db.conn.rollback()
        logger.exception(
            "interiority_elaborations: falha ao gravar elaboracao instance=%s",
            agent_instance,
        )
        raise
    row = cursor.execute(
        "SELECT * FROM interiority_elaborations WHERE id = ?", (elaboration_id,)
    ).fetchone()
    return elaboration_item(dict(row))


def record_voice(
    db: Any,
    elaboration_id: int,
    voice: str,
    *,
    status: str,
    content: Optional[str],
    error_detail: Optional[str],
    duration_ms: Optional[int],
    source_refs: Sequence[str],
    provenance: Dict[str, Any],
    origin_relation_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Grava (ou atualiza) uma voz; nunca sobrescreve uma voz concluida.

    ``UNIQUE(elaboration_id, voice_kind)`` + ``ON CONFLICT DO UPDATE``: nenhuma
    retentativa duplica registro de voz. O ``DO UPDATE`` so alcanca linhas nao
    concluidas (``failed``/``absent``): uma voz ``recorded`` e do primeiro
    gravador e nunca e sobrescrita por chamada concorrente ou posterior. O
    retorno e a linha vigente apos a gravacao — quando a escrita foi
    bloqueada por uma voz ja concluida, devolve a linha gravada, que e a base
    honesta para a voz seguinte. O carimbo de Relation acompanha o da
    elaboracao (expurgo direto, ``core/db/erase.py``).
    """
    if voice not in VOICE_ORDER:
        raise ValueError(f"voice_unknown:{voice}")
    if status not in VOICE_STATUSES:
        raise ValueError(f"voice_status_unknown:{status}")
    ensure_schema(db)
    now = _now_iso()
    cursor = db.conn.cursor()
    try:
        cursor.execute(
            """
            INSERT INTO interiority_voices
                (elaboration_id, origin_relation_id, voice_kind, content, status,
                 error_detail, duration_ms, source_refs_json, provenance_json,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(elaboration_id, voice_kind) DO UPDATE SET
                content = excluded.content,
                status = excluded.status,
                error_detail = excluded.error_detail,
                duration_ms = excluded.duration_ms,
                source_refs_json = excluded.source_refs_json,
                provenance_json = excluded.provenance_json,
                updated_at = excluded.updated_at
            WHERE interiority_voices.status <> 'recorded'
            """,
            (
                int(elaboration_id),
                origin_relation_id,
                voice,
                content,
                status,
                error_detail,
                duration_ms,
                json_payload(list(source_refs), []),
                json_payload(provenance, {}),
                now,
                now,
            ),
        )
        db.conn.commit()
    except sqlite3.Error:
        db.conn.rollback()
        logger.exception(
            "interiority_elaborations: falha ao gravar voz elaboration_id=%s voice=%s",
            elaboration_id,
            voice,
        )
        raise
    row = cursor.execute(
        "SELECT * FROM interiority_voices WHERE elaboration_id = ? AND voice_kind = ?",
        (int(elaboration_id), voice),
    ).fetchone()
    return voice_item(dict(row))


def voices_for(db: Any, elaboration_id: int) -> List[Dict[str, Any]]:
    ensure_schema(db)
    rows = db.conn.execute(
        "SELECT * FROM interiority_voices WHERE elaboration_id = ?"
        " ORDER BY CASE voice_kind WHEN 'canto' THEN 1"
        " WHEN 'contracanto' THEN 2 ELSE 3 END",
        (int(elaboration_id),),
    ).fetchall()
    return [voice_item(dict(row)) for row in rows]


def elaboration_status(voices: Sequence[Dict[str, Any]]) -> tuple:
    """Status e warnings derivados das vozes gravadas — nunca alem delas.

    ``completed`` = as tres vozes gravadas; ``failed`` = canto ausente/falho
    (sem base para contracanto e coro); ``partial`` = canto gravado com pelo
    menos uma voz ausente/falha. Ausencia de sintese e sempre declarada em
    ``warnings`` (``synthesis_absent``), nunca fabricada.
    """
    by_voice = {str(item.get("voice")): item for item in voices or ()}
    warnings: List[str] = []
    for voice in VOICE_ORDER:
        item = by_voice.get(voice) or {}
        status = str(item.get("status") or VOICE_ABSENT)
        if status != VOICE_RECORDED:
            warnings.append(f"{voice}_{status}")
    canto_status = str((by_voice.get(VOICE_CANTO) or {}).get("status") or VOICE_ABSENT)
    coro_status = str((by_voice.get(VOICE_CORO) or {}).get("status") or VOICE_ABSENT)
    if coro_status != VOICE_RECORDED:
        warnings.append("synthesis_absent")
    if canto_status != VOICE_RECORDED:
        return ELABORATION_FAILED, warnings
    if warnings:
        return ELABORATION_PARTIAL, warnings
    return ELABORATION_COMPLETED, warnings


def _voice_fingerprint(voices: Sequence[Dict[str, Any]]) -> str:
    """Impressao digital do estado das vozes (``voz:status`` por voz).

    E o unico estado do qual ``elaboration_status`` deriva; comparada na
    gravacao, impede que o fechamento registre um resultado calculado sobre
    vozes mais antigas que as persistidas.
    """
    return "|".join(
        f"{item.get('voice')}:{item.get('status')}"
        for item in sorted(voices or (), key=lambda item: str(item.get("voice")))
    )


def finalize_elaboration(
    db: Any,
    elaboration_id: int,
    *,
    attempts: int = _MAX_FINALIZE_ATTEMPTS,
) -> Dict[str, Any]:
    """Fecha a elaboracao com o status derivado das vozes persistidas (CAS).

    O status e calculado **dentro** de cada tentativa, a partir de uma leitura
    das vozes posterior a leitura da versao — nunca calculado antes e gravado
    depois. A gravacao e condicional (``version`` + impressao digital das
    vozes): se outra conexao gravou voz ou fechamento entre a leitura e a
    escrita, nada e gravado e a proxima tentativa recalcula pelo estado
    vigente. Assim o fechamento reflete as vozes persistidas de forma
    concorrente segura: um fechamento que calculou ``partial`` nunca
    sobrescreve o ``completed`` ja gravado. Conflito rele a linha e tenta de
    novo (mesmo padrao de ``knowledge_questions._MAX_TRANSITION_ATTEMPTS``);
    so apos esgotar as tentativas o conflito e declarado.
    """
    ensure_schema(db)
    cursor = db.conn.cursor()
    for _ in range(max(1, int(attempts))):
        now = _now_iso()
        row = cursor.execute(
            "SELECT * FROM interiority_elaborations WHERE id = ?", (int(elaboration_id),)
        ).fetchone()
        if row is None:
            raise ValueError("elaboration_not_found")
        version = int(dict(row).get("version") or 1)
        # Vozes relidas DEPOIS da versao: nunca mais antigas que a versao lida.
        voices = voices_for(db, int(elaboration_id))
        status, warnings = elaboration_status(voices)
        fingerprint = _voice_fingerprint(voices)
        try:
            cursor.execute(
                """
                UPDATE interiority_elaborations
                SET status = ?, warnings_json = ?, version = ?, updated_at = ?
                WHERE id = ? AND version = ?
                  AND COALESCE((SELECT group_concat(voice_kind || ':' || status, '|')
                                FROM (SELECT voice_kind, status FROM interiority_voices
                                      WHERE elaboration_id = ? ORDER BY voice_kind)), '')
                      = ?
                """,
                (
                    status,
                    json_payload(list(warnings), []),
                    version + 1,
                    now,
                    int(elaboration_id),
                    version,
                    int(elaboration_id),
                    fingerprint,
                ),
            )
            if cursor.rowcount != 1:
                db.conn.rollback()
                continue
            db.conn.commit()
        except sqlite3.Error:
            db.conn.rollback()
            logger.exception(
                "interiority_elaborations: falha ao fechar elaboration_id=%s",
                elaboration_id,
            )
            raise
        refreshed = cursor.execute(
            "SELECT * FROM interiority_elaborations WHERE id = ?", (int(elaboration_id),)
        ).fetchone()
        return elaboration_item(dict(refreshed))
    raise ValueError(f"elaboration_cas_conflict:{elaboration_id}")


_STATE_READ = (
    # Registro e vozes em UMA instrucao: uma so consulta e um so snapshot do
    # banco. Duas consultas separadas atravessam a gravacao de outra conexao
    # (o coro concluido entre elas) e misturam dois estados na resposta.
    "SELECT e.*,"
    " v.id AS v_id, v.origin_relation_id AS v_origin_relation_id,"
    " v.voice_kind AS v_voice_kind, v.content AS v_content,"
    " v.status AS v_status, v.error_detail AS v_error_detail,"
    " v.duration_ms AS v_duration_ms,"
    " v.source_refs_json AS v_source_refs_json,"
    " v.provenance_json AS v_provenance_json,"
    " v.created_at AS v_created_at, v.updated_at AS v_updated_at"
    " FROM interiority_elaborations e"
    " LEFT JOIN interiority_voices v ON v.elaboration_id = e.id"
    " WHERE e.id = ?"
    " ORDER BY CASE v.voice_kind WHEN 'canto' THEN 1"
    " WHEN 'contracanto' THEN 2 ELSE 3 END"
)


def _read_state(db: Any, elaboration_id: int) -> tuple:
    """Registro e vozes do mesmo estado (uma unica consulta)."""
    ensure_schema(db)
    rows = db.conn.execute(_STATE_READ, (int(elaboration_id),)).fetchall()
    if not rows:
        return None, []
    first = dict(rows[0])
    item = {key: value for key, value in first.items() if not key.startswith("v_")}
    voices: List[Dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        if data.get("v_id") is None:
            continue
        voices.append(
            voice_item(
                {
                    "id": data["v_id"],
                    "elaboration_id": int(elaboration_id),
                    "origin_relation_id": data["v_origin_relation_id"],
                    "voice_kind": data["v_voice_kind"],
                    "content": data["v_content"],
                    "status": data["v_status"],
                    "error_detail": data["v_error_detail"],
                    "duration_ms": data["v_duration_ms"],
                    "source_refs_json": data["v_source_refs_json"],
                    "provenance_json": data["v_provenance_json"],
                    "created_at": data["v_created_at"],
                    "updated_at": data["v_updated_at"],
                }
            )
        )
    return elaboration_item(item), voices


def _response_status(row: Dict[str, Any], voices: Sequence[Dict[str, Any]]) -> tuple:
    """Status e warnings que descrevem exatamente as vozes devolvidas.

    A recusa registrada e decisao (nunca derivada de vozes, que nao ha);
    para o resto o status deriva da mesma leitura de vozes da resposta —
    nunca o status de um fechamento anterior com vozes mais recentes.
    """
    if str(row.get("status")) == ELABORATION_REFUSED:
        return str(row.get("status")), list(row.get("warnings") or ())
    return elaboration_status(voices)


def _snapshot(row: Dict[str, Any], voices: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    status, warnings = _response_status(row, voices)
    return {
        "status": status,
        "warnings": list(warnings),
        "voices": list(voices),
        "version": row.get("version"),
    }


def state_snapshot(db: Any, elaboration_id: int) -> Dict[str, Any]:
    """Status, warnings, vozes e versao do MESMO estado — sempre coerente.

    A resposta nunca mistura o status de um fechamento com vozes de outra
    leitura: outra conexao pode concluir o coro entre o fechamento e a
    resposta, e o replay nunca devolve um status antigo com vozes mais
    recentes (o ``row`` lido no inicio do fluxo nao entra aqui). Tampouco
    devolve o status derivado das vozes com a versao de um registro
    divergente: na janela em que outra conexao gravou a ultima voz e ainda
    nao fechou (ou foi interrompida antes do fechamento), o registro converge
    para o gravado antes de a resposta ser montada e a resposta sai do
    proprio estado verificado — registro e vozes que se descrevem. Replay
    coerente nada regrava e preserva a versao.
    """
    row, voices = ensure_finalized(db, int(elaboration_id))
    return _snapshot(row, voices)


def ensure_finalized(
    db: Any,
    elaboration_id: int,
    *,
    attempts: int = _MAX_FINALIZE_ATTEMPTS,
) -> tuple:
    """Converge registro e vozes e devolve o estado (registro, vozes) verificado.

    Cobertura do fechamento (CAS de `finalize_elaboration`) e da recuperacao:
    elaboracao interrompida com as vozes gravadas, retentativa que mudou o
    estado, vozes concluidas por outra conexao depois do fechamento e a
    janela em que a ultima voz foi gravada e o fechamento ainda nao aconteceu
    (ou o gravador foi interrompido antes dele). Quando o registro ja
    descreve as vozes — replay de estado coerente — nada e gravado e a
    ``version`` e preservada. O estado devolvido e exatamente o verificado:
    nunca uma leitura posterior a verificacao. Se outra conexao mudar as
    vozes durante a gravacao, a proxima tentativa recalcula pelo estado
    vigente; esgotadas as tentativas, o conflito de versao e declarado.
    """
    ensure_schema(db)
    for _ in range(max(1, int(attempts))):
        row, voices = _read_state(db, int(elaboration_id))
        if row is None:
            raise ValueError("elaboration_not_found")
        status, warnings = _response_status(row, voices)
        if (status, list(warnings)) == (
            str(row.get("status")),
            list(row.get("warnings") or ()),
        ):
            return row, voices
        finalize_elaboration(db, int(elaboration_id))
    raise ValueError(f"elaboration_cas_conflict:{elaboration_id}")


def elaboration_result(db: Any, elaboration_id: int) -> Dict[str, Any]:
    """Resultado completo e observavel de uma elaboracao (registro + vozes)."""
    ensure_schema(db)
    row = db.conn.execute(
        "SELECT * FROM interiority_elaborations WHERE id = ?", (int(elaboration_id),)
    ).fetchone()
    if row is None:
        raise ValueError("elaboration_not_found")
    item = elaboration_item(dict(row))
    item["voices"] = voices_for(db, int(elaboration_id))
    return item


def list_elaborations_in_scope(
    db: Any, visibility: str, params: Sequence[Any], limit: int
) -> List[Dict[str, Any]]:
    """Lista elaboracoes completas/parciais no escopo (formato de
    ``question_read_scope``: ``params[0]`` e o ``agent_instance``)."""
    ensure_schema(db)
    rows = db.conn.execute(
        f"""
        SELECT * FROM interiority_elaborations
        WHERE agent_instance = ? AND {visibility} AND status IN (?, ?)
        ORDER BY id DESC LIMIT ?
        """,
        (*params, ELABORATION_COMPLETED, ELABORATION_PARTIAL, int(limit)),
    ).fetchall()
    return [elaboration_item(dict(row)) for row in rows]
