"""Prove that phase sources carry no dream lineage before a phase is disclosed.

Dream existence and content are gated by M5. Conversation and registered host
anchors are direct inputs. Rumination fragments and insights are derived, so
they only count when their stored lineage reaches nothing but conversations.
Anything missing, malformed or of another type is not proven: fail closed.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Iterable

from core.db.cognitive_provenance import SOURCE_REF_RE

logger = logging.getLogger(__name__)

_DIRECT_TYPES = frozenset({"conversation", "mcp_host"})
_MAX_LINEAGE_IDS = 500


def _fragment_ids(raw: Any) -> set[int] | None:
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(values, list) or len(values) > _MAX_LINEAGE_IDS:
        return None
    ids: set[int] = set()
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit():
            return None
        ids.add(int(value))
    return ids


def _fragments_are_conversations(cursor: sqlite3.Cursor, ids: set[int]) -> bool:
    if not ids:
        return False
    marks = ",".join("?" for _ in ids)
    rows = cursor.execute(
        f"SELECT id, source_kind FROM rumination_fragments WHERE id IN ({marks})",
        tuple(sorted(ids)),
    ).fetchall()
    return len(rows) == len(ids) and all(str(row["source_kind"] or "") == "conversation" for row in rows)


def _insight_is_conversation_derived(cursor: sqlite3.Cursor, insight_id: int) -> bool:
    row = cursor.execute(
        "SELECT source_tension_id FROM rumination_insights WHERE id=?", (insight_id,)
    ).fetchone()
    if row is None or row["source_tension_id"] is None:
        return False
    tension = cursor.execute(
        "SELECT pole_a_fragment_ids, pole_b_fragment_ids FROM rumination_tensions WHERE id=?",
        (row["source_tension_id"],),
    ).fetchone()
    if tension is None:
        return False
    first = _fragment_ids(tension["pole_a_fragment_ids"])
    second = _fragment_ids(tension["pole_b_fragment_ids"])
    if first is None or second is None:
        return False
    return _fragments_are_conversations(cursor, first | second)


def phase_sources_may_include_private_dream(db: Any, source_refs: Iterable[Any]) -> bool:
    """True unless every source is proven to descend only from conversations."""
    try:
        cursor = db.conn.cursor()
        for ref in source_refs:
            if not isinstance(ref, str) or not SOURCE_REF_RE.fullmatch(ref):
                return True
            kind, _, raw_id = ref.partition("#")
            if kind in _DIRECT_TYPES:
                continue
            if not raw_id.isdigit():
                return True
            if kind == "rumination_fragment":
                proven = _fragments_are_conversations(cursor, {int(raw_id)})
            elif kind == "rumination_insight":
                proven = _insight_is_conversation_derived(cursor, int(raw_id))
            else:
                proven = False
            if not proven:
                return True
        return False
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("phase source lineage unverifiable: %s", exc)
        return True


def phase_sources_include_dream(db: Any, source_refs: Iterable[Any]) -> bool:
    """True only when a source is a dream or provably derived from one.

    Unproven lineage is not a dream: it is withheld, not hidden.
    """
    try:
        cursor = db.conn.cursor()
        for ref in source_refs:
            if not isinstance(ref, str) or not SOURCE_REF_RE.fullmatch(ref):
                continue
            kind, _, raw_id = ref.partition("#")
            if kind == "dream":
                return True
            if kind == "rumination_fragment":
                row = cursor.execute(
                    "SELECT source_kind FROM rumination_fragments WHERE id=?", (int(raw_id),)
                ).fetchone()
                if row is not None and str(row["source_kind"] or "") == "dream":
                    return True
            elif kind == "rumination_insight":
                if _insight_has_dream_fragment(cursor, int(raw_id)):
                    return True
    except sqlite3.OperationalError:
        # A missing rumination table cannot prove dream lineage either way.
        logger.debug("dream lineage tables unavailable", exc_info=True)
    except (sqlite3.Error, TypeError, ValueError) as exc:
        logger.warning("dream lineage unverifiable: %s", exc)
    return False


def _insight_has_dream_fragment(cursor: sqlite3.Cursor, insight_id: int) -> bool:
    row = cursor.execute(
        "SELECT source_tension_id FROM rumination_insights WHERE id=?", (insight_id,)
    ).fetchone()
    if row is None or row["source_tension_id"] is None:
        return False
    tension = cursor.execute(
        "SELECT pole_a_fragment_ids, pole_b_fragment_ids FROM rumination_tensions WHERE id=?",
        (row["source_tension_id"],),
    ).fetchone()
    if tension is None:
        return False
    ids = set()
    for raw in (tension["pole_a_fragment_ids"], tension["pole_b_fragment_ids"]):
        ids |= _fragment_ids(raw) or set()
    if not ids:
        return False
    marks = ",".join("?" for _ in ids)
    return cursor.execute(
        f"SELECT 1 FROM rumination_fragments WHERE id IN ({marks}) AND source_kind='dream' LIMIT 1",
        tuple(sorted(ids)),
    ).fetchone() is not None


# Public handle for producers that must cite the fragments behind a tension.
parse_fragment_ids = _fragment_ids
