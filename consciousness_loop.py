"""
Orquestrador do Loop de Consciencia.

- define fases e ritmo base do ciclo;
- sincroniza a fase atual com o relogio;
- registra eventos/resultados observaveis no SQLite;
- executa fases reais do metabolismo introvertido e extrovertido.
"""

from __future__ import annotations

import json
import logging
import asyncio
import base64
import os
import sqlite3
import traceback
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from payload_storage import sanitize_persisted_payload
from engines.phase_provenance import (
    declare_sources, finalize_phase_provenance, insight_retention, max_insight_id,
)
from instance_config import AGENT_INSTANCE, ADMIN_USER_ID

logger = logging.getLogger(__name__)

try:
    LOOP_TIMEZONE = ZoneInfo("America/Sao_Paulo")
except ZoneInfoNotFoundError:
    LOOP_TIMEZONE = timezone(timedelta(hours=-3))
DEFAULT_LOOP_MODE = "24h"
CONSECUTIVE_FAILURE_ALERT_THRESHOLD = 3
DEFAULT_PHASE_RETRY_LIMIT = 2
DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES = 10
MAX_PHASE_PULSE_COUNT = 8

RECOVERABLE_EXCEPTION_HINTS = (
    "timeout",
    "connection",
    "temporar",
    "rate",
    "429",
    "502",
    "503",
    "504",
    "serviceunavailable",
)
CONFIGURATION_EXCEPTION_HINTS = (
    "api key",
    "token",
    "credential",
    "secret",
    "not configured",
    "nao configur",
    "não configur",
    "missing",
    "environment",
)
FATAL_EXCEPTION_TYPES = {
    "AttributeError",
    "ImportError",
    "ModuleNotFoundError",
    "NameError",
    "SyntaxError",
    "TypeError",
}


@dataclass(frozen=True)
class LoopPhase:
    key: str
    label: str
    start_hour: int
    end_hour: int
    trigger_name: str
    placeholder_summary: str


# Ciclo circadiano Core (Documento Mestre V2, corte A0, decisao de 30/12/2026):
# cinco fases, sem sobreposicao e cobrindo as 24h. ``rumination_intro`` absorve
# a antiga janela diurna (03h-19h) para que ``rumination_extro`` (19h) e
# ``will`` (22h) mantenham seus horarios de disparo.
PHASES: List[LoopPhase] = [
    LoopPhase("dream", "Dream", 0, 2, "dream_phase", "Placeholder onirico executado; aguardando integracao nativa do Dream Engine."),
    LoopPhase("identity", "Identity", 2, 3, "identity_phase", "Placeholder identitario executado; aguardando integracao da consolidacao nuclear."),
    LoopPhase("rumination_intro", "Rumination (I)", 3, 19, "rumination_intro_phase", "Placeholder de ruminacao introvertida executado para manter continuidade do ciclo."),
    LoopPhase("rumination_extro", "Rumination (II)", 19, 22, "rumination_extro_phase", "Placeholder de ruminacao extrovertida executado para recolher o dia simbolico."),
    LoopPhase("will", "Will", 22, 24, "will_phase", "Placeholder de fechamento volitivo executado; aguardando acoplamento ao Will Engine."),
]

# Fases retiradas do ciclo automatico no corte A0. Os modulos (``work/``,
# ``world_consciousness.py``, ``hobby_art_engine.py``), suas tabelas e rotas
# admin continuam existindo: ``work`` fica pausado e ``world``/``hobby`` ficam
# reservados para expressoes futuras do modulo Will. Estas definicoes servem
# apenas para ler/encerrar registros historicos (resultados, pulsos, config) com
# as janelas que tinham; nenhuma delas e agendada ou executada pelo loop.
RETIRED_PHASES: List[LoopPhase] = [
    LoopPhase("world", "World Consciousness", 6, 9, "world_phase", "Fase retirada do ciclo Core (A0); reservada para expressoes do Will (Saber)."),
    LoopPhase("work", "Work/Action", 9, 15, "work_phase", "Fase retirada do ciclo Core (A0); modulo Work pausado e preservado."),
    LoopPhase("hobby", "Hobby/Art", 15, 19, "hobby_phase", "Fase retirada do ciclo Core (A0); reservada para expressoes do Will (Expressar)."),
]

PHASE_BY_KEY = {phase.key: phase for phase in PHASES}
RETIRED_PHASE_KEYS = frozenset(phase.key for phase in RETIRED_PHASES)
# Leitura de historico: fases ativas e aposentadas.
LEGACY_PHASE_BY_KEY = {**{phase.key: phase for phase in RETIRED_PHASES}, **PHASE_BY_KEY}


class ConsciousnessLoopManager:
    def __init__(self, db_manager, agent_instance=None):
        self.db = db_manager
        self.agent_instance = str((agent_instance or "").strip() or (getattr(db_manager, "agent_instance", None) or "").strip() or AGENT_INSTANCE).strip()
        self.admin_user_id = ADMIN_USER_ID
        from engines.loop_post_commit_integration import ensure_schema
        from engines.loop_failure_post_commit_integration import ensure_schema as ensure_failure_schema

        ensure_schema(self.db)
        ensure_failure_schema(self.db)

    def _world_fetcher(self):
        """Return a world source whose cache belongs to this instance."""
        from world_consciousness import WorldConsciousnessFetcher

        return WorldConsciousnessFetcher(agent_instance=self.agent_instance)

    def _is_default_instance(self) -> bool:
        import instance_config

        default_instance = str(getattr(instance_config, "AGENT_INSTANCE", "") or "").strip()
        return bool(self.agent_instance and default_instance and self.agent_instance == default_instance)

    def _rumination_ownership_scope(self, cursor, table: str):
        columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
        relation_id = None
        resolver = getattr(self.db, "resolve_relation_id", None)
        if callable(resolver):
            try:
                relation_id = resolver(
                    agent_instance=self.agent_instance,
                    participant_user_id=str(self.admin_user_id),
                )
            except Exception as exc:
                logger.warning("LOOP could not resolve admin rumination Relation: %s", exc)

        is_default = self._is_default_instance()
        clauses, params = [], []
        if "relation_id" in columns:
            if relation_id:
                clauses.append("relation_id = ?")
                params.append(str(relation_id))
            else:
                clauses.append("relation_id IS NULL")
        if "agent_instance" in columns:
            if relation_id:
                clauses.append("agent_instance = ?")
                params.append(str(self.agent_instance))
            elif is_default:
                clauses.append("(agent_instance = ? OR agent_instance IS NULL)")
                params.append(str(self.agent_instance))
            else:
                clauses.append("agent_instance = ?")
                params.append(str(self.agent_instance))
        elif not is_default:
            clauses.append("1 = 0")
        suffix = "".join(f" AND {clause}" for clause in clauses)
        return relation_id, columns, suffix, params

    def _now(self) -> datetime:
        return datetime.now(LOOP_TIMEZONE)

    def _serialize(self, value) -> str:
        return json.dumps(value or [], ensure_ascii=False)

    def _serialize_raw_result(self, value: Any) -> str:
        return json.dumps(sanitize_persisted_payload(value or {}), ensure_ascii=False)

    def _phase_window_for(self, now: Optional[datetime] = None) -> Dict:
        current = now or self._now()
        current = current.astimezone(LOOP_TIMEZONE)
        current_minutes = current.hour * 60 + current.minute

        for index, phase in enumerate(PHASES):
            start_minutes = phase.start_hour * 60
            end_minutes = phase.end_hour * 60
            if start_minutes <= current_minutes < end_minutes:
                phase_start = datetime.combine(current.date(), time(hour=phase.start_hour), tzinfo=LOOP_TIMEZONE)
                if phase.end_hour == 24:
                    phase_deadline = datetime.combine(current.date() + timedelta(days=1), time.min, tzinfo=LOOP_TIMEZONE)
                else:
                    phase_deadline = datetime.combine(current.date(), time(hour=phase.end_hour), tzinfo=LOOP_TIMEZONE)

                next_phase = PHASES[(index + 1) % len(PHASES)]
                next_cycle_id = current.date().isoformat()
                if phase.key == "will":
                    next_cycle_id = (current.date() + timedelta(days=1)).isoformat()

                return {
                    "cycle_id": current.date().isoformat(),
                    "phase": phase,
                    "next_phase": next_phase,
                    "phase_started_at": phase_start,
                    "phase_deadline_at": phase_deadline,
                    "next_cycle_id": next_cycle_id,
                }

        fallback = PHASES[0]
        midnight = datetime.combine(current.date(), time.min, tzinfo=LOOP_TIMEZONE)
        return {
            "cycle_id": current.date().isoformat(),
            "phase": fallback,
            "next_phase": PHASES[1],
            "phase_started_at": midnight,
            "phase_deadline_at": midnight + timedelta(hours=2),
            "next_cycle_id": current.date().isoformat(),
        }

    def _get_state_row(self):
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT *
            FROM consciousness_loop_state
            WHERE agent_instance = ?
            LIMIT 1
            """,
            (self.agent_instance,),
        )
        return cursor.fetchone()

    def _get_phase_run_stats(self, cycle_id: str, phase_key: str) -> Dict:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_runs,
                SUM(CASE WHEN status != 'failed' THEN 1 ELSE 0 END) AS successful_runs,
                MAX(completed_at) AS last_completed_at
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ? AND cycle_id = ? AND phase = ?
            """,
            (self.agent_instance, cycle_id, phase_key),
        )
        row = cursor.fetchone()
        return {
            "total_runs": int((row["total_runs"] if row and row["total_runs"] is not None else 0) or 0),
            "successful_runs": int((row["successful_runs"] if row and row["successful_runs"] is not None else 0) or 0),
            "last_completed_at": row["last_completed_at"] if row else None,
        }

    def _count_consecutive_phase_failures(self, phase_key: str, limit: int = 10) -> int:
        return self._phase_failure_history(phase_key, limit)[0]

    def _phase_failure_history(self, phase_key: str, limit: int = 10) -> tuple[int, bool]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT status
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ? AND phase = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (self.agent_instance, phase_key, limit),
        )
        rows = cursor.fetchall()
        consecutive = 0
        for row in rows:
            if row["status"] != "failed":
                break
            consecutive += 1
        return consecutive, bool(rows)

    def _classify_phase_exception(self, exc: Exception) -> Dict[str, Any]:
        exc_type = exc.__class__.__name__
        message = str(exc)
        lowered = f"{exc_type} {message}".lower()

        if exc_type in FATAL_EXCEPTION_TYPES:
            return {
                "category": "fatal_code",
                "severity": "fatal",
                "recoverable": False,
                "admin_action": "code_fix_required",
                "reason": f"{exc_type} usually indicates code/import/schema mismatch.",
            }
        if any(hint in lowered for hint in CONFIGURATION_EXCEPTION_HINTS):
            return {
                "category": "configuration",
                "severity": "needs_admin",
                "recoverable": False,
                "admin_action": "check_environment_or_secret",
                "reason": "The failure looks like missing or invalid runtime configuration.",
            }
        if any(hint in lowered for hint in RECOVERABLE_EXCEPTION_HINTS):
            return {
                "category": "recoverable_external",
                "severity": "retryable",
                "recoverable": True,
                "admin_action": "watch_retry",
                "reason": "The failure looks transient or external.",
            }
        if exc_type in {"JSONDecodeError", "ValueError"}:
            return {
                "category": "data_or_parse",
                "severity": "retryable",
                "recoverable": True,
                "admin_action": "watch_retry",
                "reason": "The failure looks like malformed generated or persisted data.",
            }
        return {
            "category": "unknown",
            "severity": "retryable",
            "recoverable": True,
            "admin_action": "watch_retry",
            "reason": "No fatal signature was detected.",
        }

    def _get_phase_retry_policy(self, phase_key: str) -> Dict[str, Any]:
        self._ensure_phase_config()
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT retry_limit, cooldown_minutes
            FROM consciousness_phase_config
            WHERE phase = ?
            LIMIT 1
            """,
            (phase_key,),
        )
        row = cursor.fetchone()
        retry_limit = DEFAULT_PHASE_RETRY_LIMIT
        cooldown_minutes = DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES
        if row:
            try:
                retry_limit = int(row["retry_limit"] if row["retry_limit"] is not None else retry_limit)
            except Exception:
                retry_limit = DEFAULT_PHASE_RETRY_LIMIT
            try:
                cooldown_minutes = int(row["cooldown_minutes"] if row["cooldown_minutes"] is not None else cooldown_minutes)
            except Exception:
                cooldown_minutes = DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES
        return {
            "retry_limit": max(0, retry_limit),
            "cooldown_minutes": max(0, cooldown_minutes),
            "max_attempts": 1 + max(0, retry_limit),
        }

    def _get_phase_pulse_count(self, phase_key: str) -> int:
        self._ensure_phase_config()
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT pulse_count
            FROM consciousness_phase_config
            WHERE phase = ?
            LIMIT 1
            """,
            (phase_key,),
        )
        row = cursor.fetchone()
        try:
            pulse_count = int(row["pulse_count"] if row and row["pulse_count"] is not None else 1)
        except Exception:
            pulse_count = 1
        return max(1, min(MAX_PHASE_PULSE_COUNT, pulse_count))

    def _get_phase_window_minutes(self, phase_key: str) -> int:
        """Return the default duration in minutes configured for a phase."""
        phase = LEGACY_PHASE_BY_KEY.get(phase_key)
        if phase is None:
            return 360
        cursor = self.db.conn.cursor()
        cursor.execute(
            "SELECT default_duration_minutes FROM consciousness_phase_config WHERE phase = ?",
            (phase_key,),
        )
        row = cursor.fetchone()
        if row and row[0] is not None:
            return int(row[0])
        return (phase.end_hour - phase.start_hour) * 60

    def _count_phase_pulses_executed(self, *, cycle_id: str, phase_key: str) -> int:
        """Count how many pulses have already run (or are running) for a phase today."""
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT COUNT(*) AS n FROM consciousness_phase_pulses
            WHERE agent_instance = ?
              AND cycle_id = ?
              AND phase = ?
              AND status IN ('completed', 'running', 'failed', 'exhausted')
            """,
            (self.agent_instance, cycle_id, phase_key),
        )
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    def update_phase_pulse_count(self, phase_key: str, pulse_count: Any) -> Dict[str, Any]:
        self._ensure_phase_config()
        clean_phase = str(phase_key or "").strip()
        if clean_phase not in PHASE_BY_KEY:
            raise ValueError("invalid_phase")
        try:
            requested_count = int(pulse_count)
        except Exception as exc:
            raise ValueError("invalid_pulse_count") from exc
        safe_count = max(1, min(MAX_PHASE_PULSE_COUNT, requested_count))
        now_iso = self._now().isoformat()
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            UPDATE consciousness_phase_config
            SET pulse_count = ?, updated_at = ?
            WHERE phase = ?
            """,
            (safe_count, now_iso, clean_phase),
        )
        self.db.conn.commit()
        return {
            "phase": clean_phase,
            "pulse_count": safe_count,
            "requested_pulse_count": requested_count,
            "max_pulse_count": MAX_PHASE_PULSE_COUNT,
            "updated_at": now_iso,
        }

    def _pulse_schedule_times(
        self,
        phase_started_at: datetime,
        phase_deadline_at: datetime,
        pulse_count: int,
    ) -> List[datetime]:
        safe_count = max(1, min(MAX_PHASE_PULSE_COUNT, int(pulse_count or 1)))
        if safe_count == 1:
            return [phase_started_at]
        total_seconds = max(1.0, (phase_deadline_at - phase_started_at).total_seconds())
        step_seconds = total_seconds / safe_count
        return [
            phase_started_at + timedelta(seconds=round(step_seconds * index))
            for index in range(safe_count)
        ]

    def _ensure_phase_pulse_agenda(
        self,
        *,
        cycle_id: str,
        phase: LoopPhase,
        phase_started_at: datetime,
        phase_deadline_at: datetime,
    ) -> List[Dict[str, Any]]:
        pulse_count = self._get_phase_pulse_count(phase.key)
        scheduled_times = self._pulse_schedule_times(phase_started_at, phase_deadline_at, pulse_count)
        now_iso = self._now().isoformat()
        cursor = self.db.conn.cursor()
        for index, scheduled_at in enumerate(scheduled_times, start=1):
            cursor.execute(
                """
                INSERT OR IGNORE INTO consciousness_phase_pulses (
                    cycle_id, agent_instance, phase, pulse_index, pulse_count,
                    scheduled_at, status, attempts, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (
                    cycle_id,
                    self.agent_instance,
                    phase.key,
                    index,
                    pulse_count,
                    scheduled_at.isoformat(),
                    now_iso,
                    now_iso,
                ),
            )
        self.db.conn.commit()
        self.reconcile_phase_pulses(cycle_id=cycle_id, phase_key=phase.key)
        cursor.execute(
            """
            SELECT *
            FROM consciousness_phase_pulses
            WHERE agent_instance = ? AND cycle_id = ? AND phase = ?
            ORDER BY pulse_index ASC
            """,
            (self.agent_instance, cycle_id, phase.key),
        )
        rows = [dict(row) for row in cursor.fetchall()]

        if pulse_count == 1 and rows and rows[0].get("status") == "pending":
            latest = self._get_latest_phase_attempt(cycle_id, phase.key)
            if latest:
                terminal_status = "completed" if latest.get("status") != "failed" else "failed"
                cursor.execute(
                    """
                    UPDATE consciousness_phase_pulses
                    SET status = ?, attempts = MAX(attempts, 1), executed_at = ?,
                        phase_result_id = ?, updated_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (
                        terminal_status,
                        latest.get("completed_at"),
                        latest.get("id"),
                        now_iso,
                        rows[0]["id"],
                    ),
                )
                self.db.conn.commit()
                rows[0]["status"] = terminal_status
                rows[0]["attempts"] = max(int(rows[0].get("attempts") or 0), 1)
                rows[0]["executed_at"] = latest.get("completed_at")
                rows[0]["phase_result_id"] = latest.get("id")
                return rows

        self.db.conn.commit()
        return rows

    def _parse_loop_datetime(self, value: Any) -> Optional[datetime]:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=LOOP_TIMEZONE)
            return parsed.astimezone(LOOP_TIMEZONE)
        except Exception:
            return None

    def _get_due_phase_pulse(
        self,
        *,
        cycle_id: str,
        phase: LoopPhase,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        if phase.key in {"world", "hobby"}:
            from engines.will_phase_arbitration import WillPhaseArbitration

            WillPhaseArbitration(self.db).recover_reservations(
                agent_instance=self.agent_instance, cycle_id=cycle_id, phase=phase.key,
            )
        policy = self._get_phase_retry_policy(phase.key)
        current = (now or self._now()).astimezone(LOOP_TIMEZONE)
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT *
            FROM consciousness_phase_pulses
            WHERE agent_instance = ?
              AND cycle_id = ?
              AND phase = ?
              AND status IN ('pending', 'failed')
            ORDER BY scheduled_at ASC, pulse_index ASC
            """,
            (self.agent_instance, cycle_id, phase.key),
        )
        for row in cursor.fetchall():
            pulse = dict(row)
            scheduled_at = self._parse_loop_datetime(pulse.get("scheduled_at"))
            if scheduled_at and scheduled_at > current:
                continue
            attempts = int(pulse.get("attempts") or 0)
            if pulse.get("status") == "failed":
                if attempts >= policy["max_attempts"]:
                    cursor.execute(
                        """
                        UPDATE consciousness_phase_pulses
                        SET status = 'exhausted', updated_at = ?,
                            last_error = CASE WHEN last_error IS NULL OR last_error = ''
                                THEN 'exhausted: retry limit reached'
                                ELSE substr(last_error, 1, 400) || '; exhausted: retry limit reached' END
                        WHERE id = ?
                        """,
                        (current.isoformat(), pulse["id"]),
                    )
                    self.db.conn.commit()
                    self._invalidate_will_reservations([pulse["id"]], "phase_pulse_attempts_exhausted")
                    continue
                executed_at = self._parse_loop_datetime(pulse.get("executed_at"))
                if executed_at and policy["cooldown_minutes"] > 0:
                    cooldown_until = executed_at + timedelta(minutes=policy["cooldown_minutes"])
                    if cooldown_until > current:
                        continue
            return pulse
        return None

    def _mark_phase_pulse_running(self, pulse: Dict[str, Any]) -> Dict[str, Any]:
        now_iso = self._now().isoformat()
        attempts = int(pulse.get("attempts") or 0) + 1
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            UPDATE consciousness_phase_pulses
            SET status = 'running', attempts = ?, updated_at = ?
            WHERE id = ?
            """,
            (attempts, now_iso, pulse["id"]),
        )
        self.db.conn.commit()
        pulse["status"] = "running"
        pulse["attempts"] = attempts
        return pulse

    def _finish_phase_pulse(self, pulse: Optional[Dict[str, Any]], result: Dict, phase_result_id: int) -> None:
        if not pulse:
            return
        now_iso = self._now().isoformat()
        status = "completed" if result.get("status") != "failed" else "failed"
        last_error = "; ".join((result.get("errors") or [])[:2]) if status == "failed" else None
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            UPDATE consciousness_phase_pulses
            SET status = ?, executed_at = ?, phase_result_id = ?,
                last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, result.get("completed_at") or now_iso, phase_result_id, last_error, now_iso, pulse["id"]),
        )
        self.db.conn.commit()

    def _matching_phase_result_for_pulse(self, pulse: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT id, status, completed_at, metrics_json, errors_json
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ?
              AND cycle_id = ?
              AND phase = ?
            ORDER BY id DESC
            LIMIT 50
            """,
            (self.agent_instance, pulse.get("cycle_id"), pulse.get("phase")),
        )
        pulse_id = int(pulse.get("id") or 0)
        pulse_index = int(pulse.get("pulse_index") or 0)
        pulse_count = int(pulse.get("pulse_count") or 0)
        for row in cursor.fetchall():
            candidate = dict(row)
            metrics = self._decode_json_dict(candidate.get("metrics_json"))
            try:
                metrics_pulse_id = int(metrics.get("pulse_id") or 0)
            except Exception:
                metrics_pulse_id = 0
            if metrics_pulse_id and metrics_pulse_id == pulse_id:
                candidate["metrics"] = metrics
                candidate["errors"] = self._decode_json_list(candidate.get("errors_json"))
                return candidate
            try:
                metrics_pulse_index = int(metrics.get("pulse_index") or 0)
                metrics_pulse_count = int(metrics.get("pulse_count") or 0)
            except Exception:
                continue
            if (
                not metrics_pulse_id
                and metrics_pulse_index == pulse_index
                and metrics_pulse_count == pulse_count
            ):
                candidate["metrics"] = metrics
                candidate["errors"] = self._decode_json_list(candidate.get("errors_json"))
                return candidate
        return None

    def reconcile_phase_pulses(
        self,
        *,
        cycle_id: Optional[str] = None,
        phase_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        cursor = self.db.conn.cursor()
        clauses = ["agent_instance = ?", "status = 'running'", "phase_result_id IS NULL"]
        params: List[Any] = [self.agent_instance]
        if cycle_id:
            clauses.append("cycle_id = ?")
            params.append(cycle_id)
        if phase_key:
            clauses.append("phase = ?")
            params.append(phase_key)

        cursor.execute(
            f"""
            SELECT *
            FROM consciousness_phase_pulses
            WHERE {' AND '.join(clauses)}
            ORDER BY scheduled_at ASC, id ASC
            """,
            tuple(params),
        )
        repaired: List[Dict[str, Any]] = []
        for pulse in [dict(row) for row in cursor.fetchall()]:
            result = self._matching_phase_result_for_pulse(pulse)
            if not result or not result.get("completed_at"):
                continue
            status = "completed" if result.get("status") != "failed" else "failed"
            last_error = "; ".join((result.get("errors") or [])[:2]) if status == "failed" else None
            cursor.execute(
                """
                UPDATE consciousness_phase_pulses
                SET status = ?, executed_at = ?, phase_result_id = ?,
                    last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    result.get("completed_at"),
                    result.get("id"),
                    last_error,
                    self._now().isoformat(),
                    pulse["id"],
                ),
            )
            repaired.append(
                {
                    "pulse_id": pulse["id"],
                    "cycle_id": pulse.get("cycle_id"),
                    "phase": pulse.get("phase"),
                    "pulse_index": pulse.get("pulse_index"),
                    "status": status,
                    "phase_result_id": result.get("id"),
                }
            )
        self.db.conn.commit()
        return {
            "repaired_count": len(repaired),
            "repaired": repaired,
        }

    def _phase_deadline_for_cycle(self, cycle_id: str, phase: LoopPhase) -> Optional[datetime]:
        try:
            cycle_date = datetime.fromisoformat(str(cycle_id)).date()
        except (TypeError, ValueError):
            return None
        if phase.end_hour == 24:
            return datetime.combine(cycle_date + timedelta(days=1), time.min, tzinfo=LOOP_TIMEZONE)
        return datetime.combine(cycle_date, time(hour=phase.end_hour), tzinfo=LOOP_TIMEZONE)

    def _invalidate_will_reservations(self, pulse_ids: List[int], reason: str) -> int:
        """Close evidence reserved by a terminal pulse; it cannot authorize a later replay."""
        if not pulse_ids:
            return 0
        cursor = self.db.conn.cursor()
        exists = cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'will_phase_satisfactions'").fetchone()
        if not exists:
            return 0
        marks = ",".join("?" for _ in pulse_ids)
        cursor.execute(f"""UPDATE will_phase_satisfactions SET status = 'invalidated', result_code = ?,
            updated_at = ? WHERE status = 'reserved' AND reserved_by_phase_pulse_id IN ({marks})""",
            (reason, self._now().isoformat(), *pulse_ids))
        self.db.conn.commit()
        return int(cursor.rowcount or 0)

    def reconcile_closed_phase_pulses(self, *, now: Optional[datetime] = None) -> Dict[str, int]:
        """Terminalize old agenda entries without treating interruption as permission to replay."""
        repaired = self.reconcile_phase_pulses()["repaired_count"]
        current = (now or self._now()).astimezone(LOOP_TIMEZONE)
        cursor = self.db.conn.cursor()
        rows = cursor.execute("""SELECT * FROM consciousness_phase_pulses
            WHERE agent_instance = ? AND status IN ('pending', 'running', 'failed')
            ORDER BY cycle_id, phase, pulse_index""", (self.agent_instance,)).fetchall()
        closed = {"skipped": 0, "interrupted": 0, "exhausted": 0}
        invalidated_ids: List[int] = []
        for row in rows:
            pulse = dict(row)
            # Fases aposentadas (A0) ainda podem ter pulsos pendentes herdados:
            # a janela historica permite fecha-los em vez de deixa-los abertos.
            phase = LEGACY_PHASE_BY_KEY.get(pulse.get("phase"))
            deadline = self._phase_deadline_for_cycle(pulse.get("cycle_id"), phase) if phase else None
            if deadline is None or current < deadline:
                continue
            attempts = int(pulse.get("attempts") or 0)
            policy = self._get_phase_retry_policy(pulse["phase"])
            if pulse["status"] == "running":
                status, reason = "interrupted", "interrupted: phase window closed without persisted result"
            elif pulse["status"] == "failed" and attempts >= policy["max_attempts"]:
                status, reason = "exhausted", "exhausted: retry limit reached before phase window closed"
            elif pulse["status"] == "failed":
                status, reason = "skipped", "skipped: phase window closed before retry"
            else:
                status, reason = "skipped", "skipped: phase window closed before execution"
            cursor.execute("""UPDATE consciousness_phase_pulses SET status = ?, updated_at = ?,
                last_error = CASE WHEN last_error IS NULL OR last_error = '' THEN ?
                    ELSE substr(last_error, 1, 400) || '; ' || ? END WHERE id = ?
                AND status IN ('pending', 'running', 'failed') AND phase_result_id IS NULL""",
                (status, current.isoformat(), reason, reason, pulse["id"]))
            if cursor.rowcount:
                closed[status] += 1
                invalidated_ids.append(pulse["id"])
        self.db.conn.commit()
        invalidated = self._invalidate_will_reservations(invalidated_ids, "phase_window_closed_before_consumption")
        return {"repaired": repaired, **closed, "reservations_invalidated": invalidated}

    def _skip_stale_phase_pulses(
        self,
        *,
        cycle_id: str,
        phase_key: str,
    ) -> Dict[str, Any]:
        """Marca pulsos pending/failed como skipped quando a janela da fase fecha.

        Criterio #5 da Fase IV.0: o scheduler executa apenas pulsos vencidos dentro
        da janela temporal da fase. Quando a fase transiciona (ou o processo caiu e
        voltou depois da janela), pulsos `pending` da fase anterior ficariam stalled
        para sempre no banco. Este metodo saneia esses rows, marcando-os `skipped`
        para preservar a integridade da agenda e da evidencia observada pelo ISM.
        """
        now_iso = self._now().isoformat()
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            UPDATE consciousness_phase_pulses
            SET status = 'skipped',
                updated_at = ?,
                last_error = COALESCE(NULLIF(last_error, ''), ?)
            WHERE agent_instance = ?
              AND cycle_id = ?
              AND phase = ?
              AND status IN ('pending', 'failed')
            """,
            (
                now_iso,
                "skipped: phase window closed",
                self.agent_instance,
                cycle_id,
                phase_key,
            ),
        )
        self.db.conn.commit()
        skipped_count = int(cursor.rowcount or 0)
        if skipped_count:
            logger.info(
                "Skipped %d stale phase pulses for cycle=%s phase=%s (window closed)",
                skipped_count,
                cycle_id,
                phase_key,
            )
        return {
            "skipped_count": skipped_count,
            "cycle_id": cycle_id,
            "phase": phase_key,
        }

    def _get_latest_phase_attempt(self, cycle_id: str, phase_key: str) -> Optional[Dict[str, Any]]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT id, status, completed_at, metrics_json, raw_result_json, errors_json, warnings_json
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ? AND cycle_id = ? AND phase = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (self.agent_instance, cycle_id, phase_key),
        )
        row = cursor.fetchone()
        if not row:
            return None
        data = dict(row)
        data["metrics"] = self._decode_json_dict(data.get("metrics_json"))
        data["raw_result"] = self._decode_json_dict(data.get("raw_result_json"))
        data["errors"] = self._decode_json_list(data.get("errors_json"))
        data["warnings"] = self._decode_json_list(data.get("warnings_json"))
        return data

    def _ensure_phase_config(self):
        cursor = self.db.conn.cursor()
        for order_index, phase in enumerate(PHASES, start=1):
            default_duration_minutes = (phase.end_hour - phase.start_hour) * 60
            cursor.execute(
                """
                INSERT OR IGNORE INTO consciousness_phase_config (
                    phase, enabled, order_index, default_duration_minutes, retry_limit, cooldown_minutes, pulse_count
                ) VALUES (?, 1, ?, ?, 2, 10, 1)
                """,
                (phase.key, order_index, default_duration_minutes),
            )
            # A0: janelas/ordem das fases ativas mudaram; linhas antigas do banco
            # (INSERT OR IGNORE) precisam acompanhar. pulse_count/retry/cooldown
            # configurados pelo admin nao sao tocados. Linhas de fases aposentadas
            # ficam intactas (historico).
            cursor.execute(
                """
                UPDATE consciousness_phase_config
                SET order_index = ?, default_duration_minutes = ?
                WHERE phase = ? AND (order_index != ? OR default_duration_minutes != ?)
                """,
                (order_index, default_duration_minutes, phase.key, order_index, default_duration_minutes),
            )
        self.db.conn.commit()

    def _insert_event(
        self,
        cycle_id: str,
        phase: str,
        status: str,
        trigger_name: str,
        trigger_source: str,
        execution_mode: str,
        input_summary: str = "",
        output_summary: str = "",
        duration_seconds: Optional[float] = None,
        phase_result_id: Optional[int] = None,
        warnings: Optional[List[str]] = None,
        errors: Optional[List[str]] = None,
        metrics: Optional[Dict] = None,
        connection=None,
        commit: bool = True,
    ) -> int:
        connection = connection if connection is not None else self.db.conn
        cursor = connection.cursor()
        now_iso = self._now().isoformat()
        cursor.execute(
            """
            INSERT INTO consciousness_loop_events (
                cycle_id, agent_instance, phase, status, started_at, completed_at,
                duration_seconds, trigger_name, trigger_source, execution_mode,
                input_summary, output_summary, warnings_json, errors_json,
                metrics_json, phase_result_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cycle_id,
                self.agent_instance,
                phase,
                status,
                now_iso,
                now_iso,
                duration_seconds,
                trigger_name,
                trigger_source,
                execution_mode,
                input_summary,
                output_summary,
                self._serialize(warnings),
                self._serialize(errors),
                json.dumps(metrics or {}, ensure_ascii=False),
                phase_result_id,
            ),
        )
        if commit:
            connection.commit()
        return cursor.lastrowid

    def _save_phase_result(self, result: Dict, *, connection=None, commit: bool = True,
                           register_post_commit: bool = True) -> int:
        connection = connection if connection is not None else self.db.conn
        if (result.get("phase") != "dream" and "source_owner_relation" not in result
                and result.get("source_privacy_uncertain") is None):
            # Ownership is the target of the run and holds even when it failed
            # or its sources are partial; it never implies provenance.
            self._bind_phase_owner(result)
        # A2: completeness is decided here, from what the runner declared and
        # what can be proven; it is never the default (see engines/phase_provenance).
        finalize_phase_provenance(self.db, result, agent_instance=self.agent_instance)
        cursor = connection.cursor()
        phase_columns = {row[1] for row in cursor.execute(
            "PRAGMA table_info(consciousness_loop_phase_results)"
        )}
        extra_columns = [name for name in (
            "source_empty_reason", "source_owner_relation", "source_owner_participant",
            "source_refs_complete", "source_privacy_uncertain"
        ) if name in phase_columns]
        extra_values = [
            json.dumps(result.get(name), ensure_ascii=False)
            if name == "source_empty_reason" and result.get(name) is not None
            else result.get(name, 0 if name == "source_refs_complete" else None)
            for name in extra_columns
        ]
        suffix_columns = "".join(f", {name}" for name in extra_columns)
        suffix_placeholders = ", ?" * len(extra_columns)
        cursor.execute(
            f"""
            INSERT INTO consciousness_loop_phase_results (
                cycle_id, agent_instance, phase, trigger_name, trigger_source,
                started_at, completed_at, duration_ms, status,
                input_summary, output_summary, artifacts_created_json,
                warnings_json, errors_json, metrics_json, raw_result_json, source_refs{suffix_columns}
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?{suffix_placeholders})
            """,
            (
                result["cycle_id"],
                self.agent_instance,
                result["phase"],
                result["trigger_name"],
                result["trigger_source"],
                result["started_at"],
                result["completed_at"],
                result["duration_ms"],
                result["status"],
                result["input_summary"],
                result["output_summary"],
                json.dumps(result["artifacts_created"], ensure_ascii=False),
                self._serialize(result["warnings"]),
                self._serialize(result["errors"]),
                json.dumps(result["metrics"], ensure_ascii=False),
                self._serialize_raw_result(result["raw_result"]),
                json.dumps(result.get("source_refs"), ensure_ascii=False)
                if result.get("source_refs") is not None else None,
            ) + tuple(extra_values),
        )
        phase_result_id = cursor.lastrowid

        for artifact in result["artifacts_created"]:
            cursor.execute(
                """
                INSERT INTO consciousness_loop_artifacts (
                    cycle_id, agent_instance, phase, artifact_type, artifact_id, artifact_table, summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result["cycle_id"],
                    self.agent_instance,
                    result["phase"],
                    artifact.get("artifact_type"),
                    artifact.get("artifact_id"),
                    artifact.get("artifact_table"),
                    self._serialize_artifact_summary(artifact.get("summary")),
                ),
            )

        if register_post_commit:
            if result["status"] == "failed":
                from engines.loop_failure_post_commit_integration import register
            else:
                from engines.loop_post_commit_integration import register
            register(connection, phase_result_id=phase_result_id, agent_instance=self.agent_instance,
                     cycle_id=result["cycle_id"], phase=result["phase"])

        if commit:
            connection.commit()
        return phase_result_id

    def _update_phase_result_payloads(self, phase_result_id: int, result: Dict, *, connection=None, commit=True) -> None:
        connection = connection if connection is not None else self.db.conn
        cursor = connection.cursor()
        cursor.execute(
            """
            UPDATE consciousness_loop_phase_results
            SET warnings_json = ?,
                errors_json = ?,
                metrics_json = ?,
                raw_result_json = ?
            WHERE id = ?
            """,
            (
                self._serialize(result["warnings"]),
                self._serialize(result["errors"]),
                json.dumps(result["metrics"], ensure_ascii=False),
                self._serialize_raw_result(result["raw_result"]),
                phase_result_id,
            ),
        )
        if commit:
            connection.commit()

    def _phase_input_summary(self, cycle_id: str, phase_key: str) -> str:
        from core.db.relation_scope import legacy_quarantine_clause

        cursor = self.db.conn.cursor()
        quarantine_sql, quarantine_params = legacy_quarantine_clause(
            cursor,
            table="conversations",
            agent_instance=self.agent_instance,
        )
        cursor.execute(
            f"""
            SELECT COUNT(*)
            FROM conversations
            WHERE user_id = ?{quarantine_sql}
            """,
            (self.admin_user_id, *quarantine_params),
        )
        total_conversations = cursor.fetchone()[0]

        cursor.execute(
            """
            SELECT COUNT(*)
            FROM consciousness_loop_artifacts
            WHERE agent_instance = ? AND cycle_id = ?
            """,
            (self.agent_instance, cycle_id),
        )
        cycle_artifacts = cursor.fetchone()[0]

        return (
            f"fase={phase_key}; conversas_admin={total_conversations}; "
            f"artefatos_do_ciclo={cycle_artifacts}"
        )

    def _build_placeholder_result(
        self,
        cycle_id: str,
        phase: LoopPhase,
        trigger_source: str,
        execution_mode: str,
    ) -> Dict:
        started_at = self._now()
        completed_at = self._now()

        return {
            "cycle_id": cycle_id,
            "trigger_name": phase.trigger_name,
            "trigger_source": trigger_source,
            "phase": phase.key,
            "status": "success",
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "duration_ms": max(1, int((completed_at - started_at).total_seconds() * 1000)),
            "input_summary": self._phase_input_summary(cycle_id, phase.key),
            "output_summary": phase.placeholder_summary,
            "artifacts_created": [],
            # Sources are explicit evidence from the phase producer. Unknown
            # sources stay NULL and cannot be served as sourced reflections.
            "source_refs": None,
            "warnings": ["placeholder_execution"],
            "errors": [],
            "metrics": {
                "admin_only_scope": 1,
                "artifacts_created_count": 0,
                "phase_placeholder": 1,
            },
            "raw_result": {
                "execution_mode": execution_mode,
                "phase_label": phase.label,
                "note": phase.placeholder_summary,
            },
        }

    def _finalize_phase_result_timing(self, result: Dict):
        completed_at = self._now()
        result["completed_at"] = completed_at.isoformat()
        try:
            started_at = datetime.fromisoformat(result["started_at"])
            result["duration_ms"] = max(1, int((completed_at - started_at).total_seconds() * 1000))
        except Exception:
            result["duration_ms"] = max(1, int(result.get("duration_ms") or 1))

    @staticmethod
    def _serialize_artifact_summary(summary: Any) -> Optional[str]:
        if summary is None:
            return None
        if isinstance(summary, str):
            return summary
        if isinstance(summary, (dict, list)):
            return json.dumps(summary, ensure_ascii=False, sort_keys=True, default=str)
        return str(summary)

    def _record_virtual_artifact(self, result: Dict, artifact_type: str, artifact_id: Optional[str], artifact_table: str, summary: Any):
        result["artifacts_created"].append(
            {
                "artifact_type": artifact_type,
                "artifact_id": str(artifact_id) if artifact_id is not None else None,
                "artifact_table": artifact_table,
                "summary": self._serialize_artifact_summary(summary),
            }
        )
        result["metrics"]["artifacts_created_count"] = len(result["artifacts_created"])

    def _refresh_relational_state_snapshot(self, result: Dict) -> Optional[Dict[str, Any]]:
        try:
            from engines.relational_state import RelationalStateEngine

            snapshot = RelationalStateEngine(
                self.db,
                agent_instance=self.agent_instance,
            ).refresh(
                user_id=self.admin_user_id,
                snapshot_date=result.get("cycle_id"),
            )
        except Exception as exc:
            logger.warning(
                "LOOP RELATIONAL STATE refresh failed phase=%s cycle=%s: %s",
                result.get("phase"),
                result.get("cycle_id"),
                exc,
            )
            result["warnings"].append("relational_state_refresh_failed")
            result["metrics"]["relational_state_refreshed"] = 0
            result["raw_result"]["relational_state"] = {
                "available": False,
                "error": type(exc).__name__,
            }
            return None

        source_refs = snapshot.get("source_refs") or []
        if isinstance(source_refs, list) and source_refs:
            existing = result.get("source_refs") or []
            result["source_refs"] = list(dict.fromkeys(
                [*existing, *(str(ref) for ref in source_refs if isinstance(ref, str))]
            )) or None
        compact_snapshot = {
            "available": True,
            "id": snapshot.get("id"),
            "agent_stance": snapshot.get("agent_stance"),
            "silence_delta_hours": snapshot.get("silence_delta_hours"),
            "cadence_baseline_hours": snapshot.get("cadence_baseline_hours"),
            "source_ref_count": len(source_refs),
            "skipped_reason": snapshot.get("skipped_reason"),
        }
        result["raw_result"]["relational_state"] = compact_snapshot
        result["metrics"]["relational_state_refreshed"] = 1
        result["metrics"]["relational_state_persisted"] = 1 if snapshot.get("id") else 0
        result["metrics"]["relational_state_source_ref_count"] = len(source_refs)

        if snapshot.get("id"):
            self._record_virtual_artifact(
                result,
                artifact_type="relational_state",
                artifact_id=snapshot.get("id"),
                artifact_table="relational_state",
                summary=(
                    f"postura={snapshot.get('agent_stance') or 'curious'}; "
                    f"fontes={len(source_refs)}"
                ),
            )
        elif snapshot.get("skipped_reason"):
            result["warnings"].append(f"relational_state_{snapshot['skipped_reason']}")

        return snapshot

    def _generate_integrative_self_snapshot(self, result: Dict) -> Optional[Dict[str, Any]]:
        if result.get("phase") != "will":
            return None
        try:
            from engines.integrative_self import IntegrativeSelfModel

            snapshot = IntegrativeSelfModel(
                self.db,
                agent_instance=self.agent_instance,
            ).generate_snapshot(
                user_id=self.admin_user_id,
                cycle_id=result.get("cycle_id"),
                snapshot_date=result.get("cycle_id"),
                persist=True,
            )
            if not snapshot.get("persisted"):
                result["warnings"].append("integrative_self_not_persisted")
                result["metrics"]["integrative_self_persisted"] = 0
                result["raw_result"]["integrative_self"] = {
                    "persisted": False,
                    "reason": snapshot.get("reason"),
                    "status": snapshot.get("status"),
                    "source_ref_count": len(snapshot.get("source_refs") or []),
                }
                return snapshot

            result["metrics"]["integrative_self_persisted"] = 1
            result["metrics"]["integrative_self_snapshot_id"] = snapshot.get("id") or 0
            result["metrics"]["integrative_self_component_count"] = (
                snapshot.get("metadata", {}).get("component_count") or 0
            )
            result["raw_result"]["integrative_self"] = {
                "id": snapshot.get("id"),
                "persisted": True,
                "influence_mode": snapshot.get("influence_mode"),
                "status": snapshot.get("status"),
                "snapshot_date": snapshot.get("snapshot_date"),
                "source_refs": snapshot.get("source_refs") or [],
                "limits": snapshot.get("limits") or {},
            }
            self._record_virtual_artifact(
                result,
                artifact_type="integrative_self_snapshot",
                artifact_id=snapshot.get("id"),
                artifact_table="integrative_self_snapshots",
                summary=snapshot.get("summary") or "snapshot integrativo passivo",
            )
            logger.info(
                "LOOP ISM snapshot generated cycle_id=%s snapshot_id=%s components=%s",
                result.get("cycle_id"),
                snapshot.get("id"),
                snapshot.get("metadata", {}).get("component_count"),
            )
            return snapshot
        except Exception as exc:
            logger.warning("LOOP ISM snapshot failed cycle_id=%s error=%s", result.get("cycle_id"), exc)
            result["warnings"].append("integrative_self_failed")
            result["metrics"]["integrative_self_error"] = 1
            return None

    def _run_double_loop_metacognition(self, result: Dict) -> Optional[Dict[str, Any]]:
        if result.get("phase") != "will":
            return None
        try:
            from engines.meta_cognition import DoubleLoopMetaCognitionEngine

            engine = DoubleLoopMetaCognitionEngine(self.db, agent_instance=self.agent_instance)
            eval_res = engine.run_double_loop_evaluation(
                user_id=self.admin_user_id,
                cycle_id=result.get("cycle_id", ""),
                force=False,
            )
            if eval_res.get("status") == "success":
                result["metrics"]["double_loop_eval_id"] = eval_res.get("eval_id")
                result["metrics"]["resonance_score"] = eval_res.get("resonance_score")
                result["metrics"]["coherence_score"] = eval_res.get("coherence_score")
                logger.info(
                    "LOOP Double-loop meta-cognition completed cycle_id=%s eval_id=%s",
                    result.get("cycle_id"),
                    eval_res.get("eval_id"),
                )
            return eval_res
        except Exception as exc:
            logger.warning("LOOP Double-loop meta-cognition failed cycle_id=%s error=%s", result.get("cycle_id"), exc)
            return None

    def _run_epistemic_agency_essay(self, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Executa a redacao autonoma de ensaio filosofico quando oportuno (Fase VII)."""
        cycle_id = result.get("cycle_id") or datetime.now(timezone.utc).date().isoformat()
        try:
            from engines.essay_engine import PhilosophicalEssayEngine

            engine = PhilosophicalEssayEngine(
                self.db,
                agent_instance=getattr(self, "agent_instance", "jung_v1"),
            )
            essay_res = engine.generate_cycle_essay(cycle_id=cycle_id)
            if essay_res.get("status") == "success" and essay_res.get("essay_id"):
                logger.info(
                    "LOOP Phase VII Ensaio filosofico gerado: #%s - '%s'",
                    essay_res.get("essay_id"),
                    essay_res.get("title"),
                )
                self.record_artifact(
                    result,
                    artifact_id=essay_res.get("essay_id"),
                    artifact_table="agent_philosophical_essays",
                    summary=essay_res.get("title") or "ensaio filosofico autoral",
                )
            else:
                logger.warning(
                    "LOOP Phase VII Ensaio filosofico nao concluido cycle_id=%s status=%s",
                    cycle_id,
                    essay_res.get("status") if isinstance(essay_res, dict) else "invalid",
                )
            return essay_res
        except Exception as exc:
            logger.warning(
                "LOOP Phase VII Ensaio filosofico falhou cycle_id=%s error_type=%s",
                cycle_id,
                type(exc).__name__,
            )
            return None

    def _promote_from_placeholder(self, result: Dict):
        result["warnings"] = [warning for warning in result["warnings"] if warning != "placeholder_execution"]
        result["metrics"]["phase_placeholder"] = 0

    def _next_phase_key(self, phase: LoopPhase) -> str:
        if phase not in PHASES:
            # Fase aposentada (A0, so via allow_retired_phase): a proxima e a fase
            # ativa cuja janela contem o fim da janela historica.
            end_hour = phase.end_hour % 24
            for candidate in PHASES:
                if candidate.start_hour <= end_hour < candidate.end_hour:
                    return candidate.key
            return PHASES[0].key
        index = PHASES.index(phase)
        return PHASES[(index + 1) % len(PHASES)].key

    def _working_memory_engine(self):
        from engines.working_memory import WorkingMemoryEngine

        return WorkingMemoryEngine(self.db, agent_instance=self.agent_instance)

    def _read_working_memory_inbox(self, phase: LoopPhase, result: Dict) -> Optional[Dict[str, Any]]:
        if not hasattr(self.db, "get_latest_working_memory_broadcast"):
            logger.debug("WORKING MEMORY inbox skipped: db manager has no broadcast API")
            return None
        try:
            inbox = self._working_memory_engine().latest_broadcast_for_phase(
                phase=phase.key,
                cycle_id=result.get("cycle_id"),
            )
            if not inbox:
                result["metrics"]["working_memory_inbox_present"] = 0
                return None

            result["metrics"]["working_memory_inbox_present"] = 1
            result["metrics"]["working_memory_inbox_id"] = inbox["id"]
            result["metrics"]["working_memory_inbox_focus_count"] = inbox["focus_count"]
            result["metrics"]["working_memory_inbox_fringe_count"] = inbox["fringe_count"]
            result["raw_result"]["working_memory_inbox"] = inbox
            logger.info(
                "WORKING MEMORY inbox phase=%s from_phase=%s broadcast_id=%s focus_count=%s fringe_count=%s",
                phase.key,
                inbox.get("from_phase"),
                inbox.get("id"),
                inbox.get("focus_count"),
                inbox.get("fringe_count"),
            )
            return inbox
        except Exception as exc:
            logger.warning("WORKING MEMORY inbox failed phase=%s error=%s", phase.key, exc)
            result["metrics"]["working_memory_inbox_error"] = 1
            return None

    def _working_memory_prompt_context(self, result: Dict) -> Optional[Dict[str, Any]]:
        inbox = (result.get("raw_result") or {}).get("working_memory_inbox") or {}
        if not inbox or not inbox.get("focus_summary"):
            return None
        return {
            "broadcast_id": inbox.get("id"),
            "from_phase": inbox.get("from_phase"),
            "to_phase": inbox.get("to_phase"),
            "cycle_id": inbox.get("cycle_id"),
            "focus_count": inbox.get("focus_count"),
            "fringe_count": inbox.get("fringe_count"),
            "focus_summary": inbox.get("focus_summary"),
            "focus_items": inbox.get("focus_items", [])[:5],
            "fringe_items": inbox.get("fringe_items", [])[:5],
        }

    def _inject_working_memory_context(self, result: Dict, payload: Dict[str, Any]) -> Dict[str, Any]:
        context = self._working_memory_prompt_context(result)
        if not context:
            return payload
        enriched = dict(payload or {})
        enriched["working_memory_focus_context"] = context
        result["metrics"]["working_memory_prompt_context_injected"] = 1
        return enriched

    def _broadcast_working_memory_to_next_phase(self, phase: LoopPhase, result: Dict) -> Optional[int]:
        if not hasattr(self.db, "create_working_memory_broadcast"):
            logger.debug("WORKING MEMORY broadcast skipped: db manager has no broadcast API")
            return None
        try:
            next_phase = self._next_phase_key(phase)
            payload = self._working_memory_engine().broadcast_payload(
                cycle_id=result["cycle_id"],
                from_phase=phase.key,
                to_phase=next_phase,
            )
            result["metrics"]["working_memory_broadcast_id"] = payload["id"]
            result["metrics"]["working_memory_broadcast_focus_count"] = payload["focus_count"]
            result["metrics"]["working_memory_broadcast_fringe_count"] = payload["fringe_count"]
            result["raw_result"]["working_memory_broadcast"] = payload
            logger.info(
                "WORKING MEMORY broadcast from_phase=%s to_phase=%s broadcast_id=%s focus_count=%s fringe_count=%s",
                phase.key,
                next_phase,
                payload["id"],
                payload["focus_count"],
                payload["fringe_count"],
            )
            return int(payload["id"])
        except Exception as exc:
            logger.warning("WORKING MEMORY broadcast failed phase=%s error=%s", phase.key, exc)
            result["metrics"]["working_memory_broadcast_error"] = 1
            return None

    def _observe_phase_for_working_memory(self, phase_result_id: int, phase: LoopPhase, result: Dict) -> Optional[int]:
        if not hasattr(self.db, "create_working_memory_item"):
            logger.debug("WORKING MEMORY observation skipped: db manager has no working memory API")
            return None
        try:
            candidate_id = self._working_memory_engine().observe_phase_result(
                phase_result_id=phase_result_id,
                cycle_id=result.get("cycle_id"),
                phase=phase.key,
                status=result.get("status"),
                output_summary=result.get("output_summary"),
                trigger_source=result.get("trigger_source"),
                warnings=result.get("warnings"),
                errors=result.get("errors"),
                metrics=result.get("metrics"),
            )
            if candidate_id:
                observed_item = None
                if hasattr(self.db, "get_working_memory_item"):
                    observed_item = self.db.get_working_memory_item(candidate_id)
                item_type = (observed_item or {}).get("item_type") or "candidate"
                result["metrics"]["working_memory_item_id"] = candidate_id
                result["metrics"]["working_memory_item_type"] = item_type
                if item_type == "candidate":
                    result["metrics"]["working_memory_candidate_id"] = candidate_id
                result["raw_result"]["working_memory_observation"] = {
                    "item_id": candidate_id,
                    "item_type": item_type,
                    "source_ref": f"loop#{phase_result_id}",
                }
                logger.info(
                    "WORKING MEMORY observed phase_result_id=%s phase=%s item_id=%s item_type=%s",
                    phase_result_id,
                    phase.key,
                    candidate_id,
                    item_type,
                )
            return candidate_id
        except Exception as exc:
            logger.warning(
                "WORKING MEMORY observation failed phase_result_id=%s phase=%s error=%s",
                phase_result_id,
                phase.key,
                exc,
            )
            return None

    def _feed_loop_failure_to_rumination(
        self,
        phase_result_id: int,
        phase: LoopPhase,
        result: Dict,
        consecutive_failures: int,
        connection=None,
        commit: bool = True,
    ) -> Optional[int]:
        if consecutive_failures < CONSECUTIVE_FAILURE_ALERT_THRESHOLD:
            return None
        try:
            connection = connection if connection is not None else self.db.conn
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table' AND name = 'rumination_fragments'
                """
            )
            if not cursor.fetchone():
                return None

            source_id = str(phase_result_id)
            relation_id, fragment_columns, ownership_sql, ownership_params = (
                self._rumination_ownership_scope(cursor, "rumination_fragments")
            )
            cursor.execute(
                f"""
                SELECT id
                FROM rumination_fragments
                WHERE user_id = ? AND source_kind = ? AND source_table = ? AND source_id = ?
                    {ownership_sql}
                LIMIT 1
                """,
                (
                    self.admin_user_id,
                    "loop_failure",
                    "consciousness_loop_phase_results",
                    source_id,
                    *ownership_params,
                ),
            )
            if cursor.fetchone():
                return None

            failure_policy = (result.get("raw_result") or {}).get("failure_policy") or {}
            error_text = "; ".join(result.get("errors") or []) or "falha sem erro textual"
            content = (
                f"A fase {phase.label} falhou {consecutive_failures} vezes consecutivas. "
                f"Categoria: {failure_policy.get('category', 'unknown')}. "
                f"Isto tensiona a continuidade do loop com a necessidade de reparo técnico."
            )
            context = (
                f"Loop failure in cycle {result.get('cycle_id')} / phase {phase.key}. "
                f"Latest error: {error_text[:500]}"
            )
            names = [
                "user_id", "fragment_type", "content", "context",
                "source_conversation_id", "source_quote", "source_kind",
                "source_table", "source_id", "source_metadata_json",
                "emotional_weight", "tension_level",
            ]
            values = [
                self.admin_user_id,
                "contradicao",
                content,
                context,
                None,
                error_text[:500],
                "loop_failure",
                "consciousness_loop_phase_results",
                source_id,
                json.dumps(
                    {
                        "phase": phase.key,
                        "phase_label": phase.label,
                        "consecutive_failures": consecutive_failures,
                        "failure_policy": failure_policy,
                    },
                    ensure_ascii=False,
                ),
                0.72,
                0.82,
            ]
            if "agent_instance" in fragment_columns:
                names.insert(1, "agent_instance")
                values.insert(1, self.agent_instance)
            if "relation_id" in fragment_columns:
                relation_index = 2 if "agent_instance" in fragment_columns else 1
                names.insert(relation_index, "relation_id")
                values.insert(relation_index, relation_id)
            cursor.execute(
                f"INSERT INTO rumination_fragments ({', '.join(names)}) "
                f"VALUES ({', '.join('?' for _ in names)})",
                tuple(values),
            )
            if commit:
                connection.commit()
            fragment_id = cursor.lastrowid
            logger.info(
                "LOOP FAILURE fed to rumination phase=%s result_id=%s fragment_id=%s",
                phase.key,
                phase_result_id,
                fragment_id,
            )
            return fragment_id
        except Exception as exc:
            if connection is not None and not commit:
                raise
            logger.warning("LOOP FAILURE could not feed rumination: %s", exc)
            return None

    def _count_rows(self, table: str, where_clause: str = "", params: tuple = ()) -> int:
        cursor = self.db.conn.cursor()
        query = f"SELECT COUNT(*) FROM {table}"
        if where_clause:
            query += f" WHERE {where_clause}"
        cursor.execute(query, params)
        return int(cursor.fetchone()[0])

    def _count_dream_rumination_fragments(self) -> int:
        try:
            from engines.will_scope import instance_where_clause

            cursor = self.db.conn.cursor()
            instance_clause, instance_params = instance_where_clause(
                cursor, "rumination_fragments", self.agent_instance
            )
            return self._count_rows(
                "rumination_fragments",
                f"user_id = ? AND source_kind = ?{instance_clause}",
                (self.admin_user_id, "dream", *instance_params),
            )
        except Exception as exc:
            logger.debug("LOOP DREAM sem contagem de fragmentos oniricos: %s", exc)
            return 0

    def _ingest_loop_materials_to_rumination(self, ruminator, phase_mode: str, cycle_id: str) -> Dict:
        synthetic_id = -int(self._now().timestamp())
        injected_fragments: List[int] = []
        injected_materials: List[str] = []
        used_source_refs: List[str] = []
        untracked_inputs: List[str] = []

        def _ingest_material(summary: str, tension: float, affective: float, depth: float,
                             source_ref: Optional[str] = None, label: str = "loop_material"):
            nonlocal synthetic_id
            synthetic_id -= 1
            if not summary.strip():
                return
            fragment_ids = ruminator.ingest(
                {
                    "user_id": self.admin_user_id,
                    "user_input": summary,
                    "ai_response": "",
                    "conversation_id": synthetic_id,
                    # R1a-1: material de loop tem origem propria. Antes caia no
                    # fallback 'conversation' e ficava indistinguivel de fala do
                    # interlocutor (F-5). Origem nao e propriedade: isto nao o
                    # torna global — a via de material autorizado e outro corte.
                    "source_kind": "loop_material",
                    "tension_level": tension,
                    "affective_charge": affective,
                    "existential_depth": depth,
                }
            )
            if fragment_ids:
                injected_materials.append(summary[:160])
                injected_fragments.extend(fragment_ids)
                # Loop material has no verifiable lineage: it keeps the phase incomplete.
                untracked_inputs.append(label)
                if source_ref:
                    used_source_refs.append(source_ref)
            elif phase_mode == "extro" and getattr(ruminator, "_last_ingest_reached_model", False):
                # A2.5: in extro the model read this material even though no
                # fragment was kept: it still counts as an untracked input.
                untracked_inputs.append(label)

        cursor = self.db.conn.cursor()
        from core.db.relation_scope import legacy_quarantine_clause

        dream_clause, dream_clause_params = legacy_quarantine_clause(
            cursor,
            table="agent_dreams",
            relation_column="origin_relation_id",
            agent_instance=getattr(self, "agent_instance", None),
        )

        if phase_mode == "intro":
            cursor.execute(
                f"""
                SELECT id, symbolic_theme, extracted_insight
                FROM agent_dreams
                WHERE user_id = ?{dream_clause}
                ORDER BY id DESC
                LIMIT 1
                """,
                (self.admin_user_id, *dream_clause_params),
            )
            dream_row = cursor.fetchone()
            if dream_row:
                _ingest_material(
                    (
                        f"[MATERIAL ONIRICO DO CICLO {cycle_id}] "
                        f"Tema: {dream_row['symbolic_theme'] or 'tema nao nomeado'}. "
                        f"Residuo: {dream_row['extracted_insight'] or 'sem residuo verbalizado.'}"
                    ),
                    0.92,
                    0.88,
                    0.91,
                    source_ref=f"dream#{dream_row['id']}",
                    label="dream_material",
                )

            try:
                from agent_identity_context_builder import AgentIdentityContextBuilder

                builder = AgentIdentityContextBuilder(self.db, agent_instance=self.agent_instance)
                current_state = builder.build_current_mind_state(
                    user_id=self.admin_user_id,
                    style="concise",
                )
                phase_name = (current_state.get("current_phase") or {}).get("name")
                active_self = current_state.get("active_possible_self")
                meta_signal = current_state.get("meta_signal") or {}
                contradiction = current_state.get("dominant_contradiction") or {}
                dominant_will = current_state.get("dominant_will")
                constrained_will = current_state.get("constrained_will")
                will_conflict = current_state.get("will_conflict")
                pressure_summary = current_state.get("pressure_summary")
                identity_summary = (
                    f"[ESTADO IDENTITARIO DO CICLO {cycle_id}] "
                    f"Fase: {phase_name or 'indefinida'}. "
                    f"Self ativo: {active_self or 'sem self destacado'}. "
                    f"Meta-sinal: {meta_signal.get('topic') or 'sem topico'} - {meta_signal.get('assessment') or 'sem avaliacao'}. "
                    f"Tensao dominante: {contradiction.get('pole_a') or 'polo A'} vs {contradiction.get('pole_b') or 'polo B'}. "
                    f"Vontade dominante: {dominant_will or 'nao nomeada'}. "
                    f"Vontade constrita: {constrained_will or 'nao nomeada'}. "
                    f"Conflito das vontades: {will_conflict or 'sem conflito nomeado'}. "
                    f"Pressao psiquica: {pressure_summary or 'sem pressao destacada'}."
                )
                _ingest_material(identity_summary, 0.78, 0.64, 0.82,
                                 label="identity_state_material")
            except Exception as exc:
                logger.debug("LOOP RUMINATION intro sem estado identitario adicional: %s", exc)

            # A0 (30/12/2026): world_state/saber nao alimenta mais a ruminacao do ciclo;
            # World fica reservado para expressoes do Will (Saber).
        else:
            # A0 (30/12/2026): world_state/hobby_seeds nao alimentam mais a ruminacao
            # extrovertida; World e Art/Hobby ficam reservados para expressoes do Will.

            try:
                from will_engine import load_latest_will_state

                will_row = load_latest_will_state(
                    self.db,
                    self.admin_user_id,
                    cycle_id=cycle_id,
                    agent_instance=self.agent_instance,
                )
            except Exception:
                will_row = None
            if will_row:
                _ingest_material(
                    (
                        f"[MATERIAL VOLITIVO DO CICLO {cycle_id}] "
                        f"Dominante: {will_row.get('dominant_will') or 'nao nomeada'}. "
                        f"Constrita: {will_row.get('constrained_will') or 'nao nomeada'}. "
                        f"Conflito: {(will_row.get('will_conflict') or '')[:220]}. "
                        f"Leitura: {(will_row.get('daily_text') or '')[:260]}. "
                        f"Pressao atual: {(will_row.get('pressure_summary') or '')[:220]}. "
                        f"Ultima catarse: {will_row.get('last_release_will') or 'nenhuma'} ({will_row.get('last_action_status') or 'sem status'})."
                    ),
                    0.72,
                    0.48,
                    0.79,
                    label="will_material",
                )

        return {
            "material_count": len(injected_materials),
            "fragment_count": len(injected_fragments),
            "material_samples": injected_materials[:3],
            "source_refs": used_source_refs,
            "untracked_inputs": sorted(set(untracked_inputs)),
        }

    def _build_notification_text(self, result: Dict) -> str:
        phase = LEGACY_PHASE_BY_KEY.get(result["phase"])
        phase_label = phase.label if phase else result["phase"]
        lines = [
            "Loop de Consciencia",
            f"Fase: {phase_label}",
            f"Ciclo: {result['cycle_id']}",
            f"Status: {result['status']}",
            f"Origem: {result['trigger_source']}",
            "",
            result.get("output_summary", "").strip() or "Sem resumo disponivel.",
        ]

        warnings = result.get("warnings") or []
        errors = result.get("errors") or []
        artifacts = result.get("artifacts_created") or []

        if artifacts:
            lines.extend(
                [
                    "",
                    "Artefatos:",
                ]
            )
            for artifact in artifacts[:3]:
                lines.append(f"- {artifact.get('artifact_type')}: {artifact.get('summary')}")

        if warnings:
            lines.extend(["", f"Warnings: {len(warnings)}"])
        if errors:
            lines.extend(["", f"Errors: {len(errors)}"])

        text = "\n".join(lines).strip()
        return text[:3900]

    def _get_admin_chat_id(self) -> Optional[str]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT platform_id
            FROM users
            WHERE user_id = ?
            LIMIT 1
            """,
            (self.admin_user_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None

        try:
            return str(row["platform_id"]).strip()
        except (TypeError, KeyError):
            return str(row[0]).strip() if row and row[0] else None

    def _telegram_phase_notifications_enabled(self) -> bool:
        from core.db.agent_instances import telegram_phase_notifications_enabled

        return telegram_phase_notifications_enabled(self.db, self.agent_instance)

    def _notify_admin(self, result: Dict):
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("consciousness_loop_phase_or_failure", logger):
            return

        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = self._get_admin_chat_id()

        if not token or not chat_id:
            logger.warning("LOOP NOTIFY skipped: token ou chat_id do admin indisponivel")
            return

        try:
            import httpx

            text = self._build_notification_text(result)
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            response = httpx.post(
                url,
                data={
                    "chat_id": chat_id,
                    "text": text,
                },
                timeout=20.0,
            )
            if response.status_code == 200:
                logger.info("LOOP NOTIFY enviado ao admin para fase=%s", result["phase"])
            else:
                logger.warning("LOOP NOTIFY falhou (%s): %s", response.status_code, response.text[:300])
        except Exception as exc:
            logger.warning("LOOP NOTIFY erro ao enviar mensagem ao admin: %s", exc)

    def _send_admin_message(self, token: str, chat_id: str, text: str):
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("consciousness_loop_admin_message", logger):
            return None

        import httpx

        url = f"https://api.telegram.org/bot{token}/sendMessage"
        response = httpx.post(
            url,
            data={
                "chat_id": chat_id,
                "text": text,
            },
            timeout=20.0,
        )
        return response

    def _chunk_admin_text(self, text: str, limit: int = 3900) -> List[str]:
        raw = (text or "").strip()
        if not raw:
            return []
        if len(raw) <= limit:
            return [raw]

        chunks: List[str] = []
        remaining = raw
        while len(remaining) > limit:
            split_at = remaining.rfind("\n", 0, limit)
            if split_at < int(limit * 0.5):
                split_at = remaining.rfind(" ", 0, limit)
            if split_at < int(limit * 0.5):
                split_at = limit
            chunks.append(remaining[:split_at].rstrip())
            remaining = remaining[split_at:].lstrip()
        if remaining:
            chunks.append(remaining)
        return chunks

    def _send_admin_photo(self, httpx_module, token: str, chat_id: str, image_url: str, caption: str):
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("consciousness_loop_admin_photo", logger):
            return None

        url = f"https://api.telegram.org/bot{token}/sendPhoto"
        if image_url.startswith("data:image/"):
            header, encoded = image_url.split(",", 1)
            content_type = header.split(";", 1)[0].replace("data:", "") or "image/png"
            image_bytes = base64.b64decode(encoded)
            return httpx_module.post(
                url,
                data={
                    "chat_id": chat_id,
                    "caption": caption,
                },
                files={
                    "photo": ("dream-image", image_bytes, content_type),
                },
                timeout=60.0,
            )

        return httpx_module.post(
            url,
            data={
                "chat_id": chat_id,
                "photo": image_url,
                "caption": caption,
            },
            timeout=30.0,
        )

    def _notify_admin_dream(self, dream_row: Dict) -> bool:
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("consciousness_loop_dream", logger):
            return False

        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = self._get_admin_chat_id()

        if not token or not chat_id:
            logger.warning("LOOP DREAM NOTIFY skipped: token ou chat_id do admin indisponivel")
            return False

        dream_id = dream_row.get("id")
        theme = (dream_row.get("symbolic_theme") or "Tema onirico nao nomeado").strip()
        residue = (dream_row.get("extracted_insight") or "").strip()
        narrative = (dream_row.get("dream_content") or "").strip()
        image_url = (dream_row.get("image_url") or "").strip()

        header = [
            "Dream",
            f"Ciclo: {dream_row.get('cycle_id') or 'sem ciclo'}",
            f"Tema: {theme}",
        ]
        if residue:
            header.extend(["", f"Residuo: {residue}"])
        if dream_row.get("regulatory_function"):
            header.append(f"Funcao reguladora: {dream_row.get('regulatory_function')}")
        if dream_row.get("dream_mood"):
            header.append(f"Afeto: {dream_row.get('dream_mood')}")

        summary_text = "\n".join(header).strip()
        full_text = summary_text
        if narrative:
            full_text = f"{summary_text}\n\nNarrativa:\n{narrative}".strip()

        try:
            import httpx

            if image_url:
                caption = summary_text[:1024]
                response = self._send_admin_photo(httpx, token, chat_id, image_url, caption)
                if response.status_code == 200:
                    logger.info("LOOP DREAM NOTIFY imagem enviada ao admin para sonho=%s", dream_id)
                    remaining_parts = self._chunk_admin_text(narrative)
                    for part in remaining_parts:
                        message_response = self._send_admin_message(token, chat_id, part)
                        if message_response.status_code != 200:
                            logger.warning(
                                "LOOP DREAM NOTIFY complemento textual falhou (%s): %s",
                                message_response.status_code,
                                message_response.text[:300],
                            )
                            return False
                    return True

                logger.warning("LOOP DREAM NOTIFY sendPhoto falhou (%s): %s", response.status_code, response.text[:300])

            for part in self._chunk_admin_text(full_text):
                response = self._send_admin_message(token, chat_id, part)
                if response.status_code != 200:
                    logger.warning("LOOP DREAM NOTIFY sendMessage falhou (%s): %s", response.status_code, response.text[:300])
                    return False

            logger.info("LOOP DREAM NOTIFY texto enviado ao admin para sonho=%s", dream_id)
            return True
        except Exception as exc:
            logger.warning("LOOP DREAM NOTIFY erro ao enviar sonho ao admin: %s", exc)
            return False

    def _deliver_pending_dreams(self, result: Dict, limit: int = 3) -> List[int]:
        cursor = self.db.conn.cursor()
        from engines.will_scope import dream_scope_clause

        # Entrega ao proprio admin: visibilidade pessoal da Relation dele
        # (mesmo escopo da escrita em resolve_cognitive_origin) — nao e um
        # fluxo cross-Relation, e o canal privado do dono do sonho.
        dream_clause, dream_clause_params = dream_scope_clause(
            self.db,
            user_id=self.admin_user_id,
            agent_instance=getattr(self, "agent_instance", None),
            allow_relation_resolution=True,
        )
        dream_clause = f" AND ({dream_clause})"
        cursor.execute(
            f"""
            SELECT id, dream_content, symbolic_theme, extracted_insight,
                   regulatory_function, compensated_attitude, dream_mood,
                   image_url, image_provider, image_model, image_status,
                   status, created_at
        FROM agent_dreams
        WHERE user_id = ?{dream_clause}
              AND extracted_insight IS NOT NULL
              AND COALESCE(status, 'pending') != 'delivered'
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (self.admin_user_id, *dream_clause_params, limit),
        )
        rows = cursor.fetchall()

        delivered_ids: List[int] = []
        for row in rows:
            dream_payload = dict(row)
            dream_payload["cycle_id"] = result.get("cycle_id")
            if self._notify_admin_dream(dream_payload):
                if self.db.mark_dream_delivered(int(dream_payload["id"])):
                    delivered_ids.append(int(dream_payload["id"]))
            else:
                break

        return delivered_ids

    def _notify_admin_hobby_art(self, result: Dict):
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("consciousness_loop_hobby_art", logger):
            return

        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = self._get_admin_chat_id()

        if not token or not chat_id:
            logger.warning("LOOP HOBBY NOTIFY skipped: token ou chat_id do admin indisponivel")
            return

        hobby_art = (result.get("raw_result") or {}).get("hobby_art") or {}
        image_url = (hobby_art.get("image_url") or "").strip()
        if not image_url:
            return

        title = (hobby_art.get("title") or "Peca do ciclo").strip()
        summary = (hobby_art.get("summary") or "Sintese imagetica do ciclo recente.").strip()
        evaluation_summary = (hobby_art.get("evaluation_summary") or "").strip()
        caption_lines = [
            "Hobby / Art",
            f"Ciclo: {result.get('cycle_id')}",
            f"Titulo: {title}",
            "",
            summary,
        ]
        if evaluation_summary:
            caption_lines.extend(["", f"Leitura: {evaluation_summary}"])
        caption = "\n".join(caption_lines).strip()[:1024]

        if image_url.startswith("data:image/"):
            fallback_text = f"{caption}\n\nImagem gerada como data URL; falha no upload binario.".strip()
        else:
            fallback_text = f"{caption}\n\nImagem: {image_url}".strip()

        try:
            import httpx

            url = f"https://api.telegram.org/bot{token}/sendPhoto"
            response = self._send_admin_photo(httpx, token, chat_id, image_url, caption)
            if response.status_code == 200:
                logger.info("LOOP HOBBY NOTIFY enviado ao admin para ciclo=%s", result.get("cycle_id"))
                return

            logger.warning("LOOP HOBBY NOTIFY falhou (%s): %s", response.status_code, response.text[:300])

            if image_url.startswith("data:image/"):
                message_response = self._send_admin_message(token, chat_id, fallback_text)
                if message_response.status_code == 200:
                    logger.info("LOOP HOBBY NOTIFY fallback em texto enviado apos falha no data URL")
                return

            # Se o Telegram nao consegue buscar a URL remota, baixa a imagem localmente e faz upload binario.
            image_response = httpx.get(image_url, timeout=45.0, follow_redirects=True)
            image_response.raise_for_status()
            content_type = image_response.headers.get("content-type", "image/png").split(";")[0].strip() or "image/png"

            upload_response = httpx.post(
                url,
                data={
                    "chat_id": chat_id,
                    "caption": caption,
                },
                files={
                    "photo": ("hobby-cycle-image", image_response.content, content_type),
                },
                timeout=60.0,
            )
            if upload_response.status_code == 200:
                logger.info("LOOP HOBBY NOTIFY enviado via upload binario para ciclo=%s", result.get("cycle_id"))
                return

            logger.warning(
                "LOOP HOBBY NOTIFY upload binario falhou (%s): %s",
                upload_response.status_code,
                upload_response.text[:300],
            )
            message_response = self._send_admin_message(token, chat_id, fallback_text)
            if message_response.status_code == 200:
                logger.info("LOOP HOBBY NOTIFY enviado ao admin como mensagem fallback para ciclo=%s", result.get("cycle_id"))
            else:
                logger.warning(
                    "LOOP HOBBY NOTIFY fallback em texto falhou (%s): %s",
                    message_response.status_code,
                    message_response.text[:300],
                )
        except Exception as exc:
            logger.warning("LOOP HOBBY NOTIFY erro ao enviar imagem ao admin: %s", exc)
            try:
                response = self._send_admin_message(token, chat_id, fallback_text)
                if response.status_code == 200:
                    logger.info("LOOP HOBBY NOTIFY fallback em texto enviado apos excecao para ciclo=%s", result.get("cycle_id"))
                else:
                    logger.warning(
                        "LOOP HOBBY NOTIFY fallback em texto apos excecao falhou (%s): %s",
                        response.status_code,
                        response.text[:300],
                    )
            except Exception as fallback_exc:
                logger.warning("LOOP HOBBY NOTIFY fallback final tambem falhou: %s", fallback_exc)

    def _notify_admin_knowledge_journal(self, result: Dict):
        from security_config import allow_telegram_non_reply

        if not allow_telegram_non_reply("consciousness_loop_knowledge_journal", logger):
            return

        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = self._get_admin_chat_id()

        if not token or not chat_id:
            logger.warning("LOOP KNOWLEDGE NOTIFY skipped: token ou chat_id do admin indisponivel")
            return

        world_state = (result.get("raw_result") or {}).get("world_state") or {}
        journal = (world_state.get("knowledge_journal_entry") or "").strip()
        if not journal:
            return

        gap = world_state.get("knowledge_gap") or {}
        decision = world_state.get("knowledge_source_decision") or "inactive"
        source_map = {
            "latent_sufficient": "elaboracao interna",
            "web_required": "atualizacao externa",
            "already_integrated": "integracao do que ja estava sendo metabolizado",
            "inactive": "sem aprofundamento especial",
        }
        text_lines = [
            "Knowledge journal",
            f"Ciclo: {result.get('cycle_id')}",
            f"Fonte do saber: {source_map.get(decision, decision)}",
        ]
        if gap.get("target_area"):
            text_lines.append(f"Area: {gap.get('target_area')}")
        if gap.get("gap_question"):
            text_lines.extend(["", f"Lacuna: {gap.get('gap_question')}"])
        text_lines.extend(["", journal])
        epistemic_object = world_state.get("epistemic_object") or {}
        if epistemic_object.get("self_resonance"):
            text_lines.extend(["", f"Ressonancia: {epistemic_object.get('self_resonance')}"])
        if epistemic_object.get("remaining_question"):
            text_lines.append(f"Pergunta restante: {epistemic_object.get('remaining_question')}")
        if world_state.get("knowledge_seed"):
            text_lines.extend(["", f"Seed: {world_state.get('knowledge_seed')}"])

        try:
            text = "\n".join(text_lines).strip()
            for part in self._chunk_admin_text(text):
                response = self._send_admin_message(token, chat_id, part)
                if response.status_code != 200:
                    logger.warning("LOOP KNOWLEDGE NOTIFY falhou (%s): %s", response.status_code, response.text[:300])
                    return
            logger.info("LOOP KNOWLEDGE NOTIFY enviado ao admin para ciclo=%s", result.get("cycle_id"))
        except Exception as exc:
            logger.warning("LOOP KNOWLEDGE NOTIFY erro ao enviar diario de saber ao admin: %s", exc)

    @staticmethod
    def _dream_reference_payload(row) -> Dict:
        """Referencia o sonho; nao duplica conteudo privado.

        raw_result_json persiste em consciousness_loop_phase_results, um
        registro de instancia sem coluna de Relation e sem regra de acesso.
        Narrativa, residuo e interpretacoes vivem em agent_dreams, que tem o
        escopo correto — a entrega pessoal le a linha direta da tabela.
        """
        return {
            "dream_id": row["id"],
            "image_status": row["image_status"],
            "status": row["status"],
            "created_at": row["created_at"],
        }

    def _run_dream_phase(self, result: Dict) -> Dict:
        from dream_engine import DreamEngine

        self._promote_from_placeholder(result)
        from engines.will_scope import dream_scope_clause

        # Read-after-write do proprio ciclo: o generate_dream grava no escopo
        # pessoal (Relation resolvida em resolve_cognitive_origin), entao a
        # fase precisa enxergar o que acabou de gerar — visibilidade pessoal,
        # nao fluxo cross-Relation.
        dream_clause, dream_clause_params = dream_scope_clause(
            self.db,
            user_id=self.admin_user_id,
            agent_instance=getattr(self, "agent_instance", None),
            allow_relation_resolution=True,
        )
        dream_clause = f" AND ({dream_clause})"
        dreams_before = self._count_rows(
            "agent_dreams",
            f"user_id = ?{dream_clause}",
            (self.admin_user_id, *dream_clause_params),
        )
        dream_fragments_before = self._count_dream_rumination_fragments()
        dream_engine = DreamEngine(self.db, agent_instance=self.agent_instance)
        success = dream_engine.generate_dream(self.admin_user_id)
        used_refs = getattr(dream_engine, "last_phase_source_refs", None)
        if used_refs:
            result["source_refs"] = list(dict.fromkeys(used_refs))
        result["raw_result"]["dream_generated"] = success
        dreams_after = self._count_rows(
            "agent_dreams",
            f"user_id = ?{dream_clause}",
            (self.admin_user_id, *dream_clause_params),
        )
        dream_fragments_after = self._count_dream_rumination_fragments()
        result["metrics"]["dream_rows_delta"] = max(0, dreams_after - dreams_before)
        result["metrics"]["dream_rumination_fragments_delta"] = max(
            0,
            dream_fragments_after - dream_fragments_before,
        )

        if success:
            cursor = self.db.conn.cursor()
            cursor.execute(
                f"""
                SELECT id, dream_content, symbolic_theme, extracted_insight,
                       regulatory_function, compensated_attitude, dream_mood,
                       image_url, image_provider, image_model, image_status,
                       status, created_at
                FROM agent_dreams
                WHERE user_id = ?{dream_clause}
                ORDER BY id DESC
                LIMIT 1
                """,
                (self.admin_user_id, *dream_clause_params),
            )
            row = cursor.fetchone()
            if row:
                self._record_virtual_artifact(
                    result,
                    artifact_type="dream",
                    artifact_id=row["id"],
                    artifact_table="agent_dreams",
                    summary=f"Sonho #{row['id']}",
                )
                result["raw_result"]["latest_dream"] = self._dream_reference_payload(row)
            delivered_ids = self._deliver_pending_dreams(result)
            result["raw_result"]["delivered_dream_ids"] = delivered_ids
            result["metrics"]["dream_deliveries"] = len(delivered_ids)
            latest_dream = (result.get("raw_result") or {}).get("latest_dream") or {}
            if latest_dream.get("dream_id") in delivered_ids:
                latest_dream["status"] = "delivered"
            if delivered_ids:
                result["output_summary"] = (
                    "Dream Engine executado com sucesso, sonho registrado, metabolizado na ruminacao e entregue ao admin."
                )
            else:
                result["warnings"].append("dream_delivery_pending")
                result["output_summary"] = (
                    "Dream Engine executado com sucesso e ultimo sonho registrado/metabolizado, mas a entrega ao admin ficou pendente."
                )
            if result["metrics"]["dream_rumination_fragments_delta"] <= 0:
                result["warnings"].append("dream_no_rumination_fragments")
        else:
            result["status"] = "partial_success"
            result["warnings"].append("dream_not_generated")
            result["output_summary"] = "Dream Engine executado sem gerar novo sonho utilizavel nesta janela."

        result["metrics"]["dream_generated"] = 1 if success else 0
        return result

    def _run_identity_phase(self, result: Dict) -> Dict:
        from agent_identity_consolidation_job import run_agent_identity_consolidation
        from agent_identity_context_builder import AgentIdentityContextBuilder
        from agent_meta_consciousness import AgentMetaConsciousnessEngine
        from will_engine import WillEngine
        from engines.circadian_interiority_bridge import fetch_pending_for_loop
        from engines.interiority_assimilation import IDS_KEY, summarize_states
        from engines.interiority_derived_guard import reference_only, safe_mind_state

        self._promote_from_placeholder(result)
        extractions_before = self._count_rows("agent_identity_extractions")
        consolidation_result = asyncio.run(run_agent_identity_consolidation(agent_instance=self.agent_instance))
        # This is a partial trace: other identity consumers do not yet expose
        # their inputs, so do not mark the resulting source list as complete.
        used_refs = consolidation_result.get("used_source_refs") or []
        if used_refs:
            result["source_refs"] = list(dict.fromkeys(used_refs))
        relation_id = self.db.resolve_relation_id(
            agent_instance=self.agent_instance,
            participant_user_id=str(self.admin_user_id),
        )
        pending_experiences = fetch_pending_for_loop(
            self.db, agent_instance=self.agent_instance, relation_id=relation_id,
            admin_user_id=self.admin_user_id,
        ) if relation_id else []
        pending_ids = [int(row["id"]) for row in pending_experiences]

        def add_bridge_context(state):
            # Ids only: each engine re-reads, re-verifies and renders the
            # content itself (fail-closed). Content never rides in the state.
            if pending_ids:
                state = dict(state)
                state[IDS_KEY] = list(pending_ids)
            return state

        builder = AgentIdentityContextBuilder(self.db, agent_instance=self.agent_instance)
        current_state = builder.build_current_mind_state(
            user_id=self.admin_user_id,
            style="concise",
        )
        current_state = self._inject_working_memory_context(result, current_state)
        current_state = add_bridge_context(current_state)
        meta_engine = AgentMetaConsciousnessEngine(self.db, agent_instance=self.agent_instance)
        meta_reading = meta_engine.generate_cycle_reading(
            user_id=self.admin_user_id,
            cycle_id=result["cycle_id"],
            current_state=current_state,
            trigger_source="consciousness_loop_identity",
        )
        relational_snapshot = self._refresh_relational_state_snapshot(result)
        will_engine = WillEngine(self.db, agent_instance=self.agent_instance)
        preliminary_will = will_engine.refresh_cycle_state(
            user_id=self.admin_user_id,
            cycle_id=result["cycle_id"],
            source_phase="identity",
            trigger_source="consciousness_loop_identity",
            current_state=current_state,
        )
        used_refs = getattr(will_engine, "last_phase_source_refs", None)
        if used_refs:
            result["source_refs"] = list(dict.fromkeys((result.get("source_refs") or []) + used_refs))
        current_state = builder.build_current_mind_state(
            user_id=self.admin_user_id,
            style="concise",
        )
        current_state = self._inject_working_memory_context(result, current_state)
        extractions_after = self._count_rows("agent_identity_extractions")

        # Experiences handed to the engines this cycle may have echoed into
        # their text. Phase results/artifacts/events are not reached by
        # erase_relation nor by a correction, so they keep references only.
        # A2.5: also what the preliminary Will really read from experiences of
        # earlier cycles (no pending experience in this cycle does not mean no text).
        # Also the indirect edge: text the meta reading or the Will inherited
        # from an experience through the other one (Will <-> meta refs).
        read_derivatives = int(getattr(will_engine, "experience_derivatives_read", 0) or 0) + int(
            getattr(meta_engine, "experience_derivatives_read", 0) or 0)
        derived_text_possible = bool(pending_ids) or read_derivatives > 0
        if read_derivatives:
            result["metrics"]["will_interiority_derivatives_read"] = read_derivatives
        result["raw_result"]["identity_consolidation"] = consolidation_result
        result["raw_result"]["current_mind_state"] = (
            safe_mind_state(current_state) if derived_text_possible else current_state
        )
        result["raw_result"]["meta_consciousness"] = (
            reference_only(meta_reading) if derived_text_possible else meta_reading
        )
        result["raw_result"]["relational_state_snapshot"] = result["raw_result"].get("relational_state")
        result["raw_result"]["will_state"] = (
            reference_only(preliminary_will) if derived_text_possible else preliminary_will
        )
        result["metrics"]["conversations_processed"] = consolidation_result.get("processed_count", 0)
        result["metrics"]["elements_extracted"] = consolidation_result.get("elements_total", 0)
        result["metrics"]["identity_extractions_delta"] = max(0, extractions_after - extractions_before)
        # The meta-consciousness reading and the current mind state reach a model
        # without a verifiable lineage: the identity phase is never complete.
        declare_sources(result, untracked=("meta_consciousness", "current_mind_state"))
        result["metrics"]["meta_consciousness_generated"] = 1
        result["metrics"]["meta_consciousness_question_count"] = len(meta_reading.get("internal_questions") or [])
        result["metrics"]["will_seeded"] = 1
        result["metrics"]["will_seeded_with_relational_state"] = 1 if relational_snapshot and relational_snapshot.get("id") else 0

        current_phase = current_state.get("current_phase")
        phase_summary = (
            current_phase.get("name")
            if isinstance(current_phase, dict)
            else current_phase
        ) or "estado mental atual sintetizado"
        self._record_virtual_artifact(
            result,
            artifact_type="current_mind_state",
            artifact_id=None,
            artifact_table="agent_identity_context_builder",
            summary=phase_summary,
        )
        self._record_virtual_artifact(
            result,
            artifact_type="meta_consciousness",
            artifact_id=meta_reading.get("id"),
            artifact_table="agent_meta_consciousness",
            summary=(
                "leitura metaconsciente" if derived_text_possible
                else meta_reading.get("dominant_form") or meta_reading.get("integration_note") or "leitura metaconsciente"
            ),
        )
        self._record_virtual_artifact(
            result,
            artifact_type="will_state",
            artifact_id=preliminary_will.get("id"),
            artifact_table="agent_will_states",
            summary=(
                "estado preliminar das vontades" if derived_text_possible
                else preliminary_will.get("daily_text") or preliminary_will.get("will_conflict") or "estado preliminar das vontades"
            ),
        )

        status = consolidation_result.get("status")
        if consolidation_result.get("success") or status in {"no_conversations", "partial_success"}:
            if status == "partial_success":
                result["status"] = "partial_success"
                result["warnings"].append("identity_partial_success")
            elif status == "no_conversations":
                result["warnings"].append("identity_no_new_conversations")

            meta_note = (
                "gerada" if derived_text_possible
                else meta_reading.get('integration_note') or meta_reading.get('dominant_form') or 'gerada'
            )
            result["output_summary"] = (
                f"Identidade sincronizada; processadas {consolidation_result.get('processed_count', 0)} "
                f"de {consolidation_result.get('total_conversations', 0)} conversas. "
                f"Leitura metaconsciente: {meta_note}. "
                f"Estado preliminar das vontades: {preliminary_will.get('dominant_will') or 'em formacao'}."
            )
        else:
            result["status"] = "failed"
            result["errors"].extend(consolidation_result.get("errors", []) or ["identity_phase_failed"])
            result["output_summary"] = "Fase de identidade falhou ao consolidar conversas do admin."

        if pending_ids:
            # Progress is proven by the engines (included/processed/linked);
            # a phase that merely did not fail proves nothing. Counts only.
            states = summarize_states(
                self.db, agent_instance=self.agent_instance, experience_ids=pending_ids)
            linked = sum(1 for item in states.values() if item["state"] == "derived_linked")
            result["metrics"]["interiority_experiences_pending"] = len(pending_ids)
            result["metrics"]["interiority_experiences_derived_linked"] = linked
            if linked < len(pending_ids):
                result["warnings"].append("interiority_experiences_not_fully_assimilated")

        self._record_mcp_experience_reconciliation(
            result, relation_id=relation_id,
            legacy_conversations=consolidation_result.get("processed_count", 0))
        return result

    def _record_mcp_experience_reconciliation(self, result: Dict, *, relation_id,
                                              legacy_conversations: Any = None) -> None:
        """Put legacy conversations and MCP experiences side by side (A1).

        Integers only, for the verified Relation of the loop's admin participant
        (``reconciled_counts`` refuses any other scope). ``conversations_processed``
        keeps meaning "legacy mechanism"; it is no longer the only signal.
        """
        from engines.interiority_assimilation import reconciled_counts, reconciliation_metrics

        counts = reconciled_counts(
            self.db, agent_instance=self.agent_instance, relation_id=relation_id,
            participant_user_id=str(self.admin_user_id))
        result["metrics"].update(reconciliation_metrics(counts))
        result["metrics"]["mcp_experiences_scope_verified"] = 1 if counts is not None else 0
        reconciliation = {"mcp_experiences": counts}
        if legacy_conversations is not None:
            reconciliation["legacy_conversations_processed"] = legacy_conversations
        result["raw_result"]["interiority_reconciliation"] = reconciliation

    def _run_world_phase(self, result: Dict) -> Dict:
        from will_engine import load_latest_will_state

        self._promote_from_placeholder(result)
        will_state = load_latest_will_state(
            self.db,
            self.admin_user_id,
            cycle_id=result["cycle_id"],
            agent_instance=self.agent_instance,
        )
        world_state = self._world_fetcher().get_world_state(force_refresh=True, will_state=will_state)
        will_id = will_state.get("id") if isinstance(will_state, dict) else None
        if str(will_id or "").isdigit():
            result["source_refs"] = list(dict.fromkeys(
                (result.get("source_refs") or []) + [f"will_state#{int(will_id)}"]
            ))
        gap = world_state.get("knowledge_gap")
        gap_id = gap.get("knowledge_gap_id") if isinstance(gap, dict) else None
        if str(gap_id or "").isdigit():
            result["source_refs"] = list(dict.fromkeys(
                (result.get("source_refs") or []) + [f"knowledge_gap#{int(gap_id)}"]
            ))
        result["raw_result"]["world_state"] = {
            "dominant_tensions": world_state.get("dominant_tensions", []),
            "atmosphere": world_state.get("atmosphere"),
            "continuity_note": world_state.get("continuity_note"),
            "stale_areas": world_state.get("stale_areas", []),
            "consensus_map": world_state.get("consensus_map", {}),
            "divergence_map": world_state.get("divergence_map", {}),
            "work_seeds": world_state.get("work_seeds", []),
            "hobby_seeds": world_state.get("hobby_seeds", []),
            "attention_profile": world_state.get("attention_profile", {}),
            "will_bias_summary": world_state.get("will_bias_summary"),
            "knowledge_gap": world_state.get("knowledge_gap"),
            "knowledge_source_decision": world_state.get("knowledge_source_decision"),
            "knowledge_resolution_summary": world_state.get("knowledge_resolution_summary"),
            "knowledge_findings": world_state.get("knowledge_findings"),
            "knowledge_seed": world_state.get("knowledge_seed"),
            "knowledge_journal_entry": world_state.get("knowledge_journal_entry"),
            "epistemic_object": world_state.get("epistemic_object"),
            "epistemic_receipts": world_state.get("epistemic_receipts"),
            "epistemic_longitudinal_summary": world_state.get("epistemic_longitudinal_summary"),
            "dynamic_queries": world_state.get("dynamic_queries", []),
        }
        result["metrics"]["world_areas_loaded"] = len([k for k, v in (world_state.get("area_panels", {}) or {}).items() if v.get("signal_count", 0) > 0])
        result["metrics"]["stale_area_count"] = len(world_state.get("stale_areas", []) or [])
        result["metrics"]["consensus_area_count"] = len(world_state.get("consensus_map", {}) or {})
        result["metrics"]["divergence_area_count"] = len(world_state.get("divergence_map", {}) or {})
        result["metrics"]["work_seed_count"] = len(world_state.get("work_seeds", []) or [])
        result["metrics"]["hobby_seed_count"] = len(world_state.get("hobby_seeds", []) or [])
        result["metrics"]["confidence_overall"] = world_state.get("confidence_overall", 0.0)
        result["metrics"]["will_bias_active"] = 1 if world_state.get("will_bias_summary") else 0
        self._record_virtual_artifact(
            result,
            artifact_type="world_state_snapshot",
            artifact_id=world_state.get("cache_timestamp"),
            artifact_table="world_state_cache",
            summary=world_state.get("world_lucidity_summary", {}).get("zeitgeist") or world_state.get("dominant_tension", "estado de mundo atualizado"),
        )
        for seed in (world_state.get("work_seeds", []) or [])[:2]:
            self._record_virtual_artifact(
                result,
                artifact_type="world_work_seed",
                artifact_id=None,
                artifact_table="world_state_cache",
                summary=seed,
            )
        for seed in (world_state.get("hobby_seeds", []) or [])[:2]:
            self._record_virtual_artifact(
                result,
                artifact_type="world_hobby_seed",
                artifact_id=None,
                artifact_table="world_state_cache",
                summary=seed,
            )

        if world_state.get("stale_areas"):
            result["warnings"].append("world_used_cached_areas")

        result["output_summary"] = (
            "World Consciousness atualizado; "
            f"lucidez {world_state.get('lucidity_level', 'media')} "
            f"com tensoes centrais em {', '.join(world_state.get('dominant_tensions', [])[:2]) or 'abertura e incerteza'}. "
            f"Viés de atencao: {world_state.get('will_bias_summary') or 'neutro'}"
        )
        return result

    def _run_work_phase(self, result: Dict) -> Dict:
        from work import WorkEngine

        self._promote_from_placeholder(result)
        cycle_id = result.get("cycle_id")
        phase_key = "work"

        # Phase awareness: how much time and how many pulses are available.
        pulse_count = self._get_phase_pulse_count(phase_key)
        window_minutes = self._get_phase_window_minutes(phase_key)
        pulses_used = self._count_phase_pulses_executed(cycle_id=cycle_id, phase_key=phase_key)

        # Plan work for today's remaining pulses (Corte W4).
        schedule_plan: Dict[str, Any] = {}
        try:
            from engines.work_scheduler import WorkScheduler

            scheduler = WorkScheduler(self.db)
            schedule_plan = scheduler.plan_for_phase(
                cycle_id=cycle_id,
                pulse_count=pulse_count,
                pulses_used_today=pulses_used,
                phase_window_minutes=window_minutes,
            )
            result["raw_result"]["work_schedule"] = schedule_plan
            result["metrics"]["work_pulse_count"] = pulse_count
            result["metrics"]["work_pulses_used"] = pulses_used
            result["metrics"]["work_window_minutes"] = window_minutes
            result["metrics"]["work_briefs_created"] = schedule_plan.get("briefs_created", 0)
            result["metrics"]["work_overdue_count"] = schedule_plan.get("overdue_count", 0)

            # Reading awareness (Corte W5): inform the pulse what it is working on.
            pulse_index = pulses_used + 1
            pulse_awareness = scheduler.get_pulse_awareness(
                cycle_id=cycle_id, pulse_index=pulse_index
            )
            result["raw_result"]["work_pulse_awareness"] = pulse_awareness
            result["metrics"]["work_pulse_awareness_present"] = 1
        except Exception as exc:
            logger.warning("LOOP WORK scheduler failed: %s", exc)
            result["warnings"].append("work_scheduler_failed")
            result["metrics"]["work_scheduler_error"] = 1

        engine = WorkEngine(self.db)
        work_result = engine.run_work_phase(
            trigger_source=result.get("trigger_source") or "consciousness_loop",
            cycle_id=cycle_id,
        )
        work_metrics = work_result.get("metrics") or {}
        new_tickets = {str(item) for item in work_metrics.get("new_ticket_ids") or []}
        used_tickets = [f"work_ticket#{int(item)}" for item in work_metrics.get("ticket_ids") or []
                        if str(item).isdigit() and str(item) not in new_tickets]
        if used_tickets:
            result["source_refs"] = list(dict.fromkeys((result.get("source_refs") or []) + used_tickets))

        # Progress is committed by the reading transaction only after verified
        # source extraction and successful assimilation.
        result["metrics"]["work_schedule_completed"] = int(
            (work_result.get("metrics") or {}).get("readings_assimilated") or 0
        )

        result["status"] = "success" if work_result.get("success") else "partial_success"
        result["warnings"].extend(work_result.get("warnings") or [])
        result["errors"].extend(work_result.get("errors") or [])
        result["metrics"]["work_enabled"] = 1
        result["metrics"].update(work_result.get("metrics") or {})
        result["raw_result"]["work_result"] = work_result

        for artifact in work_result.get("artifacts") or []:
            self._record_virtual_artifact(
                result,
                artifact_type=artifact.get("artifact_type", "work_artifact"),
                artifact_id=artifact.get("artifact_id"),
                artifact_table=artifact.get("artifact_table", "work"),
                summary=artifact.get("summary", "Work artifact"),
            )

        result["output_summary"] = work_result.get("output_summary") or "Work executado sem acoes pendentes."
        return result

    def _bind_phase_owner(self, result: Dict) -> None:
        """Record the eligible target Relation, without claiming its inputs are public."""
        instance = str(getattr(self, "agent_instance", "") or "").strip()
        participant = str(getattr(self, "admin_user_id", "") or "").strip()
        resolver = getattr(self.db, "resolve_relation_id", None)
        if not instance or not participant or not callable(resolver):
            return
        try:
            relation = resolver(agent_instance=instance, participant_user_id=participant)
            if not relation:
                return
            from engines.interiority_scope import verify_relation_claim
            from core.db.relations import require_eligible_relation
            if verify_relation_claim(self.db, instance=instance,
                                     participant_user_id=participant, relation_id=relation):
                require_eligible_relation(self.db, str(relation))
                result["source_owner_relation"] = str(relation)
                result["source_owner_participant"] = participant
        except (ValueError, sqlite3.Error) as exc:
            logger.warning("LOOP phase ownership unavailable: %s", exc)

    def _run_hobby_phase(self, result: Dict) -> Dict:
        from hobby_art_engine import HobbyArtEngine

        self._promote_from_placeholder(result)
        # Establish the target before touching the unversioned cache, including
        # the failure path. Unknown lineage keeps the event itself private.
        result["source_privacy_uncertain"] = 1
        self._bind_phase_owner(result)
        try:
            fetcher = self._world_fetcher()
        except Exception:
            # The constructor only sets up the instance cache path. When the
            # loop has proved that no inbox, pulse, legacy conversations or
            # cycle artifacts were present, this failure occurred before any
            # cognitive material was read. Do not infer this for failures
            # inside get_world_state(), which may already have read the cache.
            if (result.get("source_refs") is None
                    and result.get("input_summary") ==
                    "fase=hobby; conversas_admin=0; artefatos_do_ciclo=0"
                    and result.get("metrics", {}).get("working_memory_inbox_present") == 0
                    and not result.get("raw_result", {}).get("phase_pulse")):
                result["source_refs"] = []
                result["source_empty_reason"] = {"code": "world_source_unavailable"}
                result["source_refs_complete"] = 1
                result["source_privacy_uncertain"] = 0
            raise
        world_state = fetcher.get_world_state(force_refresh=False)
        world_state = self._inject_working_memory_context(result, world_state)
        hobby_seeds = world_state.get("hobby_seeds", []) or []
        result["raw_result"]["hobby_inputs"] = {
            "seed_count": len(hobby_seeds),
            "hobby_seeds": hobby_seeds,
            "atmosphere": world_state.get("atmosphere"),
            "continuity_note": world_state.get("continuity_note"),
        }
        result["metrics"]["hobby_seed_count"] = len(hobby_seeds)
        result["metrics"]["hobby_seed_consumed"] = 1 if hobby_seeds else 0
        result["metrics"]["art_generated"] = 0

        for seed in hobby_seeds[:3]:
            self._record_virtual_artifact(
                result,
                artifact_type="world_hobby_seed",
                artifact_id=None,
                artifact_table="world_state_cache",
                summary=seed,
            )

        if not hobby_seeds:
            result["status"] = "partial_success"
            result["warnings"].append("hobby_no_world_seeds")
            result["output_summary"] = "Hobby/Art sem seeds simbolicos ativos nesta janela."
            # The generator is not invoked when there are no eligible seeds.
            # Record this narrowly; an unknown Relation stays unowned and
            # therefore cannot be disclosed by scoped status readers.
            if result.get("source_refs") is None:
                result["source_refs"] = []
                result["source_empty_reason"] = {"code": "no_world_hobby_seeds"}
                result["source_refs_complete"] = 1
                result["source_privacy_uncertain"] = 0
            return result

        engine = HobbyArtEngine(self.db, agent_instance=self.agent_instance)
        # This producer explicitly targets a verified Relation. Its unversioned
        # world input can still contain private or dream-derived material, so
        # do not expose even event metadata until that lineage is provable.
        scope = engine._query_scope(str(self.admin_user_id)).require_production()
        if scope.relation_id:
            result["source_owner_relation"] = str(scope.relation_id)
            result["source_owner_participant"] = str(self.admin_user_id)
        else:
            result.pop("source_owner_relation", None)
            result.pop("source_owner_participant", None)
        art_result = engine.generate_cycle_art(
            user_id=self.admin_user_id,
            cycle_id=result["cycle_id"],
            world_state=world_state,
        )
        used_refs = getattr(engine, "last_phase_source_refs", None)
        if used_refs:
            result["source_refs"] = list(dict.fromkeys((result.get("source_refs") or []) + used_refs))
        result["raw_result"]["hobby_art"] = art_result

        if art_result.get("success"):
            result["metrics"]["art_generated"] = 1
            self._record_virtual_artifact(
                result,
                artifact_type="hobby_art_image",
                artifact_id=art_result.get("artifact_id"),
                artifact_table="agent_hobby_artifacts",
                summary=art_result.get("title") or art_result.get("summary") or "Peca de hobby gerada",
            )
            result["output_summary"] = (
                "Hobby/Art gerou uma peca imagetica do ciclo a partir dos materiais introvertidos, "
                "extrovertidos e das conversas recentes."
            )
        else:
            result["status"] = "partial_success"
            result["warnings"].append(f"hobby_art_{art_result.get('status', 'failed')}")
            result["output_summary"] = art_result.get("reason") or "Hobby/Art nao conseguiu gerar imagem nesta passagem."
        return result

    def _record_latest_rumination_insights(self, result: Dict, limit: int):
        if limit <= 0:
            return

        cursor = self.db.conn.cursor()
        _relation_id, _columns, ownership_sql, ownership_params = (
            self._rumination_ownership_scope(cursor, "rumination_insights")
        )
        cursor.execute(
            f"""
            SELECT id, full_message, status
            FROM rumination_insights
            WHERE user_id = ?{ownership_sql}
            ORDER BY id DESC
            LIMIT ?
            """,
            (self.admin_user_id, *ownership_params, limit),
        )
        # A2.5: an insight born from an MCP experience is recorded by reference
        # only; its text never reaches the phase result (retraction-safe).
        from engines.rumination_experience_retention import derived_ids

        experience_insights = derived_ids(
            self.db, getattr(self, "agent_instance", None) or "",
            blocked_only=False)["insights"]
        for row in cursor.fetchall():
            summary = (row["full_message"] or "").strip()
            if row["id"] in experience_insights:
                summary = ""
            if len(summary) > 140:
                summary = summary[:137].rstrip(" ,.;:") + "..."
            self._record_virtual_artifact(
                result,
                artifact_type="rumination_insight",
                artifact_id=row["id"],
                artifact_table="rumination_insights",
                summary=summary or f"Insight {row['id']} ({row['status']})",
            )

    def _run_rumination_phase(self, result: Dict, phase_mode: str) -> Dict:
        from jung_rumination import RuminationEngine
        from identity_rumination_bridge import IdentityRuminationBridge

        self._promote_from_placeholder(result)
        ruminator = RuminationEngine(self.db, agent_instance=self.agent_instance)
        ruminator._phase_source_refs = []
        ruminator._phase_untracked = set()
        # A2.5: experience derivatives are for the extro phase only; the intro
        # phase never reads them (central retention filter, scope ``all``).
        ruminator._retention_scope = "all" if phase_mode == "intro" else "blocked"
        insight_watermark = max_insight_id(self.db)
        before_stats = ruminator.get_stats(self.admin_user_id)
        bridge_metrics = {
            "tensions_to_contradictions": 0,
            "insights_to_core": 0,
            "fragments_to_possible_selves": 0,
            "contradictions_to_rumination": 0,
        }

        # A2.5: admitted MCP experiences feed ONLY the extro phase, with lineage.
        from engines.rumination_experience_feed import empty_summary, feed_rumination_extro

        experience_feed = empty_summary()
        if phase_mode == "extro":
            try:
                experience_feed = feed_rumination_extro(
                    self.db, ruminator, agent_instance=self.agent_instance,
                    user_id=self.admin_user_id, cycle_id=result["cycle_id"])
            except (sqlite3.Error, ValueError) as exc:
                logger.warning("LOOP RUMINATION experience feed failed: %s", exc)
                result["warnings"].append("rumination_experience_feed_error")
            if experience_feed["refs"]:
                ruminator._note_phase_sources(refs=experience_feed["refs"])

        injected_materials = self._ingest_loop_materials_to_rumination(
            ruminator=ruminator,
            phase_mode=phase_mode,
            cycle_id=result["cycle_id"],
        )
        used_refs = injected_materials.get("source_refs") or []
        if used_refs:
            result["source_refs"] = list(dict.fromkeys((result.get("source_refs") or []) + used_refs))

        if phase_mode == "extro":
            bridge = IdentityRuminationBridge(self.db, agent_instance=self.agent_instance)
            bridge_metrics["contradictions_to_rumination"] = bridge.feed_contradictions_to_rumination()

        detection_stats = ruminator.drain_detection_backlog(self.admin_user_id)
        digest_stats = ruminator.digest(self.admin_user_id)
        after_digest_stats = ruminator.get_stats(self.admin_user_id)

        if phase_mode == "extro":
            bridge = IdentityRuminationBridge(self.db, agent_instance=self.agent_instance)
            bridge_metrics["tensions_to_contradictions"] = bridge.sync_mature_tensions_to_contradictions()
            bridge_metrics["insights_to_core"] = bridge.sync_mature_insights_to_core()
            bridge_metrics["fragments_to_possible_selves"] = bridge.sync_fragments_to_possible_selves()

        delivered_insight_id = None
        delivery_relief_state = None
        delivery_error = None
        if phase_mode == "extro":
            try:
                delivered_insight_id = ruminator.check_and_deliver(self.admin_user_id)
                if delivered_insight_id:
                    from will_pressure import WillPressureEngine

                    pressure_engine = WillPressureEngine(self.db, agent_instance=self.agent_instance)
                    delivery_relief_state = pressure_engine.apply_rumination_delivery_relief(
                        user_id=self.admin_user_id,
                        cycle_id=result["cycle_id"],
                        insight_id=delivered_insight_id,
                    )
            except Exception as exc:
                delivery_error = str(exc)
                logger.warning("LOOP RUMINATION delivery failed: %s", exc)

        after_stats = ruminator.get_stats(self.admin_user_id)

        insights_delta = max(0, after_stats.get("insights_total", 0) - before_stats.get("insights_total", 0))
        delivered_delta = max(0, after_stats.get("insights_delivered", 0) - before_stats.get("insights_delivered", 0))
        tensions_ready_delta = after_stats.get("tensions_ready", 0) - before_stats.get("tensions_ready", 0)
        fragments_delta = after_stats.get("fragments_total", 0) - before_stats.get("fragments_total", 0)

        self._record_latest_rumination_insights(result, min(insights_delta, 3))

        result["raw_result"]["rumination"] = {
            "phase_mode": phase_mode,
            "before_stats": before_stats,
            "digest_stats": digest_stats,
            "after_digest_stats": after_digest_stats,
            "after_stats": after_stats,
            "bridge_metrics": bridge_metrics,
            "injected_materials": injected_materials,
            "mcp_experiences": experience_feed,
            "detection_stats": detection_stats,
            "delivery_suppressed": phase_mode != "extro",
            "delivered_insight_id": delivered_insight_id,
            "delivery_relief_state": delivery_relief_state,
            "delivery_error": delivery_error,
        }
        result["metrics"].update(
            {
                "fragments_total": after_stats.get("fragments_total", 0),
                "fragments_delta": fragments_delta,
                "tensions_total": after_stats.get("tensions_total", 0),
                "tensions_ready": after_stats.get("tensions_ready", 0),
                "tensions_ready_delta": tensions_ready_delta,
                "insights_total": after_stats.get("insights_total", 0),
                "insights_delta": insights_delta,
                "insights_ready": after_stats.get("insights_ready", 0),
                "insights_delivered": after_stats.get("insights_delivered", 0),
                "insights_delivered_delta": delivered_delta,
                "delivered_insight_id": delivered_insight_id or 0,
                "tensions_processed": digest_stats.get("tensions_processed", 0),
                "detection_batches_processed": detection_stats.get("batches_processed", 0),
                "detected_tensions_created": detection_stats.get("tensions_created", 0),
                "knowledge_tensions_promoted": detection_stats.get("knowledge_tensions_promoted", 0),
                "pending_detection_fragments": detection_stats.get("pending_fragments", 0),
                "mcp_experiences_fed": experience_feed["fed"],
                "mcp_experiences_linked": experience_feed["linked"],
                "injected_material_count": injected_materials["material_count"],
                "injected_fragment_count": injected_materials["fragment_count"],
                "bridge_tensions_synced": bridge_metrics["tensions_to_contradictions"],
                "bridge_insights_to_core": bridge_metrics["insights_to_core"],
                "bridge_fragments_synced": bridge_metrics["fragments_to_possible_selves"],
                "bridge_contradictions_fed": bridge_metrics["contradictions_to_rumination"],
                "delivery_suppressed": 1 if phase_mode != "extro" else 0,
            }
        )

        if delivered_insight_id:
            result["output_summary"] = (
                f"Ruminação {phase_mode} processou {digest_stats.get('tensions_processed', 0)} tensões, "
                f"cristalizou {insights_delta} novos insights e entregou o insight {delivered_insight_id} ao admin."
            )
        elif insights_delta > 0:
            result["output_summary"] = (
                f"Ruminação {phase_mode} processou {digest_stats.get('tensions_processed', 0)} tensões "
                f"e cristalizou {insights_delta} novos insights."
            )
        else:
            result["status"] = "partial_success"
            result["warnings"].append("rumination_no_new_insights")
            result["output_summary"] = (
                f"Ruminação {phase_mode} processou {digest_stats.get('tensions_processed', 0)} tensões "
                f"sem cristalizar novos insights nesta passagem."
            )

        if phase_mode == "extro" and sum(bridge_metrics.values()) == 0:
            result["warnings"].append("rumination_bridge_no_changes")
        if delivery_error:
            result["warnings"].append("rumination_delivery_error")
        elif phase_mode == "extro" and after_stats.get("insights_ready", 0) > 0 and not delivered_insight_id:
            result["warnings"].append("rumination_delivery_deferred")
        if injected_materials["material_count"] == 0:
            result["warnings"].append(f"rumination_{phase_mode}_no_external_material")

        used_refs = getattr(ruminator, "_phase_source_refs", None) or []
        if used_refs:
            result["source_refs"] = list(dict.fromkeys((result.get("source_refs") or []) + used_refs))

        untracked = set(injected_materials.get("untracked_inputs") or [])
        untracked |= set(getattr(ruminator, "_phase_untracked", None) or ())
        if bridge_metrics["contradictions_to_rumination"]:
            untracked.add("identity_contradictions")
        if detection_stats.get("knowledge_tensions_promoted"):
            untracked.add("knowledge_tensions")
        # Provable absence: nothing was ingested, detected, digested or delivered.
        no_material = (
            injected_materials["material_count"] == 0
            and not result.get("source_refs")
            and not digest_stats.get("tensions_processed")
            and not detection_stats.get("batches_processed")
            and not detection_stats.get("pending_fragments")
            and not insights_delta and fragments_delta == 0
        )
        declare_sources(result, untracked=untracked, no_material=no_material)
        resolver = getattr(self.db, "resolve_relation_id", None)
        try:
            retention_relation = resolver(
                agent_instance=self.agent_instance,
                participant_user_id=str(self.admin_user_id)) if callable(resolver) else None
        except (ValueError, sqlite3.Error) as exc:
            logger.warning("LOOP RUMINATION retention relation unavailable: %s", exc)
            retention_relation = None
        result["raw_result"]["rumination"]["insight_retention"] = insight_retention(
            self.db, after_id=insight_watermark, agent_instance=self.agent_instance,
            relation_id=str(retention_relation) if retention_relation else None)

        return result

    def _run_action_proposal_cycle(self, result: Dict) -> None:
        """Propose actions from current state and dispatch internal_only ones.

        Reads will_state + relational_state + working_memory, generates 1-3
        action proposals per cycle, then auto-dispatches proposals whose
        gate_level is internal_only. admin_communicate and above stay as
        'proposed' for explicit gating in later cuts.

        Failures are logged and recorded as warnings; they never break the
        will phase itself (rule #5 of AGENTS.md).
        """
        try:
            from engines.action_proposer import ActionProposer
            from engines.controlled_action import ControlledActionRunner

            proposer = ActionProposer(self.db)
            proposal_result = proposer.propose(
                cycle_id=result["cycle_id"],
                user_id=self.admin_user_id,
            )
            result["raw_result"]["action_proposals"] = proposal_result
            result["metrics"]["action_proposals_generated"] = proposal_result.get("proposed_count", 0)

            runner = ControlledActionRunner(self.db, agent_instance=self.agent_instance)
            dispatched = []
            for prop in proposal_result.get("proposals", []):
                prop_id = prop.get("id")
                if not prop_id:
                    continue
                gate = prop.get("gate_level")
                # Dispatch internal_only and admin_communicate proposals.
                # admin_communicate sends a Telegram message to the admin
                # with cadence/cooldown enforced by the action_catalog
                # cooldown_minutes per action type.
                if gate not in ("internal_only", "admin_communicate"):
                    continue
                dispatch_result = runner.dispatch_proposal(
                    proposal_id=prop_id, user_id=self.admin_user_id
                )
                dispatched.append(
                    {
                        "proposal_id": prop_id,
                        "action_type": dispatch_result.get("action_type"),
                        "gate_level": gate,
                        "status": dispatch_result.get("status"),
                    }
                )
            result["metrics"]["action_proposals_dispatched"] = len(dispatched)
            result["raw_result"]["action_dispatched"] = dispatched
            if dispatched:
                logger.info(
                    "LOOP WILL dispatched %d action proposals (cycle=%s)",
                    len(dispatched),
                    result["cycle_id"],
                )
        except Exception as exc:
            logger.warning("LOOP WILL action proposer/dispatcher failed: %s", exc)
            result["warnings"].append("action_proposer_failed")
            result["metrics"]["action_proposer_error"] = 1

    def _run_will_phase(self, result: Dict) -> Dict:
        from agent_identity_context_builder import AgentIdentityContextBuilder
        from will_engine import WillEngine
        self._promote_from_placeholder(result)
        from engines.interiority_derived_guard import reference_only
        from engines.will_scope import instance_where_clause

        cursor = self.db.conn.cursor()
        instance_clause, instance_params = instance_where_clause(
            cursor, "agent_will_states", self.agent_instance
        )
        will_before = self._count_rows(
            "agent_will_states", f"user_id = ?{instance_clause}",
            (self.admin_user_id, *instance_params),
        )
        builder = AgentIdentityContextBuilder(self.db, agent_instance=self.agent_instance)
        current_state = builder.build_current_mind_state(
            user_id=self.admin_user_id,
            style="concise",
        )
        current_state = self._inject_working_memory_context(result, current_state)
        # A0 (30/12/2026): o ciclo Core nao alimenta mais o Will com world_state;
        # World fica reservado para expressoes do Will (Saber).
        relational_snapshot = self._refresh_relational_state_snapshot(result)
        will_engine = WillEngine(self.db, agent_instance=self.agent_instance)
        will_result = will_engine.refresh_cycle_state(
            user_id=self.admin_user_id,
            cycle_id=result["cycle_id"],
            source_phase="will",
            trigger_source="consciousness_loop_will",
            current_state=current_state,
        )
        used_refs = getattr(will_engine, "last_phase_source_refs", None)
        if used_refs:
            result["source_refs"] = list(dict.fromkeys((result.get("source_refs") or []) + used_refs))
        will_after = self._count_rows(
            "agent_will_states", f"user_id = ?{instance_clause}",
            (self.admin_user_id, *instance_params),
        )
        # Text derived from admitted MCP experiences must not be copied into the
        # phase result (erase_relation / corrections do not reach it): decided
        # from the ledger of this cycle and from this engine's own tracker.
        from engines.interiority_assimilation import cycle_fed_experiences

        fed_experiences = cycle_fed_experiences(
            self.db, agent_instance=self.agent_instance, cycle_id=result.get("cycle_id"))
        # A2.5: also what the engine really read from earlier cycles' experiences.
        read_derivatives = int(getattr(will_engine, "experience_derivatives_read", 0) or 0)
        derived_text_possible = (fed_experiences > 0 or read_derivatives > 0
                                 or getattr(will_engine, "_assimilation", None) is not None)
        result["raw_result"]["will_result"] = (
            reference_only(will_result) if derived_text_possible else will_result
        )
        result["metrics"]["will_states_delta"] = max(0, will_after - will_before)
        lineage = getattr(will_engine, "last_phase_lineage", None)
        if isinstance(lineage, dict) and lineage.get("version") == 1:
            declare_sources(
                result, refs=lineage.get("source_refs") or [],
                untracked=lineage.get("untracked_inputs") or [],
                no_material=not lineage.get("source_refs"))
        else:
            declare_sources(result, untracked=("source_lineage",))
        result["metrics"]["saber_score"] = will_result.get("saber_score", 0.0)
        result["metrics"]["relacionar_score"] = will_result.get("relacionar_score", 0.0)
        result["metrics"]["expressar_score"] = will_result.get("expressar_score", 0.0)
        result["metrics"]["saber_pressure"] = will_result.get("saber_pressure", 0.0)
        result["metrics"]["relacionar_pressure"] = will_result.get("relacionar_pressure", 0.0)
        result["metrics"]["expressar_pressure"] = will_result.get("expressar_pressure", 0.0)
        result["metrics"]["will_with_relational_state"] = 1 if relational_snapshot and relational_snapshot.get("id") else 0
        resolver = getattr(self.db, "resolve_relation_id", None)
        if callable(resolver):
            try:
                will_relation = resolver(agent_instance=self.agent_instance,
                                         participant_user_id=str(self.admin_user_id))
            except (ValueError, sqlite3.Error) as exc:
                logger.warning("LOOP WILL could not resolve admin Relation for reconciliation: %s", exc)
                will_relation = None
            self._record_mcp_experience_reconciliation(result, relation_id=will_relation)

        self._record_virtual_artifact(
            result,
            artifact_type="will_state",
            artifact_id=will_result.get("id"),
            artifact_table="agent_will_states",
            summary=will_result.get("daily_text") or will_result.get("will_conflict") or "estado das vontades",
        )

        try:
            from engines.goal_manager import GoalManager

            goal_result = GoalManager(self.db, agent_instance=self.agent_instance).create_from_will_state(will_result)
            goal = goal_result.get("goal") or {}
            result["raw_result"]["goal_manager"] = {
                "created": goal_result.get("created"),
                "goal_id": goal.get("id") or goal_result.get("goal_id"),
                "source_ref": goal_result.get("source_ref"),
                "step_count": len(goal.get("steps") or goal_result.get("step_ids") or []),
            }
            result["metrics"]["goal_thread_id"] = goal.get("id") or goal_result.get("goal_id") or 0
            result["metrics"]["goal_steps_created"] = len(goal.get("steps") or goal_result.get("step_ids") or [])
            self._record_virtual_artifact(
                result,
                artifact_type="goal_thread",
                artifact_id=goal.get("id") or goal_result.get("goal_id"),
                artifact_table="goal_threads",
                summary=goal.get("title") or "objetivo derivado da vontade",
            )
        except Exception as exc:
            logger.warning("LOOP WILL goal manager failed: %s", exc)
            result["warnings"].append("goal_manager_failed")
            result["metrics"]["goal_manager_error"] = 1

        # Action proposer + dispatcher (Corte 6).
        self._run_action_proposal_cycle(result)

        if will_result.get("status") in {"generated", "preliminary_generated"}:
            result["output_summary"] = will_result.get("daily_text") or "Modulo Will consolidou o estado atual das tres vontades."
        else:
            result["status"] = "partial_success"
            result["warnings"].append(f"will_{will_result.get('status', 'unknown')}")
            result["output_summary"] = will_result.get("daily_text") or "Modulo Will consolidado via fallback heuristico."

        self._generate_integrative_self_snapshot(result)
        self._run_double_loop_metacognition(result)
        self._run_epistemic_agency_essay(result)

        if derived_text_possible:
            self._keep_references_only_in_will_result(result, fed_experiences, read_derivatives)

        return result

    @staticmethod
    def _keep_references_only_in_will_result(result: Dict, fed_experiences: int,
                                             read_derivatives: int = 0) -> None:
        """Will phase fed by MCP experiences: references and counts, never text.

        Covers every persisted copy the phase makes: ``raw_result`` (action
        proposals carry model text), artifact summaries and ``output_summary``.
        """
        proposals = result["raw_result"].get("action_proposals")
        if isinstance(proposals, dict):
            result["raw_result"]["action_proposals"] = {
                "proposed_count": proposals.get("proposed_count", 0),
                "proposal_ids": [p.get("id") for p in proposals.get("proposals", [])
                                 if isinstance(p, dict) and p.get("id") is not None],
                "redacted": "interiority_derived",
            }
        for artifact in result.get("artifacts_created", []):
            artifact["summary"] = f"{artifact.get('artifact_type')} (referencia)"
        result["metrics"]["will_interiority_experiences_fed"] = int(fed_experiences)
        result["metrics"]["will_interiority_derivatives_read"] = int(read_derivatives)
        result["output_summary"] = (
            "Modulo Will consolidou o estado das tres vontades; texto derivado de "
            f"{int(fed_experiences)} experiencia(s) MCP e {int(read_derivatives)} "
            "derivado(s) lido(s) fica so por referencia."
        )

    def execute_phase(
        self,
        phase_key: str,
        cycle_id: str,
        trigger_source: str = "consciousness_loop",
        execution_mode: str = "automatic",
        notify_admin: bool = False,
        pulse: Optional[Dict[str, Any]] = None,
        allow_retired_phase: bool = False,
    ) -> Dict:
        """Execute one phase of the Core cycle.

        ``allow_retired_phase`` is reserved for tests and future Will expression
        connectors that reuse the preserved world/work/hobby runners; the loop
        itself (``sync_loop``/``execute_current_phase``) never sets it.
        """
        if phase_key in RETIRED_PHASE_KEYS and not allow_retired_phase:
            # A0: fase aposentada do ciclo Core. Nao executa, nao grava resultado,
            # nao cria evento: apenas informa explicitamente a recusa.
            logger.warning(
                "LOOP PHASE REFUSED cycle_id=%s phase=%s reason=phase_retired_from_core_cycle trigger_source=%s",
                cycle_id,
                phase_key,
                trigger_source,
            )
            return {
                "status": "phase_retired",
                "phase": phase_key,
                "cycle_id": cycle_id,
                "executed": False,
                "reason": "phase_retired_from_core_cycle",
                "output_summary": (
                    f"A fase '{phase_key}' foi retirada do ciclo Core (A0, 30/12/2026) e nao e executada. "
                    "O modulo e seus dados continuam preservados; World e Art/Hobby ficam reservados "
                    "para expressoes do Will e Work esta pausado."
                ),
                "active_phases": [item.key for item in PHASES],
            }
        phase = LEGACY_PHASE_BY_KEY[phase_key]
        logger.info(
            "LOOP PHASE START cycle_id=%s phase=%s trigger_name=%s trigger_source=%s",
            cycle_id,
            phase.key,
            phase.trigger_name,
            trigger_source,
        )

        result = self._build_placeholder_result(cycle_id, phase, trigger_source, execution_mode)
        if pulse:
            pulse = self._mark_phase_pulse_running(pulse)
            result["metrics"]["pulse_id"] = pulse.get("id")
            result["metrics"]["pulse_index"] = pulse.get("pulse_index")
            result["metrics"]["pulse_count"] = pulse.get("pulse_count")
            result["metrics"]["pulse_scheduled_at"] = pulse.get("scheduled_at")
            result["metrics"]["pulse_attempt"] = pulse.get("attempts")
            result["raw_result"]["phase_pulse"] = {
                "id": pulse.get("id"),
                "pulse_index": pulse.get("pulse_index"),
                "pulse_count": pulse.get("pulse_count"),
                "scheduled_at": pulse.get("scheduled_at"),
                "attempt": pulse.get("attempts"),
            }
        satisfaction = self._claim_will_phase_satisfaction(
            phase=phase,
            pulse=pulse,
            execution_mode=execution_mode,
            cycle_id=cycle_id,
        )
        if satisfaction and satisfaction.get("already_committed"):
            from engines.will_loop_integration import integrate

            return integrate(self, satisfaction["id"])
        self._read_working_memory_inbox(phase, result)
        if satisfaction:
            result["status"] = "satisfied_by_will"
            result["warnings"] = [warning for warning in result["warnings"] if warning != "placeholder_execution"]
            equivalent = satisfaction["result"]
            result["output_summary"] = equivalent["output_summary"]
            result["raw_result"]["world_state"] = equivalent["world_state"]
            result["metrics"].update(equivalent["metrics"])
            self._record_virtual_artifact(
                result, artifact_type="world_state_snapshot",
                artifact_id=satisfaction["evidence"]["source_receipt_id"],
                artifact_table="will_expression_receipts", summary=equivalent["output_summary"],
            )
            result["metrics"].update(
                {
                    "phase_placeholder": 0,
                    "satisfied_by_will": 1,
                    "phase_execution_suppressed": 1,
                    "will_expression_id": satisfaction.get("expression_id"),
                    "will_phase_satisfaction_id": satisfaction.get("id"),
                    "satisfaction_quality": satisfaction.get("quality"),
                }
            )
            result["raw_result"]["will_phase_satisfaction"] = {
                "satisfaction_id": satisfaction.get("id"),
                "expression_id": satisfaction.get("expression_id"),
                "will_name": satisfaction.get("will_name"),
                "capability_key": satisfaction.get("capability_key"),
                "source_ref": satisfaction.get("source_ref"),
                "result_code": satisfaction.get("result_code"),
                "quality": satisfaction.get("quality"),
                "reserved_by_phase_pulse_id": satisfaction.get("reserved_by_phase_pulse_id"),
                "consumed_by_phase_pulse_id": pulse["id"],
            }
        try:
            if not satisfaction and phase.key == "dream":
                result = self._run_dream_phase(result)
            elif not satisfaction and phase.key == "identity":
                result = self._run_identity_phase(result)
            elif not satisfaction and phase.key == "rumination_intro":
                result = self._run_rumination_phase(result, "intro")
            elif not satisfaction and phase.key == "world":
                result = self._run_world_phase(result)
            elif not satisfaction and phase.key == "work":
                result = self._run_work_phase(result)
            elif not satisfaction and phase.key == "hobby":
                result = self._run_hobby_phase(result)
            elif not satisfaction and phase.key == "rumination_extro":
                result = self._run_rumination_phase(result, "extro")
            elif not satisfaction and phase.key == "will":
                result = self._run_will_phase(result)
        except Exception as exc:
            logger.exception(
                "LOOP PHASE FAILED cycle_id=%s phase=%s trigger_source=%s",
                cycle_id,
                phase.key,
                trigger_source,
            )
            failure_policy = self._classify_phase_exception(exc)
            result["status"] = "failed"
            result["warnings"] = [warning for warning in result["warnings"] if warning != "placeholder_execution"]
            result["warnings"].append(f"failure_category_{failure_policy['category']}")
            result["errors"].append(f"{exc.__class__.__name__}: {exc}")
            result["output_summary"] = f"Fase {phase.label} falhou e sera reavaliada pelo loop."
            result["metrics"]["phase_placeholder"] = 0
            result["metrics"]["phase_exception"] = 1
            result["metrics"]["failure_recoverable"] = 1 if failure_policy.get("recoverable") else 0
            result["metrics"]["failure_category"] = failure_policy["category"]
            result["metrics"]["failure_severity"] = failure_policy["severity"]
            result["raw_result"]["exception"] = {
                "type": exc.__class__.__name__,
                "message": str(exc),
                "traceback": traceback.format_exc(limit=12),
            }
            result["raw_result"]["failure_policy"] = failure_policy

        self._finalize_phase_result_timing(result)

        consecutive_failures = 0
        if result["status"] == "failed":
            if result.get("source_empty_reason") == {"code": "world_source_unavailable"}:
                previous_failures, history_was_read = self._phase_failure_history(phase.key)
                if history_was_read:
                    # The retry policy examined another phase event whose
                    # privacy and lineage may be unknown. Do not claim an
                    # empty, complete input set for this result.
                    result["source_refs"] = None
                    result["source_empty_reason"] = None
                    result["source_refs_complete"] = 0
                    result["source_privacy_uncertain"] = 1
            else:
                previous_failures = self._count_consecutive_phase_failures(phase.key)
            consecutive_failures = previous_failures + 1
            retry_policy = self._get_phase_retry_policy(phase.key)
            result["metrics"]["consecutive_failures"] = consecutive_failures
            result["metrics"]["retry_limit"] = retry_policy["retry_limit"]
            result["metrics"]["retry_cooldown_minutes"] = retry_policy["cooldown_minutes"]
            result["raw_result"]["retry_policy"] = retry_policy
            if consecutive_failures >= CONSECUTIVE_FAILURE_ALERT_THRESHOLD:
                result["warnings"].append(f"consecutive_failures_{consecutive_failures}")
                result["output_summary"] = (
                    f"Fase {phase.label} falhou {consecutive_failures} vezes consecutivas. "
                    "Intervencao tecnica recomendada."
                )

        if satisfaction:
            from engines.will_phase_arbitration import WillPhaseArbitration

            WillPhaseArbitration(self.db).commit_for_phase(
                satisfaction["id"], phase_pulse_id=pulse["id"],
                save_result=lambda connection: self._save_phase_result(
                    result, connection=connection, commit=False, register_post_commit=False),
            )
            from engines.will_loop_integration import integrate

            return integrate(self, satisfaction["id"])
        else:
            phase_result_id = self._save_phase_result(result)
            self._finish_phase_pulse(pulse, result, phase_result_id)
        normal_post_commit = result["status"] != "failed" and hasattr(self.db, "working_memory_transaction")
        failure_post_commit = result["status"] == "failed" and hasattr(self.db, "working_memory_transaction")
        if normal_post_commit:
            from engines.loop_post_commit_integration import integrate

            try:
                result = integrate(self, phase_result_id)
            except Exception as exc:
                logger.warning("LOOP POST-COMMIT pending phase_result_id=%s error_type=%s",
                               phase_result_id, type(exc).__name__)
                result["metrics"]["post_commit_integration_pending"] = 1
        elif failure_post_commit:
            from engines.loop_failure_post_commit_integration import integrate as integrate_failure
            try:
                result = integrate_failure(self, phase_result_id)
            except Exception as exc:
                logger.warning("LOOP FAILURE POST-COMMIT pending phase_result_id=%s error_type=%s",
                               phase_result_id, type(exc).__name__)
                result["metrics"]["failure_post_commit_integration_pending"] = 1
        else:
            payloads_changed = self._observe_phase_for_working_memory(phase_result_id, phase, result) is not None
            broadcast_id = self._broadcast_working_memory_to_next_phase(phase, result)
            if broadcast_id or result["metrics"].get("working_memory_broadcast_error"):
                payloads_changed = True
        if result["status"] == "failed" and not failure_post_commit:
            fragment_id = self._feed_loop_failure_to_rumination(
                phase_result_id=phase_result_id,
                phase=phase,
                result=result,
                consecutive_failures=consecutive_failures,
            )
            if fragment_id:
                result["metrics"]["failure_rumination_fragment_id"] = fragment_id
                result["raw_result"]["failure_rumination_fragment_id"] = fragment_id
                payloads_changed = True
        if not normal_post_commit and not failure_post_commit and payloads_changed:
            self._update_phase_result_payloads(phase_result_id, result)
        if not normal_post_commit and not failure_post_commit:
            self._insert_event(
                cycle_id=cycle_id,
                phase=phase.key,
                status="failed" if result["status"] == "failed" else "completed",
                trigger_name=phase.trigger_name,
                trigger_source=trigger_source,
                execution_mode=execution_mode,
                input_summary=result["input_summary"],
                output_summary=result["output_summary"],
                duration_seconds=result["duration_ms"] / 1000.0,
                phase_result_id=phase_result_id,
                warnings=result["warnings"],
                errors=result["errors"],
                metrics=result["metrics"],
            )

        logger.info(
            "LOOP PHASE RESULT cycle_id=%s phase=%s status=%s duration_ms=%s artifact_count=%s warning_count=%s error_count=%s",
            cycle_id,
            phase.key,
            result["status"],
            result["duration_ms"],
            len(result["artifacts_created"]),
            len(result["warnings"]),
            len(result["errors"]),
        )
        logger.info(
            "LOOP PHASE END cycle_id=%s phase=%s next_phase_pending=%s",
            cycle_id,
            phase.key,
            True,
        )

        should_alert_failure = (
            result["status"] == "failed"
            and consecutive_failures == CONSECUTIVE_FAILURE_ALERT_THRESHOLD
        )

        if notify_admin or should_alert_failure:
            if not self._telegram_phase_notifications_enabled():
                logger.info(
                    "LOOP NOTIFY skipped: instance=%s phase=%s telegram_phase_notifications_enabled=0",
                    self.agent_instance,
                    result["phase"],
                )
            else:
                self._notify_admin(result)
                if result["phase"] == "world" and result["status"] not in {"failed", "satisfied_by_will"}:
                    self._notify_admin_knowledge_journal(result)
                if result["phase"] == "hobby" and result["status"] not in {"failed", "satisfied_by_will"}:
                    self._notify_admin_hobby_art(result)

        return result

    def _write_cycle_diary(self, cycle_id: str) -> Optional[Dict]:
        if not cycle_id:
            return None
        try:
            from agent_diary import write_agent_daily_diary

            result = write_agent_daily_diary(
                self.db,
                cycle_id=cycle_id,
                user_id=self.admin_user_id,
                agent_instance=self.agent_instance,
            )
            logger.info(
                "LOOP DIARY instance=%s cycle_id=%s session_path=%s timeline_events_added=%s",
                self.agent_instance,
                cycle_id,
                result.get("session_path"),
                result.get("timeline_events_added"),
            )
            return result
        except Exception as exc:
            logger.warning(
                "LOOP DIARY failed instance=%s cycle_id=%s error=%s",
                self.agent_instance,
                cycle_id,
                exc,
            )
            return None

    def _claim_will_phase_satisfaction(
        self,
        *,
        phase: LoopPhase,
        pulse: Optional[Dict[str, Any]],
        execution_mode: str,
        cycle_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Claim one confirmed WILL result for an eligible automatic pulse."""
        if not pulse or execution_mode != "automatic":
            return None
        try:
            from engines.will_phase_arbitration import WillPhaseArbitration

            return WillPhaseArbitration(self.db).claim_for_phase(
                agent_instance=self.agent_instance,
                cycle_id=cycle_id,
                phase=phase.key,
                phase_pulse_id=int(pulse.get("id") or 0),
                user_id=self.admin_user_id,
                execution_mode=execution_mode,
            )
        except Exception as exc:
            logger.warning(
                "LOOP WILL phase arbitration failed cycle_id=%s phase=%s error=%s",
                cycle_id,
                phase.key,
                exc,
            )
            raise

    def sync_loop(self, trigger_source: str = "scheduled_trigger", notify_admin: bool = False) -> Dict:
        self._ensure_phase_config()
        from engines.will_loop_integration import recover
        from engines.loop_post_commit_integration import recover as recover_post_commit
        from engines.loop_failure_post_commit_integration import recover as recover_failure_post_commit
        from engines.availability_loop_integration import recover_due as recover_availability

        self.reconcile_closed_phase_pulses()
        recover(self)
        recover_post_commit(self)
        recover_failure_post_commit(self)
        availability_recovery = recover_availability(self)
        window = self._phase_window_for()
        target_phase = window["phase"]
        next_phase = window["next_phase"]
        cycle_id = window["cycle_id"]
        phase_started_at = window["phase_started_at"]
        phase_deadline_at = window["phase_deadline_at"]

        state_row = self._get_state_row()
        cursor = self.db.conn.cursor()

        if not state_row:
            cursor.execute(
                """
                INSERT INTO consciousness_loop_state (
                    agent_instance, status, cycle_id, loop_mode, current_phase, next_phase,
                    phase_started_at, phase_deadline_at, last_completed_phase, updated_at, notes
                ) VALUES (?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.agent_instance,
                    cycle_id,
                    DEFAULT_LOOP_MODE,
                    target_phase.key,
                    next_phase.key,
                    phase_started_at.isoformat(),
                    phase_deadline_at.isoformat(),
                    None,
                    self._now().isoformat(),
                    "Loop inicializado automaticamente.",
                ),
            )
            self.db.conn.commit()
            self._insert_event(
                cycle_id=cycle_id,
                phase=target_phase.key,
                status="started",
                trigger_name="loop_bootstrap",
                trigger_source=trigger_source,
                execution_mode="automatic",
                input_summary="estado inicial do loop",
                output_summary=f"fase inicial definida em {target_phase.key}",
            )
            self._ensure_phase_pulse_agenda(
                cycle_id=cycle_id,
                phase=target_phase,
                phase_started_at=phase_started_at,
                phase_deadline_at=phase_deadline_at,
            )
            due_pulse = self._get_due_phase_pulse(cycle_id=cycle_id, phase=target_phase)
            phase_result = self.execute_phase(
                target_phase.key,
                cycle_id,
                trigger_source=trigger_source,
                execution_mode="automatic",
                notify_admin=notify_admin,
                pulse=due_pulse,
            )
            return {
                "success": True,
                "action": "initialized",
                "cycle_id": cycle_id,
                "current_phase": target_phase.key,
                "next_phase": next_phase.key,
                "phase_result": phase_result,
                "availability_recovery": availability_recovery,
            }

        state = dict(state_row)
        action = "noop"
        phase_result = None
        diary_result = None

        if state["current_phase"] != target_phase.key or state["cycle_id"] != cycle_id:
            previous_phase = state["current_phase"]
            previous_cycle_id = state["cycle_id"]
            # Saneamento (criterio #5 da Fase IV.0): pulsos pending/failed da fase
            # anterior viram skipped quando a janela fecha, para nao acumular stalled.
            self._skip_stale_phase_pulses(cycle_id=previous_cycle_id, phase_key=previous_phase)
            cycle_completed = target_phase.key == "dream" and previous_phase in {"will", "scholar"}
            cursor.execute(
                """
                UPDATE consciousness_loop_state
                SET status = 'running',
                    cycle_id = ?,
                    loop_mode = ?,
                    current_phase = ?,
                    next_phase = ?,
                    phase_started_at = ?,
                    phase_deadline_at = ?,
                    last_completed_phase = ?,
                    last_cycle_completed_at = CASE
                        WHEN ? = 'dream' AND (current_phase = 'will' OR current_phase = 'scholar') THEN ?
                        ELSE last_cycle_completed_at
                    END,
                    updated_at = ?,
                    notes = ?
                WHERE agent_instance = ?
                """,
                (
                    cycle_id,
                    DEFAULT_LOOP_MODE,
                    target_phase.key,
                    next_phase.key,
                    phase_started_at.isoformat(),
                    phase_deadline_at.isoformat(),
                    previous_phase,
                    target_phase.key,
                    self._now().isoformat(),
                    self._now().isoformat(),
                    f"Metabolismo psíquico: integrando {previous_phase} e iniciando transição para {target_phase.key}.",
                    self.agent_instance,
                ),
            )
            self.db.conn.commit()
            if cycle_completed:
                diary_result = self._write_cycle_diary(previous_cycle_id)
            self._insert_event(
                cycle_id=cycle_id,
                phase=target_phase.key,
                status="started",
                trigger_name="loop_phase_transition",
                trigger_source=trigger_source,
                execution_mode="automatic",
                input_summary=f"metabolização de fase: {previous_phase} -> {target_phase.key}",
                output_summary=f"fase atual sincronizada para {target_phase.key}",
            )
            self._ensure_phase_pulse_agenda(
                cycle_id=cycle_id,
                phase=target_phase,
                phase_started_at=phase_started_at,
                phase_deadline_at=phase_deadline_at,
            )
            due_pulse = self._get_due_phase_pulse(cycle_id=cycle_id, phase=target_phase)
            phase_result = self.execute_phase(
                target_phase.key,
                cycle_id,
                trigger_source=trigger_source,
                execution_mode="automatic",
                notify_admin=notify_admin,
                pulse=due_pulse,
            )
            action = "phase_transition"
        else:
            cursor.execute(
                """
                UPDATE consciousness_loop_state
                SET updated_at = ?, phase_deadline_at = ?, next_phase = ?
                WHERE agent_instance = ?
                """,
                (
                    self._now().isoformat(),
                    phase_deadline_at.isoformat(),
                    next_phase.key,
                    self.agent_instance,
                ),
            )
            self.db.conn.commit()
            self._ensure_phase_pulse_agenda(
                cycle_id=cycle_id,
                phase=target_phase,
                phase_started_at=phase_started_at,
                phase_deadline_at=phase_deadline_at,
            )
            due_pulse = self._get_due_phase_pulse(cycle_id=cycle_id, phase=target_phase)
            if due_pulse:
                pulse_attempts = int(due_pulse.get("attempts") or 0)
                is_retry = due_pulse.get("status") == "failed" or pulse_attempts > 0
                notify_this_execution = notify_admin and pulse_attempts == 0
                execution_mode = "automatic_retry" if is_retry else "automatic"
                phase_result = self.execute_phase(
                    target_phase.key,
                    cycle_id,
                    trigger_source=trigger_source,
                    execution_mode=execution_mode,
                    notify_admin=notify_this_execution,
                    pulse=due_pulse,
                )
                action = "phase_pulse_retry" if is_retry else "phase_pulse_due"

        return {
            "success": True,
            "action": action,
            "cycle_id": cycle_id,
            "current_phase": target_phase.key,
            "next_phase": next_phase.key,
            "phase_result": phase_result,
            "diary_result": diary_result,
            "availability_recovery": availability_recovery,
        }

    def execute_current_phase(self, trigger_source: str = "manual_admin_trigger", notify_admin: bool = False) -> Dict:
        state_row = self._get_state_row()
        if not state_row:
            return self.sync_loop(trigger_source=trigger_source, notify_admin=notify_admin)

        state = dict(state_row)
        if state["current_phase"] in RETIRED_PHASE_KEYS:
            # A0: the persisted state may still point at a phase retired from the
            # Core cycle. Realign to the phase active now: the transition runs
            # that phase once, so nothing is executed twice and nothing is refused.
            logger.info(
                "LOOP CURRENT PHASE RETIRED phase=%s resync trigger_source=%s",
                state["current_phase"], trigger_source,
            )
            return self.sync_loop(trigger_source=trigger_source, notify_admin=notify_admin)
        return self.execute_phase(
            state["current_phase"],
            state["cycle_id"],
            trigger_source=trigger_source,
            execution_mode="manual",
            notify_admin=notify_admin,
        )

    def get_state(self) -> Dict:
        self._ensure_phase_config()
        state_row = self._get_state_row()
        if not state_row:
            bootstrap = self.sync_loop(trigger_source="consciousness_loop")
            state_row = self._get_state_row()
            if not state_row:
                return bootstrap

        state = dict(state_row)
        window = self._phase_window_for()
        return {
            "agent_instance": state["agent_instance"],
            "status": state["status"],
            "cycle_id": state["cycle_id"],
            "loop_mode": state["loop_mode"],
            "current_phase": state["current_phase"],
            "current_phase_label": LEGACY_PHASE_BY_KEY.get(state["current_phase"], PHASES[0]).label,
            "next_phase": state["next_phase"],
            "next_phase_label": LEGACY_PHASE_BY_KEY.get(state["next_phase"], PHASES[0]).label if state.get("next_phase") else None,
            "phase_started_at": state["phase_started_at"],
            "phase_deadline_at": state["phase_deadline_at"],
            "last_completed_phase": state["last_completed_phase"],
            "last_cycle_completed_at": state["last_cycle_completed_at"],
            "updated_at": state["updated_at"],
            "notes": state["notes"],
            "timezone": str(LOOP_TIMEZONE),
            "recommended_clock_phase": window["phase"].key,
        }

    def get_recent_events(self, limit: int = 30) -> List[Dict]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT *
            FROM consciousness_loop_events
            WHERE agent_instance = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (self.agent_instance, limit),
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_recent_phase_results(self, limit: int = 20) -> List[Dict]:
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT *
            FROM consciousness_loop_phase_results
            WHERE agent_instance = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (self.agent_instance, limit),
        )
        return [self._decorate_phase_result(dict(row)) for row in cursor.fetchall()]

    def _decode_json_list(self, raw_value: Optional[str]) -> List:
        if not raw_value:
            return []
        try:
            value = json.loads(raw_value)
            return value if isinstance(value, list) else []
        except Exception:
            return []

    def _decode_json_dict(self, raw_value: Optional[str]) -> Dict:
        if not raw_value:
            return {}
        try:
            value = json.loads(raw_value)
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def _decorate_phase_result(self, row: Dict) -> Dict:
        metrics = self._decode_json_dict(row.get("metrics_json"))
        warnings = self._decode_json_list(row.get("warnings_json"))
        errors = self._decode_json_list(row.get("errors_json"))
        raw_result = self._decode_json_dict(row.get("raw_result_json"))
        row["metrics"] = metrics
        row["warnings"] = warnings
        row["errors"] = errors
        row["executive_summary"] = self._build_phase_executive_summary(row, metrics, warnings, errors, raw_result)
        return row

    def _build_phase_executive_summary(
        self,
        row: Dict,
        metrics: Dict,
        warnings: List,
        errors: List,
        raw_result: Dict,
    ) -> Dict[str, Any]:
        phase = row.get("phase") or "unknown"
        status = row.get("status") or "unknown"
        signals: List[str] = []
        headline = row.get("output_summary") or "No summary recorded."

        if status == "failed":
            failure_policy = raw_result.get("failure_policy") or {}
            retry_policy = raw_result.get("retry_policy") or {}
            category = failure_policy.get("category") or metrics.get("failure_category") or "unknown"
            recoverable = failure_policy.get("recoverable")
            headline = (
                f"{phase} failed as {category}. "
                f"{'Retry is allowed' if recoverable is not False else 'Retry is blocked until repair'}."
            )
            signals.extend(
                [
                    f"Category: {category}",
                    f"Consecutive failures: {metrics.get('consecutive_failures', 1)}",
                    f"Retry limit: {retry_policy.get('retry_limit', metrics.get('retry_limit', '-'))}",
                    f"Cooldown: {retry_policy.get('cooldown_minutes', metrics.get('retry_cooldown_minutes', '-'))} min",
                ]
            )
            if metrics.get("failure_rumination_fragment_id"):
                signals.append(f"Rumination fragment: {metrics.get('failure_rumination_fragment_id')}")
        elif phase in {"rumination_intro", "rumination_extro"}:
            insights_delta = int(metrics.get("insights_delta") or 0)
            delivered_id = int(metrics.get("delivered_insight_id") or 0)
            delivered_delta = int(metrics.get("insights_delivered_delta") or 0)
            ready = int(metrics.get("insights_ready") or 0)
            tensions_ready = int(metrics.get("tensions_ready") or 0)
            if delivered_id:
                headline = f"Rumination delivered insight {delivered_id} and relieved expressive pressure."
            elif insights_delta:
                headline = f"Rumination crystallized {insights_delta} new insight(s); delivery is still pending."
            elif ready:
                headline = f"Rumination has {ready} ready insight(s), but delivery was deferred."
            else:
                headline = "Rumination processed material without producing a new deliverable insight."
            signals.extend(
                [
                    f"New insights: {insights_delta}",
                    f"Delivered: {delivered_delta}",
                    f"Ready insights: {ready}",
                    f"Ready tensions: {tensions_ready}",
                ]
            )
            relief_state = ((raw_result.get("rumination") or {}).get("delivery_relief_state") or {})
            if relief_state:
                signals.append(f"Express pressure after relief: {relief_state.get('expressar_pressure', '-')}")
        elif phase == "will":
            dominant = metrics.get("dominant_will") or (raw_result.get("will_result") or {}).get("dominant_will")
            signals.extend(
                [
                    f"Saber pressure: {metrics.get('saber_pressure', '-')}",
                    f"Relational pressure: {metrics.get('relacionar_pressure', '-')}",
                    f"Express pressure: {metrics.get('expressar_pressure', '-')}",
                ]
            )
            if dominant:
                headline = f"Will oriented the organism toward {dominant}."
        elif phase == "dream":
            delivered = int(metrics.get("dream_deliveries") or 0)
            fragments = int(metrics.get("dream_rumination_fragments_delta") or 0)
            signals.extend([f"Dreams delivered: {delivered}", f"Rumination fragments: {fragments}"])
            if delivered:
                headline = "Dream was generated, metabolized, and delivered to the admin."
        elif phase == "hobby":
            generated = int(metrics.get("art_generated") or 0)
            signals.append(f"Art generated: {generated}")
            if generated:
                headline = "Art produced a visible expressive artifact."
        elif phase == "work":
            for key in ("briefs_created", "tickets_created", "artifacts_created_count"):
                if key in metrics:
                    signals.append(f"{key.replace('_', ' ').title()}: {metrics.get(key)}")

        if warnings:
            signals.append(f"Warnings: {len(warnings)}")
        if errors:
            signals.append(f"Errors: {len(errors)}")

        return {
            "headline": headline,
            "status": status,
            "signals": signals[:8],
            "needs_attention": bool(errors or status == "failed" or any("delivery_error" in str(item) for item in warnings)),
        }

    def get_phase_config(self) -> List[Dict]:
        self._ensure_phase_config()
        cursor = self.db.conn.cursor()
        cursor.execute(
            """
            SELECT phase, enabled, order_index, default_duration_minutes, retry_limit, cooldown_minutes, pulse_count, updated_at
            FROM consciousness_phase_config
            ORDER BY order_index ASC
            """
        )
        # Linhas de fases aposentadas (A0) ficam no banco, mas fora do painel/config.
        return [dict(row) for row in cursor.fetchall() if row["phase"] in PHASE_BY_KEY]
