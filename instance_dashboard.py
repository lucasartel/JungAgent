"""Read models for the installable JungAgent instance cockpit."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from instance_settings import get_instance_settings_service
from instance_config import ADMIN_USER_ID, AGENT_INSTANCE, instance_summary
from instance_setup import build_instance_setup_payload


def _row_to_dict(row) -> Optional[Dict[str, Any]]:
    return dict(row) if row else None


def _fetch_one(db, query: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    cursor = db.conn.cursor()
    cursor.execute(query, params)
    return _row_to_dict(cursor.fetchone())


def _fetch_all(db, query: str, params: tuple = ()) -> List[Dict[str, Any]]:
    cursor = db.conn.cursor()
    cursor.execute(query, params)
    return [dict(row) for row in cursor.fetchall()]


def _legacy_artifact_filter(db) -> str:
    cursor = db.conn.cursor()
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(agent_hobby_artifacts)")}
    return " AND COALESCE(origin_class, '') != 'legacy_unscoped'" if "origin_class" in columns else ""


def _cockpit_aggregate(db):
    from core.db.cockpit_identity_aggregates import internal_cockpit_stats
    return internal_cockpit_stats(db, bound_instance=getattr(db, "agent_instance", None))


def _truncate(value: str | None, limit: int = 260) -> str:
    cleaned = " ".join((value or "").strip().split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3].rstrip(" ,.;:") + "..."


def _json_dict(raw_value: str | None) -> Dict[str, Any]:
    if not raw_value:
        return {}
    try:
        value = json.loads(raw_value)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _json_list(raw_value: str | None) -> List[Any]:
    if not raw_value:
        return []
    try:
        value = json.loads(raw_value)
        return value if isinstance(value, list) else []
    except Exception:
        return []


def _safe_world_state() -> Dict[str, Any]:
    instance_slug = re.sub(r"[^a-zA-Z0-9_.-]+", "_", AGENT_INSTANCE).strip("._") or "instance"
    cache_candidates = [
        os.path.join("data", f"world_state_cache.{instance_slug}.json"),
        f"world_state_cache.{instance_slug}.json",
        os.path.join("data", "world_state_cache.json"),
        "world_state_cache.json",
    ]
    for cache_path in cache_candidates:
        try:
            with open(cache_path, "r", encoding="utf-8") as handle:
                cached = json.load(handle) or {}
            cached_instance = cached.get("agent_instance")
            if cached and (not cached_instance or cached_instance == AGENT_INSTANCE):
                return cached
        except Exception:
            pass

    try:
        from world_consciousness import world_consciousness

        return world_consciousness.get_world_state(False) or {}
    except Exception:
        return {}


def get_latest_loop_state(db) -> Optional[Dict[str, Any]]:
    return _fetch_one(
        db,
        """
        SELECT agent_instance, status, cycle_id, loop_mode, current_phase, next_phase,
               phase_started_at, phase_deadline_at, last_completed_phase,
               last_cycle_completed_at, updated_at, notes
        FROM consciousness_loop_state
        WHERE agent_instance = ?
        """,
        (AGENT_INSTANCE,),
    )


def get_latest_artifacts(db, limit: int = 12, aggregate=None) -> List[Dict[str, Any]]:
    try:
        aggregate = aggregate or _cockpit_aggregate(db)
        instance = aggregate.get("agent_instance")
        if not aggregate.get("available") or not instance:
            return []
        legacy_clause = _legacy_artifact_filter(db)
        return _fetch_all(
            db,
            f"""
        SELECT id, user_id, cycle_id, title, summary, image_prompt, image_url,
               provider, status, critique_summary, evaluation_model, created_at
        FROM agent_hobby_artifacts
        WHERE user_id = ? AND agent_instance = ?{legacy_clause}
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (ADMIN_USER_ID, instance, limit),
        )
    except Exception as exc:
        from core.db.aggregate_reasons import stable_failure_reason
        reason = stable_failure_reason(exc, "cockpit_identity_aggregate_query_failed")
        import logging
        logging.getLogger(__name__).warning("cockpit_artifact_read_unavailable reason=%s error=%s", reason, type(exc).__name__)
        return []


def get_latest_artifact(db, aggregate=None) -> Optional[Dict[str, Any]]:
    artifacts = get_latest_artifacts(db, limit=1, aggregate=aggregate)
    return artifacts[0] if artifacts else None


def get_art_dashboard_payload(db) -> Dict[str, Any]:
    world_state = _safe_world_state()
    aggregate = _cockpit_aggregate(db)
    artifacts = get_latest_artifacts(db, limit=18, aggregate=aggregate)
    latest = artifacts[0] if artifacts else None
    try:
        if not aggregate.get("available") or not aggregate.get("agent_instance"):
            raise ValueError("cockpit_identity_aggregate_query_failed")
        legacy_clause = _legacy_artifact_filter(db)
        provider_counts = _fetch_all(
        db,
        f"""
        SELECT COALESCE(provider, 'unknown') AS provider, COUNT(*) AS count
        FROM agent_hobby_artifacts
        WHERE user_id = ? AND agent_instance = ?{legacy_clause}
        GROUP BY COALESCE(provider, 'unknown')
        ORDER BY count DESC
        """,
        (ADMIN_USER_ID, aggregate["agent_instance"]),
        )
        status_counts = _fetch_all(
        db,
        f"""
        SELECT COALESCE(status, 'unknown') AS status, COUNT(*) AS count
        FROM agent_hobby_artifacts
        WHERE user_id = ? AND agent_instance = ?{legacy_clause}
        GROUP BY COALESCE(status, 'unknown')
        ORDER BY count DESC
        """,
        (ADMIN_USER_ID, aggregate["agent_instance"]),
        )
    except Exception as exc:
        from core.db.aggregate_reasons import stable_failure_reason
        reason = stable_failure_reason(exc, "cockpit_identity_aggregate_query_failed")
        import logging
        logging.getLogger(__name__).warning("cockpit_artifact_breakdown_unavailable reason=%s error=%s", reason, type(exc).__name__)
        provider_counts = status_counts = []
    loop_state = get_latest_loop_state(db) or {}

    return {
        "summary": instance_summary(),
        "admin_user_id": ADMIN_USER_ID,
        "latest_artifact": latest,
        "artifacts": artifacts,
        "artifact_count": aggregate.get("counts", {}).get("artifact_count", 0),
        "cockpit_aggregate": aggregate,
        "provider_counts": provider_counts,
        "status_counts": status_counts,
        "hobby_seeds": (world_state.get("hobby_seeds") or [])[:6],
        "world_atmosphere": world_state.get("atmosphere") or world_state.get("formatted_admin_summary"),
        "cycle_id": loop_state.get("cycle_id") or datetime.utcnow().strftime("%Y-%m-%d"),
    }


def get_latest_rumination_delivery_snapshot(db, aggregate=None) -> Dict[str, Any]:
    latest_phase = _fetch_one(
        db,
        """
        SELECT phase, status, output_summary, warnings_json, errors_json, metrics_json, raw_result_json, created_at
        FROM consciousness_loop_phase_results
        WHERE agent_instance = ? AND phase IN ('rumination_intro', 'rumination_extro')
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (AGENT_INSTANCE,),
    ) or {}
    metrics = _json_dict(latest_phase.get("metrics_json"))
    raw_result = _json_dict(latest_phase.get("raw_result_json"))
    warnings = _json_list(latest_phase.get("warnings_json"))
    errors = _json_list(latest_phase.get("errors_json"))
    rumination_raw = raw_result.get("rumination") or {}
    relief_state = rumination_raw.get("delivery_relief_state") or {}

    delivered_id = int(metrics.get("delivered_insight_id") or 0)
    aggregate = aggregate or _cockpit_aggregate(db)
    counts = aggregate.get("counts", {})
    ready_insights = counts.get("rumination_ready_insights", 0)
    delivered_total = counts.get("rumination_delivered_insights", 0)

    if delivered_id:
        headline = f"Latest rumination delivery reached the admin as insight {delivered_id}."
    elif ready_insights:
        headline = f"{ready_insights} ruminative insight(s) are ready, but delivery is waiting for timing or cooldown."
    elif latest_phase:
        headline = "Latest rumination pass did not produce an external delivery."
    else:
        headline = "No rumination delivery cycle has been recorded yet."

    return {
        "headline": headline,
        "phase": latest_phase.get("phase") or "-",
        "status": latest_phase.get("status") or "-",
        "created_at": latest_phase.get("created_at"),
        "ready_insights": ready_insights,
        "delivered_total": delivered_total,
        "last_delivered_id": delivered_id,
        "delivery_suppressed": bool(metrics.get("delivery_suppressed")),
        "warnings": warnings,
        "errors": errors,
        "expressar_pressure_after_relief": relief_state.get("expressar_pressure"),
        "aggregate": aggregate,
    }


def get_latest_loop_failure_snapshot(db) -> Dict[str, Any]:
    latest_failure = _fetch_one(
        db,
        """
        SELECT id, phase, status, output_summary, warnings_json, errors_json, metrics_json, raw_result_json, created_at
        FROM consciousness_loop_phase_results
        WHERE agent_instance = ? AND status = 'failed'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (AGENT_INSTANCE,),
    ) or {}
    if not latest_failure:
        return {
            "headline": "No loop phase failure is currently recorded.",
            "phase": "-",
            "category": "-",
            "consecutive_failures": 0,
            "needs_attention": False,
        }

    metrics = _json_dict(latest_failure.get("metrics_json"))
    raw_result = _json_dict(latest_failure.get("raw_result_json"))
    warnings = _json_list(latest_failure.get("warnings_json"))
    errors = _json_list(latest_failure.get("errors_json"))
    failure_policy = raw_result.get("failure_policy") or {}
    category = failure_policy.get("category") or metrics.get("failure_category") or "unknown"
    consecutive = int(metrics.get("consecutive_failures") or 1)
    recoverable = failure_policy.get("recoverable", True)
    if recoverable:
        headline = f"Latest failure in {latest_failure.get('phase')} is classified as {category}; retry policy may recover it."
    else:
        headline = f"Latest failure in {latest_failure.get('phase')} needs repair before retrying."

    return {
        "headline": headline,
        "phase": latest_failure.get("phase") or "-",
        "category": category,
        "consecutive_failures": consecutive,
        "created_at": latest_failure.get("created_at"),
        "recoverable": bool(recoverable),
        "needs_attention": bool(errors or not recoverable or consecutive >= 3),
        "warnings": warnings,
        "errors": errors[:3],
        "admin_action": failure_policy.get("admin_action"),
    }


def build_instance_cockpit_payload(db) -> Dict[str, Any]:
    aggregate = _cockpit_aggregate(db)
    counts = aggregate.get("counts", {})
    setup = build_instance_setup_payload(db)
    settings_service = get_instance_settings_service(db)
    loop_state = get_latest_loop_state(db)
    world_state = _safe_world_state()
    latest_artifact = get_latest_artifact(db, aggregate=aggregate)

    try:
        from will_engine import load_latest_will_state

        will_state = load_latest_will_state(db, ADMIN_USER_ID) or {}
    except Exception:
        will_state = {}

    from core.db.relation_scope import legacy_quarantine_clause

    dashboard_cursor = db.conn.cursor()
    dream_clause, dream_clause_params = legacy_quarantine_clause(
        dashboard_cursor,
        table="agent_dreams",
        relation_column="origin_relation_id",
    )
    insight_clause, insight_clause_params = legacy_quarantine_clause(
        dashboard_cursor,
        table="rumination_insights",
        relation_column="relation_id",
    )

    latest_dream = _fetch_one(
        db,
        f"""
        SELECT id, symbolic_theme, extracted_insight, dream_content, image_url, status, created_at
        FROM agent_dreams
        WHERE user_id = ?{dream_clause}
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (ADMIN_USER_ID, *dream_clause_params),
    )

    latest_insight = _fetch_one(
        db,
        f"""
        SELECT id, symbol_content, question_content, full_message, status, crystallized_at
        FROM rumination_insights
        WHERE user_id = ?{insight_clause}
        ORDER BY crystallized_at DESC, id DESC
        LIMIT 1
        """,
        (ADMIN_USER_ID, *insight_clause_params),
    )

    work_snapshot = {
        "pending_briefs": counts.get("work_pending_briefs", 0),
        "pending_tickets": counts.get("work_pending_tickets", 0),
        "artifacts": counts.get("work_artifacts", 0),
    }

    rumination_snapshot = {
        "fragments": counts.get("rumination_fragments", 0),
        "open_tensions": counts.get("rumination_open_tensions", 0),
        "insights": counts.get("rumination_insights", 0),
    }
    rumination_delivery = get_latest_rumination_delivery_snapshot(db, aggregate=aggregate)
    loop_failure = get_latest_loop_failure_snapshot(db)

    recent_events = _fetch_all(
        db,
        """
        SELECT phase, status, completed_at, trigger_source, duration_seconds
        FROM consciousness_loop_events
        WHERE agent_instance = ?
        ORDER BY COALESCE(completed_at, started_at, created_at) DESC, id DESC
        LIMIT 6
        """,
        (AGENT_INSTANCE,),
    )

    setup_checks = setup.get("checks", [])
    health_counts = {
        "ok": sum(1 for item in setup_checks if item.get("status") == "ok"),
        "warning": sum(1 for item in setup_checks if item.get("status") == "warning"),
        "error": sum(1 for item in setup_checks if item.get("status") == "error"),
    }

    psychic_summary = {
        "loop_phase": (loop_state or {}).get("current_phase") or "unknown",
        "will": will_state.get("dominant_will") or "not yet formed",
        "dream": (latest_dream or {}).get("symbolic_theme") or "no recent dream",
        "world": world_state.get("atmosphere") or "no recent world reading",
        "art": (latest_artifact or {}).get("title") or "no generated artifact",
    }

    return {
        "summary": instance_summary(),
        "setup_status": setup.get("overall_status"),
        "setup_checks": setup_checks,
        "health_counts": health_counts,
        "admin_user": setup.get("admin_user"),
        "admin_conversations": setup.get("admin_conversations", 0),
        "loop_state": loop_state,
        "will_state": will_state,
        "latest_dream": latest_dream,
        "latest_insight": latest_insight,
        "world_state": world_state,
        "latest_artifact": latest_artifact,
        "artifact_count": counts.get("artifact_count", 0),
        "cockpit_aggregate": aggregate,
        "work_snapshot": work_snapshot,
        "rumination_snapshot": rumination_snapshot,
        "rumination_delivery": rumination_delivery,
        "loop_failure": loop_failure,
        "recent_events": recent_events,
        "psychic_summary": psychic_summary,
        "admin_user_id": ADMIN_USER_ID,
        "settings_sections": settings_service.build_sections(),
        "short": _truncate,
    }
