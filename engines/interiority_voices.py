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
  restantes reexecutam e atualizam a propria linha enquanto nao concluida
  (``UNIQUE(elaboration_id, voice)``).
* **Concorrencia converge**: processamento concorrente nunca conflita — o
  primeiro gravador vence por voz, a voz ``recorded`` nunca e sobrescrita e
  toda cadeia parte do texto persistido de fato (inclusive o gravado por
  outra conexao), nunca do texto gerado e nao gravado. O fechamento reflete
  as vozes persistidas no momento da gravacao (CAS + impressao digital das
  vozes): um resultado calculado ``partial`` nunca sobrescreve o
  ``completed`` ja gravado. A resposta descreve um unico estado: status,
  warnings, vozes e versao vem do mesmo estado verificado (`state_snapshot`)
  — nunca o status de um fechamento com vozes mais recentes, nem o replay,
  nem o status derivado das vozes com a versao de um registro divergente (a
  janela em que outra conexao gravou a ultima voz e ainda nao fechou, ou foi
  interrompida antes do fechamento).
* **Persistencia antes da cadeia**: uma voz so alimenta a proxima apos a
  propria persistencia confirmada; geracao sem gravacao nunca vira base do
  coro (a voz fica ``failed`` com ``voice_persistence_failed``).
* **Replay finaliza o que ja esta gravado**: elaboracao interrompida com as
  tres vozes registradas e fechada no replay a partir do gravado, sem
  regerar vozes — e a convergencia nunca e pulada, nem no replay puro
  (registro ja coerente nada regrava e preserva a versao).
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
from core.db.derived_correction_records import record_captured_voice
from core.db.interiority_elaborations import (
    ensure_finalized,
    state_snapshot,
    voices_for,
)
from core.db.interiority_store import (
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

# Costura de gravacao do fluxo: a voz nova nasce capturada — voz e bloqueio
# no MESMO commit (`record_captured_voice`, M2 item 3). O nome `record_voice`
# da costura e preservado de proposito: a falha de persistencia e simulada
# trocando exatamente este alvo (`tests/test_m1_interiority_refs_and_voices`).
record_voice = record_captured_voice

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
    vozes, warnings, cada voz e o estado da sintese — nada alem do gravado,
    tudo do mesmo estado verificado (um unico estado persistido, que o
    registro descreve tambem).

    A cadeia sempre parte do texto persistido: quando outra conexao ja
    gravou a voz (``recorded``), o texto gravado vira base da voz seguinte e
    a geracao local descartada nunca alimenta nada.
    """
    elaboration_id = int(row["id"])
    recorded = {item["voice"]: item for item in voices_for(db, elaboration_id)}
    texts: Dict[str, Optional[str]] = {VOICE_CANTO: None, VOICE_CONTRACANTO: None}
    reran = False

    def _adopt(voice: str, stored: Optional[Dict[str, Any]]) -> None:
        # Base honesta da cadeia: so o que esta persistido alimenta a proxima
        # voz — inclusive o texto gravado pela conexao concorrente vencedora.
        if (
            stored is not None
            and stored.get("status") == VOICE_RECORDED
            and voice in texts
        ):
            texts[voice] = stored.get("content")

    for voice in VOICE_ORDER:
        current = recorded.get(voice)
        if current is not None and current.get("status") == VOICE_RECORDED:
            _adopt(voice, current)
            continue
        if reused:
            reran = True
        if texts.get(VOICE_CANTO) is None and voice != VOICE_CANTO:
            # Sem base (canto falho/ausente): nada e gerado — ausencia
            # registrada, nunca fabricada.
            _adopt(
                voice,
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
                ),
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
            _adopt(
                voice,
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
                ),
            )
            continue
        duration_ms = int((time.perf_counter() - start) * 1000)
        if not text:
            # Ausencia legitima (para o coro: ausencia de sintese).
            _adopt(
                voice,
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
                ),
            )
            continue
        stored = _try_record_voice(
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
        if stored is None:
            # Persistencia nao confirmada: a geracao nunca alimenta a proxima
            # voz e a falha de gravacao fica observavel na propria linha.
            _adopt(
                voice,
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
                ),
            )
        else:
            # A voz so alimenta a proxima apos a persistencia confirmada —
            # pelo texto que ficou gravado, seja o proprio ou o da conexao
            # concorrente que venceu a gravacao desta voz.
            _adopt(voice, stored)

    # O registro converge para as vozes persistidas em toda janela — tambem
    # quando outra conexao gravou a ultima voz e ainda nao fechou (ou foi
    # interrompida antes do fechamento) e tambem no replay puro, que antes
    # pulava esta convergencia e devolvia o status derivado das vozes junto
    # com a versao de um registro divergente. Inclui a recuperacao:
    # elaboracao interrompida antes do fechamento (vozes gravadas, status
    # ``running``) e finalizada pelo que ja esta gravado, sem gerar vozes
    # novamente. `ensure_finalized` nada grava quando o registro ja descreve
    # as vozes: replay coerente preserva a versao.
    ensure_finalized(db, elaboration_id)
    # Status, warnings, vozes e versao do MESMO estado verificado: a resposta
    # descreve um unico estado persistido, cujo registro ja o descreve tambem.
    # Outra conexao pode gravar a ultima voz entre a convergencia acima e
    # esta leitura — `state_snapshot` reconverge e devolve o estado verificado
    # — e nada aqui junta o status de um fechamento com vozes mais recentes,
    # nem o replay devolve o registro lido no inicio do fluxo.
    snapshot = state_snapshot(db, elaboration_id)
    voices = snapshot["voices"]
    coro = next((item for item in voices if item["voice"] == VOICE_CORO), {})
    return {
        "reused": reused,
        "retried": reused and reran,
        "elaboration_id": elaboration_id,
        "status": snapshot["status"],
        "warnings": snapshot["warnings"],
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
        "version": snapshot["version"],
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
) -> Dict[str, Any]:
    """Grava a voz pelo caminho capturado: voz nova e bloqueio sao UM commit.

    A voz nasce ja na trilha do pedido que cobre a elaboracao (a costura
    `record_voice` deste modulo e o `record_captured_voice` do
    `core/db/derived_correction_records`) e fica bloqueada ate a decisao dela
    — inclusive durante a geracao e mesmo com a revisao tendo marcado a
    elaboracao (ou a fonte) como `retained`.
    """
    provenance = cognitive_provenance(
        origin_class=origin_class,
        relation_id=relation_id,
        participant_user_id=participant,
        extra={"voice": voice, "generated": bool(generated)},
    )
    return record_voice(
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


def _try_record_voice(*args: Any, **kwargs: Any) -> Optional[Dict[str, Any]]:
    """Grava a voz e devolve a linha vigente (ou ``None`` se nada persistiu).

    Falha de banco nunca vira progresso nem interrompe a orquestracao: a
    ausencia de gravacao e observavel (``None``) e o chamador decide o
    registro honesto (``voice_persistence_failed``). A linha devolvida e o
    que esta persistido de fato — quando a gravacao foi bloqueada por uma voz
    ja concluida, devolve a linha gravada, que vira base da cadeia.
    """
    try:
        return _record_voice(*args, **kwargs)
    except Exception:  # noqa: BLE001 — persistencia falhou sem fabricar nada
        logger.warning(
            "interiority_voices: persistencia falhou elaboration_id=%s voice=%s",
            kwargs.get("elaboration_id", args[1] if len(args) > 1 else None),
            kwargs.get("voice", args[2] if len(args) > 2 else None),
        )
        return None
