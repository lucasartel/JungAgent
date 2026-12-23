"""Admin cockpit for scoped agent relations."""
from __future__ import annotations

import importlib.util
import inspect
import logging
import sys
from html import escape
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from admin_web.auth.middleware import require_org_admin
from instance_config import AGENT_INSTANCE

try:
    from core.db.cognitive_ownership import flag_enabled
except ImportError:  # Same direct-file guard as core/db/knowledge_gaps.py.
    # Testes carregam esta rota isolada com o stub do conftest sem
    # ``OpenAI``; o modulo do gate so depende de stdlib.
    _own_root = Path(__file__).resolve().parents[2]
    _own_path = _own_root / "core" / "db" / "cognitive_ownership.py"
    _own_spec = importlib.util.spec_from_file_location(
        "cognitive_ownership_for_relations_routes", _own_path
    )
    _own_mod = importlib.util.module_from_spec(_own_spec)
    assert _own_spec.loader is not None
    sys.modules[_own_spec.name] = _own_mod
    _own_spec.loader.exec_module(_own_mod)
    flag_enabled = _own_mod.flag_enabled

router = APIRouter(prefix="/admin/relations", tags=["relations"])
templates = Jinja2Templates(directory="admin_web/templates")
logger = logging.getLogger(__name__)
_db_manager = None
_ALLOWED_TYPES = {"participant", "operator", "owner", "subject"}
_ALLOWED_SCOPES = {"private", "shared"}


def init_relations_routes(db_manager):
    global _db_manager
    _db_manager = db_manager


def get_db():
    if _db_manager is None:
        raise HTTPException(503, "DatabaseManager not available")
    return _db_manager


def _org_scope(admin: Dict) -> Optional[str]:
    if admin.get("role") == "master":
        return None
    org_id = (admin.get("org_id") or "").strip()
    if not org_id:
        raise HTTPException(403, "Organization admin has no organization")
    return org_id


def _available_instances(db, admin: Dict) -> List[Dict]:
    reader = getattr(db, "list_agent_instances", None)
    if not callable(reader):
        return [{"instance_id": AGENT_INSTANCE, "display_name": AGENT_INSTANCE, "org_id": None}]
    instances = reader(status="active")
    if not instances:
        getter = getattr(db, "get_agent_instance", None)
        default = getter(AGENT_INSTANCE) if callable(getter) else None
        if default and default.get("status") == "active":
            instances = [default]
        elif not callable(getter):
            instances = [{"instance_id": AGENT_INSTANCE, "display_name": AGENT_INSTANCE, "org_id": None}]
    if admin.get("role") == "master":
        return instances
    org_id = _org_scope(admin)
    # Unscoped instances retain legacy availability, while their Relation rows
    # remain filtered by the administrator's organization below.
    return [item for item in instances if item.get("org_id") in {None, org_id}]


def _select_instance(db, admin: Dict, requested: Optional[str]) -> str:
    instances = _available_instances(db, admin)
    requested = (requested or "").strip()
    ids = {item["instance_id"] for item in instances}
    if requested:
        if requested not in ids:
            raise HTTPException(404, "Agent instance not found")
        return requested
    if AGENT_INSTANCE in ids:
        return AGENT_INSTANCE
    if instances:
        return instances[0]["instance_id"]
    raise HTTPException(404, "No active agent instances available")


def _ensure_access(admin: Dict, relation: Dict, agent_instance: Optional[str] = None, db=None) -> None:
    requested_instance = (agent_instance or "").strip() or None
    if db is not None and requested_instance:
        _select_instance(db, admin, requested_instance)
    if requested_instance and relation.get("agent_instance") != requested_instance:
        raise HTTPException(404, "Relation not found")
    if admin.get("role") != "master" and relation.get("org_id") != admin.get("org_id"):
        raise HTTPException(403, "Relation is outside your organization")


def _require_reconciliation_admin(admin: Dict) -> None:
    """Global uncertain states cannot safely be filtered to an organization yet."""
    if admin.get("role") != "master":
        raise HTTPException(403, "Reconciliation is restricted to the instance master admin")


def _validate_target(db, admin: Dict, user_id: str, requested_org_id: Optional[str]) -> Optional[str]:
    user_id = (user_id or "").strip()
    if not user_id:
        raise HTTPException(400, "Participant is required")
    if not db.get_user(user_id):
        raise HTTPException(404, "Participant user not found")
    org_id = (requested_org_id or "").strip() or None
    admin_org_id = _org_scope(admin)
    if admin_org_id:
        if org_id and org_id != admin_org_id:
            raise HTTPException(403, "Organization is outside your scope")
        org_id = admin_org_id
    if org_id:
        row = db.conn.execute(
            "SELECT 1 FROM user_organization_mapping "
            "WHERE user_id = ? AND org_id = ? AND status = 'active' LIMIT 1",
            (user_id, org_id),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Participant is not mapped to this organization")
    return org_id


def _organizations(db, admin: Dict) -> List[Dict]:
    if admin.get("role") == "master":
        rows = db.conn.execute("SELECT org_id, org_name FROM organizations ORDER BY org_name").fetchall()
    else:
        rows = db.conn.execute(
            "SELECT org_id, org_name FROM organizations WHERE org_id = ?",
            (_org_scope(admin),),
        ).fetchall()
    return [{"org_id": row[0], "org_name": row[1] or row[0]} for row in rows]


def _participant_options(db, admin: Dict) -> List[Dict]:
    params = []
    where = ""
    if admin.get("role") != "master":
        where = "WHERE uom.org_id = ? AND uom.status = 'active'"
        params.append(_org_scope(admin))
    rows = db.conn.execute(
        f"""
        SELECT u.user_id, COALESCE(u.user_name, u.first_name, u.user_id),
               u.platform, uom.org_id, o.org_name
        FROM users u
        LEFT JOIN user_organization_mapping uom
          ON u.user_id = uom.user_id AND uom.status = 'active'
        LEFT JOIN organizations o ON o.org_id = uom.org_id
        {where}
        ORDER BY 2, 1, 4
        """,
        tuple(params),
    ).fetchall()
    seen = set()
    options = []
    for row in rows:
        key = (row[0], row[3])
        if key in seen:
            continue
        seen.add(key)
        options.append({
            "user_id": row[0], "user_name": row[1] or row[0],
            "platform": row[2] or "unknown", "org_id": row[3], "org_name": row[4],
        })
    return options


def _count_relation_conversations(db, relation: Dict) -> int:
    """Count conversations using the relation's own agent_instance when supported."""
    params = inspect.signature(db.count_conversations).parameters
    kwargs = {"relation_id": relation["relation_id"]}
    if "agent_instance" in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    ):
        kwargs["agent_instance"] = relation.get("agent_instance")
    return db.count_conversations(relation["participant_user_id"], **kwargs)


def _relation_rows(db, relations: List[Dict]) -> List[Dict]:
    rows = []
    for relation in relations:
        user = db.get_user(relation["participant_user_id"]) or {}
        view = dict(relation)
        view["participant_name"] = (
            user.get("user_name") or user.get("first_name") or relation["participant_user_id"]
        )
        view["platform"] = user.get("platform") or "unknown"
        view["org_name"] = relation.get("org_id") or "Unscoped"
        if relation.get("org_id"):
            row = db.conn.execute(
                "SELECT org_name FROM organizations WHERE org_id = ? LIMIT 1",
                (relation["org_id"],),
            ).fetchone()
            view["org_name"] = row[0] if row else relation["org_id"]
        view["conversation_count"] = _count_relation_conversations(db, relation)
        availability_reader = getattr(db, "get_availability_state", None)
        availability = availability_reader({
            "agent_instance": relation["agent_instance"], "relation_id": relation["relation_id"],
            "scope_kind": "relation",
        }) if callable(availability_reader) else None
        view["availability"] = availability or {}
        view["availability_status"] = (availability or {}).get("status") or "not_configured"
        view["availability_disposition"] = "not_configured"
        view["availability_effective_reserve"] = None
        if availability:
            from engines.availability import AvailabilityEngine

            disposition = AvailabilityEngine(db).conversational_disposition({
                "agent_instance": relation["agent_instance"], "relation_id": relation["relation_id"],
                "scope_kind": "relation",
            })
            view["availability_disposition"] = disposition["disposition"]
            view["availability_effective_reserve"] = round(disposition["effective_reserve"], 1)
        # Opt-in de material global (R1): visivel na mesma tabela que o resto
        # do escopo. Leitura pela regra do gate (flag_enabled): string
        # legada "false" mostra OFF — bool() a lia como truthy e mostrava
        # ON sem consentimento explicito.
        view["global_interiority"] = flag_enabled(
            (relation.get("scope") or {}).get("global_interiority"), absent=False
        )
        from core.db.transport_credentials import credentials_for_binding
        view["transport_credentials"] = credentials_for_binding(
            db, relation["agent_instance"], relation["relation_id"]
        )
        rows.append(view)
    return rows


def _context(request: Request, admin: Dict, db, message: Optional[str] = None,
             agent_instance: Optional[str] = None) -> Dict:
    agent_instance = _select_instance(db, admin, agent_instance)
    available = _available_instances(db, admin)
    relations = db.list_agent_relations(
        agent_instance=agent_instance, org_id=_org_scope(admin), limit=500
    )
    rows = _relation_rows(db, relations)
    return {
        "request": request, "admin": admin, "active_nav": "relations",
        "agent_instance": agent_instance, "instances": available,
        "selected_agent_instance": agent_instance, "selectable_instances": available,
        "relations": rows,
        "organizations": _organizations(db, admin),
        "participant_options": _participant_options(db, admin),
        "total_relations": len(rows),
        "active_relations": sum(row["status"] == "active" for row in rows),
        "granted_relations": sum(row["consent_status"] == "granted" for row in rows),
        "message": message,
    }


@router.get("", response_class=HTMLResponse)
async def relations_dashboard(request: Request, admin: Dict = Depends(require_org_admin)):
    return templates.TemplateResponse(
        "relations.html", _context(request, admin, get_db(), request.query_params.get("success"),
                                    request.query_params.get("agent_instance"))
    )


@router.get("/reconciliation", response_class=HTMLResponse)
async def reconciliation_dashboard(request: Request, admin: Dict = Depends(require_org_admin)):
    _require_reconciliation_admin(admin)
    from engines.reconciliation_review import ReconciliationReview

    db = get_db()
    agent_instance = _select_instance(db, admin, request.query_params.get("agent_instance"))
    available = _available_instances(db, admin)
    return templates.TemplateResponse("reconciliation.html", {
        "request": request, "admin": admin, "active_nav": "relations",
        "agent_instance": agent_instance, "instances": available,
        "selected_agent_instance": agent_instance, "selectable_instances": available,
        "candidates": ReconciliationReview(db, agent_instance).candidates(),
        "message": request.query_params.get("success"),
    })


@router.post("/reconciliation")
async def record_reconciliation_decision(
    admin: Dict = Depends(require_org_admin),
    source_kind: str = Form(...),
    source_id: str = Form(...),
    state: str = Form(...),
    decision: str = Form(...),
    evidence_ref: str = Form(...),
    note: Optional[str] = Form(None),
    agent_instance: Optional[str] = Form(None),
):
    _require_reconciliation_admin(admin)
    from engines.reconciliation_review import ReconciliationReview

    try:
        db = get_db()
        agent_instance = _select_instance(db, admin, agent_instance)
        ReconciliationReview(db, agent_instance).record(
            source_kind=source_kind, source_id=source_id, state=state, decision=decision,
            evidence_ref=evidence_ref, reviewer_id=str(admin.get("admin_id") or "master"),
            note=(note or "").strip()[:500] or None,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/admin/relations/reconciliation?agent_instance={agent_instance}&success=Review recorded", status_code=303)


@router.post("")
async def create_or_update_relation(
    request: Request,
    admin: Dict = Depends(require_org_admin),
    participant_user_id: str = Form(...),
    org_id: Optional[str] = Form(None),
    relation_type: str = Form("participant"),
    role: Optional[str] = Form(None),
    consent_status: str = Form("pending"),
    memory_scope: str = Form("private"),
    participant_kind: str = Form("human"),
    agent_instance: Optional[str] = Form(None),
):
    db = get_db()
    agent_instance = _select_instance(db, admin, agent_instance)
    target_org = _validate_target(db, admin, participant_user_id, org_id)
    registry_reader = getattr(db, "get_agent_instance", None)
    selected_instance = registry_reader(agent_instance) if callable(registry_reader) else None
    if selected_instance is None:
        selected_instance = next(
            (item for item in _available_instances(db, admin)
             if item.get("instance_id") == agent_instance),
            None,
        )
    if selected_instance and selected_instance.get("org_id") and target_org != selected_instance["org_id"]:
        raise HTTPException(403, "Relation organization is outside the instance scope")
    relation_type = (relation_type or "participant").strip().lower()
    memory_scope = (memory_scope or "private").strip().lower()
    if relation_type not in _ALLOWED_TYPES:
        raise HTTPException(400, "Invalid relation type")
    if memory_scope not in _ALLOWED_SCOPES:
        raise HTTPException(400, "Invalid memory scope")
    try:
        # Preservar escopo E auditoria ja gravados (R1): gravar so ``memory``
        # apagaria ``global_interiority`` e substituir ``metadata`` apagaria
        # ``global_interiority_history``. A fusao acontece dentro da
        # gravacao (``merge_existing``: leitura sob o lock + CAS) — nunca
        # contra a leitura desta requisicao. Aqui vai so a intencao deste
        # formulario: o ``memory`` escolhido e a fonte do cadastro.
        db.register_agent_relation(
            agent_instance=agent_instance, participant_kind=participant_kind, org_id=target_org,
            participant_user_id=participant_user_id.strip(),
            relation_type=relation_type, role=(role or "").strip() or None,
            status="active", consent_status=(consent_status or "pending").strip().lower(),
            scope={"memory": memory_scope},
            metadata={"source": "admin_relations_cockpit"},
            merge_existing=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/admin/relations?agent_instance={agent_instance}&success=Relation saved", status_code=303)


@router.post("/{relation_id}/state")
async def update_relation_state(
    relation_id: str,
    admin: Dict = Depends(require_org_admin),
    status: str = Form(...),
    consent_status: str = Form(...),
    agent_instance: Optional[str] = Form(None),
):
    db = get_db()
    relation = db.get_agent_relation(relation_id)
    if not relation:
        raise HTTPException(404, "Relation not found")
    _ensure_access(admin, relation, agent_instance, db)
    try:
        # ``merge_existing`` sem escopo/metadados da requisicao: a rota
        # altera so status/consentimento, e o que ja esta gravado (chaves de
        # escopo, auditoria do opt-in) fica intacto — sem copia stale vinda
        # da leitura la de cima (R1).
        db.register_agent_relation(
            agent_instance=relation["agent_instance"], org_id=relation.get("org_id"),
            participant_user_id=relation["participant_user_id"],
            participant_kind=relation.get("participant_kind") or "human",
            relation_type=relation.get("relation_type") or "participant",
            role=relation.get("role"), status=status, consent_status=consent_status,
            cadence_baseline_hours=relation.get("cadence_baseline_hours"),
            last_interaction_at=relation.get("last_interaction_at"),
            merge_existing=True,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse(f"/admin/relations?agent_instance={relation['agent_instance']}&success=Relation state updated", status_code=303)


@router.post("/{relation_id}/global-interiority")
async def update_global_interiority(
    relation_id: str,
    admin: Dict = Depends(require_org_admin),
    enabled: str = Form(...),
    agent_instance: Optional[str] = Form(None),
):
    """Gestao visivel e auditavel do opt-in ``global_interiority`` (R1).

    O campo ja e consumido pelos gates de admissao global
    (``assess_global_admission``) mas nao tinha superficie de escrita: sem
    isto o opt-in so existia como SQL manual. A rota valida e autoriza
    (``true``/``false`` apenas — mesma disciplina do ``explicit_flag`` dos
    gates, nada de string ambigua lida como consentimento); a gravacao e do
    nucleo: ``set_relation_scope_flag`` escreve so escopo/metadados sob CAS
    (``consented_at``/``revoked_at`` intactos) e registra quem mudou, quando
    e de qual valor, no ``metadata`` da Relation.
    """
    if enabled not in {"true", "false"}:
        raise HTTPException(400, "Invalid global_interiority value")

    db = get_db()
    relation = db.get_agent_relation(relation_id)
    if not relation:
        raise HTTPException(404, "Relation not found")
    _ensure_access(admin, relation, agent_instance, db)

    try:
        result = db.set_relation_scope_flag(
            relation_id=relation_id, flag="global_interiority",
            enabled=enabled == "true",
            admin=str(admin.get("admin_id") or admin.get("email") or "master"),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not result["changed"]:
        return RedirectResponse(
            f"/admin/relations?agent_instance={relation['agent_instance']}&success=Global interiority unchanged", status_code=303
        )
    return RedirectResponse(
        f"/admin/relations?agent_instance={relation['agent_instance']}&success=Global interiority updated", status_code=303
    )


@router.post("/{relation_id}/transport-credentials/issue", response_class=HTMLResponse)
async def issue_relation_transport_credential(
    relation_id: str,
    admin: Dict = Depends(require_org_admin),
    ttl_seconds: Optional[int] = Form(None),
    agent_instance: Optional[str] = Form(None),
):
    """Issue one secret and return it in this response only; do not persist it in session/URL."""
    from engines.transport_identity import issue_transport_credential

    db = get_db()
    relation = db.get_agent_relation(relation_id)
    if not relation:
        raise HTTPException(404, "Relation not found")
    _ensure_access(admin, relation, agent_instance, db)
    try:
        issued = issue_transport_credential(
            db,
            agent_instance=relation["agent_instance"],
            participant_user_id=relation["participant_user_id"],
            relation_id=relation["relation_id"],
            issued_by=str(admin.get("admin_id") or admin.get("email") or "admin"),
            ttl_seconds=ttl_seconds,
        )
    except ValueError as exc:
        raise HTTPException(400, "Unable to issue transport credential") from exc
    return_url = (
        "/admin/relations?agent_instance="
        f"{escape(quote(relation['agent_instance'], safe=''))}"
    )
    return HTMLResponse(
        "<!doctype html><meta charset='utf-8'><title>Credential issued</title>"
        "<h1>Credential issued</h1><p>Copy this secret now. It cannot be shown again.</p>"
        f"<p>Credential: <code>{escape(issued['credential_id'])}</code></p>"
        f"<textarea readonly rows='3' cols='64'>{escape(issued['secret'])}</textarea>"
        f"<p><a href='{return_url}'>Return to relations</a></p>",
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.post("/{relation_id}/transport-credentials/{credential_id}/revoke")
async def revoke_relation_transport_credential(
    relation_id: str,
    credential_id: str,
    admin: Dict = Depends(require_org_admin),
    agent_instance: Optional[str] = Form(None),
):
    from core.db.transport_credentials import credential_by_id
    from engines.transport_identity import revoke_transport_credential

    db = get_db()
    relation = db.get_agent_relation(relation_id)
    if not relation:
        raise HTTPException(404, "Relation not found")
    _ensure_access(admin, relation, agent_instance, db)
    credential = credential_by_id(db, credential_id)
    if (
        not credential
        or credential["agent_instance"] != relation["agent_instance"]
        or credential["relation_id"] != relation_id
        or credential.get("participant_user_id") != relation["participant_user_id"]
    ):
        raise HTTPException(404, "Credential not found")
    revoke_transport_credential(db, credential_id)
    return RedirectResponse(f"/admin/relations?agent_instance={relation['agent_instance']}&success=Transport credential revoked", status_code=303)
