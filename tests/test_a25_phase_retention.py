"""A2.5 review round 3b: hidden inputs in synthesis lineage, Will in identity.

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
