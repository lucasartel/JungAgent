"""A2: the REAL identity / rumination producers, through the real runner and writer.

No phase row is inserted by hand: ``_run_identity_phase`` / ``_run_rumination_phase``
run for real (real ``RuminationEngine``, real tables, only the LLM stubbed) and
``_save_phase_result`` persists them. Offline, synthetic, $0.
"""
import json
import socket
import sys
import types

import pytest

import jung_rumination
from consciousness_loop import ConsciousnessLoopManager
from jung_rumination import RuminationEngine
from engines.insight_sources import parse_record
from tests import rumination_lineage_support as rl
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_m3_mcp_adapter import _setup

SYNTHESIS = json.dumps({"internal_thought": "SYNTHETIC_THOUGHT", "core_image": "img",
                        "internal_question": "q?", "depth_score": 0.6, "novelty_score": 0.8})


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*_a, **_k):
        raise AssertionError("network is forbidden in offline tests")
    monkeypatch.setattr(socket.socket, "connect", _blocked)


class Producers:
    def __init__(self, tmp_path, monkeypatch):
        (self.db, self.relation, self.conversation, _, _, self.adapter, _) = _setup(tmp_path)
        self.engine = RuminationEngine(self.db, agent_instance=_INSTANCE_A)
        self.db.conn.execute("INSERT OR IGNORE INTO users (user_id, user_name) VALUES ('alice','Alice')")
        self.db.conn.commit()
        self.monkeypatch = monkeypatch
        self.prompts = []
        monkeypatch.setattr(jung_rumination, "_call_rumination_llm", self._llm)
        provider = types.ModuleType("llm_providers_stub")
        import llm_providers
        monkeypatch.setattr(llm_providers, "create_llm_provider", lambda *_a, **_k: provider)
        manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
        manager.db, manager.agent_instance, manager.admin_user_id = self.db, _INSTANCE_A, "alice"
        for name, value in (("_promote_from_placeholder", lambda _r: None),
                            ("_count_rows", lambda _t: 0),
                            ("_inject_working_memory_context", lambda _r, state: state),
                            ("_refresh_relational_state_snapshot", lambda _r: None)):
            monkeypatch.setattr(manager, name, value)
        self.manager = manager

    def _llm(self, _provider, prompt, **_kwargs):
        self.prompts.append(prompt)
        return SYNTHESIS

    def result(self, cycle, phase):
        return {"cycle_id": cycle, "phase": phase, "trigger_name": "test", "trigger_source": "test",
                "status": "running", "started_at": "now", "completed_at": "now", "duration_ms": 1,
                "input_summary": "", "output_summary": "", "artifacts_created": [],
                "warnings": [], "errors": [], "metrics": {}, "raw_result": {}, "source_refs": None}

    def save(self, result):
        result["output_summary"] = result["output_summary"] or "summary"
        return self.manager._save_phase_result(result, register_post_commit=False)

    def row(self, phase_id):
        return self.db.conn.execute(
            "SELECT * FROM consciousness_loop_phase_results WHERE id=?", (phase_id,)).fetchone()

    def ready_tension(self, *, fragments=1, own_conversation=True, living_questions=False):
        """A ready tension over fragments that cite a real conversation of the Relation."""
        ids = [self.db.conn.execute(
            "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
            "content,source_conversation_id,source_kind,processed) "
            "VALUES ('alice',?,?,'thought','c',?,'conversation',1)",
            (_INSTANCE_A, self.relation,
             self.conversation if own_conversation else None)).lastrowid for _ in range(fragments)]
        tension = self.db.conn.execute(
            "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
            "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,"
            "tension_description,intensity,maturity_score,evidence_count,first_detected_at,status) "
            "VALUES ('alice',?,?,'value_behavior','a',?,'b',?,'d',0.8,0.9,3,'2026-01-01T00:00:00',"
            "'ready_for_synthesis')",
            (_INSTANCE_A, self.relation, json.dumps(ids[:1]), json.dumps(ids[1:] or ids))).lastrowid
        self.db.conn.commit()
        return tension, ids

    def run(self, mode, cycle="r1"):
        result = self.result(cycle, f"rumination_{mode}")
        self.manager._run_rumination_phase(result, mode)
        result["status"] = "success"
        return result, self.save(result)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return Producers(tmp_path, monkeypatch)


@pytest.mark.parametrize("mode", ["intro", "extro"])
def test_real_rumination_persists_full_insight_sources_and_stays_available(world, mode):
    tension, fragments = world.ready_tension(fragments=2)
    result, phase_id = world.run(mode)
    insight = world.db.conn.execute("SELECT * FROM rumination_insights").fetchone()
    record = parse_record(insight["synthesis_refs_json"])
    assert record is not None and record["tension_id"] == tension
    for fragment in fragments:
        assert f"rumination_fragment#{fragment}" in record["refs"]
    assert f"conversation#{world.conversation}" in record["refs"]
    retention = result["raw_result"]["rumination"]["insight_retention"]
    assert retention == {"created": 1, "traceable": 1, "retained": {}}
    row = world.row(phase_id)
    assert row["source_refs_complete"] == 1
    phase = f"rumination_{mode}"
    status = world.adapter.call("cycle.status")["phases"][phase]
    assert status["state"] == "available"
    assert "SYNTHETIC_THOUGHT" not in row["source_refs"]


def test_real_rumination_with_living_questions_keeps_the_insight_incomplete(world):
    world.monkeypatch.setattr(RuminationEngine, "_living_questions_for_synthesis",
                              lambda *_a, **_k: "SYNTHETIC_QUESTION", raising=True)
    world.ready_tension()
    result, phase_id = world.run("intro")
    insight = world.db.conn.execute("SELECT synthesis_refs_json FROM rumination_insights").fetchone()
    assert parse_record(insight[0]) is None
    assert json.loads(insight[0])["complete"] is False
    assert result["raw_result"]["rumination"]["insight_retention"]["retained"] == {
        "insight_sources_incomplete": 1}
    assert world.row(phase_id)["source_refs_complete"] == 0
    assert world.adapter.call("cycle.status")["phases"]["rumination_intro"]["state"] == "withheld"


def test_real_rumination_over_a_fragment_without_origin_is_not_traceable(world):
    world.ready_tension(own_conversation=False)
    result, phase_id = world.run("extro")
    retention = result["raw_result"]["rumination"]["insight_retention"]
    assert retention["traceable"] == 0 and sum(retention["retained"].values()) == 1
    assert world.adapter.call("cycle.status")["phases"]["rumination_extro"]["state"] == "withheld"
    retained = world.adapter.call("cycle.retrieve")["transformation_chain"]["retained_phases"]
    assert "rumination_extro" in retained


def _identity(world):
    """The real identity runner: only collaborators that need a network are stubbed."""
    async def consolidate(**_kwargs):
        return {"success": True, "status": "no_conversations", "processed_count": 0,
                "elements_total": 0, "total_conversations": 0, "errors": []}
    module = types.ModuleType("agent_identity_consolidation_job")
    module.run_agent_identity_consolidation = consolidate
    world.monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", module)

    class Builder:
        def __init__(self, *_a, **_k): pass
        def build_current_mind_state(self, **_k): return {"current_phase": "synthetic"}

    class Meta:
        def __init__(self, *_a, **_k): pass
        def generate_cycle_reading(self, **_k): return {"id": 1, "internal_questions": []}

    class Will:
        def __init__(self, *_a, **_k): pass
        def refresh_cycle_state(self, **_k): return {"id": 2, "daily_text": "ok"}

    for name, symbol, replacement in (
            ("agent_identity_context_builder", "AgentIdentityContextBuilder", Builder),
            ("agent_meta_consciousness", "AgentMetaConsciousnessEngine", Meta),
            ("will_engine", "WillEngine", Will)):
        stub = types.ModuleType(name)
        setattr(stub, symbol, replacement)
        world.monkeypatch.setitem(sys.modules, name, stub)
    result = world.result("i1", "identity")
    world.manager._run_identity_phase(result)
    result["status"] = "success"
    return result, world.save(result)


def test_real_identity_phase_declares_untracked_inputs_and_is_never_complete(world):
    result, phase_id = _identity(world)
    row = world.row(phase_id)
    assert row["source_refs_complete"] == 0
    status = world.adapter.call("cycle.status")["phases"]["identity"]
    assert status["state"] == "withheld"
    assert world.adapter.call("cycle.retrieve")["transformation_chain"]["retained_phases"][
        "identity"] in {"incomplete_provenance", "unknown_provenance"}
