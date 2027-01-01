"""Instance registry and scoped circadian dashboards."""
from __future__ import annotations

import logging
from typing import Dict

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from admin_web.auth.middleware import require_master, require_org_admin
from core.db.agent_instances import INSTANCE_HOST_KINDS, INSTANCE_STATUSES
from core.db.db_lock import db_lock
from core.db.instance_cycle_dashboard import read_instance_cycle

router = APIRouter(prefix="/admin/instances", tags=["agent-instances"])
templates = Jinja2Templates(directory="admin_web/templates")
logger = logging.getLogger(__name__)
_db_manager = None


def init_agent_instances_routes(db_manager) -> None:
    global _db_manager
    _db_manager = db_manager


def _database():
    if _db_manager is None:
        raise HTTPException(503, "DatabaseManager não disponível")
    return _db_manager


def _organizations(db) -> list[dict]:
    with db_lock(db):
        exists = db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='organizations'"
        ).fetchone()
        if not exists:
            return []
        return [dict(row) for row in db.conn.execute(
            "SELECT org_id, org_name FROM organizations ORDER BY org_name"
        ).fetchall()]


@router.get("", response_class=HTMLResponse)
async def list_agent_instances(
    request: Request,
    admin: Dict = Depends(require_master),
):
    db = _database()
    instances = db.list_agent_instances()
    return templates.TemplateResponse("agent_instances.html", {
        "request": request,
        "admin": admin,
        "instances": instances,
        "organizations": _organizations(db),
        "host_kinds": sorted(INSTANCE_HOST_KINDS),
        "statuses": sorted(INSTANCE_STATUSES),
        "message": request.query_params.get("message", ""),
    })


@router.get("/{instance_id}/cycle", response_class=HTMLResponse, name="instance_cycle")
async def instance_cycle_dashboard(
    request: Request,
    instance_id: str,
    admin: Dict = Depends(require_org_admin),
):
    db = _database()
    cycle = read_instance_cycle(
        db, instance_id, org_id=admin.get("org_id"), is_master=admin["role"] == "master"
    )
    if cycle is None:
        raise HTTPException(404, "Instância não encontrada")
    from admin_web.instance_selector import instance_nav_context
    nav = instance_nav_context(db, request, admin, explicit=cycle["instance_id"])
    return templates.TemplateResponse(
        "dashboards/instance_cycle.html",
        {
            "request": request,
            "cycle": cycle,
            "instance_selector_mode": "cycle",
            **nav,
        },
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("")
async def create_agent_instance(
    instance_id: str = Form(...),
    display_name: str = Form(...),
    host_kind: str = Form("native"),
    org_id: str = Form(""),
    description: str = Form(""),
    admin: Dict = Depends(require_master),
):
    del admin
    try:
        _database().register_agent_instance(
            instance_id=instance_id,
            display_name=display_name,
            host_kind=host_kind,
            org_id=org_id or None,
            description=description or None,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse("/admin/instances?message=Instance%20registered", status_code=303)


@router.post("/{instance_id}/status")
async def update_agent_instance_status(
    instance_id: str,
    status: str = Form(...),
    admin: Dict = Depends(require_master),
):
    del admin
    try:
        _database().update_agent_instance_status(instance_id, status)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse("/admin/instances?message=Instance%20status%20updated", status_code=303)


@router.post("/{instance_id}/proactivity")
async def update_agent_instance_proactivity(
    instance_id: str,
    enabled: str = Form("false"),
    admin: Dict = Depends(require_master),
):
    del admin
    normalized = str(enabled).strip().lower()
    if normalized not in {"true", "false", "1", "0", "on", "off"}:
        raise HTTPException(400, "agent_instance_proactivity_invalid")
    try:
        _database().update_agent_instance_proactivity(
            instance_id, normalized in {"true", "1", "on"}
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse("/admin/instances?message=Proactivity%20setting%20updated", status_code=303)


@router.post("/{instance_id}/consciousness-loop")
async def update_agent_instance_consciousness_loop(
    instance_id: str,
    enabled: str = Form("false"),
    admin: Dict = Depends(require_master),
):
    del admin
    normalized = str(enabled).strip().lower()
    if normalized not in {"true", "false", "1", "0", "on", "off"}:
        raise HTTPException(400, "agent_instance_consciousness_loop_invalid")
    try:
        _database().update_agent_instance_consciousness_loop(
            instance_id, normalized in {"true", "1", "on"}
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return RedirectResponse(
        "/admin/instances?message=Circadian%20loop%20setting%20updated",
        status_code=303,
    )


@router.post("/{instance_id}/dream-reading")
async def update_agent_instance_dream_reading(
    instance_id: str,
    enabled: str = Form("false"),
    admin: Dict = Depends(require_master),
):
    """Per-instance opt-in (default OFF) for the symbolic reading of dreams (I2)."""
    normalized = str(enabled).strip().lower()
    if normalized not in {"true", "false", "1", "0", "on", "off"}:
        raise HTTPException(400, "agent_instance_dream_reading_invalid")
    turned_on = normalized in {"true", "1", "on"}
    try:
        _database().update_agent_instance_dream_reading(instance_id, turned_on)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    logger.info(
        "agent_instances: dream_reading_enabled=%s instance=%s by=%s role=%s",
        int(turned_on), instance_id, admin.get("admin_id") or "unknown", admin.get("role"))
    return RedirectResponse(
        "/admin/instances?message=Dream%20reading%20setting%20updated",
        status_code=303,
    )
