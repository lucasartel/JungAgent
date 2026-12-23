"""Dashboard handlers for legacy research lab routes."""
import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Dict, Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from admin_web.routes.research_lab_context import (
    UNSAFE_ADMIN_ENDPOINTS_ENABLED,
    get_db,
    templates,
)
from admin_web.routes.research_lab_memory import (
    _build_memory_metrics_payload,
    _fetch_user_memory_detail,
)

async def memory_metrics_dashboard(
    request: Request,
    format: Optional[str] = None,
    user_id: Optional[str] = None,
    admin: Dict = None
):
    """Dashboard de Métricas de Qualidade de Memória (Admin only)"""
    from admin_web.instance_selector import (
        effective_instance,
        instance_nav_context,
        resolve_selected_instance,
    )

    db = get_db()
    selected = resolve_selected_instance(db, request, admin)
    instance = effective_instance(selected, db)

    if format == "json":
        return JSONResponse(_build_memory_metrics_payload(db, admin, agent_instance=instance))

    if format == "facts":
        if not user_id:
            return JSONResponse({"error": "user_id é obrigatório"}, status_code=400)
        # C12c3: fatos pessoais individuais (incluindo memórias) exigem visão
        # master — o vínculo de org não comprova autorização para esse conteúdo.
        if (admin or {}).get("role") != "master":
            return JSONResponse(
                {"error": "personal_facts_require_master"}, status_code=403
            )
        from admin_web.auth.middleware import verify_user_access

        verify_user_access(admin, user_id)
        return JSONResponse(_fetch_user_memory_detail(db, user_id, agent_instance=instance))

    initial_data = _build_memory_metrics_payload(db, admin, agent_instance=instance)
    nav = instance_nav_context(db, request, admin, explicit=selected or "")
    return templates.TemplateResponse("memory_metrics.html", {
        "request": request,
        "unsafe_admin_endpoints_enabled": UNSAFE_ADMIN_ENDPOINTS_ENABLED,
        "initial_data_json": json.dumps(initial_data, ensure_ascii=False),
        "active_nav": "memory",
        "agent_instance": instance,
        **nav,
    })


# ============================================================
# SONHOS DO AGENTE (Admin Dashboard)
# ============================================================

async def dreams_dashboard(
    request: Request,
    admin: Dict = None
):
    """Dashboard dos Sonhos do Agente (Admin only)"""
    from admin_web.instance_selector import (
        effective_instance,
        instance_nav_context,
        resolve_selected_instance,
        strict_instance_clause,
    )
    from core.db.legacy_exports import _col_or_null, _table_columns
    from core.db.relation_scope import personal_scope_clause

    db = get_db()
    selected = resolve_selected_instance(db, request, admin)
    instance = effective_instance(selected, db)
    cursor = db.conn.cursor()

    # Sonhos: inclui linhas sem Relation e a Relation verificada do admin para
    # a instancia validada (nunca aceita relation_id/origin_relation_id da URL),
    # sempre restrito a user_id = ADMIN_USER_ID (fail-closed).
    dream_scope = _resolve_admin_will_scope(db, instance)

    dream_cols = _table_columns(cursor, "agent_dreams")
    dream_user_sql, dream_user_params = _admin_user_clause(dream_cols)
    dream_clause, dream_clause_params = personal_scope_clause(
        cursor,
        table="agent_dreams",
        relation_column="origin_relation_id",
        relation_id=dream_scope.relation_id,
        agent_instance=instance,
    )
    strict_clause, strict_params = strict_instance_clause(
        cursor, "agent_dreams", instance
    )
    cursor.execute(f"""
        SELECT id, {_col_or_null(dream_cols, "user_id")}, dream_content, symbolic_theme,
               regulatory_function, compensated_attitude, dream_mood,
               extracted_insight, status, image_url, image_prompt,
               image_provider, image_model, image_status,
               {_col_or_null(dream_cols, "origin_relation_id")},
               datetime(created_at, 'localtime') as created_at,
               datetime(delivered_at, 'localtime') as delivered_at
        FROM agent_dreams
        WHERE 1 = 1{dream_user_sql}{dream_clause}{strict_clause}
        ORDER BY created_at DESC, id DESC
        LIMIT 100
    """, (*dream_user_params, *dream_clause_params, *strict_params))
    dreams = [
        _tag_will_scope(dict(row), relation_column="origin_relation_id")
        for row in cursor.fetchall()
    ]
    nav = instance_nav_context(db, request, admin, explicit=selected or "")

    return templates.TemplateResponse("dashboards/dreams.html", {
        "request": request,
        "dreams": dreams,
        "admin_relation_resolved": bool(dream_scope.relation_id),
        "dream_scope_counts": _will_scope_counts(dreams),
        "active_nav": "dreams",
        "agent_instance": instance,
        **nav,
    })

# ============================================================
# WILL ENGINE - TRÍADE DE VONTADES (Admin Dashboard)
# ============================================================

_WILL_SCOPE_LABELS = {
    "relation": "relação do admin",
    "no_relation": "sem relação",
}
_WILL_EXPRESSIONS_LIMIT = 50


def _resolve_admin_will_scope(db, instance: str):
    """Resolve verified admin Relation for the validated instance (fail-closed).

    Never accepts a relation_id from request query parameters and never falls
    back to the no-relation scope on verification/database errors:
    - Eligible admin Relation -> scope with relation_id set (status="relation").
    - Confirmed absence of registration (agent_relations queried without error
      and no matching row) -> relation_id=None (status="no_relation").
    - Revoked/paused/consent_required/ineligible OR unverifiable (SQLite error,
      missing agent_relations table, missing reader, empty instance) -> HTTP 403.
    """
    from instance_config import ADMIN_USER_ID
    from core.db.relation_scope import resolve_personal_export_scope

    admin_user_id = str(ADMIN_USER_ID or "").strip()
    if not admin_user_id:
        raise HTTPException(
            status_code=403,
            detail="consent_gate_unavailable_for_relation_scope",
        )
    try:
        return resolve_personal_export_scope(
            db,
            admin_user_id,
            agent_instance=instance,
        )
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except sqlite3.Error as exc:
        raise HTTPException(
            status_code=403,
            detail="consent_gate_unavailable_for_relation_scope",
        ) from exc


def _admin_user_clause(cols, *, prefix: str = "") -> tuple[str, tuple[str, ...]]:
    """Fail-closed owner filter restricting Will/outbox reads to ADMIN_USER_ID."""
    from instance_config import ADMIN_USER_ID

    admin_user_id = str(ADMIN_USER_ID or "").strip()
    if not admin_user_id or "user_id" not in cols:
        return " AND 1 = 0", ()
    return f" AND {prefix}user_id = ?", (admin_user_id,)


def _tag_will_scope(row: Dict, *, relation_column: str = "relation_id") -> Dict:
    scope_key = "relation" if row.get(relation_column) else "no_relation"
    row["scope"] = scope_key
    row["scope_label"] = _WILL_SCOPE_LABELS[scope_key]
    return row


def _will_scope_counts(rows) -> Dict[str, int]:
    counts = {"relation": 0, "no_relation": 0}
    for row in rows:
        key = row.get("scope") or (
            "relation" if (row.get("relation_id") or row.get("origin_relation_id")) else "no_relation"
        )
        counts[key] = counts.get(key, 0) + 1
    return counts


def _extract_outbox_text(raw_payload) -> str:
    if not raw_payload:
        return ""
    try:
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
    except (TypeError, ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    text = payload.get("text")
    return text if isinstance(text, str) else ""


def _extract_outbox_channel(raw_receipt, claimed_by: Optional[str]) -> str:
    receipt = {}
    if raw_receipt:
        try:
            parsed = json.loads(raw_receipt) if isinstance(raw_receipt, str) else raw_receipt
            if isinstance(parsed, dict):
                receipt = parsed
        except (TypeError, ValueError, json.JSONDecodeError):
            receipt = {}
    for candidate in (receipt.get("transport"), receipt.get("via"), claimed_by):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return "-"


def _safe_outbox_failure_code(value) -> Optional[str]:
    if not value:
        return None
    from engines.will_decision_store import structured_reason

    return structured_reason(value, fallback="delivery_failed")


async def research_dashboard(
    request: Request,
    admin: Dict = None
):
    """Dashboard do módulo Will e arquivo histórico do Scholar."""
    from admin_web.instance_selector import (
        effective_instance,
        instance_nav_context,
        resolve_selected_instance,
        strict_instance_clause,
    )
    from core.db.legacy_exports import _col_or_null, _table_columns
    from core.db.relation_scope import legacy_quarantine_clause, personal_scope_clause

    db = get_db()
    selected = resolve_selected_instance(db, request, admin)
    instance = effective_instance(selected, db)
    cursor = db.conn.cursor()

    # Will: inclui linhas sem Relation e a Relation verificada do admin para
    # a instancia validada (nunca aceita relation_id da URL). Outras Relations
    # e outras instancias permanecem estritamente excluidas.
    will_scope = _resolve_admin_will_scope(db, instance)

    will_cols = _table_columns(cursor, "agent_will_states")
    will_user_sql, will_user_params = _admin_user_clause(will_cols)
    will_clause, will_clause_params = personal_scope_clause(
        cursor,
        table="agent_will_states",
        relation_id=will_scope.relation_id,
        agent_instance=instance,
    )
    will_strict, will_strict_params = strict_instance_clause(
        cursor, "agent_will_states", instance
    )
    will_clause = will_user_sql + will_clause + will_strict
    will_clause_params = (*will_user_params, *will_clause_params, *will_strict_params)

    pressure_cols = _table_columns(cursor, "agent_will_pressure_state")
    pressure_user_sql, pressure_user_params = _admin_user_clause(pressure_cols)
    pressure_clause, pressure_clause_params = personal_scope_clause(
        cursor,
        table="agent_will_pressure_state",
        relation_id=will_scope.relation_id,
        agent_instance=instance,
    )
    pressure_strict, pressure_strict_params = strict_instance_clause(
        cursor, "agent_will_pressure_state", instance
    )
    pressure_clause = pressure_user_sql + pressure_clause + pressure_strict
    pressure_clause_params = (
        *pressure_user_params,
        *pressure_clause_params,
        *pressure_strict_params,
    )

    pulse_cols = _table_columns(cursor, "agent_will_pulse_events")
    pulse_user_sql, pulse_user_params = _admin_user_clause(pulse_cols)
    pulse_clause, pulse_clause_params = personal_scope_clause(
        cursor,
        table="agent_will_pulse_events",
        relation_id=will_scope.relation_id,
        agent_instance=instance,
    )
    pulse_strict, pulse_strict_params = strict_instance_clause(
        cursor, "agent_will_pulse_events", instance
    )
    pulse_clause = pulse_user_sql + pulse_clause + pulse_strict
    pulse_clause_params = (*pulse_user_params, *pulse_clause_params, *pulse_strict_params)

    cursor.execute(
        f"""
        SELECT
            id,
            cycle_id,
            phase,
            trigger_source,
            status,
            saber_score,
            relacionar_score,
            expressar_score,
            dominant_will,
            secondary_will,
            constrained_will,
            will_conflict,
            attention_bias_note,
            daily_text,
            source_summary_json,
            {_col_or_null(will_cols, "relation_id")},
            datetime(created_at, 'localtime') as created_at,
            datetime(updated_at, 'localtime') as updated_at
        FROM agent_will_states
        WHERE 1 = 1{will_clause}
        ORDER BY created_at DESC, id DESC
        LIMIT 30
        """,
        will_clause_params,
    )
    will_states = [_tag_will_scope(dict(row)) for row in cursor.fetchall()]

    for state in will_states:
        raw_source_summary = state.get("source_summary_json")
        try:
            state["source_summary"] = json.loads(raw_source_summary) if raw_source_summary else {}
        except Exception:
            state["source_summary"] = {}

    latest_will = will_states[0] if will_states else None

    will_stats = {
        "total_states": 0,
        "generated_states": 0,
        "preliminary_states": 0,
        "distinct_cycles": 0,
    }
    cursor.execute(
        f"SELECT COUNT(*) FROM agent_will_states WHERE 1 = 1{will_clause}",
        will_clause_params,
    )
    will_stats["total_states"] = cursor.fetchone()[0]
    cursor.execute(
        f"SELECT COUNT(*) FROM agent_will_states WHERE 1 = 1{will_clause} AND status = 'generated'",
        will_clause_params,
    )
    will_stats["generated_states"] = cursor.fetchone()[0]
    cursor.execute(
        f"SELECT COUNT(*) FROM agent_will_states WHERE 1 = 1{will_clause} AND status = 'preliminary_generated'",
        will_clause_params,
    )
    will_stats["preliminary_states"] = cursor.fetchone()[0]
    cursor.execute(
        f"SELECT COUNT(DISTINCT cycle_id) FROM agent_will_states WHERE 1 = 1{will_clause}",
        will_clause_params,
    )
    will_stats["distinct_cycles"] = cursor.fetchone()[0]

    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='agent_will_pressure_state'")
    has_pressure_state = cursor.fetchone() is not None
    latest_pressure = None
    pressure_stats = {
        "total_pulse_events": 0,
        "completed_actions": 0,
        "failed_actions": 0,
        "refractory_blocks": 0,
        "threshold": 51,
        "next_pulse_at": None,
        "next_pulse_overdue": False,
    }
    pulse_events = []

    if has_pressure_state:
        cursor.execute(f"""
            SELECT
                id,
                cycle_id,
                saber_pressure,
                relacionar_pressure,
                expressar_pressure,
                dominant_pressure,
                threshold_crossed,
                refractory_until_saber,
                refractory_until_relacionar,
                refractory_until_expressar,
                last_release_will,
                last_release_at,
                last_action_status,
                last_action_summary,
                source_markers_json,
                {_col_or_null(pressure_cols, "relation_id")},
                datetime(updated_at, 'localtime') as updated_at,
                datetime(created_at, 'localtime') as created_at
            FROM agent_will_pressure_state
            WHERE 1 = 1{pressure_clause}
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
        """, pressure_clause_params)
        pressure_row = cursor.fetchone()
        latest_pressure = _tag_will_scope(dict(pressure_row)) if pressure_row else None
        if latest_pressure:
            raw_markers = latest_pressure.get("source_markers_json")
            try:
                latest_pressure["source_markers"] = json.loads(raw_markers) if raw_markers else {}
            except Exception:
                latest_pressure["source_markers"] = {}

        cursor.execute(f"""
            SELECT
                id,
                cycle_id,
                trigger_source,
                saber_pressure,
                relacionar_pressure,
                expressar_pressure,
                winning_will,
                decision_reason,
                action_attempted,
                action_summary,
                status,
                {_col_or_null(pulse_cols, "relation_id")},
                datetime(created_at, 'localtime') as created_at,
                datetime(updated_at, 'localtime') as updated_at
            FROM agent_will_pulse_events
            WHERE 1 = 1{pulse_clause}
            ORDER BY created_at DESC, id DESC
            LIMIT 16
        """, pulse_clause_params)
        pulse_events = [_tag_will_scope(dict(row)) for row in cursor.fetchall()]

        cursor.execute(
            f"SELECT COUNT(*) FROM agent_will_pulse_events WHERE 1 = 1{pulse_clause}",
            pulse_clause_params,
        )
        pressure_stats["total_pulse_events"] = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT COUNT(*) FROM agent_will_pulse_events WHERE 1 = 1{pulse_clause} AND status = 'completed'",
            pulse_clause_params,
        )
        pressure_stats["completed_actions"] = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT COUNT(*) FROM agent_will_pulse_events WHERE 1 = 1{pulse_clause} AND status = 'failed'",
            pulse_clause_params,
        )
        pressure_stats["failed_actions"] = cursor.fetchone()[0]
        cursor.execute(
            f"SELECT COUNT(*) FROM agent_will_pulse_events WHERE 1 = 1{pulse_clause} AND status = 'refractory_blocked'",
            pulse_clause_params,
        )
        pressure_stats["refractory_blocks"] = cursor.fetchone()[0]

        if pulse_events:
            try:
                next_pulse_dt = datetime.fromisoformat(pulse_events[0]["created_at"]) + timedelta(hours=3)
                pressure_stats["next_pulse_at"] = next_pulse_dt.strftime("%Y-%m-%d %H:%M:%S")
                pressure_stats["next_pulse_overdue"] = next_pulse_dt < datetime.now()
            except Exception:
                pressure_stats["next_pulse_at"] = None
                pressure_stats["next_pulse_overdue"] = False

    cursor.execute("PRAGMA table_info(external_research)")
    research_columns = {row[1] for row in cursor.fetchall()}
    archived_researches = []
    if research_columns:
        status_expr = "status" if "status" in research_columns else "'active' AS status"
        source_url_expr = "source_url" if "source_url" in research_columns else "NULL AS source_url"
        raw_excerpt_expr = "raw_excerpt" if "raw_excerpt" in research_columns else "NULL AS raw_excerpt"
        trigger_reason_expr = "trigger_reason" if "trigger_reason" in research_columns else "NULL AS trigger_reason"
        research_lens_expr = "research_lens" if "research_lens" in research_columns else "NULL AS research_lens"

        ext_clause, ext_params = legacy_quarantine_clause(
            cursor,
            table="external_research",
            relation_column="origin_relation_id",
            agent_instance=instance,
        )
        ext_strict, ext_strict_params = strict_instance_clause(
            cursor, "external_research", instance
        )
        cursor.execute(f"""
            SELECT id, user_id, topic, {source_url_expr}, {raw_excerpt_expr}, synthesized_insight,
                   {trigger_reason_expr}, {research_lens_expr}, {status_expr},
                   datetime(created_at, 'localtime') as created_at
            FROM external_research
            WHERE 1 = 1{ext_clause}{ext_strict}
            ORDER BY created_at DESC
            LIMIT 12
        """, (*ext_params, *ext_strict_params))
        archived_researches = [dict(row) for row in cursor.fetchall()]

        for research in archived_researches:
            trigger_reason = research.get("trigger_reason") or ""
            lineage_match = re.search(r"Linhagem tematica:\s*([^\.]+)", trigger_reason, re.IGNORECASE)
            mode_match = re.search(r"Modo de escolha:\s*([^\.]+)", trigger_reason, re.IGNORECASE)
            research["research_lineage"] = lineage_match.group(1).strip() if lineage_match else None
            research["selection_mode"] = mode_match.group(1).strip() if mode_match else None

    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scholar_runs'")
    has_scholar_runs = cursor.fetchone() is not None
    scholar_archive_runs = []
    archive_stats = {
        "total_runs": 0,
        "completed_runs": 0,
        "failed_runs": 0,
    }
    if has_scholar_runs:
        scholar_clause, scholar_params = legacy_quarantine_clause(
            cursor,
            table="scholar_runs",
            relation_column="origin_relation_id",
            agent_instance=instance,
        )
        scholar_strict, scholar_strict_params = strict_instance_clause(
            cursor, "scholar_runs", instance
        )
        scholar_where = f"WHERE 1 = 1{scholar_clause}{scholar_strict}"
        scholar_all_params = (*scholar_params, *scholar_strict_params)
        cursor.execute(f"""
            SELECT id, trigger_source, status, topic, result_summary, error_message,
                   article_chars, research_id,
                   datetime(started_at, 'localtime') as started_at,
                   datetime(finished_at, 'localtime') as finished_at
            FROM scholar_runs
            {scholar_where}
            ORDER BY started_at DESC
            LIMIT 12
        """, scholar_all_params)
        scholar_archive_runs = [dict(row) for row in cursor.fetchall()]

        cursor.execute(f"SELECT COUNT(*) FROM scholar_runs {scholar_where}", scholar_all_params)
        archive_stats["total_runs"] = cursor.fetchone()[0]
        cursor.execute(f"SELECT COUNT(*) FROM scholar_runs {scholar_where} AND status = 'completed'", scholar_all_params)
        archive_stats["completed_runs"] = cursor.fetchone()[0]
        cursor.execute(f"SELECT COUNT(*) FROM scholar_runs {scholar_where} AND status IN ('topic_error', 'research_error', 'no_llm', 'empty_article')", scholar_all_params)
        archive_stats["failed_runs"] = cursor.fetchone()[0]

    nav = instance_nav_context(db, request, admin, explicit=selected or "")
    return templates.TemplateResponse("dashboards/research.html", {
        "request": request,
        "latest_will": latest_will,
        "latest_pressure": latest_pressure,
        "will_states": will_states,
        "will_stats": will_stats,
        "pressure_stats": pressure_stats,
        "pulse_events": pulse_events,
        "archived_researches": archived_researches,
        "scholar_archive_runs": scholar_archive_runs,
        "archive_stats": archive_stats,
        "active_nav": "will",
        "agent_instance": instance,
        "admin_relation_resolved": bool(will_scope.relation_id),
        "will_scope_counts": _will_scope_counts(will_states),
        "pulse_scope_counts": _will_scope_counts(pulse_events),
        **nav,
    })


# ============================================================
# WILL EXPRESSIONS & OUTBOX (Read-Only Admin Dashboard)
# ============================================================

async def will_expressions_dashboard(
    request: Request,
    admin: Dict = None,
):
    """Visão somente leitura das últimas expressões do Will e da outbox."""
    from admin_web.instance_selector import (
        effective_instance,
        instance_nav_context,
        resolve_selected_instance,
        strict_instance_clause,
    )
    from core.db.legacy_exports import _col_or_null, _table_columns
    from core.db.relation_scope import personal_scope_clause
    from engines.will_expression import safe_blocked_reason

    db = get_db()
    selected = resolve_selected_instance(db, request, admin)
    instance = effective_instance(selected, db)
    cursor = db.conn.cursor()

    will_scope = _resolve_admin_will_scope(db, instance)

    expr_cols = _table_columns(cursor, "will_expressions")
    outbox_cols = _table_columns(cursor, "will_delivery_outbox")

    expressions = []
    if expr_cols:
        expr_user_sql, expr_user_params = _admin_user_clause(expr_cols)
        expr_scope_sql, expr_scope_params = personal_scope_clause(
            cursor,
            table="will_expressions",
            relation_id=will_scope.relation_id,
            agent_instance=instance,
        )
        expr_strict_sql, expr_strict_params = strict_instance_clause(
            cursor, "will_expressions", instance
        )
        cursor.execute(
            f"""
            SELECT
                id,
                cycle_id,
                will_name,
                capability_key,
                status,
                reason,
                {_col_or_null(expr_cols, "relation_id")},
                datetime(created_at, 'localtime') as created_at,
                datetime(updated_at, 'localtime') as updated_at
            FROM will_expressions
            WHERE 1 = 1{expr_user_sql}{expr_scope_sql}{expr_strict_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (*expr_user_params, *expr_scope_params, *expr_strict_params, _WILL_EXPRESSIONS_LIMIT),
        )
        for row in cursor.fetchall():
            item = dict(row)
            raw_reason = item.pop("reason", None)
            item["safe_reason"] = (
                safe_blocked_reason(raw_reason)
                if item.get("status") == "blocked"
                else None
            )
            expressions.append(_tag_will_scope(item))

    outbox_items = []
    # Outbox não possui user_id nem relation_id próprios: exige INNER JOIN
    # fail-closed com will_expressions da mesma instância, do mesmo admin
    # (e.user_id = ADMIN_USER_ID) e sob o mesmo escopo de Relation.
    if outbox_cols and {"id", "agent_instance"}.issubset(expr_cols):
        out_expr_user_sql, out_expr_user_params = _admin_user_clause(expr_cols, prefix="e.")
        out_expr_sql, out_expr_params = personal_scope_clause(
            cursor,
            table="will_expressions",
            relation_id=will_scope.relation_id,
            agent_instance=instance,
            prefix="e.",
        )
        out_expr_strict, out_expr_strict_params = strict_instance_clause(
            cursor, "will_expressions", instance, prefix="e."
        )
        out_strict, out_strict_params = strict_instance_clause(
            cursor, "will_delivery_outbox", instance, prefix="o."
        )
        cursor.execute(
            f"""
            SELECT
                o.id,
                o.will_expression_id,
                o.will_name,
                o.cycle_id,
                o.status,
                o.claimed_by,
                o.payload_json,
                o.receipt_json,
                o.failure_reason,
                {_col_or_null(expr_cols, "relation_id").replace("relation_id", "e.relation_id") if "relation_id" in expr_cols else "NULL AS relation_id"},
                datetime(o.created_at, 'localtime') as created_at,
                datetime(o.delivered_at, 'localtime') as delivered_at
            FROM will_delivery_outbox o
            INNER JOIN will_expressions e
                ON e.id = o.will_expression_id
               AND e.agent_instance = o.agent_instance
            WHERE o.agent_instance = ?{out_expr_user_sql}{out_expr_sql}{out_expr_strict}{out_strict}
            ORDER BY o.created_at DESC, o.id DESC
            LIMIT ?
            """,
            (
                instance,
                *out_expr_user_params,
                *out_expr_params,
                *out_expr_strict_params,
                *out_strict_params,
                _WILL_EXPRESSIONS_LIMIT,
            ),
        )
        for row in cursor.fetchall():
            item = dict(row)
            raw_payload = item.pop("payload_json", None)
            raw_receipt = item.pop("receipt_json", None)
            claimed_by = item.pop("claimed_by", None)
            raw_failure = item.pop("failure_reason", None)
            # Nunca loga o texto enviado; extrai apenas payload.text.
            item["payload_text"] = _extract_outbox_text(raw_payload)
            item["channel"] = _extract_outbox_channel(raw_receipt, claimed_by)
            item["failure_code"] = _safe_outbox_failure_code(raw_failure)
            outbox_items.append(_tag_will_scope(item))

    nav = instance_nav_context(db, request, admin, explicit=selected or "")
    return templates.TemplateResponse("dashboards/will_expressions.html", {
        "request": request,
        "expressions": expressions,
        "outbox_items": outbox_items,
        "limit": _WILL_EXPRESSIONS_LIMIT,
        "admin_relation_resolved": bool(will_scope.relation_id),
        "expression_scope_counts": _will_scope_counts(expressions),
        "outbox_scope_counts": _will_scope_counts(outbox_items),
        "active_nav": "will_expressions",
        "agent_instance": instance,
        **nav,
    })

# ============================================================
# JUNG LAB - SISTEMA DE RUMINAÇÃO (Admin Dashboard)
# ============================================================
