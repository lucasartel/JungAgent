"""Read the persisted circadian cycle without bootstrapping the scheduler."""

import re
from datetime import datetime, timedelta, timezone

from consciousness_loop import LOOP_TIMEZONE, PHASES

_SAFE_CATEGORY_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")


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
    selected_id = first["instance_id"]
    results = {row["result_phase"]: row for row in rows}
    failures = _read_last_failures(db, selected_id)
    summary = _read_cycle_summary(db, selected_id)
    current_time = now or datetime.now(LOOP_TIMEZONE)
    next_phase_at = _parse_time(first["phase_deadline_at"])

    return {
        "instance_id": selected_id,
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
        "phases": [
            _phase_result(phase.key, results.get(phase.key), failures.get(phase.key))
            for phase in PHASES
        ],
        "summary": summary,
    }


def _table_columns(db, table_name):
    exists = db.conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    if not exists:
        return set()
    return {row[1] for row in db.conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _safe_category(value):
    text = str(value or "").strip()
    if text and _SAFE_CATEGORY_RE.fullmatch(text):
        return text
    return None


def _read_last_failures(db, instance_id):
    """Read only timestamp, cycle_id and structured category of the last failure per phase."""
    rows = db.conn.execute(
        """
        WITH ranked_failures AS (
            SELECT phase, cycle_id, completed_at, created_at,
                   CASE
                       WHEN json_valid(metrics_json)
                       THEN json_extract(metrics_json, '$.failure_category')
                       ELSE NULL
                   END AS failure_category,
                   ROW_NUMBER() OVER (PARTITION BY phase ORDER BY id DESC) AS rank
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ? AND status = 'failed'
        )
        SELECT phase, cycle_id, completed_at, created_at, failure_category
        FROM ranked_failures
        WHERE rank = 1
        """,
        (instance_id,),
    ).fetchall()
    return {row["phase"]: row for row in rows}


def _read_cycle_summary(db, instance_id):
    """Read strictly text-free operational counts and timestamps for one instance."""
    summary = {
        "dreams_total": 0,
        "last_dream_at": None,
        "fragments_total": 0,
        "fragments_unprocessed": 0,
        "tensions_total": 0,
        "tensions_open": 0,
        "tensions_maturing": 0,
        "tensions_ready": 0,
        "insights_total": 0,
        "insights_ready": 0,
        "insights_delivered": 0,
        "last_insight_at": None,
    }

    dream_cols = _table_columns(db, "agent_dreams")
    if "agent_instance" in dream_cols:
        row = db.conn.execute(
            """
            SELECT COUNT(*) AS total, MAX(created_at) AS last_at
            FROM agent_dreams
            WHERE agent_instance = ?
            """,
            (instance_id,),
        ).fetchone()
        summary["dreams_total"] = int(row["total"] or 0)
        summary["last_dream_at"] = _format_time(
            _parse_time(row["last_at"], naive_timezone=timezone.utc)
        )

    frag_cols = _table_columns(db, "rumination_fragments")
    if "agent_instance" in frag_cols:
        unproc_expr = (
            "SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END)"
            if "processed" in frag_cols
            else "0"
        )
        row = db.conn.execute(
            f"""
            SELECT COUNT(*) AS total, COALESCE({unproc_expr}, 0) AS unprocessed
            FROM rumination_fragments
            WHERE agent_instance = ?
            """,
            (instance_id,),
        ).fetchone()
        summary["fragments_total"] = int(row["total"] or 0)
        summary["fragments_unprocessed"] = int(row["unprocessed"] or 0)

    tension_cols = _table_columns(db, "rumination_tensions")
    if "agent_instance" in tension_cols and "status" in tension_cols:
        row = db.conn.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END), 0) AS open_count,
                   COALESCE(SUM(CASE WHEN status = 'maturing' THEN 1 ELSE 0 END), 0) AS maturing_count,
                   COALESCE(SUM(CASE WHEN status = 'ready_for_synthesis' THEN 1 ELSE 0 END), 0) AS ready_count
            FROM rumination_tensions
            WHERE agent_instance = ?
            """,
            (instance_id,),
        ).fetchone()
        summary["tensions_total"] = int(row["total"] or 0)
        summary["tensions_open"] = int(row["open_count"] or 0)
        summary["tensions_maturing"] = int(row["maturing_count"] or 0)
        summary["tensions_ready"] = int(row["ready_count"] or 0)

    insight_cols = _table_columns(db, "rumination_insights")
    if "agent_instance" in insight_cols and "status" in insight_cols:
        last_expr = "MAX(crystallized_at)" if "crystallized_at" in insight_cols else "NULL"
        row = db.conn.execute(
            f"""
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END), 0) AS ready_count,
                   COALESCE(SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END), 0) AS delivered_count,
                   {last_expr} AS last_at
            FROM rumination_insights
            WHERE agent_instance = ?
            """,
            (instance_id,),
        ).fetchone()
        summary["insights_total"] = int(row["total"] or 0)
        summary["insights_ready"] = int(row["ready_count"] or 0)
        summary["insights_delivered"] = int(row["delivered_count"] or 0)
        summary["last_insight_at"] = _format_time(
            _parse_time(row["last_at"], naive_timezone=timezone.utc)
        )

    return summary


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


def _phase_result(key, row, failure_row=None):
    recorded_at = None
    if row:
        recorded_at = _parse_time(row["completed_at"]) or _parse_time(
            row["created_at"], naive_timezone=timezone.utc
        )
    failed_at = None
    if failure_row:
        failed_at = _parse_time(failure_row["completed_at"]) or _parse_time(
            failure_row["created_at"], naive_timezone=timezone.utc
        )
    return {
        "phase": key,
        "status": row["result_status"] if row else None,
        "cycle_id": row["result_cycle_id"] if row else None,
        "recorded_at": _format_time(recorded_at),
        "last_failed_cycle_id": failure_row["cycle_id"] if failure_row else None,
        "last_failed_at": _format_time(failed_at),
        "last_failure_category": _safe_category(failure_row["failure_category"]) if failure_row else None,
    }
