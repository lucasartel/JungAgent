"""Own lineage of a meta reading, judged before any of its text is served.

A meta reading (``agent_meta_consciousness``) is reflective text built from
whatever the cycle handed the model. Its cycle phase being clean is not enough:
the reading itself may have consumed a dream, a reading of another Relation or
a dependency nobody can prove. This module answers one question, for the
authenticated Relation only and without writing:

* ``CLEAN``    own provenance is recorded AND every recorded ancestor reaches
  a verified root of the Relation;
* ``HELD``     the only obstacle is a real pending/retracted correction of one
  of THIS Relation's experiences (the one case worth reporting);
* ``UNPROVEN`` anything else (missing summary or ledger, no proven origin
  evidence, dream ancestor, other Relation or participant, global will state,
  untracked will inputs, unreadable dependency, too deep). Callers treat it as
  absent, so the reading's existence is never an oracle.

Every input the reading declares (a positive ``*_count``, a ``has_*`` flag
other than dream/will, an input block) must be covered by a complete
``source_lineage``; partial proof never vouches for the rest.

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
from engines.will_state_read import _lineage_refs

logger = logging.getLogger(__name__)

CLEAN, HELD, UNPROVEN = "clean", "held", "unproven"
MAX_DEPTH = 4
MAX_NODES = 40
_DREAM = re.compile(r"dream#\d")
_Scope = Dict[str, str]


def _judge(result: TraceResult, sink: Optional[Set[int]] = None) -> str:
    if sink is not None and result.proven:
        sink.update(result.dream_ids)  # verified dreams behind this ancestor (I2)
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


def _declared(value: Any) -> bool:
    """True for a positive number, a true flag or a non-empty value (unreadable counts)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return value is not None and bool(value)


def _dream_declared(value: Any, in_loop: bool = False, depth: int = 0) -> bool:
    """A dream the reading declares as an input, however it is spelled.

    Any key naming a dream (``dream_count``, ``has_dream``, ``dream``,
    ``dreams``) with a positive/true/non-empty value counts, and so does any
    dream phase inside ``loop_results``. It is judged first and whatever the
    reading claims about the completeness of its lineage.
    """
    if depth > 6:
        return True  # nested deeper than any producer writes: cannot be vouched for
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key).lower()
            if "dream" in name and (in_loop or _declared(item)):
                return True
            if _dream_declared(item, in_loop or name.startswith("loop_result"), depth + 1):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_dream_declared(item, in_loop, depth + 1) for item in value)
    return bool(in_loop and isinstance(value, str) and "dream" in value.lower())


def _dream_in(summary: Dict[str, Any], raw: str) -> bool:
    lineage = summary.get("source_lineage")
    untracked = lineage.get("untracked_inputs") if isinstance(lineage, dict) else None
    return bool(_DREAM.search(raw) or _dream_declared(summary)
                or (isinstance(untracked, list) and "dream" in untracked))


_INPUT_BLOCKS = {"will_state", "world", "dream", "dreams", "loop_results", "artworks",
                 "conversations", "rumination"}
_HANDLED_ELSEWHERE = {"has_dream", "has_will"}  # dream: refused above; will: its dependency


def _declared_inputs(summary: Dict[str, Any]) -> List[str]:
    """Input counters/blocks the reading says it consumed (positive or non-empty).

    The producer records only counts for conversations, insights, loop results
    (read for the whole instance, dream phases included) and artworks, never
    their ids: none of them can be proven from the counts alone. Insights are the
    exception when every one read is recorded in the derivative refs.
    """
    found = []
    derivatives = summary.get(SUMMARY_REFS_KEY)
    for key, value in summary.items():
        if key in _HANDLED_ELSEWHERE or not isinstance(key, str):
            continue
        if (key == "rumination_count" and isinstance(value, int) and not isinstance(value, bool)
                and isinstance(derivatives, list) and len(derivatives) >= value):
            continue  # every insight read is a traced experience-derived ref
        if not (key.endswith("_count") or key.startswith("has_") or key in _INPUT_BLOCKS):
            continue
        if isinstance(value, bool):
            declared = value
        elif isinstance(value, (int, float)):
            declared = value != 0
        else:
            declared = bool(value)  # a non-empty block, or an unreadable value
        if declared:
            found.append(key)
    return found


def _lineage_covers_all(lineage: Any, recorded: Any) -> bool:
    """The reading declares its source refs complete, with none left untracked."""
    return (isinstance(lineage, dict) and isinstance(recorded, list) and bool(recorded)
            and lineage.get("source_refs_complete") in (1, True)
            and not lineage.get("untracked_inputs"))


def _traced(db: Any, refs: List[Any], scope: _Scope,
            sink: Optional[Set[int]] = None) -> str:
    """Verdict of ``type#id`` refs, each traced on its own for the Relation."""
    if not refs:
        return UNPROVEN
    return _combine([_judge(trace_phase_sources(db, [ref], **scope), sink) for ref in refs])


def _read_derivatives(db: Any, summary: Dict[str, Any], scope: _Scope,
                      sink: Optional[Set[int]] = None) -> Tuple[str, bool]:
    """``(verdict, has_evidence)`` for rumination insights/tensions recorded as read."""
    if SUMMARY_REFS_KEY not in summary:
        return CLEAN, False
    refs = summary[SUMMARY_REFS_KEY]
    if not isinstance(refs, list) or not refs:  # present key must be a non-empty list
        return UNPROVEN, False
    verdicts = []
    for ref in refs:
        part = _ref_parts(ref, {"rumination_insight", "rumination_tension"})
        if part is None:
            return UNPROVEN, False
        kind, number = part
        if kind == "rumination_tension":
            verdicts.append(_judge(trace_rumination_tension(db, number, **scope), sink))
        else:
            verdicts.append(_judge(
                trace_phase_sources(db, [f"{kind}#{number}"], **scope), sink))
    verdict = _combine(verdicts)
    return verdict, verdict != UNPROVEN


def _ledger_links(db: Any, instance: str, kind: str, number: int,
                  scope: _Scope, sink: Optional[Set[int]] = None) -> Tuple[str, bool]:
    """``(verdict, has_evidence)`` for experiences linked in the assimilation ledger."""
    try:
        found = db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name="
            "'interiority_assimilation_events'").fetchone()
        if not found:
            return UNPROVEN, False
        rows = db.conn.execute(
            "SELECT experience_id FROM interiority_assimilation_events "
            "WHERE agent_instance=? AND derived_ref=?", (instance, f"{kind}#{number}")
        ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("meta lineage ledger unreadable: %s", exc)
        return UNPROVEN, False
    if not rows:
        return CLEAN, False
    verdicts = []
    for row in rows:
        experience = safe_record_id(row[0])
        if experience is None:
            return UNPROVEN, False
        verdicts.append(_judge(
            trace_phase_sources(db, [f"experience#{experience}"], **scope), sink))
    verdict = _combine(verdicts)
    return verdict, verdict != UNPROVEN


def _load(db: Any, kind: str, number: int, scope: _Scope) -> Optional[Tuple[Dict[str, Any], str]]:
    """``(summary, raw)`` of an owned row, None when it cannot be vouched for."""
    table = _READER_TABLES[kind]
    required = {"id", "source_summary_json", "agent_instance", "relation_id", "user_id"}
    if kind == DERIVED_WILL:
        required.add("scope_kind")
    try:
        columns = {r[1] for r in db.conn.execute(f"PRAGMA table_info({table})")}
        if not required <= columns:
            return None
        row = db.conn.execute(f"SELECT * FROM {table} WHERE id=?", (number,)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("meta lineage row unreadable: %s", exc)
        return None
    if row is None or row["agent_instance"] != scope["agent_instance"]:
        return None
    if row["relation_id"] != scope["relation_id"]:
        return None
    if row["user_id"] is None or str(row["user_id"]) != scope["participant_user_id"]:
        return None
    if kind == DERIVED_WILL and row["scope_kind"] != "relation":
        return None
    raw = row["source_summary_json"]
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        summary = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return (summary, raw) if isinstance(summary, dict) else None


def _will_proven_refs(summary: Dict[str, Any]) -> Optional[List[str]]:
    """Complete, dream-free refs for a will state, matching ``will_state_read``."""
    if "has_dream" not in summary:
        return None
    flag = summary["has_dream"]
    if isinstance(flag, bool) or flag != 0:
        return None
    return _lineage_refs(summary)


def _node(db: Any, kind: str, number: int, scope: _Scope, stack: Set[Tuple[str, int]],
          budget: List[int], sink: Optional[Set[int]] = None) -> str:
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
    ledger_verdict, ledger_evidence = _ledger_links(
        db, scope["agent_instance"], kind, number, scope, sink)
    deriv_verdict, deriv_evidence = _read_derivatives(db, summary, scope, sink)
    verdicts = [ledger_verdict, deriv_verdict]
    has_evidence = ledger_evidence or deriv_evidence
    lineage = summary.get("source_lineage")
    if "source_lineage" in summary and not isinstance(lineage, dict):
        return UNPROVEN
    if kind == DERIVED_WILL:
        recorded = _will_proven_refs(summary)
        if not recorded:
            return UNPROVEN
    else:
        recorded = lineage.get("source_refs") if isinstance(lineage, dict) else None
        if isinstance(lineage, dict) and (
                lineage.get("untracked_inputs")
                or lineage.get("source_refs_complete") in (0, False)):
            # A reading that declares inputs nobody tracked cannot vouch for itself.
            return UNPROVEN
        if recorded is not None and not isinstance(recorded, list):
            return UNPROVEN
    if kind == DERIVED_META and _declared_inputs(summary) \
            and not _lineage_covers_all(lineage, recorded):
        # Every input the reading says it consumed needs complete, provable
        # provenance: a partial proof (one insight, a will state) is not enough.
        return UNPROVEN
    if isinstance(recorded, list) and recorded:
        verdicts.append(_traced(db, recorded, scope, sink))
        has_evidence = True
    if "source_refs" in summary:
        refs = summary["source_refs"]
        if not isinstance(refs, list) or not refs:
            return UNPROVEN
        verdicts.append(_traced(db, refs, scope, sink))
        has_evidence = True
    has_will_dep = False
    if DEPENDENCY_KEY in summary:
        deps = summary[DEPENDENCY_KEY]
        if not isinstance(deps, list) or not deps:
            return UNPROVEN
        stack.add(key)
        try:
            for ref in deps:
                part = _ref_parts(ref, set(_READER_TABLES))
                if part is None:
                    return UNPROVEN
                if part[0] == DERIVED_WILL:
                    has_will_dep = True
                verdicts.append(_node(db, part[0], part[1], scope, stack, budget, sink))
        finally:
            stack.discard(key)
        has_evidence = True
    if (kind == DERIVED_META
            and summary.get("has_will") not in (None, 0, False)
            and not has_will_dep):
        return UNPROVEN
    if not has_evidence:  # nothing of its own to prove it: the cycle phase cannot stand in
        return UNPROVEN
    return _combine(verdicts)


def meta_lineage_detail(db: Any, scope: _Scope, number: int) -> Tuple[str, List[int]]:
    """``(verdict, verified dream ids)`` of the meta reading's own ancestry.

    The dream ids (I2, instance switch on) are the dreams of THIS Relation that
    the reading's ancestors (fragments, tensions, insights, will states, read
    derivatives) were proven through, directly or indirectly. They are only
    meaningful for a ``CLEAN`` verdict and are empty for anything else.
    """
    found: Set[int] = set()
    try:
        verdict = _node(db, DERIVED_META, number, scope, set(), [0], found)
    except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        logger.warning("meta lineage unverifiable: %s", exc)
        return UNPROVEN, []
    return verdict, (sorted(found) if verdict == CLEAN else [])


def meta_lineage(db: Any, scope: _Scope, number: int) -> str:
    """Verdict on the meta reading's own ancestry for ``scope`` (never raises)."""
    return meta_lineage_detail(db, scope, number)[0]
