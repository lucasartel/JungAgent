"""Retention check over the WHOLE stored ``conversation.compose`` package.

The package is stored for idempotent replay, so text composed before a consent
revocation, an erasure or a correction would otherwise be served again from the
store. Every call (first and replay) therefore:

* refuses a Relation that is no longer eligible (revoked consent, inactive);
* refuses a Relation that was erased;
* compares the correction holds seen when the package was composed with the
  holds in force now: a hold that appeared since means any derived block of the
  package (identity, memory dossier, thesis, antithesis) may carry withheld
  material, so those blocks are emptied (fail closed) and the package says so.

The package does not record which records fed it, so the check is deliberately
conservative: any new hold in the Relation or the instance withholds the stored
blocks. Nothing here writes or calls a model.
"""
from __future__ import annotations

from typing import Any, Dict, List

from core.db.derived_corrections import blocked_records, blocked_records_for_instance
from core.db.relations import require_eligible_relation

FINGERPRINT_KEY = "_retention"
DERIVED_BLOCKS = ("identity_block", "memory_dossier", "thesis")
WARNING = "retention_withheld"


def hold_fingerprint(db: Any, *, instance: str, relation: str) -> List[str]:
    """Sorted ``kind#id:state`` of every hold that touches this Relation now."""
    holds = dict(blocked_records_for_instance(db, agent_instance=instance))
    holds.update(blocked_records(db, agent_instance=instance,
                                 origin_relation_id=relation, read_only=True))
    return sorted(f"{kind}#{number}:{state}" for (kind, number), state in holds.items())


def apply_retention(db: Any, package: Dict[str, Any], *, instance: str,
                    relation: str) -> Dict[str, Any]:
    """Return the package to serve now; raises when the Relation is not eligible."""
    from engines.rumination_read import relation_erased

    try:
        require_eligible_relation(db, relation)  # revoked consent: nothing is served
    except ValueError:
        raise ValueError("relation_not_eligible") from None
    if relation_erased(db, relation):
        raise ValueError("relation_not_eligible")
    stored = package.pop(FINGERPRINT_KEY, None)
    current = hold_fingerprint(db, instance=instance, relation=relation)
    appeared = set(current) - set(stored if isinstance(stored, list) else [])
    if not appeared:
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
    return served
