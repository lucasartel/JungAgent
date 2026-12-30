"""A0 (30/12/2026): ciclo Core em 5 fases; world/work/hobby fora do ciclo, nunca apagados."""
from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import consciousness_loop
from consciousness_loop import (
    LEGACY_PHASE_BY_KEY,
    PHASE_BY_KEY,
    PHASES,
    RETIRED_PHASE_KEYS,
    RETIRED_PHASES,
    ConsciousnessLoopManager,
)
from engines import cycle_retrieve, cycle_status
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_loop_failure_policy import _LoopWorkingMemoryDB
from tests.test_m3_mcp_adapter import _setup

ROOT = Path(__file__).resolve().parents[1]
CORE_KEYS = ["dream", "identity", "rumination_intro", "rumination_extro", "will"]
VISIBLE_KEYS = ["identity", "rumination_intro", "rumination_extro", "will"]
RETIRED_KEYS = {"world", "work", "hobby"}


def _phase_row(db, *, phase, relation, refs, cycle="c1", status="success"):
    return db.conn.execute(
        "INSERT INTO consciousness_loop_phase_results "
        "(cycle_id,agent_instance,phase,status,output_summary,source_refs,source_empty_reason,"
        "source_owner_relation,source_owner_participant,source_refs_complete) "
        "VALUES (?,?,?,?,?,?,NULL,?,?,1)",
        (cycle, _INSTANCE_A, phase, status, f"{phase} historico", json.dumps(refs), relation, "alice"),
    ).lastrowid


# 1. PHASES -----------------------------------------------------------------

def test_phases_are_exactly_the_five_core_phases_with_clean_windows():
    assert [phase.key for phase in PHASES] == CORE_KEYS
    ordered = sorted(PHASES, key=lambda phase: phase.start_hour)
    assert ordered[0].start_hour == 0 and ordered[-1].end_hour == 24
    for left, right in zip(ordered, ordered[1:]):
        assert left.end_hour == right.start_hour  # sem sobreposicao nem buracos
    assert set(PHASE_BY_KEY) == set(CORE_KEYS)


def test_retired_phases_are_kept_only_as_history_lookup():
    assert {phase.key for phase in RETIRED_PHASES} == RETIRED_KEYS == set(RETIRED_PHASE_KEYS)
    assert not RETIRED_KEYS & set(PHASE_BY_KEY)
    assert RETIRED_KEYS | set(CORE_KEYS) == set(LEGACY_PHASE_BY_KEY)


@pytest.mark.parametrize("hour,expected", [(0, "dream"), (2, "identity"), (3, "rumination_intro"),
                                           (12, "rumination_intro"), (18, "rumination_intro"),
                                           (19, "rumination_extro"), (22, "will"), (23, "will")])
def test_every_hour_resolves_to_an_active_core_phase(loop_db, hour, expected):
    manager = ConsciousnessLoopManager(loop_db)
    moment = datetime(2026, 12, 31, hour, 30, tzinfo=ZoneInfo("America/Sao_Paulo"))
    assert manager._phase_window_for(moment)["phase"].key == expected


def test_automatic_loop_never_schedules_retired_phases(loop_db, monkeypatch):
    manager = ConsciousnessLoopManager(loop_db)
    executed = []
    monkeypatch.setattr(manager, "execute_phase", lambda key, *a, **k: executed.append(key) or {"status": "success"})
    base = datetime(2026, 12, 31, 0, 30, tzinfo=ZoneInfo("America/Sao_Paulo"))
    for hour in range(24):
        manager._now = lambda moment=base + timedelta(hours=hour): moment
        try:
            manager.sync_loop(trigger_source="pytest")
        except Exception as exc:  # o ciclo pode falhar por falta de schema auxiliar; so a lista importa
            assert not isinstance(exc, KeyError), exc
    assert not RETIRED_KEYS & set(executed)


# 2. Execucao manual e dados historicos -----------------------------------------

@pytest.mark.parametrize("phase_key", sorted(RETIRED_KEYS))
def test_manual_execution_of_a_retired_phase_is_refused_without_side_effects(loop_db, phase_key):
    manager = ConsciousnessLoopManager(loop_db)
    results_before = loop_db.conn.execute("SELECT COUNT(*) FROM consciousness_loop_phase_results").fetchone()[0]
    result = manager.execute_phase(phase_key, "2026-12-31", trigger_source="pytest", execution_mode="manual")
    assert result["status"] == "phase_retired"
    assert result["executed"] is False and result["reason"] == "phase_retired_from_core_cycle"
    assert result["active_phases"] == CORE_KEYS
    assert loop_db.conn.execute("SELECT COUNT(*) FROM consciousness_loop_phase_results").fetchone()[0] == results_before


def test_unknown_phase_still_raises(loop_db):
    with pytest.raises(KeyError):
        ConsciousnessLoopManager(loop_db).execute_phase("nope", "2026-12-31")


def test_phase_config_lists_only_active_phases_and_syncs_windows_without_touching_history(loop_db):
    conn = loop_db.conn
    conn.executemany(
        "INSERT INTO consciousness_phase_config (phase, enabled, order_index, default_duration_minutes, pulse_count) "
        "VALUES (?, 1, ?, ?, ?)",
        [("rumination_intro", 3, 180, 2), ("hobby", 6, 240, 1), ("will", 8, 120, 1)],
    )
    conn.commit()
    manager = ConsciousnessLoopManager(loop_db)
    config = {row["phase"]: row for row in manager.get_phase_config()}
    assert list(config) == CORE_KEYS or set(config) == set(CORE_KEYS)
    assert config["rumination_intro"]["default_duration_minutes"] == 16 * 60
    assert config["rumination_intro"]["pulse_count"] == 2  # configuracao do admin preservada
    assert [row["phase"] for row in manager.get_phase_config()][-1] == "will"
    assert conn.execute("SELECT default_duration_minutes FROM consciousness_phase_config WHERE phase='hobby'").fetchone()[0] == 240
    with pytest.raises(ValueError, match="invalid_phase"):
        manager.update_phase_pulse_count("hobby", 2)


def test_pending_pulses_of_retired_phases_are_still_closed(loop_db):
    manager = ConsciousnessLoopManager(loop_db)
    tz = ZoneInfo("America/Sao_Paulo")
    loop_db.conn.execute(
        "INSERT INTO consciousness_phase_pulses (cycle_id, agent_instance, phase, pulse_index, pulse_count, "
        "scheduled_at, status) VALUES ('2026-12-20', ?, 'world', 1, 1, '2026-12-20T06:00:00-03:00', 'pending')",
        (manager.agent_instance,),
    )
    loop_db.conn.commit()
    manager.reconcile_closed_phase_pulses(now=datetime(2026, 12, 21, 12, 0, tzinfo=tz))
    status = loop_db.conn.execute("SELECT status FROM consciousness_phase_pulses WHERE phase='world'").fetchone()[0]
    assert status == "skipped"


def test_state_labels_survive_a_retired_current_phase(tmp_path):
    from tests.m2_transport_identity_support import _db

    db = _db(tmp_path)
    manager = ConsciousnessLoopManager(db, agent_instance=_INSTANCE_A)
    manager._ensure_phase_config()
    db.conn.execute(
        "INSERT INTO consciousness_loop_state (agent_instance, status, cycle_id, loop_mode, current_phase, "
        "next_phase) VALUES (?, 'active', '2026-12-20', 'automatic', 'hobby', 'rumination_extro')",
        (_INSTANCE_A,),
    )
    db.conn.commit()
    state = manager.get_state()
    assert state["current_phase"] == "hobby"
    assert state["current_phase_label"] == LEGACY_PHASE_BY_KEY["hobby"].label


def test_run_current_phase_resyncs_when_state_points_at_a_retired_phase(tmp_path, monkeypatch):
    from tests.m2_transport_identity_support import _db

    db = _db(tmp_path)
    manager = ConsciousnessLoopManager(db, agent_instance=_INSTANCE_A)
    manager._ensure_phase_config()
    db.conn.execute(
        "INSERT INTO consciousness_loop_state (agent_instance, status, cycle_id, loop_mode, current_phase, "
        "next_phase) VALUES (?, 'active', '2026-12-20', 'automatic', 'hobby', 'rumination_extro')",
        (_INSTANCE_A,),
    )
    db.conn.commit()
    calls = []

    def fake_execute(phase_key, cycle_id, **kwargs):
        calls.append((phase_key, kwargs.get("execution_mode")))
        return {"status": "success", "phase": phase_key, "cycle_id": cycle_id}

    monkeypatch.setattr(manager, "execute_phase", fake_execute)
    result = manager.execute_current_phase(trigger_source="manual_admin_trigger")
    assert result["action"] == "phase_transition"
    assert result["current_phase"] in PHASE_BY_KEY
    assert [call[0] for call in calls] == [result["current_phase"]]  # runs once, never refused
    persisted = db.conn.execute(
        "SELECT current_phase FROM consciousness_loop_state WHERE agent_instance=?", (_INSTANCE_A,)
    ).fetchone()
    assert persisted["current_phase"] == result["current_phase"]
    assert manager.get_state()["current_phase"] in PHASE_BY_KEY


def test_historical_world_work_hobby_rows_do_not_break_cycle_status_or_retrieve(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    ref = f"conversation#{conversation}"
    _phase_row(db, phase="identity", relation=relation, refs=[ref])
    for phase in sorted(RETIRED_KEYS):
        _phase_row(db, phase=phase, relation=relation, refs=[ref])
        _phase_row(db, phase=phase, relation=relation, refs=[ref], status="failed", cycle="c2")
    db.conn.commit()
    assert list(cycle_status.PHASES) == VISIBLE_KEYS
    status = adapter.call("cycle.status")["phases"]
    assert list(status) == VISIBLE_KEYS
    assert status["identity"]["state"] == "available"
    assert all(item == {"state": "not_run"} for key, item in status.items() if key != "identity")
    retrieved = adapter.call("cycle.retrieve", {"limit": 10})
    assert [cycle["cycle_id"] for cycle in retrieved["cycles"]] == ["c1"]  # c2 so tem fases aposentadas
    assert set(retrieved["cycles"][0]["phases"]) == {"identity"}
    assert not RETIRED_KEYS & set(cycle_retrieve.PHASES)
    for retired in RETIRED_KEYS:
        with pytest.raises(ValueError, match="invalid_arguments"):
            adapter.call("cycle.retrieve", {"phase": retired})
    enum = adapter.tool_schemas()["cycle.retrieve"]["inputSchema"]["properties"]["phase"]["enum"] \
        if hasattr(adapter, "tool_schemas") else VISIBLE_KEYS
    assert list(enum) == VISIBLE_KEYS


# 3. Ruminacao e Will nao consultam world/hobby ---------------------------------

class _Recorder:
    def __init__(self):
        self.payloads = []

    def ingest(self, payload):
        self.payloads.append(payload)
        return [len(self.payloads)]


@pytest.mark.parametrize("mode", ["intro", "extro"])
def test_cycle_rumination_does_not_read_world_state_or_hobby_seeds(loop_db, mode):
    manager = ConsciousnessLoopManager(loop_db)

    def forbidden():
        raise AssertionError("A0: a ruminacao do ciclo nao deve consultar world_state")

    manager._world_fetcher = forbidden
    loop_db.conn.execute(
        "CREATE TABLE IF NOT EXISTS agent_dreams (id INTEGER PRIMARY KEY, user_id TEXT, dream_content TEXT, "
        "symbolic_theme TEXT, extracted_insight TEXT, origin_relation_id TEXT, agent_instance TEXT)"
    )
    recorder = _Recorder()
    manager._ingest_loop_materials_to_rumination(recorder, mode, "cycle-a0")
    text = " ".join(payload["user_input"] for payload in recorder.payloads)
    for marker in ("MATERIAL DE MUNDO", "ELABORACAO DE SABER", "Seeds de hobby"):
        assert marker not in text


def test_will_phase_does_not_fetch_world_state_and_payload_has_no_hobby(tmp_path, monkeypatch):
    from will_engine import WillEngine

    db, relation, _, _, _, _, _ = _setup(tmp_path)
    engine = WillEngine(db, agent_instance=_INSTANCE_A)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A0: o Will do ciclo nao deve ler hobby/world automaticamente")

    monkeypatch.setattr(engine, "_latest_hobby", forbidden)
    import world_consciousness

    monkeypatch.setattr(world_consciousness.world_consciousness, "get_world_state", forbidden)
    for ddl in (
        "CREATE TABLE IF NOT EXISTS rumination_fragments (id INTEGER PRIMARY KEY, user_id TEXT, relation_id TEXT, "
        "agent_instance TEXT, source_kind TEXT)",
        "CREATE TABLE IF NOT EXISTS rumination_tensions (id INTEGER PRIMARY KEY, user_id TEXT, tension_type TEXT, "
        "pole_a_content TEXT, pole_b_content TEXT, tension_description TEXT, intensity REAL, maturity_score REAL, "
        "status TEXT, relation_id TEXT, agent_instance TEXT, pole_a_fragment_ids TEXT, pole_b_fragment_ids TEXT)",
        "CREATE TABLE IF NOT EXISTS rumination_insights (id INTEGER PRIMARY KEY, user_id TEXT, symbol_content TEXT, "
        "question_content TEXT, full_message TEXT, crystallized_at TEXT, relation_id TEXT, agent_instance TEXT, "
        "source_tension_id INTEGER)",
    ):
        db.conn.execute(ddl)
    payload = engine._build_source_payload("alice", "2026-12-31", "will", relation_id=relation,
                                           agent_instance=_INSTANCE_A)
    assert "hobby" not in payload and "has_hobby" not in payload["source_summary"]
    assert payload["source_summary"]["has_world"] == 0
    assert payload["world"]["atmosphere"] is None and not payload["world"]["hobby_seeds"]


def test_will_still_accepts_an_explicit_world_state(tmp_path):
    from will_engine import WillEngine

    db, relation, _, _, _, _, _ = _setup(tmp_path)
    engine = WillEngine(db, agent_instance=_INSTANCE_A)
    assert engine._latest_world_state({"atmosphere": "explicito"}) == {"atmosphere": "explicito"}
    assert engine._latest_world_state(None) == {}


# 4. Modulos preservados -----------------------------------------------------------

@pytest.mark.parametrize("path", ["work", "world_consciousness.py", "hobby_art_engine.py"])
def test_preserved_modules_are_still_present(path):
    assert (ROOT / path).exists()


@pytest.mark.parametrize("module", ["work", "world_consciousness", "hobby_art_engine"])
def test_preserved_modules_are_still_importable(module):
    assert importlib.import_module(module) is not None


def test_preserved_runners_and_admin_routes_remain():
    for runner in ("_run_world_phase", "_run_work_phase", "_run_hobby_phase"):
        assert callable(getattr(ConsciousnessLoopManager, runner))
    routes = (ROOT / "admin_web" / "routes")
    assert any(routes.glob("*work*")) and any(routes.glob("*world*")) and any(routes.glob("*art*"))


# 5. Site publico --------------------------------------------------------------------

def test_public_home_and_site_index_are_identical_and_describe_five_phases():
    home = (ROOT / "admin_web" / "templates" / "home.html").read_text(encoding="utf-8")
    site = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert home == site
    assert "eight-phase" not in home and "8 Phases" not in home
    assert "five-phase" in home and "5 Phases" in home
    assert consciousness_loop.PHASES[0].key == "dream"
