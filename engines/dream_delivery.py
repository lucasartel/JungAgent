"""I2: the legacy admin dream delivery of ``conversation.compose``, under the opt-in.

One validated source feeds both the text and the id of the delivered dream, and
every step proves the same thing ``dream.query`` proves (``engines.dream_read``):
the instance switch is on, the dream carries the caller's instance, Relation and
participant with the real producer's stamps (``origin_class=relation_private``;
``ownership_class`` is ``instance_global`` or ``relation_private``), its recorded
sources reach verified roots for the caller, no correction holds it and the
Relation was not erased. A digest of the dream text binds the chosen snapshot to
the one consumed or replayed.

Consumption runs inside the same guard that re-validates all of this, so a switch
turned off, a correction, a purge or an erasure between composition and
consumption stops the delivery. Nothing here calls a model; only ``consume`` and
``deliver`` write (the one-row update the legacy path already did).
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from core.db.db_lock import db_write
from core.db.dream_gate import OWNERSHIP_CLASSES, relation_erased
from core.db.relations import require_eligible_relation
from engines.dream_read import verified_latest_pending_dream, verify_owned_pending_dream


def eligible(db: Any, relation: str) -> bool:
    """The Relation may be served and was not erased."""
    try:
        require_eligible_relation(db, relation)
    except ValueError:
        return False
    return not relation_erased(db, relation)


def pending_dream(db: Any, *, instance: str, relation: str, participant: str,
                  require_switch: bool = True) -> Optional[Dict[str, Any]]:
    """The newest recent pending dream of THIS Relation that is verified, or ``None``.

    The returned mapping is the single source of the delivery: text, id, the
    ``dream#id`` origin and the digest all come from it. ``db_lock`` is acquired
    per batch inside ``verified_latest_pending_dream`` and released between
    batches while eligibility, erasure and the switch are revalidated on every
    batch.
    """
    if not (instance and relation and participant):
        return None
    return verified_latest_pending_dream(
        db, agent_instance=instance, relation_id=relation,
        participant_user_id=str(participant), require_switch=require_switch,
        is_eligible=lambda: eligible(db, relation))


def consume(db: Any, dream_id: Any, *, instance: str, relation: str,
            participant: str) -> bool:
    """Mark ONE still-pending dream of this scope as delivered (caller holds the write guard)."""
    cur = db.conn.execute(
        "UPDATE agent_dreams SET status='delivered', delivered_at=CURRENT_TIMESTAMP "
        "WHERE id=? AND agent_instance=? AND origin_relation_id=? "
        "AND origin_participant_user_id=? AND ownership_class IN (?, ?) "
        "AND origin_class='relation_private' AND COALESCE(status, 'pending')='pending'",
        (int(dream_id), instance, relation, participant, *OWNERSHIP_CLASSES))
    return cur.rowcount == 1


def deliver(db: Any, dream: Dict[str, Any], *, instance: str, relation: str,
            participant: str, require_switch: bool = True) -> bool:
    """Revalidate the chosen dream and consume it, all under one write guard."""
    dream_id = dream.get("id")
    if dream_id is None or not (instance and relation and participant) \
            or getattr(db, "conn", None) is None:
        return False
    with db_write(db):
        if not eligible(db, relation):
            return False
        verified = verify_owned_pending_dream(
            db, dream_id, agent_instance=instance, relation_id=relation,
            participant_user_id=participant, expected_digest=dream.get("_dream_digest"),
            allow_delivered=False, require_switch=require_switch, require_recent=True)
        if verified is None:
            return False
        return consume(db, dream_id, instance=instance, relation=relation,
                       participant=participant)
