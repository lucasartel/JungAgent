"""Auditaveis agregados de cockpit e identidade para uma instancia (M2)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.db.aggregate_reasons import stable_failure_reason
from core.db.processing_queue import resolve_internal_stats_scope, resolve_stats_scope

logger = logging.getLogger(__name__)

COCKPIT_KEY = "instance_cockpit_stats"
IDENTITY_KEY = "identity_stats"
FAILURE = "cockpit_identity_aggregate_query_failed"
SCHEMA_FAILURE = "cockpit_identity_scope_column_missing"

# Predicates are constants owned by this module, never caller-provided SQL.
_COUNTS = {
    "work_pending_briefs": ("work_briefs", "status IN ('new', 'parsed', 'queued')", "origin_relation_id", False),
    "work_pending_tickets": ("work_approval_tickets", "status = 'pending'", "origin_relation_id", False),
    "work_artifacts": ("work_artifacts", "1 = 1", "origin_relation_id", False),
    # Rumination tables are created lazily. Their absence before the engine
    # starts is a valid empty state; existing tables still require scope columns.
    "rumination_fragments": ("rumination_fragments", "1 = 1", "relation_id", True),
    "rumination_open_tensions": ("rumination_tensions", "COALESCE(status, 'open') != 'resolved'", "relation_id", True),
    "rumination_insights": ("rumination_insights", "1 = 1", "relation_id", True),
    "rumination_ready_insights": ("rumination_insights", "status = 'ready'", "relation_id", True),
    "rumination_delivered_insights": ("rumination_insights", "status = 'delivered'", "relation_id", True),
    "artifact_count": ("agent_hobby_artifacts", "1 = 1", "relation_id", False),
}


def _columns(cursor, table: str) -> set[str]:
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    if cursor.fetchone() is None:
        raise LookupError(SCHEMA_FAILURE)
    return {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}


def _scope(db: Any, *, participant_user_id: Optional[str], relation_id: Optional[str], agent_instance: Optional[str]):
    return resolve_stats_scope(db, agent_instance=agent_instance, participant_user_id=participant_user_id, relation_id=relation_id)


def _envelope(db: Any, aggregate_key: str, *, participant_user_id=None, relation_id=None, agent_instance=None, internal=False, bound_instance=None) -> Dict[str, Any]:
    try:
        if internal:
            scope = resolve_internal_stats_scope(db, bound_instance=bound_instance)
        else:
            scope = _scope(db, participant_user_id=participant_user_id, relation_id=relation_id, agent_instance=agent_instance)
        cursor = db.conn.cursor()
        metrics: Dict[str, Any] = {}
        if aggregate_key == IDENTITY_KEY:
            metrics = _identity_metrics(cursor, scope.agent_instance, scope.level, scope.relation_id)
        else:
            for key, (table, predicate, relation_column, lazy) in _COUNTS.items():
                cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
                if cursor.fetchone() is None:
                    if lazy:
                        metrics[key] = 0
                        continue
                    raise LookupError(SCHEMA_FAILURE)
                cols = _columns(cursor, table)
                if "agent_instance" not in cols:
                    raise LookupError(SCHEMA_FAILURE)
                where = ["agent_instance = :instance"]
                params: Dict[str, Any] = {"instance": scope.agent_instance}
                if "origin_class" in cols:
                    where.append("COALESCE(origin_class, '') != 'legacy_unscoped'")
                if scope.level == "relation":
                    if relation_column not in cols:
                        raise LookupError(SCHEMA_FAILURE)
                    where.append(f"{relation_column} = :relation")
                    params["relation"] = scope.relation_id
                if scope.level != "relation" and "user_id" in cols:
                    where.append("user_id = :admin")
                    params["admin"] = _trusted_admin()
                where.append(predicate)
                cursor.execute(f"SELECT COUNT(*) FROM {table} WHERE {' AND '.join(where)}", params)
                metrics[key] = int(cursor.fetchone()[0])
        return {
            "available": True, "aggregate_key": aggregate_key,
            "agent_instance": scope.agent_instance,
            "scope": "relation" if scope.level == "relation" else "instance",
            "relation_id": scope.relation_id if scope.level == "relation" else None,
            "counts": metrics, "legacy_unscoped": None, "text_free": True,
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as exc:
        default = SCHEMA_FAILURE if isinstance(exc, LookupError) else FAILURE
        reason = stable_failure_reason(exc, default)
        logger.warning("cockpit_identity_aggregate_unavailable reason=%s error=%s", reason, type(exc).__name__)
        return {"available": False, "aggregate_key": aggregate_key, "agent_instance": None,
                "scope": "refused", "counts": {}, "legacy_unscoped": None,
                "text_free": True, "reason": reason,
                "captured_at": datetime.now(timezone.utc).isoformat()}


def _trusted_admin() -> str:
    from instance_config import ADMIN_USER_ID
    return str(ADMIN_USER_ID)


def _identity_metrics(cursor, instance: str, level: str, relation_id: Optional[str]) -> Dict[str, Any]:
    specs = {
        "nuclear_count": ("agent_identity_core", "COUNT(*)", "is_current = 1"),
        "nuclear_avg_certainty": ("agent_identity_core", "AVG(certainty)", "is_current = 1"),
        "nuclear_avg_stability": ("agent_identity_core", "AVG(stability_score)", "is_current = 1"),
        "contradictions_active": ("agent_identity_contradictions", "COUNT(*)", "status IN ('unresolved', 'integrating')"),
        "contradictions_avg_tension": ("agent_identity_contradictions", "AVG(tension_level)", "status IN ('unresolved', 'integrating')"),
        "narrative_chapters_total": ("agent_narrative_chapters", "COUNT(*)", "1 = 1"),
        "relational_identities": ("agent_relational_identity", "COUNT(*)", "is_current = 1"),
    }
    out: Dict[str, Any] = {}
    for key, (table, fn, predicate) in specs.items():
        cols = _columns(cursor, table)
        if "agent_instance" not in cols:
            raise LookupError(SCHEMA_FAILURE)
        where = ["agent_instance = ?", predicate]
        params: list[Any] = [instance]
        if "origin_class" in cols:
            where.append("COALESCE(origin_class, '') != 'legacy_unscoped'")
        if level == "relation":
            if "origin_relation_id" not in cols:
                raise LookupError(SCHEMA_FAILURE)
            where.append("origin_relation_id = ?")
            params.append(relation_id)
        cursor.execute(f"SELECT {fn} FROM {table} WHERE {' AND '.join(where)}", params)
        val = cursor.fetchone()[0]
        out[key] = int(val or 0) if fn == "COUNT(*)" else float(val or 0.0)
    for key, table, column, predicate, allowed in (
        ("possible_selves_by_type", "agent_possible_selves", "self_type", "status = 'active'", ("ideal", "feared", "ought", "lost")),
        ("agency_by_type", "agent_agency_memory", "agency_type", "1 = 1", ("choice", "constraint", "autonomy", "determination", "emergence")),
    ):
        cols = _columns(cursor, table)
        if "agent_instance" not in cols:
            raise LookupError(SCHEMA_FAILURE)
        where = ["agent_instance = ?", predicate]
        params = [instance]
        if "origin_class" in cols:
            where.append("COALESCE(origin_class, '') != 'legacy_unscoped'")
        if level == "relation":
            if "origin_relation_id" not in cols:
                raise LookupError(SCHEMA_FAILURE)
            where.append("origin_relation_id = ?")
            params.append(relation_id)
        labels = ", ".join("?" for _ in allowed)
        safe_label = f"CASE WHEN {column} IN ({labels}) THEN {column} ELSE 'other' END"
        cursor.execute(
            f"SELECT {safe_label}, COUNT(*) FROM {table} WHERE {' AND '.join(where)} GROUP BY 1",
            [*allowed, *params],
        )
        out[key] = {row[0]: int(row[1]) for row in cursor.fetchall()}
    return out


def internal_cockpit_stats(db: Any, *, bound_instance=None) -> Dict[str, Any]:
    """Privileged server-side cockpit aggregate; accepts only a trusted binding."""
    return _envelope(db, COCKPIT_KEY, internal=True, bound_instance=bound_instance)


def internal_identity_stats(db: Any, *, bound_instance=None) -> Dict[str, Any]:
    """Privileged server-side identity aggregate; accepts only a trusted binding."""
    return _envelope(db, IDENTITY_KEY, internal=True, bound_instance=bound_instance)


def cockpit_stats(db: Any, *, participant_user_id=None, relation_id=None, agent_instance=None) -> Dict[str, Any]:
    return _envelope(db, COCKPIT_KEY, participant_user_id=participant_user_id, relation_id=relation_id, agent_instance=agent_instance)


def identity_stats(db: Any, *, participant_user_id=None, relation_id=None, agent_instance=None) -> Dict[str, Any]:
    return _envelope(db, IDENTITY_KEY, participant_user_id=participant_user_id, relation_id=relation_id, agent_instance=agent_instance)
