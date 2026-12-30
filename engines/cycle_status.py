"""Read scoped cycle phase status without exposing private phase metadata."""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from core.db.cognitive_provenance import normalize_source_refs
from core.db.phase_source_lineage import phase_sources_include_dream, phase_sources_may_include_private_dream
from core.db.db_lock import db_lock
from core.db.knowledge_question_anchors import verify_anchor_support

# A0 (30/12/2026): o ciclo Core tem 5 fases e o MCP expoe 4 (``dream`` fica
# atras do gate M5). world/work/hobby foram retiradas do ciclo; linhas
# historicas dessas fases nunca aparecem aqui nem contam como falha ou atraso.
_PHASES = ("identity", "rumination_intro", "rumination_extro", "will")
_EMPTY_REASONS = frozenset({"no_world_hobby_seeds", "world_source_unavailable"})
_PHASE_STATUSES = frozenset({"success", "partial_success", "completed", "satisfied_by_will", "failed"})
logger = logging.getLogger(__name__)


def cycle_status(db: Any, *, agent_instance: str, relation_id: str,
                 participant_user_id: str) -> dict:
    """Read only proven, explicitly owned events; dreams are never listed."""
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
        rows = db.conn.execute(
            "SELECT id, phase, status, source_refs, source_empty_reason, source_refs_complete, "
            "source_privacy_uncertain "
            "FROM consciousness_loop_phase_results WHERE agent_instance=? "
            "AND source_owner_relation=? AND source_owner_participant=? "
            "AND phase != 'dream' ORDER BY id DESC",
            (agent_instance, relation_id, participant_user_id),
        )
        visited = set()
        for row in rows:
            data = dict(row)
            phase = data["phase"]
            if phase not in phases or phase in visited:
                continue
            # The newest event owned by this Relation decides; an older one
            # must never stand in for it, whatever its state.
            visited.add(phase)
            try:
                refs = json.loads(data["source_refs"]) if data["source_refs"] is not None else None
            except (TypeError, ValueError):
                refs = None
            phases[phase] = _classify(db, data, refs, agent_instance=agent_instance,
                                      relation_id=relation_id,
                                      participant_user_id=participant_user_id)
    return {"phases": phases}


def _classify(db: Any, data: dict, refs: Any, *, agent_instance: str,
              relation_id: str, participant_user_id: str) -> dict:
    """Classify one owned event; any doubt is withheld, never a source leak."""
    failed = data["status"] == "failed"
    # Dream existence is gated by M5. The newest event still supersedes older
    # ones, so nothing stale is shown and nothing about it is disclosed.
    if isinstance(refs, list) and phase_sources_include_dream(db, refs):
        return {"state": "not_run"}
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
        return {"state": "withheld"}
    if blocked or data["status"] not in _PHASE_STATUSES:
        return {"state": "withheld"}
    if data["source_refs_complete"] != 1 or data["source_privacy_uncertain"] not in (None, 0):
        return {"state": "withheld"}
    if refs == []:
        try:
            reason = json.loads(data["source_empty_reason"] or "null")
        except (TypeError, ValueError):
            reason = None
        if (data["phase"] == "hobby" and isinstance(reason, dict) and set(reason) == {"code"}
                and reason["code"] in _EMPTY_REASONS
                and (reason["code"] != "world_source_unavailable" or failed)):
            return {"state": "failed"} if failed else {"state": "empty", "reason": reason}
        return {"state": "withheld"}
    if (not isinstance(refs, list) or not refs
            or phase_sources_may_include_private_dream(db, refs)
            or set(normalize_source_refs(refs)) != set(refs)):
        return {"state": "withheld"}
    try:
        support = verify_anchor_support(
            db, refs, agent_instance=agent_instance, relation_id=relation_id,
            participant_user_id=participant_user_id, read_only=True,
        )
    except sqlite3.OperationalError as exc:
        logger.warning("cycle.status anchor verification unavailable: %s", exc)
        return {"state": "withheld"}
    if not support.get("supported"):
        return {"state": "withheld"}
    return {"state": "failed"} if failed else {"state": "available", "source_refs": refs}


# Public handles for sibling read-only tools: one gate, never a second copy.
PHASES = _PHASES
classify_phase_event = _classify
