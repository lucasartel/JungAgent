"""Regression tests for lab circadian loop failures (#173 follow-up hotfix)."""
from __future__ import annotations

import json

import pytest

from consciousness_loop import ConsciousnessLoopManager
from engines.instance_consciousness_scheduler import _InstanceDatabaseView
from engines.will_scope import scope_context
from tests.m2_transport_identity_support import _db, _register
from will_engine import WillEngine

ADMIN_USER = "lucas-admin"
CYCLE = "2026-12-20"


def _seed_shared_root_db(tmp_path):
    db = _db(tmp_path)
    db.agent_instance = "jung_v1"
    db.register_agent_instance(instance_id="jung_v1", display_name="Jung v1", host_kind="native")
    db.register_agent_instance(
        instance_id="jung_openbot", display_name="Jung OpenBot", host_kind="openbot"
    )
    rel_v1 = _register(db, ADMIN_USER, instance="jung_v1")
    rel_openbot = _register(db, ADMIN_USER, instance="jung_openbot")
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS rumination_insights (
            id INTEGER PRIMARY KEY, user_id TEXT, relation_id TEXT, agent_instance TEXT,
            symbol_content TEXT, question_content TEXT, full_message TEXT, crystallized_at TEXT
        )"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS rumination_tensions (
            id INTEGER PRIMARY KEY, user_id TEXT, relation_id TEXT, agent_instance TEXT,
            tension_type TEXT, pole_a TEXT, pole_b TEXT, tension_description TEXT,
            intensity REAL, status TEXT, updated_at TEXT
        )"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS agent_hobby_artifacts (
            id INTEGER PRIMARY KEY, user_id TEXT, relation_id TEXT, agent_instance TEXT,
            cycle_id TEXT, title TEXT, summary TEXT, evaluation_summary TEXT,
            prompt_used TEXT, created_at TEXT
        )"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS agent_meta_consciousness (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, cycle_id TEXT,
            dominant_form TEXT, integration_note TEXT, internal_questions_json TEXT,
            raw_state_json TEXT, created_at TEXT
        )"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS agent_will_states (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT,
            scope_kind TEXT, cycle_id TEXT, phase TEXT, trigger_source TEXT,
            status TEXT, dominant_will TEXT, secondary_will TEXT, constrained_will TEXT,
            will_conflict TEXT, saber_score REAL, relacionar_score REAL, expressar_score REAL,
            attention_bias_note TEXT, daily_text TEXT, source_summary_json TEXT,
            agent_stance TEXT, created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    db.conn.commit()
    return db, rel_v1, rel_openbot


def test_two_instances_in_same_process_resolve_will_and_identity_without_mismatch_or_leak(
    tmp_path, monkeypatch
):
    db, rel_v1, rel_openbot = _seed_shared_root_db(tmp_path)
    view_v1 = _InstanceDatabaseView(db, "jung_v1")
    view_openbot = _InstanceDatabaseView(db, "jung_openbot")

    # Root DB stays bound to jung_v1, while each view resolves ONLY its own Relation.
    scope_v1 = scope_context(
        view_v1,
        agent_instance="jung_v1",
        relation_id=rel_v1,
        resolve_participant_user_id=ADMIN_USER,
    )
    scope_openbot = scope_context(
        view_openbot,
        agent_instance="jung_openbot",
        relation_id=rel_openbot,
        resolve_participant_user_id=ADMIN_USER,
    )
    assert scope_v1["agent_instance"] == "jung_v1"
    assert scope_v1["relation_id"] == rel_v1
    assert scope_openbot["agent_instance"] == "jung_openbot"
    assert scope_openbot["relation_id"] == rel_openbot

    # Cross-instance claims and conflicting server bindings remain refused (no weakening).
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        scope_context(
            view_openbot,
            agent_instance="jung_v1",
            relation_id=rel_v1,
            resolve_participant_user_id=ADMIN_USER,
        )
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        scope_context(
            view_openbot,
            agent_instance="jung_openbot",
            bound_instance="jung_v1",
            relation_id=rel_openbot,
            resolve_participant_user_id=ADMIN_USER,
        )
    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        scope_context(
            view_openbot,
            agent_instance="jung_openbot",
            relation_id=rel_v1,
            resolve_participant_user_id=ADMIN_USER,
        )

    # Exact call path from _run_identity_phase and _run_will_phase -> WillEngine.refresh_cycle_state.
    def _fake_llm(_self, _payload, source_phase):
        return {
            "dominant_will": "saber",
            "secondary_will": "expressar",
            "constrained_will": "relacionar",
            "will_conflict": f"{source_phase}-conflict",
            "saber_score": 40.0,
            "relacionar_score": 20.0,
            "expressar_score": 30.0,
            "attention_bias_note": "synthetic-bias",
            "daily_text": f"synthetic-{source_phase}",
            "agent_stance": "curioso",
        }

    monkeypatch.setattr(WillEngine, "_generate_with_llm", _fake_llm)
    monkeypatch.setattr(WillEngine, "_latest_world_state", lambda _self, _ws=None: {})
    for instance_id, view, expected_rel in (
        ("jung_v1", view_v1, rel_v1),
        ("jung_openbot", view_openbot, rel_openbot),
    ):
        for phase in ("identity", "will"):
            res = WillEngine(view, agent_instance=instance_id).refresh_cycle_state(
                user_id=ADMIN_USER,
                cycle_id=CYCLE,
                source_phase=phase,
                trigger_source=f"consciousness_loop_{phase}",
                current_state={"current_phase": {"name": "fase", "tone": "calmo"}},
                world_state={},
            )
            assert res["agent_instance"] == instance_id
            assert res["relation_id"] == expected_rel

    rows = db.conn.execute(
        "SELECT agent_instance, relation_id FROM agent_will_states ORDER BY agent_instance"
    ).fetchall()
    assert {(row[0], row[1]) for row in rows} == {
        ("jung_v1", rel_v1),
        ("jung_openbot", rel_openbot),
    }


def test_save_phase_result_serializes_dict_artifact_summary_for_identity(tmp_path):
    db, _, _ = _seed_shared_root_db(tmp_path)
    manager = ConsciousnessLoopManager(
        _InstanceDatabaseView(db, "jung_v1"), agent_instance="jung_v1"
    )
    phase_dict = {"name": "Integracao", "tone": "sereno", "theme": "continuidade"}
    result = manager._build_placeholder_result(
        CYCLE,
        manager._phase_window_for()["phase"],
        "scheduled_trigger",
        "automatic",
    )
    result["phase"] = "identity"
    result["status"] = "completed"
    result["raw_result"]["current_mind_state"] = {"current_phase": phase_dict}
    manager._record_virtual_artifact(
        result,
        artifact_type="current_mind_state",
        artifact_id=None,
        artifact_table="agent_identity_context_builder",
        summary=phase_dict,
    )
    # Also cover a dict appended directly to artifacts_created without _record_virtual_artifact.
    result["artifacts_created"].append(
        {
            "artifact_type": "raw_dict_artifact",
            "artifact_id": None,
            "artifact_table": "synthetic",
            "summary": {"nested": "ok", "count": 2},
        }
    )

    phase_result_id = manager._save_phase_result(result, register_post_commit=False)
    assert isinstance(phase_result_id, int)

    stored = db.conn.execute(
        "SELECT artifact_type, summary FROM consciousness_loop_artifacts ORDER BY id ASC"
    ).fetchall()
    assert len(stored) == 2
    assert stored[0][0] == "current_mind_state"
    assert json.loads(stored[0][1]) == phase_dict
    assert stored[1][0] == "raw_dict_artifact"
    assert json.loads(stored[1][1]) == {"nested": "ok", "count": 2}


def test_identity_phase_summary_extracts_name_from_current_phase_dict(tmp_path, monkeypatch):
    import sys
    import types

    db, _, _ = _seed_shared_root_db(tmp_path)

    async def _consolidate(**_kwargs):
        return {
            "success": True,
            "status": "no_conversations",
            "processed_count": 0,
            "elements_total": 0,
            "total_conversations": 0,
            "errors": [],
        }

    consolidation_module = types.ModuleType("agent_identity_consolidation_job")
    consolidation_module.run_agent_identity_consolidation = _consolidate
    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", consolidation_module)

    phase_holder = [{"current_phase": {"name": "Integracao", "tone": "sereno"}}]

    class _Builder:
        def __init__(self, *_args, **_kwargs):
            pass

        def build_current_mind_state(self, **_kwargs):
            return dict(phase_holder[0])

    class _MetaEngine:
        def __init__(self, *_args, **_kwargs):
            pass

        def generate_cycle_reading(self, **_kwargs):
            return {"id": 1, "internal_questions": [], "integration_note": "ok"}

    class _WillEngine:
        def __init__(self, *_args, **_kwargs):
            pass

        def refresh_cycle_state(self, **_kwargs):
            return {"id": 2, "daily_text": "ok", "dominant_will": "saber"}

    for mod_name, symbol, replacement in (
        ("agent_identity_context_builder", "AgentIdentityContextBuilder", _Builder),
        ("agent_meta_consciousness", "AgentMetaConsciousnessEngine", _MetaEngine),
        ("will_engine", "WillEngine", _WillEngine),
    ):
        mod = types.ModuleType(mod_name)
        setattr(mod, symbol, replacement)
        monkeypatch.setitem(sys.modules, mod_name, mod)

    manager = ConsciousnessLoopManager(
        _InstanceDatabaseView(db, "jung_v1"), agent_instance="jung_v1"
    )
    manager.admin_user_id = ADMIN_USER
    monkeypatch.setattr(manager, "_promote_from_placeholder", lambda _result: None)
    monkeypatch.setattr(manager, "_count_rows", lambda _table: 0)
    monkeypatch.setattr(manager, "_inject_working_memory_context", lambda _result, state: state)
    monkeypatch.setattr(manager, "_refresh_relational_state_snapshot", lambda _result: None)

    def _base_result(cycle_id):
        return {
            "cycle_id": cycle_id,
            "phase": "identity",
            "status": "running",
            "raw_result": {},
            "metrics": {},
            "warnings": [],
            "errors": [],
            "artifacts_created": [],
            "started_at": "2026-12-20T00:00:00+00:00",
        }

    with_name = manager._run_identity_phase(_base_result("cycle-named"))
    mind_artifact = next(
        a for a in with_name["artifacts_created"] if a["artifact_type"] == "current_mind_state"
    )
    assert mind_artifact["summary"] == "Integracao"

    # Also verify fallback when current_phase dict lacks a name.
    phase_holder[0] = {"current_phase": {"tone": "silencioso"}}
    without_name = manager._run_identity_phase(_base_result("cycle-fallback"))
    fallback_artifact = next(
        a for a in without_name["artifacts_created"] if a["artifact_type"] == "current_mind_state"
    )
    assert fallback_artifact["summary"] == "estado mental atual sintetizado"
