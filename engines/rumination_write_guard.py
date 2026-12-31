"""A2.5: revalidate rumination inputs right before derived rows are written.

Detection and synthesis call a model for seconds. While it works, an
``erase_relation``, a correction/retraction of a source experience or a consent
revocation can finish. The answer must then be dropped, never written back:
derived text that outlives its source is exactly what erasure promises against.

``RuminationWriteGuard`` snapshots the inputs of one call (the content cells of
the tension and fragments the prompt was built from) and ``still_valid`` re-reads
them. Call it INSIDE the write transaction (``db_write``), immediately before
the INSERT, so no other writer on the connection slips in between. Read-only.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional, Tuple

logger = logging.getLogger(__name__)

_FRAGMENT_CELLS = ("content", "source_quote", "context")
_TENSION_CELLS = ("pole_a_content", "pole_b_content", "tension_description")

Snapshot = Dict[Tuple[str, int], Optional[tuple]]


def _columns(conn: Any, table: str) -> Tuple[str, ...]:
    return tuple(row[1] for row in conn.execute(f"PRAGMA table_info({table})"))


def _cells(conn: Any, table: str, cells: Tuple[str, ...], ids: Iterable[int]) -> Snapshot:
    wanted = sorted({int(i) for i in ids})
    present = tuple(c for c in cells if c in _columns(conn, table))
    out: Snapshot = {(table, i): None for i in wanted}
    if not wanted or not present:
        return out
    marks = ",".join("?" for _ in wanted)
    for row in conn.execute(
            f"SELECT id, {', '.join(present)} FROM {table} WHERE id IN ({marks})", wanted):
        out[(table, int(row[0]))] = tuple(row[1:])
    return out


class RuminationWriteGuard:
    """Snapshot of a model call's inputs; ``still_valid`` says if they still stand."""

    def __init__(self, engine: Any, user_id: str, relation_id: Optional[str], *,
                 tension_id: Optional[int] = None,
                 fragment_ids: Iterable[int] = ()) -> None:
        self.engine = engine
        self.user_id = user_id
        self.relation_id = relation_id
        self.tension_id = int(tension_id) if tension_id is not None else None
        self.fragment_ids = sorted({int(i) for i in fragment_ids})
        conn = engine.db.conn
        self._before: Snapshot = {}
        if self.tension_id is not None:
            tension = _cells(conn, "rumination_tensions", _TENSION_CELLS, [self.tension_id])
            # A tension that is not stored (caller-built dict) has no row to erase.
            if tension[("rumination_tensions", self.tension_id)] is None:
                self.tension_id = None
            else:
                self._before.update(tension)
        fragments = _cells(conn, "rumination_fragments", _FRAGMENT_CELLS, self.fragment_ids)
        # Ids that never resolved to a row (stale references) are not inputs.
        self.fragment_ids = [i for i in self.fragment_ids
                             if fragments[("rumination_fragments", i)] is not None]
        self._before.update({k: v for k, v in fragments.items() if v is not None})

    def still_valid(self) -> bool:
        """Relation still eligible, inputs present, unchanged and not withheld."""
        engine = self.engine
        if self.relation_id and not engine._relation_allowed(self.user_id, self.relation_id):
            logger.warning("Rumination write dropped: Relation no longer eligible")
            return False
        conn = engine.db.conn
        now: Snapshot = {}
        if self.tension_id is not None:
            now.update(_cells(conn, "rumination_tensions", _TENSION_CELLS, [self.tension_id]))
        now.update(_cells(conn, "rumination_fragments", _FRAGMENT_CELLS, self.fragment_ids))
        if now != self._before or any(value is None for value in now.values()):
            logger.warning("Rumination write dropped: inputs erased or changed during the call")
            return False
        if self.tension_id is not None and self.tension_id in engine._withheld_ids("tensions"):
            logger.warning("Rumination write dropped: tension withheld during the call")
            return False
        if set(self.fragment_ids) & engine._withheld_ids("fragments"):
            logger.warning("Rumination write dropped: fragment withheld during the call")
            return False
        return True
