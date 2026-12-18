"""Build a host-facing conversation package from existing JungianEngine blocks."""
from __future__ import annotations

import time
import json
from typing import Any, Dict, List, Optional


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
    thesis_result = engine._generate_thesis(user_input, history)
    thesis = str(thesis_result.get("text") or "")
    timings["thesis_ms"] = int((time.monotonic() - step) * 1000)

    step = time.monotonic()
    dossier_result = engine.build_active_memory_dossier(
        participant, user_input, thesis, chat_history or [],
        relation_id=relation, scoped_only=True,
    )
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
        warnings.append("antithesis_failed")
    timings["antithesis_ms"] = int((time.monotonic() - step) * 1000)

    identity = engine._build_agent_identity_text(
        participant, user_input, development_policy={"state": {}, "prompt_block": ""},
        relation_id=relation, agent_instance=instance,
        mark_dream_delivered=False,
    )
    dream = None
    if str(participant) == str(engine._get_admin_user_id()):
        dream = db.get_latest_dream_insight(
            participant, relation_id=relation, agent_instance=instance
        )
    timings["total_ms"] = int((time.monotonic() - started) * 1000)
    sizes = {
        "identity_block_chars": len(identity),
        "memory_dossier_chars": len(dossier),
        "thesis_chars": len(thesis),
        "antithesis_chars": len(json.dumps(antithesis, ensure_ascii=False)),
        "chat_history_chars": len(history),
    }
    return {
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
    }
