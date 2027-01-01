"""Eligibility and retention for ``conversation.compose`` (new call and replay).

The package is stored for idempotent replay, so text composed before a consent
revocation, an erasure or a correction would otherwise be served again. Every
call therefore applies the same two gates, in this order:

1. ``require_serveable`` BEFORE any effect: a Relation that is no longer
   eligible (revoked consent, inactive) or was erased is refused before the
   generator is called and before any row is written. It is checked again when
   the package is about to be served, because consent can change meanwhile.
2. ``apply_retention`` at serve time, for a first composition and a replay
   alike: while ANY correction hold (pending or retracted) of THIS Relation
   (same instance, same Relation) is in force, the derived blocks (identity,
   memory dossier, thesis, antithesis, dream) are emptied and the package says
   so. Holds of other Relations never matter. When the hold is lifted (the
   correction was kept by reconciliation) the stored package is served again.

The package does not record which records fed it, so the rule is deliberately
conservative inside the Relation. Nothing here writes or calls a model.
"""
from __future__ import annotations

from typing import Any, Dict, List

from core.db.derived_corrections import blocked_records
from core.db.dream_gate import dream_reading_enabled
from core.db.relations import require_eligible_relation
from engines.dream_delivery import still_valid

LEGACY_KEY = "_retention"  # older stored packages carried a fingerprint; never served
DERIVED_BLOCKS = ("identity_block", "memory_dossier", "thesis")
WARNING = "retention_withheld"
DREAM_OFF_WARNING = "dream_reading_disabled"
DREAM_UNPROVEN_WARNING = "dream_not_verifiable"


def require_serveable(db: Any, relation: str) -> None:
    """Raise ``relation_not_eligible`` unless the Relation may be served now."""
    from engines.rumination_read import relation_erased

    try:
        require_eligible_relation(db, relation)  # revoked consent: nothing is served
    except ValueError:
        raise ValueError("relation_not_eligible") from None
    if relation_erased(db, relation):
        raise ValueError("relation_not_eligible")


def relation_holds(db: Any, *, instance: str, relation: str) -> List[str]:
    """Sorted ``kind#id:state`` of the holds of THIS Relation only."""
    holds = blocked_records(db, agent_instance=instance, origin_relation_id=relation,
                            read_only=True)
    return sorted(f"{kind}#{number}:{state}" for (kind, number), state in holds.items())


def apply_retention(db: Any, package: Dict[str, Any], *, instance: str,
                    relation: str, participant: str = "") -> Dict[str, Any]:
    """Return the package to serve now; raises when the Relation is not eligible."""
    require_serveable(db, relation)
    package = {k: v for k, v in package.items() if k != LEGACY_KEY}
    holds = bool(relation_holds(db, instance=instance, relation=relation))
    # I2: a package that carried a dream (legacy admin delivery) is not replayed
    # once the instance switched dream reading off: its blocks are withheld.
    # The dream it carried must also still be provable (scope, sources, corrections,
    # erasure), not only the switch: a replay never re-serves what cannot be proven now.
    carried = package.get("dream_id")
    dream_off = False
    dream_unproven = False
    if carried is not None or package.get("dream_delivered"):
        dream_off = not dream_reading_enabled(db, instance)
        dream_unproven = (not dream_off) and not still_valid(
            db, carried, instance=instance, relation=relation, participant=str(participant),
            require_pending=False)
    if not holds and not dream_off and not dream_unproven:
        return package
    served = dict(package)
    for name in DERIVED_BLOCKS:
        served[name] = ""
    served["antithesis"] = {}
    served["dream_id"] = None
    served["dream_delivered"] = False
    served["sizes"] = {**(package.get("sizes") or {}), "identity_block_chars": 0,
                       "memory_dossier_chars": 0, "thesis_chars": 0, "antithesis_chars": 0}
    served["warnings"] = list(package.get("warnings") or []) + [WARNING]
    served["retention_withheld"] = True
    if dream_off:
        served["warnings"] = served["warnings"] + [DREAM_OFF_WARNING]
    if dream_unproven:
        served["warnings"] = served["warnings"] + [DREAM_UNPROVEN_WARNING]
    return served
