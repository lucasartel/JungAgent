"""End-to-end regression tests proving Will pulse generation to OpenBot outbox
continues working with TELEGRAM_NON_REPLY_ENABLED off and zero Telegram sends.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_telegram_non_reply_kill_switch import _fake_http_module


@pytest.mark.parametrize("will_name", ["relacionar", "saber", "expressar"])
def test_will_pulse_to_openbot_outbox_works_with_telegram_disabled(
    tmp_path, monkeypatch, will_name
):
    """End-to-end proof: with TELEGRAM_NON_REPLY_ENABLED=false, real Will pulse
    generation enqueues into will_delivery_outbox and OpenBot claims/confirms
    delivery for relacionar, saber, and expressar with zero Telegram sends.
    """
    import json

    for mod_name, attr in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
        mod = sys.modules.get(mod_name)
        if mod is None:
            mod = types.ModuleType(mod_name)
            monkeypatch.setitem(sys.modules, mod_name, mod)
        if not hasattr(mod, attr):
            monkeypatch.setattr(mod, attr, type(attr, (), {}), raising=False)

    import hobby_art_engine
    import jung_proactive_advanced
    from engines.adapters.openbot_will_adapter import confirm_delivery, poll_outbox
    from engines.instance_consciousness_scheduler import _InstanceDatabaseView
    from engines.will_pulse_scheduler_instances import sync_scheduled_will_pulses
    from jung_proactive_advanced import ProactiveAdvancedSystem
    from tests.m2_transport_identity_support import _db
    from will_pressure import WillPressureEngine

    monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", "false")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")

    http_calls: list = []
    fake_http = _fake_http_module(http_calls)

    instance_id = "jung_openbot"
    user_id = f"openbot-user-{will_name}"
    cycle_id = "2026-12-23"

    db = _db(tmp_path)
    db.register_agent_instance(
        instance_id=instance_id, display_name="Jung OpenBot", host_kind="openbot"
    )
    db.update_agent_instance_proactivity(instance_id, True)
    db.conn.execute(
        """INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id)
           VALUES (?, ?, 'openbot', ?)""",
        (user_id, f"User {will_name}", "424242"),
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS proactive_approaches (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT,
            archetype_primary TEXT, archetype_secondary TEXT, knowledge_domain TEXT,
            topic_extracted TEXT, autonomous_insight TEXT, complexity_score REAL,
            facts_used TEXT, timestamp TEXT
        )"""
    )
    db.conn.commit()
    relation_id = db.register_agent_relation(
        agent_instance=instance_id,
        participant_user_id=user_id,
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )

    scoped_db = _InstanceDatabaseView(db, instance_id)
    setup_engine = WillPressureEngine(scoped_db, agent_instance=instance_id)
    state = setup_engine._get_or_create_state(
        user_id=user_id,
        cycle_id=cycle_id,
        relation_id=relation_id,
        agent_instance=instance_id,
        scope_kind="relation",
    )
    pressures = {"saber": 10.0, "relacionar": 10.0, "expressar": 10.0}
    pressures[will_name] = 90.0
    setup_engine._update_state(
        state["id"],
        saber_pressure=pressures["saber"],
        relacionar_pressure=pressures["relacionar"],
        expressar_pressure=pressures["expressar"],
        dominant_pressure=will_name,
        threshold_crossed=1,
    )

    monkeypatch.setattr(
        WillPressureEngine,
        "recalculate_pressure",
        lambda self, **kwargs: self._get_or_create_state(
            user_id=kwargs["user_id"],
            cycle_id=cycle_id,
            relation_id=kwargs.get("relation_id"),
            agent_instance=kwargs.get("agent_instance"),
            scope_kind=kwargs.get("scope_kind"),
        ),
    )

    llm_calls: list = []
    if will_name == "relacionar":
        def _fake_send_to_xai(prompt, **kwargs):
            llm_calls.append(("xai", kwargs))
            return json.dumps(
                {
                    "text": "Lembrei da conversa aberta. Como isso segue ecoando hoje?",
                    "topic": "vinculo aberto",
                    "message_type": "pressure_relational",
                },
                ensure_ascii=False,
            )

        monkeypatch.setattr(jung_proactive_advanced, "send_to_xai", _fake_send_to_xai)
    elif will_name == "saber":
        monkeypatch.setattr(
            WillPressureEngine,
            "_world_fetcher",
            lambda self, agent_instance=None: SimpleNamespace(
                get_world_state=lambda **kw: {
                    "knowledge_source_decision": "latent_sufficient",
                    "knowledge_gap": {"target_area": "philosophy"},
                    "work_seeds": [],
                }
            ),
        )
    elif will_name == "expressar":
        monkeypatch.setattr(
            WillPressureEngine,
            "_world_fetcher",
            lambda self, agent_instance=None: SimpleNamespace(
                get_world_state=lambda **kw: {}
            ),
        )
        monkeypatch.setattr(
            hobby_art_engine.HobbyArtEngine,
            "generate_cycle_art",
            lambda self, **kw: {
                "success": True,
                "status": "text_only",
                "title": "Estudo em Cinza",
                "summary": "Sintese textual do ciclo para entrega OpenBot.",
                "provider": "mock_art",
            },
        )

    with patch.dict(sys.modules, {"httpx": fake_http, "requests": fake_http}):
        outcomes = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda sdb, _inst: ProactiveAdvancedSystem(sdb),
        )
        assert len(outcomes) == 1
        assert outcomes[0]["status"] == "triggered"
        assert outcomes[0]["winner"] == will_name
        outbox_id = outcomes[0]["outbox_id"]
        assert outbox_id is not None

        if will_name == "relacionar":
            assert len(llm_calls) == 1

        pending = db.conn.execute(
            "SELECT status, will_name, payload_json FROM will_delivery_outbox WHERE id = ?",
            (outbox_id,),
        ).fetchone()
        assert pending[0] == "pending"
        assert pending[1] == will_name
        payload = json.loads(pending[2])
        assert (payload.get("text") or "").strip()

        polled = poll_outbox(
            db,
            agent_instance=instance_id,
            participant_user_id=user_id,
            relation_id=relation_id,
            limit=5,
        )
        assert polled["status"] == "ok"
        assert polled["count"] == 1
        assert polled["items"][0]["outbox_id"] == outbox_id

        acked = confirm_delivery(
            db,
            agent_instance=instance_id,
            participant_user_id=user_id,
            relation_id=relation_id,
            outbox_id=outbox_id,
            message_ids=[f"openbot-{will_name}-1"],
        )
        assert acked["status"] == "delivered"

    row = db.conn.execute(
        """SELECT o.status, o.receipt_json, e.status
           FROM will_delivery_outbox o
           JOIN will_expressions e ON e.id = o.will_expression_id
           WHERE o.id = ?""",
        (outbox_id,),
    ).fetchone()
    assert row[0] == "delivered"
    receipt = json.loads(row[1])
    assert receipt["transport"] == "openbot"
    assert receipt["recipient_id"] == relation_id
    assert receipt["message_ids"] == [f"openbot-{will_name}-1"]
    assert row[2] == "completed"
    assert http_calls == []
