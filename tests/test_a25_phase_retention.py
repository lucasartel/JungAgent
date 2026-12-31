"""A2.5 review rounds 3b/4: hidden inputs in synthesis lineage, Will in identity,
and downstream readers (Will states, meta prompt) after a retraction.

Same real harness as ``test_a25_retention_review``; only the LLM is stubbed.
"""
import json

from core.db.phase_source_lineage import trace_phase_sources
from tests.test_a25_retention_review import (
    ECHO, _INSTANCE_A, _fragment_id, _recent, world,
)


def test_later_synthesis_phase_withholds_after_hidden_input_retraction(world, monkeypatch):
    import jung_rumination

    eid = world.admit()
    world.run("extro", "input_cycle")
    exp_fragment = _fragment_id(world)
    _recent(world)
    normal = [r[0] for r in world.db.conn.execute(
        "SELECT id FROM rumination_fragments WHERE source_kind='conversation' ORDER BY id"
    )]
    def detect(_provider, prompt, **_kwargs):
        assert ECHO in prompt
        return json.dumps({"tensions": [{
            "type": "existential",
            "pole_a": {"content": ECHO, "fragment_ids": [normal[0]]},
            "pole_b": {"content": "segundo polo", "fragment_ids": [normal[1]]},
            "description": ECHO,
            "intensity": 0.95,
        }]})

    monkeypatch.setattr(jung_rumination, "_call_rumination_llm", detect)
    (tension,) = world.engine.detect_tensions("alice", relation_id=world.relation)
    assert json.loads(world.db.conn.execute(
        "SELECT experience_input_fragment_ids FROM rumination_tensions WHERE id=?", (tension,)
    ).fetchone()[0]) == [exp_fragment]
    world.db.conn.execute("UPDATE rumination_tensions SET status='ready_for_synthesis' WHERE id=?", (tension,))
    world.db.conn.execute("UPDATE rumination_fragments SET processed=1")
    world.db.conn.commit()

    def synthesize(_provider, prompt, **_kwargs):
        assert ECHO in prompt
        return json.dumps({"internal_thought": ECHO})

    monkeypatch.setattr(jung_rumination, "_call_rumination_llm", synthesize)
    _, phase_id = world.run("extro", "synthesis_cycle")
    assert world.row(phase_id)["source_refs_complete"] == 1
    insight = world.db.conn.execute("SELECT id FROM rumination_insights").fetchone()[0]
    world.correct(eid, "retraction")
    verdict = trace_phase_sources(
        world.db, [f"rumination_insight#{insight}"], agent_instance=_INSTANCE_A,
        relation_id=world.relation, participant_user_id="alice",
    )
    status = world.phases()["rumination_extro"]
    diary = world.adapter.call("cycle.retrieve")["cycles"][0]["phases"]["rumination_extro"]
    context = world.adapter.call("context.retrieve", world.claims)["items"]
    exposed = any(item["item_kind"] == "cycle_phase" and str(item["item_id"]) == str(phase_id) for item in context)
    assert (verdict.proven, status["state"], diary["state"], exposed) == (False, "withheld", "withheld", False)


def test_preliminary_will_in_identity_keeps_prior_derivative_reference_only(world, monkeypatch):
    import sys
    from types import SimpleNamespace
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from engines.circadian_interiority_bridge import fetch_pending_for_loop
    from engines import interiority_assimilation as asm
    from tests.test_a25_retention_review import _insight, _tension
    from will_engine import WillEngine

    eid = world.admit()
    world.run("extro", "old_cycle")
    fragment = _fragment_id(world)
    tension = _tension(world, [fragment], text=ECHO)
    _insight(world, tension, ECHO)
    for consumer, ref in ((asm.CONSUMER_META, "meta#1"), (asm.CONSUMER_WILL, "will_state#1")):
        for step in (asm.STATE_ELIGIBLE, asm.STATE_INCLUDED, asm.STATE_PROCESSED, asm.STATE_LINKED):
            assert asm._advance(
                world.db, agent_instance=_INSTANCE_A, consumer=consumer, experience_id=eid,
                to_state=step, cycle_id="old_cycle", derived_ref=ref if step == asm.STATE_LINKED else None,
            )
    assert not fetch_pending_for_loop(world.db, agent_instance=_INSTANCE_A,
                                      relation_id=world.relation, admin_user_id="alice")

    async def consolidate(**_kwargs):
        return {"success": True, "status": "no_conversations"}

    def generate(self, payload, source_phase):
        state = self._fallback_state(payload, source_phase)
        state["daily_text"] = next(row["message"] for row in payload["rumination"] if row["message"] == ECHO)
        return state

    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", SimpleNamespace(run_agent_identity_consolidation=consolidate))
    monkeypatch.setattr(AgentMetaConsciousnessEngine, "generate_cycle_reading", lambda *_a, **_k: {"id": 1})
    monkeypatch.setattr(WillEngine, "_generate_with_llm", generate)
    result = world.result("later_cycle", "identity")
    world.manager._run_identity_phase(result)
    phase_id = world.save(result)
    from core.db.erase import erase_relation
    erase_relation(world.db.conn, world.relation)
    row = world.row(phase_id)
    assert (ECHO in row["raw_result_json"], ECHO in row["artifacts_created_json"]) == (False, False)


def test_preliminary_will_state_withholds_derivative_after_source_retraction(world, monkeypatch):
    import sys
    from types import SimpleNamespace
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from engines.circadian_interiority_bridge import fetch_pending_for_loop
    from engines import interiority_assimilation as asm
    from tests.test_a25_retention_review import _insight, _tension
    from will_engine import WillEngine

    eid = world.admit()
    world.run("extro", "old_cycle")
    fragment = _fragment_id(world)
    tension = _tension(world, [fragment], text=ECHO)
    _insight(world, tension, ECHO)
    # Use IDs distinct from the upcoming generated state to avoid falsely
    # attributing its retention to a direct Corte 0 event.
    for consumer, ref in ((asm.CONSUMER_META, "meta#999"), (asm.CONSUMER_WILL, "will_state#999")):
        for step in (asm.STATE_ELIGIBLE, asm.STATE_INCLUDED, asm.STATE_PROCESSED, asm.STATE_LINKED):
            assert asm._advance(
                world.db, agent_instance=_INSTANCE_A, consumer=consumer, experience_id=eid,
                to_state=step, cycle_id="old_cycle", derived_ref=ref if step == asm.STATE_LINKED else None,
            )
    assert not fetch_pending_for_loop(world.db, agent_instance=_INSTANCE_A,
                                      relation_id=world.relation, admin_user_id="alice")

    async def consolidate(**_kwargs):
        return {"success": True, "status": "no_conversations"}

    def generate(self, payload, source_phase):
        state = self._fallback_state(payload, source_phase)
        state["daily_text"] = next(row["message"] for row in payload["rumination"] if row["message"] == ECHO)
        return state

    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", SimpleNamespace(run_agent_identity_consolidation=consolidate))
    monkeypatch.setattr(AgentMetaConsciousnessEngine, "generate_cycle_reading", lambda *_a, **_k: {"id": 1})
    monkeypatch.setattr(WillEngine, "_generate_with_llm", generate)
    result = world.result("later_cycle", "identity")
    world.manager._run_identity_phase(result)
    world.save(result)
    from will_engine import load_latest_will_state
    assert result["metrics"]["will_interiority_derivatives_read"] > 0
    scope = dict(user_id="alice", cycle_id="later_cycle", relation_id=world.relation,
                 agent_instance=_INSTANCE_A)
    before = load_latest_will_state(world.db, **scope)
    assert ECHO in before["daily_text"]
    world.correct(eid, "retraction")
    after = load_latest_will_state(world.db, **scope)
    assert not after or ECHO not in after["daily_text"]


def test_meta_prompt_payload_withholds_retracted_rumination_insight(world):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from tests.test_a25_retention_review import _insight, _tension

    eid = world.admit()
    world.run("extro", "old_cycle")
    tension_id = _tension(world, [_fragment_id(world)], text=ECHO)
    _insight(world, tension_id, ECHO)
    meta = AgentMetaConsciousnessEngine(world.db, agent_instance=_INSTANCE_A)
    before = meta._build_source_payload("alice", "later_cycle", {})
    assert ECHO in before["recent_rumination_insights"]
    world.correct(eid, "retraction")
    after = meta._build_source_payload("alice", "later_cycle", {})
    assert ECHO not in after["recent_rumination_insights"]


def test_meta_reading_that_read_a_derivative_is_withheld_after_retraction(world):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from tests.test_a25_retention_review import _insight, _tension

    eid = world.admit()
    world.run("extro", "old_cycle")
    insight = _insight(world, _tension(world, [_fragment_id(world)], text=ECHO), ECHO)
    meta = AgentMetaConsciousnessEngine(world.db, agent_instance=_INSTANCE_A)
    payload = meta._build_source_payload("alice", "later_cycle", {})
    assert ECHO in payload["recent_rumination_insights"]
    refs = sorted(meta._rumination_derivative_refs)
    assert refs == [f"rumination_insight#{insight}"]
    meta._save_reading(
        "alice", "later_cycle", {"dominant_form": ECHO}, {"rumination_derivative_refs": refs},
        "identity_phase", "generated",
    )
    assert ECHO in (meta.get_latest_reading("alice") or {}).get("dominant_form", "")
    world.correct(eid, "retraction")
    assert not meta.get_latest_reading("alice")


def test_unreadable_recorded_refs_are_withheld(world):
    from engines.rumination_experience_retention import withheld_readers

    world.admit()
    world.db.conn.execute(
        "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, "
        "source_summary_json) VALUES ('alice','c','will','generated',?,?)",
        (_INSTANCE_A, '{"rumination_derivative_refs": "oops"}'),
    )
    world.db.conn.commit()
    assert withheld_readers(world.db, _INSTANCE_A, "agent_will_states")
