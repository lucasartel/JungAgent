"""Gravacao de elaboracoes e vozes do circuito minimo de interioridade (M1).

Extraido de `core/db/interiority_elaborations.py` (limite de 500 linhas por
arquivo novo, AGENTS.md), sem mudanca de comportamento — os chamadores seguem
importando de `core.db.interiority_elaborations`, que reexporta estas
funcoes. ``create_elaboration`` cria o registro; ``record_voice`` grava (ou
atualiza) uma voz sem nunca sobrescrever uma voz concluida: retentativas
nunca duplicam (``UNIQUE(elaboration_id, voice_kind)`` com ``ON CONFLICT DO
UPDATE`` que so alcanca linhas nao concluidas, e
``UNIQUE(agent_instance, idempotency_key)`` na elaboracao), e a voz
``recorded`` e do primeiro gravador.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Sequence, Tuple

from core.db.cognitive_provenance import json_payload
from core.db.interiority_store import (
    ELABORATION_RUNNING,
    ELABORATION_STATUSES,
    VOICE_ORDER,
    VOICE_STATUSES,
    elaboration_item,
    ensure_schema,
    voice_item,
)

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Material visivel de uma voz: o que a revisao decide. Trocar `status`,
# `content` ou `error_detail` muda o que o leitor ve da voz e volta a exigir
# decisao; metricas (`duration_ms`) e proveniencia (`source_refs`,
# `provenance`) nao sao material — troca-las sozinha nao reabre decisao
# nenhuma (a retentativa que nao altera o material e idempotente).
VOICE_MATERIAL_FIELDS: Sequence[str] = ("status", "content", "error_detail")


def voice_material(row: Any) -> tuple:
    """Material visivel da linha de voz, em tupla comparavel.

    ``None`` quando nao ha linha; para linhas, os campos de
    ``VOICE_MATERIAL_FIELDS`` na mesma ordem — a comparacao de antes/depois da
    gravacao diz se o material mudou de fato para o leitor.
    """
    data = dict(row) if row is not None else {}
    return tuple(data.get(field) for field in VOICE_MATERIAL_FIELDS)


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
    commit: bool = True,
) -> Dict[str, Any]:
    """Cria a elaboracao; as vozes sao gravadas depois.

    ``anchor_support`` preserva os vereditos de sustentacao verificados antes
    de qualquer geracao de texto. ``status='refused'`` registra a recusa de
    ancora bloqueante (mesmo criterio de ``experience.refused``): nada e
    gerado e ``refusal_reason`` traz o motivo auditavel. ``subject`` guarda o
    assunto do pedido original, vinculado a chave de idempotencia.

    ``commit=False`` entrega a transacao ao chamador (a derivacao nova e o
    bloqueio dela gravam no MESMO commit, M2, item 3): nada e commitado aqui
    e o rollback tambem e do chamador.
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
        if commit:
            db.conn.commit()
    except sqlite3.Error:
        if commit:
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
    commit: bool = True,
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

    ``commit=False`` entrega a transacao ao chamador (a voz nova e o bloqueio
    dela gravam no MESMO commit, M2, item 3): nada e commitado aqui e o
    rollback tambem e do chamador.

    Quem precisa saber se o MATERIAL visivel mudou (para reabrir a decisao de
    revisao sobre ele) usa ``record_voice_change``, que devolve esse sinal
    junto com a linha — o contrato da gravacao e o mesmo.
    """
    row, _changed = record_voice_change(
        db,
        elaboration_id,
        voice,
        status=status,
        content=content,
        error_detail=error_detail,
        duration_ms=duration_ms,
        source_refs=source_refs,
        provenance=provenance,
        origin_relation_id=origin_relation_id,
        commit=commit,
    )
    return row


def record_voice_change(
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
    commit: bool = True,
) -> Tuple[Dict[str, Any], bool]:
    """Grava a voz e devolve (linha vigente, o material visivel mudou).

    A gravacao e exatamente a de ``record_voice`` (retentativa nunca duplica
    e nunca sobrescreve voz ``recorded``); o segundo item do retorno diz se a
    gravacao trocou o material visivel da voz (``voice_material``):
    ``True`` apenas quando o que o leitor ve da linha mudou de fato — replay
    identico, gravacao que cai na guarda da voz ``recorded`` e troca so de
    metrica/proveniencia devolvem ``False`` e nada reabre para decisao. Voz
    que acabou de nascer tambem e ``False``: a entrada dela na trilha de
    revisao e do nascimento (captura do bloqueio), nao de substituicao de
    material. Quem substituiu material decidido (`retained`) reabre a decisao
    sobre o material novo (`core/db/derived_correction_records`).
    """
    if voice not in VOICE_ORDER:
        raise ValueError(f"voice_unknown:{voice}")
    if status not in VOICE_STATUSES:
        raise ValueError(f"voice_status_unknown:{status}")
    ensure_schema(db)
    now = _now_iso()
    cursor = db.conn.cursor()
    previous = cursor.execute(
        "SELECT * FROM interiority_voices"
        " WHERE elaboration_id = ? AND voice_kind = ?",
        (int(elaboration_id), voice),
    ).fetchone()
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
              AND (interiority_voices.content IS NOT excluded.content
                   OR interiority_voices.status IS NOT excluded.status
                   OR interiority_voices.error_detail IS NOT excluded.error_detail
                   OR interiority_voices.duration_ms IS NOT excluded.duration_ms
                   OR interiority_voices.source_refs_json IS NOT excluded.source_refs_json
                   OR interiority_voices.provenance_json IS NOT excluded.provenance_json)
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
        if commit:
            db.conn.commit()
    except sqlite3.Error:
        if commit:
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
    item = voice_item(dict(row))
    # O material so "mudou" quando a gravacao trocou o que o leitor ve de uma
    # linha que ja existia: a que nasceu agora entra na trilha pelo nascimento
    # e a gravacao bloqueada pela voz `recorded` devolve a linha antiga (materiais
    # iguais, `False`).
    changed = previous is not None and voice_material(previous) != voice_material(item)
    return item, changed
