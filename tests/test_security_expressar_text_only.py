"""Security regression tests for text-only WILL 'expressar' capability."""
from __future__ import annotations

import sqlite3
import types

import pytest

from engines.will_delivery_gate import evaluate_pretransport
from engines.will_expression import CAPABILITIES, CAPABILITY_BY_WILL, WillExpressionEngine
from engines.will_pulse_scheduler_instances import sync_scheduled_will_pulses
from hobby_art_engine import HobbyArtEngine
from tests.m2_transport_identity_support import _db
from will_pressure import WillPressureEngine

CYCLE = "2026-12-23"


def _seed_instance_with_expressar(
    db,
    instance_id: str,
    user_id: str,
    *,
    platform_id: str,
    status: str = "active",
    consent_status: str = "granted",
    proactivity: bool = True,
):
    db.register_agent_instance(
        instance_id=instance_id,
        display_name=instance_id,
        host_kind="openbot" if "openbot" in instance_id else "native",
    )
    if proactivity:
        db.update_agent_instance_proactivity(instance_id, True)
    db.conn.execute(
        """INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id)
           VALUES (?, ?, 'openbot', ?)""",
        (user_id, user_id, platform_id),
    )
    db.conn.commit()
    relation_id = db.register_agent_relation(
        agent_instance=instance_id,
        participant_user_id=user_id,
        relation_type="operator",
        role="admin",
        status=status,
        consent_status=consent_status,
    )
    from engines.instance_consciousness_scheduler import _InstanceDatabaseView

    engine = WillPressureEngine(_InstanceDatabaseView(db, instance_id), agent_instance=instance_id)
    state = engine._get_or_create_state(
        user_id=user_id,
        cycle_id=CYCLE,
        relation_id=relation_id,
        agent_instance=instance_id,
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


def _stub_text_art_only(monkeypatch, *, marker: str = "gesto"):
    import hobby_art_engine as hae
    import instance_config

    monkeypatch.setattr(instance_config, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(hae, "IMAGE_GENERATION_ENABLED", False)

    def _forbid_image(*_args, **_kwargs):
        raise AssertionError("image generator must never be called for expressar_text_artifact")

    monkeypatch.setattr(HobbyArtEngine, "_generate_image_with_openrouter", _forbid_image)
    monkeypatch.setattr(HobbyArtEngine, "_generate_image_with_minimax", _forbid_image)
    monkeypatch.setattr(HobbyArtEngine, "_compose_art_payload", _forbid_image)
    monkeypatch.setattr(
        HobbyArtEngine,
        "_build_inspirations",
        lambda self, user_id, cycle_id, world_state, scope=None: {
            "cycle_id": cycle_id,
            "instance": self.agent_instance,
        },
    )
    monkeypatch.setattr(
        HobbyArtEngine,
        "_compose_textual_art_payload",
        lambda self, inspirations: {
            "title": f"Gesto {self.agent_instance}",
            "summary": f"Texto curto ({marker}) para {self.agent_instance}.",
        },
    )
    monkeypatch.setattr(
        WillPressureEngine,
        "_world_fetcher",
        lambda self, agent_instance=None: types.SimpleNamespace(
            get_world_state=lambda **_kw: {"atmosphere": "serena"}
        ),
    )


def test_expressar_text_artifact_prepares_with_image_and_paid_disabled(tmp_path, monkeypatch):
    assert CAPABILITY_BY_WILL["expressar"] == "expressar_text_artifact"
    assert CAPABILITIES["expressar_visual_artifact"]["cost_class"] == "paid_image_generation"
    assert CAPABILITIES["expressar_text_artifact"]["cost_class"] == "text_expression"

    db = _db(tmp_path)
    _seed_instance_with_expressar(db, "jung_v1", "lucas-v1", platform_id="chat-v1")
    _stub_recalculate(monkeypatch)
    _stub_text_art_only(monkeypatch, marker="v1")
    monkeypatch.setenv("WILL_PAID_CAPABILITIES_ENABLED", "false")
    monkeypatch.setenv("WILL_VISUAL_DAILY_LIMIT", "0")

    outcomes = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=lambda _db, _inst: object(),
    )

    assert len(outcomes) == 1
    out = outcomes[0]
    assert out["status"] == "triggered"
    assert out["winner"] == "expressar"
    assert out["outbox_id"] is not None

    row = db.conn.execute(
        "SELECT capability_key, cost_class, status, prepared_payload_json FROM will_expressions"
    ).fetchone()
    assert row[0] == "expressar_text_artifact"
    assert row[1] == "text_expression"
    assert row[2] == "delivering"
    assert '"image_url"' not in row[3]
    assert '"delivery_type": "expressar_art_text"' in row[3]


def test_expressar_text_artifact_never_calls_image_generator_even_if_image_flag_true(tmp_path, monkeypatch):
    import hobby_art_engine as hae
    import instance_config

    db = _db(tmp_path)
    _seed_instance_with_expressar(db, "jung_v1", "lucas-v1", platform_id="chat-v1")
    _stub_recalculate(monkeypatch)
    _stub_text_art_only(monkeypatch, marker="flag-on")
    # Flip image flags ON after stubbing: text_only=True must STILL bypass image generation.
    monkeypatch.setattr(instance_config, "IMAGE_GENERATION_ENABLED", True)
    monkeypatch.setattr(hae, "IMAGE_GENERATION_ENABLED", True)

    outcomes = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=lambda _db, _inst: object(),
    )
    assert outcomes[0]["status"] == "triggered"


@pytest.mark.parametrize(
    ("rel_status", "consent_status", "expected_reason"),
    [
        ("active", "pending", "relation_consent_required"),
        ("active", "revoked", "relation_consent_required"),
        ("paused", "granted", "relation_not_active"),
    ],
)
def test_expressar_text_artifact_stays_blocked_without_eligible_consent(
    tmp_path, monkeypatch, rel_status, consent_status, expected_reason
):
    db = _db(tmp_path)
    relation_id = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="lucas-v1",
        relation_type="operator",
        role="admin",
        status=rel_status,
        consent_status=consent_status,
    )
    engine = WillExpressionEngine(db)
    scope = {"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": relation_id}

    blocked = engine.prepare(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        will_name="expressar",
        scope=scope,
        prepare_capability=lambda _cap: pytest.fail("must not prepare without eligible relation"),
    )
    assert blocked["status"] == "blocked"
    assert blocked["failure_code"] == expected_reason


def test_expressar_text_artifact_stays_blocked_when_availability_paused(tmp_path):
    db = _db(tmp_path)
    relation_id = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="lucas-v1",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    scope = {"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": relation_id}
    db.configure_availability(scope, status="paused")

    engine = WillExpressionEngine(db)
    blocked = engine.prepare(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        will_name="expressar",
        scope=scope,
        prepare_capability=lambda _cap: pytest.fail("must not prepare while paused"),
    )
    assert blocked["status"] == "blocked"
    assert blocked["failure_code"] == "availability_paused"


def test_expressar_text_artifact_isolates_two_instances_and_rechecks_consent_pretransport(
    tmp_path, monkeypatch
):
    db = _db(tmp_path)
    rel_v1 = _seed_instance_with_expressar(db, "jung_v1", "lucas-v1", platform_id="chat-v1")
    rel_v2 = _seed_instance_with_expressar(db, "jung_openbot", "lucas-v2", platform_id="chat-v2")
    _stub_recalculate(monkeypatch)
    _stub_text_art_only(monkeypatch, marker="iso")
    monkeypatch.setenv("WILL_PAID_CAPABILITIES_ENABLED", "false")

    outcomes = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=lambda _db, _inst: object(),
    )
    by_inst = {item["instance_id"]: item for item in outcomes}
    assert by_inst["jung_v1"]["status"] == "triggered"
    assert by_inst["jung_openbot"]["status"] == "triggered"

    outbox = db.conn.execute(
        """SELECT o.agent_instance, e.id, e.relation_id, e.user_id, e.capability_key
           FROM will_delivery_outbox o
           JOIN will_expressions e ON e.id = o.will_expression_id
           ORDER BY o.agent_instance"""
    ).fetchall()
    assert [(r[0], r[2], r[3], r[4]) for r in outbox] == [
        ("jung_openbot", rel_v2, "lucas-v2", "expressar_text_artifact"),
        ("jung_v1", rel_v1, "lucas-v1", "expressar_text_artifact"),
    ]

    # Pre-transport gate allows consented expressar_text_artifact for matching recipient.
    v1_expr_id = next(r[1] for r in outbox if r[0] == "jung_v1")
    allowed = evaluate_pretransport(
        db,
        expression_id=v1_expr_id,
        expected={
            "agent_instance": "jung_v1",
            "relation_id": rel_v1,
            "scope_kind": "relation",
            "user_id": "lucas-v1",
            "will_name": "expressar",
        },
        recipient="chat-v1",
    )
    assert allowed["allowed"] is True

    # Revoking consent blocks pre-transport delivery.
    db.conn.execute(
        "UPDATE agent_relations SET consent_status = 'revoked' WHERE relation_id = ?",
        (rel_v1,),
    )
    db.conn.commit()
    denied = evaluate_pretransport(
        db,
        expression_id=v1_expr_id,
        expected={
            "agent_instance": "jung_v1",
            "relation_id": rel_v1,
            "scope_kind": "relation",
            "user_id": "lucas-v1",
            "will_name": "expressar",
        },
        recipient="chat-v1",
    )
    assert denied["allowed"] is False
    assert denied["reason"] == "relation_consent_required"

    # Visual paid capability remains refused by pre-transport relation gate.
    db.conn.execute(
        "UPDATE agent_relations SET consent_status = 'granted' WHERE relation_id = ?",
        (rel_v1,),
    )
    db.conn.execute(
        "UPDATE will_expressions SET capability_key = 'expressar_visual_artifact' WHERE id = ?",
        (v1_expr_id,),
    )
    db.conn.commit()
    denied_visual = evaluate_pretransport(
        db,
        expression_id=v1_expr_id,
        expected={
            "agent_instance": "jung_v1",
            "relation_id": rel_v1,
            "scope_kind": "relation",
            "user_id": "lucas-v1",
            "will_name": "expressar",
        },
        recipient="chat-v1",
    )
    assert denied_visual["allowed"] is False
    assert denied_visual["reason"] == "relational_capability_not_authorized"


def _ensure_hobby_source_tables(db) -> None:
    db.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            agent_instance TEXT,
            relation_id TEXT,
            user_input TEXT,
            ai_response TEXT,
            timestamp TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS agent_dreams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            agent_instance TEXT,
            origin_relation_id TEXT,
            symbolic_theme TEXT,
            extracted_insight TEXT,
            dream_content TEXT,
            image_url TEXT
        );
        CREATE TABLE IF NOT EXISTS rumination_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            agent_instance TEXT,
            relation_id TEXT,
            symbol_content TEXT,
            question_content TEXT,
            full_message TEXT
        );
        """
    )
    db.conn.commit()


def test_build_inspirations_real_flow_isolates_instances_and_relations_for_same_user(
    tmp_path, monkeypatch
):
    import hobby_art_engine as hae
    import instance_config

    monkeypatch.setattr(instance_config, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(hae, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_openbot")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-shared")

    db = _db(tmp_path)
    _ensure_hobby_source_tables(db)
    db.conn.execute(
        "INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id) VALUES (?, ?, 'openbot', ?)",
        ("admin-shared", "Admin", "chat-shared"),
    )
    # Seed legacy-admin (relation_id IS NULL) rows across v1, NULL, and v2, plus relation rows for the SAME user.
    db.conn.executemany(
        "INSERT INTO conversations (user_id, user_name, agent_instance, relation_id, user_input, ai_response, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("admin-shared", "Admin", "jung_v1", None, "CONV_V1_GLOBAL", "RESP_V1_GLOBAL", "2026-12-23 10:00:00"),
            ("admin-shared", "Admin", None, None, "CONV_NULL_LEGACY", "RESP_NULL_LEGACY", "2026-12-23 10:01:00"),
            ("admin-shared", "Admin", "jung_openbot", None, "CONV_V2_GLOBAL", "RESP_V2_GLOBAL", "2026-12-23 10:02:00"),
            ("admin-shared", "Admin", "jung_v1", "rel-v1", "CONV_V1_REL", "RESP_V1_REL", "2026-12-23 10:03:00"),
            ("admin-shared", "Admin", "jung_openbot", "rel-v2", "CONV_V2_REL", "RESP_V2_REL", "2026-12-23 10:04:00"),
        ],
    )
    db.conn.executemany(
        "INSERT INTO agent_dreams (user_id, agent_instance, origin_relation_id, symbolic_theme, extracted_insight, dream_content) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("admin-shared", None, None, "DREAM_NULL_LEGACY", "RES_NULL", "body"),
            ("admin-shared", "jung_v1", None, "DREAM_V1_GLOBAL", "RES_V1", "body"),
            ("admin-shared", "jung_openbot", None, "DREAM_V2_GLOBAL", "RES_V2", "body"),
            ("admin-shared", "jung_v1", "rel-v1", "DREAM_V1_REL", "RES_V1_REL", "body"),
            ("admin-shared", "jung_openbot", "rel-v2", "DREAM_V2_REL", "RES_V2_REL", "body"),
        ],
    )
    db.conn.executemany(
        "INSERT INTO rumination_insights (user_id, agent_instance, relation_id, symbol_content, question_content, full_message) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("admin-shared", None, None, "RUM_NULL_LEGACY", "q", "m"),
            ("admin-shared", "jung_v1", None, "RUM_V1_GLOBAL", "q", "m"),
            ("admin-shared", "jung_openbot", None, "RUM_V2_GLOBAL", "q", "m"),
            ("admin-shared", "jung_v1", "rel-v1", "RUM_V1_REL", "q", "m"),
            ("admin-shared", "jung_openbot", "rel-v2", "RUM_V2_REL", "q", "m"),
        ],
    )
    db.conn.commit()

    captured = {}

    def _capture_compose(self, inspirations):
        captured[self.agent_instance] = inspirations
        return {
            "title": f"Titulo {self.agent_instance}",
            "summary": f"Sonho={inspirations['dream']['theme']} Conv={inspirations['conversations']}",
        }

    monkeypatch.setattr(HobbyArtEngine, "_compose_textual_art_payload", _capture_compose)
    monkeypatch.setattr(
        HobbyArtEngine,
        "_generate_image_with_openrouter",
        lambda *_a, **_k: pytest.fail("must not call image generator"),
    )

    # Do NOT mock _build_inspirations — run real SQLite queries for legacy admin on both instances.
    v2_result = HobbyArtEngine(db, agent_instance="jung_openbot").generate_cycle_art(
        "admin-shared",
        CYCLE,
        {"atmosphere": "serena"},
        scope={"agent_instance": "jung_openbot", "scope_kind": "global", "relation_id": None},
        text_only=True,
    )
    assert v2_result["success"] is True
    v2_insp = repr(captured["jung_openbot"])
    assert "CONV_V2_GLOBAL" in v2_insp
    assert "DREAM_V2_GLOBAL" in v2_insp
    assert "RUM_V2_GLOBAL" in v2_insp
    for forbidden in (
        "CONV_V1_GLOBAL",
        "CONV_NULL_LEGACY",
        "CONV_V1_REL",
        "CONV_V2_REL",
        "DREAM_V1_GLOBAL",
        "DREAM_NULL_LEGACY",
        "DREAM_V1_REL",
        "DREAM_V2_REL",
        "RUM_V1_GLOBAL",
        "RUM_NULL_LEGACY",
        "RUM_V1_REL",
        "RUM_V2_REL",
    ):
        assert forbidden not in v2_insp, f"v2 leaked {forbidden}"
        assert forbidden not in v2_result["summary"], f"v2 summary leaked {forbidden}"

    v1_result = HobbyArtEngine(db, agent_instance="jung_v1").generate_cycle_art(
        "admin-shared",
        CYCLE,
        {"atmosphere": "serena"},
        scope={"agent_instance": "jung_v1", "scope_kind": "global", "relation_id": None},
        text_only=True,
    )
    assert v1_result["success"] is True
    v1_insp = repr(captured["jung_v1"])
    assert "CONV_V1_GLOBAL" in v1_insp
    assert "DREAM_V1_GLOBAL" in v1_insp
    assert "RUM_V1_GLOBAL" in v1_insp
    for forbidden in (
        "CONV_V2_GLOBAL",
        "CONV_V2_REL",
        "CONV_V1_REL",
        "DREAM_V2_GLOBAL",
        "DREAM_V2_REL",
        "DREAM_V1_REL",
        "RUM_V2_GLOBAL",
        "RUM_V2_REL",
        "RUM_V1_REL",
    ):
        assert forbidden not in v1_insp, f"v1 leaked {forbidden}"
        assert forbidden not in v1_result["summary"], f"v1 summary leaked {forbidden}"


def test_generate_cycle_art_text_only_redacts_exception_text_and_logs(tmp_path, monkeypatch, caplog):
    import logging

    import hobby_art_engine as hae
    import instance_config

    monkeypatch.setattr(instance_config, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(hae, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-shared")

    db = _db(tmp_path)
    _ensure_hobby_source_tables(db)
    secret = "segredo_privado_do_usuario_XYZ"

    def _boom(self, _inspirations):
        raise RuntimeError(f"falha interna contendo {secret}")

    monkeypatch.setattr(HobbyArtEngine, "_compose_textual_art_payload", _boom)

    with caplog.at_level(logging.WARNING):
        result = HobbyArtEngine(db, agent_instance="jung_openbot").generate_cycle_art(
            "admin-shared",
            CYCLE,
            {"atmosphere": "serena"},
            scope={"agent_instance": "jung_openbot", "scope_kind": "global", "relation_id": None},
            text_only=True,
        )

    assert result["success"] is False
    assert result["status"] == "text_payload_failed"
    assert result["reason"] == "text_payload_failed"
    assert secret not in str(result)
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret not in logs
    assert "error_type=RuntimeError" in logs


def test_blocked_result_pulse_and_event_sanitize_private_reason(tmp_path, monkeypatch):
    db = _db(tmp_path)
    rel_v1 = _seed_instance_with_expressar(db, "jung_v1", "lucas-v1", platform_id="chat-v1")
    _stub_recalculate(monkeypatch)
    secret_reason = "segredo_privado_motivo_legado"

    engine = WillExpressionEngine(db)
    created, _ = engine._create(
        {"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": rel_v1},
        "lucas-v1",
        CYCLE,
        "expressar",
        "expressar_text_artifact",
        f"jung_v1:relation:{rel_v1}:lucas-v1:{CYCLE}:expressar:expressar_text_artifact",
        {"will_name": "expressar"},
    )
    engine._finish_preparation(created["id"], "blocked", secret_reason, secret_reason)

    direct = engine.prepare(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        will_name="expressar",
        scope={"agent_instance": "jung_v1", "scope_kind": "relation", "relation_id": rel_v1},
        prepare_capability=lambda _cap: pytest.fail("replay must not prepare"),
    )
    assert direct["status"] == "blocked"
    assert direct["action_summary"] == "capability_blocked"
    assert direct["expression"]["reason"] == "capability_blocked"
    assert direct["failure_code"] == "capability_blocked"
    assert direct["will_decision"]["reason"] == "capability_blocked"
    assert secret_reason not in str(direct)

    from engines.instance_consciousness_scheduler import _InstanceDatabaseView

    pulse_result = WillPressureEngine(_InstanceDatabaseView(db, "jung_v1"), agent_instance="jung_v1").run_pulse(
        "lucas-v1",
        "will_pulse_scheduler",
        object(),
        relation_id=rel_v1,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    assert pulse_result["status"] == "blocked"
    assert pulse_result["reason"] == "capability_blocked"
    assert pulse_result["action_summary"] == "capability_blocked"
    assert pulse_result["expression"]["reason"] == "capability_blocked"
    assert secret_reason not in str(pulse_result)

    event_row = db.conn.execute(
        "SELECT status, action_summary FROM agent_will_pulse_events WHERE id = ?",
        (pulse_result["event_id"],),
    ).fetchone()
    assert tuple(event_row) == ("blocked", "capability_blocked")
    assert secret_reason not in str(tuple(event_row))


def test_real_inspirations_and_textual_payload_isolate_other_instance_and_relation_including_will(
    tmp_path, monkeypatch
):
    import hobby_art_engine as hae
    import instance_config

    monkeypatch.setattr(instance_config, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(hae, "IMAGE_GENERATION_ENABLED", False)
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_openbot")

    db = _db(tmp_path)
    _ensure_hobby_source_tables(db)
    db.register_agent_instance(instance_id="jung_v1", display_name="jung_v1", host_kind="native")
    db.register_agent_instance(instance_id="jung_openbot", display_name="jung_openbot", host_kind="openbot")
    db.conn.execute(
        "INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id) VALUES (?, ?, 'openbot', ?)",
        ("user-v2", "User V2", "chat-v2"),
    )
    rel_v2_target = db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id="user-v2",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    rel_v2_other = "rel-v2-other"
    rel_v1_other = "rel-v1-other"

    # Foreign rows use newer timestamps/ids so any missing filter leaks them over target rows.
    db.conn.executemany(
        """INSERT INTO conversations
           (user_id, user_name, agent_instance, relation_id, user_input, ai_response, timestamp)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            ("user-v2", "User V2", "jung_openbot", rel_v2_target, "CONV_V2_TARGET", "RESP_V2_TARGET", "2026-12-23 08:00:00"),
            ("user-v2", "User V2", "jung_openbot", rel_v2_other, "CONV_V2_OTHER_REL", "RESP_V2_OTHER_REL", "2026-12-23 09:00:00"),
            ("user-v2", "User V2", "jung_openbot", None, "CONV_V2_GLOBAL_NULL", "RESP_V2_GLOBAL_NULL", "2026-12-23 09:01:00"),
            ("user-v2", "User V2", "jung_v1", rel_v1_other, "CONV_V1_OTHER_REL", "RESP_V1_OTHER_REL", "2026-12-23 09:02:00"),
            ("user-v2", "User V2", "jung_v1", None, "CONV_V1_GLOBAL_NULL", "RESP_V1_GLOBAL_NULL", "2026-12-23 09:03:00"),
            ("user-v2", "User V2", None, None, "CONV_LEGACY_NULL_INST", "RESP_LEGACY_NULL_INST", "2026-12-23 09:04:00"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO agent_dreams
           (user_id, agent_instance, origin_relation_id, symbolic_theme, extracted_insight, dream_content)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            ("user-v2", "jung_openbot", rel_v2_target, "DREAM_V2_TARGET", "RES_V2_TARGET", "body"),
            ("user-v2", "jung_openbot", rel_v2_other, "DREAM_V2_OTHER_REL", "RES_V2_OTHER_REL", "body"),
            ("user-v2", "jung_openbot", None, "DREAM_V2_GLOBAL_NULL", "RES_V2_GLOBAL_NULL", "body"),
            ("user-v2", "jung_v1", rel_v1_other, "DREAM_V1_OTHER_REL", "RES_V1_OTHER_REL", "body"),
            ("user-v2", "jung_v1", None, "DREAM_V1_GLOBAL_NULL", "RES_V1_GLOBAL_NULL", "body"),
            ("user-v2", None, None, "DREAM_LEGACY_NULL_INST", "RES_LEGACY_NULL_INST", "body"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO rumination_insights
           (user_id, agent_instance, relation_id, symbol_content, question_content, full_message)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            ("user-v2", "jung_openbot", rel_v2_target, "RUM_V2_TARGET", "q", "RUM_MSG_V2_TARGET"),
            ("user-v2", "jung_openbot", rel_v2_other, "RUM_V2_OTHER_REL", "q", "RUM_MSG_V2_OTHER_REL"),
            ("user-v2", "jung_openbot", None, "RUM_V2_GLOBAL_NULL", "q", "RUM_MSG_V2_GLOBAL_NULL"),
            ("user-v2", "jung_v1", rel_v1_other, "RUM_V1_OTHER_REL", "q", "RUM_MSG_V1_OTHER_REL"),
            ("user-v2", "jung_v1", None, "RUM_V1_GLOBAL_NULL", "q", "RUM_MSG_V1_GLOBAL_NULL"),
            ("user-v2", None, None, "RUM_LEGACY_NULL_INST", "q", "RUM_MSG_LEGACY_NULL_INST"),
        ],
    )
    db.conn.executemany(
        """INSERT INTO agent_will_states
           (user_id, cycle_id, phase, agent_instance, relation_id, scope_kind, dominant_will, will_conflict, daily_text, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            ("user-v2", CYCLE, "world", "jung_openbot", rel_v2_target, "relation", "expressar", "WILL_CONFLICT_V2_TARGET", "WILL_TEXT_V2_TARGET", "2026-12-23 08:00:00"),
            ("user-v2", CYCLE, "world", "jung_openbot", rel_v2_other, "relation", "expressar", "WILL_CONFLICT_V2_OTHER_REL", "WILL_TEXT_V2_OTHER_REL", "2026-12-23 09:00:00"),
            ("user-v2", CYCLE, "world", "jung_openbot", None, "global", "expressar", "WILL_CONFLICT_V2_GLOBAL_NULL", "WILL_TEXT_V2_GLOBAL_NULL", "2026-12-23 09:01:00"),
            ("user-v2", CYCLE, "world", "jung_v1", rel_v1_other, "relation", "expressar", "WILL_CONFLICT_V1_OTHER_REL", "WILL_TEXT_V1_OTHER_REL", "2026-12-23 09:02:00"),
            ("user-v2", CYCLE, "world", "jung_v1", None, "global", "expressar", "WILL_CONFLICT_V1_GLOBAL_NULL", "WILL_TEXT_V1_GLOBAL_NULL", "2026-12-23 09:03:00"),
            ("user-v2", CYCLE, "world", None, None, "global", "expressar", "WILL_CONFLICT_LEGACY_NULL_INST", "WILL_TEXT_LEGACY_NULL_INST", "2026-12-23 09:04:00"),
        ],
    )
    db.conn.commit()

    prompts: list[str] = []

    def _fake_llm(prompt, **_kwargs):
        prompts.append(prompt)
        return '{"title": "Gesto V2", "summary": "Sinal breve e isolado."}'

    # Do NOT monkeypatch _build_inspirations or _compose_textual_art_payload; simulate only the LLM call.
    monkeypatch.setattr(hae, "get_llm_response", _fake_llm)
    monkeypatch.setattr(
        HobbyArtEngine,
        "_generate_image_with_openrouter",
        lambda *_a, **_k: pytest.fail("must not call openrouter image generator"),
    )
    monkeypatch.setattr(
        HobbyArtEngine,
        "_generate_image_with_minimax",
        lambda *_a, **_k: pytest.fail("must not call minimax image generator"),
    )

    from engines.instance_consciousness_scheduler import _InstanceDatabaseView

    result = HobbyArtEngine(
        _InstanceDatabaseView(db, "jung_openbot"), agent_instance="jung_openbot"
    ).generate_cycle_art(
        "user-v2",
        CYCLE,
        {"atmosphere": "serena"},
        scope={"agent_instance": "jung_openbot", "scope_kind": "relation", "relation_id": rel_v2_target},
        text_only=True,
    )

    assert result["success"] is True
    assert result["status"] == "text_only"
    assert len(prompts) == 1
    llm_prompt = prompts[0]

    for expected in (
        "CONV_V2_TARGET",
        "DREAM_V2_TARGET",
        "RUM_V2_TARGET",
        "WILL_CONFLICT_V2_TARGET",
        "WILL_TEXT_V2_TARGET",
    ):
        assert expected in llm_prompt, f"missing expected marker {expected}"

    combined = f"{llm_prompt}\n{result['title']}\n{result['summary']}\n{result['inspirations']}"
    for forbidden in (
        "CONV_V2_OTHER_REL",
        "CONV_V2_GLOBAL_NULL",
        "CONV_V1_OTHER_REL",
        "CONV_V1_GLOBAL_NULL",
        "CONV_LEGACY_NULL_INST",
        "DREAM_V2_OTHER_REL",
        "DREAM_V2_GLOBAL_NULL",
        "DREAM_V1_OTHER_REL",
        "DREAM_V1_GLOBAL_NULL",
        "DREAM_LEGACY_NULL_INST",
        "RUM_V2_OTHER_REL",
        "RUM_V2_GLOBAL_NULL",
        "RUM_V1_OTHER_REL",
        "RUM_V1_GLOBAL_NULL",
        "RUM_LEGACY_NULL_INST",
        "WILL_CONFLICT_V2_OTHER_REL",
        "WILL_CONFLICT_V2_GLOBAL_NULL",
        "WILL_CONFLICT_V1_OTHER_REL",
        "WILL_CONFLICT_V1_GLOBAL_NULL",
        "WILL_CONFLICT_LEGACY_NULL_INST",
        "WILL_TEXT_V2_OTHER_REL",
        "WILL_TEXT_V2_GLOBAL_NULL",
        "WILL_TEXT_V1_OTHER_REL",
        "WILL_TEXT_V1_GLOBAL_NULL",
        "WILL_TEXT_LEGACY_NULL_INST",
    ):
        assert forbidden not in combined, f"leaked forbidden marker {forbidden}"


def test_jung_openbot_proactivity_off_creates_no_outbox_and_calls_no_transport(tmp_path, monkeypatch):
    from engines.adapters.openbot_will_adapter import poll_outbox
    from engines.will_outbox import ensure_outbox_schema

    db = _db(tmp_path)
    ensure_outbox_schema(db)
    expr_engine = WillExpressionEngine(db)
    rel_v2 = _seed_instance_with_expressar(
        db, "jung_openbot", "lucas-v2", platform_id="chat-v2", proactivity=False
    )
    _stub_recalculate(monkeypatch)
    _stub_text_art_only(monkeypatch, marker="off")
    transport_calls: list[str] = []

    def _forbid_transport(_db, instance_id):
        transport_calls.append(instance_id)
        raise AssertionError(f"transport must not be called when proactivity is OFF ({instance_id})")

    # Scheduled pulse skips jung_openbot completely when proactivity_enabled=0.
    outcomes = sync_scheduled_will_pulses(
        db,
        master_enabled_fn=lambda: True,
        proactive_system_factory=_forbid_transport,
    )
    assert outcomes == []
    assert transport_calls == []
    assert db.conn.execute(
        "SELECT COUNT(*) FROM will_delivery_outbox WHERE agent_instance = 'jung_openbot'"
    ).fetchone()[0] == 0
    assert db.conn.execute(
        "SELECT COUNT(*) FROM will_expressions WHERE agent_instance = 'jung_openbot'"
    ).fetchone()[0] == 0

    # Even direct prepare of expressar_text_artifact does not enqueue outbox or call transport.
    scope = {"agent_instance": "jung_openbot", "scope_kind": "relation", "relation_id": rel_v2}
    prepared = expr_engine.prepare(
        user_id="lucas-v2",
        cycle_id=CYCLE,
        will_name="expressar",
        scope=scope,
        prepare_capability=lambda cap: {
            "status": "prepared",
            "payload": {"title": "Gesto OFF", "summary": "Sem transporte."},
            "artifact_ref": None,
            "summary": "Gesto OFF",
            "capability_key": cap["capability_key"],
        },
    )
    assert prepared["expression"]["capability_key"] == "expressar_text_artifact"
    assert transport_calls == []
    assert db.conn.execute(
        "SELECT COUNT(*) FROM will_delivery_outbox WHERE agent_instance = 'jung_openbot'"
    ).fetchone()[0] == 0

    # Outbox poll adapter also refuses delivery while proactivity is OFF.
    polled = poll_outbox(
        db,
        agent_instance="jung_openbot",
        participant_user_id="lucas-v2",
        relation_id=rel_v2,
    )
    assert polled == {
        "status": "disabled",
        "reason": "proactivity_disabled",
        "agent_instance": "jung_openbot",
        "items": [],
        "count": 0,
    }
