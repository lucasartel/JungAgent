"""Read the persisted circadian cycle without bootstrapping the scheduler."""

from datetime import datetime, timedelta, timezone

from consciousness_loop import LOOP_TIMEZONE, PHASES

# Explicit allowlist matching ConsciousnessLoopManager._classify_phase_exception.
ALLOWED_FAILURE_CATEGORIES = frozenset({
    "fatal_code",
    "configuration",
    "recoverable_external",
    "data_or_parse",
    "unknown",
})

# Latest-result status -> how the phase ended inside the active cycle.
_CYCLE_OUTCOMES = {
    "success": "done", "completed": "done", "satisfied_by_will": "done",
    "partial_success": "partial", "failed": "failed", "skipped": "skipped",
    "placeholder": "placeholder",
}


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
    summary = _read_cycle_summary(db, selected_id, include_legacy=_is_default_instance(selected_id))
    current_time = now or datetime.now(LOOP_TIMEZONE)
    next_phase_at = _parse_time(first["phase_deadline_at"])
    overdue = (
        first["instance_status"] == "active"
        and next_phase_at is not None
        and current_time >= next_phase_at + timedelta(minutes=5)
    )
    phases = [
        {
            **_phase_result(phase.key, results.get(phase.key), failures.get(phase.key)),
            "situation": _situation(
                phase.key, results.get(phase.key), cycle_id=first["cycle_id"],
                current_phase=first["current_phase"], overdue=overdue,
            ),
        }
        for phase in PHASES
    ]
    outcomes = [(phase["situation"] or {}).get("outcome") for phase in phases]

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
        "overdue": overdue,
        "phases": phases,
        "completed_in_cycle": sum(outcome in ("done", "partial") for outcome in outcomes),
        "failed_in_cycle": outcomes.count("failed"),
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


def _is_default_instance(instance_id):
    import instance_config

    default_instance = str(getattr(instance_config, "AGENT_INSTANCE", "") or "").strip()
    return bool(instance_id and default_instance and str(instance_id).strip() == default_instance)


def _safe_category(value):
    text = str(value or "").strip()
    if text in ALLOWED_FAILURE_CATEGORIES:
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


def _read_cycle_summary(db, instance_id, *, include_legacy=False):
    """Read strictly text-free operational counts and timestamps for one instance.

    Missing tables or required columns remain ``None`` (unavailable) rather than
    being coerced to ``0``. Legacy ``agent_instance IS NULL`` rows are included
    only for the configured default instance.
    """
    summary = {
        "dreams_total": None,
        "last_dream_at": None,
        "fragments_total": None,
        "fragments_unprocessed": None,
        "tensions_total": None,
        "tensions_open": None,
        "tensions_maturing": None,
        "tensions_ready": None,
        "insights_total": None,
        "insights_ready": None,
        "insights_delivered": None,
        "last_insight_at": None,
        "mcp_experiences": _read_mcp_experience_counts(db, instance_id),
    }
    where_clause = (
        "(agent_instance = ? OR agent_instance IS NULL)"
        if include_legacy
        else "agent_instance = ?"
    )

    dream_cols = _table_columns(db, "agent_dreams")
    if "agent_instance" in dream_cols:
        last_expr = "MAX(created_at)" if "created_at" in dream_cols else "NULL"
        row = db.conn.execute(
            f"""
            SELECT COUNT(*) AS total, {last_expr} AS last_at
            FROM agent_dreams
            WHERE {where_clause}
            """,
            (instance_id,),
        ).fetchone()
        summary["dreams_total"] = int(row["total"] or 0)
        if "created_at" in dream_cols:
            summary["last_dream_at"] = _format_time(
                _parse_time(row["last_at"], naive_timezone=timezone.utc)
            )

    frag_cols = _table_columns(db, "rumination_fragments")
    if "agent_instance" in frag_cols:
        has_processed = "processed" in frag_cols
        unproc_expr = (
            "COALESCE(SUM(CASE WHEN processed = 0 THEN 1 ELSE 0 END), 0)"
            if has_processed
            else "NULL"
        )
        row = db.conn.execute(
            f"""
            SELECT COUNT(*) AS total, {unproc_expr} AS unprocessed
            FROM rumination_fragments
            WHERE {where_clause}
            """,
            (instance_id,),
        ).fetchone()
        summary["fragments_total"] = int(row["total"] or 0)
        if has_processed:
            summary["fragments_unprocessed"] = int(row["unprocessed"] or 0)

    tension_cols = _table_columns(db, "rumination_tensions")
    if "agent_instance" in tension_cols:
        has_status = "status" in tension_cols
        if has_status:
            row = db.conn.execute(
                f"""
                SELECT COUNT(*) AS total,
                       COALESCE(SUM(CASE WHEN status = 'open' THEN 1 ELSE 0 END), 0) AS open_count,
                       COALESCE(SUM(CASE WHEN status = 'maturing' THEN 1 ELSE 0 END), 0) AS maturing_count,
                       COALESCE(SUM(CASE WHEN status = 'ready_for_synthesis' THEN 1 ELSE 0 END), 0) AS ready_count
                FROM rumination_tensions
                WHERE {where_clause}
                """,
                (instance_id,),
            ).fetchone()
            summary["tensions_total"] = int(row["total"] or 0)
            summary["tensions_open"] = int(row["open_count"] or 0)
            summary["tensions_maturing"] = int(row["maturing_count"] or 0)
            summary["tensions_ready"] = int(row["ready_count"] or 0)
        else:
            row = db.conn.execute(
                f"SELECT COUNT(*) AS total FROM rumination_tensions WHERE {where_clause}",
                (instance_id,),
            ).fetchone()
            summary["tensions_total"] = int(row["total"] or 0)

    insight_cols = _table_columns(db, "rumination_insights")
    if "agent_instance" in insight_cols:
        has_status = "status" in insight_cols
        has_crystallized = "crystallized_at" in insight_cols
        ready_expr = (
            "COALESCE(SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END), 0)"
            if has_status
            else "NULL"
        )
        delivered_expr = (
            "COALESCE(SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END), 0)"
            if has_status
            else "NULL"
        )
        last_expr = "MAX(crystallized_at)" if has_crystallized else "NULL"
        row = db.conn.execute(
            f"""
            SELECT COUNT(*) AS total,
                   {ready_expr} AS ready_count,
                   {delivered_expr} AS delivered_count,
                   {last_expr} AS last_at
            FROM rumination_insights
            WHERE {where_clause}
            """,
            (instance_id,),
        ).fetchone()
        summary["insights_total"] = int(row["total"] or 0)
        if has_status:
            summary["insights_ready"] = int(row["ready_count"] or 0)
            summary["insights_delivered"] = int(row["delivered_count"] or 0)
        if has_crystallized:
            summary["last_insight_at"] = _format_time(
                _parse_time(row["last_at"], naive_timezone=timezone.utc)
            )

    return summary


def _read_mcp_experience_counts(db, instance_id):
    """Integers only: admitted MCP experiences of the loop's own Relation, by state.

    The Relation is the one the identity phase itself bound as owner of its last
    result (verified again by ``reconciled_counts``); no other Relation of the
    instance contributes. ``None`` (unavailable) when it cannot be established.
    """
    columns = _table_columns(db, "consciousness_loop_phase_results")
    if not {"source_owner_relation", "source_owner_participant"} <= columns:
        return None
    owner = db.conn.execute(
        """
        SELECT source_owner_relation, source_owner_participant
        FROM consciousness_loop_phase_results
        WHERE agent_instance = ? AND phase = 'identity'
          AND source_owner_relation IS NOT NULL AND source_owner_participant IS NOT NULL
        ORDER BY id DESC LIMIT 1
        """,
        (instance_id,),
    ).fetchone()
    if owner is None:
        return None
    from engines.interiority_assimilation import reconciled_counts

    return reconciled_counts(
        db, agent_instance=instance_id, relation_id=owner["source_owner_relation"],
        participant_user_id=owner["source_owner_participant"],
    )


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


def _situation(key, row, *, cycle_id, current_phase, overdue):
    """Where one phase stands in the active cycle, apart from its latest result.

    ``window``: ``current``, ``late`` (window expired, no transition recorded),
    ``upcoming`` or ``closed``. ``outcome`` only counts a result of this cycle.
    """
    if not cycle_id:
        return None
    outcome = None
    if row and row["result_cycle_id"] == cycle_id:
        outcome = _CYCLE_OUTCOMES.get(row["result_status"], "other")
    if key == current_phase:
        return {"window": "late" if overdue else "current", "outcome": outcome or "no_result"}
    order = [phase.key for phase in PHASES]
    if outcome is None and current_phase in order and order.index(key) > order.index(current_phase):
        return {"window": "upcoming", "outcome": None}
    return {"window": "closed", "outcome": outcome or "no_result"}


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
