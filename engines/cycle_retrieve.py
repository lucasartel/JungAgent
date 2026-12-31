"""Read scoped phase results by cycle and compare cycles factually.

Read-only and fail-closed. Every event goes through the same gate as
``cycle.status``; only ``available``, ``empty``, ``failed`` and ``withheld``
states reach the caller. Dream-derived events are invisible and a newer hidden
event never lets an older one stand in for it.
"""
from __future__ import annotations

import hashlib
import json
import sys
from typing import Any, Dict, List, Optional

from core.db.db_lock import db_lock
from core.db.interiority_store import MAX_CONTEXT_CONTENT_CHARS
from engines.cycle_status import PHASES, classify_phase_event
from engines.transformation_outcome import (
    OUTCOMES, classify_content, overall_label,
)

DEFAULT_CYCLES = 3
MAX_CYCLES = 10
MAX_SCAN_ROWS = 500
PAGE_ROWS = 100
STATE_PHASES = ("identity", "will")
ELABORATION_PHASES = ("rumination_intro", "rumination_extro")
_REQUIRED = {"id", "cycle_id", "agent_instance", "phase", "status", "output_summary",
             "source_refs", "source_empty_reason", "source_owner_relation",
             "source_owner_participant", "source_refs_complete",
             "source_privacy_uncertain", "created_at"}


def _empty(status: str, *, truncated: bool = False) -> Dict[str, Any]:
    return {
        "read_only": True, "cycles": [], "truncated": truncated,
        "comparison": {"status": status, "pairs": []},
        "outcome": {"overall": {"label": "indeterminate", "reason": "insufficient_cycles"},
                    "per_phase": {}, "admitted": list(OUTCOMES)},
        "transformation_chain": _chain(None, None),
        "retrospective_interpretation": None,
    }


def validate_arguments(phase: Any, cycle_id: Any, limit: Any) -> int:
    """Return the effective cycle limit or refuse before any read."""
    if phase is not None and (not isinstance(phase, str) or phase not in PHASES):
        raise ValueError("invalid_arguments")
    if cycle_id is not None and (not isinstance(cycle_id, str) or not cycle_id.strip()
                                 or len(cycle_id) > 128):
        raise ValueError("invalid_arguments")
    if limit is None:
        return DEFAULT_CYCLES
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CYCLES:
        raise ValueError("invalid_arguments")
    return limit


def cycle_retrieve(db: Any, *, agent_instance: str, relation_id: str,
                   participant_user_id: str, phase: Optional[str] = None,
                   cycle_id: Optional[str] = None, limit: Optional[int] = None) -> Dict[str, Any]:
    cycles_limit = validate_arguments(phase, cycle_id, limit)
    with db_lock(db):
        columns = {row[1] for row in db.conn.execute(
            "PRAGMA table_info(consciousness_loop_phase_results)")}
    if not _REQUIRED.issubset(columns):
        return _empty("no_cycles")
    grouped, truncated = _scan(
        db, phase, agent_instance=agent_instance, relation_id=relation_id,
        participant_user_id=participant_user_id)
    ordered = [(name, phases) for name, phases in grouped.items()
               if any(item["state"] != "not_run" for item in phases.values())]
    if cycle_id is not None:
        names = [name for name, _ in ordered]
        ordered = ordered[names.index(cycle_id):] if cycle_id in names else []
    ordered = ordered[:cycles_limit]
    cycles = [{"cycle_id": name, "phases": {key: value for key, value in phases.items()
                                            if value["state"] != "not_run"}}
              for name, phases in ordered]
    return _assemble(cycles, truncated=truncated)


def page_query(phase: Optional[str]) -> str:
    """One page of a holder's results, newest first, by the owner index (no sort)."""
    return (
        "SELECT id, cycle_id, phase, status, output_summary, source_refs, "
        "source_empty_reason, source_refs_complete, source_privacy_uncertain, created_at "
        "FROM consciousness_loop_phase_results WHERE agent_instance=? "
        "AND source_owner_relation=? AND source_owner_participant=? AND id < ? "
        "AND phase != 'dream' AND cycle_id IS NOT NULL"
        # Historical world/work/hobby rows (A0) must not consume the scan budget.
        f" AND phase IN ({','.join('?' for _ in PHASES)})"
        + (" AND phase=?" if phase else "") + " ORDER BY id DESC LIMIT ?")


def _scan(db: Any, phase: Optional[str], *, agent_instance: str, relation_id: str,
          participant_user_id: str):
    """Newest owned events first; hidden ones are invisible to everything but supersession.

    The newest owned event of a phase inside a cycle decides, so an older result
    never stands in for a newer hidden one. A hidden (``not_run``) event creates
    no cycle, takes no place in the ordering, spends none of the scan budget and
    feeds no ``retained_phases``: the response (items, ``truncated``,
    ``retained_phases``, older cycles) is the same with or without hidden rows.

    The history is read in small keyset pages (``id < last``): the shared
    database lock is held for one page at a time and released between pages, so
    a long, mostly hidden history never blocks concurrent writers. Memory is one
    small ``(cycle, phase)`` key per decided event.
    """
    grouped: Dict[str, Dict[str, Any]] = {}
    decided: Dict[tuple, bool] = {}
    counted, last_id = 0, sys.maxsize
    sql = page_query(phase)
    params = (agent_instance, relation_id, participant_user_id)
    tail = tuple(PHASES) + ((phase,) if phase else ())
    while True:
        with db_lock(db):
            page = [dict(row) for row in db.conn.execute(
                sql, params + (last_id,) + tail + (PAGE_ROWS,)).fetchall()]
            for data in page:
                key = (str(data["cycle_id"]), data["phase"])
                if key in decided:
                    counted += 1 if decided[key] else 0
                else:
                    event = _read_event(
                        db, data, agent_instance=agent_instance, relation_id=relation_id,
                        participant_user_id=participant_user_id)
                    decided[key] = event["state"] != "not_run"
                    if not decided[key]:
                        continue
                    grouped.setdefault(key[0], {})[key[1]] = event
                    counted += 1
                if counted >= MAX_SCAN_ROWS:
                    return grouped, True
        if len(page) < PAGE_ROWS:
            return grouped, False
        last_id = page[-1]["id"]


def _read_event(db: Any, data: dict, *, agent_instance: str, relation_id: str,
                participant_user_id: str) -> Dict[str, Any]:
    try:
        refs = json.loads(data["source_refs"]) if data["source_refs"] is not None else None
    except (TypeError, ValueError):
        refs = None
    verdict = classify_phase_event(
        db, data, refs, agent_instance=agent_instance, relation_id=relation_id,
        participant_user_id=participant_user_id)
    if verdict["state"] != "available":
        return verdict
    summary = str(data.get("output_summary") or "")
    return {
        "state": "available", "result_id": data["id"], "status": data["status"],
        "content_digest": hashlib.sha256(summary.strip().encode("utf-8")).hexdigest()[:16],
        "summary": summary[:MAX_CONTEXT_CONTENT_CHARS],
        "content_truncated": len(summary) > MAX_CONTEXT_CONTENT_CHARS,
        "source_refs": verdict["source_refs"],
        "anchor": f"cycle_phase#{agent_instance}:{data['phase']}:{data['id']}",
        "anchor_valid": True, "created_at": data["created_at"],
    }


def _fingerprint(entry: Optional[Dict[str, Any]]) -> Optional[tuple]:
    """Identity of a verified result; None when the cycle has none to compare."""
    if entry is None or entry["state"] != "available":
        return None
    return (entry["content_digest"], tuple(sorted(entry["source_refs"])))


def _assemble(cycles: List[Dict[str, Any]], *, truncated: bool) -> Dict[str, Any]:
    if not cycles:
        return _empty("no_cycles", truncated=truncated)
    pairs = [_compare(newer, older) for newer, older in zip(cycles, cycles[1:])]
    per_phase = {}
    for name in PHASES:
        series = [_fingerprint(cycle["phases"].get(name)) for cycle in reversed(cycles)]
        if any(point is not None for point in series):
            per_phase[name] = classify_content(series)
    older = cycles[1] if len(cycles) > 1 else None
    return {
        "read_only": True, "cycles": cycles, "truncated": truncated,
        "comparison": {"status": "compared" if pairs else "single_cycle", "pairs": pairs},
        "outcome": {"overall": overall_label(list(per_phase.values())),
                    "per_phase": per_phase, "admitted": list(OUTCOMES)},
        "transformation_chain": _chain(cycles[0], older),
        "retrospective_interpretation": None,
    }


def _compare(newer: Dict[str, Any], older: Dict[str, Any]) -> Dict[str, Any]:
    """Factual difference only: states and verified sources, never causes."""
    phases = {}
    for name in PHASES:
        new_item, old_item = newer["phases"].get(name), older["phases"].get(name)
        if new_item is None and old_item is None:
            continue
        entry: Dict[str, Any] = {
            "newer": new_item["state"] if new_item else "not_visible",
            "older": old_item["state"] if old_item else "not_visible",
        }
        entry["state_changed"] = entry["newer"] != entry["older"]
        if (new_item and old_item and new_item["state"] == old_item["state"] == "available"):
            now, before = set(new_item["source_refs"]), set(old_item["source_refs"])
            entry.update({
                "source_refs_added": sorted(now - before),
                "source_refs_removed": sorted(before - now),
                "source_refs_shared": len(now & before),
                "summary_changed": new_item["content_digest"] != old_item["content_digest"],
            })
        phases[name] = entry
    return {"newer_cycle_id": newer["cycle_id"], "older_cycle_id": older["cycle_id"],
            "phases": phases}


def _anchors(cycle: Optional[Dict[str, Any]], names: tuple) -> List[str]:
    if cycle is None:
        return []
    return [cycle["phases"][name]["anchor"] for name in names
            if cycle["phases"].get(name, {}).get("state") == "available"]


def _chain(newer: Optional[Dict[str, Any]], older: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Present and absent links of the transformation sequence, never inferred."""
    def link(anchors: List[str], absent: str) -> Dict[str, Any]:
        return {"present": True, "evidence": anchors} if anchors else {
            "present": False, "reason": absent}

    sources: List[str] = []
    if newer is not None:
        for item in newer["phases"].values():
            if item["state"] == "available":
                sources.extend(ref for ref in item["source_refs"] if ref not in sources)
    no_old = "no_earlier_cycle" if newer is not None else "no_visible_cycle"
    no_new = "no_visible_cycle" if newer is None else "no_verified_result"
    links = {
        "previous_state": link(_anchors(older, STATE_PHASES), no_old if older is None else "no_verified_result"),
        "experience_and_sources": link(sources, no_new),
        "verifiable_elaboration": link(_anchors(newer, ELABORATION_PHASES), no_new),
        "posterior_state": link(_anchors(newer, STATE_PHASES), no_new),
        "manifestation_in_new_encounter": {
            "present": False, "reason": "not_observable_in_cycle_results"},
    }
    uncertainty = [f"missing_link:{name}" for name, item in links.items() if not item["present"]]
    uncertainty += ["causal_link_not_established", "retrospective_interpretation_not_generated"]
    chain = {**links, "remaining_uncertainty": uncertainty,
             "complete": all(item["present"] for item in links.values())}
    # Why a visible-but-held phase is missing from the chain: only structured
    # codes of events already owned by the caller (see ``cycle_status``).
    retained = {name: item["reason_code"] for name, item in
                (newer["phases"].items() if newer is not None else ())
                if item["state"] == "withheld" and item.get("reason_code")}
    if retained:
        chain["retained_phases"] = retained
    return chain
