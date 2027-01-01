"""Own lineage of a meta reading, judged before any of its text is served.

A meta reading (``agent_meta_consciousness``) is reflective text built from
whatever the cycle handed the model. Its cycle phase being clean is not enough:
the reading itself may have consumed a dream, a reading of another Relation or
a dependency nobody can prove. This module answers one question, for the
authenticated Relation only and without writing:

* ``CLEAN``    every recorded ancestor reaches a verified root of the Relation;
* ``HELD``     the only obstacle is a real pending/retracted correction of one
  of THIS Relation's experiences (the one case worth reporting);
* ``UNPROVEN`` anything else (dream ancestor, other Relation, missing or
  unreadable dependency, broken ledger, too deep). Callers treat it as absent,
  so the reading's existence is never an oracle.

Unprovable beats held: a reading that is both is simply absent. A clean cycle
phase never stands in for the reading's own proof: the reading must itself
record at least one ancestor (assimilation ledger, read derivatives,
``source_lineage.source_refs``, ``source_refs`` or dependencies) and every one
must be proven. A reading that records none, or that declares untracked inputs
or an incomplete lineage, is ``UNPROVEN``.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple

from core.db.phase_source_lineage import (
    REASON_CORRECTED, TraceResult, trace_phase_sources, trace_rumination_tension)
from engines.interiority_derived_guard import (
    DEPENDENCY_KEY, DERIVED_META, DERIVED_WILL, _READER_TABLES)
from engines.rumination_experience_retention import SUMMARY_REFS_KEY, safe_record_id

logger = logging.getLogger(__name__)

CLEAN, HELD, UNPROVEN = "clean", "held", "unproven"
MAX_DEPTH = 4
MAX_NODES = 40
_DREAM = re.compile(r"dream#\d")
_Scope = Dict[str, str]


def _judge(result: TraceResult) -> str:
    if result.private or (result.dream and not result.proven):
        return UNPROVEN
    if result.proven:
        return CLEAN
    return HELD if result.reason == REASON_CORRECTED else UNPROVEN


def _combine(verdicts: List[str]) -> str:
    if UNPROVEN in verdicts:
        return UNPROVEN
    return HELD if HELD in verdicts else CLEAN


def _ref_parts(ref: Any, prefixes: Set[str]) -> Optional[Tuple[str, int]]:
    prefix, _, tail = ref.partition("#") if isinstance(ref, str) else ("", "", "")
    number = safe_record_id(tail)
    return (prefix, number) if prefix in prefixes and number is not None else None


def _dream_in(summary: Dict[str, Any], raw: str) -> bool:
    lineage = summary.get("source_lineage")
    untracked = lineage.get("untracked_inputs") if isinstance(lineage, dict) else None
    return bool(_DREAM.search(raw) or summary.get("has_dream") not in (None, 0, False)
                or (isinstance(untracked, list) and "dream" in untracked))


def _traced(db: Any, refs: List[Any], scope: _Scope) -> str:
    """Verdict of ``type#id`` refs, each traced on its own for the Relation."""
    if not refs:
        return UNPROVEN
    return _combine([_judge(trace_phase_sources(db, [ref], **scope)) for ref in refs])


def _read_derivatives(db: Any, summary: Dict[str, Any], scope: _Scope) -> List[str]:
    """Verdicts of the rumination insights/tensions the reading recorded as read."""
    if SUMMARY_REFS_KEY not in summary:
        return []
    refs = summary[SUMMARY_REFS_KEY]
    if not isinstance(refs, list):  # a present key that holds no list is unreadable
        return [UNPROVEN]
    verdicts = []
    for ref in refs:
        part = _ref_parts(ref, {"rumination_insight", "rumination_tension"})
        if part is None:
            return [UNPROVEN]
        kind, number = part
        if kind == "rumination_tension":
            verdicts.append(_judge(trace_rumination_tension(db, number, **scope)))
        else:
            verdicts.append(_judge(trace_phase_sources(db, [f"{kind}#{number}"], **scope)))
    return verdicts


def _ledger_links(db: Any, instance: str, kind: str, number: int, scope: _Scope) -> List[str]:
    """Verdicts of the experiences the assimilation ledger says this row consumed."""
    try:
        found = {row[0] for row in db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name="
            "'interiority_assimilation_events'")}
        if not found:
            return []
        rows = db.conn.execute(
            "SELECT experience_id FROM interiority_assimilation_events "
            "WHERE agent_instance=? AND derived_ref=?", (instance, f"{kind}#{number}")
        ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("meta lineage ledger unreadable: %s", exc)
        return [UNPROVEN]
    verdicts = []
    for row in rows:
        experience = safe_record_id(row[0])
        if experience is None:
            return [UNPROVEN]
        verdicts.append(_judge(trace_phase_sources(db, [f"experience#{experience}"], **scope)))
    return verdicts


def _load(db: Any, kind: str, number: int, scope: _Scope) -> Optional[Tuple[Dict[str, Any], str]]:
    """``(summary, raw)`` of an owned row, None when it cannot be vouched for."""
    table = _READER_TABLES[kind]
    try:
        columns = {r[1] for r in db.conn.execute(f"PRAGMA table_info({table})")}
        if not {"id", "source_summary_json", "agent_instance"} <= columns:
            return None
        row = db.conn.execute(f"SELECT * FROM {table} WHERE id=?", (number,)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("meta lineage row unreadable: %s", exc)
        return None
    if row is None or row["agent_instance"] != scope["agent_instance"]:
        return None
    if "relation_id" in columns and row["relation_id"] not in (None, scope["relation_id"]):
        return None
    if kind == DERIVED_META and "user_id" in columns \
            and str(row["user_id"]) != scope["participant_user_id"]:
        return None
    raw = row["source_summary_json"]
    if raw in (None, ""):
        return {}, ""
    try:
        summary = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return (summary, raw) if isinstance(summary, dict) else None


def _node(db: Any, kind: str, number: int, scope: _Scope, stack: Set[Tuple[str, int]],
          budget: List[int]) -> str:
    key = (kind, number)
    budget[0] += 1
    if key in stack or len(stack) >= MAX_DEPTH or budget[0] > MAX_NODES:
        return UNPROVEN
    loaded = _load(db, kind, number, scope)
    if loaded is None:
        return UNPROVEN
    summary, raw = loaded
    if _dream_in(summary, raw):
        return UNPROVEN
    verdicts = _ledger_links(db, scope["agent_instance"], kind, number, scope)
    verdicts += _read_derivatives(db, summary, scope)
    lineage = summary.get("source_lineage")
    recorded = lineage.get("source_refs") if isinstance(lineage, dict) else None
    if "source_lineage" in summary and not isinstance(lineage, dict):
        return UNPROVEN
    if kind == DERIVED_WILL:
        if not isinstance(recorded, list) or not recorded:
            return UNPROVEN
    elif isinstance(lineage, dict) and (
            lineage.get("untracked_inputs") or lineage.get("source_refs_complete") in (0, False)):
        # A reading that declares inputs nobody tracked cannot vouch for itself.
        return UNPROVEN
    if isinstance(recorded, list) and recorded:
        verdicts.append(_traced(db, recorded, scope))
    elif recorded is not None and not isinstance(recorded, list):
        return UNPROVEN
    if isinstance(summary.get("source_refs"), list) and summary["source_refs"]:
        verdicts.append(_traced(db, summary["source_refs"], scope))
    if DEPENDENCY_KEY in summary:
        deps = summary[DEPENDENCY_KEY]
        if not isinstance(deps, list):
            return UNPROVEN
        stack.add(key)
        try:
            for ref in deps:
                part = _ref_parts(ref, set(_READER_TABLES))
                if part is None:
                    return UNPROVEN
                verdicts.append(_node(db, part[0], part[1], scope, stack, budget))
        finally:
            stack.discard(key)
    if not verdicts:  # nothing of its own to prove it: the cycle phase cannot stand in
        return UNPROVEN
    return _combine(verdicts)


def meta_lineage(db: Any, scope: _Scope, number: int) -> str:
    """Verdict on the meta reading's own ancestry for ``scope`` (never raises)."""
    try:
        return _node(db, DERIVED_META, number, scope, set(), [0])
    except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        logger.warning("meta lineage unverifiable: %s", exc)
        return UNPROVEN
