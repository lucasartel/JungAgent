"""Read scoped cycle phase status without exposing private phase metadata."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from core.db.cognitive_provenance import normalize_source_refs
from core.db.db_lock import db_lock
from core.db.knowledge_question_anchors import verify_anchor_support

_PHASES = ("identity", "rumination_intro", "world", "work", "hobby",
           "rumination_extro", "will")
_EMPTY_REASONS = frozenset({"no_world_hobby_seeds"})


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
                    "source_refs_complete"}
        if not required.issubset(columns):
            return {"phases": phases}
        rows = db.conn.execute(
            "SELECT id, phase, status, source_refs, source_empty_reason "
            "FROM consciousness_loop_phase_results WHERE agent_instance=? "
            "AND source_owner_relation=? AND source_owner_participant=? "
            "AND source_refs_complete=1 AND phase != 'dream' ORDER BY id DESC",
            (agent_instance, relation_id, participant_user_id),
        )
        visited = set()
        for row in rows:
            data = dict(row)
            phase = data["phase"]
            if phase not in phases or phase in visited:
                continue
            try:
                refs = json.loads(data["source_refs"]) if data["source_refs"] is not None else None
            except (TypeError, ValueError):
                refs = None
            # The existence of dream-derived activity itself is gated by M5.
            if isinstance(refs, list) and any(
                isinstance(ref, str) and ref.startswith("dream#") for ref in refs
            ):
                continue
            visited.add(phase)
            # A missing correction ledger is uncertainty, not permission.
            try:
                blocked = db.conn.execute(
                    "SELECT 1 FROM derived_correction_impacts WHERE agent_instance=? "
                    "AND record_kind='cycle_phase' AND record_id=? "
                    "AND state IN ('pending','retracted') LIMIT 1",
                    (agent_instance, data["id"]),
                ).fetchone()
            except sqlite3.OperationalError:
                phases[phase] = {"state": "withheld"}
                continue
            if blocked:
                phases[phase] = {"state": "withheld"}
                continue
            if refs == []:
                try:
                    reason = json.loads(data["source_empty_reason"] or "null")
                except (TypeError, ValueError):
                    reason = None
                if (isinstance(reason, dict) and set(reason) == {"code"}
                        and reason["code"] in _EMPTY_REASONS):
                    phases[phase] = ({"state": "failed"} if data["status"] == "failed"
                                     else {"state": "empty", "reason": reason})
                else:
                    phases[phase] = {"state": "withheld"}
                continue
            if (not isinstance(refs, list) or not refs
                    or any(not isinstance(ref, str) or ref.startswith("dream#") for ref in refs)
                    or set(normalize_source_refs(refs)) != set(refs)):
                phases[phase] = {"state": "withheld"}
                continue
            try:
                support = verify_anchor_support(
                    db, refs, agent_instance=agent_instance, relation_id=relation_id,
                    participant_user_id=participant_user_id, read_only=True,
                )
            except sqlite3.OperationalError:
                phases[phase] = {"state": "withheld"}
                continue
            if not support.get("supported"):
                phases[phase] = {"state": "withheld"}
            elif data["status"] == "failed":
                phases[phase] = {"state": "failed"}
            else:
                phases[phase] = {"state": "available", "source_refs": refs}
    return {"phases": phases}
