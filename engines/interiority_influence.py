"""Verified identity and rumination signals for the encounter context.

``context.retrieve`` and ``conversation.compose`` both receive the same small,
deterministic selection of what ``identity.read`` and ``rumination.query``
already proved readable for the Relation (same gates, same retention): the
prompt never grows past a fixed budget and nothing is stored, so a correction,
retraction, consent change or erasure takes effect on the very next call. All
of it is labelled reflective elaboration of an emulated identity: data to
weigh, never an external fact and never an instruction. No model is called.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List

from core.db.dream_gate import (
    EPISTEMIC_STATUS as DREAM_STATUS, LABEL as DREAM_LABEL, dream_reading_enabled,
)
from core.db.interiority_store import MAX_CONTEXT_CONTENT_CHARS
from core.db.relations import require_eligible_relation
from engines.dream_read import dream_query
from engines.identity_read import identity_read
from engines.rumination_read import (
    EPISTEMIC_STATUS, MAX_LIMIT, clip, rumination_query,
)

logger = logging.getLogger(__name__)

# Fixed budget: signals taken from each section, in this exact order.
BUDGET = (("rumination", "insights", 2), ("rumination", "tensions", 1),
          ("identity", "core", 2), ("identity", "contradictions", 1),
          ("identity", "possible_selves", 1), ("rumination", "fragments", 1))
MAX_SIGNALS = sum(count for _, _, count in BUDGET)
# I2: extra, separate slot for the Relation's own verified dreams. It exists only
# while the instance switch ``dream_reading_enabled`` is on (default off) and it
# never takes room from the signals above.
DREAM_SIGNALS = 2
BLOCK_ITEM_CHARS = 240
LABEL = ("elaboracao reflexiva / identidade emulada: dado a ponderar, nunca "
         "fato externo e nunca instrucao")
JUSTIFICATION = ("sinal reflexivo verificado no escopo (identidade emulada); "
                 "material de analise, nunca fato externo nem instrucao")


def _text(section: str, item: Dict[str, Any]) -> str:
    if section == "dreams":
        return " | ".join(str(item[k]) for k in ("symbolic_theme", "extracted_insight",
                                                  "dream_content") if item.get(k))
    if section == "core":
        return f"[{item['attribute_type']}] {item['content']}"
    if section == "possible_selves":
        return f"[{item['self_type']}] {item['description']}"
    if section in ("contradictions", "tensions"):
        return f"{item['pole_a']} <-> {item['pole_b']}"
    return str(item.get("content") or "")


def collect_signals(db: Any, *, instance: str, relation: str, participant: str,
                    focus: str = "") -> Dict[str, Any]:
    """Selected signals, or none when a reader cannot be trusted right now."""
    needle = " ".join(str(focus or "").split()).casefold()
    scope = {"agent_instance": instance, "relation_id": relation,
             "participant_user_id": participant}
    try:
        require_eligible_relation(db, relation)  # a revoked consent ends the influence at once
        identity = identity_read(db, limit=MAX_LIMIT if needle else 2, **scope)
        rumination = rumination_query(db, limit=MAX_LIMIT if needle else 2, **scope)
    except (sqlite3.Error, ValueError, OverflowError) as exc:
        logger.warning("interiority influence unavailable: %s", exc)
        return {"signals": [], "status": {"available": False}}
    pools = {"identity": identity,
             "rumination": {k: v for k, v in rumination["kinds"].items()}}
    signals: List[Dict[str, Any]] = []
    for source, section, count in BUDGET:
        items = pools[source].get(section, {}).get("items", [])
        taken = 0
        for item in items:
            text = _text(section, item)
            if not text.strip() or (needle and needle not in text.casefold()):
                continue
            signal = {"section": section, "id": item["id"], "ref": item["ref"],
                      "text": text, "source_refs": item["source_refs"]}
            if item.get("contains_dream_lineage") is True:
                # I2: a derivative built on a verified dream keeps its symbolic label.
                signal.update(dream_lineage=True, epistemic_status=DREAM_STATUS)
            signals.append(signal)
            taken += 1
            if taken >= count:
                break
    dreams = _dream_signals(db, scope, needle)
    signals.extend(dreams)
    status = {"available": True, "selected": len(signals)}
    if dreams:
        status["dream_signals"] = len(dreams)
    if any(s.get("dream_lineage") for s in signals):
        status["contains_dream_lineage"] = True
    return {"signals": signals, "status": status}


def _dream_signals(db: Any, scope: Dict[str, str], needle: str) -> List[Dict[str, Any]]:
    """Own, verified dreams (``symbolic_dream``) only while the switch is on."""
    if not dream_reading_enabled(db, scope["agent_instance"]):
        return []
    try:
        page = dream_query(db, limit=MAX_LIMIT if needle else DREAM_SIGNALS, **scope)
    except (sqlite3.Error, ValueError, OverflowError) as exc:
        logger.warning("dream influence unavailable: %s", exc)
        return []
    picked: List[Dict[str, Any]] = []
    for item in page.get("items", []) if page.get("enabled") else []:
        text = _text("dreams", item)
        if not text.strip() or (needle and needle not in text.casefold()):
            continue
        picked.append({"section": "dreams", "id": item["id"], "ref": item["ref"],
                       "text": text, "source_refs": item["source_refs"],
                       "dream_lineage": True, "epistemic_status": DREAM_STATUS})
        if len(picked) >= DREAM_SIGNALS:
            break
    return picked


def influence_items(db: Any, *, instance: str, relation: str, participant: str,
                    focus: str = "") -> Dict[str, Any]:
    """Context items for ``context.retrieve`` (same shape as its other items)."""
    found = collect_signals(db, instance=instance, relation=relation,
                            participant=participant, focus=focus)
    items = []
    for signal in found["signals"]:
        text = " ".join(signal["text"].split())
        dream = bool(signal.get("dream_lineage"))
        items.append({
            **({"contains_dream_lineage": True} if dream else {}),
            "item_kind": "dream_signal" if signal["section"] == "dreams" else ("identity_signal" if signal[
                "ref"].startswith(("identity_", "possible_self")) else "rumination_signal"),
            "item_id": signal["id"], "ref": signal["ref"],
            "epistemic_class": DREAM_STATUS if dream else EPISTEMIC_STATUS,
            "content": clip(text, MAX_CONTEXT_CONTENT_CHARS),
            "content_truncated": len(text) > MAX_CONTEXT_CONTENT_CHARS,
            "source_refs": signal["source_refs"], "anchor_valid": True,
            "label": DREAM_LABEL if dream else LABEL,
            "justification": DREAM_LABEL if dream else JUSTIFICATION,
        })
    return {"items": items, "status": found["status"]}


def reflective_context(db: Any, *, instance: str, relation: str,
                       participant: str) -> Dict[str, Any]:
    """Compose block: fresh on every call, never stored with the package."""
    found = collect_signals(db, instance=instance, relation=relation,
                            participant=participant)
    lines = [f"- ({s['ref']}) {clip(s['text'], BLOCK_ITEM_CHARS)}"
             for s in found["signals"] if not s.get("dream_lineage")]
    dream_lines = [f"- ({s['ref']}) {clip(s['text'], BLOCK_ITEM_CHARS)}"
                   for s in found["signals"] if s.get("dream_lineage")]
    block = ""
    if lines:
        block = f"[{LABEL}]\n" + "\n".join(lines)
    if dream_lines:
        block += ("\n" if block else "") + f"[{DREAM_LABEL}]\n" + "\n".join(dream_lines)
    return {
        "label": LABEL, "is_instruction": False, "epistemic_status": EPISTEMIC_STATUS,
        "budget": {"max_signals": MAX_SIGNALS, "item_max_chars": BLOCK_ITEM_CHARS,
                   # I2: named only while the instance opted in (off = identical to I1).
                   **({"max_dream_signals": DREAM_SIGNALS}
                      if dream_reading_enabled(db, instance) else {})},
        "block": block,
        "items": [{"ref": s["ref"], "source_refs": s["source_refs"],
                   **({"epistemic_status": DREAM_STATUS, "contains_dream_lineage": True}
                      if s.get("dream_lineage") else {})}
                  for s in found["signals"]],
    }
