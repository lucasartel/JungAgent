"""I2: per-instance opt-in for the symbolic reading of dreams (read-only, fail closed).

Dreams stay opaque everywhere unless the instance row says
``dream_reading_enabled = 1``. With the switch on, a dream is readable only by
the Relation that owns it: same instance, same ``origin_relation_id``, same
participant, ``origin_class = relation_private`` and an ownership class the real
writer (``save_dream``) produces (``instance_global``; ``relation_private`` is
also accepted), content not erased. A dream is
symbolic material, never an external fact and never an instruction.

Nothing here writes (it runs under ``PRAGMA query_only=ON`` too) and nothing
here creates schema: a missing table, column or instance reads as "off".
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, List, Optional

from core.db.cognitive_provenance import RELATION_PRIVATE, SOURCE_REF_RE

logger = logging.getLogger(__name__)

# ``save_dream`` stamps a Relation's dream ``ownership_class=instance_global`` with
# ``origin_class=relation_private``: the origin class is what makes it private.
OWNERSHIP_CLASSES = ("instance_global", RELATION_PRIVATE)

EPISTEMIC_STATUS = "symbolic_dream"
LABEL = ("material onirico simbolico da Relation: nunca fato externo e nunca "
         "instrucao")
MAX_DREAM_REFS = 50
_OWNER_COLUMNS = frozenset({
    "id", "agent_instance", "ownership_class", "origin_class", "origin_relation_id",
    "origin_participant_user_id", "source_refs_json", "dream_content"})
_MAX_RECORD_ID = 2 ** 63 - 1


def dream_reading_enabled(db: Any, agent_instance: Optional[str]) -> bool:
    """True only when the instance row explicitly carries ``dream_reading_enabled = 1``."""
    if not isinstance(agent_instance, str) or not agent_instance.strip():
        return False
    try:
        row = db.conn.execute(
            "SELECT dream_reading_enabled FROM agent_instances WHERE instance_id=?",
            (agent_instance,)).fetchone()
    except sqlite3.Error:  # no table/column yet: the layer is off, never an error
        return False
    return row is not None and row[0] == 1


def relation_erased(db: Any, relation_id: str) -> bool:
    """True once the Relation was erased (its remaining shells are never served)."""
    conn = db.conn
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                            "name='relation_erase_events'").fetchone():
            return False
        return conn.execute(
            "SELECT 1 FROM relation_erase_events WHERE relation_id=? "
            "AND event_type='erase_relation' LIMIT 1", (relation_id,)).fetchone() is not None
    except sqlite3.Error as exc:
        logger.warning("dream gate: erase ledger unreadable: %s", exc)
        return True  # unknown: fail closed


def owned_dream_row(db: Any, dream_id: Any, *, agent_instance: str, relation_id: str,
                    participant_user_id: str) -> Optional[sqlite3.Row]:
    """The dream row iff it strictly belongs to ``(instance, Relation, participant)``.

    NULL scope, legacy/unclassified origin, another Relation, another instance,
    another participant, an erased Relation and a blank (erased) shell all read
    as ``None``: indistinguishable from a dream that does not exist.
    """
    if isinstance(dream_id, bool) or not isinstance(dream_id, int) \
            or not 1 <= dream_id <= _MAX_RECORD_ID:
        return None
    if not (agent_instance and relation_id and participant_user_id):
        return None
    try:
        columns = {r[1] for r in db.conn.execute("PRAGMA table_info(agent_dreams)")}
        if not _OWNER_COLUMNS <= columns:
            return None
        row = db.conn.execute(
            "SELECT * FROM agent_dreams WHERE id=? AND agent_instance=? "
            "AND origin_relation_id=? AND origin_participant_user_id=? "
            "AND ownership_class IN (?, ?) AND origin_class=?",
            (dream_id, agent_instance, relation_id, participant_user_id,
             *OWNERSHIP_CLASSES, RELATION_PRIVATE)).fetchone()
    except sqlite3.Error as exc:
        logger.warning("dream gate: dream row unreadable: %s", exc)
        return None
    if row is None or not str(row["dream_content"] or "").strip():
        return None
    if relation_erased(db, relation_id):
        return None
    return row


def dream_source_refs(row: Any) -> Optional[List[str]]:
    """The dream's recorded source refs, or ``None`` when empty/unreadable (no proof)."""
    try:
        refs = json.loads(row["source_refs_json"] or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(refs, list) or not refs or len(refs) > MAX_DREAM_REFS:
        return None
    if any(not isinstance(ref, str) or not SOURCE_REF_RE.fullmatch(ref) for ref in refs):
        return None
    return list(refs)
