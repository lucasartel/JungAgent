"""
test_loop_failure_policy.py — Testa a failure/retry policy do consciousness_loop.py.

Circuitos cobertos:
  - _get_phase_retry_policy: valores padrao, valores do DB, valores invalidos,
    garantia de max(0, ...) para retry_limit e cooldown_minutes
  - DEFAULT_PHASE_RETRY_LIMIT e DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES presentes
  - max_attempts = 1 + retry_limit
  - PHASES lista: 8 fases na ordem correta, chaves unicas
  - FATAL_EXCEPTION_TYPES: contem os tipos esperados
  - _classify_phase_exception: fatal vs recoverable
"""
from __future__ import annotations

import sqlite3
import sys
import threading
import types
import importlib.util
import json
from pathlib import Path
from typing import Any, Dict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from engines.working_memory import WorkingMemoryEngine
from consciousness_loop import (
    ConsciousnessLoopManager,
    DEFAULT_PHASE_RETRY_LIMIT,
    DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES,
    MAX_PHASE_PULSE_COUNT,
    PHASES,
    PHASE_BY_KEY,
    FATAL_EXCEPTION_TYPES,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_working_memory_mixin():
    path = Path(__file__).resolve().parents[1] / "core" / "db" / "working_memory.py"
    spec = importlib.util.spec_from_file_location("working_memory_loop_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.WorkingMemoryDatabaseMixin


WorkingMemoryDatabaseMixin = _load_working_memory_mixin()


def _insert_phase_config(conn: sqlite3.Connection, phase: str, retry_limit: Any, cooldown_minutes: Any) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO consciousness_phase_config
            (phase, enabled, order_index, default_duration_minutes, retry_limit, cooldown_minutes)
        VALUES (?, 1, 1, 60, ?, ?)
        """,
        (phase, retry_limit, cooldown_minutes),
    )
    conn.commit()


class _LoopWorkingMemoryDB(WorkingMemoryDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._lock = threading.RLock()
        self._init_working_memory_schema()


@pytest.fixture
def manager(loop_db):
    return ConsciousnessLoopManager(loop_db)


# ---------------------------------------------------------------------------
# 1. Constantes
# ---------------------------------------------------------------------------

class TestDefaults:
    def test_default_retry_limit(self):
        assert DEFAULT_PHASE_RETRY_LIMIT == 2

    def test_default_cooldown_minutes(self):
        assert DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES == 10

    def test_defaults_are_non_negative(self):
        assert DEFAULT_PHASE_RETRY_LIMIT >= 0
        assert DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES >= 0


# ---------------------------------------------------------------------------
# 2. _get_phase_retry_policy — sem linha no DB (usa defaults)
# ---------------------------------------------------------------------------

class TestRetryPolicyDefaults:
    def test_unknown_phase_returns_defaults(self, manager):
        policy = manager._get_phase_retry_policy("nonexistent_phase")
        assert policy["retry_limit"] == DEFAULT_PHASE_RETRY_LIMIT
        assert policy["cooldown_minutes"] == DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES

    def test_max_attempts_is_one_plus_retry_limit_defaults(self, manager):
        policy = manager._get_phase_retry_policy("nonexistent_phase")
        assert policy["max_attempts"] == 1 + DEFAULT_PHASE_RETRY_LIMIT

    def test_policy_keys_present(self, manager):
        policy = manager._get_phase_retry_policy("nonexistent_phase")
        assert "retry_limit" in policy
        assert "cooldown_minutes" in policy
        assert "max_attempts" in policy


# ---------------------------------------------------------------------------
# 3. _get_phase_retry_policy — linha no DB com valores validos
# ---------------------------------------------------------------------------

class TestRetryPolicyFromDB:
    def test_custom_retry_limit_from_db(self, manager, loop_db):
        _insert_phase_config(loop_db.conn, "dream", 5, 30)
        policy = manager._get_phase_retry_policy("dream")
        assert policy["retry_limit"] == 5
        assert policy["cooldown_minutes"] == 30
        assert policy["max_attempts"] == 6

    def test_zero_values_from_db(self, manager, loop_db):
        _insert_phase_config(loop_db.conn, "identity", 0, 0)
        policy = manager._get_phase_retry_policy("identity")
        assert policy["retry_limit"] == 0
        assert policy["cooldown_minutes"] == 0
        assert policy["max_attempts"] == 1

    def test_large_values_from_db(self, manager, loop_db):
        _insert_phase_config(loop_db.conn, "will", 99, 1440)
        policy = manager._get_phase_retry_policy("will")
        assert policy["retry_limit"] == 99
        assert policy["cooldown_minutes"] == 1440


class TestPhasePulses:
    def test_default_pulse_count_is_one(self, manager):
        config = manager.get_phase_config()

        assert config
        assert all(int(item["pulse_count"]) == 1 for item in config)

    def test_pulse_schedule_distributes_inside_phase_window(self, manager):
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 2, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 2, 2, 0, tzinfo=tz)

        scheduled = manager._pulse_schedule_times(start, deadline, 3)

        assert [item.strftime("%H:%M") for item in scheduled] == ["00:00", "00:40", "01:20"]
        assert manager._pulse_schedule_times(start, deadline, 1) == [start]

    def test_pulse_count_is_clamped_to_safe_limit(self, manager, loop_db):
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 99 WHERE phase = 'dream'")
        loop_db.conn.commit()

        assert manager._get_phase_pulse_count("dream") == MAX_PHASE_PULSE_COUNT

    def test_update_phase_pulse_count_clamps_to_safe_limit(self, manager, loop_db):
        result = manager.update_phase_pulse_count("dream", 99)

        assert result["pulse_count"] == MAX_PHASE_PULSE_COUNT
        row = loop_db.conn.execute(
            "SELECT pulse_count FROM consciousness_phase_config WHERE phase = 'dream'"
        ).fetchone()
        assert row["pulse_count"] == MAX_PHASE_PULSE_COUNT

    def test_update_phase_pulse_count_rejects_unknown_phase(self, manager):
        with pytest.raises(ValueError, match="invalid_phase"):
            manager.update_phase_pulse_count("new_phase", 2)

    def test_agenda_records_all_configured_pulses(self, manager, loop_db):
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 2, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 2, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 3 WHERE phase = 'dream'")
        loop_db.conn.commit()

        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-02",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )

        assert [row["pulse_index"] for row in rows] == [1, 2, 3]
        assert all(row["pulse_count"] == 3 for row in rows)
        assert rows[0]["status"] == "pending"

    def test_failed_pulse_retry_does_not_consume_future_due_pulse(self, manager, loop_db, monkeypatch):
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 2, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 2, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 2, cooldown_minutes = 90 WHERE phase = 'dream'")
        loop_db.conn.commit()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-02",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        loop_db.conn.execute(
            """
            UPDATE consciousness_phase_pulses
            SET status = 'failed', attempts = 1, executed_at = ?
            WHERE id = ?
            """,
            (start.isoformat(), rows[0]["id"]),
        )
        loop_db.conn.commit()
        monkeypatch.setattr(manager, "_now", lambda: start + timedelta(hours=1))

        due = manager._get_due_phase_pulse(cycle_id="2026-07-02", phase=PHASE_BY_KEY["dream"])

        assert due["pulse_index"] == 2

    def test_execute_phase_records_pulse_metadata(self, loop_db, monkeypatch):
        db = _LoopWorkingMemoryDB(loop_db.conn)
        manager = ConsciousnessLoopManager(db)
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 2, 3, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 2, 19, 0, tzinfo=tz)
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-02",
            phase=PHASE_BY_KEY["rumination_intro"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        monkeypatch.setattr(manager, "_run_rumination_phase", lambda result, mode: result)

        result = manager.execute_phase(
            "rumination_intro",
            "2026-07-02",
            trigger_source="pytest",
            execution_mode="automatic",
            pulse=rows[0],
        )

        assert result["metrics"]["pulse_index"] == 1
        assert result["metrics"]["pulse_count"] == 1
        assert result["raw_result"]["phase_pulse"]["id"] == rows[0]["id"]
        pulse_row = loop_db.conn.execute(
            "SELECT status, phase_result_id FROM consciousness_phase_pulses WHERE id = ?",
            (rows[0]["id"],),
        ).fetchone()
        assert pulse_row["status"] == "completed"
        assert pulse_row["phase_result_id"] is not None

    def test_reconcile_phase_pulses_repairs_running_rows_from_phase_result(self, manager, loop_db):
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 3, 2, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 3, 3, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 2 WHERE phase = 'identity'")
        loop_db.conn.commit()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-03",
            phase=PHASE_BY_KEY["identity"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        pulse = rows[0]
        completed_at = "2026-07-03T02:02:50-03:00"
        loop_db.conn.execute(
            """
            UPDATE consciousness_phase_pulses
            SET status = 'running', attempts = 1
            WHERE id = ?
            """,
            (pulse["id"],),
        )
        cursor = loop_db.conn.execute(
            """
            INSERT INTO consciousness_loop_phase_results (
                cycle_id, agent_instance, phase, trigger_name, trigger_source,
                started_at, completed_at, duration_ms, status,
                input_summary, output_summary, artifacts_created_json,
                warnings_json, errors_json, metrics_json, raw_result_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "2026-07-03",
                manager.agent_instance,
                "identity",
                "identity_phase",
                "scheduled_trigger",
                "2026-07-03T02:00:48-03:00",
                completed_at,
                122000,
                "success",
                "",
                "Identidade sincronizada.",
                "[]",
                "[]",
                "[]",
                json.dumps(
                    {
                        "pulse_id": pulse["id"],
                        "pulse_index": pulse["pulse_index"],
                        "pulse_count": pulse["pulse_count"],
                    }
                ),
                "{}",
            ),
        )
        phase_result_id = cursor.lastrowid
        loop_db.conn.commit()

        result = manager.reconcile_phase_pulses(cycle_id="2026-07-03", phase_key="identity")

        assert result["repaired_count"] == 1
        pulse_row = loop_db.conn.execute(
            "SELECT status, executed_at, phase_result_id FROM consciousness_phase_pulses WHERE id = ?",
            (pulse["id"],),
        ).fetchone()
        assert pulse_row["status"] == "completed"
        assert pulse_row["executed_at"] == completed_at
        assert pulse_row["phase_result_id"] == phase_result_id

    def test_skip_stale_phase_pulses_marks_pending_as_skipped(self, manager, loop_db):
        """Criterio #5: pulsos pending da fase anterior viram skipped na transicao."""
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 4, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 3 WHERE phase = 'dream'")
        loop_db.conn.commit()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        # Nenhum pulso rodou ainda: todos os 3 estao pending
        assert len(rows) == 3
        assert all(row["status"] == "pending" for row in rows)

        result = manager._skip_stale_phase_pulses(cycle_id="2026-07-04", phase_key="dream")

        assert result["skipped_count"] == 3
        statuses = [
            dict(row)["status"]
            for row in loop_db.conn.execute(
                "SELECT status FROM consciousness_phase_pulses WHERE cycle_id = ? AND phase = ?",
                ("2026-07-04", "dream"),
            ).fetchall()
        ]
        assert all(s == "skipped" for s in statuses)

    def test_skip_stale_phase_pulses_marks_failed_as_skipped(self, manager, loop_db):
        """Pulsos failed (com cooldown pendente) tambem viram skipped quando a janela fecha."""
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 4, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 2 WHERE phase = 'dream'")
        loop_db.conn.commit()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        loop_db.conn.execute(
            "UPDATE consciousness_phase_pulses SET status = 'failed', attempts = 1 WHERE id = ?",
            (rows[0]["id"],),
        )
        loop_db.conn.commit()

        result = manager._skip_stale_phase_pulses(cycle_id="2026-07-04", phase_key="dream")

        # 1 failed + 1 pending = 2 skipped
        assert result["skipped_count"] == 2

    def test_skip_stale_phase_pulses_preserves_completed_and_running(self, manager, loop_db):
        """Saneamento nao toca pulsos ja finalizados (completed/running/exhausted)."""
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 4, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 3 WHERE phase = 'dream'")
        loop_db.conn.commit()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        loop_db.conn.execute(
            "UPDATE consciousness_phase_pulses SET status = 'completed', phase_result_id = 100 WHERE id = ?",
            (rows[0]["id"],),
        )
        loop_db.conn.execute(
            "UPDATE consciousness_phase_pulses SET status = 'running', attempts = 1 WHERE id = ?",
            (rows[1]["id"],),
        )
        loop_db.conn.execute(
            "UPDATE consciousness_phase_pulses SET status = 'exhausted' WHERE id = ?",
            (rows[2]["id"],),
        )
        loop_db.conn.commit()

        result = manager._skip_stale_phase_pulses(cycle_id="2026-07-04", phase_key="dream")

        # Nenhum pending/failed restante -> 0 skipped, completed/running/exhausted preservados
        assert result["skipped_count"] == 0
        statuses = [
            dict(row)["status"]
            for row in loop_db.conn.execute(
                "SELECT status FROM consciousness_phase_pulses WHERE cycle_id = ? AND phase = ? ORDER BY pulse_index",
                ("2026-07-04", "dream"),
            ).fetchall()
        ]
        assert statuses == ["completed", "running", "exhausted"]

    def test_skip_stale_phase_pulses_scoped_to_phase(self, manager, loop_db):
        """Saneamento de uma fase nao afeta pulsos de outra fase no mesmo ciclo."""
        tz = ZoneInfo("America/Sao_Paulo")
        dream_start = datetime(2026, 7, 4, 0, 0, tzinfo=tz)
        dream_deadline = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        identity_start = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        identity_deadline = datetime(2026, 7, 4, 3, 0, tzinfo=tz)
        manager._ensure_phase_config()
        manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=dream_start,
            phase_deadline_at=dream_deadline,
        )
        manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04",
            phase=PHASE_BY_KEY["identity"],
            phase_started_at=identity_start,
            phase_deadline_at=identity_deadline,
        )

        manager._skip_stale_phase_pulses(cycle_id="2026-07-04", phase_key="dream")

        dream_status = dict(
            loop_db.conn.execute(
                "SELECT status FROM consciousness_phase_pulses WHERE cycle_id = ? AND phase = 'dream'",
                ("2026-07-04",),
            ).fetchone()
        )
        identity_status = dict(
            loop_db.conn.execute(
                "SELECT status FROM consciousness_phase_pulses WHERE cycle_id = ? AND phase = 'identity'",
                ("2026-07-04",),
            ).fetchone()
        )
        assert dream_status["status"] == "skipped"
        assert identity_status["status"] == "pending"

    def test_get_due_phase_pulse_returns_none_after_skip(self, manager, loop_db):
        """Apos saneamento, _get_due_phase_pulse nao retorna o pulso skipped."""
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 4, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 2 WHERE phase = 'dream'")
        loop_db.conn.commit()
        manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04",
            phase=PHASE_BY_KEY["dream"],
            phase_started_at=start,
            phase_deadline_at=deadline,
        )
        manager._skip_stale_phase_pulses(cycle_id="2026-07-04", phase_key="dream")

        # Mesmo com scheduled_at no passado, nenhum pulso devido (todos skipped)
        monkeypatch_now = start + timedelta(hours=1)
        manager._now = lambda: monkeypatch_now
        due = manager._get_due_phase_pulse(cycle_id="2026-07-04", phase=PHASE_BY_KEY["dream"])

        assert due is None

    def test_closed_windows_terminalize_pending_running_and_exhausted_pulses(self, manager, loop_db):
        tz = ZoneInfo("America/Sao_Paulo")
        start = datetime(2026, 7, 4, 0, 0, tzinfo=tz)
        deadline = datetime(2026, 7, 4, 2, 0, tzinfo=tz)
        manager._ensure_phase_config()
        loop_db.conn.execute("UPDATE consciousness_phase_config SET pulse_count = 3 WHERE phase = 'dream'")
        loop_db.conn.commit()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04", phase=PHASE_BY_KEY["dream"],
            phase_started_at=start, phase_deadline_at=deadline,
        )
        loop_db.conn.execute("UPDATE consciousness_phase_pulses SET status = 'running', attempts = 1 WHERE id = ?", (rows[1]["id"],))
        loop_db.conn.execute("UPDATE consciousness_phase_pulses SET status = 'failed', attempts = 3 WHERE id = ?", (rows[2]["id"],))
        loop_db.conn.commit()
        outcome = manager.reconcile_closed_phase_pulses(now=deadline + timedelta(minutes=1))
        assert outcome == {"repaired": 0, "skipped": 1, "interrupted": 1, "exhausted": 1, "reservations_invalidated": 0}
        statuses = [row[0] for row in loop_db.conn.execute(
            "SELECT status FROM consciousness_phase_pulses WHERE cycle_id = ? ORDER BY pulse_index", ("2026-07-04",)
        )]
        assert statuses == ["skipped", "interrupted", "exhausted"]

    def test_retry_limit_becomes_exhausted_without_returning_the_pulse(self, manager, loop_db, monkeypatch):
        tz = ZoneInfo("America/Sao_Paulo")
        now = datetime(2026, 7, 4, 1, 0, tzinfo=tz)
        manager._ensure_phase_config()
        rows = manager._ensure_phase_pulse_agenda(
            cycle_id="2026-07-04", phase=PHASE_BY_KEY["dream"],
            phase_started_at=datetime(2026, 7, 4, 0, 0, tzinfo=tz),
            phase_deadline_at=datetime(2026, 7, 4, 2, 0, tzinfo=tz),
        )
        loop_db.conn.execute("UPDATE consciousness_phase_pulses SET status = 'failed', attempts = 3 WHERE id = ?", (rows[0]["id"],))
        loop_db.conn.commit()
        monkeypatch.setattr(manager, "_now", lambda: now)
        assert manager._get_due_phase_pulse(cycle_id="2026-07-04", phase=PHASE_BY_KEY["dream"]) is None
        row = loop_db.conn.execute("SELECT status, last_error FROM consciousness_phase_pulses WHERE id = ?", (rows[0]["id"],)).fetchone()
        assert row["status"] == "exhausted"
        assert "retry limit reached" in row["last_error"]


# ---------------------------------------------------------------------------
# 4. _get_phase_retry_policy — valores invalidos no DB
# ---------------------------------------------------------------------------

class TestRetryPolicyInvalidDB:
    def test_null_retry_limit_falls_back_to_default(self, manager, loop_db):
        _insert_phase_config(loop_db.conn, "world", None, None)
        policy = manager._get_phase_retry_policy("world")
        assert policy["retry_limit"] == DEFAULT_PHASE_RETRY_LIMIT
        assert policy["cooldown_minutes"] == DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES

    def test_string_retry_limit_falls_back_to_default(self, manager, loop_db):
        """Valor nao-inteiro no DB deve cair no fallback via except."""
        _insert_phase_config(loop_db.conn, "work", "bad_value", "also_bad")
        policy = manager._get_phase_retry_policy("work")
        assert policy["retry_limit"] == DEFAULT_PHASE_RETRY_LIMIT
        assert policy["cooldown_minutes"] == DEFAULT_PHASE_RETRY_COOLDOWN_MINUTES

    def test_negative_retry_limit_clamped_to_zero(self, manager, loop_db):
        """max(0, ...) garante que valor negativo vira 0."""
        _insert_phase_config(loop_db.conn, "hobby", -5, -99)
        policy = manager._get_phase_retry_policy("hobby")
        assert policy["retry_limit"] == 0
        assert policy["cooldown_minutes"] == 0
        assert policy["max_attempts"] == 1


# ---------------------------------------------------------------------------
# 5. Integridade da lista PHASES
# ---------------------------------------------------------------------------

EXPECTED_PHASE_KEYS_IN_ORDER = [
    "dream",
    "identity",
    "rumination_intro",
    "rumination_extro",
    "will",
]


class TestPhasesStructure:
    def test_phases_count(self):
        assert len(PHASES) == 5

    def test_phase_keys_unique(self):
        keys = [p.key for p in PHASES]
        assert len(keys) == len(set(keys))

    def test_phase_keys_in_expected_order(self):
        keys = [p.key for p in PHASES]
        assert keys == EXPECTED_PHASE_KEYS_IN_ORDER

    def test_phase_by_key_matches_phases_list(self):
        for phase in PHASES:
            assert phase.key in PHASE_BY_KEY
            assert PHASE_BY_KEY[phase.key] is phase

    def test_phases_have_required_attributes(self):
        for phase in PHASES:
            assert isinstance(phase.key, str) and phase.key
            assert isinstance(phase.label, str) and phase.label
            assert isinstance(phase.start_hour, int)
            assert isinstance(phase.end_hour, int)
            assert phase.start_hour < phase.end_hour
            assert isinstance(phase.trigger_name, str) and phase.trigger_name

    def test_phases_cover_full_day(self):
        """As fases devem cobrir exatamente 0–24h sem buracos."""
        sorted_phases = sorted(PHASES, key=lambda p: p.start_hour)
        assert sorted_phases[0].start_hour == 0
        assert sorted_phases[-1].end_hour == 24
        for i in range(len(sorted_phases) - 1):
            assert sorted_phases[i].end_hour == sorted_phases[i + 1].start_hour


# ---------------------------------------------------------------------------
# 6. _classify_phase_exception — tipos fatais vs recuperaveis
# ---------------------------------------------------------------------------

class TestClassifyException:
    def test_attribute_error_is_fatal(self, manager):
        result = manager._classify_phase_exception(AttributeError("no attr"))
        assert result["recoverable"] is False
        assert result["severity"] == "fatal"

    def test_import_error_is_fatal(self, manager):
        result = manager._classify_phase_exception(ImportError("no module"))
        assert result["recoverable"] is False

    def test_name_error_is_fatal(self, manager):
        result = manager._classify_phase_exception(NameError("name 'x' is not defined"))
        assert result["recoverable"] is False

    def test_runtime_error_is_not_fatal(self, manager):
        result = manager._classify_phase_exception(RuntimeError("generic error"))
        assert result["recoverable"] is True

    def test_fatal_exception_types_contains_required(self):
        required = {"AttributeError", "ImportError", "ModuleNotFoundError",
                    "NameError", "SyntaxError", "TypeError"}
        assert required.issubset(FATAL_EXCEPTION_TYPES)

    def test_result_has_required_keys(self, manager):
        result = manager._classify_phase_exception(ValueError("oops"))
        assert "category" in result
        assert "severity" in result
        assert "recoverable" in result
        assert "admin_action" in result
        assert "reason" in result


class TestWorkingMemoryObservation:
    def test_execute_phase_reads_inbox_and_broadcasts_to_next_phase(self, loop_db, monkeypatch):
        db = _LoopWorkingMemoryDB(loop_db.conn)
        manager = ConsciousnessLoopManager(db)
        engine = WorkingMemoryEngine(db, agent_instance=manager.agent_instance)
        engine.remember_focus(
            cycle_id="2026-06-29-test",
            phase="identity",
            title="Foco identitario",
            summary="Material ativo que deve chegar a ruminacao.",
            source_refs=["loop#77"],
            priority=0.8,
        )
        inbox_id = engine.broadcast(cycle_id="2026-06-29-test", from_phase="identity", to_phase="rumination_intro")
        monkeypatch.setattr(manager, "_run_rumination_phase", lambda result, mode: result)

        result = manager.execute_phase(
            "rumination_intro",
            "2026-06-29-test",
            trigger_source="pytest",
            execution_mode="manual",
        )

        candidates = db.list_working_memory_items(
            agent_instance=manager.agent_instance,
            status="active",
            item_type="fringe",
        )

        assert result["status"] == "success"
        assert candidates
        assert candidates[0]["cycle_id"] == "2026-06-29-test"
        assert candidates[0]["phase"] == "rumination_intro"
        assert candidates[0]["source_refs"][0].startswith("loop#")
        assert result["metrics"]["working_memory_item_id"] == candidates[0]["id"]
        assert result["metrics"]["working_memory_inbox_id"] == inbox_id
        assert result["raw_result"]["working_memory_inbox"]["from_phase"] == "identity"
        assert result["metrics"]["working_memory_broadcast_id"] > inbox_id
        assert result["raw_result"]["working_memory_broadcast"]["from_phase"] == "rumination_intro"
        assert result["raw_result"]["working_memory_broadcast"]["to_phase"] == "rumination_extro"


class TestRelationalStateLoopClosure:
    def test_refresh_relational_state_snapshot_records_metrics_and_artifact(self, manager, monkeypatch):
        calls = []

        class _FakeRelationalStateEngine:
            def __init__(self, db, agent_instance=None):
                calls.append(("init", db, agent_instance))

            def refresh(self, *, user_id, snapshot_date):
                calls.append(("refresh", user_id, snapshot_date))
                return {
                    "id": 42,
                    "agent_stance": "companionable",
                    "silence_delta_hours": 3.5,
                    "cadence_baseline_hours": 8.0,
                    "source_refs": ["conversation#7", "conversation#8"],
                }

        fake_module = types.ModuleType("engines.relational_state")
        fake_module.RelationalStateEngine = _FakeRelationalStateEngine
        monkeypatch.setitem(sys.modules, "engines.relational_state", fake_module)

        result = manager._build_placeholder_result(
            "2026-07-08",
            PHASE_BY_KEY["will"],
            trigger_source="pytest",
            execution_mode="manual",
        )

        snapshot = manager._refresh_relational_state_snapshot(result)

        assert snapshot["id"] == 42
        assert calls == [
            ("init", manager.db, manager.agent_instance),
            ("refresh", manager.admin_user_id, "2026-07-08"),
        ]
        assert result["metrics"]["relational_state_refreshed"] == 1
        assert result["metrics"]["relational_state_persisted"] == 1
        assert result["metrics"]["relational_state_source_ref_count"] == 2
        assert result["raw_result"]["relational_state"]["agent_stance"] == "companionable"
        assert result["artifacts_created"][-1]["artifact_type"] == "relational_state"
        assert result["artifacts_created"][-1]["artifact_id"] == "42"

    def test_refresh_relational_state_snapshot_reports_skipped_snapshot(self, manager, monkeypatch):
        class _FakeRelationalStateEngine:
            def __init__(self, db, agent_instance=None):
                pass

            def refresh(self, *, user_id, snapshot_date):
                return {
                    "id": None,
                    "agent_stance": "curious",
                    "source_refs": [],
                    "skipped_reason": "no_conversations_observed",
                }

        fake_module = types.ModuleType("engines.relational_state")
        fake_module.RelationalStateEngine = _FakeRelationalStateEngine
        monkeypatch.setitem(sys.modules, "engines.relational_state", fake_module)

        result = manager._build_placeholder_result(
            "2026-07-08",
            PHASE_BY_KEY["identity"],
            trigger_source="pytest",
            execution_mode="manual",
        )

        snapshot = manager._refresh_relational_state_snapshot(result)

        assert snapshot["id"] is None
        assert result["metrics"]["relational_state_refreshed"] == 1
        assert result["metrics"]["relational_state_persisted"] == 0
        assert "relational_state_no_conversations_observed" in result["warnings"]
        assert not [
            artifact
            for artifact in result["artifacts_created"]
            if artifact["artifact_type"] == "relational_state"
        ]

    def test_run_will_phase_refreshes_relational_state_before_will(self, loop_db, monkeypatch):
        events = []
        loop_db.conn.execute(
            """
            CREATE TABLE agent_will_states (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                cycle_id TEXT
            )
            """
        )
        loop_db.conn.commit()
        manager = ConsciousnessLoopManager(loop_db)

        class _FakeBuilder:
            def __init__(self, db, **kwargs):
                self.db = db

            def build_current_mind_state(self, *, user_id, style):
                return {"current_phase": {"name": "teste"}}

        identity_module = types.ModuleType("agent_identity_context_builder")
        identity_module.AgentIdentityContextBuilder = _FakeBuilder
        monkeypatch.setitem(sys.modules, "agent_identity_context_builder", identity_module)

        world_module = types.ModuleType("world_consciousness")
        class _FakeWorldFetcher:
            def __init__(self, agent_instance=None):
                self.agent_instance = agent_instance

            def get_world_state(self, force_refresh=False):
                return {}

        world_module.WorldConsciousnessFetcher = _FakeWorldFetcher
        monkeypatch.setitem(sys.modules, "world_consciousness", world_module)

        class _FakeWillEngine:
            def __init__(self, db, **kwargs):
                self.db = db

            def refresh_cycle_state(self, **kwargs):
                events.append("will")
                return {
                    "id": 77,
                    "saber_score": 0.4,
                    "relacionar_score": 0.35,
                    "expressar_score": 0.25,
                    "saber_pressure": 0.0,
                    "relacionar_pressure": 0.0,
                    "expressar_pressure": 0.0,
                    "daily_text": "estado das vontades",
                }

        will_module = types.ModuleType("will_engine")
        will_module.WillEngine = _FakeWillEngine
        monkeypatch.setitem(sys.modules, "will_engine", will_module)
        monkeypatch.setattr(
            manager,
            "_refresh_relational_state_snapshot",
            lambda result: events.append("relational") or {"id": 12},
        )

        result = manager._build_placeholder_result(
            "2026-07-08",
            PHASE_BY_KEY["will"],
            trigger_source="pytest",
            execution_mode="manual",
        )

        result = manager._run_will_phase(result)

        assert events == ["relational", "will"]
        assert result["metrics"]["will_with_relational_state"] == 1
