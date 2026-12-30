"""Scoped, one-time identity-phase feed for admitted interiority experiences."""
from __future__ import annotations

from datetime import datetime, timezone

from core.db.db_lock import db_lock


# Additive columns on the legacy marker. Legacy rows keep them NULL, which
# means "marked consumed, never proven assimilated" (``legacy_unverified``).
_FEED_STATE_NEW_COLUMNS = (
    ("assimilation_state", "TEXT"),
    ("derived_refs_json", "TEXT"),
    ("state_updated_at", "TEXT"),
)


def ensure_schema(db) -> None:
    """Idempotently create/extend the content-free assimilation ledgers."""
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        db.conn.execute("""CREATE TABLE IF NOT EXISTS interiority_loop_feed_state (
            experience_id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            consumed_at DATETIME NOT NULL
        )""")
        existing = {row[1] for row in db.conn.execute(
            "PRAGMA table_info(interiority_loop_feed_state)")}
        for name, ddl in _FEED_STATE_NEW_COLUMNS:
            if name not in existing:
                # The trailing ';' ends the statement for the producer-stamp scan
                # in tests/test_c12t33_erase_relation.py: this table carries no
                # Relation stamp, so the later ``relation_id`` text is unrelated.
                db.conn.execute(
                    f"ALTER TABLE interiority_loop_feed_state ADD COLUMN {name} {ddl};")
        # One row per (experience, consumer): explicit, content-free states.
        db.conn.execute("""CREATE TABLE IF NOT EXISTS interiority_assimilation_events (
            experience_id INTEGER NOT NULL,
            agent_instance TEXT NOT NULL,
            consumer TEXT NOT NULL,
            state TEXT NOT NULL,
            cycle_id TEXT,
            derived_ref TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (experience_id, agent_instance, consumer)
        )""")
        db.conn.commit()


def verified_eligible_relation(db, *, agent_instance: str, relation_id: str,
                               participant_user_id: str) -> str | None:
    """Return the Relation only when its claim is consistent AND it is eligible.

    Eligibility (active status and granted consent) is checked separately from
    ownership: a revoked or pending consent must stop the feed (fail-closed).
    """
    from core.db.relations import is_relation_eligible
    from engines.interiority_scope import verify_relation_claim

    relation = verify_relation_claim(
        db, participant_user_id=str(participant_user_id), instance=str(agent_instance),
        relation_id=str(relation_id),
    )
    if relation is None or not is_relation_eligible(db.get_agent_relation(relation)):
        return None
    return relation


def fetch_pending_for_loop(db, *, agent_instance: str, relation_id: str,
                           admin_user_id: str, limit: int = 50) -> list[dict]:
    """Read only admitted admin experiences from the verified Relation scope."""
    relation = verified_eligible_relation(
        db, agent_instance=agent_instance, relation_id=relation_id,
        participant_user_id=admin_user_id,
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
              AND e.lifecycle_state='admitted' AND e.pending_review=0
              AND s.experience_id IS NULL
            ORDER BY e.id LIMIT ?""",
            (str(agent_instance), relation, str(admin_user_id), max(1, min(int(limit), 200))),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_consumed(db, *, agent_instance: str, experience_ids: list[int]) -> None:
    """Legacy marker: hides ids from the feed WITHOUT proving assimilation.

    The identity phase no longer calls this. Rows written here keep a NULL
    ``assimilation_state`` and are reported as ``legacy_unverified``; real
    progress is recorded by ``engines.interiority_assimilation``.
    """
    ensure_schema(db)
    now = datetime.now(timezone.utc).isoformat()
    with db_lock(db), db.conn:
        db.conn.executemany("""INSERT OR IGNORE INTO interiority_loop_feed_state
            (experience_id, agent_instance, consumed_at) VALUES (?, ?, ?)""",
            [(int(eid), str(agent_instance), now) for eid in experience_ids])


def _normalize_naive_utc(raw_value: object) -> datetime | None:
    if not raw_value:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def summarize_recent_for_pressure(
    db,
    *,
    agent_instance: str,
    relation_id: str | None,
    admin_user_id: str,
    hours: int = 12,
    now: datetime | None = None,
) -> dict:
    """Read-only, content-free summary of admitted experiences in the verified Relation scope."""
    empty = {"latest_created_at": None, "recent_count": 0}
    if not relation_id:
        return empty
    with db_lock(db):
        exists = db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='interiority_experiences'"
        ).fetchone()
        if not exists:
            return empty
    from engines.interiority_scope import verify_relation_claim

    relation = verify_relation_claim(
        db,
        participant_user_id=str(admin_user_id),
        instance=str(agent_instance),
        relation_id=str(relation_id),
    )
    if relation is None:
        return empty
    ref_now = _normalize_naive_utc(now.isoformat()) if isinstance(now, datetime) else datetime.utcnow()
    cutoff_seconds = max(0, int(hours)) * 3600.0
    with db_lock(db):
        rows = db.conn.execute(
            """SELECT created_at
               FROM interiority_experiences
               WHERE agent_instance=? AND origin_relation_id=? AND user_id=?
                 AND lifecycle_state='admitted'
               ORDER BY id DESC LIMIT 200""",
            (str(agent_instance), relation, str(admin_user_id)),
        ).fetchall()
    latest: datetime | None = None
    recent_count = 0
    for row in rows:
        dt = _normalize_naive_utc(row["created_at"])
        if dt is None:
            continue
        if latest is None or dt > latest:
            latest = dt
        age_seconds = (ref_now - dt).total_seconds()
        if age_seconds <= cutoff_seconds:
            recent_count += 1
    return {"latest_created_at": latest, "recent_count": recent_count}
