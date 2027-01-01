"""Read the scoped evolution of the three wills without writing or acting.

Only rows stamped with the caller's instance, Relation and participant are
considered; legacy or global rows are not ownership proof and stay invisible.
Numbers and enumerated labels are exposed; generated prose and the stored
source summary never are. A state is disclosed only when the producer recorded
complete lineage (no untracked input), every source verifies for the caller and
descends from conversations alone, and no correction is pending. Anything else,
including legacy rows and any dream influence (unless the instance opted in to
I2 and the dream is a proven dream of this Relation), is withheld without a reason. Reading never depends
on proactivity and never authorizes an action, delivery or dream.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List, Optional

from core.db.cognitive_provenance import normalize_source_refs
from core.db.db_lock import db_lock
from core.db.knowledge_question_anchors import verify_anchor_support
from core.db.phase_source_lineage import trace_phase_sources
from engines.will_lineage import LINEAGE_VERSION, MAX_LINEAGE_REFS
from engines.transformation_outcome import (
    OUTCOMES, WILLS, classify_wills, valid_will_scores, will_deltas,
)

logger = logging.getLogger(__name__)

DEFAULT_CYCLES = 5
MAX_CYCLES = 10
MAX_SCAN_ROWS = 200
_STANCES = frozenset({"curious", "distant", "concerned", "companionable"})
# Closed vocabularies: free text stored beside a state is never echoed back.
_EPISTEMIC = frozenset({"validated_deliberation", "preliminary_deliberation",
                        "heuristic_contingency"})
_STATUSES = frozenset({"generated", "fallback", "preliminary_generated",
                       "preliminary_fallback"})
_REQUIRED = {"id", "user_id", "cycle_id", "status", "saber_score", "relacionar_score",
             "expressar_score", "dominant_will", "secondary_will", "constrained_will",
             "source_summary_json", "created_at", "agent_instance", "relation_id",
             "scope_kind"}


def validate_limit(limit: Any) -> int:
    if limit is None:
        return DEFAULT_CYCLES
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_CYCLES:
        raise ValueError("invalid_arguments")
    return limit


def _proactivity(db: Any, agent_instance: str) -> Optional[bool]:
    """Reported for context only; it never gates the read nor any action."""
    from core.db.cognitive_ownership import flag_enabled
    getter = getattr(db, "get_agent_instance", None)
    row = getter(agent_instance) if callable(getter) else None
    if not row or "proactivity_enabled" not in row:
        return None
    return flag_enabled(row.get("proactivity_enabled"), absent=False)


def will_state(db: Any, *, agent_instance: str, relation_id: str,
               participant_user_id: str, limit: Optional[int] = None) -> Dict[str, Any]:
    cycles_limit = validate_limit(limit)
    base: Dict[str, Any] = {
        "read_only": True, "authorizes_action": False, "text_withheld": True,
        "proactivity_enabled": _proactivity(db, agent_instance),
        "retrospective_interpretation": None, "admitted_outcomes": list(OUTCOMES),
    }
    with db_lock(db):
        columns = {row[1] for row in db.conn.execute("PRAGMA table_info(agent_will_states)")}
        if not _REQUIRED.issubset(columns):
            return {**base, **_assemble([], truncated=False)}
        rows = db.conn.execute(
            "SELECT * FROM agent_will_states WHERE agent_instance=? AND relation_id=? "
            "AND scope_kind='relation' AND user_id=? ORDER BY id DESC LIMIT ?",
            (agent_instance, relation_id, participant_user_id, MAX_SCAN_ROWS),
        ).fetchall()
        seen: set = set()
        entries: List[Dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            cycle = str(data["cycle_id"])
            if cycle in seen:
                continue  # the newest owned row of a cycle decides
            seen.add(cycle)
            entries.append(_read_row(db, data, agent_instance=agent_instance,
                                     relation_id=relation_id,
                                     participant_user_id=participant_user_id))
            if len(entries) >= cycles_limit:
                break
    return {**base, **_assemble(entries, truncated=len(rows) >= MAX_SCAN_ROWS)}


def _lineage_refs(summary: Any) -> Optional[List[str]]:
    """Explicit, complete lineage recorded by the producer; else None."""
    lineage = summary.get("source_lineage") if isinstance(summary, dict) else None
    if not isinstance(lineage, dict) or lineage.get("version") != LINEAGE_VERSION:
        return None
    complete = lineage.get("source_refs_complete")
    if type(complete) is not int or complete != 1 or lineage.get("untracked_inputs") != []:
        return None
    refs = lineage.get("source_refs")
    if (not isinstance(refs, list) or not refs or len(refs) > MAX_LINEAGE_REFS
            or any(not isinstance(ref, str) for ref in refs)
            or set(normalize_source_refs(refs)) != set(refs)):
        return None
    return refs


def _correction_blocked(db: Any, agent_instance: str, data: dict, refs: List[str]) -> bool:
    """A pending or retracted correction on the state or a source withholds it."""
    pairs = [("will_state", int(data["id"]))]
    for ref in refs:
        kind, _, raw_id = ref.partition("#")
        pairs.append((kind, int(raw_id)))
    marks = " OR ".join("(record_kind=? AND record_id=?)" for _ in pairs)
    params: list = [agent_instance]
    for kind, record_id in pairs:
        params.extend((kind, record_id))
    return db.conn.execute(
        "SELECT 1 FROM derived_correction_impacts WHERE agent_instance=? "
        f"AND state IN ('pending','retracted') AND ({marks}) LIMIT 1", tuple(params),
    ).fetchone() is not None


def _read_row(db: Any, data: dict, *, agent_instance: str, relation_id: str,
              participant_user_id: str) -> Dict[str, Any]:
    from will_engine import _row_to_will_state
    withheld = {"state": "withheld"}
    state = _row_to_will_state(data)
    summary = state.get("source_summary")
    # Absent evidence of a dream-free, fully traced state is uncertainty, not
    # permission: legacy rows and any untracked input are withheld.
    if not isinstance(summary, dict) or "has_dream" not in summary:
        return withheld
    flag = summary["has_dream"]
    if isinstance(flag, bool) or flag not in (0, 1):
        return withheld
    refs = _lineage_refs(summary)
    if refs is None:
        return withheld
    # I2: a dream influence is disclosed only when the producer recorded the
    # dream itself as a lineage ref (``dream#id``) and the trace proves it is a
    # dream of this Relation with the instance switch on; else it stays withheld.
    if flag == 1 and not any(ref.startswith("dream#") for ref in refs):
        return withheld
    trace = trace_phase_sources(
        db, refs, agent_instance=agent_instance, relation_id=relation_id,
        participant_user_id=participant_user_id)
    if not trace.proven or (flag == 1 and not trace.dream_lineage):
        return withheld
    try:
        support = verify_anchor_support(
            db, refs, agent_instance=agent_instance, relation_id=relation_id,
            participant_user_id=participant_user_id, read_only=True)
        if not support.get("supported") or _correction_blocked(db, agent_instance, data, refs):
            return withheld
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("will.state provenance unavailable: %s", exc)
        return withheld
    scores = {name: data.get(f"{name}_score") for name in WILLS}
    if not valid_will_scores(scores):
        return withheld

    def label(value: Any) -> Optional[str]:
        return value if value in WILLS else None

    stance = data.get("agent_stance")
    epistemic = state.get("epistemic_status")
    status = data.get("status")
    dream_flags = ({"contains_dream_lineage": True, "symbolic_origin": "symbolic_dream"}
                   if trace.dream_lineage else {})
    return {
        **dream_flags,
        "state": "available", "cycle_id": str(data["cycle_id"]),
        "created_at": data["created_at"],
        "status": status if status in _STATUSES else None,
        "epistemic_status": epistemic if epistemic in _EPISTEMIC else None,
        "scores": {name: round(float(scores[name]), 4) for name in WILLS},
        "dominant_will": label(data.get("dominant_will")),
        "secondary_will": label(data.get("secondary_will")),
        "constrained_will": label(data.get("constrained_will")),
        "agent_stance": stance if stance in _STANCES else None,
    }


def _assemble(entries: List[Dict[str, Any]], *, truncated: bool) -> Dict[str, Any]:
    if not entries:
        return {"current": {"state": "not_run"}, "cycles": [], "truncated": truncated,
                "comparison": {"status": "no_cycles", "pairs": [], "complete": True},
                "outcome": {"label": "indeterminate", "reason": "insufficient_cycles",
                            "basis": "mechanical_factual_classification"}}
    pairs, complete = [], True
    for newer, older in zip(entries, entries[1:]):
        if newer["state"] != "available" or older["state"] != "available":
            complete = False
            continue
        deltas = will_deltas(newer, older)
        pairs.append({
            "newer_cycle_id": newer["cycle_id"], "older_cycle_id": older["cycle_id"],
            "score_deltas": deltas,
            "dominant_will": {"older": older["dominant_will"], "newer": newer["dominant_will"]},
            "constrained_will": {"older": older["constrained_will"],
                                 "newer": newer["constrained_will"]},
            "agent_stance": {"older": older["agent_stance"], "newer": newer["agent_stance"]},
            "heuristic_involved": any(item["epistemic_status"] != "validated_deliberation"
                                      for item in (newer, older)),
        })
    # Only the contiguous run of visible states starting at the newest is
    # compared; a hidden state is never bridged.
    run: List[Dict[str, Any]] = []
    for item in entries:
        if item["state"] != "available":
            break
        run.append(item)
    run.reverse()
    status = "single_cycle" if len(entries) == 1 else "compared" if pairs else "not_comparable"
    return {"current": entries[0] if entries[0]["state"] == "available" else {"state": "withheld"},
            "cycles": entries, "truncated": truncated,
            "comparison": {"status": status, "pairs": pairs, "complete": complete},
            "outcome": classify_wills(run)}
