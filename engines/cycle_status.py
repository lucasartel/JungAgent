"""Read scoped cycle phase status without exposing private phase metadata."""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from core.db.cognitive_provenance import normalize_source_refs
from core.db.phase_source_lineage import trace_phase_sources
from core.db.db_lock import db_lock
from core.db.knowledge_question_anchors import verify_anchor_support

# A0 (30/12/2026): o ciclo Core tem 5 fases e o MCP expoe 4 (``dream`` fica
# atras do gate M5). world/work/hobby foram retiradas do ciclo; linhas
# historicas dessas fases nunca aparecem aqui nem contam como falha ou atraso.
_PHASES = ("identity", "rumination_intro", "rumination_extro", "will")
_EMPTY_REASONS = frozenset({"no_world_hobby_seeds", "world_source_unavailable"})
# Core phases that provably ran with no eligible material (A2).
CORE_EMPTY_REASONS = frozenset({"no_eligible_material"})
# Closed allowlist of retention reasons. A code is exposed ONLY for an event whose
# ownership is already proven for the caller (matching owner Relation and
# participant, no privacy uncertainty); any doubt about ownership stays a bare
# ``withheld``/``not_run`` and other Relations or dream lineage are never named.
RETENTION_REASONS = frozenset({
    "unknown_provenance", "incomplete_provenance", "correction_withheld",
    "anchor_unsupported",
})


def _withheld(code: str | None = None) -> dict:
    if code is None:
        return {"state": "withheld"}
    if code not in RETENTION_REASONS:  # pragma: no cover - programming error guard
        raise ValueError("unlisted retention reason")
    return {"state": "withheld", "reason_code": code}
_PHASE_STATUSES = frozenset({"success", "partial_success", "completed", "satisfied_by_will", "failed"})
logger = logging.getLogger(__name__)


# One indexed lookup per phase (idx_phase_results_owner_phase_id): the newest owned
# event decides, whatever the size of the history or the phases that never ran.
PHASE_ROW_SQL = (
    "SELECT id, phase, status, source_refs, source_empty_reason, source_refs_complete, "
    "source_privacy_uncertain "
    "FROM consciousness_loop_phase_results WHERE agent_instance=? "
    "AND source_owner_relation=? AND source_owner_participant=? AND phase=? "
    "ORDER BY id DESC LIMIT 1"
)


def cycle_status(db: Any, *, agent_instance: str, relation_id: str,
                 participant_user_id: str) -> dict:
    """Read only proven, explicitly owned events; dreams are never listed.

    A phase built on a dream is opaque (``not_run``) unless the instance opted in
    to I2 (``dream_reading_enabled``) and the dream belongs to this Relation; it
    is then ``available`` and flagged ``contains_dream_lineage``.
    """
    phases = {phase: {"state": "not_run"} for phase in _PHASES}
    with db_lock(db):
        columns = {row[1] for row in db.conn.execute(
            "PRAGMA table_info(consciousness_loop_phase_results)"
        )}
        required = {"id", "agent_instance", "phase", "status", "source_refs",
                    "source_empty_reason", "source_owner_relation", "source_owner_participant",
                    "source_refs_complete", "source_privacy_uncertain"}
        if not required.issubset(columns):
            return {"phases": phases}
        for phase in _PHASES:
            row = db.conn.execute(
                PHASE_ROW_SQL,
                (agent_instance, relation_id, participant_user_id, phase)).fetchone()
            if row is None:
                continue
            # The newest event owned by this Relation decides; an older one
            # must never stand in for it, whatever its state.
            data = dict(row)
            try:
                refs = json.loads(data["source_refs"]) if data["source_refs"] is not None else None
            except (TypeError, ValueError):
                refs = None
            phases[phase] = _classify(db, data, refs, agent_instance=agent_instance,
                                      relation_id=relation_id,
                                      participant_user_id=participant_user_id)
    return {"phases": phases}


_NOT_RUN = {"state": "not_run"}


def _classify(db: Any, data: dict, refs: Any, *, agent_instance: str,
              relation_id: str, participant_user_id: str) -> dict:
    """Classify one owned event; any doubt is withheld, never a source leak.

    Existence comes first. An event whose sources are dream-derived, foreign to
    this Relation or of uncertain privacy answers exactly like an absent one
    (``not_run``) in every projection, failure and correction included. Only an
    event that survives that gate may expose a state or a reason code.
    """
    failed = data["status"] == "failed"
    trace = None
    if isinstance(refs, list) and refs:
        trace = trace_phase_sources(
            db, refs, agent_instance=agent_instance, relation_id=relation_id,
            participant_user_id=participant_user_id)
        if trace.private:
            return dict(_NOT_RUN)
    if data["source_privacy_uncertain"] not in (None, 0):
        return dict(_NOT_RUN)
    if failed and data["status"] in _PHASE_STATUSES and data["source_empty_reason"] is None:
        # A failure discloses only its own status, never sources or reasons.
        return {"state": "failed"}
    # A missing correction ledger is uncertainty, not permission.
    try:
        blocked = db.conn.execute(
            "SELECT 1 FROM derived_correction_impacts WHERE agent_instance=? "
            "AND record_kind='cycle_phase' AND record_id=? "
            "AND state IN ('pending','retracted') LIMIT 1",
            (agent_instance, data["id"]),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        logger.warning("cycle.status correction ledger unavailable: %s", exc)
        return _withheld()
    if blocked:
        return _withheld("correction_withheld")
    if data["status"] not in _PHASE_STATUSES:
        return _withheld()
    if refs is None:
        # Legacy rows: no recorded sources at all, so no proof either way.
        return _withheld("unknown_provenance")
    if data["source_refs_complete"] != 1:
        return _withheld("incomplete_provenance")
    if refs == []:
        try:
            reason = json.loads(data["source_empty_reason"] or "null")
        except (TypeError, ValueError):
            reason = None
        legacy_ok = (data["phase"] == "hobby" and isinstance(reason, dict)
                     and set(reason) == {"code"} and reason["code"] in _EMPTY_REASONS
                     and (reason["code"] != "world_source_unavailable" or failed))
        core_ok = (data["phase"] in _PHASES and isinstance(reason, dict)
                   and set(reason) == {"code"} and reason["code"] in CORE_EMPTY_REASONS
                   and not failed)
        if legacy_ok or core_ok:
            return {"state": "failed"} if failed else {"state": "empty", "reason": reason}
        return _withheld("incomplete_provenance")
    if not isinstance(refs, list) or set(normalize_source_refs(refs)) != set(refs):
        return _withheld("incomplete_provenance")
    try:
        support = verify_anchor_support(
            db, refs, agent_instance=agent_instance, relation_id=relation_id,
            participant_user_id=participant_user_id, read_only=True,
        )
    except sqlite3.OperationalError as exc:
        logger.warning("cycle.status anchor verification unavailable: %s", exc)
        return _withheld()
    if not support.get("supported"):
        return _withheld("anchor_unsupported")
    if trace is None or not trace.proven:
        # Lineage not proven to a verified root: held back, never explained.
        return _withheld()
    if failed:
        return {"state": "failed"}
    result = {"state": "available", "source_refs": refs}
    if trace.dream_lineage:
        # I2 (switch on): a verified dream of this Relation is in the lineage.
        result["contains_dream_lineage"] = True
        result["epistemic_status"] = "symbolic_dream"
    return result


# Public handles for sibling read-only tools: one gate, never a second copy.
PHASES = _PHASES
classify_phase_event = _classify
