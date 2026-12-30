import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple


DEFAULT_ADMIN_USER_ID = "367f9e509e396d51"
DEFAULT_AGENT_INSTANCE = "jung_v1"

# R3c read-only resumption assessment. It has its own explicit CLI (no
# environment-backed defaults for scope) and is dispatched BEFORE the generic
# parser below, so every other probe keeps its current parser, registry and
# output byte for byte.
RESUMPTION_PROBE = "resumption"
MCP_SCOPE_PROBE = "mcp_scope"


def resolve_default_db_path() -> str:
    data_dir = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if not data_dir:
        data_dir = "/data" if os.path.exists("/data") else "./data"
    sqlite_path = os.getenv("SQLITE_DB_PATH")
    if sqlite_path:
        if os.path.isabs(sqlite_path):
            return sqlite_path
        return os.path.join(data_dir, os.path.basename(sqlite_path))
    return os.path.join(data_dir, "jung_hybrid.db")


def resolve_default_world_cache_path() -> str:
    candidates = []
    agent_instance = os.getenv("AGENT_INSTANCE") or os.getenv("INSTANCE_ID") or DEFAULT_AGENT_INSTANCE
    instance_slug = "".join(
        character if character.isalnum() or character in "_.-" else "_"
        for character in agent_instance
    ).strip("._") or "instance"
    volume_dir = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if volume_dir:
        candidates.append(os.path.join(volume_dir, f"world_state_cache.{instance_slug}.json"))
        candidates.append(os.path.join(volume_dir, "world_state_cache.json"))
    candidates.extend(
        [
            f"/data/world_state_cache.{instance_slug}.json",
            "/data/world_state_cache.json",
            f"./data/world_state_cache.{instance_slug}.json",
            "./data/world_state_cache.json",
        ]
    )
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def connect_read_only(db_path: str) -> sqlite3.Connection:
    if isinstance(db_path, os.PathLike):
        raw = os.fspath(db_path)
    elif isinstance(db_path, str):
        raw = db_path
    else:
        raw = ""
    if not isinstance(raw, str) or not raw:
        raise sqlite3.OperationalError("unable to open database file")
    try:
        resolved = Path(raw).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise sqlite3.OperationalError("unable to open database file") from None
    if not resolved.is_file():
        raise sqlite3.OperationalError("unable to open database file")
    uri = f"{resolved.as_uri()}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def rows_to_dicts(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(row) for row in rows]


def table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    )
    return cursor.fetchone() is not None


def table_columns(cursor: sqlite3.Cursor, table: str) -> List[str]:
    if not table_exists(cursor, table):
        return []
    cursor.execute(f"PRAGMA table_info({table})")
    return [row["name"] for row in cursor.fetchall()]


def _relation_scope(
    columns: Sequence[str],
    scope_kind: str,
    relation_id: Optional[str],
) -> Optional[tuple[List[str], List[Any]]]:
    """Escopo de Relation adaptado às colunas da própria tabela.

    - A coluna de relação pode ser `relation_id` (ruminação/Will) ou
      `origin_relation_id` (sonhos, lacunas, identidade) — cada tabela usa a
      sua; relation pedida sem coluna correspondente é fail-closed (`None`).
    - Em tabelas **sem** `scope_kind`, o escopo global precisa excluir os
      registros relacionais (`<col> IS NULL`), senão o global mistura
      conteúdo privado de relações (P2 da revisão do PR #54).
    """
    clauses: List[str] = []
    params: List[Any] = []
    if "scope_kind" in columns:
        clauses.append("scope_kind = ?")
        params.append(scope_kind)
    relation_column = (
        "relation_id"
        if "relation_id" in columns
        else "origin_relation_id"
        if "origin_relation_id" in columns
        else None
    )
    if relation_id:
        if relation_column is None:
            return None
        clauses.append(f"{relation_column} = ?")
        params.append(relation_id)
    elif relation_column is not None and "scope_kind" not in columns:
        clauses.append(f"{relation_column} IS NULL")
    return clauses, params


def _will_scope_filter(
    cursor: sqlite3.Cursor,
    table: str,
    args: argparse.Namespace,
) -> tuple[str, List[Any]]:
    """Build a read-only WILL scope filter without widening relation access."""
    columns = set(table_columns(cursor, table))
    scope_kind = getattr(args, "scope_kind", "global")
    relation_id = getattr(args, "relation_id", None)
    if scope_kind == "relation" and not relation_id:
        return " AND 1 = 0", []

    clauses: List[str] = []
    params: List[Any] = []
    if "agent_instance" in columns:
        clauses.append("agent_instance = ?")
        params.append(getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE))
    relation_clauses = _relation_scope(columns, scope_kind, relation_id)
    if relation_clauses is None:
        return " AND 1 = 0", []
    clauses.extend(relation_clauses[0])
    params.extend(relation_clauses[1])
    return (" AND " + " AND ".join(clauses), params) if clauses else ("", [])


def count_rows(cursor: sqlite3.Cursor, table: str, where: str = "", params: Sequence[Any] = ()) -> int:
    if not table_exists(cursor, table):
        return 0
    query = f"SELECT COUNT(*) AS count FROM {table}"
    if where:
        query += f" WHERE {where}"
    cursor.execute(query, tuple(params))
    row = cursor.fetchone()
    return int(row["count"] if row else 0)


def json_or_empty(raw: Optional[str], fallback: Any) -> Any:
    try:
        return json.loads(raw) if raw else fallback
    except Exception:
        return fallback


def fetch_recent(
    cursor: sqlite3.Cursor,
    table: str,
    columns: Sequence[str],
    *,
    where: str = "",
    params: Sequence[Any] = (),
    order_by: str = "id DESC",
    limit: int = 5,
) -> List[Dict[str, Any]]:
    available = table_columns(cursor, table)
    selected = [column for column in columns if column in available]
    if not selected:
        return []
    query = f"SELECT {', '.join(selected)} FROM {table}"
    if where:
        query += f" WHERE {where}"
    if order_by:
        query += f" ORDER BY {order_by}"
    query += " LIMIT ?"
    cursor.execute(query, (*tuple(params), limit))
    return rows_to_dicts(cursor.fetchall())


def grouped_counts(
    cursor: sqlite3.Cursor,
    table: str,
    group_column: str,
    *,
    where: str = "",
    params: Sequence[Any] = (),
) -> List[Dict[str, Any]]:
    if group_column not in table_columns(cursor, table):
        return []
    query = f"SELECT {group_column} AS key, COUNT(*) AS count FROM {table}"
    if where:
        query += f" WHERE {where}"
    query += f" GROUP BY {group_column} ORDER BY count DESC"
    cursor.execute(query, tuple(params))
    return rows_to_dicts(cursor.fetchall())


def search_terms(
    cursor: sqlite3.Cursor,
    table: str,
    columns: Sequence[str],
    terms: Sequence[str],
    *,
    user_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
    scope_kind: str = "global",
    limit: int = 5,
) -> Dict[str, Any]:
    available = table_columns(cursor, table)
    selected_columns = [column for column in columns if column in available]
    if not selected_columns:
        return {"count": 0, "rows": []}

    # T2-28 (corte E): escopo fail-closed — coluna de escopo presente exige o
    # valor correspondente; sem valor a busca não retorna nada (mesmo critério
    # de _will_scope_filter). Relation sem id também é fail-closed.
    if scope_kind == "relation" and not relation_id:
        return {"count": 0, "rows": []}
    clauses: List[str] = []
    params: List[Any] = []
    if "user_id" in available:
        if not user_id:
            return {"count": 0, "rows": []}
        clauses.append("user_id = ?")
        params.append(user_id)
    if "agent_instance" in available:
        if not agent_instance:
            return {"count": 0, "rows": []}
        clauses.append("agent_instance = ?")
        params.append(agent_instance)
    relation_clauses = _relation_scope(available, scope_kind, relation_id)
    if relation_clauses is None:
        return {"count": 0, "rows": []}
    clauses.extend(relation_clauses[0])
    params.extend(relation_clauses[1])

    term_clauses = []
    for term in terms:
        for column in selected_columns:
            term_clauses.append(f"LOWER(COALESCE({column}, '')) LIKE ?")
            params.append(f"%{term.lower()}%")
    if term_clauses:
        clauses.append("(" + " OR ".join(term_clauses) + ")")

    where = " AND ".join(clauses)
    count = count_rows(cursor, table, where, params)
    order_by = "id DESC" if "id" in available else ""
    rows = fetch_recent(
        cursor,
        table,
        ["id", *selected_columns, "created_at", "updated_at", "timestamp", "crystallized_at", "first_detected_at"],
        where=where,
        params=params,
        order_by=order_by,
        limit=limit,
    )
    return {"count": count, "rows": rows}


def query_dreams(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    # T2-28 (corte E): sondagem de dreams exige escopo de instância além do
    # user_id — usa o mesmo helper fail-closed do resto do probe.
    scope_where, scope_params = _will_scope_filter(cursor, "agent_dreams", args)
    cursor.execute(
        f"""
        SELECT
            id,
            user_id,
            symbolic_theme,
            extracted_insight,
            status,
            created_at,
            delivered_at,
            image_url
        FROM agent_dreams
        WHERE user_id = ?
        {scope_where}
        ORDER BY id DESC
        LIMIT ?
        """,
        (args.user_id, *scope_params, args.limit),
    )
    return {
        "probe": "dreams",
        "user_id": args.user_id,
        "count": args.limit,
        "rows": rows_to_dicts(cursor.fetchall()),
    }


def query_loop(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    cursor.execute(
        """
        SELECT *
        FROM consciousness_loop_state
        ORDER BY id DESC
        LIMIT 1
        """
    )
    row = cursor.fetchone()
    state = dict(row) if row else None

    cursor.execute(
        """
        SELECT
            id,
            cycle_id,
            phase,
            trigger_source,
            status,
            started_at,
            completed_at,
            output_summary,
            warnings_json,
            errors_json
        FROM consciousness_loop_phase_results
        ORDER BY id DESC
        LIMIT ?
        """,
        (args.limit,),
    )
    post_commit_effects = []
    if table_exists(cursor, "consciousness_loop_post_commit_effects"):
        cursor.execute("""SELECT phase_result_id, cycle_id, phase, integration_version, integration_at,
            integration_attempts, integration_next_at, integration_error
            FROM consciousness_loop_post_commit_effects WHERE agent_instance = ?
            ORDER BY phase_result_id DESC LIMIT ?""", (args.agent_instance, args.limit))
        post_commit_effects = rows_to_dicts(cursor.fetchall())
        for effect in post_commit_effects:
            effect["requires_reconciliation"] = (
                effect["integration_at"] is None and int(effect["integration_attempts"] or 0) >= 5
            )
    return {
        "probe": "loop",
        "state": state,
        "recent_phase_results": rows_to_dicts(cursor.fetchall()),
        "working_memory": query_working_memory_summary(cursor, args),
        "post_commit_effects": post_commit_effects,
    }


def query_phase_pulses(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    phase_columns = table_columns(cursor, "consciousness_phase_config")
    pulse_columns = table_columns(cursor, "consciousness_phase_pulses")
    required_pulse_columns = [
        "cycle_id",
        "agent_instance",
        "phase",
        "pulse_index",
        "pulse_count",
        "scheduled_at",
        "executed_at",
        "status",
        "attempts",
        "phase_result_id",
    ]

    phase_config: List[Dict[str, Any]] = []
    if phase_columns:
        selected = [
            column
            for column in [
                "phase",
                "enabled",
                "order_index",
                "default_duration_minutes",
                "retry_limit",
                "cooldown_minutes",
                "pulse_count",
                "updated_at",
            ]
            if column in phase_columns
        ]
        cursor.execute(
            f"SELECT {', '.join(selected)} FROM consciousness_phase_config ORDER BY order_index ASC"
        )
        phase_config = rows_to_dicts(cursor.fetchall())

    recent_pulses: List[Dict[str, Any]] = []
    status_counts: List[Dict[str, Any]] = []
    if pulse_columns:
        recent_pulses = fetch_recent(
            cursor,
            "consciousness_phase_pulses",
            [
                "id",
                "cycle_id",
                "agent_instance",
                "phase",
                "pulse_index",
                "pulse_count",
                "scheduled_at",
                "executed_at",
                "status",
                "attempts",
                "phase_result_id",
                "last_error",
                "updated_at",
            ],
            where="agent_instance = ?",
            params=(args.agent_instance,),
            order_by="scheduled_at DESC, id DESC",
            limit=args.limit,
        )
        for pulse in recent_pulses:
            pulse["requires_review"] = pulse.get("status") in {"interrupted", "exhausted"}
        status_counts = grouped_counts(
            cursor,
            "consciousness_phase_pulses",
            "status",
            where="agent_instance = ?",
            params=(args.agent_instance,),
        )

    return {
        "probe": "phase_pulses",
        "agent_instance": args.agent_instance,
        "schema": {
            "phase_config_available": bool(phase_columns),
            "phase_config_has_pulse_count": "pulse_count" in phase_columns,
            "pulse_table_available": bool(pulse_columns),
            "pulse_table_has_required_columns": all(column in pulse_columns for column in required_pulse_columns),
            "missing_pulse_columns": [
                column for column in required_pulse_columns if column not in pulse_columns
            ],
        },
        "phase_config": phase_config,
        "pulse_status_counts": status_counts,
        "recent_pulses": recent_pulses,
    }


def _parse_working_memory_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    for row in rows:
        row["source_refs"] = json_or_empty(row.pop("source_refs_json", None), [])
        row["metadata"] = json_or_empty(row.pop("metadata_json", None), {})
    return rows


def query_working_memory_summary(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    table = "working_memory_items"
    if not table_exists(cursor, table):
        return {
            "available": False,
            "active_counts": [],
            "recent_active": [],
            "recent_broadcasts": [],
        }

    active_counts = grouped_counts(
        cursor,
        table,
        "item_type",
        where="agent_instance = ? AND status = 'active'",
        params=(args.agent_instance,),
    )
    recent_active = fetch_recent(
        cursor,
        table,
        [
            "id",
            "cycle_id",
            "phase",
            "item_type",
            "status",
            "title",
            "summary",
            "priority",
            "source_refs_json",
            "metadata_json",
            "created_at",
            "updated_at",
        ],
        where="agent_instance = ? AND status = 'active'",
        params=(args.agent_instance,),
        order_by="priority DESC, updated_at DESC, id DESC",
        limit=args.limit,
    )
    return {
        "available": True,
        "active_counts": active_counts,
        "recent_active": _parse_working_memory_rows(recent_active),
        "recent_broadcasts": query_working_memory_broadcasts(cursor, args),
    }


def query_working_memory_broadcasts(cursor: sqlite3.Cursor, args: argparse.Namespace) -> List[Dict[str, Any]]:
    table = "working_memory_broadcasts"
    if not table_exists(cursor, table):
        return []
    rows = fetch_recent(
        cursor,
        table,
        [
            "id",
            "cycle_id",
            "from_phase",
            "to_phase",
            "focus_items_json",
            "fringe_items_json",
            "created_at",
        ],
        where="agent_instance = ?",
        params=(args.agent_instance,),
        order_by="id DESC",
        limit=args.limit,
    )
    for row in rows:
        focus_items = json_or_empty(row.pop("focus_items_json", None), [])
        fringe_items = json_or_empty(row.pop("fringe_items_json", None), [])
        row["focus_count"] = len(focus_items)
        row["fringe_count"] = len(fringe_items)
        row["focus_items"] = focus_items[:3]
        row["fringe_items"] = fringe_items[:3]
    return rows


def query_working_memory(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    summary = query_working_memory_summary(cursor, args)
    return {
        "probe": "working_memory",
        "agent_instance": args.agent_instance,
        **summary,
    }


def query_goals(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    if not table_exists(cursor, "goal_threads"):
        return {
            "probe": "goals",
            "available": False,
            "agent_instance": args.agent_instance,
            "threads": [],
        }

    threads = fetch_recent(
        cursor,
        "goal_threads",
        [
            "id",
            "agent_instance",
            "cycle_id",
            "status",
            "drive",
            "title",
            "objective",
            "source_refs_json",
            "created_at",
            "updated_at",
            "closed_at",
        ],
        where="agent_instance = ?",
        params=(args.agent_instance,),
        order_by="updated_at DESC, id DESC",
        limit=args.limit,
    )
    for thread in threads:
        thread["source_refs"] = json_or_empty(thread.pop("source_refs_json", None), [])
        if table_exists(cursor, "goal_steps"):
            cursor.execute(
                """
                SELECT id, goal_id, status, step_order, title, expected_evidence,
                       result_summary, source_refs_json, created_at, completed_at
                FROM goal_steps
                WHERE goal_id = ?
                ORDER BY step_order ASC, id ASC
                """,
                (thread["id"],),
            )
            steps = rows_to_dicts(cursor.fetchall())
            for step in steps:
                step["source_refs"] = json_or_empty(step.pop("source_refs_json", None), [])
            thread["steps"] = steps
        else:
            thread["steps"] = []

    action_runs: List[Dict[str, Any]] = []
    if table_exists(cursor, "controlled_action_runs"):
        action_runs = fetch_recent(
            cursor,
            "controlled_action_runs",
            [
                "id",
                "agent_instance",
                "action_type",
                "status",
                "goal_id",
                "step_id",
                "knowledge_gap_id",
                "summary",
                "source_refs_json",
                "evidence_json",
                "metadata_json",
                "created_at",
                "updated_at",
                "completed_at",
            ],
            where="agent_instance = ?",
            params=(args.agent_instance,),
            order_by="updated_at DESC, id DESC",
            limit=args.limit,
        )
        for action in action_runs:
            action["source_refs"] = json_or_empty(action.pop("source_refs_json", None), [])
            action["evidence"] = json_or_empty(action.pop("evidence_json", None), {})
            action["metadata"] = json_or_empty(action.pop("metadata_json", None), {})

    return {
        "probe": "goals",
        "available": True,
        "agent_instance": args.agent_instance,
        "threads": threads,
        "action_runs": action_runs,
    }


def query_will(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    columns = table_columns(cursor, "agent_will_states")
    agent_stance_select = "agent_stance," if "agent_stance" in columns else "NULL AS agent_stance,"
    scope_select = ", ".join(
        column if column in columns else f"NULL AS {column}"
        for column in ("agent_instance", "relation_id", "scope_kind")
    )
    scope_where, scope_params = _will_scope_filter(cursor, "agent_will_states", args)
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
            {agent_stance_select}
            {scope_select},
            created_at,
            updated_at
        FROM agent_will_states
        WHERE user_id = ?
        {scope_where}
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (args.user_id, *scope_params, args.limit),
    )
    rows = rows_to_dicts(cursor.fetchall())
    for row in rows:
        raw = row.get("source_summary_json")
        try:
            row["source_summary"] = json.loads(raw) if raw else {}
        except Exception:
            row["source_summary"] = {}
        diag = (
            row["source_summary"].get("r3b_diagnostics")
            if isinstance(row["source_summary"], dict)
            else None
        ) or {}
        status = str(row.get("status") or "")
        if status in {"fallback", "preliminary_fallback"}:
            default_epistemic = "heuristic_contingency"
        elif status == "preliminary_generated":
            default_epistemic = "preliminary_deliberation"
        else:
            default_epistemic = "validated_deliberation"
        row["epistemic_status"] = diag.get("epistemic_status") or default_epistemic
        row["fallback_reason"] = diag.get("fallback_reason")
        row["r3b_diagnostics"] = diag

    from engines.fallback_diagnostics import compute_table_fallback_telemetry

    telemetry = compute_table_fallback_telemetry(
        cursor,
        table="agent_will_states",
        user_id=args.user_id,
        where_clause=scope_where,
        where_params=scope_params,
    )
    return {
        "probe": "will",
        "user_id": args.user_id,
        "agent_instance": getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE),
        "relation_id": getattr(args, "relation_id", None),
        "scope_kind": getattr(args, "scope_kind", "global"),
        "fallback_telemetry": telemetry,
        "rows": rows,
    }


def query_expressions(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    """Read expression lifecycle metadata without exposing delivery payloads."""
    if not table_exists(cursor, "will_expressions"):
        return {
            "probe": "expressions",
            "available": False,
            "agent_instance": getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE),
            "user_id": args.user_id,
            "rows": [],
        }

    scope_where, scope_params = _will_scope_filter(cursor, "will_expressions", args)
    columns = table_columns(cursor, "will_expressions")
    event_field = "delivery_event_id" if "delivery_event_id" in columns else "NULL AS delivery_event_id"
    effect_field = "pressure_effect_at" if "pressure_effect_at" in columns else "NULL AS pressure_effect_at"
    recovery_fields = ", ".join(
        name if name in columns else f"NULL AS {name}"
        for name in ("phase_integration_at", "recovery_attempts", "recovery_next_at", "recovery_error")
    )
    proactive_fields = ", ".join(
        name if name in columns else f"NULL AS {name}"
        for name in ("proactive_record_version", "proactive_recorded_at", "proactive_conversation_id", "proactive_approach_id")
    )
    cursor.execute(
        f"""
        SELECT
            id,
            {event_field},
            {effect_field},
            {recovery_fields},
            {proactive_fields},
            agent_instance,
            relation_id,
            scope_kind,
            user_id,
            cycle_id,
            will_name,
            capability_key,
            gate_level,
            cost_class,
            status,
            reason,
            intent_json,
            prepared_payload_json,
            created_at,
            updated_at
        FROM will_expressions
        WHERE user_id = ?
        {scope_where}
        ORDER BY updated_at DESC, id DESC
        LIMIT ?
        """,
        (args.user_id, *scope_params, args.limit),
    )
    rows = rows_to_dicts(cursor.fetchall())
    for row in rows:
        intent = json_or_empty(row.pop("intent_json", None), {})
        row.pop("reason", None)
        row.pop("prepared_payload_json", None)
        row["intent"] = {
            key: intent.get(key)
            for key in (
                "objective",
                "action_proposed",
                "decision_reason",
                "risk",
                "pressure_snapshot",
                "will_snapshot",
            )
            if key in intent
        }
        row["has_prepared_delivery"] = bool(row.get("status") in {"prepared", "delivering", "completed"})
        row["requires_reconciliation"] = row.get("status") in {"delivery_uncertain", "preparation_uncertain"}
        row["pressure_integration_pending"] = (
            row.get("status") in {"completed", "failed"}
            and row.get("delivery_event_id") is not None
            and not row.get("pressure_effect_at")
        )
        row["phase_integration_pending"] = (
            row.get("status") in {"completed", "failed"}
            and row.get("delivery_event_id") is not None
            and not row.get("phase_integration_at")
        )
        row["proactive_record_pending"] = (
            row.get("status") == "completed"
            and row.get("capability_key") == "relacionar_proactive_message"
            and not row.get("proactive_recorded_at")
        )
        row["proactive_legacy_requires_review"] = (
            row["proactive_record_pending"] and int(row.get("proactive_record_version") or 0) != 1
        )
        row["recovery_exhausted"] = (
            (row["pressure_integration_pending"] or row["phase_integration_pending"]
             or row["proactive_record_pending"])
            and int(row.get("recovery_attempts") or 0) >= 5
        )
        row["requires_reconciliation"] = row["requires_reconciliation"] or row["recovery_exhausted"] or (
            row.get("status") == "completed" and row.get("delivery_event_id") is None
        )
        if table_exists(cursor, "will_proactive_effects"):
            cursor.execute("""SELECT effect, status, claimed_at, updated_at, error_type
                FROM will_proactive_effects WHERE expression_id = ? ORDER BY effect""", (row["id"],))
            row["proactive_effects"] = rows_to_dicts(cursor.fetchall())
            row["proactive_effects_require_review"] = any(
                item["status"] in {"running", "uncertain"} for item in row["proactive_effects"]
            )
        else:
            row["proactive_effects"] = []
            row["proactive_effects_require_review"] = False
        if table_exists(cursor, "will_expression_receipts"):
            cursor.execute(
                """
                SELECT id, status, result_code, created_at
                FROM will_expression_receipts
                WHERE expression_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (row["id"], args.limit),
            )
            row["receipts"] = rows_to_dicts(cursor.fetchall())
        else:
            row["receipts"] = []

    return {
        "probe": "expressions",
        "available": True,
        "agent_instance": getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE),
        "user_id": args.user_id,
        "relation_id": getattr(args, "relation_id", None),
        "scope_kind": getattr(args, "scope_kind", "global"),
        "rows": rows,
    }


def query_phase_satisfaction(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    """Read phase arbitration receipts without exposing expression payloads."""
    if not table_exists(cursor, "will_phase_satisfactions"):
        return {
            "probe": "phase_satisfaction",
            "available": False,
            "agent_instance": getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE),
            "rows": [],
        }

    scope_where, scope_params = _will_scope_filter(cursor, "will_phase_satisfactions", args)
    rows = fetch_recent(
        cursor,
        "will_phase_satisfactions",
        [
            "id",
            "agent_instance",
            "relation_id",
            "scope_kind",
            "cycle_id",
            "phase",
            "expression_id",
            "will_name",
            "capability_key",
            "status",
            "quality",
            "source_ref",
            "result_code",
            "valid_until",
            "consumed_by_phase_pulse_id",
            "consumed_at",
            "evidence_version",
            "reserved_by_phase_pulse_id",
            "reserved_at",
            "phase_result_id",
            "integration_version",
            "integration_at",
            "integration_attempts",
            "integration_next_at",
            "integration_error",
            "created_at",
            "updated_at",
        ],
        where="1 = 1" + scope_where,
        params=scope_params,
        order_by="updated_at DESC, id DESC",
        limit=args.limit,
    )
    return {
        "probe": "phase_satisfaction",
        "available": True,
        "agent_instance": getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE),
        "relation_id": getattr(args, "relation_id", None),
        "scope_kind": getattr(args, "scope_kind", "global"),
        "rows": rows,
    }


def query_relational_state(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    if not table_exists(cursor, "relational_state"):
        return {
            "probe": "relational_state",
            "available": False,
            "assessment": "relational_state table is not available",
            "rows": [],
        }

    cursor.execute(
        """
        SELECT
            id,
            agent_instance,
            user_id,
            snapshot_date,
            cadence_baseline_hours,
            last_contact_at,
            silence_delta_hours,
            affective_tone_recent_json,
            recurring_themes_json,
            agent_stance,
            source_refs_json,
            notes,
            created_at,
            updated_at
        FROM relational_state
        WHERE agent_instance = ? AND user_id = ?
        ORDER BY snapshot_date DESC, id DESC
        LIMIT ?
        """,
        (args.agent_instance, args.user_id, args.limit),
    )
    rows = rows_to_dicts(cursor.fetchall())
    for row in rows:
        row["affective_tone_recent"] = json_or_empty(
            row.pop("affective_tone_recent_json", None),
            {},
        )
        row["recurring_themes"] = json_or_empty(
            row.pop("recurring_themes_json", None),
            [],
        )
        row["source_refs"] = json_or_empty(row.pop("source_refs_json", None), [])

    return {
        "probe": "relational_state",
        "available": True,
        "agent_instance": args.agent_instance,
        "user_id": args.user_id,
        "rows": rows,
    }



def query_relations(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    """Read the relation registry without exposing unrelated participant data."""
    if not table_exists(cursor, "agent_relations"):
        return {
            "probe": "relations",
            "available": False,
            "agent_instance": args.agent_instance,
            "total": 0,
            "rows": [],
        }

    where = ["agent_instance = ?"]
    params: List[Any] = [args.agent_instance]

    cursor.execute(
        f"""
        SELECT relation_id, agent_instance, org_id, participant_user_id,
               relation_type, role, status, consent_status, consented_at,
               revoked_at, scope_json, cadence_baseline_hours,
               last_interaction_at, metadata_json, created_at, updated_at
        FROM agent_relations
        WHERE {' AND '.join(where)}
        ORDER BY updated_at DESC, relation_id DESC
        LIMIT ?
        """,
        (*params, args.limit),
    )
    rows = rows_to_dicts(cursor.fetchall())
    for row in rows:
        row["scope"] = json_or_empty(row.pop("scope_json", None), {})
        row["metadata"] = json_or_empty(row.pop("metadata_json", None), {})

    count_where = "agent_instance = ?"
    count_params: List[Any] = [args.agent_instance]
    return {
        "probe": "relations",
        "available": True,
        "agent_instance": args.agent_instance,
        "scope": "instance_relations",
        "total": count_rows(cursor, "agent_relations", count_where, count_params),
        "status_counts": grouped_counts(
            cursor, "agent_relations", "status", where=count_where, params=count_params
        ),
        "consent_counts": grouped_counts(
            cursor, "agent_relations", "consent_status", where=count_where, params=count_params
        ),
        "rows": rows,
    }


def query_availability(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    """Read availability boundaries without exposing conversation or receipt content."""
    if not table_exists(cursor, "agent_availability_states"):
        return {
            "probe": "availability", "available": False,
            "agent_instance": args.agent_instance, "scope_kind": args.scope_kind,
            "relation_id": args.relation_id, "state": None,
        }
    if args.scope_kind == "relation" and not args.relation_id:
        return {
            "probe": "availability", "available": True,
            "agent_instance": args.agent_instance, "scope_kind": args.scope_kind,
            "relation_id": None, "state": None, "reason": "relation_id_required_for_relation_scope",
        }
    scope_key = f"relation:{args.relation_id}" if args.scope_kind == "relation" else "global"
    row = cursor.execute(
        """SELECT agent_instance, relation_id, scope_kind, status,
                  contact_window_start_at, contact_window_end_at, refractory_until,
                  recovery_at, turn_budget, turns_used, depth_budget, depth_used,
                  relational_reserve, relational_reserve_max, relational_reserve_threshold,
                  relational_recovery_per_hour, last_relational_exchange_at,
                  last_contact_at, created_at, updated_at
           FROM agent_availability_states WHERE agent_instance = ? AND scope_key = ?""",
        (args.agent_instance, scope_key),
    ).fetchone()
    state = dict(row) if row else None
    consumption_count = 0
    if table_exists(cursor, "agent_availability_consumptions"):
        consumption_count = count_rows(
            cursor, "agent_availability_consumptions",
            "agent_instance = ? AND scope_key = ?", (args.agent_instance, scope_key),
        )
    decision_counts = grouped_counts(cursor, "agent_availability_decisions", "disposition",
        where="agent_instance = ? AND scope_key = ?", params=(args.agent_instance, scope_key)) if table_exists(cursor, "agent_availability_decisions") else {}
    return {
        "probe": "availability", "available": True,
        "agent_instance": args.agent_instance, "scope_kind": args.scope_kind,
        "relation_id": args.relation_id if args.scope_kind == "relation" else None,
        "state": state, "consumption_count": consumption_count, "decision_counts": decision_counts,
    }


def query_pressure(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    state_columns = table_columns(cursor, "agent_will_pressure_state")
    state_scope_select = ", ".join(
        column if column in state_columns else f"NULL AS {column}"
        for column in ("agent_instance", "relation_id", "scope_kind")
    )
    state_scope_where, state_scope_params = _will_scope_filter(
        cursor, "agent_will_pressure_state", args
    )
    cursor.execute(
        f"""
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
            {state_scope_select},
            created_at,
            updated_at
        FROM agent_will_pressure_state
        WHERE user_id = ?
        {state_scope_where}
        ORDER BY updated_at DESC, id DESC
        LIMIT 1
        """,
        (args.user_id, *state_scope_params),
    )
    row = cursor.fetchone()
    latest = dict(row) if row else None
    if latest:
        raw = latest.get("source_markers_json")
        try:
            latest["source_markers"] = json.loads(raw) if raw else {}
        except Exception:
            latest["source_markers"] = {}

    event_columns = table_columns(cursor, "agent_will_pulse_events")
    event_scope_select = ", ".join(
        column if column in event_columns else f"NULL AS {column}"
        for column in ("agent_instance", "relation_id", "scope_kind")
    )
    event_scope_where, event_scope_params = _will_scope_filter(
        cursor, "agent_will_pulse_events", args
    )
    cursor.execute(
        f"""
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
            {event_scope_select},
            created_at,
            updated_at
        FROM agent_will_pulse_events
        WHERE user_id = ?
        {event_scope_where}
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        """,
        (args.user_id, *event_scope_params, args.limit),
    )
    return {
        "probe": "pressure",
        "user_id": args.user_id,
        "agent_instance": getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE),
        "relation_id": getattr(args, "relation_id", None),
        "scope_kind": getattr(args, "scope_kind", "global"),
        "latest_state": latest,
        "events": rows_to_dicts(cursor.fetchall()),
    }


def fetch_latest_saber_event(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    if not table_exists(cursor, "agent_will_pulse_events"):
        return None
    # T2-28: escopo de instância/relation junto com o user_id.
    scope_where, scope_params = _will_scope_filter(cursor, "agent_will_pulse_events", args)
    columns = table_columns(cursor, "agent_will_pulse_events")
    selected = [
        column
        for column in [
            "id",
            "agent_instance",
            "cycle_id",
            "trigger_source",
            "saber_pressure",
            "relacionar_pressure",
            "expressar_pressure",
            "winning_will",
            "decision_reason",
            "action_attempted",
            "action_summary",
            "status",
            "created_at",
            "updated_at",
        ]
        if column in columns
    ]
    if not selected:
        return None
    cursor.execute(
        f"""
        SELECT {', '.join(selected)}
        FROM agent_will_pulse_events
        WHERE user_id = ?
          {scope_where}
          AND (winning_will = 'saber' OR action_attempted = 'saber_release')
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (args.user_id, *scope_params),
    )
    row = cursor.fetchone()
    return dict(row) if row else None


def _relation_stamped_withheld(cursor: sqlite3.Cursor, table: str, args: argparse.Namespace) -> Optional[int]:
    """Count (never content) of Relation-stamped rows the global scope withholds.

    Since Corte 0 each new meta reading carries the Relation stamp, so the global
    scope (``relation_id IS NULL``) correctly stops listing it. Without this
    count the default probe looked as if no new readings existed. Read-only; the
    rows stay unreadable here: use ``--scope-kind relation --relation-id``.
    """
    columns = set(table_columns(cursor, table))
    if (getattr(args, "scope_kind", "global") != "global"
            or "relation_id" not in columns or "scope_kind" in columns):
        return None
    clauses = ["user_id = ?", "relation_id IS NOT NULL"]
    params: List[Any] = [args.user_id]
    if "agent_instance" in columns:
        clauses.append("agent_instance = ?")
        params.append(getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE))
    cursor.execute(f"SELECT COUNT(*) AS count FROM {table} WHERE {' AND '.join(clauses)}", tuple(params))
    return int(cursor.fetchone()["count"])


def query_meta(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    rows = []
    scope_where = ""
    scope_params: Tuple[Any, ...] = ()
    if table_exists(cursor, "agent_meta_consciousness"):
        columns = table_columns(cursor, "agent_meta_consciousness")
        summary_select = (
            "source_summary_json,"
            if "source_summary_json" in columns
            else "NULL AS source_summary_json,"
        )
        scope_where, scope_params = _will_scope_filter(cursor, "agent_meta_consciousness", args)
        cursor.execute(
            f"""
            SELECT
                id,
                cycle_id,
                phase,
                status,
                dominant_form,
                emergent_shift,
                dominant_gravity,
                blind_spot,
                integration_note,
                internal_questions_json,
                {summary_select}
                trigger_source,
                created_at
            FROM agent_meta_consciousness
            WHERE user_id = ?
            {scope_where}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (args.user_id, *scope_params, args.limit),
        )
        rows = rows_to_dicts(cursor.fetchall())
        for row in rows:
            raw = row.get("internal_questions_json")
            try:
                row["internal_questions"] = json.loads(raw) if raw else []
            except Exception:
                row["internal_questions"] = []
            raw_summary = row.get("source_summary_json")
            try:
                row["source_summary"] = json.loads(raw_summary) if raw_summary else {}
            except Exception:
                row["source_summary"] = {}
            diag = (
                row["source_summary"].get("r3b_diagnostics")
                if isinstance(row["source_summary"], dict)
                else None
            ) or {}
            status = str(row.get("status") or "")
            default_epistemic = (
                "heuristic_contingency" if status == "fallback" else "validated_deliberation"
            )
            row["epistemic_status"] = diag.get("epistemic_status") or default_epistemic
            row["fallback_reason"] = diag.get("fallback_reason")
            row["r3b_diagnostics"] = diag

    from engines.fallback_diagnostics import compute_table_fallback_telemetry

    telemetry = (
        compute_table_fallback_telemetry(
            cursor,
            table="agent_meta_consciousness",
            user_id=args.user_id,
            where_clause=scope_where,
            where_params=scope_params,
        )
        if table_exists(cursor, "agent_meta_consciousness")
        else {}
    )
    double_loop_rows = []
    if table_exists(cursor, "agent_meta_cognition_evaluations"):
        eval_cols = table_columns(cursor, "agent_meta_cognition_evaluations")
        prov_select = (
            "provenance_json,"
            if "provenance_json" in eval_cols
            else "NULL AS provenance_json,"
        )
        cursor.execute(
            f"""
            SELECT id, agent_instance, cycle_id, evaluation_type, resonance_score,
                   coherence_score, biases_detected_json, heuristic_adjustments_json,
                   recommendations_json, {prov_select} summary, created_at
            FROM agent_meta_cognition_evaluations
            WHERE agent_instance = ?
            ORDER BY id DESC LIMIT ?
            """,
            (args.agent_instance, args.limit),
        )
        double_loop_rows = rows_to_dicts(cursor.fetchall())
        for r in double_loop_rows:
            for k in ("biases_detected_json", "heuristic_adjustments_json", "recommendations_json"):
                raw = r.get(k)
                target = k.replace("_json", "")
                try:
                    r[target] = json.loads(raw) if raw else []
                except Exception:
                    r[target] = []
            raw_prov = r.get("provenance_json")
            try:
                prov = json.loads(raw_prov) if raw_prov else {}
            except Exception:
                prov = {}
            r["provenance"] = prov if isinstance(prov, dict) else {}
            r["epistemic_status"] = r["provenance"].get("epistemic_status", "heuristic_reading")
            r["self_validated"] = bool(r["provenance"].get("self_validated", False))

    result = {
        "probe": "meta",
        "user_id": args.user_id,
        "fallback_telemetry": telemetry,
        "rows": rows,
        "double_loop_evaluations": double_loop_rows,
    }
    withheld = (
        _relation_stamped_withheld(cursor, "agent_meta_consciousness", args)
        if table_exists(cursor, "agent_meta_consciousness") else None
    )
    if withheld is not None:
        result["relation_scoped_readings_withheld"] = withheld
        if withheld:
            result["scope_hint"] = "global scope withholds Relation-stamped readings; use --scope-kind relation --relation-id <id>"
    return result


def query_world(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    cache_path = Path(args.world_cache_path)
    cache_data: Dict[str, Any] = {}
    if cache_path.exists():
        try:
            cache_data = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache_data = {}
    return {
        "probe": "world",
        "cache_path": str(cache_path),
        "state_version": cache_data.get("state_version"),
        "current_time": cache_data.get("current_time"),
        "atmosphere": cache_data.get("atmosphere"),
        "dominant_tensions": cache_data.get("dominant_tensions"),
        "will_bias_summary": cache_data.get("will_bias_summary"),
        "knowledge_resolution_summary": cache_data.get("knowledge_resolution_summary"),
        "knowledge_gap": cache_data.get("knowledge_gap"),
        "knowledge_source_decision": cache_data.get("knowledge_source_decision"),
        "latent_probe_summary": cache_data.get("latent_probe_summary"),
        "dynamic_queries": cache_data.get("dynamic_queries"),
        "firecrawl_enabled": cache_data.get("firecrawl_enabled"),
        "firecrawl_available": cache_data.get("firecrawl_available"),
        "firecrawl_used": cache_data.get("firecrawl_used"),
        "firecrawl_urls": cache_data.get("firecrawl_urls"),
        "firecrawl_findings": cache_data.get("firecrawl_findings"),
        "firecrawl_errors": cache_data.get("firecrawl_errors"),
        "knowledge_findings": cache_data.get("knowledge_findings"),
        "knowledge_seed": cache_data.get("knowledge_seed"),
        "knowledge_journal_entry": cache_data.get("knowledge_journal_entry"),
        "knowledge_gap_closure": cache_data.get("knowledge_gap_closure"),
        "epistemic_object": cache_data.get("epistemic_object"),
        "epistemic_receipts": cache_data.get("epistemic_receipts"),
        "epistemic_longitudinal_summary": cache_data.get("epistemic_longitudinal_summary"),
        "work_seeds": cache_data.get("work_seeds"),
        "hobby_seeds": cache_data.get("hobby_seeds"),
    }


def query_knowledge_gaps(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    table = "knowledge_gaps"
    if not table_exists(cursor, table):
        return {
            "probe": "knowledge_gaps",
            "available": False,
            "active": [],
            "closed": [],
        }

    scope_where, scope_params = _will_scope_filter(cursor, table, args)
    active = fetch_recent(
        cursor,
        table,
        [
            "id",
            "topic",
            "the_gap",
            "importance_score",
            "source_origin",
            "knowledge_kind",
            "target_area",
            "target_scope",
            "status",
            "created_at",
        ],
        where=f"user_id = ? {scope_where} AND status = 'open'",
        params=(args.user_id, *scope_params),
        order_by="importance_score DESC, created_at DESC, id DESC",
        limit=args.limit,
    )
    closed = fetch_recent(
        cursor,
        table,
        [
            "id",
            "topic",
            "the_gap",
            "status",
            "closure_summary",
            "closure_journal_entry",
            "closure_source_type",
            "closure_source_id",
            "closure_evidence_json",
            "resolved_at",
        ],
        where=f"user_id = ? {scope_where} AND status = 'resolved'",
        params=(args.user_id, *scope_params),
        order_by="resolved_at DESC, id DESC",
        limit=args.limit,
    )
    for row in closed:
        row["closure_evidence"] = json_or_empty(row.pop("closure_evidence_json", None), {})
    return {
        "probe": "knowledge_gaps",
        "available": True,
        "user_id": args.user_id,
        "active": active,
        "closed": closed,
    }


# ---------------------------------------------------------------------------
# F-5d — admissao global observavel (metadados, sem conteudo)
# ---------------------------------------------------------------------------
# Codigos de recusa do contrato ``assess_global_admission``. Mesma disciplina
# da PR #67: so sai o que esta nesta lista; qualquer outro valor vira None e
# ``has_admission_refusal`` continua True para nao esconder a recusa.
ALLOWED_ADMISSION_REASONS = frozenset(
    {
        "relation_instance_unverified",
        "relation_from_other_instance",
        "private_derived_without_relation",
        "relation_route_without_relation",
        "consent_not_granted",
        "global_interiority_not_granted",
        "relation_not_active",
        "missing_provenance",
        "public_source_kind_missing",
        "route_mismatch_use_relation_route",
        "public_source_kind_not_allowed",
        "public_source_not_identified",
    }
)


ALLOWED_SOURCE_KINDS = frozenset({"conversation", "world", "goal_manager"})
# `investigating` e `rejected` sao estados gravados pelo proprio agente
# (`jung_proactive_advanced.py`, `knowledge_gaps.close_*`) — estavam
# faltando e perdiam agrupamento em `null` (P2 da revisao).
ALLOWED_GAP_STATUSES = frozenset(
    {"open", "resolved", "investigating", "rejected"}
)
ALLOWED_ORIGIN_CLASSES = frozenset(
    {"relation_private", "instance_global", "authorized_aggregate", "legacy_unscoped"}
)
ALLOWED_OWNERSHIP_CLASSES = ALLOWED_ORIGIN_CLASSES
ALLOWED_RELATION_STATUSES = frozenset({"active", "paused", "revoked", "archived"})
ALLOWED_CONSENT_STATUSES = frozenset({"pending", "granted", "revoked"})


def _source_kind_view(raw: Any) -> Optional[str]:
    """Devolve o ``source_kind`` do sistema ou ``None``.

    P2 (09/11/2026): valor legado arbitrario NUNCA sai integral — a lista
    de motivos permitidos nao protegia este campo. Mesma disciplina da
    PR #67: so sai o que esta na lista explicita.
    """
    if raw in (None, ""):
        return None
    if str(raw) in ALLOWED_SOURCE_KINDS:
        return str(raw)
    return None


def _sanitize_categorical_counts(
    rows: List[Dict[str, Any]],
    allowed: Iterable[str],
    *,
    out_field: str = "key",
) -> Tuple[List[Dict[str, Any]], int]:
    """Agrupa por valor PERMITIDO; desconhecido vira ``None`` — o texto
    original nunca sai. Devolve ``(contagens, total_desconhecido)``."""
    allowed_set = set(allowed)
    merged: Dict[Optional[str], int] = {}
    unknown = 0
    for row in rows:
        raw = row.get("key")
        count = int(row.get("count") or 0)
        if raw in (None, ""):
            merged[None] = merged.get(None, 0) + count
            continue
        if str(raw) in allowed_set:
            merged[str(raw)] = merged.get(str(raw), 0) + count
        else:
            unknown += count
            merged[None] = merged.get(None, 0) + count
    out = [
        {out_field: key, "count": count}
        for key, count in sorted(
            merged.items(), key=lambda item: (-item[1], str(item[0]))
        )
    ]
    return out, unknown


def _sanitize_source_kind_counts(
    rows: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int]:
    """Agrupa por ``source_kind`` conhecido; desconhecidos sem texto."""
    return _sanitize_categorical_counts(
        rows, ALLOWED_SOURCE_KINDS, out_field="source_kind"
    )


def _admission_reason_view(raw: Any) -> Tuple[Optional[str], bool]:
    """Devolve ``(codigo_permitido, ha_recusa)`` de um ``admission_refused``.

    Espelha ``_queue_error_view`` (PR #67): so a lista permitida passa;
    desconhecido vira ``None`` sem perder o fato de que houve recusa.
    """
    if raw in (None, ""):
        return None, False
    if str(raw) in ALLOWED_ADMISSION_REASONS:
        return str(raw), True
    return None, True


def _instance_only_filter(
    cursor: sqlite3.Cursor, table: str, args: argparse.Namespace
) -> tuple[str, List[Any]]:
    """Filtro de tenancy SEM clausula de Relation.

    Contagens e integridade precisam do panorama inteiro — incluir a
    restricao de Relation esconderia justamente o que esta sonda mede.
    So instancia; nenhum conteudo sai por aqui (mesmo motivo documentado
    em ``scope_integrity`` da PR #67).
    """
    if "agent_instance" in set(table_columns(cursor, table)):
        return (
            " AND agent_instance = ?",
            [getattr(args, "agent_instance", DEFAULT_AGENT_INSTANCE)],
        )
    return "", []


def _tables_with_column(cursor: sqlite3.Cursor, column: str) -> List[str]:
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    names = [str(row[0]) for row in cursor.fetchall()]
    return [name for name in names if column in set(table_columns(cursor, name))]


def query_global_admission(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    """F-5d — o que foi declarado global-authorized, por origem e escopo.

    Responde as tres medicoes de producao pendentes do inventario F-5:
    contagens de ``ownership_class``/``origin_class`` POR TABELA, o material
    declarado ``authorized_aggregate`` por ORIGEM (``source_kind``) e ESCOPO
    (global vs relation), e o numero de Relations com
    ``global_interiority=true``.

    Somente metadados: contagens, classes, codigos de recusa na lista
    permitida. Nenhum ``topic``, ``the_gap``, ``closure_*`` ou texto de
    proveniencia sai desta sonda.
    """
    if not table_exists(cursor, "knowledge_gaps"):
        return {
            "probe": "global_admission",
            "available": False,
            "assessment": "knowledge_gaps table is not available yet",
            "origin_class_by_table": [],
            "ownership_class_by_table": [],
            "knowledge_gaps": {},
            "relations": {},
        }

    # (a) Contagens POR TABELA — sem clausula de Relation (ver
    # _instance_only_filter): e o panorama de tenancy que a medicao pede.
    origin_class_by_table: List[Dict[str, Any]] = []
    for table in _tables_with_column(cursor, "origin_class"):
        where, params = _instance_only_filter(cursor, table, args)
        # `count_rows`/`grouped_counts` esperam condicao pura; o filtro
        # devolve " AND ..." para anexar a um WHERE existente.
        base = f"1=1{where}"
        origin_class_by_table.append(
            {
                "table": table,
                "rows": count_rows(cursor, table, base, params),
                "counts": _sanitize_categorical_counts(
                    grouped_counts(
                        cursor, table, "origin_class", where=base, params=params
                    ),
                    ALLOWED_ORIGIN_CLASSES,
                )[0],
            }
        )
    ownership_class_by_table: List[Dict[str, Any]] = []
    for table in _tables_with_column(cursor, "ownership_class"):
        where, params = _instance_only_filter(cursor, table, args)
        base = f"1=1{where}"
        ownership_class_by_table.append(
            {
                "table": table,
                "counts": _sanitize_categorical_counts(
                    grouped_counts(
                        cursor, table, "ownership_class", where=base, params=params
                    ),
                    ALLOWED_OWNERSHIP_CLASSES,
                )[0],
            }
        )

    table = "knowledge_gaps"
    columns = set(table_columns(cursor, table))
    scope_where, scope_params = _will_scope_filter(cursor, table, args)
    inst_where, inst_params = _instance_only_filter(cursor, table, args)

    # (b) Declarado global: total, legivel e bloqueado. O flag de quarentena
    # e o que decide o consumo — a classe so descreve a declaracao.
    def _global_counts(params: Sequence[Any]) -> Dict[str, Any]:
        return {
            "not_quarantined": count_rows(
                cursor,
                table,
                f"origin_class = 'authorized_aggregate' AND origin_quarantined = 0{inst_where}",
                params,
            ),
            "blocked": count_rows(
                cursor,
                table,
                f"origin_class = 'authorized_aggregate' AND origin_quarantined = 1{inst_where}",
                params,
            ),
            "total": count_rows(
                cursor,
                table,
                f"origin_class = 'authorized_aggregate'{inst_where}",
                params,
            ),
        }

    # (c) Por ORIGEM (source_kind) e ESCOPO (global vs relation) — o recorte
    # que a condicao 2 do F-5 torna observavel.
    origin_breakdown: List[Dict[str, Any]] = []
    if "source_kind" in columns and "origin_quarantined" in columns:
        cursor.execute(
            f"""
            SELECT source_kind AS source_kind,
                   CASE WHEN origin_relation_id IS NULL THEN 'global'
                        ELSE 'relation' END AS scope,
                   origin_quarantined AS quarantined,
                   COUNT(*) AS count
            FROM {table}
            WHERE origin_class = 'authorized_aggregate'{inst_where}
            GROUP BY source_kind, scope, quarantined
            ORDER BY count DESC
            """,
            inst_params,
        )
        origin_breakdown = []
        for row in rows_to_dicts(cursor.fetchall()):
            raw_kind = row.get("source_kind")
            if raw_kind not in (None, "") and _source_kind_view(raw_kind) is None:
                row["source_kind"] = None  # agrupa sem emitir o texto
            origin_breakdown.append(row)

    # (d) Recusas de admissao: motivos na lista permitida; desconhecidos
    # viram None e continuam contados (nunca escondidos).
    admission_refused: List[Dict[str, Any]] = []
    unknown_reason_count = 0
    if "provenance_json" in columns:
        cursor.execute(
            f"""
            SELECT json_extract(provenance_json, '$.admission_refused') AS reason,
                   COUNT(*) AS count
            FROM {table}
            WHERE json_extract(provenance_json, '$.admission_refused') IS NOT NULL
              {'AND agent_instance = ?' if 'agent_instance' in columns else ''}
            GROUP BY reason
            ORDER BY count DESC
            """,
            inst_params if "agent_instance" in columns else (),
        )
        merged: Dict[Optional[str], int] = {}
        for row in rows_to_dicts(cursor.fetchall()):
            token, has_refusal = _admission_reason_view(row.get("reason"))
            if not has_refusal:
                continue
            if token is None:
                unknown_reason_count += int(row.get("count") or 0)
            merged[token] = merged.get(token, 0) + int(row.get("count") or 0)
        admission_refused = [
            {"reason": reason, "count": count}
            for reason, count in sorted(
                merged.items(), key=lambda item: (-item[1], str(item[0]))
            )
        ]

    # (e) Linhas declaradas globais: somente metadados, sem ``topic`` nem
    # ``the_gap``. Escopo aplicado aqui (linha a linha e conteudo).
    recent_rows: List[Dict[str, Any]] = []
    if "origin_quarantined" in columns:
        cursor.execute(
            f"""
            SELECT id, agent_instance, origin_class, source_kind, status,
                   origin_quarantined, observation_count,
                   CASE WHEN origin_relation_id IS NULL THEN 'global'
                        ELSE 'relation' END AS scope,
                   created_at, last_observed_at
            FROM {table}
            WHERE origin_class = 'authorized_aggregate'{scope_where}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (*scope_params, int(args.limit)),
        )
        recent_rows = rows_to_dicts(cursor.fetchall())
        for row in recent_rows:
            # P2: tambem no nivel de LINHA — valor arbitrario nunca sai em
            # nenhum campo categorico emitido.
            raw_kind = row.get("source_kind")
            if raw_kind not in (None, "") and _source_kind_view(raw_kind) is None:
                row["source_kind"] = None
            if str(row.get("status") or "") not in ALLOWED_GAP_STATUSES:
                row["status"] = None
            if str(row.get("origin_class") or "") not in ALLOWED_ORIGIN_CLASSES:
                row["origin_class"] = None
            row["origin_quarantined"] = bool(row.get("origin_quarantined"))
            row["not_quarantined"] = not row["origin_quarantined"]

    # (f) Relations com opt-in de interioridade — a regra canonica do
    # contrato (core/rumination_interiority.py): json_extract(...) = 1.
    relations: Dict[str, Any] = {"available": False}
    if table_exists(cursor, "agent_relations"):
        rel_where, rel_params = _instance_only_filter(cursor, "agent_relations", args)
        # `count_rows`/`grouped_counts` esperam condicao pura: o filtro
        # devolve " AND ..." para ser anexado a um WHERE existente.
        rel_base = f"1=1{rel_where}"
        opt_in = (
            "json_extract(scope_json, '$.global_interiority') = 1" + rel_where
        )
        relations = {
            "available": True,
            "total": count_rows(cursor, "agent_relations", rel_base, rel_params),
            "with_global_interiority": count_rows(
                cursor, "agent_relations", opt_in, rel_params
            ),
            "opt_in_by_status_consent": _sanitize_categorical_counts(
                grouped_counts(
                    cursor, "agent_relations", "status",
                    where=opt_in, params=rel_params,
                ),
                ALLOWED_RELATION_STATUSES,
            )[0],
            "opt_in_by_consent": _sanitize_categorical_counts(
                grouped_counts(
                    cursor, "agent_relations", "consent_status",
                    where=opt_in, params=rel_params,
                ),
                ALLOWED_CONSENT_STATUSES,
            )[0],
        }

    sanitized_by_kind, unknown_source_kinds = _sanitize_source_kind_counts(
        grouped_counts(
            cursor, table, "source_kind",
            where=f"1=1{inst_where}", params=inst_params,
        )
    )
    global_authorized = _global_counts(inst_params)
    return {
        "probe": "global_admission",
        "available": True,
        "agent_instance": args.agent_instance,
        "scope_kind": getattr(args, "scope_kind", "global"),
        "note": (
            "somente metadados: contagens, classes e codigos de recusa na "
            "lista permitida; nenhum conteudo de lacuna ou Relation"
        ),
        "origin_class_by_table": origin_class_by_table,
        "ownership_class_by_table": ownership_class_by_table,
        "knowledge_gaps": {
            "rows_total": count_rows(cursor, table, f"1=1{inst_where}", inst_params),
            "by_origin_class": _sanitize_categorical_counts(
                grouped_counts(
                    cursor, table, "origin_class",
                    where=f"1=1{inst_where}", params=inst_params,
                ),
                ALLOWED_ORIGIN_CLASSES,
            )[0],
            "by_source_kind": sanitized_by_kind,
            "unknown_source_kind_count": unknown_source_kinds,
            "by_status": _sanitize_categorical_counts(
                grouped_counts(
                    cursor, table, "status",
                    where=f"1=1{inst_where}", params=inst_params,
                ),
                ALLOWED_GAP_STATUSES,
            )[0],
            "quarantined": count_rows(
                cursor, table, f"origin_quarantined = 1{inst_where}", inst_params
            ),
            "with_relation": count_rows(
                cursor, table, f"origin_relation_id IS NOT NULL{inst_where}", inst_params
            ),
            "global_authorized": global_authorized,
            "global_authorized_by_origin_and_scope": origin_breakdown,
            "admission_refused": admission_refused,
            "admission_refused_unknown_reason_count": unknown_reason_count,
        },
        "recent_global_authorized_rows": recent_rows,
        "relations": relations,
    }


def query_rumination(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    # T2-28 (corte E): escopo por tabela — user_id + instância + relation
    # quando pedida (mesmo helper fail-closed do resto do probe).
    def _scoped(table: str) -> tuple[str, List[Any]]:
        scope_where, scope_params = _will_scope_filter(cursor, table, args)
        return ("user_id = ?" + scope_where, [args.user_id, *scope_params])

    frag_where, frag_params = _scoped("rumination_fragments")
    tens_where, tens_params = _scoped("rumination_tensions")
    ins_where, ins_params = _scoped("rumination_insights")
    log_where, log_params = _scoped("rumination_log")
    saber_terms = ("saber", "conhecimento", "epistem", "knowledge", "fome epistem", "curiosidade")

    fragment_stats = {
        "total": count_rows(cursor, "rumination_fragments", frag_where, frag_params),
        "unprocessed": count_rows(cursor, "rumination_fragments", frag_where + " AND processed = 0", frag_params),
        "by_type": grouped_counts(cursor, "rumination_fragments", "fragment_type", where=frag_where, params=frag_params),
    }
    if table_exists(cursor, "rumination_fragments"):
        cursor.execute(
            f"""
            SELECT AVG(emotional_weight) AS avg_emotional_weight,
                   AVG(tension_level) AS avg_tension_level
            FROM rumination_fragments
            WHERE {frag_where}
            """,
            frag_params,
        )
        averages = dict(cursor.fetchone() or {})
        fragment_stats.update(averages)

    tension_stats = {
        "total": count_rows(cursor, "rumination_tensions", tens_where, tens_params),
        "by_status": grouped_counts(cursor, "rumination_tensions", "status", where=tens_where, params=tens_params),
        "by_type": grouped_counts(cursor, "rumination_tensions", "tension_type", where=tens_where, params=tens_params),
    }
    if table_exists(cursor, "rumination_tensions"):
        cursor.execute(
            f"""
            SELECT AVG(intensity) AS avg_intensity,
                   AVG(maturity_score) AS avg_maturity_score,
                   MAX(id) AS latest_tension_id
            FROM rumination_tensions
            WHERE {tens_where}
            """,
            tens_params,
        )
        tension_stats.update(dict(cursor.fetchone() or {}))

    insight_stats = {
        "total": count_rows(cursor, "rumination_insights", ins_where, ins_params),
        "by_status": grouped_counts(cursor, "rumination_insights", "status", where=ins_where, params=ins_params),
        "by_type": grouped_counts(cursor, "rumination_insights", "insight_type", where=ins_where, params=ins_params),
    }

    recent_logs = fetch_recent(
        cursor,
        "rumination_log",
        ["id", "phase", "operation", "input_summary", "output_summary", "timestamp"],
        where=log_where,
        params=log_params,
        order_by="timestamp DESC, id DESC",
        limit=args.limit,
    )

    return {
        "probe": "rumination",
        "user_id": args.user_id,
        "stats": {
            "fragments": fragment_stats,
            "tensions": tension_stats,
            "insights": insight_stats,
            "logs": {"total": count_rows(cursor, "rumination_log", log_where, log_params)},
        },
        "recent_fragments": fetch_recent(
            cursor,
            "rumination_fragments",
            ["id", "fragment_type", "content", "context", "source_conversation_id", "emotional_weight", "tension_level", "created_at", "processed"],
            where=frag_where,
            params=frag_params,
            order_by="id DESC",
            limit=args.limit,
        ),
        "recent_tensions": fetch_recent(
            cursor,
            "rumination_tensions",
            ["id", "tension_type", "pole_a_content", "pole_b_content", "tension_description", "intensity", "maturity_score", "evidence_count", "revisit_count", "status", "first_detected_at", "last_revisited_at"],
            where=tens_where,
            params=tens_params,
            order_by="id DESC",
            limit=args.limit,
        ),
        "recent_insights": fetch_recent(
            cursor,
            "rumination_insights",
            ["id", "source_tension_id", "insight_type", "symbol_content", "question_content", "full_message", "depth_score", "novelty_score", "status", "crystallized_at", "delivered_at"],
            where=ins_where,
            params=ins_params,
            order_by="id DESC",
            limit=args.limit,
        ),
        "recent_logs": recent_logs,
        "knowledge_related": {
            "fragments": search_terms(
                cursor,
                "rumination_fragments",
                ["fragment_type", "content", "context", "source_quote"],
                saber_terms,
                user_id=args.user_id,
                agent_instance=args.agent_instance,
                relation_id=args.relation_id,
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
            "tensions": search_terms(
                cursor,
                "rumination_tensions",
                ["tension_type", "pole_a_content", "pole_b_content", "tension_description", "synthesis_question"],
                saber_terms,
                user_id=args.user_id,
                agent_instance=args.agent_instance,
                relation_id=args.relation_id,
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
            "insights": search_terms(
                cursor,
                "rumination_insights",
                ["insight_type", "symbol_content", "question_content", "full_message"],
                saber_terms,
                user_id=args.user_id,
                agent_instance=args.agent_instance,
                relation_id=args.relation_id,
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
            "logs": search_terms(
                cursor,
                "rumination_log",
                ["phase", "operation", "input_summary", "output_summary"],
                ("saber", "knowledge", "will_pulse", "fome epistem"),
                user_id=args.user_id,
                agent_instance=args.agent_instance,
                relation_id=args.relation_id,
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
        },
    }


def query_identity(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    # T2-28 (rodada 2): escopo por tabela — as tabelas de identidade guardam a
    # relação em origin_relation_id; o global descarta registros nascidos em
    # relação e o relation escopa pela coluna da própria tabela (fail-closed).
    def _scope(table: str) -> tuple[str, List[Any]]:
        scope_where, scope_params = _will_scope_filter(cursor, table, args)
        # "1 = 1" permite compor com condições extras (o helper devolve " AND ...").
        return ("1 = 1" + scope_where, list(scope_params))

    core_where, core_params = _scope("agent_identity_core")
    contr_where, contr_params = _scope("agent_identity_contradictions")
    selves_where, selves_params = _scope("agent_possible_selves")
    meta_where, meta_params = _scope("agent_self_knowledge_meta")
    narr_where, narr_params = _scope("agent_narrative_chapters")
    relational_where, relational_params = _scope("agent_relational_identity")
    saber_terms = ("saber", "conhecimento", "epistem", "knowledge", "linguagem", "entender")

    bridge_indicators: Dict[str, Any] = {
        "contradictions_fed_to_rumination": count_rows(
            cursor,
            "agent_identity_contradictions",
            contr_where + " AND fed_to_rumination = 1",
            contr_params,
        ),
        "core_from_rumination": 0,
        "active_contradictions_high_tension_not_fed": 0,
    }
    if "emerged_in_relation_to" in table_columns(cursor, "agent_identity_core"):
        bridge_indicators["core_from_rumination"] = count_rows(
            cursor,
            "agent_identity_core",
            core_where + " AND LOWER(COALESCE(emerged_in_relation_to, '')) LIKE '%rumina%'",
            core_params,
        )
    if table_exists(cursor, "agent_identity_contradictions"):
        bridge_indicators["active_contradictions_high_tension_not_fed"] = count_rows(
            cursor,
            "agent_identity_contradictions",
            contr_where
            + """
            AND status IN ('unresolved', 'integrating')
            AND tension_level > 0.55
            AND (fed_to_rumination = 0 OR fed_to_rumination IS NULL)
            """,
            contr_params,
        )

    return {
        "probe": "identity",
        "agent_instance": args.agent_instance,
        "stats": {
            "core_current": count_rows(cursor, "agent_identity_core", core_where + " AND is_current = 1", core_params),
            "core_total": count_rows(cursor, "agent_identity_core", core_where, core_params),
            "contradictions_active": count_rows(
                cursor,
                "agent_identity_contradictions",
                contr_where + " AND status IN ('unresolved', 'integrating')",
                contr_params,
            ),
            "contradictions_total": count_rows(cursor, "agent_identity_contradictions", contr_where, contr_params),
            "possible_selves_active": count_rows(cursor, "agent_possible_selves", selves_where + " AND status = 'active'", selves_params),
            "self_knowledge_meta": count_rows(cursor, "agent_self_knowledge_meta", meta_where, meta_params),
            "narrative_chapters": count_rows(cursor, "agent_narrative_chapters", narr_where, narr_params),
            "relational_identity_current": count_rows(cursor, "agent_relational_identity", relational_where + " AND is_current = 1", relational_params),
        },
        "bridge_indicators": bridge_indicators,
        "recent_core": fetch_recent(
            cursor,
            "agent_identity_core",
            ["id", "attribute_type", "content", "certainty", "stability_score", "emerged_in_relation_to", "last_reaffirmed_at", "created_at", "updated_at"],
            where=core_where + " AND is_current = 1",
            params=core_params,
            order_by="updated_at DESC, id DESC",
            limit=args.limit,
        ),
        "recent_contradictions": fetch_recent(
            cursor,
            "agent_identity_contradictions",
            ["id", "pole_a", "pole_b", "contradiction_type", "tension_level", "salience", "status", "fed_to_rumination", "last_activated_at", "updated_at"],
            where=contr_where,
            params=contr_params,
            order_by="updated_at DESC, id DESC",
            limit=args.limit,
        ),
        "recent_possible_selves": fetch_recent(
            cursor,
            "agent_possible_selves",
            ["id", "self_type", "description", "vividness", "likelihood", "motivational_impact", "status", "updated_at"],
            where=selves_where,
            params=selves_params,
            order_by="updated_at DESC, id DESC",
            limit=args.limit,
        ),
        "recent_meta": fetch_recent(
            cursor,
            "agent_self_knowledge_meta",
            ["id", "topic", "knowledge_type", "self_assessment", "confidence", "bias_detected", "evidence", "updated_at"],
            where=meta_where,
            params=meta_params,
            order_by="updated_at DESC, id DESC",
            limit=args.limit,
        ),
        "knowledge_related": {
            "core": search_terms(
                cursor,
                "agent_identity_core",
                ["attribute_type", "content", "emerged_in_relation_to"],
                saber_terms,
                agent_instance=args.agent_instance,
                relation_id=getattr(args, "relation_id", None),
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
            "contradictions": search_terms(
                cursor,
                "agent_identity_contradictions",
                ["pole_a", "pole_b", "contradiction_type", "bias_type", "external_feedback"],
                saber_terms,
                agent_instance=args.agent_instance,
                relation_id=getattr(args, "relation_id", None),
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
            "self_knowledge": search_terms(
                cursor,
                "agent_self_knowledge_meta",
                ["topic", "knowledge_type", "self_assessment", "bias_detected", "evidence"],
                saber_terms,
                agent_instance=args.agent_instance,
                relation_id=getattr(args, "relation_id", None),
                scope_kind=getattr(args, "scope_kind", "global"),
                limit=args.limit,
            ),
        },
    }


def _agent_setting(cursor: sqlite3.Cursor, key: str, fallback: Any) -> Any:
    if not table_exists(cursor, "agent_settings"):
        return fallback
    columns = table_columns(cursor, "agent_settings")
    value_column = (
        "value_json"
        if "value_json" in columns
        else "setting_value"
        if "setting_value" in columns
        else "value"
        if "value" in columns
        else None
    )
    if not value_column or "setting_key" not in columns:
        return fallback
    try:
        cursor.execute(
            f"""
            SELECT {value_column} AS value
            FROM agent_settings
            WHERE setting_key = ?
            LIMIT 1
            """,
            (key,),
        )
        row = cursor.fetchone()
    except Exception:
        return fallback
    if not row or row["value"] is None:
        return fallback
    if value_column == "value_json":
        try:
            return json.loads(row["value"])
        except Exception:
            return fallback
    return row["value"]


def _json_field(row: Dict[str, Any], field: str, fallback: Any) -> None:
    raw = row.pop(field, None)
    row[field.replace("_json", "")] = json_or_empty(raw, fallback)


def query_work(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    work_tables = [
        "work_projects",
        "work_destinations",
        "work_briefs",
        "work_artifacts",
        "work_approval_tickets",
        "work_delivery_events",
        "work_experience_events",
        "work_runs",
    ]
    table_counts = {
        table: count_rows(cursor, table)
        for table in work_tables
        if table_exists(cursor, table)
    }

    projects: List[Dict[str, Any]] = []
    if table_exists(cursor, "work_projects"):
        cursor.execute(
            """
            SELECT
                p.id,
                p.name,
                p.status,
                p.priority,
                p.default_destination_id,
                d.label AS destination_label,
                d.provider_key,
                d.base_url,
                p.daily_action_limit,
                p.updated_at
            FROM work_projects p
            LEFT JOIN work_destinations d ON d.id = p.default_destination_id
            ORDER BY
                CASE WHEN p.status = 'active' THEN 0 ELSE 1 END,
                p.priority DESC,
                p.id ASC
            """
        )
        projects = rows_to_dicts(cursor.fetchall())

    pending_tickets = []
    tickets_by_status: List[Dict[str, Any]] = []
    if table_exists(cursor, "work_approval_tickets"):
        cursor.execute(
            """
            SELECT status, COUNT(*) AS count
            FROM work_approval_tickets
            GROUP BY status
            ORDER BY count DESC
            """
        )
        tickets_by_status = rows_to_dicts(cursor.fetchall())
        cursor.execute(
            """
            SELECT
                t.id,
                t.status,
                t.action,
                t.created_at,
                t.reviewed_at,
                t.executed_at,
                t.brief_id,
                t.artifact_id,
                t.project_id,
                p.name AS project_name,
                d.label AS destination_label,
                a.title AS artifact_title
            FROM work_approval_tickets t
            LEFT JOIN work_projects p ON p.id = t.project_id
            LEFT JOIN work_destinations d ON d.id = t.destination_id
            LEFT JOIN work_artifacts a ON a.id = t.artifact_id
            WHERE t.status = 'pending'
            ORDER BY t.created_at DESC, t.id DESC
            LIMIT ?
            """,
            (args.limit,),
        )
        pending_tickets = rows_to_dicts(cursor.fetchall())

    briefs_by_status: List[Dict[str, Any]] = []
    recent_briefs: List[Dict[str, Any]] = []
    autonomous_today = 0
    autonomous_24h = 0
    if table_exists(cursor, "work_briefs"):
        cursor.execute(
            """
            SELECT status, origin, COUNT(*) AS count
            FROM work_briefs
            GROUP BY status, origin
            ORDER BY count DESC
            """
        )
        briefs_by_status = rows_to_dicts(cursor.fetchall())
        cursor.execute(
            """
            SELECT
                b.id,
                b.origin,
                b.status,
                b.created_at,
                b.updated_at,
                b.project_id,
                p.name AS project_name,
                b.destination_id,
                d.label AS destination_label,
                b.source_seed,
                b.action_type,
                b.extracted_json,
                substr(b.objective, 1, 260) AS objective
            FROM work_briefs b
            LEFT JOIN work_projects p ON p.id = b.project_id
            LEFT JOIN work_destinations d ON d.id = b.destination_id
            ORDER BY b.created_at DESC, b.id DESC
            LIMIT ?
            """,
            (args.limit,),
        )
        recent_briefs = rows_to_dicts(cursor.fetchall())
        for row in recent_briefs:
            extracted = json_or_empty(row.pop("extracted_json", None), {})
            row["seed_selection"] = extracted.get("seed_selection") or {}
        cursor.execute(
            """
            SELECT COUNT(*) AS count
            FROM work_briefs
            WHERE origin = 'autonomous_project'
              AND created_at >= datetime('now', 'start of day')
            """
        )
        autonomous_today = int(cursor.fetchone()["count"] or 0)
        cursor.execute(
            """
            SELECT COUNT(*) AS count
            FROM work_briefs
            WHERE origin = 'autonomous_project'
              AND created_at >= datetime('now', '-24 hours')
            """
        )
        autonomous_24h = int(cursor.fetchone()["count"] or 0)

    recent_runs = fetch_recent(
        cursor,
        "work_runs",
        [
            "id",
            "cycle_id",
            "status",
            "trigger_source",
            "selected_brief_id",
            "destination_id",
            "project_id",
            "created_at",
            "updated_at",
            "input_summary",
            "output_summary",
            "metrics_json",
            "errors_json",
        ],
        order_by="created_at DESC, id DESC",
        limit=args.limit,
    )
    for row in recent_runs:
        _json_field(row, "metrics_json", {})
        _json_field(row, "errors_json", [])

    recent_events = fetch_recent(
        cursor,
        "work_experience_events",
        ["id", "event_type", "project_id", "created_at", "summary", "metadata_json", "rumination_fragment_id"],
        order_by="created_at DESC, id DESC",
        limit=args.limit,
    )
    for row in recent_events:
        row["summary"] = (row.get("summary") or "")[:300]
        _json_field(row, "metadata_json", {})

    recent_artifacts = fetch_recent(
        cursor,
        "work_artifacts",
        [
            "id",
            "brief_id",
            "project_id",
            "destination_id",
            "status",
            "title",
            "slug",
            "external_id",
            "external_url",
            "editorial_note",
            "provider_payload_json",
            "created_at",
            "updated_at",
        ],
        order_by="created_at DESC, id DESC",
        limit=args.limit,
    )
    for row in recent_artifacts:
        payload = json_or_empty(row.pop("provider_payload_json", None), {})
        package = payload.get("package") or {}
        research = package.get("firecrawl_research") or {}
        row["generation_mode"] = package.get("generation_mode")
        row["daily_intent"] = package.get("daily_intent")
        row["action_type"] = package.get("action_type") or payload.get("action_type")
        row["content_type"] = package.get("content_type")
        github_pr = package.get("github_pull_request") or {}
        if github_pr:
            self_observation = github_pr.get("self_observation") or {}
            row["github_pull_request"] = {
                "owner": github_pr.get("owner"),
                "repo": github_pr.get("repo"),
                "base_branch": github_pr.get("base_branch"),
                "branch_name": github_pr.get("branch_name"),
                "pr_title": github_pr.get("pr_title"),
                "files": [
                    item.get("path")
                    for item in (github_pr.get("files") or [])
                    if isinstance(item, dict) and item.get("path")
                ],
                "risks": github_pr.get("risks"),
                "review_checklist": github_pr.get("review_checklist"),
            }
            if self_observation:
                row["github_self_observation"] = {
                    "mode": self_observation.get("mode"),
                    "selected_targets": self_observation.get("selected_targets"),
                    "skipped_paths": self_observation.get("skipped_paths"),
                    "observed_files": [
                        {
                            "path": item.get("path"),
                            "large_file": item.get("large_file"),
                            "window": {
                                "start_line": ((item.get("window") or {}).get("start_line")),
                                "end_line": ((item.get("window") or {}).get("end_line")),
                            },
                            "outline": item.get("outline"),
                        }
                        for item in (self_observation.get("observed_files") or [])
                        if isinstance(item, dict)
                    ],
                }
        row["research"] = {
            "used": research.get("used"),
            "destination_used": research.get("destination_used"),
            "world_used": research.get("world_used"),
            "source_mix": research.get("source_mix"),
            "destination_urls": research.get("destination_urls"),
            "world_urls": research.get("world_urls"),
            "errors": research.get("errors"),
        }

    latest_work_phase = (_latest_raw_phase(cursor, "work", 1) or [None])[0]
    active_projects = [project for project in projects if project.get("status") == "active"]
    projects_missing_destination = [
        project for project in active_projects
        if not project.get("default_destination_id")
    ]
    pending_count = sum(int(item.get("count") or 0) for item in tickets_by_status if item.get("status") == "pending")
    max_actions_per_day = int(_agent_setting(cursor, "work_max_autonomous_actions_per_day", 3) or 3)
    max_pending_tickets = int(_agent_setting(cursor, "work_max_pending_tickets", 3) or 3)
    autonomy_enabled = str(_agent_setting(cursor, "work_autonomy_enabled", "true")).strip().lower() in {"1", "true", "yes", "on"}

    blockers: List[str] = []
    if not autonomy_enabled:
        blockers.append("work_autonomy_disabled")
    if pending_count >= max_pending_tickets:
        blockers.append("pending_ticket_backlog_at_limit")
    if autonomous_today >= max_actions_per_day:
        blockers.append("daily_autonomous_action_limit_reached_utc")
    if projects_missing_destination:
        blockers.append("active_projects_missing_destination")
    if not active_projects:
        blockers.append("no_active_projects")

    assessment = {
        "autonomy_enabled": autonomy_enabled,
        "active_projects": len(active_projects),
        "projects_missing_destination": len(projects_missing_destination),
        "pending_tickets": pending_count,
        "max_pending_tickets": max_pending_tickets,
        "autonomous_today_utc": autonomous_today,
        "autonomous_24h": autonomous_24h,
        "max_actions_per_day": max_actions_per_day,
        "blockers": blockers,
    }
    if not blockers and autonomous_24h == 0:
        assessment["summary"] = "no obvious persisted blocker, inspect loop phase/logs for runtime failure"
    elif blockers:
        assessment["summary"] = "work autonomy is currently blocked by persisted state"
    else:
        assessment["summary"] = "work autonomy has produced recent autonomous briefs"

    return {
        "probe": "work",
        "assessment": assessment,
        "table_counts": table_counts,
        "projects": projects,
        "tickets_by_status": tickets_by_status,
        "pending_tickets": pending_tickets,
        "briefs_by_status": briefs_by_status,
        "recent_briefs": recent_briefs,
        "recent_artifacts": recent_artifacts,
        "recent_work_runs": recent_runs,
        "recent_work_events": recent_events,
        "latest_work_phase": latest_work_phase,
    }


def _latest_raw_phase(cursor: sqlite3.Cursor, phase: str, limit: int = 1) -> List[Dict[str, Any]]:
    if not table_exists(cursor, "consciousness_loop_phase_results"):
        return []
    columns = table_columns(cursor, "consciousness_loop_phase_results")
    selected = [
        column
        for column in ["id", "cycle_id", "phase", "status", "output_summary", "metrics_json", "raw_result_json", "completed_at"]
        if column in columns
    ]
    if not selected:
        return []
    cursor.execute(
        f"""
        SELECT {', '.join(selected)}
        FROM consciousness_loop_phase_results
        WHERE phase = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (phase, limit),
    )
    rows = rows_to_dicts(cursor.fetchall())
    for row in rows:
        row["metrics"] = json_or_empty(row.pop("metrics_json", None), {})
        row["raw_result"] = json_or_empty(row.pop("raw_result_json", None), {})
    return rows


# ---------------------------------------------------------------------------
# R1a-2 — observabilidade da fila de material autorizado.
#
# O aceite de R1a exige que "fila e idade dos pendentes ficam observaveis" e
# o complemento R1 pede que cockpit/probes distingam material recebido,
# elaborado, consolidado, indexado, recuperado, revisado e bloqueado, por
# origem e escopo, com idade da fila e falhas — sem expor texto privado.
#
# Privacidade: ``payload_json`` nunca e selecionado, e ``last_error`` so sai
# se estiver na lista EXPLICITA de codigos do proprio sistema. A revisao de
# 05/11/2026 rejeitou a regex anterior (``^[A-Za-z]...$``): ela aceitava
# frases curtas em ASCII e deixou ``"User Maria has depression"`` passar
# integral. Texto livre, JSON, mensagens de provedor ou de excecao ficam
# retidos — a falha continua visivel por ``has_last_error``; o texto completo
# permanece nos logs do container, nunca nesta sonda.
# ---------------------------------------------------------------------------
_QUEUE_OPEN_SQL = "'pending', 'failed', 'running'"
_QUEUE_REQUIRED_COLUMNS = (
    "queue_kind",
    "dedupe_key",
    "payload_json",
    "status",
    "retry_attempts",
    "max_attempts",
    "next_at",
    "last_error",
    "org_id",
    "agent_instance",
    "ownership_class",
    "origin_class",
    "origin_relation_id",
    "created_at",
    "updated_at",
)
# Lista EXPLICITA de codigos que o proprio sistema escreve deliberadamente em
# ``last_error``. Adicionar aqui e mudanca de contrato, nao ajuste de filtro —
# nao existe regra generica segura para texto livre (frase curta em ASCII
# tambem e texto livre). Codigos atuais: o literal gravado pelo scheduler da
# fila e o ``ValueError`` estruturado do proprio modulo.
ALLOWED_QUEUE_ERROR_CODES = frozenset(
    {
        "interrupted_attempts_exhausted",
        "processing_queue_item_missing",
    }
)


def _queue_error_view(raw: Any) -> Tuple[Optional[str], bool]:
    """Devolve ``(codigo_permitido, ha_erro)`` de um ``last_error``.

    Só devolve o que está na lista ``ALLOWED_QUEUE_ERROR_CODES``. Qualquer
    outro valor — frase, JSON, mensagem de provedor ou de exceção — vira
    ``None``; ``ha_erro`` continua True para não esconder a falha em nome da
    privacidade.
    """
    if raw in (None, ""):
        return None, False
    if str(raw) in ALLOWED_QUEUE_ERROR_CODES:
        return str(raw), True
    return None, True


def query_processing_queue(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    """Fila de processamento (R1a-2): status, idade, tentativas e escopo.

    Saida somente de metadados. Privacidade em ``_queue_error_view``; a
    secao ``scope_integrity`` e a da validacao de tenancy do R1a-2.
    """
    table = "processing_queue"
    if not table_exists(cursor, table):
        return {
            "probe": "processing_queue",
            "available": False,
            "assessment": "processing_queue table is not available yet",
            "status_counts": [],
        }

    columns = table_columns(cursor, table)
    scope_where, scope_params = _will_scope_filter(cursor, table, args)

    # (a) Tenancy: SEM filtro de Relation, de proposito — o objetivo e pegar
    # item de instancia trocada ou sem instancia, que o proprio filtro de
    # escopo excluiria. So identificadores de instancia e contagens; nenhum
    # payload e nenhum conteudo de Relation.
    scope_integrity = {
        "note": "metadados de tenancy sem filtro de Relation; nenhum payload",
        "rows_total": count_rows(cursor, table),
        "rows_in_scope": count_rows(cursor, table, f"1=1{scope_where}", scope_params),
        "by_agent_instance": grouped_counts(cursor, table, "agent_instance"),
        "rows_missing_instance": count_rows(cursor, table, "agent_instance IS NULL"),
        "rows_missing_ownership_class": count_rows(cursor, table, "ownership_class IS NULL"),
        "rows_missing_origin_class": count_rows(cursor, table, "origin_class IS NULL"),
        "rows_with_relation": count_rows(cursor, table, "origin_relation_id IS NOT NULL"),
    }

    base_where = f"1=1{scope_where}"
    status_counts = grouped_counts(
        cursor, table, "status", where=base_where, params=scope_params
    )
    kind_counts = grouped_counts(
        cursor, table, "queue_kind", where=base_where, params=scope_params
    )
    ownership_counts = grouped_counts(
        cursor, table, "ownership_class", where=base_where, params=scope_params
    )
    origin_counts = grouped_counts(
        cursor, table, "origin_class", where=base_where, params=scope_params
    )

    # Idade dos pendentes — criterio literal de aceite de R1a.
    cursor.execute(
        f"""
        SELECT COUNT(*) AS open_count,
               MIN(created_at) AS oldest_open_at,
               MAX(created_at) AS newest_open_at,
               SUM(CASE WHEN julianday(created_at) <= julianday('now', '-1 day')
                        THEN 1 ELSE 0 END) AS open_over_24h,
               SUM(CASE WHEN julianday(created_at) <= julianday('now', '-7 days')
                        THEN 1 ELSE 0 END) AS open_over_7d
        FROM {table}
        WHERE 1 = 1 AND status IN ({_QUEUE_OPEN_SQL}){scope_where}
        """,
        scope_params,
    )
    raw_age = dict(cursor.fetchone() or {})
    age = {
        "open_count": int(raw_age.get("open_count") or 0),
        "oldest_open_at": raw_age.get("oldest_open_at"),
        "newest_open_at": raw_age.get("newest_open_at"),
        "open_over_24h": int(raw_age.get("open_over_24h") or 0),
        "open_over_7d": int(raw_age.get("open_over_7d") or 0),
    }

    # Tentativas: o que ja foi reprocessado, o que vence agora e o que esta
    # perto de esgotar — a parte de "falhas" da observabilidade pedida pelo R1.
    cursor.execute(
        f"""
        SELECT COUNT(*) AS open_count,
               SUM(CASE WHEN retry_attempts < max_attempts
                         AND (next_at IS NULL OR julianday(next_at) <= julianday('now'))
                        THEN 1 ELSE 0 END) AS due_count,
               MIN(CASE WHEN retry_attempts < max_attempts
                         AND (next_at IS NULL OR julianday(next_at) <= julianday('now'))
                        THEN next_at END) AS next_due_at,
               SUM(CASE WHEN retry_attempts > 0 THEN 1 ELSE 0 END) AS retried_count,
               SUM(CASE WHEN retry_attempts >= max_attempts - 1 THEN 1 ELSE 0 END)
                   AS near_exhaustion_count
        FROM {table}
        WHERE 1 = 1 AND status IN ({_QUEUE_OPEN_SQL}){scope_where}
        """,
        scope_params,
    )
    raw_retry = dict(cursor.fetchone() or {})
    retry = {
        "open_count": int(raw_retry.get("open_count") or 0),
        "due_count": int(raw_retry.get("due_count") or 0),
        "next_due_at": raw_retry.get("next_due_at"),
        "retried_count": int(raw_retry.get("retried_count") or 0),
        "near_exhaustion_count": int(raw_retry.get("near_exhaustion_count") or 0),
    }

    # Itens recentes: sem payload_json e com last_error sanitizado.
    cursor.execute(
        f"""
        SELECT id, queue_kind, dedupe_key, status, retry_attempts, max_attempts,
               next_at, last_error, org_id, agent_instance, ownership_class,
               origin_class, origin_relation_id, created_at, updated_at,
               CAST(ROUND((julianday('now') - julianday(created_at)) * 24)
                    AS INTEGER) AS age_hours,
               CASE WHEN status IN ({_QUEUE_OPEN_SQL})
                         AND retry_attempts < max_attempts
                         AND (next_at IS NULL OR julianday(next_at) <= julianday('now'))
                    THEN 1 ELSE 0 END AS due
        FROM {table}
        WHERE 1 = 1{scope_where}
        ORDER BY updated_at DESC, id DESC
        LIMIT ?
        """,
        (*scope_params, int(args.limit)),
    )
    recent_items: List[Dict[str, Any]] = []
    for item in rows_to_dicts(cursor.fetchall()):
        token, has_error = _queue_error_view(item.pop("last_error", None))
        item["last_error"] = token
        item["has_last_error"] = has_error
        item["due"] = bool(item.get("due"))
        item["requires_review"] = item.get("status") in {"failed", "exhausted"}
        recent_items.append(item)

    return {
        "probe": "processing_queue",
        "available": True,
        "agent_instance": args.agent_instance,
        "scope_kind": getattr(args, "scope_kind", "global"),
        "relation_id": getattr(args, "relation_id", None),
        "schema": {
            "columns": columns,
            "missing_required_columns": [
                column for column in _QUEUE_REQUIRED_COLUMNS if column not in columns
            ],
        },
        "scope_integrity": scope_integrity,
        "status_counts": status_counts,
        "kind_counts": kind_counts,
        "ownership_counts": ownership_counts,
        "origin_counts": origin_counts,
        "age": age,
        "retry": retry,
        "recent_items": recent_items,
    }


def query_integration(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    will_payload = query_will(cursor, args) if table_exists(cursor, "agent_will_states") else {"rows": []}
    pressure_payload = query_pressure(cursor, args) if table_exists(cursor, "agent_will_pressure_state") else {"latest_state": None, "events": []}
    rumination_payload = query_rumination(cursor, args)
    identity_payload = query_identity(cursor, args)
    world_payload = query_world(cursor, args)

    latest_saber_event = fetch_latest_saber_event(cursor, args)
    saber_events = [
        event for event in pressure_payload.get("events", [])
        if event.get("winning_will") == "saber" or event.get("action_attempted") == "saber_release"
    ]
    latest_saber_event = latest_saber_event or (saber_events[0] if saber_events else None)
    latest_will = (will_payload.get("rows") or [None])[0]
    latest_identity_phase = (_latest_raw_phase(cursor, "identity", 1) or [None])[0]
    latest_rumination_intro = (_latest_raw_phase(cursor, "rumination_intro", 1) or [None])[0]
    latest_rumination_extro = (_latest_raw_phase(cursor, "rumination_extro", 1) or [None])[0]
    latest_world_phase = (_latest_raw_phase(cursor, "world", 1) or [None])[0]

    knowledge_counts = rumination_payload.get("knowledge_related", {})
    rumination_knowledge_hits = sum(
        int(section.get("count") or 0)
        for section in knowledge_counts.values()
        if isinstance(section, dict)
    )
    identity_knowledge_hits = sum(
        int(section.get("count") or 0)
        for section in identity_payload.get("knowledge_related", {}).values()
        if isinstance(section, dict)
    )
    bridge = identity_payload.get("bridge_indicators", {})
    epistemic_receipts = world_payload.get("epistemic_receipts") or {}

    assessment = {
        "saber_recently_released": latest_saber_event is not None,
        "world_epistemic_discernment_active": world_payload.get("knowledge_source_decision") not in (None, "inactive"),
        "rumination_contains_knowledge_material": rumination_knowledge_hits > 0,
        "identity_contains_knowledge_material": identity_knowledge_hits > 0,
        "epistemic_object_present": bool(world_payload.get("epistemic_object")),
        "epistemic_transfer_receipts_present": bool(epistemic_receipts),
        "rumination_to_identity_bridge_has_evidence": bool(
            (bridge.get("core_from_rumination") or 0) > 0
            or (bridge.get("contradictions_fed_to_rumination") or 0) > 0
        ),
    }

    if latest_saber_event and assessment["rumination_contains_knowledge_material"] and assessment["identity_contains_knowledge_material"]:
        assessment["summary"] = "saber is visibly connected to rumination and identity in persisted data"
    elif latest_saber_event and assessment["rumination_contains_knowledge_material"]:
        assessment["summary"] = "saber released and reached rumination, but identity evidence is weaker or indirect"
    elif latest_saber_event:
        assessment["summary"] = "saber released, but persisted downstream evidence is limited"
    else:
        assessment["summary"] = "no recent saber release found in the inspected window"

    return {
        "probe": "integration",
        "user_id": args.user_id,
        "agent_instance": args.agent_instance,
        "assessment": assessment,
        "latest_will": latest_will,
        "latest_pressure": pressure_payload.get("latest_state"),
        "latest_saber_event": latest_saber_event,
        "world_knowledge": {
            "current_time": world_payload.get("current_time"),
            "knowledge_source_decision": world_payload.get("knowledge_source_decision"),
            "knowledge_resolution_summary": world_payload.get("knowledge_resolution_summary"),
            "knowledge_gap": world_payload.get("knowledge_gap"),
            "knowledge_findings": world_payload.get("knowledge_findings"),
            "knowledge_seed": world_payload.get("knowledge_seed"),
            "knowledge_journal_entry": world_payload.get("knowledge_journal_entry"),
            "epistemic_object": world_payload.get("epistemic_object"),
            "epistemic_receipts": world_payload.get("epistemic_receipts"),
            "epistemic_longitudinal_summary": world_payload.get("epistemic_longitudinal_summary"),
            "dynamic_queries": world_payload.get("dynamic_queries"),
        },
        "rumination_summary": {
            "stats": rumination_payload.get("stats"),
            "knowledge_hit_count": rumination_knowledge_hits,
            "recent_knowledge_fragments": (knowledge_counts.get("fragments") or {}).get("rows", []),
            "recent_knowledge_insights": (knowledge_counts.get("insights") or {}).get("rows", []),
            "latest_intro_phase": latest_rumination_intro,
            "latest_extro_phase": latest_rumination_extro,
        },
        "identity_summary": {
            "stats": identity_payload.get("stats"),
            "bridge_indicators": bridge,
            "knowledge_hit_count": identity_knowledge_hits,
            "recent_knowledge_core": (identity_payload.get("knowledge_related", {}).get("core") or {}).get("rows", []),
            "recent_knowledge_self": (identity_payload.get("knowledge_related", {}).get("self_knowledge") or {}).get("rows", []),
            "latest_identity_phase": latest_identity_phase,
        },
        "latest_world_phase": latest_world_phase,
    }


def query_tables(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    names = [row["name"] for row in cursor.fetchall()]
    return {
        "probe": "tables",
        "count": len(names),
        "tables": names,
    }


def query_audio(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    table = "telegram_audio_events"
    if not table_exists(cursor, table):
        return {
            "probe": "audio",
            "user_id": args.user_id,
            "available": False,
            "assessment": "telegram_audio_events table is not available yet",
            "status_counts": [],
            "recent_events": [],
        }

    status_counts = grouped_counts(
        cursor,
        table,
        "status",
        where="user_id = ?",
        params=(args.user_id,),
    )
    recent_events = fetch_recent(
        cursor,
        table,
        [
            "id",
            "created_at",
            "audio_kind",
            "mime_type",
            "duration_seconds",
            "file_size_bytes",
            "transcription_model",
            "status",
            "transcript",
            "error_message",
        ],
        where="user_id = ?",
        params=(args.user_id,),
        order_by="id DESC",
        limit=args.limit,
    )
    total = count_rows(cursor, table, "user_id = ?", (args.user_id,))
    failures = sum(int(row["count"]) for row in status_counts if row.get("key") in {"error", "missing_api_key", "too_large"})
    assessment = "no audio events found"
    if total and failures == 0:
        assessment = "audio transcription path has recent persisted events without recorded failures"
    elif total:
        assessment = "audio transcription path has persisted events with some failures to inspect"

    return {
        "probe": "audio",
        "user_id": args.user_id,
        "available": True,
        "assessment": assessment,
        "total_events": total,
        "status_counts": status_counts,
        "recent_events": recent_events,
    }


def query_graph(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    nodes_count = 0
    triples_count = 0
    recent_triples = []
    if table_exists(cursor, "symbolic_nodes"):
        cursor.execute("SELECT COUNT(*) FROM symbolic_nodes WHERE agent_instance = ?", (args.agent_instance,))
        row = cursor.fetchone()
        nodes_count = int(row[0]) if row else 0
    if table_exists(cursor, "symbolic_triples"):
        cursor.execute("SELECT COUNT(*) FROM symbolic_triples WHERE agent_instance = ?", (args.agent_instance,))
        row = cursor.fetchone()
        triples_count = int(row[0]) if row else 0
        cursor.execute(
            """
            SELECT t.id, ns.entity_name AS subject, t.predicate, no.entity_name AS object,
                   t.confidence, t.source_ref, t.status, t.created_at
            FROM symbolic_triples t
            JOIN symbolic_nodes ns ON t.subject_id = ns.id
            JOIN symbolic_nodes no ON t.object_id = no.id
            WHERE t.agent_instance = ?
            ORDER BY t.id DESC LIMIT ?
            """,
            (args.agent_instance, args.limit),
        )
        recent_triples = rows_to_dicts(cursor.fetchall())

    return {
        "probe": "graph",
        "agent_instance": args.agent_instance,
        "total_nodes": nodes_count,
        "total_triples": triples_count,
        "recent_triples": recent_triples,
    }


def query_tom(cursor: sqlite3.Cursor, args: argparse.Namespace) -> Dict[str, Any]:
    snapshots = []
    inbox_items = []
    if table_exists(cursor, "agent_theory_of_mind_snapshots"):
        cursor.execute(
            """
            SELECT id, agent_instance, user_id, snapshot_date,
                   epistemic_state_json, affective_trajectory_json,
                   relational_needs_json, evidence_refs_json, created_at
            FROM agent_theory_of_mind_snapshots
            WHERE agent_instance = ? AND user_id = ?
            ORDER BY snapshot_date DESC LIMIT ?
            """,
            (args.agent_instance, args.user_id, args.limit),
        )
        snapshots = rows_to_dicts(cursor.fetchall())
        for s in snapshots:
            for k in ("epistemic_state_json", "affective_trajectory_json", "relational_needs_json", "evidence_refs_json"):
                raw = s.get(k)
                target = k.replace("_json", "")
                try:
                    s[target] = json.loads(raw) if raw else {}
                except Exception:
                    s[target] = {}

    if table_exists(cursor, "async_maturation_inbox"):
        cursor.execute(
            """
            SELECT id, agent_instance, user_id, inbound_message_text,
                   relational_threshold, status, notes, created_at, delivered_at
            FROM async_maturation_inbox
            WHERE agent_instance = ?
            ORDER BY id DESC LIMIT ?
            """,
            (args.agent_instance, args.limit),
        )
        inbox_items = rows_to_dicts(cursor.fetchall())

    return {
        "probe": "tom",
        "agent_instance": args.agent_instance,
        "user_id": args.user_id,
        "total_snapshots": len(snapshots),
        "recent_snapshots": snapshots,
        "maturation_inbox": inbox_items,
    }


PROBES: Dict[str, Callable[[sqlite3.Cursor, argparse.Namespace], Dict[str, Any]]] = {
    "availability": query_availability,
    "audio": query_audio,
    "dreams": query_dreams,
    "expressions": query_expressions,
    "goals": query_goals,
    "global_admission": query_global_admission,
    "graph": query_graph,
    "identity": query_identity,
    "integration": query_integration,
    "knowledge_gaps": query_knowledge_gaps,
    "loop": query_loop,
    "meta": query_meta,
    "phase_pulses": query_phase_pulses,
    "phase_satisfaction": query_phase_satisfaction,
    "pressure": query_pressure,
    "processing_queue": query_processing_queue,
    "relational_state": query_relational_state,
    "relations": query_relations,
    "rumination": query_rumination,
    "tables": query_tables,
    "tom": query_tom,
    "will": query_will,
    "work": query_work,
    "working_memory": query_working_memory,
    "world": query_world,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only probe for JungAgent production diagnostics.",
        epilog=(
            "Additional explicit CLI (not one of the probes above): "
            "'resumption' runs the R3c read-only resumption assessment with "
            "no scope or database defaults - see "
            "'remote_db_probe.py resumption --help'."
        ),
    )
    parser.add_argument("probe", choices=sorted(PROBES.keys()))
    parser.add_argument("--db-path", default=resolve_default_db_path())
    parser.add_argument("--world-cache-path", default=resolve_default_world_cache_path())
    parser.add_argument("--user-id", default=os.getenv("ADMIN_USER_ID", DEFAULT_ADMIN_USER_ID))
    parser.add_argument("--agent-instance", default=os.getenv("AGENT_INSTANCE", DEFAULT_AGENT_INSTANCE))
    parser.add_argument("--relation-id", default=None)
    parser.add_argument("--scope-kind", choices=("global", "relation"), default="global")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--pretty", action="store_true")
    return parser


def _run_resumption_probe(argv: List[str]) -> int:
    """Dispatch the R3c read-only resumption probe (its own explicit CLI).

    Imported lazily so the generic probe path stays stdlib-only: running any
    other probe must not import the ``engines`` package.
    """
    try:
        from diagnostics import resumption_probe
    except ImportError:  # package import: ``python -m scripts.remote_db_probe``
        from scripts.diagnostics import resumption_probe
    return resumption_probe.main(argv, connect=connect_read_only)


def _run_mcp_scope_probe(argv: List[str]) -> int:
    """Dispatch the read-only, text-free MCP scope/window probe (explicit CLI)."""
    try:
        from diagnostics import mcp_scope_probe
    except ImportError:  # package import: ``python -m scripts.remote_db_probe``
        from scripts.diagnostics import mcp_scope_probe
    return mcp_scope_probe.main(argv, connect=connect_read_only)


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == RESUMPTION_PROBE:
        return _run_resumption_probe(argv[1:])
    if argv and argv[0] == MCP_SCOPE_PROBE:
        return _run_mcp_scope_probe(argv[1:])
    args = build_parser().parse_args(argv)
    if args.probe == "world":
        payload = query_world(None, args)
    else:
        db_path = Path(args.db_path)
        if not db_path.exists():
            print(json.dumps({"error": f"database_not_found: {db_path}"}, ensure_ascii=False))
            return 1
        connection = connect_read_only(str(db_path))
        try:
            payload = PROBES[args.probe](connection.cursor(), args)
        finally:
            connection.close()

    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
