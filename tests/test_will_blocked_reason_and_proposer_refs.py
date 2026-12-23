"""Regression tests for safe WILL blocked reason codes and empty proposer source_refs."""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timezone

import pytest

from core.db.action_proposals import ActionProposalDatabaseMixin
from engines.action_proposer import ActionProposer
import json
from engines.will_decision_store import CODE as DECISION_CODE_RE
from engines.will_expression import ALLOWED_BLOCKED_FAILURE_CODES, WillExpressionEngine
from engines.will_pulse_scheduler_instances import sync_scheduled_will_pulses
from tests.m2_transport_identity_support import _db
from will_pressure import WillPressureEngine

CYCLE = "2026-12-23"


def _seed_expressar_high_pressure(db):
    db.agent_instance = "jung_v1"
    db.register_agent_instance(
        instance_id="jung_v1",
        display_name="jung_v1",
        host_kind="native",
    )
    db.update_agent_instance_proactivity("jung_v1", True)
    db.conn.execute(
        """INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id)
           VALUES ('lucas-v1', 'Lucas', 'telegram', 'chat-v1')"""
    )
    db.conn.commit()
    relation_id = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="lucas-v1",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    engine = WillPressureEngine(db, agent_instance="jung_v1")
    state = engine._get_or_create_state(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        relation_id=relation_id,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    engine._update_state(
        state["id"],
        saber_pressure=10.0,
        relacionar_pressure=10.0,
        expressar_pressure=95.0,
        dominant_pressure="expressar",
        threshold_crossed=1,
    )
    return relation_id


def _stub_recalculate(monkeypatch):
    monkeypatch.setattr(
        WillPressureEngine,
        "recalculate_pressure",
        lambda self, **kwargs: self._get_or_create_state(
            user_id=kwargs["user_id"],
            cycle_id=CYCLE,
            relation_id=kwargs.get("relation_id"),
            agent_instance=kwargs.get("agent_instance"),
            scope_kind=kwargs.get("scope_kind"),
        ),
    )


@pytest.mark.parametrize(
    ("paid_enabled", "daily_limit", "seed_completed_today", "image_enabled", "expected_reason"),
    [
        ("false", "0", False, False, "paid_capability_not_enabled"),
        ("true", "0", False, False, "paid_capability_budget_zero"),
        ("true", "1", True, True, "paid_capability_daily_limit_reached"),
        ("true", "2", False, False, "image_generation_disabled"),
    ],
)
def test_expressar_blocked_surfaces_safe_reason_in_pulse_and_logs(
    tmp_path,
    monkeypatch,
    caplog,
    paid_enabled,
    daily_limit,
    seed_completed_today,
    image_enabled,
    expected_reason,
):
    db = _db(tmp_path)
    relation_id = _seed_expressar_high_pressure(db)
    _stub_recalculate(monkeypatch)
    monkeypatch.setenv("WILL_PAID_CAPABILITIES_ENABLED", paid_enabled)
    monkeypatch.setenv("WILL_VISUAL_DAILY_LIMIT", daily_limit)

    import engines.will_expression as will_expression_mod
    import instance_config

    monkeypatch.setitem(
        will_expression_mod.CAPABILITY_BY_WILL, "expressar", "expressar_visual_artifact"
    )
    monkeypatch.setattr(instance_config, "IMAGE_GENERATION_ENABLED", image_enabled)

    if seed_completed_today:
        today_iso = datetime.now(timezone.utc).date().isoformat() + "T01:00:00"
        db.conn.execute(
            """INSERT INTO will_expressions (
                agent_instance, relation_id, scope_kind, user_id, cycle_id,
                will_name, capability_key, gate_level, cost_class,
                idempotency_key, status, reason, created_at, updated_at
            ) VALUES (
                'jung_v1', ?, 'relation', 'lucas-v1', '2026-12-22',
                'expressar', 'expressar_visual_artifact', 'admin_communicate',
                'paid_image_generation', 'seed-completed-today', 'completed',
                'ok', ?, ?
            )""",
            (relation_id, today_iso, today_iso),
        )
        db.conn.commit()

    with caplog.at_level(logging.INFO):
        outcomes = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _db, _inst: object(),
        )

    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome["status"] == "blocked"
    assert outcome["winner"] == "expressar"
    assert outcome["outbox_id"] is None
    assert outcome["reason"] == expected_reason

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert f"status=blocked winner=expressar" in log_text
    assert f"reason={expected_reason}" in log_text
    assert "reason=None" not in log_text


def test_replayed_blocked_free_text_reason_falls_back_to_safe_code(tmp_path, monkeypatch, caplog):
    import engines.will_expression as will_expression_mod

    monkeypatch.setitem(
        will_expression_mod.CAPABILITY_BY_WILL, "expressar", "expressar_visual_artifact"
    )
    db = _db(tmp_path)
    _seed_expressar_high_pressure(db)
    _stub_recalculate(monkeypatch)
    monkeypatch.setenv("WILL_PAID_CAPABILITIES_ENABLED", "false")

    first = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=lambda _db, _inst: object(),
    )
    assert first[0]["status"] == "blocked"
    assert first[0]["reason"] == "paid_capability_not_enabled"

    # Simulate legacy free-text reason stored on the expression row.
    secret_text = "PRIVATE CONVERSATION TEXT MUST NEVER LEAK"
    db.conn.execute("DELETE FROM agent_will_decisions")
    db.conn.execute("UPDATE will_expressions SET reason = ?", (secret_text,))
    db.conn.commit()

    with caplog.at_level(logging.INFO):
        replayed = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _db, _inst: object(),
        )

    assert replayed[0]["status"] == "blocked"
    assert replayed[0]["reason"] == "capability_blocked"
    assert secret_text not in str(replayed[0])
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "reason=capability_blocked" in log_text
    assert secret_text not in log_text

    event_row = db.conn.execute(
        "SELECT status, action_summary FROM agent_will_pulse_events WHERE id = ?",
        (replayed[0]["event_id"],),
    ).fetchone()
    assert event_row is not None
    assert event_row[0] == "blocked"
    assert event_row[1] == "capability_blocked"
    assert secret_text not in str(tuple(event_row))

    rel_id = db.conn.execute("SELECT relation_id FROM will_expressions LIMIT 1").fetchone()[0]
    direct = WillExpressionEngine(db).prepare(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        will_name="expressar",
        scope={
            "agent_instance": "jung_v1",
            "scope_kind": "relation",
            "relation_id": rel_id,
        },
        prepare_capability=lambda _cap: pytest.fail("replay must not prepare"),
    )
    assert direct["status"] == "blocked"
    assert direct["action_summary"] == "capability_blocked"
    assert direct["expression"]["reason"] == "capability_blocked"
    assert direct["failure_code"] == "capability_blocked"
    assert direct["will_decision"]["reason"] == "capability_blocked"
    assert secret_text not in str(direct)

    pulse_result = WillPressureEngine(db, agent_instance="jung_v1").run_pulse(
        "lucas-v1",
        "will_pulse_scheduler",
        object(),
        relation_id=rel_id,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    assert pulse_result["status"] == "blocked"
    assert pulse_result["reason"] == "capability_blocked"
    assert pulse_result["action_summary"] == "capability_blocked"
    assert pulse_result["expression"]["reason"] == "capability_blocked"
    assert secret_text not in str(pulse_result)

    pulse_event = db.conn.execute(
        "SELECT status, action_summary FROM agent_will_pulse_events WHERE id = ?",
        (pulse_result["event_id"],),
    ).fetchone()
    assert pulse_event is not None
    assert pulse_event[0] == "blocked"
    assert pulse_event[1] == "capability_blocked"
    assert secret_text not in str(tuple(pulse_event))


def test_replayed_blocked_code_like_secret_falls_back_to_safe_code(tmp_path, monkeypatch, caplog):
    import engines.will_expression as will_expression_mod

    monkeypatch.setitem(
        will_expression_mod.CAPABILITY_BY_WILL, "expressar", "expressar_visual_artifact"
    )
    db = _db(tmp_path)
    _seed_expressar_high_pressure(db)
    _stub_recalculate(monkeypatch)
    monkeypatch.setenv("WILL_PAID_CAPABILITIES_ENABLED", "false")

    first = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=lambda _db, _inst: object(),
    )
    assert first[0]["status"] == "blocked"
    assert first[0]["reason"] == "paid_capability_not_enabled"

    secret_code = "segredo_privado"
    assert DECISION_CODE_RE.fullmatch(secret_code) is not None
    db.conn.execute("DELETE FROM agent_will_decisions")
    db.conn.execute("UPDATE will_expressions SET reason = ?", (secret_code,))
    db.conn.commit()

    with caplog.at_level(logging.INFO):
        replayed = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _db, _inst: object(),
        )

    assert replayed[0]["status"] == "blocked"
    assert replayed[0]["reason"] == "capability_blocked"
    assert secret_code not in str(replayed[0])
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "reason=capability_blocked" in log_text
    assert secret_code not in log_text

    row = db.conn.execute("SELECT envelope_json FROM agent_will_decisions").fetchone()
    assert row is not None
    assert json.loads(row[0])["reason"] == "capability_blocked"
    assert secret_code not in row[0]

    direct = WillExpressionEngine(db).prepare(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        will_name="expressar",
        scope={
            "agent_instance": "jung_v1",
            "scope_kind": "relation",
            "relation_id": db.conn.execute("SELECT relation_id FROM will_expressions LIMIT 1").fetchone()[0],
        },
        prepare_capability=lambda _cap: pytest.fail("replay must not prepare"),
    )
    assert direct["status"] == "blocked"
    assert direct["action_summary"] == "capability_blocked"
    assert direct["expression"]["reason"] == "capability_blocked"
    assert direct["failure_code"] == "capability_blocked"
    assert direct["will_decision"]["reason"] == "capability_blocked"
    assert secret_code not in str(direct)

    rel_id = db.conn.execute("SELECT relation_id FROM will_expressions LIMIT 1").fetchone()[0]
    pulse_result = WillPressureEngine(db, agent_instance="jung_v1").run_pulse(
        "lucas-v1",
        "will_pulse_scheduler",
        object(),
        relation_id=rel_id,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    assert pulse_result["status"] == "blocked"
    assert pulse_result["reason"] == "capability_blocked"
    assert pulse_result["action_summary"] == "capability_blocked"
    assert pulse_result["expression"]["reason"] == "capability_blocked"
    assert secret_code not in str(pulse_result)

    for eid in (replayed[0]["event_id"], pulse_result["event_id"]):
        event_row = db.conn.execute(
            "SELECT status, action_summary FROM agent_will_pulse_events WHERE id = ?",
            (eid,),
        ).fetchone()
        assert event_row is not None
        assert event_row[0] == "blocked"
        assert event_row[1] == "capability_blocked"
        assert secret_code not in str(tuple(event_row))


@pytest.mark.parametrize("allowed_code", sorted(ALLOWED_BLOCKED_FAILURE_CODES))
def test_blocked_result_preserves_allowlisted_failure_codes(tmp_path, allowed_code):
    db = _db(tmp_path)
    relation_id = _seed_expressar_high_pressure(db)
    today_iso = datetime.now(timezone.utc).date().isoformat() + "T01:00:00"
    cur = db.conn.execute(
        """INSERT INTO will_expressions (
            agent_instance, relation_id, scope_kind, user_id, cycle_id,
            will_name, capability_key, gate_level, cost_class,
            idempotency_key, status, reason, created_at, updated_at
        ) VALUES (
            'jung_v1', ?, 'relation', 'lucas-v1', ?,
            'expressar', 'expressar_visual_artifact', 'admin_communicate',
            'paid_image_generation', ?, 'blocked', ?, ?, ?
        )""",
        (relation_id, CYCLE, f"allowlist-{allowed_code}", allowed_code, today_iso, today_iso),
    )
    db.conn.commit()
    expression_id = cur.lastrowid

    result = WillExpressionEngine(db)._blocked_result({"id": expression_id}, reused=True)
    assert result["status"] == "blocked"
    assert result["action_summary"] == allowed_code
    assert result["expression"]["reason"] == allowed_code
    assert result["failure_code"] == allowed_code
    assert result["will_decision"]["reason"] == allowed_code


def test_unknown_will_capability_returns_structured_failure_code(tmp_path):
    engine = WillExpressionEngine(_db(tmp_path))
    result = engine.prepare(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        will_name="inexistente",
        prepare_capability=lambda _cap: pytest.fail("must not run"),
    )
    assert result["status"] == "blocked"
    assert result["failure_code"] == "capability_not_registered"


def test_refractory_blocked_pulse_reports_safe_reason(tmp_path, monkeypatch):
    db = _db(tmp_path)
    relation_id = _seed_expressar_high_pressure(db)
    _stub_recalculate(monkeypatch)
    engine = WillPressureEngine(db, agent_instance="jung_v1")
    monkeypatch.setattr(engine, "_is_refractory", lambda _state, _winner: True)

    pulse = engine.run_pulse(
        "lucas-v1",
        "will_pulse_scheduler",
        object(),
        relation_id=relation_id,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    assert pulse["status"] == "refractory_blocked"
    assert pulse["winner"] == "expressar"
    assert pulse["reason"] == "refractory_active"


class _MinimalProposerDB(ActionProposalDatabaseMixin):
    def __init__(self, *, relation_id: str = "rel-1", agent_instance: str = "jung_openbot"):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.agent_instance = agent_instance
        self._relation_id = relation_id
        self._relational_state = None
        self._init_action_proposals_schema()
        self.conn.execute(
            "CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, relation_id TEXT)"
        )
        self.conn.execute(
            "CREATE TABLE rumination_tensions (id INTEGER PRIMARY KEY, user_id TEXT, status TEXT, relation_id TEXT)"
        )
        self.conn.execute(
            """CREATE TABLE agent_will_states (
                id INTEGER PRIMARY KEY, user_id TEXT, cycle_id TEXT, phase TEXT, status TEXT,
                saber_score REAL, relacionar_score REAL, expressar_score REAL,
                dominant_will TEXT, secondary_will TEXT, constrained_will TEXT,
                will_conflict TEXT, attention_bias_note TEXT, daily_text TEXT,
                source_summary_json TEXT, agent_stance TEXT, created_at DATETIME
            )"""
        )
        self.conn.commit()

    def get_agent_relation(self, relation_id):
        if str(relation_id) == self._relation_id:
            return {
                "relation_id": self._relation_id,
                "agent_instance": self.agent_instance,
                "participant_user_id": "u1",
                "status": "active",
                "consent_status": "granted",
            }
        return None

    def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
        if relation_id:
            return str(relation_id)
        if agent_instance == self.agent_instance and participant_user_id == "u1":
            return self._relation_id
        return None

    def get_latest_relational_state(self, *, agent_instance, user_id):
        return self._relational_state

    def list_working_memory_items(self, *, agent_instance, user_id, item_type, limit=10):
        return []

    def list_goal_threads(self, *, agent_instance, user_id, limit=20):
        return []


def test_action_proposer_skips_cleanly_when_no_source_refs_available(caplog):
    db = _MinimalProposerDB()
    proposer = ActionProposer(db)

    with caplog.at_level(logging.WARNING):
        result = proposer.propose(cycle_id=CYCLE, user_id="u1")

    assert result["proposed_count"] == 0
    assert result["proposals"] == []
    assert result["skipped_reason"] == "source_refs_unavailable"
    assert db.list_action_proposals(agent_instance="jung_openbot") == []
    assert "reason=source_refs_unavailable" in caplog.text
    assert "has_will=False has_relational=False has_conversation=False" in caplog.text


def test_action_proposer_persists_when_at_least_one_source_ref_exists():
    db = _MinimalProposerDB()
    db.conn.execute(
        "INSERT INTO conversations (id, user_id, relation_id) VALUES (42, 'u1', 'rel-1')"
    )
    db.conn.commit()
    proposer = ActionProposer(db)

    result = proposer.propose(cycle_id=CYCLE, user_id="u1")

    assert result["proposed_count"] == 1
    assert result["proposals"][0]["action_type"] == "update_relational_state"
    rows = db.list_action_proposals(agent_instance="jung_openbot")
    assert len(rows) == 1
    assert rows[0]["source_refs"] == ["conversation#42"]


def test_run_pulse_sanitizes_raw_blocked_expression_result(tmp_path, monkeypatch):
    db = _db(tmp_path)
    relation_id = _seed_expressar_high_pressure(db)
    _stub_recalculate(monkeypatch)
    secret_code = "segredo_privado"
    monkeypatch.setattr(
        WillPressureEngine,
        "_prepare_expression_release",
        lambda self, **_kwargs: {
            "status": "blocked",
            "success": False,
            "action_summary": secret_code,
            "failure_code": secret_code,
            "expression": {"id": 999, "status": "blocked", "reason": secret_code},
            "reused": True,
        },
    )

    pulse_result = WillPressureEngine(db, agent_instance="jung_v1").run_pulse(
        "lucas-v1",
        "will_pulse_scheduler",
        object(),
        relation_id=relation_id,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    assert pulse_result["status"] == "blocked"
    assert pulse_result["reason"] == "capability_blocked"
    assert pulse_result["action_summary"] == "capability_blocked"
    assert pulse_result["expression"]["reason"] == "capability_blocked"
    assert secret_code not in str(pulse_result)

    event_row = db.conn.execute(
        "SELECT status, action_summary FROM agent_will_pulse_events WHERE id = ?",
        (pulse_result["event_id"],),
    ).fetchone()
    assert tuple(event_row) == ("blocked", "capability_blocked")
