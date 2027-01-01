"""Registry and master-cockpit coverage for agent_instance records."""
from __future__ import annotations

import asyncio
import sqlite3
import sys
import types
import pytest
import importlib.util
from pathlib import Path
from types import SimpleNamespace

from tests.m2_transport_identity_support import _db, _register, _issued
from core.db.agent_instances import INSTANCE_STATUSES
from engines.transport_identity import revoke_transport_credential

def _install_route_test_stubs(monkeypatch):
    """Install private FastAPI stubs for the route test, then restore sys.modules."""
    fastapi = types.ModuleType("fastapi")

    class StubHTTPException(Exception):
        def __init__(self, status_code=500, detail=None, headers=None):
            self.status_code = status_code
            self.detail = detail
            self.headers = headers or {}
            super().__init__(detail)

    class StubRouter:
        def __init__(self, *args, **kwargs):
            self.routes = []
        def get(self, *args, **kwargs):
            return lambda function: function
        def post(self, *args, **kwargs):
            return lambda function: function

    fastapi.Request = object
    fastapi.HTTPException = StubHTTPException
    fastapi.status = types.SimpleNamespace(
        HTTP_401_UNAUTHORIZED=401, HTTP_403_FORBIDDEN=403,
        HTTP_500_INTERNAL_SERVER_ERROR=500,
    )
    fastapi.Depends = lambda value=None: value
    fastapi.Form = lambda default=None, *args, **kwargs: default
    fastapi.APIRouter = StubRouter

    responses = types.ModuleType("fastapi.responses")

    class StubRedirectResponse:
        def __init__(self, url, status_code=303):
            self.url = url
            self.status_code = status_code

    responses.RedirectResponse = StubRedirectResponse
    responses.HTMLResponse = object
    templating = types.ModuleType("fastapi.templating")

    class StubTemplates:
        def __init__(self, *args, **kwargs):
            pass

    templating.Jinja2Templates = StubTemplates
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses)
    monkeypatch.setitem(sys.modules, "fastapi.templating", templating)
    return fastapi


def test_agent_instance_schema_seed_is_idempotent_and_preserves_manual_edits(tmp_path, monkeypatch):
    import instance_config

    db = _db(tmp_path)
    default_id = instance_config.AGENT_INSTANCE
    default = db.get_agent_instance(default_id)
    assert default["display_name"] == instance_config.INSTANCE_NAME
    assert default["host_kind"] == "native"
    assert default["status"] == "active"
    assert default["is_default"] == 1

    db.conn.execute(
        "UPDATE agent_instances SET display_name='Manual name' WHERE instance_id=?",
        (default_id,),
    )
    db.conn.commit()
    before = db.conn.execute("SELECT COUNT(*) FROM agent_instances").fetchone()[0]
    db._init_agent_instances_schema()
    after = db.conn.execute("SELECT COUNT(*) FROM agent_instances").fetchone()[0]
    assert after == before
    assert db.get_agent_instance(default_id)["display_name"] == "Manual name"
    assert db.conn.execute(
        "SELECT COUNT(*) FROM agent_instances WHERE is_default=1"
    ).fetchone()[0] == 1
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "INSTANCE_NAME", "JungAgent")
    db._init_agent_instances_schema()
    fallback = db.get_agent_instance("jung_v1")
    assert fallback["display_name"] == "JungAgent"
    assert fallback["host_kind"] == "native" and fallback["is_default"] == 1
    assert db.get_agent_instance(default_id)["display_name"] == "Manual name"
    with sqlite3.connect(str(tmp_path / "transport.db")) as observer:
        persisted = observer.execute(
            "SELECT display_name, is_default FROM agent_instances WHERE instance_id=?",
            ("jung_v1",),
        ).fetchone()
    assert persisted == ("JungAgent", 1)


def test_agent_instance_registration_validation_and_status_lifecycle(tmp_path):
    db = _db(tmp_path)
    original = db.register_agent_instance(
        instance_id="gerente_openbot", display_name="Gerente", host_kind="openbot",
        metadata={"purpose": "test"},
    )
    replay = db.register_agent_instance(
        instance_id="gerente_openbot", display_name="Changed", host_kind="codex",
    )
    assert replay["display_name"] == original["display_name"]
    assert replay["host_kind"] == "openbot"
    assert db.get_agent_instance("gerente_openbot")["instance_id"] == "gerente_openbot"
    assert "gerente_openbot" in [row["instance_id"] for row in db.list_agent_instances()]


    for invalid_id in ("x", "Upper", "two words", "has.dot"):
        with pytest.raises(ValueError, match="agent_instance_id_invalid"):
            db.register_agent_instance(instance_id=invalid_id, display_name="Bad")
    with pytest.raises(ValueError, match="agent_instance_status_invalid"):
        db.update_agent_instance_status("gerente_openbot", "deleted")
    from instance_config import AGENT_INSTANCE
    with pytest.raises(ValueError, match="agent_instance_default_cannot_be_archived"):
        db.update_agent_instance_status(AGENT_INSTANCE, "archived")

    assert db.update_agent_instance_status("gerente_openbot", "paused")["status"] == "paused"
    assert db.list_agent_instances(status="paused")[0]["instance_id"] == "gerente_openbot"
    assert set(INSTANCE_STATUSES) == {"active", "paused", "archived"}
    assert db.get_agent_instance("gerente_openbot")["proactivity_enabled"] == 0
    assert db.update_agent_instance_proactivity("gerente_openbot", True)["proactivity_enabled"] == 1
    assert db.update_agent_instance_proactivity("gerente_openbot", False)["proactivity_enabled"] == 0
    db.conn.execute("ALTER TABLE agent_instances DROP COLUMN proactivity_enabled")
    db.conn.commit()
    db._init_agent_instances_schema()
    assert db.get_agent_instance("gerente_openbot")["proactivity_enabled"] == 0


def test_consciousness_loop_opt_in_persists_and_defaults_off(tmp_path):
    db = _db(tmp_path)
    instance = db.register_agent_instance(
        instance_id="loop_test_instance", display_name="Loop test", host_kind="other"
    )
    assert instance["consciousness_loop_enabled"] == 0
    enabled = db.update_agent_instance_consciousness_loop("loop_test_instance", True)
    assert enabled["consciousness_loop_enabled"] == 1
    assert db.get_agent_instance("loop_test_instance")["consciousness_loop_enabled"] == 1
    disabled = db.update_agent_instance_consciousness_loop("loop_test_instance", False)
    assert disabled["consciousness_loop_enabled"] == 0


def test_telegram_phase_notifications_defaults_off_and_migrates(tmp_path):
    from core.db.agent_instances import telegram_phase_notifications_enabled

    db = _db(tmp_path)
    jung_v1 = db.register_agent_instance(
        instance_id="jung_v1", display_name="Jung v1", host_kind="native"
    )
    jung_openbot = db.register_agent_instance(
        instance_id="jung_openbot", display_name="Jung OpenBot", host_kind="openbot"
    )
    assert jung_v1["telegram_phase_notifications_enabled"] == 0
    assert jung_openbot["telegram_phase_notifications_enabled"] == 0
    assert telegram_phase_notifications_enabled(db, "jung_v1") is False
    assert telegram_phase_notifications_enabled(db, "jung_openbot") is False
    assert telegram_phase_notifications_enabled(db, "missing_instance") is False
    assert telegram_phase_notifications_enabled(db, "") is False

    enabled = db.update_agent_instance_telegram_phase_notifications("jung_openbot", True)
    assert enabled["telegram_phase_notifications_enabled"] == 1
    assert db.get_agent_instance("jung_openbot")["telegram_phase_notifications_enabled"] == 1
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    assert telegram_phase_notifications_enabled(db, "jung_openbot") is True
    assert telegram_phase_notifications_enabled(db, "jung_v1") is False

    listed = {row["instance_id"]: row for row in db.list_agent_instances()}
    assert listed["jung_openbot"]["telegram_phase_notifications_enabled"] == 1
    assert listed["jung_v1"]["telegram_phase_notifications_enabled"] == 0

    with pytest.raises(ValueError, match="agent_instance_telegram_phase_notifications_invalid"):
        db.update_agent_instance_telegram_phase_notifications("jung_openbot", "false")
    with pytest.raises(ValueError, match="agent_instance_not_found"):
        db.update_agent_instance_telegram_phase_notifications("missing_instance", False)

    disabled = db.update_agent_instance_telegram_phase_notifications("jung_openbot", False)
    assert disabled["telegram_phase_notifications_enabled"] == 0
    assert telegram_phase_notifications_enabled(db, "jung_openbot") is False

    # Migrating existing instances without the column keeps phase alerts OFF (DEFAULT 0).
    db.conn.execute("ALTER TABLE agent_instances DROP COLUMN telegram_phase_notifications_enabled")
    db.conn.commit()
    db._init_agent_instances_schema()
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    assert db.get_agent_instance("jung_openbot")["telegram_phase_notifications_enabled"] == 0
    assert telegram_phase_notifications_enabled(db, "jung_v1") is False
    assert telegram_phase_notifications_enabled(db, "jung_openbot") is False


def test_telegram_phase_notifications_resets_legacy_default_one_once(tmp_path):
    from core.db.agent_instances import telegram_phase_notifications_enabled

    db = _db(tmp_path)
    # Simulate a pre-upgrade DB whose column was created with the old DEFAULT 1
    # and without the one-time opt-in migration marker.
    db.conn.execute("DROP TABLE IF EXISTS agent_instance_schema_migrations")
    db.conn.execute("DROP TABLE agent_instances")
    db.conn.execute(
        """CREATE TABLE agent_instances (
            instance_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            org_id TEXT,
            host_kind TEXT NOT NULL DEFAULT 'native',
            description TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            is_default INTEGER NOT NULL DEFAULT 0,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            proactivity_enabled INTEGER NOT NULL DEFAULT 0,
            consciousness_loop_enabled INTEGER NOT NULL DEFAULT 0,
            telegram_phase_notifications_enabled INTEGER NOT NULL DEFAULT 1
        )"""
    )
    now = "2026-12-01T00:00:00+00:00"
    db.conn.execute(
        """INSERT INTO agent_instances
            (instance_id, display_name, status, is_default, created_at, updated_at)
            VALUES ('jung_v1', 'Jung v1', 'active', 1, ?, ?)""",
        (now, now),
    )
    db.conn.execute(
        """INSERT INTO agent_instances
            (instance_id, display_name, status, is_default, created_at, updated_at,
             telegram_phase_notifications_enabled)
            VALUES ('jung_openbot', 'Jung OpenBot', 'active', 0, ?, ?, 0)""",
        (now, now),
    )
    db.conn.execute(
        """INSERT INTO agent_instances
            (instance_id, display_name, status, is_default, created_at, updated_at,
             telegram_phase_notifications_enabled)
            VALUES ('legacy_prev_on', 'Legacy Prev On', 'active', 0, ?, ?, 1)""",
        (now, now),
    )
    db.conn.commit()

    # First upgrade resets all inherited/indistinguishable 1 values to 0 (fail-closed).
    db._init_agent_instances_schema()
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    assert db.get_agent_instance("jung_openbot")["telegram_phase_notifications_enabled"] == 0
    assert db.get_agent_instance("legacy_prev_on")["telegram_phase_notifications_enabled"] == 0
    assert telegram_phase_notifications_enabled(db, "jung_v1") is False
    assert telegram_phase_notifications_enabled(db, "jung_openbot") is False
    assert telegram_phase_notifications_enabled(db, "legacy_prev_on") is False
    marker = db.conn.execute(
        "SELECT 1 FROM agent_instance_schema_migrations "
        "WHERE migration_id = 'telegram_phase_notifications_opt_in_v1'"
    ).fetchone()
    assert marker is not None

    # Explicit opt-in AFTER the migration persists across subsequent schema inits.
    db.update_agent_instance_telegram_phase_notifications("legacy_prev_on", True)
    db._init_agent_instances_schema()
    assert db.get_agent_instance("legacy_prev_on")["telegram_phase_notifications_enabled"] == 1
    assert telegram_phase_notifications_enabled(db, "legacy_prev_on") is True
    assert db.get_agent_instance("jung_v1")["telegram_phase_notifications_enabled"] == 0
    assert db.get_agent_instance("jung_openbot")["telegram_phase_notifications_enabled"] == 0


def test_core_context_and_engines_accept_explicit_instance_without_db_global(tmp_path):
    db = _db(tmp_path)
    from agent_identity_context_builder import AgentIdentityContextBuilder
    from consciousness_loop import ConsciousnessLoopManager
    from jung_memory_consolidation import MemoryConsolidator
    from jung_rumination import RuminationEngine

    instance = "isolated-agent-b"
    assert AgentIdentityContextBuilder(db, agent_instance=instance).agent_instance == instance
    assert RuminationEngine(db, agent_instance=instance)._agent_instance() == instance
    assert MemoryConsolidator(db, agent_instance=instance).agent_instance == instance
    assert ConsciousnessLoopManager(db, agent_instance=instance).agent_instance == instance


def test_explicit_instance_is_propagated_to_loop_child_engines():
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from dream_engine import DreamEngine
    from identity_rumination_bridge import IdentityRuminationBridge
    from will_engine import WillEngine
    from will_pressure import WillPressureEngine

    class DB:
        agent_instance = "instance-a"

    db = DB()
    assert DreamEngine(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert AgentMetaConsciousnessEngine(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert IdentityRuminationBridge(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert WillEngine(db, agent_instance="instance-b").agent_instance == "instance-b"
    assert WillPressureEngine(db, threshold=50, agent_instance="instance-b").agent_instance == "instance-b"


def test_blank_instance_falls_back_to_database_instance():
    from agent_identity_context_builder import AgentIdentityContextBuilder

    class DB:
        agent_instance = "instance-a"

    assert AgentIdentityContextBuilder(DB(), agent_instance="   ").agent_instance == "instance-a"


def test_blank_database_instance_falls_back_for_identity_route_and_relation_files(tmp_path):
    from instance_config import AGENT_INSTANCE
    from engines.participant_files import relation_file_scope

    db = _db(tmp_path)
    user_id = "participant-blank-instance"
    relation_id = _register(db, user_id, instance=AGENT_INSTANCE)
    db.agent_instance = "   "
    assert relation_file_scope(
        db, user_id, relation_id=relation_id, agent_instance="   "
    ) == (AGENT_INSTANCE, relation_id)


def test_legacy_consolidation_progress_is_migrated_only_to_default_instance(tmp_path):
    from instance_config import AGENT_INSTANCE
    from jung_memory_consolidation import MemoryConsolidator

    db = _db(tmp_path)
    db.conn.execute(
        """CREATE TABLE consolidation_progress (
            user_id TEXT, relation_id TEXT, last_max_ts TEXT, last_count INTEGER,
            last_run_at TEXT, last_ids_json TEXT
        )"""
    )
    db.conn.execute(
        "INSERT INTO consolidation_progress VALUES (?, ?, ?, ?, ?, ?)",
        ("test_admin_ci", "legacy-relation", "2026-12-01", 4,
         "2026-12-02", '["legacy-id"]'),
    )
    db.conn.commit()

    other_instance = MemoryConsolidator(db, agent_instance="instance-b")
    assert other_instance._load_progress("test_admin_ci", "legacy-relation") is None
    migrated = db.conn.execute(
        "SELECT agent_instance, last_count FROM consolidation_progress_v2"
    ).fetchall()
    assert [(row[0], row[1]) for row in migrated] == [(AGENT_INSTANCE, 4)]


def test_meta_consciousness_reads_will_and_relation_scope_from_bound_instance(tmp_path, monkeypatch):
    import core.db.relation_scope as relation_scope
    from instance_config import ADMIN_USER_ID
    from agent_meta_consciousness import AgentMetaConsciousnessEngine

    db = _db(tmp_path)
    db.conn.executemany(
        """INSERT INTO agent_will_states
           (user_id, cycle_id, phase, status, dominant_will, created_at,
            agent_instance, scope_kind)
           VALUES (?, ?, 'identity', 'ready', ?, ?, ?, 'global')""",
        [
            (ADMIN_USER_ID, "cycle-a", "will-a", "2026-12-02", "instance-a"),
            (ADMIN_USER_ID, "cycle-b", "will-b", "2026-12-01", "instance-b"),
        ],
    )
    db.conn.commit()
    engine = AgentMetaConsciousnessEngine(db, agent_instance="instance-b")

    assert engine._latest_will(ADMIN_USER_ID)["dominant_will"] == "will-b"
    actual_resolver = relation_scope.resolve_relation_query_scope
    observed = {}

    def capture_scope(db_arg, user_id, **kwargs):
        observed.update(kwargs)
        return actual_resolver(db_arg, user_id, **kwargs)

    monkeypatch.setattr(relation_scope, "resolve_relation_query_scope", capture_scope)
    engine._query_scope(ADMIN_USER_ID)
    assert observed["agent_instance"] == "instance-b"
    assert observed["bound_instance"] == "instance-b"


def test_meta_consciousness_recent_reads_are_instance_scoped(tmp_path):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine

    db = _db(tmp_path)
    db.conn.execute(
        "INSERT INTO users (user_id, user_name) VALUES ('test_admin_ci', 'Admin')"
    )
    db.conn.execute(
        """INSERT INTO conversations
           (user_id, user_name, timestamp, user_input, ai_response, relation_id, agent_instance)
           VALUES ('test_admin_ci', 'Admin', '2026-12-14', 'from-a', 'answer-a', NULL, 'instance-a')"""
    )
    db.conn.execute(
        """INSERT INTO conversations
           (user_id, user_name, timestamp, user_input, ai_response, relation_id, agent_instance)
           VALUES ('test_admin_ci', 'Admin', '2026-12-13', 'from-b', 'answer-b', NULL, 'instance-b')"""
    )
    db.conn.execute(
        """CREATE TABLE rumination_insights (
               id INTEGER PRIMARY KEY, user_id TEXT, full_message TEXT,
               relation_id TEXT, agent_instance TEXT
           )"""
    )
    db.conn.executemany(
        "INSERT INTO rumination_insights VALUES (?, ?, ?, NULL, ?)",
        [(1, "test_admin_ci", "insight-a", "instance-a"),
         (2, "test_admin_ci", "insight-b", "instance-b")],
    )
    db.conn.commit()

    engine = AgentMetaConsciousnessEngine(db, agent_instance="instance-b")
    assert [row["user_input"] for row in engine._recent_conversations("test_admin_ci")] == ["from-b"]
    assert engine._recent_rumination_insights("test_admin_ci") == ["insight-b"]


def test_identity_hobby_memory_is_instance_scoped(tmp_path):
    from agent_identity_context_builder import AgentIdentityContextBuilder

    db = _db(tmp_path)
    db.conn.execute(
        "INSERT INTO users (user_id, user_name) VALUES ('test_admin_ci', 'Admin')"
    )
    db.conn.executemany(
        """INSERT INTO agent_hobby_artifacts
           (user_id, agent_instance, relation_id, scope_kind, cycle_id, title,
            summary, created_at)
           VALUES (?, ?, NULL, 'global', ?, ?, ?, ?)""",
        [("test_admin_ci", "instance-a", "cycle-a", "artifact-a", "a", "2026-12-14"),
         ("test_admin_ci", "instance-b", "cycle-b", "artifact-b", "b", "2026-12-13")],
    )
    db.conn.commit()

    builder = AgentIdentityContextBuilder(db, agent_instance="instance-b")
    rows = builder._get_recent_hobby_art_memory(db.conn.cursor(), "test_admin_ci")
    assert [row["title"] for row in rows] == ["artifact-b"]


def test_work_autobiography_passes_instance_to_legacy_scopes(tmp_path, monkeypatch):
    import core.db.relation_scope as relation_scope
    from agent_identity_context_builder import AgentIdentityContextBuilder

    db = _db(tmp_path)
    captured = []
    real_clause = relation_scope.legacy_quarantine_clause

    def capture(cursor, **kwargs):
        captured.append(kwargs.get("agent_instance"))
        return real_clause(cursor, **kwargs)

    monkeypatch.setattr(relation_scope, "legacy_quarantine_clause", capture)
    builder = AgentIdentityContextBuilder(db, agent_instance="instance-b")
    assert builder._get_work_autobiography(db.conn.cursor()) is None
    assert captured == ["instance-b", "instance-b", "instance-b"]


def test_loop_instance_metrics_ignore_other_instance_rows(tmp_path, monkeypatch):
    from consciousness_loop import ConsciousnessLoopManager

    db = _db(tmp_path)
    db.conn.execute(
        """CREATE TABLE rumination_fragments (
               id INTEGER PRIMARY KEY, user_id TEXT, source_kind TEXT,
               agent_instance TEXT
           )"""
    )
    db.conn.executemany(
        "INSERT INTO rumination_fragments (user_id, source_kind, agent_instance) VALUES (?, 'dream', ?)",
        [("test_admin_ci", "instance-a"), ("test_admin_ci", "instance-b")],
    )
    db.conn.execute(
        """INSERT INTO agent_will_states
           (user_id, cycle_id, phase, status, created_at, agent_instance, scope_kind)
           VALUES ('test_admin_ci', 'a', 'will', 'ready', '2026-12-14', 'instance-a', 'global')"""
    )
    db.conn.commit()

    manager = ConsciousnessLoopManager(db, agent_instance="instance-b")
    assert manager._count_dream_rumination_fragments() == 1

    class Builder:
        def __init__(self, _db, agent_instance):
            assert agent_instance == "instance-b"
        def build_current_mind_state(self, **kwargs):
            return {}

    class Will:
        def __init__(self, _db, agent_instance):
            assert agent_instance == "instance-b"
        def refresh_cycle_state(self, **kwargs):
            db.conn.execute(
                """INSERT INTO agent_will_states
                   (user_id, cycle_id, phase, status, created_at, agent_instance, scope_kind)
                   VALUES ('test_admin_ci', 'b', 'will', 'ready', '2026-12-14', 'instance-b', 'global')"""
            )
            db.conn.commit()
            return {"id": 2}

    import agent_identity_context_builder
    import will_engine
    monkeypatch.setattr(agent_identity_context_builder, "AgentIdentityContextBuilder", Builder)
    monkeypatch.setattr(will_engine, "WillEngine", Will)
    monkeypatch.setattr("world_consciousness.world_consciousness.get_world_state", lambda **kwargs: {})
    monkeypatch.setattr(manager, "_promote_from_placeholder", lambda _result: None)
    monkeypatch.setattr(manager, "_inject_working_memory_context", lambda _result, state: state)
    monkeypatch.setattr(manager, "_refresh_relational_state_snapshot", lambda _result: None)
    monkeypatch.setattr(manager, "_record_virtual_artifact", lambda *args, **kwargs: None)
    result = {
        "cycle_id": "b", "raw_result": {}, "warnings": [], "metrics": {},
        "artifacts_created": [], "errors": [],
    }
    manager._run_will_phase(result)
    assert result["metrics"]["will_states_delta"] == 1


def test_loop_instance_b_routes_and_phase_execution_are_isolated(tmp_path, monkeypatch):
    import importlib.util
    import sys

    from consciousness_loop import ConsciousnessLoopManager

    db = _db(tmp_path)
    db.register_agent_instance(instance_id="instance-b", display_name="Instance B")
    db.conn.executemany(
        """INSERT INTO consciousness_loop_events
           (cycle_id, agent_instance, phase, status, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        [
            ("cycle-a", "instance-a", "identity", "success", "2026-12-02"),
            ("cycle-b", "instance-b", "identity", "success", "2026-12-01"),
        ],
    )
    db.conn.commit()
    manager = ConsciousnessLoopManager(db, agent_instance="instance-b")
    assert [row["cycle_id"] for row in manager.get_recent_events()] == ["cycle-b"]

    import agent_identity_context_builder
    import agent_meta_consciousness
    import will_engine
    consolidation_module = types.ModuleType("agent_identity_consolidation_job")
    child_instances = []

    async def consolidate(*, agent_instance):
        child_instances.append(agent_instance)
        return {
            "success": True, "status": "no_conversations", "processed_count": 0,
            "elements_total": 0, "total_conversations": 0,
        }

    class PhaseBuilder:
        def __init__(self, _db, agent_instance):
            child_instances.append(agent_instance)
        def build_current_mind_state(self, **kwargs):
            return {"current_phase": "instance-b"}

    class MetaEngine:
        def __init__(self, _db, agent_instance):
            child_instances.append(agent_instance)
        def generate_cycle_reading(self, **kwargs):
            return {"id": 1, "internal_questions": [], "integration_note": "ok"}

    class PhaseWillEngine:
        def __init__(self, _db, agent_instance):
            child_instances.append(agent_instance)
        def refresh_cycle_state(self, **kwargs):
            return {"id": 2, "daily_text": "ok", "dominant_will": "saber"}

    consolidation_module.run_agent_identity_consolidation = consolidate
    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", consolidation_module)
    monkeypatch.setattr(agent_identity_context_builder, "AgentIdentityContextBuilder", PhaseBuilder)
    monkeypatch.setattr(agent_meta_consciousness, "AgentMetaConsciousnessEngine", MetaEngine)
    monkeypatch.setattr(will_engine, "WillEngine", PhaseWillEngine)
    monkeypatch.setattr(manager, "_promote_from_placeholder", lambda _result: None)
    monkeypatch.setattr(manager, "_count_rows", lambda _table: 0)
    monkeypatch.setattr(manager, "_inject_working_memory_context", lambda _result, state: state)
    monkeypatch.setattr(manager, "_refresh_relational_state_snapshot", lambda _result: None)
    monkeypatch.setattr(manager, "_record_virtual_artifact", lambda *args, **kwargs: None)
    phase_result = manager._run_identity_phase({
        "cycle_id": "cycle-b-execution", "phase": "identity", "trigger_name": "test",
        "trigger_source": "test", "started_at": "2026-12-14", "completed_at": "2026-12-14",
        "duration_ms": 1, "status": "running", "input_summary": "", "output_summary": "",
        "artifacts_created": [], "warnings": [], "errors": [], "metrics": {}, "raw_result": {},
    })
    assert phase_result["status"] == "running"
    assert child_instances == ["instance-b"] * 4

    result = {
        "cycle_id": "cycle-b-write", "phase": "identity",
        "trigger_name": "test", "trigger_source": "test",
        "started_at": "2026-12-14", "completed_at": "2026-12-14",
        "duration_ms": 1, "status": "success", "input_summary": "",
        "output_summary": "", "artifacts_created": [], "warnings": [],
        "errors": [], "metrics": {}, "raw_result": {},
    }
    manager._save_phase_result(result)
    owner = db.conn.execute(
        "SELECT agent_instance FROM consciousness_loop_phase_results WHERE cycle_id=?",
        ("cycle-b-write",),
    ).fetchone()[0]
    assert owner == "instance-b"

    fastapi = types.ModuleType("fastapi")
    fastapi.Request = object
    fastapi.HTTPException = type("StubHTTPException", (Exception,), {
        "__init__": lambda self, status_code=500, detail=None: (
            setattr(self, "status_code", status_code) or setattr(self, "detail", detail)
        ),
    })
    fastapi.Depends = lambda value=None: value
    fastapi.APIRouter = type("Router", (), {
        "__init__": lambda self, *args, **kwargs: None,
        "get": lambda self, *args, **kwargs: (lambda function: function),
        "post": lambda self, *args, **kwargs: (lambda function: function),
    })
    responses = types.ModuleType("fastapi.responses")
    responses.HTMLResponse = object
    responses.JSONResponse = lambda content, status_code=200: SimpleNamespace(
        content=content, status_code=status_code
    )
    templating = types.ModuleType("fastapi.templating")
    templating.Jinja2Templates = lambda *args, **kwargs: object()
    auth_package = types.ModuleType("admin_web.auth")
    auth_package.__path__ = []
    auth_module = types.ModuleType("admin_web.auth.middleware")
    auth_module.require_master = lambda: None
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses)
    monkeypatch.setitem(sys.modules, "fastapi.templating", templating)
    monkeypatch.setitem(sys.modules, "admin_web.auth", auth_package)
    monkeypatch.setitem(sys.modules, "admin_web.auth.middleware", auth_module)
    route_path = Path(__file__).resolve().parents[1] / "admin_web/routes/consciousness_loop_routes.py"
    spec = importlib.util.spec_from_file_location("consciousness_loop_routes_instance_test", route_path)
    routes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(routes)
    monkeypatch.setattr(routes, "get_hybrid_db", lambda: db)
    request = SimpleNamespace(query_params={"agent_instance": "instance-b"})
    events = asyncio.run(routes.get_loop_events(request))
    results = asyncio.run(routes.get_loop_results(request))
    assert [row["cycle_id"] for row in events["events"]] == ["cycle-b"]
    assert [row["cycle_id"] for row in results["results"]] == ["cycle-b-write"]


def test_jung_lab_dashboard_excludes_other_instance_rumination(tmp_path, monkeypatch):
    import importlib.util
    import logging
    import sys

    fastapi = types.ModuleType("fastapi")

    class StubHTTPException(Exception):
        def __init__(self, status_code=500, detail=None):
            self.status_code, self.detail = status_code, detail

    fastapi.HTTPException = StubHTTPException
    fastapi.Request = object
    responses = types.ModuleType("fastapi.responses")

    class StubJSONResponse:
        def __init__(self, content, status_code=200):
            self.content, self.status_code = content, status_code

    responses.JSONResponse = StubJSONResponse
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses)

    routes_pkg = types.ModuleType("admin_web.routes")
    routes_pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "admin_web.routes", routes_pkg)
    context_module = types.ModuleType("admin_web.routes.research_lab_context")
    context_module.UNSAFE_ADMIN_ENDPOINTS_ENABLED = False
    context_module.get_db = lambda: db
    context_module.internal_error_response = lambda *args, **kwargs: None
    context_module.logger = logging.getLogger(__name__)
    context_module.templates = SimpleNamespace(TemplateResponse=lambda _template, context: context)
    monkeypatch.setitem(sys.modules, "admin_web.routes.research_lab_context", context_module)

    route_path = Path(__file__).resolve().parents[1] / "admin_web/routes/research_lab_rumination.py"
    spec = importlib.util.spec_from_file_location("research_lab_rumination_instance_test", route_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    from instance_config import ADMIN_USER_ID
    db = _db(tmp_path)
    db.register_agent_instance(instance_id="instance-b", display_name="Instance B")
    from jung_rumination import RuminationEngine
    RuminationEngine(db, agent_instance="instance-b")
    db.conn.executemany(
        """INSERT INTO rumination_fragments
           (user_id, agent_instance, fragment_type, content, source_quote)
           VALUES (?, ?, 'thought', ?, ?)""",
        [
            (ADMIN_USER_ID, "instance-a", "private-a", "quote-a"),
            (ADMIN_USER_ID, "instance-b", "private-b", "quote-b"),
        ],
    )
    db.conn.commit()
    monkeypatch.setattr(module, "get_db", lambda: db)
    request = SimpleNamespace(query_params={"agent_instance": "instance-b"})

    context = asyncio.run(module.jung_lab_dashboard(request, admin={}))
    assert [row["content"] for row in context["fragments"]] == ["private-b"]
    assert "private-a" not in repr(context)


def test_agent_identity_routes_use_requested_instance_at_runtime(tmp_path, monkeypatch):
    import importlib.util
    import sys

    fastapi = types.ModuleType("fastapi")
    fastapi.Request = object
    fastapi.HTTPException = type("StubHTTPException", (Exception,), {
        "__init__": lambda self, status_code=500, detail=None: (
            setattr(self, "status_code", status_code) or setattr(self, "detail", detail)
        ),
    })
    fastapi.Depends = lambda value=None: value
    fastapi.APIRouter = type("Router", (), {
        "__init__": lambda self, *args, **kwargs: None,
        "get": lambda self, *args, **kwargs: (lambda function: function),
        "post": lambda self, *args, **kwargs: (lambda function: function),
    })
    responses = types.ModuleType("fastapi.responses")
    responses.HTMLResponse = object
    responses.JSONResponse = object
    responses.StreamingResponse = object
    templating = types.ModuleType("fastapi.templating")
    templating.Jinja2Templates = lambda *args, **kwargs: object()
    auth_package = types.ModuleType("admin_web.auth")
    auth_package.__path__ = []
    auth_module = types.ModuleType("admin_web.auth.middleware")
    auth_module.require_master = lambda: None
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "fastapi.responses", responses)
    monkeypatch.setitem(sys.modules, "fastapi.templating", templating)
    monkeypatch.setitem(sys.modules, "admin_web.auth", auth_package)
    monkeypatch.setitem(sys.modules, "admin_web.auth.middleware", auth_module)

    route_path = Path(__file__).resolve().parents[1] / "admin_web/routes/agent_identity_routes.py"
    spec = importlib.util.spec_from_file_location("agent_identity_routes_instance_test", route_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    db = _db(tmp_path)
    db.register_agent_instance(instance_id="instance-b", display_name="Instance B")
    for column, declaration in (
        ("narrative_phase_key", "TEXT"),
        ("narrative_phase_name", "TEXT"),
        ("phase_confidence", "REAL"),
        ("narrative_review_cycle_id", "TEXT"),
        ("last_narrative_review_at", "TEXT"),
    ):
        db.conn.execute(f"ALTER TABLE agent_development ADD COLUMN {column} {declaration}")
    module.get_hybrid_db = lambda: db
    observed_instances = []

    class Builder:
        def __init__(self, _db, agent_instance):
            observed_instances.append(agent_instance)
            self.agent_instance = agent_instance
        def get_identity_stats(self):
            return {"owner": "instance-b"}
        def build_current_mind_state(self, **kwargs):
            return {"owner": "instance-b"}

    import agent_identity_context_builder
    monkeypatch.setattr(agent_identity_context_builder, "AgentIdentityContextBuilder", Builder)
    request = SimpleNamespace(query_params={"agent_instance": "instance-b"})
    db.agent_instance = "   "
    from instance_config import AGENT_INSTANCE
    assert module._agent_instance(SimpleNamespace(query_params={}), db) == AGENT_INSTANCE
    db.agent_instance = "instance-a"
    admin = {"email": "admin@example.test"}
    stats = asyncio.run(module.get_agent_identity_stats(request, admin))
    current = asyncio.run(module.get_current_mind_state(request, admin))
    assert stats["stats"]["owner"] == current["current_state"]["owner"] == "instance-b"
    assert observed_instances == ["instance-b", "instance-b"]

    db.conn.execute(
        """CREATE TABLE agent_identity_core (
            id INTEGER, attribute_type TEXT, content TEXT, certainty REAL,
            stability_score REAL, first_crystallized_at TEXT,
            last_reaffirmed_at TEXT, contradiction_count INTEGER,
            emerged_in_relation_to TEXT, version INTEGER,
            is_current INTEGER, agent_instance TEXT
        )"""
    )
    db.conn.executemany(
        "INSERT INTO agent_identity_core VALUES (?, 'belief', ?, .9, .8, '', '', 0, '', 1, 1, ?)",
        [(1, "private-a", "instance-a"), (2, "private-b", "instance-b")],
    )
    db.conn.executemany(
        """INSERT INTO agent_meta_consciousness
           (id, user_id, agent_instance, status, created_at)
           VALUES (?, 'test_admin_ci', ?, 'fallback', ?)""",
        [(1, "instance-a", "2026-12-02"), (2, "instance-b", "2026-12-01")],
    )
    db.conn.commit()
    nuclear = asyncio.run(module.get_nuclear_beliefs(request, admin))
    meta = asyncio.run(module.get_meta_consciousness_status(request, admin))
    assert [belief["content"] for belief in nuclear["beliefs"]] == ["private-b"]
    assert meta["meta_consciousness"]["id"] == 2
    assert "private-a" not in repr((stats, current, nuclear, meta))


def test_agent_profile_rebuild_is_scoped_to_instance(tmp_path, monkeypatch):
    import sqlite3
    import user_profile_writer

    monkeypatch.setattr(user_profile_writer, "AGENT_DIR", str(tmp_path))
    class DB:
        agent_instance = "instance-a"
        conn = sqlite3.connect(":memory:")

    db = DB()
    db.conn.execute("CREATE TABLE agent_identity_core (agent_instance TEXT, is_current INTEGER, attribute_type TEXT, content TEXT, certainty REAL)")
    db.conn.executemany(
        "INSERT INTO agent_identity_core VALUES (?, 1, 'belief', ?, 0.9)",
        [("instance-a", "private-a"), ("instance-b", "private-b")],
    )
    db.conn.commit()
    user_profile_writer.rebuild_agent_profile_md(db, agent_instance="instance-b")
    profile = (tmp_path / "instances" / "instance-b" / "self_profile.md").read_text()
    assert "private-b" in profile
    assert "private-a" not in profile


def test_instances_navigation_does_not_activate_legacy_link():
    template = Path(__file__).resolve().parents[1] / "admin_web" / "templates" / "base_v2.html"
    source = template.read_text(encoding="utf-8")
    assert "path.startswith('/admin/instances')" in source
    assert ">Legacy<" not in source
    assert "/admin/art/dashboard" not in source
    assert "/admin/work/dashboard" not in source
    assert "/admin/world-consciousness/dashboard" not in source


def test_agent_instance_aggregates_only_scoped_relation_and_live_credential_counts(tmp_path):
    db = _db(tmp_path)
    instance_id = "count-test-agent"
    db.register_agent_instance(instance_id=instance_id, display_name="Count test")
    relation = _register(db, "person-a", instance=instance_id)
    _register(db, "person-b", instance=instance_id)
    _register(db, "person-c", instance="other-count-agent")
    active = _issued(db, "person-a", relation, instance=instance_id)
    expired = _issued(db, "person-a", relation, instance=instance_id)
    db.conn.execute(
        "UPDATE transport_credentials SET expires_at='2000-01-01T00:00:00+00:00' "
        "WHERE credential_id=?", (expired["credential_id"],)
    )
    db.conn.commit()
    revoked_relation = _register(db, "person-d", instance=instance_id)
    revoked = _issued(db, "person-d", revoked_relation, instance=instance_id)
    assert revoke_transport_credential(db, revoked["credential_id"])

    item = next(row for row in db.list_agent_instances() if row["instance_id"] == instance_id)
    assert item["relation_count"] == 3
    assert item["active_transport_credentials"] == 1
    assert active["secret"] not in repr(item)
    assert "secret_hash" not in item
    assert "metadata_json" not in item


def test_agent_instances_admin_routes_require_master_and_support_create_status(tmp_path, monkeypatch):
    fastapi = _install_route_test_stubs(monkeypatch)

    middleware_name = "admin_web.auth.middleware"
    import importlib
    middleware_path = Path(__file__).resolve().parents[1] / "admin_web" / "auth" / "middleware.py"
    middleware_spec = importlib.util.spec_from_file_location(middleware_name, middleware_path)
    middleware = importlib.util.module_from_spec(middleware_spec)
    monkeypatch.setitem(sys.modules, middleware_name, middleware)
    auth_package = importlib.import_module("admin_web.auth")
    monkeypatch.setattr(auth_package, "middleware", middleware, raising=False)
    middleware_spec.loader.exec_module(middleware)

    route_path = Path(__file__).resolve().parents[1] / "admin_web" / "routes" / "agent_instances_routes.py"
    spec = importlib.util.spec_from_file_location("agent_instances_routes_test_module", route_path)
    agent_instances_routes = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(agent_instances_routes)

    db = _db(tmp_path)
    agent_instances_routes.init_agent_instances_routes(db)

    class Sessions:
        def validate(self, session_id):
            return {
                "master-session": {"role": "master", "email": "master@example.test"},
                "org-session": {"role": "org_admin", "email": "org@example.test"},
            }.get(session_id)

    monkeypatch.setattr(middleware, "session_manager", Sessions())

    RouteTestHTTPException = fastapi.HTTPException
    assert middleware.HTTPException is RouteTestHTTPException
    assert agent_instances_routes.instance_cycle_dashboard.__defaults__[-1] is middleware.require_org_admin
    with pytest.raises(RouteTestHTTPException) as denied_role:
        middleware.require_org_admin({"role": "viewer", "email": "viewer@example.test"})
    assert denied_role.value.status_code == 403
    assert agent_instances_routes.list_agent_instances.__defaults__[0] is middleware.require_master
    assert agent_instances_routes.create_agent_instance.__defaults__[-1] is middleware.require_master
    assert agent_instances_routes.update_agent_instance_status.__defaults__[-1] is middleware.require_master
    assert agent_instances_routes.update_agent_instance_proactivity.__defaults__[-1] is middleware.require_master
    assert agent_instances_routes.update_agent_instance_consciousness_loop.__defaults__[-1] is middleware.require_master
    assert agent_instances_routes.update_agent_instance_dream_reading.__defaults__[-1] is middleware.require_master
    with pytest.raises(RouteTestHTTPException) as denied:
        middleware.require_master({"role": "org_admin", "email": "org@example.test"})
    assert denied.value.status_code == 403

    with pytest.raises(RouteTestHTTPException) as unauthenticated:
        asyncio.run(middleware.get_current_admin(SimpleNamespace(cookies={}, state=SimpleNamespace())))
    assert unauthenticated.value.status_code == 401

    agent_instances_routes.init_agent_instances_routes(db)
    monkeypatch.setattr(
        agent_instances_routes.templates, "TemplateResponse",
        lambda _template, context: context, raising=False,
    )
    page = asyncio.run(agent_instances_routes.list_agent_instances(
        request=SimpleNamespace(query_params={}), admin={"role": "master"},
    ))
    assert page["instances"]
    assert all("metadata_json" not in item and "description" not in item
               for item in page["instances"])
    created = asyncio.run(agent_instances_routes.create_agent_instance(
        instance_id="coder_openbot", display_name="Coder", host_kind="openbot",
        org_id="", description="", admin={"role": "master"},
    ))
    assert created.status_code == 303
    assert db.get_agent_instance("coder_openbot")["host_kind"] == "openbot"
    paused = asyncio.run(agent_instances_routes.update_agent_instance_status(
        instance_id="coder_openbot", status="paused", admin={"role": "master"},
    ))
    assert paused.status_code == 303
    assert db.get_agent_instance("coder_openbot")["status"] == "paused"
    toggled = asyncio.run(agent_instances_routes.update_agent_instance_proactivity(
        instance_id="coder_openbot", enabled="true", admin={"role": "master"},
    ))
    assert toggled.status_code == 303
    assert db.get_agent_instance("coder_openbot")["proactivity_enabled"] == 1
    db.register_agent_instance(instance_id="jung_v1", display_name="Legacy")
    db.register_agent_instance(instance_id="jung_openbot", display_name="OpenBot")
    for instance_id in ("jung_v1", "jung_openbot"):
        enabled = asyncio.run(agent_instances_routes.update_agent_instance_consciousness_loop(
            instance_id=instance_id, enabled="true", admin={"role": "master"},
        ))
        assert enabled.status_code == 303
        assert db.get_agent_instance(instance_id)["consciousness_loop_enabled"] == 1
        disabled = asyncio.run(agent_instances_routes.update_agent_instance_consciousness_loop(
            instance_id=instance_id, enabled="false", admin={"role": "master"},
        ))
        assert disabled.status_code == 303
        assert db.get_agent_instance(instance_id)["consciousness_loop_enabled"] == 0
    assert db.get_agent_instance("jung_v1")["consciousness_loop_enabled"] == 0
    assert db.get_agent_instance("jung_openbot")["consciousness_loop_enabled"] == 0
    # I2: the dream-reading switch is off by default and toggled by the same pattern.
    assert db.get_agent_instance("jung_openbot")["dream_reading_enabled"] == 0
    on = asyncio.run(agent_instances_routes.update_agent_instance_dream_reading(
        instance_id="jung_openbot", enabled="on", admin={"role": "master"}))
    assert on.status_code == 303
    assert db.get_agent_instance("jung_openbot")["dream_reading_enabled"] == 1
    assert db.get_agent_instance("jung_v1")["dream_reading_enabled"] == 0
    asyncio.run(agent_instances_routes.update_agent_instance_dream_reading(
        instance_id="jung_openbot", enabled="0", admin={"role": "master"}))
    assert db.get_agent_instance("jung_openbot")["dream_reading_enabled"] == 0
    with pytest.raises(RouteTestHTTPException) as bad_switch:
        asyncio.run(agent_instances_routes.update_agent_instance_dream_reading(
            instance_id="jung_openbot", enabled="maybe", admin={"role": "master"}))
    assert bad_switch.value.status_code == 400
    with pytest.raises(RouteTestHTTPException) as missing_instance:
        asyncio.run(agent_instances_routes.update_agent_instance_consciousness_loop(
            instance_id="missing", enabled="true", admin={"role": "master"},
        ))
    assert missing_instance.value.status_code == 400
    assert "not_found" in str(missing_instance.value.detail)
    with pytest.raises(RouteTestHTTPException) as denied_update:
        middleware.require_master({"role": "org_admin", "email": "org@example.test"})
        asyncio.run(agent_instances_routes.update_agent_instance_status(
            instance_id="coder_openbot", status="archived", admin={"role": "master"},
        ))
    assert denied_update.value.status_code == 403


    db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS organizations (org_id TEXT PRIMARY KEY);
        INSERT INTO organizations (org_id) VALUES ('org-a');
    """)
    db.register_agent_instance(instance_id="test_customer", display_name="Customer", org_id="org-a")
    monkeypatch.setattr(
        agent_instances_routes.templates, "TemplateResponse",
        lambda template, context, headers: (template, context, headers),
    )
    org_admin = {"role": "org_admin", "org_id": "org-a"}
    request = SimpleNamespace()
    template, context, headers = asyncio.run(agent_instances_routes.instance_cycle_dashboard(
        request, "test_customer", org_admin,
    ))
    assert template == "dashboards/instance_cycle.html"
    assert context["cycle"]["instance_id"] == "test_customer"
    assert headers["Cache-Control"] == "private, no-store"
    for denied_id in ("coder_openbot", "unknown"):
        with pytest.raises(RouteTestHTTPException) as not_found:
            asyncio.run(agent_instances_routes.instance_cycle_dashboard(
                request, denied_id, org_admin,
            ))
        assert (not_found.value.status_code, not_found.value.detail) == (404, "Instância não encontrada")
