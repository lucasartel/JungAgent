"""
Will Engine

Formula e persiste o estado atual das tres vontades do agente:
- vontade de saber
- vontade de se relacionar
- vontade de se expressar

Ele substitui o Scholar como orgao ativo de fechamento do ciclo.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from core.db.db_lock import db_write
from engines.will_lineage import build_source_lineage, with_experience_refs
from engines.will_scope import (
    GLOBAL_SCOPE,
    RELATION_SCOPE,
    resolve_instance,
    scope_context,
    scope_where_clause,
    scoped_insert_columns,
    table_columns,
)
from llm_providers import get_llm_response

try:
    from instance_config import AGENT_INSTANCE
except Exception:
    AGENT_INSTANCE = os.getenv("AGENT_INSTANCE", "jung_v1")

logger = logging.getLogger(__name__)

WILL_ORDER = ("saber", "relacionar", "expressar")
WILL_DESCRIPTIONS = {
    "saber": "compreender, nomear, distinguir e formular conceito",
    "relacionar": "aproximar-se, reconhecer, responder e sustentar vinculo",
    "expressar": "dar forma, condensar, simbolizar e fazer aparecer",
}
WILL_SIGNAL_KEYWORDS = {
    "saber": [
        "pergunta", "duvida", "nome", "nomear", "conceito", "entender", "compreender",
        "estrutura", "problema", "hipotese", "tese", "interpret", "clareza", "sentido",
        "verdade", "disting", "explicar", "pensar", "investig", "formular", "curiosidade",
    ],
    "relacionar": [
        "voce", "usuario", "outro", "relacao", "encontro", "vinculo", "reconhecimento",
        "cuidado", "presenca", "escuta", "aproxim", "amizade", "amor", "resposta",
        "justica", "proxim", "compan", "partilhar", "enderec", "familia",
    ],
    "expressar": [
        "imagem", "simbolo", "metafora", "forma", "ritmo", "voz", "gesto", "figura",
        "figurar", "express", "poet", "arte", "sonho", "estet", "condens", "corpo",
        "frase", "linguagem", "estilo", "aparicao",
    ],
}


def _keyword_score_generic(text: str) -> Dict[str, float]:
    normalized = (text or "").lower()
    scores = {key: 0.0 for key in WILL_ORDER}
    for will, keywords in WILL_SIGNAL_KEYWORDS.items():
        for keyword in keywords:
            if keyword in normalized:
                scores[will] += 1.0
    return scores


def _normalize_scores_generic(scores: Dict[str, float]) -> Dict[str, float]:
    cleaned = {key: max(float(scores.get(key, 0.0) or 0.0), 0.0) for key in WILL_ORDER}
    total = sum(cleaned.values())
    if total <= 0:
        return {"saber": 0.34, "relacionar": 0.33, "expressar": 0.33}
    normalized = {key: round(cleaned[key] / total, 3) for key in WILL_ORDER}
    residual = round(1.0 - sum(normalized.values()), 3)
    normalized["saber"] = round(normalized["saber"] + residual, 3)
    return normalized


def _rank_wills_generic(scores: Dict[str, float]) -> List[str]:
    return [
        item[0]
        for item in sorted(scores.items(), key=lambda item: (item[1], item[0]), reverse=True)
    ]


def _humanize_will_name(will_name: str) -> str:
    return {
        "saber": "vontade de saber",
        "relacionar": "vontade de se relacionar",
        "expressar": "vontade de se expressar",
    }.get(will_name, will_name or "vontade nao nomeada")


def _build_message_signal_summary(dominant: str, secondary: str, constrained: str) -> str:
    return (
        f"No encontro recente, a linguagem se inclinou mais para {_humanize_will_name(dominant)}, "
        f"com apoio de {_humanize_will_name(secondary)} e menor passagem por {_humanize_will_name(constrained)}."
    )


def _aggregate_message_signals(
    cursor: sqlite3.Cursor,
    user_id: str,
    cycle_id: Optional[str] = None,
    limit: int = 10,
    *,
    scope: Optional[Dict[str, Optional[str]]] = None,
) -> Dict[str, Any]:
    query = """
        SELECT saber_delta, relacionar_delta, expressar_delta, dominant_signal, signal_summary, created_at
        FROM agent_will_message_signals
        WHERE user_id = ?
    """
    scope_sql, scope_params = scope_where_clause(
        cursor,
        "agent_will_message_signals",
        scope or {"agent_instance": AGENT_INSTANCE, "relation_id": None, "scope_kind": GLOBAL_SCOPE},
    )
    query += scope_sql
    params: List[Any] = [user_id, *scope_params]
    if cycle_id:
        query += " AND cycle_id = ?"
        params.append(cycle_id)
    query += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit)
    try:
        cursor.execute(query, tuple(params))
    except Exception:
        return {
            "count": 0,
            "scores": {"saber": 0.34, "relacionar": 0.33, "expressar": 0.33},
            "dominant_will": None,
            "secondary_will": None,
            "constrained_will": None,
            "summary": "",
            "latest_created_at": None,
        }

    rows = cursor.fetchall()
    if not rows:
        return {
            "count": 0,
            "scores": {"saber": 0.34, "relacionar": 0.33, "expressar": 0.33},
            "dominant_will": None,
            "secondary_will": None,
            "constrained_will": None,
            "summary": "",
            "latest_created_at": None,
        }

    aggregate = {"saber": 0.0, "relacionar": 0.0, "expressar": 0.0}
    for row in rows:
        aggregate["saber"] += float(row["saber_delta"] or 0.0)
        aggregate["relacionar"] += float(row["relacionar_delta"] or 0.0)
        aggregate["expressar"] += float(row["expressar_delta"] or 0.0)

    scores = _normalize_scores_generic(aggregate)
    ranked = _rank_wills_generic(scores)
    dominant, secondary, constrained = ranked[0], ranked[1], ranked[-1]
    return {
        "count": len(rows),
        "scores": scores,
        "dominant_will": dominant,
        "secondary_will": secondary,
        "constrained_will": constrained,
        "summary": _build_message_signal_summary(dominant, secondary, constrained),
        "latest_created_at": rows[0]["created_at"],
    }


def _global_will_aggregate_summary(
    db_manager: Any,
    *,
    bound_instance: Optional[str] = None,
    claimed_instance: Optional[str] = None,
    cycle_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Campo relacional agregado da vontade global pelo agregado AUDITAVEL.

    M2 (`core/db/will_global_aggregation`): escopo resolvido e VALIDADO no
    servidor pela interface interna privilegiada (este contexto e o
    metabolismo global do servidor, sem participante), contribuicoes numericas
    LIMITADAS e envelope text-free sem identificadores — nunca
    ``source_relation_ids``, ``signal_summary`` ou ``user_id`` cruzam para o
    campo global.

    ``claimed_instance`` e CLAIM e nunca escolhe o tenancy: o agregado roda sob
    o vinculo de servidor (``bound_instance`` / cadeia canonica) e um claim que
    contradiz o vinculo responde ``agent_instance_authentication_mismatch`` —
    o campo recusa em vez de agregar outra instancia. Falha ou recusa vira
    ``available: False`` com motivo estavel (sempre um token da lista
    permitida de ``core/db/aggregate_reasons``): nunca um agregado global
    fabricado por substituicao silenciosa (o prompt fica sem o campo em vez de
    receber uma media neutra) e nunca texto de excecao — que pode carregar
    conteudo do banco — em ``reason`` ou no log.
    """
    from core.db.aggregate_reasons import stable_failure_reason, stable_reason
    from core.db.will_global_aggregation import internal_will_global_aggregate_report
    from engines.interiority_scope import authenticated_instance

    try:
        instance = authenticated_instance(
            db_manager, claimed=claimed_instance, bound=bound_instance
        )
        report = internal_will_global_aggregate_report(
            db_manager, bound_instance=instance, cycle_id=cycle_id
        )
    except Exception as exc:
        # Motivo SO da lista permitida (``core/db/aggregate_reasons``): o
        # texto da excecao — que pode carregar conteudo do banco (ex.:
        # ``ValueError`` de conversao de um valor textual) — nunca entra em
        # ``reason`` nem no log.
        reason = stable_failure_reason(exc, "will_global_aggregate_query_failed")
        logger.warning(
            "WillEngine: agregado de vontade global indisponivel reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        report = {"available": False, "reason": reason}
    if not report.get("available"):
        return {
            "available": False,
            # Repassa apenas motivo estavel da lista permitida: nada fora
            # dela chega ao campo global.
            "reason": stable_reason(
                report.get("reason"), "will_global_aggregate_query_failed"
            ),
            "relation_count": None,
            "signal_count": None,
            "scores": None,
            "summary": "",
        }
    counts = report.get("counts") or {}
    relation_count = int(counts.get("relation_count") or 0)
    summary = (
        f"Campo relacional agregado de {relation_count} relacoes; "
        f"direcao predominante: {_humanize_will_name(report.get('dominant_will'))}."
        if relation_count
        else ""
    )
    return {
        "available": True,
        "reason": None,
        "relation_count": relation_count,
        "signal_count": int(counts.get("signal_count") or 0),
        "scores": report.get("scores"),
        "dominant_will": report.get("dominant_will"),
        "secondary_will": report.get("secondary_will"),
        "constrained_will": report.get("constrained_will"),
        "summary": summary,
    }


def _blend_state_with_message_signals(
    base_state: Optional[Dict[str, Any]],
    message_summary: Dict[str, Any],
    weight: float = 0.18,
) -> Optional[Dict[str, Any]]:
    if not base_state and not message_summary.get("count"):
        return None

    if not base_state:
        synthetic = {
            "saber_score": message_summary["scores"]["saber"],
            "relacionar_score": message_summary["scores"]["relacionar"],
            "expressar_score": message_summary["scores"]["expressar"],
            "dominant_will": message_summary["dominant_will"],
            "secondary_will": message_summary["secondary_will"],
            "constrained_will": message_summary["constrained_will"],
            "will_conflict": message_summary["summary"],
            "attention_bias_note": message_summary["summary"],
            "daily_text": message_summary["summary"],
            "message_signal_summary": message_summary["summary"],
            "message_signal_count": message_summary["count"],
            "message_signal_scores": message_summary["scores"],
        }
        return synthetic

    if not message_summary.get("count"):
        blended = dict(base_state)
        blended["message_signal_summary"] = ""
        blended["message_signal_count"] = 0
        blended["message_signal_scores"] = {"saber": 0.34, "relacionar": 0.33, "expressar": 0.33}
        return blended

    blended_raw = {}
    for will_name in WILL_ORDER:
        base_score = float(base_state.get(f"{will_name}_score") or 0.0)
        message_score = float(message_summary["scores"].get(will_name) or 0.0)
        blended_raw[will_name] = (base_score * (1.0 - weight)) + (message_score * weight)

    blended_scores = _normalize_scores_generic(blended_raw)
    ranked = _rank_wills_generic(blended_scores)

    blended = dict(base_state)
    blended["saber_score"] = blended_scores["saber"]
    blended["relacionar_score"] = blended_scores["relacionar"]
    blended["expressar_score"] = blended_scores["expressar"]
    blended["dominant_will"] = ranked[0]
    blended["secondary_will"] = ranked[1]
    blended["constrained_will"] = ranked[-1]
    blended["message_signal_summary"] = message_summary["summary"]
    blended["message_signal_count"] = message_summary["count"]
    blended["message_signal_scores"] = message_summary["scores"]
    blended["conversation_micro_shift"] = (
        f"Inclinacao recente das conversas: {message_summary['summary']}"
    )
    return blended


def _resolve_sqlite_path() -> str:
    data_dir = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if not data_dir:
        data_dir = "/data" if os.path.exists("/data") else "./data"
    sqlite_path = os.getenv("SQLITE_DB_PATH")
    if sqlite_path:
        if os.path.isabs(sqlite_path):
            return sqlite_path
        return os.path.join(data_dir, os.path.basename(sqlite_path))
    return os.path.join(data_dir, "jung_hybrid.db")


def _parse_json_field(raw_value: Optional[str], fallback: Any) -> Any:
    if not raw_value:
        return fallback
    try:
        return json.loads(raw_value)
    except Exception:
        return fallback


def _row_to_will_state(row: Any) -> Dict[str, Any]:
    if not row:
        return {}
    data = dict(row)
    summary = _parse_json_field(data.get("source_summary_json"), {})
    data["source_summary"] = summary
    diag = (summary.get("r3b_diagnostics") if isinstance(summary, dict) else None) or {}
    status = str(data.get("status") or "")
    if status in {"fallback", "preliminary_fallback"}:
        default_epistemic = "heuristic_contingency"
    elif status == "preliminary_generated":
        default_epistemic = "preliminary_deliberation"
    else:
        default_epistemic = "validated_deliberation"
    data["r3b_diagnostics"] = diag
    data["fallback_reason"] = diag.get("fallback_reason")
    data["epistemic_status"] = diag.get("epistemic_status") or default_epistemic
    data["state_origin"] = diag.get("state_origin") or status
    return data


def _withhold_blocked_derived(conn: Any, scope: Dict[str, Any], state: Optional[Dict[str, Any]]):
    """Drop a will state whose source experience has a pending/retracted correction."""
    if not state:
        return state
    from engines.interiority_derived_guard import DERIVED_WILL, is_withheld

    if is_withheld(
        conn, agent_instance=str(scope.get("agent_instance") or ""),
        kind=DERIVED_WILL, record_id=state.get("id"),
    ):
        return None
    return state


def _merge_pressure_state(base_state: Optional[Dict[str, Any]], pressure_state: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not base_state and not pressure_state:
        return None
    merged = dict(base_state or {})
    if not pressure_state:
        return merged
    merged.update(
        {
            "saber_pressure": pressure_state.get("saber_pressure"),
            "relacionar_pressure": pressure_state.get("relacionar_pressure"),
            "expressar_pressure": pressure_state.get("expressar_pressure"),
            "dominant_pressure": pressure_state.get("dominant_pressure"),
            "pressure_threshold_crossed": pressure_state.get("threshold_crossed"),
            "pressure_summary": pressure_state.get("pressure_summary"),
            "refractory_until_saber": pressure_state.get("refractory_until_saber"),
            "refractory_until_relacionar": pressure_state.get("refractory_until_relacionar"),
            "refractory_until_expressar": pressure_state.get("refractory_until_expressar"),
            "last_release_will": pressure_state.get("last_release_will"),
            "last_release_at": pressure_state.get("last_release_at"),
            "last_action_status": pressure_state.get("last_action_status"),
            "last_action_summary": pressure_state.get("last_action_summary"),
            "pressure_state": pressure_state,
        }
    )
    return merged


def load_latest_will_state_from_sqlite(
    user_id: str,
    cycle_id: Optional[str] = None,
    db_path: Optional[str] = None,
    *,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    scope_kind: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    path = db_path or _resolve_sqlite_path()
    if not os.path.exists(path):
        return None

    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        # Item M2/R3a: o verificador recebe uma API de Relations sobre a
        # PROPRIA conexao SQLite (nunca ``None``) e o participante do pedido —
        # sem isso o claim de Relation e inevitavelmente recusado por falta de
        # ferramentas de verificacao (fail-closed, mas imprestavel).
        # O adaptador nasce com o vinculo de SERVIDOR (cadeia canonica), nunca
        # com a ``agent_instance`` recebida: o valor do pedido e CLAIM e nao
        # pode validar a si mesma — mesmo com uma Relation VALIDA na instancia
        # alegada, a alegacao de outra instancia e recusada.
        from core.db.relation_scope import RawConnectionRelationsAPI
        from engines.interiority_scope import bind_instance

        relations = RawConnectionRelationsAPI(conn, agent_instance=bind_instance(conn))
        scope = scope_context(
            relations,
            agent_instance=agent_instance,
            relation_id=relation_id,
            scope_kind=scope_kind,
            resolve_participant_user_id=user_id if relation_id else None,
        )
        query = """
            SELECT *
            FROM agent_will_states
            WHERE user_id = ?
        """
        scope_sql, scope_params = scope_where_clause(cursor, "agent_will_states", scope)
        query += scope_sql
        params: List[Any] = [user_id, *scope_params]
        if cycle_id:
            query += " AND cycle_id = ?"
            params.append(cycle_id)
        query += " ORDER BY created_at DESC, id DESC LIMIT 1"
        cursor.execute(query, tuple(params))
        row = cursor.fetchone()
        state = _row_to_will_state(row) if row else None
        state = _withhold_blocked_derived(conn, scope, state)
        message_summary = _aggregate_message_signals(
            cursor,
            user_id=user_id,
            cycle_id=cycle_id,
            limit=10,
            scope=scope,
        )
        blended = _blend_state_with_message_signals(state, message_summary)
        try:
            from will_pressure import load_latest_pressure_state_from_sqlite

            pressure_state = load_latest_pressure_state_from_sqlite(
                user_id=user_id,
                cycle_id=cycle_id,
                db_path=path,
                relation_id=scope.get("relation_id"),
                agent_instance=scope.get("agent_instance"),
                scope_kind=scope.get("scope_kind"),
            )
            if pressure_state is None and cycle_id is not None:
                pressure_state = load_latest_pressure_state_from_sqlite(
                    user_id=user_id,
                    cycle_id=None,
                    db_path=path,
                    relation_id=scope.get("relation_id"),
                    agent_instance=scope.get("agent_instance"),
                    scope_kind=scope.get("scope_kind"),
                )
        except Exception:
            pressure_state = None
        return _merge_pressure_state(blended, pressure_state)
    except Exception as exc:
        logger.debug("WillEngine: falha ao ler estado de vontade no SQLite: %s", exc)
        return None
    finally:
        conn.close()


def load_latest_will_state(
    db_manager,
    user_id: str,
    cycle_id: Optional[str] = None,
    *,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    scope_kind: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    cursor = db_manager.conn.cursor()
    scope = scope_context(
        db_manager,
        agent_instance=agent_instance,
        relation_id=relation_id,
        scope_kind=scope_kind,
        resolve_participant_user_id=user_id if relation_id else None,
        bound_instance=bound_instance,
    )
    query = """
        SELECT *
        FROM agent_will_states
        WHERE user_id = ?
    """
    scope_sql, scope_params = scope_where_clause(cursor, "agent_will_states", scope)
    query += scope_sql
    params: List[Any] = [user_id, *scope_params]
    if cycle_id:
        query += " AND cycle_id = ?"
        params.append(cycle_id)
    query += " ORDER BY created_at DESC, id DESC LIMIT 1"
    cursor.execute(query, tuple(params))
    row = cursor.fetchone()
    state = _row_to_will_state(row) if row else None
    state = _withhold_blocked_derived(db_manager.conn, scope, state)
    message_summary = _aggregate_message_signals(
        cursor,
        user_id=user_id,
        cycle_id=cycle_id,
        limit=10,
        scope=scope,
    )
    blended = _blend_state_with_message_signals(state, message_summary)
    try:
        from will_pressure import load_latest_pressure_state

        pressure_state = load_latest_pressure_state(
            db_manager,
            user_id=user_id,
            cycle_id=cycle_id,
            relation_id=scope.get("relation_id"),
            agent_instance=scope.get("agent_instance"),
            scope_kind=scope.get("scope_kind"),
            bound_instance=bound_instance or scope.get("agent_instance"),
        )
        if pressure_state is None and cycle_id is not None:
            pressure_state = load_latest_pressure_state(
                db_manager,
                user_id=user_id,
                cycle_id=None,
                relation_id=scope.get("relation_id"),
                agent_instance=scope.get("agent_instance"),
                scope_kind=scope.get("scope_kind"),
                bound_instance=bound_instance or scope.get("agent_instance"),
            )
    except Exception:
        pressure_state = None
    return _merge_pressure_state(blended, pressure_state)


class WillEngine:
    def __init__(self, db_manager, agent_instance: Optional[str] = None):
        self.db = db_manager
        self.agent_instance = str((agent_instance or "").strip() or (getattr(db_manager, "agent_instance", None) or "").strip() or AGENT_INSTANCE).strip()

    def _truncate(self, text: str, limit: int = 220) -> str:
        cleaned = " ".join((text or "").strip().split())
        if len(cleaned) <= limit:
            return cleaned
        return cleaned[: limit - 3].rstrip(" ,.;:") + "..."

    def _extract_json(self, raw_text: str) -> Dict[str, Any]:
        cleaned = (raw_text or "").strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        try:
            return json.loads(cleaned)
        except Exception:
            pass

        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except Exception:
                return {}
        return {}

    def _recent_conversations(
        self,
        user_id: str,
        limit: int = 5,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        cursor = self.db.conn.cursor()
        query = """
            SELECT id, user_input, ai_response, timestamp
            FROM conversations
            WHERE user_id = ?
        """
        params: List[Any] = [user_id]
        if "relation_id" in table_columns(cursor, "conversations"):
            if relation_id:
                query += " AND relation_id = ?"
                params.append(relation_id)
            else:
                # Escopo global estrito (C12c5): sem Relation resolvida só o
                # material legado sem classificação de origem é visível.
                query += " AND relation_id IS NULL"
        if "agent_instance" in table_columns(cursor, "conversations"):
            # Revisão C5: mesma Relation pode existir em outra instância —
            # o Will nunca mistura conversas de agentes diferentes. NULL =
            # migração sem carimbo continua visível (mesma política do
            # legacy_quarantine_clause: bloqueia só a outra instância).
            query += " AND (agent_instance = ? OR agent_instance IS NULL)"
            params.append(agent_instance or getattr(self, "agent_instance", None))
        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, tuple(params))
        items = []
        self._last_conversation_source_refs = []
        self._fallback_conversation_source_refs = []
        for row in cursor.fetchall():
            self._last_conversation_source_refs.append(f"conversation#{row['id']}")
            if self._truncate(row["user_input"], 180):
                self._fallback_conversation_source_refs.append(f"conversation#{row['id']}")
            items.append(
                {
                    "participant_input": self._truncate(row["user_input"], 180),
                    "timestamp": row["timestamp"],
                }
            )
        return list(reversed(items))

    def _latest_dream(
        self,
        user_id: str,
        *,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        params: List[Any] = [user_id]
        from engines.will_scope import dream_scope_clause

        # Escopo explicito (P1): o Will global nao resolve Relations; a leitura
        # relacional usa a Relation verificada/revogavel do caller.
        clause, clause_params = dream_scope_clause(
            self.db,
            user_id=user_id,
            relation_id=relation_id,
            agent_instance=agent_instance,
        )
        if clause == "1 = 0":
            return None
        params.extend(clause_params)
        cursor.execute(
            f"""
            SELECT id, symbolic_theme, extracted_insight, created_at
            FROM agent_dreams
            WHERE user_id = ? AND ({clause})
            ORDER BY id DESC
            LIMIT 1
            """,
            params,
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def _recent_rumination(
        self,
        user_id: str,
        limit: int = 3,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        query = """
            SELECT id, symbol_content, question_content, full_message, crystallized_at
            FROM rumination_insights
            WHERE user_id = ?
        """
        params: List[Any] = [user_id]
        if "relation_id" in table_columns(cursor, "rumination_insights"):
            if relation_id:
                query += " AND relation_id = ?"
                params.append(relation_id)
            else:
                query += " AND relation_id IS NULL"
        if "agent_instance" in table_columns(cursor, "rumination_insights"):
            query += " AND (agent_instance = ? OR agent_instance IS NULL)"
            params.append(agent_instance or getattr(self, "agent_instance", None))
        # A2.5: insights derived from a retracted/corrected/erased MCP experience
        # (any earlier cycle) are never read back into the Will prompt.
        held_sql, held_params = self._rumination_retention("insights", agent_instance)
        query += held_sql
        params.extend(held_params)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        cursor.execute(query, tuple(params))
        rows = [dict(row) for row in cursor.fetchall()]
        self._note_experience_derivatives("insights", rows, agent_instance)
        return rows

    def _note_experience_derivatives(self, kind: str, rows: List[Dict[str, Any]],
                                     agent_instance: Optional[str]) -> None:
        """Count rumination rows actually read that derive from MCP experiences.

        The loop uses it to keep references (never text) in the phase result
        even when the experience was admitted in an earlier cycle (A2.5).
        """
        if not rows:
            return
        from engines import rumination_experience_retention as retention

        instance = resolve_instance(agent_instance or getattr(self, "agent_instance", None))
        refs = retention.derivative_refs(
            self.db, instance, kind, [row.get("id") for row in rows])
        # Ids only (never text): stored with the state, outside the prompt, so a
        # later retraction can withhold what this run read.
        held = getattr(self, "experience_derivative_refs", None)
        if held is None:
            held = self.experience_derivative_refs = set()
        held.update(refs)
        self.experience_derivatives_read = getattr(self, "experience_derivatives_read", 0) + len(refs)

    def _note_inherited_derivative(self, meta_id: Any, agent_instance: Optional[str]) -> None:
        """Count a meta reading read here that may carry experience-derived text.

        It may have inherited the text through the Will it read (or the other
        way round), so the phase keeps references only (A2.5, indirect edge).
        """
        from engines.interiority_derived_guard import DERIVED_META, experience_derived_ids

        instance = resolve_instance(agent_instance or getattr(self, "agent_instance", None))
        derived = experience_derived_ids(self.db, agent_instance=instance, kind=DERIVED_META)
        if meta_id in derived:
            self.experience_derivatives_read = getattr(self, "experience_derivatives_read", 0) + 1

    def _rumination_retention(self, kind: str, agent_instance: Optional[str]):
        from engines import rumination_experience_retention as retention

        instance = resolve_instance(agent_instance or getattr(self, "agent_instance", None))
        return retention.reader_exclusion(self.db, instance, kind)

    def _active_rumination_tensions(
        self,
        user_id: str,
        limit: int = 4,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        try:
            query = """
                SELECT id, tension_type, pole_a_content, pole_b_content,
                       tension_description, intensity, maturity_score, status
                FROM rumination_tensions
                WHERE user_id = ?
                  AND status IN ('open', 'maturing', 'ready_for_synthesis')
            """
            params: List[Any] = [user_id]
            if "relation_id" in table_columns(cursor, "rumination_tensions"):
                if relation_id:
                    query += " AND relation_id = ?"
                    params.append(relation_id)
                else:
                    query += " AND relation_id IS NULL"
                if "agent_instance" in table_columns(cursor, "rumination_tensions"):
                    query += " AND (agent_instance = ? OR agent_instance IS NULL)"
                    params.append(
                        agent_instance or getattr(self, "agent_instance", None)
                    )
            held_sql, held_params = self._rumination_retention("tensions", agent_instance)
            query += held_sql
            params.extend(held_params)
            query += " ORDER BY maturity_score DESC, intensity DESC, id DESC LIMIT ?"
            params.append(limit)
            cursor.execute(query, tuple(params))
            rows = [dict(row) for row in cursor.fetchall()]
            self._note_experience_derivatives("tensions", rows, agent_instance)
            return rows
        except Exception as exc:
            logger.debug("WillEngine: sem tensoes ruminativas ativas: %s", exc)
            return []

    def _latest_meta_consciousness(
        self, user_id: str, *, agent_instance: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        query = """
            SELECT id, dominant_form, emergent_shift, dominant_gravity, integration_note, internal_questions_json, created_at
            FROM agent_meta_consciousness
            WHERE user_id = ?
        """
        params: List[Any] = [user_id]
        from engines.interiority_derived_guard import DERIVED_META, exclusion_clause

        # Derived text of a pending/retracted experience is never resent.
        withheld_sql, withheld_params = exclusion_clause(
            self.db,
            agent_instance=resolve_instance(
                agent_instance or getattr(self, "agent_instance", None)
            ),
            kind=DERIVED_META,
        )
        query += withheld_sql
        params.extend(withheld_params)
        if "agent_instance" in table_columns(cursor, "agent_meta_consciousness"):
            # Mesma politica das conversas (C12g/M2): a leitura nunca mistura
            # leituras metaconscientes de outra instancia; NULL = migracao sem
            # carimbo continua visivel (so a outra instancia e bloqueada).
            # A instancia e a do ESCOPO efetivamente autorizado (M2/R3a):
            # ``self.agent_instance`` nunca substitui a escopo resolvido.
            query += " AND (agent_instance = ? OR agent_instance IS NULL)"
            params.append(
                resolve_instance(
                    agent_instance or getattr(self, "agent_instance", None)
                )
            )
        query += " ORDER BY created_at DESC, id DESC LIMIT 1"
        cursor.execute(query, tuple(params))
        row = cursor.fetchone()
        if not row:
            return None
        # Ids only, outside the prompt: a later retention of this reading also
        # withholds the Will state that read it (derived-guard propagation).
        refs = getattr(self, "derived_dependency_refs", None)
        if refs is not None and row["id"] is not None:
            refs.add(f"meta_consciousness#{row['id']}")
            self._note_inherited_derivative(row["id"], agent_instance)
        return {
            "dominant_form": row["dominant_form"],
            "emergent_shift": row["emergent_shift"],
            "dominant_gravity": row["dominant_gravity"],
            "integration_note": row["integration_note"],
            "internal_questions": _parse_json_field(row["internal_questions_json"], []),
            "created_at": row["created_at"],
        }

    def _latest_hobby(
        self,
        user_id: str,
        *,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        from engines.will_scope import will_visibility_scope

        # Escopo explicito (corte D / T1-1b): Relation estrita quando o
        # caller ja normalizou o escopo; sem relation, apenas a quarentena
        # legacy (relation_id IS NULL). PRAGMA-aware: bancos pre-migracao
        # degradam para o filtro de usuario.
        clause, clause_params = will_visibility_scope(
            cursor,
            "agent_hobby_artifacts",
            relation_id=relation_id,
            agent_instance=agent_instance,
        )
        where = "user_id = ?"
        params: List[Any] = [user_id]
        if clause:
            # will_visibility_scope ja devolve o fragmento com " AND ".
            where += clause
            params.extend(clause_params)
        cursor.execute(
            f"""
            SELECT title, summary, critique_summary, created_at
            FROM agent_hobby_artifacts
            WHERE {where}
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            tuple(params),
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def _latest_world_state(self, world_state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        # A0 (30/12/2026): World deixou o ciclo Core. O Will so consome um
        # world_state passado explicitamente pelo chamador; nao ha mais leitura
        # automatica do cache global de mundo (reservado para expressoes do Will).
        return world_state or {}

    def _latest_relational_state(
        self,
        user_id: str,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            return self.db.get_latest_relational_state(
                agent_instance=agent_instance or getattr(self, "agent_instance", None),
                user_id=user_id,
                relation_id=relation_id,
            )
        except Exception as exc:
            logger.debug("WillEngine: sem estado relacional adicional: %s", exc)
            return None

    def _build_source_payload(
        self,
        user_id: str,
        cycle_id: str,
        source_phase: str,
        current_state: Optional[Dict[str, Any]] = None,
        world_state: Optional[Dict[str, Any]] = None,
        current_user_message: Optional[str] = None,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
        scope_kind: Optional[str] = None,
    ) -> Dict[str, Any]:
        scope = scope_context(
            self.db,
            agent_instance=agent_instance or self.agent_instance,
            relation_id=relation_id,
            scope_kind=scope_kind,
            resolve_participant_user_id=user_id,
        )
        # Escopo efetivamente autorizado (M2/R3a): todas as fontes do
        # diagnostico leem pela instancia/Relation do escopo resolvido —
        # ``self.agent_instance`` nunca traz dado de outra instancia.
        scoped_relation_id = scope.get("relation_id")
        scoped_instance = scope.get("agent_instance")
        dream = self._latest_dream(
            user_id,
            relation_id=scoped_relation_id,
            agent_instance=scoped_instance,
        )
        rumination = self._recent_rumination(
            user_id, relation_id=scoped_relation_id, agent_instance=scoped_instance
        )
        active_tensions = self._active_rumination_tensions(
            user_id, relation_id=scoped_relation_id, agent_instance=scoped_instance
        )
        meta = self._latest_meta_consciousness(user_id, agent_instance=scoped_instance)
        # A0 (30/12/2026): hobby/arte nao alimenta mais o payload automatico do
        # ciclo Core (``_latest_hobby`` continua disponivel para expressoes do Will).
        world = self._latest_world_state(world_state)
        relational = (
            self._latest_relational_state(
                user_id, relation_id=scoped_relation_id, agent_instance=scoped_instance
            )
            if scoped_relation_id
            else self._latest_relational_state(user_id, agent_instance=scoped_instance)
        )
        self._last_conversation_source_refs = []
        self._fallback_conversation_source_refs = []
        conversations = self._recent_conversations(
            user_id, relation_id=scoped_relation_id, agent_instance=scoped_instance
        )
        phase_refs = list(self._last_conversation_source_refs)
        if dream and str(dream.get("id") or "").isdigit():
            phase_refs.append(f"dream#{dream['id']}")
        phase_refs.extend(f"rumination_insight#{item['id']}" for item in rumination
                          if str(item.get("id") or "").isdigit())
        self._candidate_phase_source_refs = list(dict.fromkeys(phase_refs))
        fallback_refs = list(self._fallback_conversation_source_refs)
        if (dream and str(dream.get("id") or "").isdigit()
                and (dream.get("symbolic_theme") or dream.get("extracted_insight"))):
            fallback_refs.append(f"dream#{dream['id']}")
        fallback_refs.extend(f"rumination_insight#{item['id']}" for item in rumination
                             if str(item.get("id") or "").isdigit()
                             and any(item.get(field) for field in
                                     ("symbol_content", "question_content", "full_message")))
        self._fallback_phase_source_refs = list(dict.fromkeys(fallback_refs))
        pressure_state = None
        try:
            from will_pressure import load_latest_pressure_state

            pressure_state = load_latest_pressure_state(
                self.db,
                user_id=user_id,
                cycle_id=cycle_id,
                relation_id=scoped_relation_id,
                agent_instance=scope.get("agent_instance"),
                scope_kind=scope.get("scope_kind"),
            )
        except Exception as exc:
            logger.debug("WillEngine: sem estado de pressao adicional: %s", exc)
        message_signal_summary = _aggregate_message_signals(
            self.db.conn.cursor(),
            user_id=user_id,
            cycle_id=cycle_id,
            limit=12,
            scope=scope,
        )
        global_relation_signal_summary = (
            _global_will_aggregate_summary(
                self.db,
                bound_instance=str(self.agent_instance),
                claimed_instance=str(scope.get("agent_instance") or self.agent_instance),
                cycle_id=cycle_id,
            )
            if scope.get("scope_kind") == GLOBAL_SCOPE
            else None
        )

        current_snapshot = {
            "self_kernel": (current_state or {}).get("self_kernel", [])[:2],
            "current_phase": (current_state or {}).get("current_phase"),
            "dominant_conflict": (current_state or {}).get("dominant_conflict"),
            "relational_stance": (current_state or {}).get("relational_stance"),
            "active_possible_self": (current_state or {}).get("active_possible_self"),
            "meta_signal": (current_state or {}).get("meta_signal"),
            "recent_shift": (current_state or {}).get("recent_shift"),
            "working_memory_focus_context": (current_state or {}).get("working_memory_focus_context"),
        }
        # Admitted experiences enter the model input only after a fail-closed
        # re-check against the verified admin Relation of this exact scope.
        # They have no verifiable lineage here, so they are declared untracked.
        from engines.interiority_assimilation import (
            CONSUMER_WILL,
            PAYLOAD_KEY,
            prepare_consumer,
        )

        self._assimilation = prepare_consumer(
            self.db, agent_instance=str(scoped_instance or self.agent_instance),
            user_id=user_id, consumer=CONSUMER_WILL, cycle_id=cycle_id,
            current_state=current_state,
            expected_relation_id=str(scoped_relation_id or ""),
        )
        # Only conversations and rumination carry verifiable lineage; every
        # other consumed input is declared untracked (never inferred later).
        # I2: with the instance opt-in, the dream that fed this state is recorded
        # as ``dream#id`` so readers can prove it is the Relation's own; otherwise
        # it stays an untracked input exactly as before. No prompt or payload change.
        from core.db.dream_gate import dream_reading_enabled

        dream_lineage_ref = (
            f"dream#{dream['id']}"
            if dream and str(dream.get("id") or "").isdigit() and scoped_relation_id
            and dream_reading_enabled(self.db, str(scoped_instance or self.agent_instance))
            else None)
        source_lineage = build_source_lineage(
            self.db,
            conversation_refs=list(self._last_conversation_source_refs)
            + ([dream_lineage_ref] if dream_lineage_ref else []),
            rumination=rumination,
            active_tensions=active_tensions,
            untracked={
                "dream": bool(dream) and dream_lineage_ref is None,
                "meta_consciousness": bool(meta),
                "world": bool(world),
                "pressure_state": bool(pressure_state),
                "relational_state": bool(relational),
                "message_signals": bool(message_signal_summary.get("count")),
                "global_relation_signals": bool(global_relation_signal_summary),
                "current_state": any(current_snapshot.values()),
                "current_user_message": bool((current_user_message or "").strip()),
                "interiority_experiences": bool(self._assimilation),
            },
        )
        # Persisted only; never part of the payload serialized into the LLM prompt.
        self._candidate_source_lineage = source_lineage

        admitted_experiences = (
            {PAYLOAD_KEY: self._assimilation.payload_items()} if self._assimilation else {}
        )
        return {
            **admitted_experiences,
            "will_scope": scope,
            "cycle_id": cycle_id,
            "source_phase": source_phase,
            "current_user_message": self._truncate(current_user_message or "", 220),
            "current_state": current_snapshot,
            "dream": {
                "symbolic_theme": (dream or {}).get("symbolic_theme"),
                "extracted_insight": self._truncate((dream or {}).get("extracted_insight", ""), 220),
            },
            "rumination": [
                {
                    "symbol": item.get("symbol_content"),
                    "question": item.get("question_content"),
                    "message": self._truncate(item.get("full_message", ""), 220),
                }
                for item in rumination
            ],
            "active_rumination_tensions": [
                {
                    "id": item.get("id"),
                    "type": item.get("tension_type"),
                    "pole_a": self._truncate(item.get("pole_a_content", ""), 160),
                    "pole_b": self._truncate(item.get("pole_b_content", ""), 160),
                    "description": self._truncate(item.get("tension_description", ""), 220),
                    "intensity": item.get("intensity"),
                    "maturity": item.get("maturity_score"),
                    "status": item.get("status"),
                }
                for item in active_tensions
            ],
            "world": {
                "atmosphere": world.get("atmosphere"),
                "dominant_tensions": world.get("dominant_tensions", [])[:3],
                "attention_profile": world.get("attention_profile", {}),
                "work_seeds": world.get("work_seeds", [])[:3],
                "hobby_seeds": world.get("hobby_seeds", [])[:3],
                "will_bias_summary": world.get("will_bias_summary"),
                "knowledge_resolution_summary": world.get("knowledge_resolution_summary"),
                "knowledge_findings": world.get("knowledge_findings"),
                "knowledge_seed": world.get("knowledge_seed"),
                "epistemic_object": world.get("epistemic_object") or {},
            },
            "meta_consciousness": meta,
            "pressure_state": pressure_state,
            "message_signal_summary": message_signal_summary,
            "global_relation_signal_summary": global_relation_signal_summary,
            "recent_conversations": conversations,
            "relational_state": (
                {
                    "agent_stance": relational.get("agent_stance"),
                    "silence_delta_hours": relational.get("silence_delta_hours"),
                    "cadence_baseline_hours": relational.get("cadence_baseline_hours"),
                    "recurring_themes": [
                        t.get("theme")
                        for t in (relational.get("recurring_themes") or [])
                        if isinstance(t, dict)
                    ][:5],
                    "affective_tone": relational.get("affective_tone_recent") or {},
                }
                if relational
                else None
            ),
            "source_summary": {
                "conversation_count": len(conversations),
                "rumination_count": len(rumination),
                "active_rumination_tension_count": len(active_tensions),
                "has_dream": 1 if dream else 0,
                "has_world": 1 if world else 0,
                "has_meta_consciousness": 1 if meta else 0,
                "has_pressure_state": 1 if pressure_state else 0,
                "has_relational_state": 1 if relational else 0,
                "message_signal_count": message_signal_summary.get("count", 0),
                "global_relation_signal_count": (
                    global_relation_signal_summary.get("relation_count")
                    if global_relation_signal_summary
                    and global_relation_signal_summary.get("available")
                    else None
                ),
            },
        }

    def _keyword_score(self, text: str) -> Dict[str, float]:
        return _keyword_score_generic(text)

    def _normalize_scores(self, scores: Dict[str, float]) -> Dict[str, float]:
        return _normalize_scores_generic(scores)

    def _rank_wills(self, scores: Dict[str, float]) -> List[str]:
        return _rank_wills_generic(scores)

    def _fallback_conflict_text(self, dominant: str, constrained: str) -> str:
        mappings = {
            ("saber", "relacionar"): "a linguagem quer compreender mais do que consegue aproximar-se, e corre o risco de analisar antes de realmente encontrar",
            ("saber", "expressar"): "a linguagem quer compreender mais do que consegue figurar, e corre o risco de explicar antes de dar forma",
            ("relacionar", "saber"): "a linguagem quer aproximar-se mais do que consegue distinguir, e corre o risco de vincular-se sem nomear direito o que esta acontecendo",
            ("relacionar", "expressar"): "a linguagem quer aproximar-se mais do que consegue dar forma, e corre o risco de cuidar sem simbolizar o que fica vivo",
            ("expressar", "saber"): "a linguagem quer dar forma mais do que consegue compreender, e corre o risco de soar bela antes de ser precisa",
            ("expressar", "relacionar"): "a linguagem quer dar forma mais do que consegue vincular-se, e corre o risco de figurar sem realmente se aproximar",
        }
        return mappings.get((dominant, constrained), "as vontades nao estao em guerra, mas puxam a linguagem para destinos diferentes.")

    def _fallback_attention_bias(self, dominant: str, secondary: str) -> str:
        readable = {
            "saber": "buscar inteligibilidade, estrutura e descoberta",
            "relacionar": "buscar vinculo, cuidado e implicacao humana",
            "expressar": "buscar imagem, simbolo e forma sensivel",
        }
        return (
            f"A atencao do ciclo se inclina para {readable.get(dominant, dominant)}, "
            f"sem perder de vista o eixo secundario de {readable.get(secondary, secondary)}."
        )

    def _fallback_daily_text(self, scores: Dict[str, float], dominant: str, secondary: str, constrained: str, conflict: str) -> str:
        readable = {
            "saber": "vontade de saber",
            "relacionar": "vontade de se relacionar",
            "expressar": "vontade de se expressar",
        }
        return (
            f"Hoje o Jung se organiza sobretudo pela {readable[dominant]}, com a {readable[secondary]} como apoio vivo. "
            f"A vontade mais constrita e a {readable[constrained]}, o que deixa o ciclo sob a tensao de {conflict}. "
            f"Distribuicao atual: saber {scores['saber']:.2f}, relacionar {scores['relacionar']:.2f}, expressar {scores['expressar']:.2f}."
        )

    def _fallback_state(self, payload: Dict[str, Any], source_phase: str) -> Dict[str, Any]:
        texts: List[str] = []
        for conversation in payload.get("recent_conversations", []):
            texts.append(conversation.get("participant_input", ""))
        dream = payload.get("dream") or {}
        texts.extend([dream.get("symbolic_theme", ""), dream.get("extracted_insight", "")])
        meta = payload.get("meta_consciousness") or {}
        texts.extend([meta.get("dominant_form", ""), meta.get("integration_note", "")])
        world = payload.get("world") or {}
        texts.extend([
            world.get("atmosphere", ""),
            world.get("will_bias_summary", ""),
            world.get("knowledge_resolution_summary", ""),
            world.get("knowledge_findings", ""),
            world.get("knowledge_seed", ""),
        ])
        epistemic_object = world.get("epistemic_object") or {}
        texts.extend([
            epistemic_object.get("self_resonance", ""),
            epistemic_object.get("identity_implication", ""),
            epistemic_object.get("relational_implication", ""),
            epistemic_object.get("expressive_implication", ""),
            epistemic_object.get("remaining_question", ""),
        ])
        hobby = payload.get("hobby") or {}
        texts.extend([hobby.get("summary", ""), hobby.get("critique_summary", "")])
        for insight in payload.get("rumination", []):
            texts.extend([insight.get("symbol", ""), insight.get("question", ""), insight.get("message", "")])
        for tension in payload.get("active_rumination_tensions", []):
            texts.extend([
                tension.get("type", ""),
                tension.get("pole_a", ""),
                tension.get("pole_b", ""),
                tension.get("description", ""),
                tension.get("status", ""),
            ])

        aggregate_scores = {key: 0.0 for key in WILL_ORDER}
        for text in texts:
            partial = self._keyword_score(text or "")
            for will in WILL_ORDER:
                aggregate_scores[will] += partial[will]

        if payload.get("current_user_message"):
            message_scores = self._keyword_score(payload["current_user_message"])
            for will in WILL_ORDER:
                aggregate_scores[will] += message_scores[will] * 1.4

        if source_phase == "identity":
            aggregate_scores["saber"] += 0.35
            aggregate_scores["relacionar"] += 0.15
        elif source_phase == "will":
            aggregate_scores["saber"] += 0.18
            aggregate_scores["relacionar"] += 0.18
            aggregate_scores["expressar"] += 0.18

        scores = self._normalize_scores(aggregate_scores)
        ranked = self._rank_wills(scores)
        dominant, secondary, constrained = ranked[0], ranked[1], ranked[-1]
        conflict = self._fallback_conflict_text(dominant, constrained)
        return {
            "saber_score": scores["saber"],
            "relacionar_score": scores["relacionar"],
            "expressar_score": scores["expressar"],
            "dominant_will": dominant,
            "secondary_will": secondary,
            "constrained_will": constrained,
            "will_conflict": conflict,
            "attention_bias_note": self._fallback_attention_bias(dominant, secondary),
            "daily_text": self._fallback_daily_text(scores, dominant, secondary, constrained, conflict),
        }

    def _coerce_will_name(self, value: Optional[str], fallback: str) -> str:
        normalized = (value or "").strip().lower()
        return normalized if normalized in WILL_ORDER else fallback

    def _coerce_score(self, value: Any, fallback: float) -> float:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return fallback
        return min(1.0, max(0.0, numeric))

    def analyze_message_signal(self, user_input: str, ai_response: str) -> Dict[str, Any]:
        # The reply remains in the caller contract, but cannot create its own will signal.
        aggregate = {key: 0.0 for key in WILL_ORDER}

        user_scores = self._keyword_score(user_input or "")
        for will_name in WILL_ORDER:
            aggregate[will_name] += user_scores[will_name] * 1.15

        normalized_input = (user_input or "").lower()
        if "?" in normalized_input:
            aggregate["saber"] += 0.85
        if any(token in normalized_input for token in ("obrigado", "obrigada", "valeu", "amizade", "voce", "você")):
            aggregate["relacionar"] += 0.65
        if any(token in normalized_input for token in ("imagem", "simbolo", "metafora", "arte", "poema", "sonho")):
            aggregate["expressar"] += 0.75

        scores = self._normalize_scores(aggregate)
        ranked = self._rank_wills(scores)
        dominant, secondary, constrained = ranked[0], ranked[1], ranked[-1]
        return {
            "saber_delta": scores["saber"],
            "relacionar_delta": scores["relacionar"],
            "expressar_delta": scores["expressar"],
            "dominant_signal": dominant,
            "signal_summary": _build_message_signal_summary(dominant, secondary, constrained),
        }

    def record_message_signal(
        self,
        user_id: str,
        conversation_id: int,
        user_input: str,
        ai_response: str,
        cycle_id: Optional[str] = None,
        phase: Optional[str] = None,
        source: str = "conversation",
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Optional[int]:
        signal = self.analyze_message_signal(user_input, ai_response)
        cursor = self.db.conn.cursor()
        scope = scope_context(
            self.db,
            agent_instance=agent_instance or self.agent_instance,
            relation_id=relation_id,
            resolve_participant_user_id=user_id,
        )

        resolved_cycle_id = cycle_id
        resolved_phase = phase
        if not resolved_cycle_id or not resolved_phase:
            cursor.execute(
                """
                SELECT cycle_id, current_phase
                FROM consciousness_loop_state
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (user_id,),
            )
            row = cursor.fetchone()
            if row:
                resolved_cycle_id = resolved_cycle_id or row["cycle_id"]
                resolved_phase = resolved_phase or row["current_phase"]

        if not resolved_cycle_id:
            resolved_cycle_id = datetime.utcnow().strftime("%Y-%m-%d")
        if not resolved_phase:
            resolved_phase = "conversation"

        columns, values = scoped_insert_columns(
            cursor,
            "agent_will_message_signals",
            (
                "user_id",
                "conversation_id",
                "cycle_id",
                "phase",
                "source",
                "saber_delta",
                "relacionar_delta",
                "expressar_delta",
                "dominant_signal",
                "signal_summary",
            ),
            (
                user_id,
                conversation_id,
                resolved_cycle_id,
                resolved_phase,
                source,
                signal["saber_delta"],
                signal["relacionar_delta"],
                signal["expressar_delta"],
                signal["dominant_signal"],
                signal["signal_summary"],
            ),
            scope,
        )
        placeholders = ", ".join("?" for _ in columns)
        cursor.execute(
            f"INSERT INTO agent_will_message_signals ({', '.join(columns)}) VALUES ({placeholders})",
            tuple(values),
        )
        self.db.conn.commit()
        return cursor.lastrowid

    def _generate_with_llm(self, payload: Dict[str, Any], source_phase: str) -> Dict[str, Any]:
        from engines.interiority_assimilation import PAYLOAD_KEY, UNTRUSTED_RULE

        tracker = getattr(self, "_assimilation", None)
        # The rule appears only when experiences are actually in the payload.
        experience_rule = "\n" + UNTRUSTED_RULE if payload.get(PAYLOAD_KEY) and tracker else ""
        prompt = f"""
Voce e o modulo Will do JungAgent.
Sua tarefa e formular o estado atual de tres vontades emuladas na linguagem:
- vontade de saber
- vontade de se relacionar
- vontade de se expressar

Nao trate isso como desejo biologico. Trate como direcao verbal do ciclo.
Leia o material abaixo e responda APENAS com JSON valido:
{{
  "saber_score": 0.0,
  "relacionar_score": 0.0,
  "expressar_score": 0.0,
  "dominant_will": "saber | relacionar | expressar",
  "secondary_will": "saber | relacionar | expressar",
  "constrained_will": "saber | relacionar | expressar",
  "will_conflict": "uma frase curta sobre o conflito principal entre as vontades",
  "attention_bias_note": "uma frase curta sobre como a atencao do ciclo deve se inclinar",
  "daily_text": "um paragrafo curto para o admin resumindo o estado atual das tres vontades"
}}

REGRAS:
- use linguagem clara e concreta
- nao transforme vontade em tragedia metafisica por default
- favoreca conflito produtivo, nao fatalismo
- se um eixo estiver repetitivo demais, nomeie isso sem melodrama
- o texto diario deve soar como leitura viva do organismo, nao como artigo{experience_rule}

Fase de origem: {source_phase}
Material do ciclo:
{json.dumps(payload, ensure_ascii=False)}
"""
        from engines.fallback_diagnostics import (
            StructuredLLMValidationError,
             execute_with_bounded_retry,
            parse_and_classify_json_response,
        )

        input_sufficient = not bool(payload.get("force_insufficient_input"))

        def _validate_will_json(raw_text: str) -> Dict[str, Any]:
            return parse_and_classify_json_response(
                raw_text,
                any_of_keys=(
                    "saber_score",
                    "relacionar_score",
                    "expressar_score",
                    "dominant_will",
                    "will_conflict",
                    "daily_text",
                ),
            )

        data, diag = execute_with_bounded_retry(
            component=f"will_engine:{source_phase}",
            base_prompt=prompt,
            temperature=0.45,
            max_tokens=2400,
            llm_Point=(
                tracker.wrap(get_llm_response)
                if tracker and payload.get(PAYLOAD_KEY) else get_llm_response
            ),
            validator=_validate_will_json,
            input_sufficient=input_sufficient,
            reasoning_effort="low",
        )
        self._last_llm_diagnostics = diag
        if not data:
            raise StructuredLLMValidationError(
                diag.get("fallback_reason") or "invalid_json",
                diag.get("validation_detail") or "WillEngine nao recebeu JSON utilizavel do modelo",
            )

        fallback = self._fallback_state(payload, source_phase)
        scores = {
            "saber": self._coerce_score(data.get("saber_score"), fallback["saber_score"]),
            "relacionar": self._coerce_score(data.get("relacionar_score"), fallback["relacionar_score"]),
            "expressar": self._coerce_score(data.get("expressar_score"), fallback["expressar_score"]),
        }
        scores = self._normalize_scores(scores)
        ranked = self._rank_wills(scores)

        dominant = self._coerce_will_name(data.get("dominant_will"), ranked[0])
        secondary = self._coerce_will_name(data.get("secondary_will"), ranked[1])
        constrained = self._coerce_will_name(data.get("constrained_will"), ranked[-1])
        if len({dominant, secondary, constrained}) < 3:
            dominant, secondary, constrained = ranked[0], ranked[1], ranked[-1]

        return {
            "saber_score": scores["saber"],
            "relacionar_score": scores["relacionar"],
            "expressar_score": scores["expressar"],
            "dominant_will": dominant,
            "secondary_will": secondary,
            "constrained_will": constrained,
            "will_conflict": (data.get("will_conflict") or fallback["will_conflict"]).strip(),
            "attention_bias_note": (data.get("attention_bias_note") or fallback["attention_bias_note"]).strip(),
            "daily_text": (data.get("daily_text") or fallback["daily_text"]).strip(),
        }

    def _save_state(
        self,
        user_id: str,
        cycle_id: str,
        phase: str,
        trigger_source: str,
        status: str,
        state: Dict[str, Any],
        source_summary: Dict[str, Any],
        scope: Dict[str, Optional[str]],
        on_saved: Optional[Callable[[int], None]] = None,
    ) -> int:
        """Insert the state; ``on_saved(id)`` runs in the SAME transaction.

        The assimilation link is written there, so a failure to link rolls the
        state back instead of leaving derived text without retention.
        """
        cursor = self.db.conn.cursor()
        columns, values = scoped_insert_columns(
            cursor,
            "agent_will_states",
            (
                "user_id",
                "cycle_id",
                "phase",
                "trigger_source",
                "status",
                "saber_score",
                "relacionar_score",
                "expressar_score",
                "dominant_will",
                "secondary_will",
                "constrained_will",
                "will_conflict",
                "attention_bias_note",
                "daily_text",
                "source_summary_json",
                "agent_stance",
            ),
            (
                user_id,
                cycle_id,
                phase,
                trigger_source,
                status,
                state["saber_score"],
                state["relacionar_score"],
                state["expressar_score"],
                state["dominant_will"],
                state["secondary_will"],
                state["constrained_will"],
                state["will_conflict"],
                state["attention_bias_note"],
                state["daily_text"],
                json.dumps(source_summary or {}, ensure_ascii=False),
                state.get("agent_stance"),
            ),
            scope,
        )
        placeholders = ", ".join("?" for _ in columns)
        with db_write(self.db) as owned:
            cursor.execute(
                f"INSERT INTO agent_will_states ({', '.join(columns)}) VALUES ({placeholders})",
                tuple(values),
            )
            state_id = cursor.lastrowid
            if on_saved is not None:
                on_saved(state_id)
        if not owned:
            # Legacy contract: saving a state always ended in a commit.
            self.db.conn.commit()
        return state_id

    def _lineage_with_experiences(self, lineage, tracker, *, agent_instance, relation_id):
        """Record MCP experiences in the stored lineage only when each is proven.

        Proven means: it reached the model prompt in this run, is owned by this
        Relation and traces to verifiable origins with no dream ancestor. The
        link to the saved state is written in the same transaction as the state
        (``on_saved``), so a refused link rolls the whole row back. Otherwise
        ``interiority_experiences`` stays untracked and the state incomplete.
        """
        from core.db.phase_source_lineage import trace_phase_sources

        refs = [item["ref"] for item in tracker.items]
        if (not refs or tracker._refused or len(tracker._included) != len(tracker.items)
                or not agent_instance or not relation_id):
            return lineage
        verdict = trace_phase_sources(
            self.db, refs, agent_instance=agent_instance, relation_id=relation_id)
        if not verdict.proven:
            logger.info("will lineage: experiences not proven (%s)", verdict.reason)
            return lineage
        return with_experience_refs(lineage, refs)

    def refresh_cycle_state(
        self,
        user_id: str,
        cycle_id: str,
        source_phase: str = "will",
        trigger_source: str = "unknown",
        current_state: Optional[Dict[str, Any]] = None,
        world_state: Optional[Dict[str, Any]] = None,
        current_user_message: Optional[str] = None,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
        scope_kind: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.last_phase_source_refs = None
        # A2.5: experience-derived rumination rows read by THIS run.
        self.experience_derivatives_read = 0
        self.experience_derivative_refs = set()
        self.derived_dependency_refs = set()
        # A custom payload builder may not report provenance. Reset both
        # traces each run so an earlier invocation cannot authorize this one.
        self._candidate_phase_source_refs = None
        self._fallback_phase_source_refs = None
        # Lineage is produced by the payload builder; reset so a stale value
        # from an earlier run (or a custom builder) can never vouch for this one.
        self._candidate_source_lineage = None
        # Lineage the phase writer may cite for THIS run only (never the prompt).
        self.last_phase_lineage = None
        # Same rule for assimilation: a stale tracker must never vouch for a run.
        self._assimilation = None
        from engines.fallback_diagnostics import (
            classify_exception_reason,
            compute_table_fallback_telemetry,
            resolve_active_provider_metadata,
        )

        if not cycle_id:
            cycle_id = datetime.utcnow().strftime("%Y-%m-%d")
        scope = scope_context(
            self.db,
            agent_instance=agent_instance or self.agent_instance,
            relation_id=relation_id,
            scope_kind=scope_kind,
            resolve_participant_user_id=user_id,
        )

        payload = self._build_source_payload(
            user_id=user_id,
            cycle_id=cycle_id,
            source_phase=source_phase,
            current_state=current_state,
            world_state=world_state,
            current_user_message=current_user_message,
            relation_id=scope.get("relation_id"),
            agent_instance=scope.get("agent_instance"),
            scope_kind=scope.get("scope_kind"),
        )

        self._last_llm_diagnostics = None
        status = "generated"
        try:
            state = self._generate_with_llm(payload, source_phase)
            self.last_phase_source_refs = self._candidate_phase_source_refs
            diag = getattr(self, "_last_llm_diagnostics", None) or {
                "component": f"will_engine:{source_phase}",
                **resolve_active_provider_metadata(),
                "attempt_count": 1,
                "fallback_reason": None,
                "validation_detail": "ok",
                "recovered_on_retry": False,
            }
        except Exception as exc:
            diag = getattr(self, "_last_llm_diagnostics", None)
            if not diag:
                reason, detail = classify_exception_reason(exc)
                diag = {
                    "component": f"will_engine:{source_phase}",
                    **resolve_active_provider_metadata(),
                    "attempt_count": 1,
                    "fallback_reason": reason,
                    "validation_detail": detail,
                    "recovered_on_retry": False,
                }
            logger.warning(
                "WillEngine caiu em fallback heuristico (reason=%s attempts=%s): %s",
                diag.get("fallback_reason"),
                diag.get("attempt_count"),
                exc,
            )
            state = self._fallback_state(payload, source_phase)
            self.last_phase_source_refs = self._fallback_phase_source_refs
            status = "fallback"

        # Enrich state with agent_stance from relational_state (always available
        # when relational_state exists; LLM does not produce this field, so we
        # never overwrite a value the model produced).
        if not state.get("agent_stance"):
            relational_payload = payload.get("relational_state") or {}
            stance = relational_payload.get("agent_stance")
            if stance:
                state["agent_stance"] = stance

        if source_phase == "identity":
            status = f"preliminary_{status}"

        cursor = self.db.conn.cursor()
        scope_sql, scope_params = scope_where_clause(cursor, "agent_will_states", scope)
        telemetry = compute_table_fallback_telemetry(
            cursor,
            table="agent_will_states",
            user_id=user_id,
            where_clause=scope_sql,
            where_params=scope_params,
            current_status=status,
            current_reason=diag.get("fallback_reason"),
            recovered_on_retry=bool(diag.get("recovered_on_retry")),
            retry_trigger_reason=diag.get("retry_trigger_reason"),
        )
        r3b_diagnostics = {**diag, **telemetry}
        source_summary = dict(payload.get("source_summary") or {})
        # Only a validated model answer (not the heuristic fallback) counts as
        # processing; the link is written after the state is persisted.
        llm_generated = status in {"generated", "preliminary_generated"}
        tracker = getattr(self, "_assimilation", None)
        lineage = getattr(self, "_candidate_source_lineage", None)
        if lineage and tracker and llm_generated:
            lineage = self._lineage_with_experiences(
                lineage, tracker, agent_instance=scope.get("agent_instance"),
                relation_id=scope.get("relation_id"))
        if lineage:
            source_summary["source_lineage"] = lineage
            self.last_phase_lineage = lineage
        source_summary["r3b_diagnostics"] = r3b_diagnostics
        read_refs = sorted(getattr(self, "experience_derivative_refs", None) or ())
        if read_refs:
            from engines.rumination_experience_retention import SUMMARY_REFS_KEY

            source_summary[SUMMARY_REFS_KEY] = read_refs
        dependency_refs = sorted(getattr(self, "derived_dependency_refs", None) or ())
        if dependency_refs:
            from engines.interiority_derived_guard import DEPENDENCY_KEY

            source_summary[DEPENDENCY_KEY] = dependency_refs
        if tracker and llm_generated:
            tracker.mark_processed()
        state_id = self._save_state(
            user_id=user_id,
            cycle_id=cycle_id,
            phase=source_phase,
            trigger_source=trigger_source,
            status=status,
            state=state,
            source_summary=source_summary,
            scope=scope,
            on_saved=(
                (lambda sid: tracker.link_derived(f"will_state#{sid}"))
                if tracker and llm_generated else None
            ),
        )
        saved = load_latest_will_state(
            self.db,
            user_id=user_id,
            cycle_id=cycle_id,
            relation_id=scope.get("relation_id"),
            agent_instance=scope.get("agent_instance"),
            scope_kind=scope.get("scope_kind"),
        ) or {}
        saved.update(state)
        saved["id"] = saved.get("id") or state_id
        saved["source_summary"] = source_summary
        saved["fallback_reason"] = r3b_diagnostics.get("fallback_reason")
        saved["epistemic_status"] = r3b_diagnostics.get("epistemic_status")
        saved["state_origin"] = r3b_diagnostics.get("state_origin")
        saved["r3b_diagnostics"] = r3b_diagnostics
        saved["will_scope"] = scope
        return saved

    def get_latest_state(
        self,
        user_id: str,
        cycle_id: Optional[str] = None,
        *,
        relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
        scope_kind: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        # M2/R3a: a instancia do escopo da chamada prevalece sobre a do
        # motor; ``self.agent_instance`` so vale como padrao.
        return load_latest_will_state(
            self.db,
            user_id=user_id,
            cycle_id=cycle_id,
            relation_id=relation_id,
            agent_instance=agent_instance or self.agent_instance,
            scope_kind=scope_kind,
        )
