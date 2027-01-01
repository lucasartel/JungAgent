"""Dream-free selection for the REAL identity builder (I2, ``allow_dreams=False``).

In ``conversation.compose`` the only dream material that may reach the
``identity_block`` is the one delivered by ``engines/dream_delivery.py``. The
builder's own readers of derived states (will state, meta reading, rumination
insight) must therefore serve only rows whose lineage is PROVEN to be free of
any dream, with the same rules ``will.state`` and ``identity.read`` apply:

* will state: explicit ``has_dream == 0``, complete producer lineage, every
  source proven for the Relation and none of them a dream;
* meta reading: ``CLEAN`` own lineage with no verified dream id behind it;
* rumination insight: its transitive sources prove to real conversations only.

Anything else (legacy rows, unproven sources, any dream, a lookup error) is
skipped so the reader falls back to the next older clean row, or to nothing.
Read-only; the default builder path (``allow_dreams=True``) never calls this.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict

from core.db.phase_source_lineage import trace_phase_sources
from engines.identity_meta_lineage import CLEAN, meta_lineage_detail
from engines.will_state_read import _lineage_refs

logger = logging.getLogger(__name__)

MAX_SCAN = 50  # newest rows examined when the newest one is not dream-free
_ERRORS = (sqlite3.Error, TypeError, ValueError, OverflowError)


def _clean(trace: Any) -> bool:
    return bool(trace.proven and not trace.dream and not trace.dream_lineage)


def will_is_dream_free(db: Any, summary: Any, *, agent_instance: str,
                       relation_id: str, participant_user_id: str) -> bool:
    if not (agent_instance and relation_id and participant_user_id):
        return False
    if not isinstance(summary, dict):
        return False
    flag = summary.get("has_dream")
    if type(flag) is not int or flag != 0:
        return False
    refs = _lineage_refs(summary)
    if refs is None or any(ref.startswith("dream#") for ref in refs):
        return False
    try:
        return _clean(trace_phase_sources(
            db, refs, agent_instance=agent_instance, relation_id=relation_id,
            participant_user_id=participant_user_id))
    except _ERRORS as exc:
        logger.warning("identity builder will lineage unverifiable: %s", exc)
        return False


def meta_is_dream_free(db: Any, scope: Dict[str, str], number: Any) -> bool:
    try:
        verdict, dream_ids = meta_lineage_detail(db, scope, int(number))
    except _ERRORS as exc:
        logger.warning("identity builder meta lineage unverifiable: %s", exc)
        return False
    return verdict == CLEAN and not dream_ids


def insight_is_dream_free(db: Any, scope: Dict[str, str], number: Any) -> bool:
    try:
        return _clean(trace_phase_sources(
            db, [f"rumination_insight#{int(number)}"], **scope))
    except _ERRORS as exc:
        logger.warning("identity builder insight lineage unverifiable: %s", exc)
        return False
