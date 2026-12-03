"""Fluxo explicito de geracao das vozes da elaboracao (M1).

Orquestra ``canto`` -> ``contracanto`` -> ``coro`` (contrato M0, Secao 3.3)
sem nenhuma chamada implicita de modelo: o chamador injeta
``voice_generator(voice, payload) -> str | None`` e cada geracao e registrada
como ciclo observavel (duracao por voz). ``None``/vazio = ausencia legitima
de conteudo (para ``coro``, ausencia de sintese); excecao = falha observavel.

Guarantias (mestre, Secao 5.1):

* **Falha nao fabrica progresso**: sem canto gravado nao ha geracao (vozes
  ficam ``absent`` com ``canto_unavailable``) e a elaboracao fecha ``failed``;
  falha do coro nunca e substituida por texto de outra voz — a ausencia de
  sintese e declarada (``synthesis_absent``).
* **Retentativa nunca duplica**: vozes ja gravadas sao reaproveitadas; as
  restantes reexecutam e atualizam a propria linha
  (``UNIQUE(elaboration_id, voice)``).
* **Persistencia antes da cadeia**: uma voz so alimenta a proxima apos a
  propria persistencia confirmada; geracao sem gravacao nunca vira base do
  coro (a voz fica ``failed`` com ``voice_persistence_failed``).
* **Replay finaliza o que ja esta gravado**: elaboracao interrompida com as
  tres vozes registradas e fechada no replay a partir do gravado, sem
  regerar vozes.
* **Cadeia honesta**: o coro so recebe o contracanto que existir de fato
  (``None`` quando a antitese falhou), como no pipeline existente
  (`core/engine.py`) que devolve a tese com ``warnings`` quando o coro falha —
  la a resposta conversacional usa a tese como texto; aqui a ausencia de
  sintese fica registrada, nunca convertida em sintese.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Optional, Sequence

from core.db.cognitive_provenance import cognitive_provenance
from core.db.interiority_elaborations import (
    elaboration_status,
    finalize_elaboration,
    record_voice,
    voices_for,
)
from core.db.interiority_store import (
    ELABORATION_RUNNING,
    MAX_VOICE_CONTENT_CHARS,
    VOICE_ABSENT,
    VOICE_CANTO,
    VOICE_CONTRACANTO,
    VOICE_CORO,
    VOICE_FAILED,
    VOICE_ORDER,
    VOICE_RECORDED,
)

logger = logging.getLogger(__name__)

# Contrato do gerador de voz (fluxo explicito): recebe a voz e o payload de
# material e devolve o texto gerado; ``None``/vazio = ausencia legitima de
# conteudo (para ``coro``, ausencia de sintese). Excecao = falha observavel.
VoiceGenerator = Callable[[str, Dict[str, Any]], Optional[str]]


def run_voice_flow(
    db: Any,
    *,
    row: Dict[str, Any],
    refs: Sequence[str],
    generator: VoiceGenerator,
    participant: str,
    instance: str,
    relation_id: str,
    origin_class: str,
    experience: Optional[Dict[str, Any]],
    question: Optional[Dict[str, Any]],
    subject: str,
    reused: bool,
) -> Dict[str, Any]:
    """Executa (ou retoma) as vozes de uma elaboracao e devolve o resultado.

    ``row`` e a linha da elaboracao (nova em ``running`` ou existente por
    replay de ``idempotency_key``). O resultado traz status derivado das
    vozes, warnings, cada voz e o estado da sintese — nada alem do gravado.
    """
    elaboration_id = int(row["id"])
    recorded = {item["voice"]: item for item in voices_for(db, elaboration_id)}
    texts: Dict[str, Optional[str]] = {VOICE_CANTO: None, VOICE_CONTRACANTO: None}
    reran = False
    for voice in VOICE_ORDER:
        current = recorded.get(voice)
        if current is not None and current.get("status") == VOICE_RECORDED:
            if voice in texts:
                texts[voice] = current.get("content")
            continue
        if reused:
            reran = True
        if texts.get(VOICE_CANTO) is None and voice != VOICE_CANTO:
            # Sem base (canto falho/ausente): nada e gerado — ausencia
            # registrada, nunca fabricada.
            _try_record_voice(
                db,
                elaboration_id,
                voice,
                status=VOICE_ABSENT,
                content=None,
                error_detail="canto_unavailable",
                duration_ms=0,
                refs=refs,
                participant=participant,
                relation_id=relation_id,
                origin_class=origin_class,
                generated=False,
            )
            continue
        payload = {
            "voice": voice,
            "subject": subject,
            "experience": experience,
            "question": question,
            "canto": texts.get(VOICE_CANTO),
            "contracanto": texts.get(VOICE_CONTRACANTO),
            "source_refs": list(refs),
            "scope": {
                "agent_instance": instance,
                "relation_id": relation_id,
                "participant_user_id": participant,
            },
        }
        start = time.perf_counter()
        try:
            raw = generator(voice, payload)
            text = str(raw or "").strip()
            if len(text) > MAX_VOICE_CONTENT_CHARS:
                raise ValueError("voice_content_too_long")
        except Exception as exc:  # noqa: BLE001 — falha vira registro observavel
            duration_ms = int((time.perf_counter() - start) * 1000)
            logger.warning(
                "interiority_voices: geracao falhou elaboration_id=%s voice=%s tipo=%s",
                elaboration_id,
                voice,
                type(exc).__name__,
            )
            _try_record_voice(
                db,
                elaboration_id,
                voice,
                status=VOICE_FAILED,
                content=None,
                error_detail=f"{type(exc).__name__}: {exc}"[:200],
                duration_ms=duration_ms,
                refs=refs,
                participant=participant,
                relation_id=relation_id,
                origin_class=origin_class,
                generated=False,
            )
            continue
        duration_ms = int((time.perf_counter() - start) * 1000)
        if not text:
            # Ausencia legitima (para o coro: ausencia de sintese).
            _try_record_voice(
                db,
                elaboration_id,
                voice,
                status=VOICE_ABSENT,
                content=None,
                error_detail=(
                    "no_synthesis" if voice == VOICE_CORO else "empty_generation"
                ),
                duration_ms=duration_ms,
                refs=refs,
                participant=participant,
                relation_id=relation_id,
                origin_class=origin_class,
                generated=False,
            )
            continue
        persisted = _try_record_voice(
            db,
            elaboration_id,
            voice,
            status=VOICE_RECORDED,
            content=text,
            error_detail=None,
            duration_ms=duration_ms,
            refs=refs,
            participant=participant,
            relation_id=relation_id,
            origin_class=origin_class,
            generated=True,
        )
        if persisted:
            # A voz so alimenta a proxima apos a persistencia confirmada:
            # texto nao gravado nunca vira base de canto/contracanto/coro.
            if voice in texts:
                texts[voice] = text
        else:
            _try_record_voice(
                db,
                elaboration_id,
                voice,
                status=VOICE_FAILED,
                content=None,
                error_detail="voice_persistence_failed",
                duration_ms=duration_ms,
                refs=refs,
                participant=participant,
                relation_id=relation_id,
                origin_class=origin_class,
                generated=False,
            )

    voices = voices_for(db, elaboration_id)
    status, warnings = elaboration_status(voices)
    if reused and not reran and row.get("status") != ELABORATION_RUNNING:
        # Replay puro: nenhuma voz reexecutada, nada regravado.
        final = row
    else:
        # Inclui a recuperacao: elaboracao interrompida antes do fechamento
        # (vozes gravadas, status ``running``) e finalizada pelo que ja esta
        # gravado, sem gerar vozes novamente.
        final = finalize_elaboration(db, elaboration_id, status=status, warnings=warnings)
    coro = next((item for item in voices if item["voice"] == VOICE_CORO), {})
    return {
        "reused": reused,
        "retried": reused and reran,
        "elaboration_id": elaboration_id,
        "status": final.get("status"),
        "warnings": final.get("warnings"),
        "voices": [
            {
                "voice": item["voice"],
                "status": item["status"],
                "content": item.get("content"),
                "error_detail": item.get("error_detail"),
                "duration_ms": item.get("duration_ms"),
            }
            for item in voices
        ],
        "synthesis": {
            "status": coro.get("status", VOICE_ABSENT),
            "present": coro.get("status") == VOICE_RECORDED,
            "reason": coro.get("error_detail"),
        },
        "version": final.get("version"),
    }


def _record_voice(
    db: Any,
    elaboration_id: int,
    voice: str,
    *,
    status: str,
    content: Optional[str],
    error_detail: Optional[str],
    duration_ms: int,
    refs: Sequence[str],
    participant: str,
    relation_id: str,
    origin_class: str,
    generated: bool,
) -> None:
    provenance = cognitive_provenance(
        origin_class=origin_class,
        relation_id=relation_id,
        participant_user_id=participant,
        extra={"voice": voice, "generated": bool(generated)},
    )
    record_voice(
        db,
        elaboration_id,
        voice,
        status=status,
        content=content,
        error_detail=error_detail,
        duration_ms=duration_ms,
        source_refs=list(refs),
        provenance=provenance,
        origin_relation_id=relation_id,
    )


def _try_record_voice(*args: Any, **kwargs: Any) -> bool:
    """Grava a voz e devolve se a persistencia foi confirmada.

    Falha de banco nunca vira progresso nem interrompe a orquestracao: a
    ausencia de gravacao e observavel (``False``) e o chamador decide o
    registro honesto (``voice_persistence_failed``).
    """
    try:
        _record_voice(*args, **kwargs)
        return True
    except Exception:  # noqa: BLE001 — persistencia falhou sem fabricar nada
        logger.warning(
            "interiority_voices: persistencia falhou elaboration_id=%s voice=%s",
            kwargs.get("elaboration_id", args[1] if len(args) > 1 else None),
            kwargs.get("voice", args[2] if len(args) > 2 else None),
        )
        return False
