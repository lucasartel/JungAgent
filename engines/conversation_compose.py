"""Build a host-facing conversation package from existing JungianEngine blocks."""
from __future__ import annotations

import time
import json
from typing import Any, Dict, List, Optional

from engines.dream_delivery import pending_dream


class ComposeStageError(RuntimeError):
    """Failure tagged with a safe, fixed composition stage name."""

    def __init__(self, stage: str, cause: Exception):
        super().__init__(stage)
        self.stage = stage
        self.original_error = cause


def _at_stage(stage, operation):
    try:
        return operation()
    except Exception as exc:
        raise ComposeStageError(stage, exc) from exc


def compose(
    engine: Any,
    db: Any,
    *,
    instance: str,
    relation: str,
    participant: str,
    user_input: str,
    chat_history: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return prompt blocks only; the host writes the final response (the chorus)."""
    started = time.monotonic()
    warnings: List[str] = []
    timings = {"thesis_ms": 0, "retrieval_ms": 0, "antithesis_ms": 0, "total_ms": 0}
    history = engine._conversation_continuity_text(chat_history or [], user_input)
    speech_act = engine._infer_active_speech_act(user_input)

    step = time.monotonic()
    thesis_result = _at_stage("thesis", lambda: engine._generate_thesis(user_input, history))
    thesis = str(thesis_result.get("text") or "")
    timings["thesis_ms"] = int((time.monotonic() - step) * 1000)

    step = time.monotonic()
    dossier_result = _at_stage("dossier", lambda: engine.build_active_memory_dossier(
        participant, user_input, thesis, chat_history or [],
        relation_id=relation, scoped_only=True,
    ))
    dossier = str((dossier_result or {}).get("text") or "")
    timings["retrieval_ms"] = int((time.monotonic() - step) * 1000)

    antithesis: Dict[str, Any] = {}
    step = time.monotonic()
    try:
        result = engine._generate_antithesis(
            user_input, thesis, dossier, conversation_context=history
        )
        antithesis = result.get("parsed") or {}
        if not isinstance(antithesis, dict):
            antithesis = {}
        if not antithesis:
            warnings.append("antithesis_weak")
    except Exception as exc:
        # Do not include exception text: providers may echo prompt content.
        if isinstance(exc, ComposeStageError):
            raise
        # Antithesis intentionally degrades to a warning, but records a safe stage.
        warnings.append("antithesis_failed")
    timings["antithesis_ms"] = int((time.monotonic() - step) * 1000)

    # I2: the legacy admin dream delivery is part of the opt-in. One validated
    # snapshot (same proof as ``dream.query``) feeds the identity text AND the id;
    # with the switch off, or nothing provable, no dream is looked up or shown.
    dream = None
    if str(participant) == str(engine._get_admin_user_id()):
        dream = _at_stage("dream", lambda: pending_dream(
            db, instance=instance, relation=relation, participant=str(participant)))
    identity = _at_stage("identity", lambda: engine._build_agent_identity_text(
        participant, user_input, development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance=instance,
        mark_dream_delivered=False, allow_dreams=dream is not None,
        **(dict(pending_dream_override=dream) if dream is not None else {}),
    ))
    # The id is delivered only when the validated dream really reached the text.
    if dream is not None and dream["dream_ref"] not in identity:
        dream = None
    timings["total_ms"] = int((time.monotonic() - started) * 1000)
    sizes = _at_stage("serialize", lambda: len(json.dumps(antithesis, ensure_ascii=False)))
    sizes = {
        "identity_block_chars": len(identity),
        "memory_dossier_chars": len(dossier),
        "thesis_chars": len(thesis),
        "antithesis_chars": sizes,
        "chat_history_chars": len(history),
    }
    package = {
        "contract_version": "1.0",
        "identity_block": identity,
        "chat_history_text": history,
        "memory_dossier": dossier,
        "thesis": thesis,
        "antithesis": antithesis,
        "speech_act": speech_act,
        "warnings": warnings,
        "timings_ms": timings,
        "sizes": sizes,
        "dream_delivered": False,
        "dream_id": int(dream["id"]) if dream else None,
        # Internal proof, stripped before the client sees the package: the
        # identity builder ran with the dream guard (see retention module).
        "_dream_guard": 1,
    }
    if dream and dream.get("_dream_digest"):
        package["_dream_digest"] = dream["_dream_digest"]
    return package
