"""Scoped, one-time identity-phase feed for admitted interiority experiences."""
from __future__ import annotations

from datetime import datetime, timezone

from core.db.db_lock import db_lock


def ensure_schema(db) -> None:
    """Idempotently create the content-free experience consumption marker."""
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        db.conn.execute("""CREATE TABLE IF NOT EXISTS interiority_loop_feed_state (
            experience_id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            consumed_at DATETIME NOT NULL
        )""")
        db.conn.commit()


def fetch_pending_for_loop(db, *, agent_instance: str, relation_id: str,
                           admin_user_id: str, limit: int = 50) -> list[dict]:
    """Read only admitted admin experiences from the verified Relation scope."""
    from engines.interiority_scope import verify_relation_claim

    relation = verify_relation_claim(
        db, participant_user_id=str(admin_user_id), instance=str(agent_instance),
        relation_id=str(relation_id),
    )
    if relation is None:
        return []
    from core.db.interiority_store import ensure_schema as ensure_interiority_schema
    ensure_interiority_schema(db)
    ensure_schema(db)
    with db_lock(db):
        rows = db.conn.execute("""SELECT e.id, e.content, e.created_at
            FROM interiority_experiences AS e
            LEFT JOIN interiority_loop_feed_state AS s
              ON s.experience_id=e.id AND s.agent_instance=e.agent_instance
            WHERE e.agent_instance=? AND e.origin_relation_id=? AND e.user_id=?
              AND e.lifecycle_state='admitted' AND s.experience_id IS NULL
            ORDER BY e.id LIMIT ?""",
            (str(agent_instance), relation, str(admin_user_id), max(1, min(int(limit), 200))),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_consumed(db, *, agent_instance: str, experience_ids: list[int]) -> None:
    """Mark fetched ids after identity succeeds; repeated calls are harmless."""
    ensure_schema(db)
    now = datetime.now(timezone.utc).isoformat()
    with db_lock(db), db.conn:
        db.conn.executemany("""INSERT OR IGNORE INTO interiority_loop_feed_state
            (experience_id, agent_instance, consumed_at) VALUES (?, ?, ?)""",
            [(int(eid), str(agent_instance), now) for eid in experience_ids])
