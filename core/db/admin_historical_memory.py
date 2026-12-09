"""Read-only, text-free inventory of quarantined historical cognitive rows (M2)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.db.aggregate_reasons import stable_failure_reason
from core.db.cognitive_ownership import OWNERSHIP_CONTRACTS, RELATION_PRIVATE
from core.db.processing_queue import resolve_internal_stats_scope, resolve_stats_scope

logger = logging.getLogger(__name__)
AGGREGATE_KEY = "admin_historical_memory_inventory"
FAILURE = "admin_historical_memory_inventory_query_failed"
SCHEMA_FAILURE = "admin_historical_memory_schema_unavailable"


def _columns(cursor, table: str) -> set[str]:
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    if cursor.fetchone() is None:
        return set()
    return {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}


def _tables_by_domain(cursor) -> Dict[str, list[str]]:
    result: Dict[str, list[str]] = {}
    for contract in OWNERSHIP_CONTRACTS:
        tables = []
        for store in contract.stores:
            table = store.split(":", 1)[0]
            if table.replace("_", "").isalnum() and _columns(cursor, table):
                tables.append(table)
        if tables:
            result[contract.domain] = sorted(set(tables))
    return result


def _counts(cursor, tables: Dict[str, list[str]], instance: str, *, relation_id=None):
    report = {}
    targets = {contract.domain: contract.target_class for contract in OWNERSHIP_CONTRACTS}
    for domain, names in tables.items():
        for table in names:
            cols = _columns(cursor, table)
            if "agent_instance" not in cols:
                if table == "conversations":
                    raise LookupError(f"{SCHEMA_FAILURE}:{table}")
                if relation_id:
                    # A participant cannot attribute rows from a schema with
                    # no instance key; leave it hidden from that interface.
                    report.setdefault(domain, {})[table] = {
                        "instance_scoped": 0,
                        "instance_legacy_unscoped": None,
                        "unscoped_without_instance_quarantined": None,
                    }
                    continue
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                quarantined = int(cursor.fetchone()[0] or 0)
                report.setdefault(domain, {})[table] = {
                    "instance_scoped": 0,
                    "instance_legacy_unscoped": 0,
                    "unscoped_without_instance_quarantined": quarantined,
                }
                continue
            predicates = ["agent_instance = ?"]
            params: list[Any] = [instance]
            if relation_id:
                relation_col = "relation_id" if "relation_id" in cols else (
                    "origin_relation_id" if "origin_relation_id" in cols else None
                )
                if relation_col is None:
                    report.setdefault(domain, {})[table] = {
                        "instance_scoped": 0,
                        "instance_legacy_unscoped": None,
                        "unscoped_without_instance_quarantined": None,
                    }
                    continue
                predicates.append(f"{relation_col} = ?")
                params.append(relation_id)
            legacy_terms = []
            if "origin_class" in cols:
                legacy_terms.append("COALESCE(origin_class, '') = 'legacy_unscoped'")
            relation_col = "relation_id" if "relation_id" in cols else (
                "origin_relation_id" if "origin_relation_id" in cols else None
            )
            if (targets.get(domain) == RELATION_PRIVATE and domain != "relation_registry"
                    and relation_col):
                legacy_terms.append(f"{relation_col} IS NULL")
            legacy = " OR ".join(legacy_terms) if legacy_terms else "0"
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {' AND '.join(predicates)} AND NOT ({legacy})",
                params,
            )
            scoped = int(cursor.fetchone()[0] or 0)
            cursor.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {' AND '.join(predicates)} AND ({legacy})",
                params,
            )
            legacy_count = int(cursor.fetchone()[0] or 0)
            cursor.execute(f"SELECT COUNT(*) FROM {table} WHERE agent_instance IS NULL")
            unscoped = int(cursor.fetchone()[0] or 0)
            report.setdefault(domain, {})[table] = {
                "instance_scoped": scoped,
                "instance_legacy_unscoped": legacy_count,
                "unscoped_without_instance_quarantined": unscoped,
            }
    return report


def _inventory(db: Any, *, internal: bool, bound_instance=None,
               participant_user_id=None, relation_id=None, agent_instance=None):
    base = {
        "available": False, "aggregate_key": AGGREGATE_KEY, "scope": "refused",
        "agent_instance": None, "relation_id": None, "domains": {},
        "legacy_unscoped": None, "unscoped_without_instance_quarantined": None,
        "no_silent_migration": True, "text_free": True,
        "captured_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        scope = (resolve_internal_stats_scope(db, bound_instance=bound_instance) if internal
                 else resolve_stats_scope(db, participant_user_id=participant_user_id,
                                          relation_id=relation_id, agent_instance=agent_instance))
        cursor = db.conn.cursor()
        tables = _tables_by_domain(cursor)
        domains = _counts(cursor, tables, scope.agent_instance,
                          relation_id=None if internal else scope.relation_id)
        if not internal:
            for rows in domains.values():
                for values in rows.values():
                    values["instance_legacy_unscoped"] = None
                    values["unscoped_without_instance_quarantined"] = None
        base.update({"available": True, "scope": "instance" if internal or not scope.relation_id else "relation",
                     "agent_instance": scope.agent_instance,
                     "relation_id": None if internal else scope.relation_id,
                     "domains": domains})
        return base
    except Exception as exc:
        default = SCHEMA_FAILURE if isinstance(exc, LookupError) else FAILURE
        reason = stable_failure_reason(exc, default)
        logger.warning("admin_historical_memory_inventory_unavailable reason=%s error=%s", reason, type(exc).__name__)
        base["reason"] = reason
        return base


def internal_historical_memory_inventory(db: Any, *, bound_instance: Optional[str] = None) -> Dict[str, Any]:
    """Privileged server-side audit; legacy counters are visible only here."""
    result = _inventory(db, internal=True, bound_instance=bound_instance)
    if result["available"]:
        result["legacy_unscoped"] = {}
        result["unscoped_without_instance_quarantined"] = {}
        for domain, tables in result["domains"].items():
            result["legacy_unscoped"][domain] = {
                table: values["instance_legacy_unscoped"] for table, values in tables.items()
            }
            result["unscoped_without_instance_quarantined"][domain] = {
                table: values["unscoped_without_instance_quarantined"] for table, values in tables.items()
            }
    return result


def historical_memory_inventory(db: Any, *, participant_user_id: Optional[str] = None,
                                relation_id: Optional[str] = None,
                                agent_instance: Optional[str] = None) -> Dict[str, Any]:
    """Participant view. It never returns global legacy or unscoped counts."""
    return _inventory(db, internal=False, participant_user_id=participant_user_id,
                      relation_id=relation_id, agent_instance=agent_instance)
