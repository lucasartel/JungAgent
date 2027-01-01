"""I2: the legacy admin dream delivery of ``conversation.compose``, under the opt-in.

One validated source feeds both the text and the id of the delivered dream, and
every step proves the same thing ``dream.query`` proves: the instance switch is
on, the dream carries the caller's instance, Relation and participant with the
real producer's stamps (``origin_class=relation_private``), its recorded sources
reach verified roots for the caller, no correction holds it and the Relation was
not erased. Consumption (``mark_dream_delivered``) and the replay check run under
the same ``db_lock`` that re-validates all of this, so a switch turned off, a
correction or an erasure between composition and consumption stops the delivery.

Nothing here calls a model; only ``deliver`` writes (the same one row update the
legacy path already did).
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Optional

from core.db.db_lock import db_lock
from core.db.dream_gate import (
    OWNERSHIP_CLASSES, dream_reading_enabled, relation_erased)
from core.db.relations import require_eligible_relation
from engines.dream_read import classify_dream

logger = logging.getLogger(__name__)

WINDOW_HOURS = 24
MAX_CANDIDATES = 20
_CANDIDATES = (
    "SELECT * FROM agent_dreams WHERE agent_instance=? AND origin_relation_id=? "
    "AND origin_participant_user_id=? AND origin_class='relation_private' "
    "AND ownership_class IN (?, ?) AND extracted_insight IS NOT NULL "
    "AND COALESCE(status,'pending')='pending' "
    "AND created_at >= datetime('now', ?) ORDER BY created_at DESC, id DESC LIMIT ?")


def _scope(instance: str, relation: str, participant: str) -> Dict[str, str]:
    return {"agent_instance": instance, "relation_id": relation,
            "participant_user_id": participant}


def _eligible(db: Any, relation: str) -> bool:
    try:
        require_eligible_relation(db, relation)
    except ValueError:
        return False
    return not relation_erased(db, relation)


def pending_dream(db: Any, *, instance: str, relation: str,
                  participant: str) -> Optional[Dict[str, Any]]:
    """The newest recent pending dream of THIS Relation that is verified, or ``None``.

    The returned mapping is the single source of the delivery: text, id and the
    ``dream#id`` origin all come from it.
    """
    if not (instance and relation and participant):
        return None
    scope = _scope(instance, relation, participant)
    with db_lock(db):
        if not dream_reading_enabled(db, instance) or not _eligible(db, relation):
            return None
        try:
            rows = db.conn.execute(
                _CANDIDATES, (instance, relation, participant, *OWNERSHIP_CLASSES,
                              f"-{WINDOW_HOURS} hours", MAX_CANDIDATES)).fetchall()
        except sqlite3.Error as exc:
            logger.warning("dream delivery: candidates unreadable: %s", exc)
            return None
        for row in rows:
            verdict, refs = classify_dream(db, row, scope)
            if verdict != "serve":
                continue
            number = int(row["id"])
            return {"id": number, "dream_ref": f"dream#{number}",
                    "dream_content": row["dream_content"],
                    "extracted_insight": row["extracted_insight"],
                    "symbolic_theme": row["symbolic_theme"],
                    "origin_class": "relation_private", "origin_relation_id": relation,
                    "source_refs": [f"dream#{number}", *refs],
                    "provenance": {"private_derived": True, "symbolic_dream": True}}
    return None


def still_valid(db: Any, dream_id: Any, *, instance: str, relation: str,
                participant: str, require_pending: bool = True) -> bool:
    """Re-prove a dream already chosen (lock held by the caller or taken here)."""
    if isinstance(dream_id, bool) or not isinstance(dream_id, int):
        return False
    scope = _scope(instance, relation, participant)
    with db_lock(db):
        if not (instance and relation and participant) \
                or not dream_reading_enabled(db, instance) or not _eligible(db, relation):
            return False
        try:
            row = db.conn.execute(
                "SELECT * FROM agent_dreams WHERE id=? AND agent_instance=? "
                "AND origin_relation_id=? AND origin_participant_user_id=?",
                (dream_id, instance, relation, participant)).fetchone()
        except sqlite3.Error as exc:
            logger.warning("dream delivery: dream unreadable: %s", exc)
            return False
        if row is None:
            return False
        if require_pending and str(row["status"] or "pending") != "pending":
            return False
        return classify_dream(db, row, scope)[0] == "serve"


def deliver(db: Any, dream_id: Any, *, instance: str, relation: str,
            participant: str) -> bool:
    """Consume the dream only while it is still provable, under one guard."""
    with db_lock(db):
        if not still_valid(db, dream_id, instance=instance, relation=relation,
                           participant=participant):
            return False
        return bool(db.mark_dream_delivered(int(dream_id)))
