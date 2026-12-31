"""Decide, at write time, whether a Core phase result carries complete provenance.

The loop never marks a phase complete by default. Each phase runner declares
what it really consumed (``declare_sources``); this module then writes
``source_refs_complete=1`` only when the whole lineage is provable:

- the target Relation of the run is bound as owner and not privacy-uncertain;
- the phase declared no untracked input (anything a model consumed that has no
  verifiable anchor: meta-consciousness, current state, loop material, ...);
- every source traces transitively to conversations or host anchors, with no
  dream ancestor, owned by this Relation (``trace_phase_sources``);
- every anchor verifies for the Relation and no correction is pending.

When the phase provably ran with no eligible material it records
``source_refs=[]`` with a structured ``source_empty_reason`` instead. Anything
else stays incomplete (0): the readers then retain the phase with a structured
reason. Only names and codes are recorded, never content.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Iterable, List, Optional

from core.db.cognitive_provenance import normalize_source_refs
from core.db.knowledge_question_anchors import verify_anchor_support
from core.db.phase_source_lineage import trace_phase_sources

logger = logging.getLogger(__name__)

CORE_PHASES = frozenset({"identity", "rumination_intro", "rumination_extro", "will"})
CLAIM_KEY = "_provenance_claim"
EMPTY_CODE = "no_eligible_material"


def declare_sources(result: Dict[str, Any], *, refs: Optional[Iterable[str]] = None,
                    untracked: Iterable[str] = (), no_material: bool = False) -> None:
    """Let a phase runner state what it consumed; the writer decides completeness."""
    result[CLAIM_KEY] = {
        "refs": None if refs is None else list(dict.fromkeys(refs)),
        "untracked": sorted({str(name) for name in untracked}),
        "no_material": bool(no_material),
    }


def _correction_pending(db: Any, agent_instance: str, refs: List[str]) -> bool:
    pairs = []
    for ref in refs:
        kind, _, raw_id = ref.partition("#")
        pairs.append((kind, int(raw_id)))
    marks = " OR ".join("(record_kind=? AND record_id=?)" for _ in pairs)
    params: list = [agent_instance]
    for kind, record_id in pairs:
        params.extend((kind, record_id))
    try:
        return db.conn.execute(
            "SELECT 1 FROM derived_correction_impacts WHERE agent_instance=? "
            f"AND state IN ('pending','retracted') AND ({marks}) LIMIT 1", tuple(params),
        ).fetchone() is not None
    except sqlite3.OperationalError as exc:
        # A missing correction ledger is uncertainty, not permission.
        logger.warning("phase provenance: correction ledger unavailable: %s", exc)
        return True


def _record(result: Dict[str, Any], complete: int, code: Optional[str],
            untracked: List[str]) -> None:
    result["source_refs_complete"] = complete
    raw = result.setdefault("raw_result", {})
    if isinstance(raw, dict):
        raw["provenance"] = {
            "source_refs_complete": complete,
            "reason_code": code,
            "untracked_inputs": untracked,
        }


def finalize_phase_provenance(db: Any, result: Dict[str, Any], *, agent_instance: str) -> None:
    """Apply the declared claim to ``result`` right before it is persisted."""
    claim = result.pop(CLAIM_KEY, None)
    if result.get("phase") not in CORE_PHASES or claim is None:
        return
    if result.get("status") == "failed":
        return  # a failure claims nothing; the reader exposes only its status
    relation = result.get("source_owner_relation")
    participant = result.get("source_owner_participant")
    untracked = list(claim["untracked"])
    if not relation or not participant or result.get("source_privacy_uncertain") in (1, 2):
        _record(result, 0, "incomplete_provenance", untracked)
        return
    if untracked:
        _record(result, 0, "incomplete_provenance", untracked)
        return
    refs = claim["refs"] if claim["refs"] is not None else result.get("source_refs")
    refs = list(dict.fromkeys(refs or []))
    if not refs:
        if claim["no_material"]:
            result["source_refs"] = []
            result["source_empty_reason"] = {"code": EMPTY_CODE}
            _record(result, 1, EMPTY_CODE, [])
        else:
            _record(result, 0, "incomplete_provenance", [])
        return
    if set(normalize_source_refs(refs)) != set(refs):
        _record(result, 0, "incomplete_provenance", [])
        return
    try:
        trace = trace_phase_sources(
            db, refs, agent_instance=agent_instance, relation_id=str(relation),
            participant_user_id=str(participant))
        if not trace.proven:
            _record(result, 0, "incomplete_provenance", [])
            return
        support = verify_anchor_support(
            db, refs, agent_instance=agent_instance, relation_id=str(relation),
            participant_user_id=str(participant), read_only=True)
        if not support.get("supported"):
            _record(result, 0, "anchor_unsupported", [])
            return
        if _correction_pending(db, agent_instance, refs):
            _record(result, 0, "correction_withheld", [])
            return
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("phase provenance unverifiable: %s", exc)
        _record(result, 0, "incomplete_provenance", [])
        return
    # The consumed sources, not the artifacts the phase happened to produce.
    result["source_refs"] = refs
    result["source_empty_reason"] = None
    _record(result, 1, None, [])


def max_insight_id(db: Any) -> int:
    try:
        row = db.conn.execute("SELECT COALESCE(MAX(id), 0) FROM rumination_insights").fetchone()
        return int(row[0])
    except sqlite3.Error as exc:
        logger.warning("phase provenance: insight watermark unavailable: %s", exc)
        return 0


def insight_retention(db: Any, *, after_id: int, agent_instance: str,
                      relation_id: Optional[str]) -> Dict[str, Any]:
    """Do insights crystallized in this phase keep their sources? Counts and codes only.

    A ready, undelivered insight stays internal: no channel is created for it.
    It is either traceable (its tension fragments reach conversations) or it
    records why it is retained (``unproven_origin``, ``dream_ancestor`` ...).
    """
    summary: Dict[str, Any] = {"created": 0, "traceable": 0, "retained": {}}
    try:
        rows = db.conn.execute(
            "SELECT id FROM rumination_insights WHERE id > ? AND agent_instance = ?",
            (int(after_id), agent_instance)).fetchall()
    except sqlite3.Error as exc:
        logger.warning("phase provenance: insight retention unavailable: %s", exc)
        return summary
    for row in rows:
        summary["created"] += 1
        trace = trace_phase_sources(
            db, [f"rumination_insight#{int(row[0])}"],
            agent_instance=agent_instance, relation_id=relation_id)
        if trace.proven:
            summary["traceable"] += 1
        else:
            code = trace.reason or "unproven_origin"
            summary["retained"][code] = summary["retained"].get(code, 0) + 1
    return summary
