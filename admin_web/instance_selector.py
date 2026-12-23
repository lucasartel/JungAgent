"""Server-side validation and context helpers for the admin instance selector."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from instance_config import AGENT_INSTANCE

try:
    from fastapi import HTTPException
except ImportError:  # pragma: no cover - stubbed test environments omit FastAPI
    class HTTPException(Exception):
        def __init__(self, status_code: int, detail: Any = None) -> None:
            self.status_code = status_code
            self.detail = detail
            super().__init__(detail)

logger = logging.getLogger(__name__)


def _org_scope(admin: Optional[Dict[str, Any]]) -> Optional[str]:
    if not isinstance(admin, dict) or admin.get("role") == "master":
        return None
    org_id = str(admin.get("org_id") or "").strip()
    return org_id or None


def list_selectable_instances(
    db: Any,
    admin: Optional[Dict[str, Any]] = None,
    *,
    include_paused: bool = True,
) -> List[Dict[str, Any]]:
    """Return known registered agent instances visible to this admin."""
    if db is None:
        return []
    reader = getattr(db, "list_agent_instances", None)
    rows: List[Dict[str, Any]] = []
    if callable(reader):
        try:
            raw_rows = reader()
            rows = [dict(item) for item in (raw_rows or [])]
        except Exception as exc:
            logger.warning("instance_selector: list_agent_instances failed: %s", exc)
            rows = []
    else:
        conn = getattr(db, "conn", None)
        if conn is not None:
            try:
                has_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_instances'"
                ).fetchone()
                if has_table:
                    fetched = conn.execute(
                        """
                        SELECT instance_id, display_name, org_id, status, is_default
                        FROM agent_instances
                        ORDER BY is_default DESC, display_name ASC, instance_id ASC
                        """
                    ).fetchall()
                    rows = [dict(item) for item in fetched]
            except Exception as exc:
                logger.warning("instance_selector: SQLite lookup failed: %s", exc)
                rows = []

    if not include_paused:
        rows = [item for item in rows if item.get("status") == "active"]
    else:
        rows = [item for item in rows if item.get("status") != "archived"]

    if isinstance(admin, dict) and admin.get("role") == "org_admin":
        org_id = _org_scope(admin)
        if not org_id:
            return []
        rows = [item for item in rows if item.get("org_id") == org_id]

    return rows


def resolve_selected_instance(
    db: Any,
    request: Any,
    admin: Optional[Dict[str, Any]] = None,
    *,
    explicit: Optional[str] = None,
) -> Optional[str]:
    """Validate an explicit/query-param instance against known registered instances.

    Returns ``None`` when no instance was requested (submenu stays hidden).
    Raises HTTP 404 when a requested instance is unknown or outside admin scope.
    """
    raw = ""
    if explicit is not None:
        raw = str(explicit).strip()
    elif request is not None:
        query_params = getattr(request, "query_params", None)
        if query_params is not None:
            raw = str(query_params.get("agent_instance") or "").strip()

    if not raw:
        return None

    instances = list_selectable_instances(db, admin)
    known_ids = {str(item.get("instance_id") or "").strip() for item in instances}
    if raw not in known_ids:
        raise HTTPException(
            status_code=404,
            detail=f"Instância desconhecida ou indisponível: {raw}",
        )
    return raw


def effective_instance(
    selected_instance: Optional[str],
    db: Any = None,
) -> str:
    """Return the validated selected instance, falling back to db/default."""
    if selected_instance:
        return selected_instance
    bound = str(getattr(db, "agent_instance", None) or "").strip()
    if bound:
        return bound
    return str(AGENT_INSTANCE or "").strip()


def is_default_instance(instance_id: Optional[str]) -> bool:
    """Return True when ``instance_id`` is unset or matches the configured default instance."""
    if not instance_id:
        return True
    import instance_config

    default_instance = str(getattr(instance_config, "AGENT_INSTANCE", "") or "").strip()
    return bool(default_instance and str(instance_id).strip() == default_instance)


def strict_instance_clause(
    cursor: Any,
    table: str,
    instance_id: str,
    *,
    prefix: str = "",
) -> tuple[str, list[Any]]:
    """Extra strict instance filter for non-default instances.

    Raw legacy helpers allow ``agent_instance IS NULL`` for pre-migration v1
    compatibility. When inspecting a non-default instance (e.g. ``jung_openbot``),
    this extra clause prevents legacy NULL rows from bleeding across instances.
    """
    if not instance_id or is_default_instance(instance_id):
        return "", []
    cursor.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cursor.fetchall()}
    if "agent_instance" not in cols:
        return " AND 1 = 0", []
    return f" AND {prefix}agent_instance = ?", [instance_id]


def instance_nav_context(
    db: Any,
    request: Any,
    admin: Optional[Dict[str, Any]] = None,
    *,
    explicit: Optional[str] = None,
) -> Dict[str, Any]:
    """Template context keys powering the shared submenu and instance switcher."""
    selected = resolve_selected_instance(db, request, admin, explicit=explicit)
    instances = list_selectable_instances(db, admin)
    return {
        "selected_agent_instance": selected,
        "selectable_instances": instances,
        "is_non_default_instance": bool(selected and not is_default_instance(selected)),
    }
