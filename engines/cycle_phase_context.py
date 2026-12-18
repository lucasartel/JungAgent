"""Read phase summaries only when their instance-owned evidence is current."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List

from core.db.derived_corrections import blocked_records
from core.db.knowledge_question_anchors import verify_anchor_support


def phase_context_items(db: Any, *, instance: str, relation: str,
                        participant: str, focus: str, limit: int) -> Dict[str, Any]:
    """Return non-dream phase summaries with verified sources, fail closed."""
    withheld = blocked_records(db, agent_instance=instance, origin_relation_id=relation)
    items: List[Dict[str, Any]] = []
    stats = {"source_unavailable": 0, "correction_withheld": 0,
             "omitted_by_focus_or_window": 0}
    try:
        rows = db.conn.execute(
            "SELECT id, phase, status, output_summary, source_refs, created_at "
            "FROM consciousness_loop_phase_results WHERE agent_instance=? "
            "AND phase != 'dream' ORDER BY id DESC LIMIT ?", (instance, max(1, limit * 4)),
        ).fetchall()
    except sqlite3.OperationalError:
        return {"items": items, "status": stats}
    for row in rows:
        data = dict(row)
        if ("cycle_phase", int(data["id"])) in withheld:
            stats["correction_withheld"] += 1
            continue
        try:
            refs = json.loads(data.get("source_refs") or "null")
        except (TypeError, ValueError):
            refs = None
        if not isinstance(refs, list) or not refs:
            stats["source_unavailable"] += 1
            continue
        support = verify_anchor_support(db, refs, agent_instance=instance,
                                        relation_id=relation,
                                        participant_user_id=participant)
        if not support.get("supported"):
            stats["source_unavailable"] += 1
            continue
        summary = str(data.get("output_summary") or "")
        if focus and focus.casefold() not in summary.casefold():
            stats["omitted_by_focus_or_window"] += 1
            continue
        anchor = f"cycle_phase#{instance}:{data['phase']}:{data['id']}"
        items.append({"item_kind": "cycle_phase", "item_id": data["id"],
                      "phase": data["phase"], "content": summary,
                      "source_refs": refs, "anchor": anchor,
                      "anchor_support": support, "anchor_valid": True,
                      "created_at": data["created_at"],
                      "justification": "resultado de fase com fontes verificadas"})
        if len(items) >= limit:
            break
    return {"items": items, "status": stats}
