"""Read the persisted circadian cycle without bootstrapping the scheduler."""

from datetime import datetime, timedelta, timezone

from consciousness_loop import LOOP_TIMEZONE, PHASES


def list_cycle_instances(db, *, org_id):
    """List the instances explicitly assigned to an organization."""
    if not org_id:
        return []
    rows = db.conn.execute(
        """
        SELECT instance_id, display_name, status FROM agent_instances
        WHERE org_id = ? ORDER BY display_name, instance_id
        """,
        (org_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def read_instance_cycle(db, instance_id, *, org_id, is_master, now=None):
    """Read only operational fields from one authorized instance in one snapshot."""
    if not is_master and not org_id:
        return None
    rows = db.conn.execute(
        """
        WITH selected AS (
            SELECT instance_id, display_name, status FROM agent_instances
            WHERE instance_id = ? AND (? OR org_id = ?)
        ),
        ranked AS (
            SELECT r.phase, r.cycle_id, r.completed_at, r.created_at,
                   CASE
                       WHEN r.status = 'success' AND json_valid(r.metrics_json)
                       THEN CASE WHEN json_extract(r.metrics_json, '$.phase_placeholder') = 1
                                 THEN 'placeholder' ELSE r.status END
                       ELSE r.status
                   END AS status,
                   ROW_NUMBER() OVER (PARTITION BY r.phase ORDER BY r.id DESC) AS rank
            FROM consciousness_loop_phase_results r
            JOIN selected i ON r.agent_instance = i.instance_id
        )
        SELECT i.instance_id, i.display_name, i.status AS instance_status,
               s.status AS loop_status, s.cycle_id, s.current_phase, s.next_phase,
               s.phase_deadline_at, s.updated_at, s.last_cycle_completed_at,
               r.phase AS result_phase, r.status AS result_status,
               r.cycle_id AS result_cycle_id, r.completed_at, r.created_at
        FROM selected i
        LEFT JOIN consciousness_loop_state s ON s.agent_instance = i.instance_id
        LEFT JOIN ranked r ON r.rank = 1
        """,
        (instance_id, is_master, org_id),
    ).fetchall()
    if not rows:
        return None

    first = rows[0]
    results = {row["result_phase"]: row for row in rows}
    current_time = now or datetime.now(LOOP_TIMEZONE)
    next_phase_at = _parse_time(first["phase_deadline_at"])

    return {
        "instance_id": first["instance_id"],
        "display_name": first["display_name"],
        "instance_status": first["instance_status"],
        "loop_status": first["loop_status"],
        "cycle_id": first["cycle_id"],
        "current_phase": first["current_phase"],
        "next_phase": first["next_phase"],
        "phase_deadline_at": _format_time(next_phase_at),
        "updated_at": _format_time(_parse_time(first["updated_at"])),
        "last_cycle_completed_at": _format_time(_parse_time(first["last_cycle_completed_at"])),
        "overdue": (
            first["instance_status"] == "active"
            and next_phase_at is not None
            and current_time >= next_phase_at + timedelta(minutes=5)
        ),
        "phases": [_phase_result(phase.key, results.get(phase.key)) for phase in PHASES],
    }


def _parse_time(value, *, naive_timezone=LOOP_TIMEZONE):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=naive_timezone)
    return parsed.astimezone(LOOP_TIMEZONE)


def _format_time(value):
    return value.strftime("%d/%m/%Y %H:%M UTC%z") if value else None


def _phase_result(key, row):
    recorded_at = None
    if row:
        recorded_at = _parse_time(row["completed_at"]) or _parse_time(
            row["created_at"], naive_timezone=timezone.utc
        )
    return {
        "phase": key,
        "status": row["result_status"] if row else None,
        "cycle_id": row["result_cycle_id"] if row else None,
        "recorded_at": _format_time(recorded_at),
    }
