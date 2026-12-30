import sqlite3
import threading
from datetime import datetime, timedelta, timezone

from engines.instance_consciousness_scheduler import (
    _claim_lease,
    _release_lease,
    ensure_scheduler_schema,
    scheduled_instance_ids,
    sync_scheduled_instances,
)


class _DB:
    def __init__(self, rows):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._lock = threading.RLock()
        self.rows = rows

    def list_agent_instances(self, *, status=None):
        return [row for row in self.rows if status is None or row["status"] == status]


def test_scheduler_keeps_legacy_instance_and_requires_persisted_opt_in_for_others():
    db = _DB([
        {"instance_id": "jung_v1", "status": "active", "consciousness_loop_enabled": 0},
        {"instance_id": "test_alpha", "status": "active", "consciousness_loop_enabled": 0},
        {"instance_id": "test_beta", "status": "active", "consciousness_loop_enabled": 1},
        {"instance_id": "test_paused", "status": "paused", "consciousness_loop_enabled": 1},
    ])
    assert scheduled_instance_ids(db, legacy_instance="jung_v1") == ["jung_v1", "test_beta"]


def test_scheduler_isolates_instance_view_and_continues_after_failure():
    db = _DB([
        {"instance_id": "alpha", "status": "active", "consciousness_loop_enabled": 1},
        {"instance_id": "beta", "status": "active", "consciousness_loop_enabled": 1},
    ])
    seen = []

    class Manager:
        def __init__(self, scoped_db, instance_id):
            assert scoped_db.agent_instance == instance_id
            seen.append(instance_id)

        def sync_loop(self, *_args):
            if self_instance[0] == "alpha" and failures["alpha"]:
                failures["alpha"] = False
                raise RuntimeError("synthetic failure")
            return {"action": "advanced"}

    self_instance = [None]
    failures = {"alpha": True}
    def factory(scoped_db, instance_id):
        self_instance[0] = instance_id
        return Manager(scoped_db, instance_id)

    outcomes = sync_scheduled_instances(db, legacy_instance="legacy", manager_factory=factory)
    assert [outcome["status"] for outcome in outcomes] == ["failed", "completed"]
    assert seen == ["alpha", "beta"]
    assert outcomes[1]["result"]["action"] == "advanced"

    retry_outcomes = sync_scheduled_instances(db, legacy_instance="legacy", manager_factory=factory)
    assert [outcome["status"] for outcome in retry_outcomes] == ["completed", "completed"]
    assert seen == ["alpha", "beta", "alpha", "beta"]


def test_scheduler_lease_is_exclusive_and_expired_lease_recovers():
    db = _DB([])
    ensure_scheduler_schema(db)
    assert _claim_lease(db, "alpha", "owner-a")
    assert not _claim_lease(db, "alpha", "owner-b")
    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db.conn.execute(
        "UPDATE consciousness_loop_scheduler_leases SET lease_until=? WHERE agent_instance=?",
        (expired, "alpha"),
    )
    db.conn.commit()
    assert _claim_lease(db, "alpha", "owner-b")
    _release_lease(db, "alpha", "owner-b")
    assert _claim_lease(db, "alpha", "owner-c")


def test_world_sources_keep_instance_caches_separate(tmp_path):
    from world_consciousness import WorldConsciousnessFetcher

    alpha = WorldConsciousnessFetcher(cache_dir=str(tmp_path), agent_instance="alpha")
    beta = WorldConsciousnessFetcher(cache_dir=str(tmp_path), agent_instance="beta")
    assert alpha.cache_file != beta.cache_file
    assert alpha.history_file != beta.history_file
    assert alpha.agent_instance == "alpha"
    assert beta.agent_instance == "beta"


def test_scheduler_respects_telegram_phase_notification_flag_with_safe_default():
    db = _DB([
        {
            "instance_id": "jung_v1",
            "status": "active",
            "consciousness_loop_enabled": 1,
            "telegram_phase_notifications_enabled": 0,
        },
        {
            "instance_id": "jung_openbot",
            "status": "active",
            "consciousness_loop_enabled": 1,
            "telegram_phase_notifications_enabled": 0,
        },
        {
            "instance_id": "other_absent",
            "status": "active",
            "consciousness_loop_enabled": 1,
        },
        {
            "instance_id": "other_enabled",
            "status": "active",
            "consciousness_loop_enabled": 1,
            "telegram_phase_notifications_enabled": 1,
        },
    ])
    calls = []

    class Manager:
        def __init__(self, scoped_db, instance_id):
            self.instance_id = instance_id

        def sync_loop(self, trigger_source, notify_admin):
            calls.append((self.instance_id, trigger_source, notify_admin))
            return {"action": "noop"}

    outcomes = sync_scheduled_instances(db, legacy_instance="jung_v1", manager_factory=Manager)
    assert [outcome["status"] for outcome in outcomes] == ["completed"] * 4
    assert calls == [
        ("jung_v1", "scheduled_trigger", False),
        ("jung_openbot", "scheduled_trigger", False),
        ("other_absent", "scheduled_trigger", False),
        ("other_enabled", "scheduled_trigger", True),
    ]


def test_execute_phase_skips_telegram_notifications_by_default_and_after_migration(tmp_path):
    from consciousness_loop import CONSECUTIVE_FAILURE_ALERT_THRESHOLD, ConsciousnessLoopManager
    from tests.m2_transport_identity_support import _db

    db = _db(tmp_path)
    db.register_agent_instance(
        instance_id="jung_v1", display_name="Jung v1", host_kind="native"
    )
    db.register_agent_instance(
        instance_id="jung_openbot", display_name="Jung OpenBot", host_kind="openbot"
    )
    db.register_agent_instance(
        instance_id="explicit_on", display_name="Explicit On", host_kind="native"
    )
    db.update_agent_instance_telegram_phase_notifications("explicit_on", True)

    def _run_with_spy(instance_id, phase_key, *, notify_admin=True, fail=False):
        manager = ConsciousnessLoopManager(db, agent_instance=instance_id)
        calls = []
        manager._notify_admin = lambda result: calls.append(("phase", result["phase"]))
        manager._notify_admin_knowledge_journal = lambda result: calls.append(("knowledge", result["phase"]))
        manager._notify_admin_hobby_art = lambda result: calls.append(("hobby", result["phase"]))
        if fail:
            manager._count_consecutive_phase_failures = lambda _phase: CONSECUTIVE_FAILURE_ALERT_THRESHOLD - 1
            manager._run_identity_phase = lambda _result: (_ for _ in ()).throw(RuntimeError("synthetic failure"))
        else:
            def _ok(result):
                result["status"] = "completed"
                result["warnings"] = []
                result["output_summary"] = "ok"
                return result
            manager._run_world_phase = _ok
            manager._run_hobby_phase = _ok
        manager.execute_phase(phase_key, "2026-12-20-cycle", notify_admin=notify_admin, allow_retired_phase=True)
        return calls

    # Without explicit 1, instances suppress phase, knowledge journal, hobby art, and failure alerts.
    assert _run_with_spy("jung_openbot", "world") == []
    assert _run_with_spy("jung_openbot", "hobby") == []
    assert _run_with_spy("jung_openbot", "identity", notify_admin=False, fail=True) == []
    assert _run_with_spy("jung_v1", "world") == []
    assert _run_with_spy("unregistered_legacy", "world") == []

    # Only explicit 1 sends phase, knowledge journal, hobby art, and failure alerts.
    assert _run_with_spy("explicit_on", "world") == [("phase", "world"), ("knowledge", "world")]
    assert _run_with_spy("explicit_on", "hobby") == [("phase", "hobby"), ("hobby", "hobby")]
    assert _run_with_spy("explicit_on", "identity", notify_admin=False, fail=True) == [("phase", "identity")]

    # After migrating an existing table without the column, jung_v1 still does NOT send.
    db.conn.execute("ALTER TABLE agent_instances DROP COLUMN telegram_phase_notifications_enabled")
    db.conn.commit()
    db._init_agent_instances_schema()
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    assert _run_with_spy("jung_v1", "world") == []

    # After migrating a legacy table that already had the column with DEFAULT 1,
    # inherited/pre-upgrade 1s are reset to 0 once; post-migration opt-in persists.
    db.conn.execute("DELETE FROM agent_instance_schema_migrations")
    db.conn.execute(
        "UPDATE agent_instances SET telegram_phase_notifications_enabled = 1 WHERE instance_id = 'jung_v1'"
    )
    db.conn.commit()
    db._init_agent_instances_schema()
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    assert _run_with_spy("jung_v1", "world") == []
    db.update_agent_instance_telegram_phase_notifications("explicit_on", True)
    db._init_agent_instances_schema()
    assert db.get_agent_instance("explicit_on")["telegram_phase_notifications_enabled"] == 1
    assert _run_with_spy("explicit_on", "world") == [("phase", "world"), ("knowledge", "world")]


def test_consecutive_failures_with_channel_disabled_send_nothing_and_call_no_llm(
    tmp_path, monkeypatch
):
    import sys
    import types
    from unittest.mock import patch

    from consciousness_loop import CONSECUTIVE_FAILURE_ALERT_THRESHOLD, ConsciousnessLoopManager
    from tests.m2_transport_identity_support import _db

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    db = _db(tmp_path)
    db.register_agent_instance(
        instance_id="jung_v1", display_name="Jung v1", host_kind="native"
    )
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    db.conn.execute(
        "INSERT OR REPLACE INTO users (user_id, user_name, platform_id) VALUES (?, ?, ?)",
        ("admin", "Admin", "12345"),
    )
    db.conn.commit()

    http_calls = []
    llm_calls = []

    fake_httpx = types.ModuleType("httpx")
    fake_httpx.post = lambda *a, **kw: http_calls.append(("post", a, kw))
    fake_httpx.get = lambda *a, **kw: http_calls.append(("get", a, kw))

    fake_llm_mod = types.ModuleType("llm_providers")
    fake_llm_mod.create_llm_provider = lambda *a, **kw: llm_calls.append((a, kw))

    manager = ConsciousnessLoopManager(db, agent_instance="jung_v1")
    manager.admin_user_id = "admin"
    manager._count_consecutive_phase_failures = (
        lambda _phase: CONSECUTIVE_FAILURE_ALERT_THRESHOLD - 1
    )
    manager._run_identity_phase = lambda _result: (_ for _ in ()).throw(
        RuntimeError("synthetic failure")
    )

    with patch.dict(sys.modules, {"httpx": fake_httpx, "llm_providers": fake_llm_mod}):
        result = manager.execute_phase("identity", "2026-12-23-cycle", notify_admin=False)

    assert result["status"] == "failed"
    assert http_calls == []
    assert llm_calls == []
