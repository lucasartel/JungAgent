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
