"""A3: which earlier insights the novelty check may read, and their origin.

Invariant: no phase may report complete, available sources after the novelty
check read an insight whose origin is not registered in that phase's lineage.
So inside a Relation only insights whose whole ancestry verifies are read, and
each one is returned with its ``rumination_insight#id``. An insight built on a
dream is read only where dream reading is enabled for the instance, and never
by ``rumination_extro``. Insights without complete lineage are left out: a
weaker novelty baseline is preferred to an unverifiable one.

The Relation-less admin history cannot be verified at all; what is read there
is named as untracked, which keeps the phase incomplete.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, List, Optional, Set, Tuple

from core.db.phase_source_lineage import trace_phase_sources
from engines.rumination_experience_retention import SCOPE_BLOCKED

WINDOW_DAYS = 14
MAX_COMPARED = 5
MAX_EXAMINED = 25
UNTRACKED_HISTORY = "rumination_insight_history"


def previous_insights(engine: Any, user_id: str, relation_id: Optional[str]
                      ) -> Tuple[List[str], List[str], Set[str]]:
    """``(messages, refs, untracked)`` of the insights a novelty check compares with."""
    resolved, clause, params = engine._relation_scope("rumination_insights", user_id, relation_id)
    # A2.5: um insight retratado nunca e enviado como termo de comparacao.
    held_sql, held_params = engine._withheld_exclusion("insights")
    rows = engine.db.conn.execute(
        f"SELECT id, full_message FROM rumination_insights "
        f"WHERE user_id = ?{clause}{held_sql} AND crystallized_at > ? "
        f"ORDER BY crystallized_at DESC, id DESC LIMIT {MAX_EXAMINED}",
        (user_id, *params, *held_params,
         (datetime.now() - timedelta(days=WINDOW_DAYS)).isoformat())).fetchall()

    instance = engine._agent_instance()
    scoped = bool(resolved and instance)
    in_extro = getattr(engine, "_retention_scope", None) == SCOPE_BLOCKED
    messages: List[str] = []
    refs: List[str] = []
    for row in rows:
        ref = f"rumination_insight#{int(row[0])}"
        if scoped:
            trace = trace_phase_sources(
                engine.db, [ref], agent_instance=instance, relation_id=str(resolved),
                participant_user_id=str(user_id))
            if not trace.proven or (trace.dream_lineage and in_extro):
                continue
            refs.append(ref)
        elif trace_phase_sources(engine.db, [ref]).dream:
            continue
        messages.append(str(row[1] or ""))
        if len(messages) >= MAX_COMPARED:
            break
    return messages, refs, ({UNTRACKED_HISTORY} if messages and not scoped else set())
