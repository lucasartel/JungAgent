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

import sqlite3
from typing import Any, Dict, List, Optional

from core.db.derived_corrections import blocked_records
from core.db.dream_gate import dream_reading_enabled
from core.db.relations import require_eligible_relation
from engines.dream_read import verify_owned_pending_dream

LEGACY_KEY = "_retention"  # older stored packages carried a fingerprint; never served
DREAM_DIGEST_KEY = "_dream_digest"  # internal fingerprint for dream replay validation
# Internal proof that ``identity_block`` was built with the dream guard: the
# real identity builder adds no dream residue of its own, so the only dream text
# in the package is the one named by ``dream_id`` (fingerprint above).
DREAM_GUARD_KEY = "_dream_guard"
DREAM_GUARD_VERSION = 1
DERIVED_BLOCKS = ("identity_block", "memory_dossier", "thesis")
WARNING = "retention_withheld"
DREAM_OFF_WARNING = "dream_reading_disabled"
DREAM_WITHHELD_WARNING = "dream_withheld"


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


def redact_dream_package(package: Dict[str, Any], *, reason: str) -> Dict[str, Any]:
    """Strip derived blocks and dream metadata without mutating the input dict."""
    served = {k: v for k, v in package.items()
              if k not in (LEGACY_KEY, DREAM_DIGEST_KEY, DREAM_GUARD_KEY)}
    for name in DERIVED_BLOCKS:
        served[name] = ""
    served["antithesis"] = {}
    served["dream_id"] = None
    served["dream_delivered"] = False
    served["sizes"] = {**(package.get("sizes") or {}), "identity_block_chars": 0,
                       "memory_dossier_chars": 0, "thesis_chars": 0, "antithesis_chars": 0}
    warnings = list(package.get("warnings") or [])
    for marker in (WARNING, reason):
        if marker and marker not in warnings:
            warnings.append(marker)
    served["warnings"] = warnings
    served["retention_withheld"] = True
    return served


def _scope_has_dreams(db: Any, participant: Optional[str]) -> bool:
    """True when the participant has any dream row at all (conservative)."""
    if not participant:
        return True
    try:
        row = db.conn.execute(
            "SELECT 1 FROM agent_dreams WHERE user_id = ? LIMIT 1", (str(participant),)
        ).fetchone()
    except sqlite3.OperationalError:
        return False  # no dream table: nothing could have been composed from it
    return row is not None


def _withhold_unguarded_identity(package: Dict[str, Any]) -> Dict[str, Any]:
    """Blank only the identity text of a package that carries no dream-guard proof."""
    served = dict(package)
    served["identity_block"] = ""
    served["sizes"] = {**(package.get("sizes") or {}), "identity_block_chars": 0}
    warnings = list(package.get("warnings") or [])
    if DREAM_WITHHELD_WARNING not in warnings:
        warnings.append(DREAM_WITHHELD_WARNING)
    served["warnings"] = warnings
    return served


def _resolve_participant(db: Any, relation: str, participant: Optional[str]) -> Optional[str]:
    if participant:
        return str(participant)
    getter = getattr(db, "get_agent_relation", None)
    if callable(getter):
        row = getter(relation)
        if isinstance(row, dict) and row.get("participant_user_id"):
            return str(row["participant_user_id"])
    return None


def apply_retention(db: Any, package: Dict[str, Any], *, instance: str,
                    relation: str, participant: Optional[str] = None,
                    keep_digest: bool = False) -> Dict[str, Any]:
    """Return the package to serve now; raises when the Relation is not eligible.

    ``keep_digest`` keeps the internal dream fingerprint on a package that is
    still going to be validated again (intermediate steps); the final call
    before the client sees the package leaves it False, which strips the field.
    A package that names a ``dream_id`` without a fingerprint matching the
    current dream text is never served with the dream (fail closed). A package
    without the dream-guard proof (stored by an older build, whose identity
    builder could add an unvalidated residue) keeps its ``identity_block`` only
    when the switch is on and the participant has no dream at all.
    """
    require_serveable(db, relation)
    expected_digest = package.get(DREAM_DIGEST_KEY)
    guarded = package.get(DREAM_GUARD_KEY) == DREAM_GUARD_VERSION
    drop = (LEGACY_KEY,) if keep_digest else (LEGACY_KEY, DREAM_DIGEST_KEY, DREAM_GUARD_KEY)
    package = {k: v for k, v in package.items() if k not in drop}
    holds = bool(relation_holds(db, instance=instance, relation=relation))
    # I2: a package that carried a dream (legacy admin delivery) is not replayed
    # once the instance switched dream reading off or once the dream was purged,
    # changed or lost its verified lineage.
    has_dream = bool(package.get("dream_id") is not None or package.get("dream_delivered"))
    dream_off = has_dream and not dream_reading_enabled(db, instance)
    dream_invalid = False
    if has_dream and not dream_off and package.get("dream_id") is not None:
        if not isinstance(expected_digest, str) or not expected_digest:
            expected_digest = None
            dream_invalid = True  # historical or tampered package: no fingerprint
        owner = _resolve_participant(db, relation, participant)
        if not dream_invalid:
            dream_invalid = verify_owned_pending_dream(
                db, package["dream_id"], agent_instance=instance, relation_id=relation,
                participant_user_id=owner, expected_digest=expected_digest,
                allow_delivered=True, require_switch=True, require_recent=False,
            ) is None
    if not holds and not dream_off and not dream_invalid:
        if not guarded and package.get("identity_block"):
            # Stored before the dream guard: the text may hold a residue that no
            # validation covered. Serve it only if no dream could be in it.
            owner = _resolve_participant(db, relation, participant)
            if not dream_reading_enabled(db, instance) or _scope_has_dreams(db, owner):
                return _withhold_unguarded_identity(package)
        return package
    reason = DREAM_OFF_WARNING if dream_off else (DREAM_WITHHELD_WARNING if dream_invalid else "")
    return redact_dream_package(package, reason=reason)
