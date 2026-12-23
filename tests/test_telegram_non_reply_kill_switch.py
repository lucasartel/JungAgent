"""Offline regression tests for the central Telegram non-reply kill switch.

Covers every platform-initiated outbound Telegram path (phase alerts, failure
alerts, dream notices, hobby art, knowledge journal, rumination insights,
rumination scheduler dream photo, work ticket notices, controlled_action
admin_communicate, will Telegram delivery, manual proactive trigger, and
proactive advanced message generation) plus preservation of direct user replies.
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import sqlite3
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import security_config


def _load_isolated(name: str, rel_path: str):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _fake_http_module(calls: list):
    class _Resp:
        def __init__(self, status_code: int = 200, text: str = "ok"):
            self.status_code = status_code
            self.text = text
            self.content = b"img"
            self.headers = {"content-type": "image/png"}

        def raise_for_status(self):
            return None

    def _post(*args, **kwargs):
        calls.append(("post", args, kwargs))
        return _Resp()

    def _get(*args, **kwargs):
        calls.append(("get", args, kwargs))
        return _Resp()

    mod = types.ModuleType("http_stub")
    mod.post = _post
    mod.get = _get
    return mod


def test_security_config_flag_defaults_off_and_logs_content_free(monkeypatch, caplog):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)
    assert security_config.telegram_non_reply_enabled() is False

    for val in ("", "0", "false", "no", "off", "maybe", "enabled"):
        monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", val)
        assert security_config.telegram_non_reply_enabled() is False

    with caplog.at_level(logging.INFO):
        assert security_config.allow_telegram_non_reply("unit_test_path") is False
    assert any(
        "TELEGRAM OUTBOUND blocked: path=unit_test_path reason=telegram_non_reply_disabled"
        in rec.message
        for rec in caplog.records
    )

    for val in ("1", "true", "TRUE", "yes", "on"):
        monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", val)
        assert security_config.telegram_non_reply_enabled() is True
        assert security_config.allow_telegram_non_reply("unit_test_path") is True


def test_consciousness_loop_blocks_all_outbound_including_failure_alert_and_download(
    monkeypatch, caplog
):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    http_calls: list = []
    fake_httpx = _fake_http_module(http_calls)

    from consciousness_loop import CONSECUTIVE_FAILURE_ALERT_THRESHOLD, ConsciousnessLoopManager

    loop = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    loop.db = SimpleNamespace(
        conn=sqlite3.connect(":memory:"),
        mark_dream_delivered=lambda _id: pytest.fail("must not mark dream delivered when blocked"),
    )
    loop.db.conn.row_factory = sqlite3.Row
    loop.db.conn.execute("CREATE TABLE users (user_id TEXT, platform_id TEXT)")
    loop.db.conn.execute("INSERT INTO users VALUES ('admin', '12345')")
    loop.admin_user_id = "admin"
    loop.agent_instance = "jung_v1"

    with patch.dict(sys.modules, {"httpx": fake_httpx}), caplog.at_level(logging.INFO):
        loop._notify_admin({"phase": "world", "status": "completed"})
        assert loop._send_admin_message("fake-token", "12345", "secret text") is None
        assert (
            loop._send_admin_photo(
                fake_httpx, "fake-token", "12345", "https://example.invalid/a.png", "cap"
            )
            is None
        )
        assert (
            loop._notify_admin_dream(
                {
                    "id": 9,
                    "cycle_id": "c1",
                    "symbolic_theme": "private theme",
                    "dream_content": "private dream content",
                    "image_url": "https://example.invalid/d.png",
                }
            )
            is False
        )
        loop._notify_admin_hobby_art(
            {
                "cycle_id": "c1",
                "raw_result": {
                    "hobby_art": {
                        "image_url": "https://example.invalid/art.png",
                        "title": "Art",
                        "summary": "Summary",
                    }
                },
            }
        )
        loop._notify_admin_knowledge_journal(
            {
                "cycle_id": "c1",
                "raw_result": {
                    "world_state": {
                        "knowledge_journal_entry": "private journal",
                        "knowledge_source_decision": "web_required",
                    }
                },
            }
        )

    assert http_calls == []
    assert "private dream content" not in caplog.text
    assert "private journal" not in caplog.text
    assert "secret text" not in caplog.text

    # Failure alert path inside execute_phase also stays silent when switch is off.
    from tests.m2_transport_identity_support import _db
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db = _db(Path(tmp))
        db.conn.execute(
            "INSERT OR REPLACE INTO users (user_id, user_name, platform_id) VALUES (?, ?, ?)",
            ("admin", "Admin", "12345"),
        )
        db.conn.commit()
        manager = ConsciousnessLoopManager(db, agent_instance="jung_v1")
        manager.admin_user_id = "admin"
        manager._count_consecutive_phase_failures = (
            lambda _phase: CONSECUTIVE_FAILURE_ALERT_THRESHOLD - 1
        )
        manager._run_identity_phase = lambda _result: (_ for _ in ()).throw(
            RuntimeError("synthetic failure")
        )
        with patch.dict(sys.modules, {"httpx": fake_httpx}):
            manager.execute_phase("identity", "2026-12-23-cycle", notify_admin=False)
        assert http_calls == []

        # Explicit opt-in enables sending again.
        monkeypatch.setenv("TELEGRAM_NON_REPLY_ENABLED", "true")
        with patch.dict(sys.modules, {"httpx": fake_httpx}):
            manager._notify_admin(
                {
                    "phase": "world",
                    "cycle_id": "c1",
                    "trigger_source": "test",
                    "status": "completed",
                    "duration_ms": 10,
                    "output_summary": "ok",
                    "warnings": [],
                    "errors": [],
                    "artifacts_created": [],
                }
            )
        assert len(http_calls) == 1
        assert http_calls[0][0] == "post"


def test_rumination_insight_delivery_and_chunks_block_without_db_mutation(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    req_calls: list = []
    fake_requests = _fake_http_module(req_calls)

    from jung_rumination import RuminationEngine

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY, platform_id TEXT)")
    conn.execute("INSERT INTO users VALUES ('admin', '12345')")
    conn.execute(
        "CREATE TABLE rumination_insights (id INTEGER PRIMARY KEY, status TEXT, delivered_at TEXT)"
    )
    conn.execute("INSERT INTO rumination_insights VALUES (1, 'ready', NULL)")
    conn.commit()

    saved_convs = []
    engine = RuminationEngine.__new__(RuminationEngine)
    engine.db = SimpleNamespace(
        conn=conn,
        get_user=lambda _uid: {"user_id": "admin", "user_name": "Admin"},
        save_conversation=lambda **kwargs: saved_convs.append(kwargs),
    )

    with patch.dict(sys.modules, {"requests": fake_requests}):
        delivered = engine._deliver_insight(
            {"id": 1, "user_id": "admin", "full_message": "private insight"}
        )
        chunk_sent = engine._send_telegram_text_chunks("fake-token", "12345", "private chunk")

    assert delivered is None
    assert chunk_sent is False
    assert req_calls == []
    assert saved_convs == []
    status = conn.execute("SELECT status FROM rumination_insights WHERE id = 1").fetchone()[0]
    assert status == "ready"


def test_rumination_scheduler_skips_dream_telegram_photo(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)
    monkeypatch.setenv("TELEGRAM_TOKEN", "fake-token")
    http_calls: list = []
    fake_httpx = _fake_http_module(http_calls)

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE agent_dreams (id INTEGER PRIMARY KEY, image_url TEXT)")
    conn.execute("INSERT INTO agent_dreams VALUES (1, 'https://example.invalid/dream.png')")
    conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY, telegram_id TEXT)")
    conn.execute("INSERT INTO users VALUES ('admin', '12345')")
    conn.execute("CREATE TABLE consciousness_loop_state (id INTEGER PRIMARY KEY, user_id TEXT, cycle_id TEXT)")
    conn.commit()

    class _FakeDB:
        def __init__(self):
            self.conn = conn

        def get_latest_dream_insight(self, _uid):
            return {"id": 1, "symbolic_theme": "t", "extracted_insight": "i"}

        def close(self):
            return None

    class _FakeRumination:
        def __init__(self, _db):
            pass

        def digest(self, _uid):
            return {}

        def check_and_deliver(self, _uid):
            return None

        def get_stats(self, _uid):
            return {
                "fragments_total": 0,
                "fragments_unprocessed": 0,
                "tensions_total": 0,
                "tensions_open": 0,
                "tensions_maturing": 0,
                "tensions_ready": 0,
                "insights_total": 0,
                "insights_ready": 0,
                "insights_delivered": 0,
            }

    class _FakeDreamEngine:
        def __init__(self, _db):
            pass

        def generate_dream(self, _uid):
            return True

    fake_jung_core = types.ModuleType("jung_core")
    fake_jung_core.HybridDatabaseManager = _FakeDB
    fake_rum_mod = types.ModuleType("jung_rumination")
    fake_rum_mod.RuminationEngine = _FakeRumination
    fake_dream_mod = types.ModuleType("dream_engine")
    fake_dream_mod.DreamEngine = _FakeDreamEngine
    fake_will_mod = types.ModuleType("will_engine")
    fake_will_mod.WillEngine = lambda _db: SimpleNamespace(
        refresh_cycle_state=lambda *a, **kw: {"status": "ok"}
    )
    fake_builder_mod = types.ModuleType("agent_identity_context_builder")
    fake_builder_mod.AgentIdentityContextBuilder = lambda _db: SimpleNamespace(
        build_current_mind_state=lambda **kw: {}
    )
    fake_world_mod = types.ModuleType("world_consciousness")
    fake_world_mod.world_consciousness = SimpleNamespace(get_world_state=lambda: {})

    with patch.dict(
        sys.modules,
        {
            "httpx": fake_httpx,
            "jung_core": fake_jung_core,
            "jung_rumination": fake_rum_mod,
            "dream_engine": fake_dream_mod,
            "will_engine": fake_will_mod,
            "agent_identity_context_builder": fake_builder_mod,
            "world_consciousness": fake_world_mod,
        },
    ):
        sched = _load_isolated("rumination_scheduler_kill_test", "rumination_scheduler.py")
        sched.run_rumination_job()

    assert http_calls == []


def test_work_autonomy_blocks_new_ticket_notification(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    http_calls: list = []
    fake_httpx = _fake_http_module(http_calls)

    from work.autonomy import WorkAutonomyMixin

    engine = WorkAutonomyMixin.__new__(WorkAutonomyMixin)
    engine.db = SimpleNamespace(conn=sqlite3.connect(":memory:"))
    engine.admin_user_id = "admin"
    engine._get_admin_chat_id = lambda: "12345"

    with patch.dict(sys.modules, {"httpx": fake_httpx}):
        assert engine.notify_admin_new_tickets([1, 2]) is False
    assert http_calls == []


def test_controlled_action_blocks_admin_communicate_sends(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    http_calls: list = []
    fake_httpx = _fake_http_module(http_calls)

    runner_mod = _load_isolated("controlled_action_kill_test", "engines/controlled_action.py")
    runner = runner_mod.ControlledActionRunner.__new__(runner_mod.ControlledActionRunner)
    runner._get_admin_chat_id = lambda: "12345"

    with patch.dict(sys.modules, {"httpx": fake_httpx}):
        assert runner._send_telegram_message("hello admin") is False
        for handler in (
            runner._handle_pose_strategic_question,
            runner._handle_proactive_check_in,
            runner._handle_follow_up_theme,
        ):
            with pytest.raises(RuntimeError, match="telegram_send_failed"):
                handler({}, "admin")

    assert http_calls == []


def test_main_will_delivery_via_telegram_fails_closed(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)

    sent = []

    class _FakeBot:
        async def send_message(self, **kwargs):
            sent.append(("message", kwargs))
            return SimpleNamespace(message_id=1)

        async def send_photo(self, **kwargs):
            sent.append(("photo", kwargs))
            return SimpleNamespace(message_id=2)

    # Extract and exec only the helper to avoid importing FastAPI/Chroma startup side effects.
    import ast

    src = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn_node = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_send_will_delivery_via_telegram"
    )
    ns = {
        "allow_telegram_non_reply": security_config.allow_telegram_non_reply,
        "logger": logging.getLogger("main_test"),
        "Dict": dict,
        "Optional": object,
    }
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "main.py", "exec"), ns)
    fn = ns["_send_will_delivery_via_telegram"]

    with pytest.raises(RuntimeError, match="telegram_non_reply_disabled"):
        asyncio.run(fn(_FakeBot(), {"platform_id": 42, "text": "hello"}))
    assert sent == []


def test_trigger_proactive_messages_skips_llm_and_send(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)

    class _FakeRouter:
        def __init__(self, *args, **kwargs):
            pass

        def post(self, *args, **kwargs):
            return lambda fn: fn

    fake_fastapi = types.ModuleType("fastapi")
    fake_fastapi.APIRouter = _FakeRouter
    fake_fastapi.Depends = lambda x=None: x
    fake_fastapi.HTTPException = Exception
    fake_fastapi.Request = object
    fake_responses = types.ModuleType("fastapi.responses")
    fake_responses.JSONResponse = lambda content, status_code=200: content
    fake_auth = types.ModuleType("admin_web.auth.middleware")
    fake_auth.require_master = lambda: {"role": "master"}

    llm_calls = []
    sent = []

    class _FakeBot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    fake_bot_state = SimpleNamespace(
        db=SimpleNamespace(get_all_users=lambda: [{"user_id": "u1", "platform_id": "42"}]),
        proactive=SimpleNamespace(
            check_and_generate_advanced_message=lambda **kw: llm_calls.append(kw) or "hi"
        ),
    )
    fake_tb = types.ModuleType("telegram_bot")
    fake_tb.bot_state = fake_bot_state

    with patch.dict(
        sys.modules,
        {
            "fastapi": fake_fastapi,
            "fastapi.responses": fake_responses,
            "admin_web.auth.middleware": fake_auth,
            "telegram_bot": fake_tb,
        },
    ):
        routes = _load_isolated("trigger_routes_kill_test", "admin_web/routes/trigger_routes.py")
        monkeypatch.setattr(routes, "proactive_messages_enabled", lambda: True)
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(telegram_app=SimpleNamespace(bot=_FakeBot())))
        )
        result = asyncio.run(routes.trigger_proactive_messages(request, admin={"role": "master"}))

    assert result["status"] == "skipped"
    assert llm_calls == []
    assert sent == []


def test_proactive_advanced_message_skips_llm_when_switch_off(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)

    from jung_proactive_advanced import ProactiveAdvancedSystem

    system = ProactiveAdvancedSystem.__new__(ProactiveAdvancedSystem)
    system._refresh_runtime_settings = lambda: None
    system.db = SimpleNamespace(
        get_user=lambda _uid: pytest.fail("must not read user or call LLM when blocked"),
        get_user_conversations=lambda *_a, **_kw: pytest.fail("must not query conversations"),
    )

    with patch("jung_proactive_advanced.proactive_messages_enabled", return_value=True):
        assert system.check_and_generate_advanced_message("user-1", "User One") is None


def test_telegram_bot_direct_user_replies_remain_active(monkeypatch):
    monkeypatch.delenv("TELEGRAM_NON_REPLY_ENABLED", raising=False)

    tb_source = (ROOT / "telegram_bot.py").read_text(encoding="utf-8")
    assert "allow_telegram_non_reply" not in tb_source
    assert "telegram_non_reply_enabled" not in tb_source
    assert "TELEGRAM_NON_REPLY_ENABLED" not in tb_source

    import ast

    tree = ast.parse(tb_source)
    fn_node = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_reply_instance_private"
    )
    ns = {"Update": object}
    exec(compile(ast.Module(body=[fn_node], type_ignores=[]), "telegram_bot.py", "exec"), ns)
    replies = []

    class _FakeMessage:
        async def reply_text(self, text):
            replies.append(text)

    asyncio.run(ns["_reply_instance_private"](SimpleNamespace(message=_FakeMessage())))
    assert len(replies) == 1


@pytest.mark.parametrize("will_name", ["relacionar", "saber", "expressar"])
def test_will_pulse_to_openbot_outbox_works_with_telegram_disabled(
    tmp_path, monkeypatch, will_name
):
    """End-to-end proof: with TELEGRAM_NON_REPLY_ENABLED=false, real Will pulse
    generation enqueues into will_delivery_outbox and OpenBot claims/confirms
    delivery for relacionar, saber, and expressar with zero Telegram sends.
    """
    import json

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
