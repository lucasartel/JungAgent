"""Read phase summaries only when their instance-owned evidence is current."""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Dict, List

from core.db.derived_corrections import blocked_records_for_instance
from core.db.dream_gate import dream_reading_enabled
from core.db.cognitive_provenance import normalize_source_refs
from core.db.phase_source_lineage import trace_phase_sources
from core.db.knowledge_question_anchors import verify_anchor_support

logger = logging.getLogger(__name__)

# I2: phase results built on a verified dream of the Relation never take a slot of
# the shared main window (`items`); they travel in their own, small, labelled list.
MAX_DREAM_PHASES = 2
# Bound SQL and lineage-trace work when scanning past `limit` for dream phases
# (same ceiling as ``engines/cycle_retrieve.py``). Applied only while dream
# reading is enabled: with the switch off the query stays unbounded so older
# valid common results remain reachable past rejected, unfocused, or withheld
# rows.
MAX_SCAN_ROWS = 500


def phase_context_items(db: Any, *, instance: str, relation: str,
                        participant: str, focus: str, limit: int) -> Dict[str, Any]:
    """Return non-dream phase summaries with verified sources, fail closed.

    Contract:
    - With ``dream_reading_enabled`` off, scanning matches the pre-I2 unbounded
      query and stops as soon as ``limit`` valid common items are collected.
    - With ``dream_reading_enabled`` on, both the SQL query and the loop are
      capped at ``MAX_SCAN_ROWS`` while filling up to ``limit`` common items in
      ``items`` and up to ``MAX_DREAM_PHASES`` dream-lineage items in
      ``dream_items``.
    """
    withheld = blocked_records_for_instance(db, agent_instance=instance)
    dreams_on = dream_reading_enabled(db, instance)
    items: List[Dict[str, Any]] = []
    dream_items: List[Dict[str, Any]] = []
    stats = {"source_unavailable": 0, "correction_withheld": 0,
             "omitted_by_focus_or_window": 0}
    sql = (
        "SELECT id, phase, status, output_summary, source_refs, created_at "
        "FROM consciousness_loop_phase_results WHERE agent_instance=? "
        "AND source_owner_relation=? AND source_owner_participant=? "
        "AND source_refs_complete=1 "
        "AND (source_privacy_uncertain IS NULL OR source_privacy_uncertain=0) "
        "AND phase != 'dream' ORDER BY id DESC"
    )
    params: tuple[Any, ...] = (instance, relation, participant)
    if dreams_on:
        sql += " LIMIT ?"
        params += (MAX_SCAN_ROWS,)
    try:
        rows = db.conn.execute(sql, params)
    except sqlite3.OperationalError as exc:
        logger.warning("cycle phase context unavailable: %s", exc)
        return {"items": items, "dream_items": dream_items, "status": stats}
    scanned = 0
    for row in rows:
        if dreams_on and scanned >= MAX_SCAN_ROWS:
            break
        scanned += 1
        data = dict(row)
        try:
            refs = json.loads(data.get("source_refs") or "null")
        except (TypeError, ValueError):
            refs = None
        if not isinstance(refs, list) or not refs:
            continue
        # Normalization discards malformed entries; never authorize a result
        # on the strength of a silently reduced or empty set of sources.
        trace = trace_phase_sources(
            db, refs, agent_instance=instance, relation_id=relation,
            participant_user_id=participant)
        if not trace.proven:
            continue
        if trace.dream_lineage and len(dream_items) >= MAX_DREAM_PHASES:
            continue
        if not trace.dream_lineage and len(items) >= limit:
            continue
        if set(normalize_source_refs(refs)) != set(refs):
            continue
        support = verify_anchor_support(db, refs, agent_instance=instance,
                                        relation_id=relation,
                                        participant_user_id=participant)
        if not support.get("supported"):
            continue
        # Do not reveal even the existence of a result until all of its
        # sources establish that the caller can access it.
        if ("cycle_phase", int(data["id"])) in withheld:
            stats["correction_withheld"] += 1
            continue
        summary = str(data.get("output_summary") or "")
        if focus and focus.casefold() not in summary.casefold():
            stats["omitted_by_focus_or_window"] += 1
            continue
        anchor = f"cycle_phase#{instance}:{data['phase']}:{data['id']}"
        flags = ({"contains_dream_lineage": True, "epistemic_status": "symbolic_dream"}
                 if trace.dream_lineage else {})
        entry = {**flags, "item_kind": "cycle_phase", "item_id": data["id"],
                 "phase": data["phase"], "content": summary,
                 "source_refs": refs, "anchor": anchor,
                 "anchor_support": support, "anchor_valid": True,
                 "created_at": data["created_at"],
                 "justification": "resultado de fase com fontes verificadas"}
        if trace.dream_lineage:
            if len(dream_items) < MAX_DREAM_PHASES:
                dream_items.append(entry)
        elif len(items) < limit:
            items.append(entry)
        if len(items) >= limit and (not dreams_on or len(dream_items) >= MAX_DREAM_PHASES):
            break
    return {"items": items, "dream_items": dream_items, "status": stats}
