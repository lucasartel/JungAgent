"""A2.5 review round: retention, concurrent erase, Corte 0 seal, lineage depth.

Same real harness as ``test_a25_extro_experience_lineage``: only the LLM is
stubbed. Synthetic text, offline, $0.
"""
import json

from core.db.erase import erase_relation, verify_relation_erase
from core.db.phase_source_lineage import trace_phase_sources
from engines import interiority_assimilation as asm
from engines import rumination_experience_retention as retention
from tests.test_a25_extro_experience_lineage import (  # noqa: F401
    ECHO, EXTRO, SRC, _INSTANCE_A, world)

_WRITES = {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP"}


def _recent(world):
    world.db.conn.executemany(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id,emotional_weight) "
        "VALUES ('alice',?,?,'thought',?,'conversation',?,0.8)",
        [(_INSTANCE_A, world.relation, text, world.conversation)
         for text in ("fragmento comum A", "fragmento comum B")])
    world.db.conn.commit()


def _tension(world, fragment_ids, status="open", connected=None, text="polo"):
    refs = json.dumps(fragment_ids)
    cur = world.db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
        "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,status,"
        "connected_tension_ids) VALUES ('alice',?,?,'t',?,?,'b',?,?,?)",
        (_INSTANCE_A, world.relation, text, refs, refs, status,
         json.dumps(connected) if connected else None))
    world.db.conn.commit()
    return cur.lastrowid


def _insight(world, tension_id, text, connected=None):
    cur = world.db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "connected_tension_ids,full_message,status) VALUES ('alice',?,?,?,?,?,'ready')",
        (_INSTANCE_A, world.relation, tension_id,
         json.dumps(connected) if connected else None, text))
    world.db.conn.commit()
    return cur.lastrowid


def _fragment_id(world):
    return world.db.conn.execute("SELECT id FROM rumination_fragments").fetchone()[0]


# -- retention, concurrent erase, phase isolation -------------------------------------

def test_erase_before_ingest_finishes_does_not_restore_content(world, monkeypatch):
    import jung_rumination
    original = jung_rumination._call_rumination_llm

    def finish(provider, prompt, **kwargs):
        answer = original(provider, prompt, **kwargs)
        if "RELATO DE EXPERIENCIA" in prompt:
            erase_relation(world.db.conn, world.relation)
            assert verify_relation_erase(world.db.conn, world.relation) == {}
        return answer

    monkeypatch.setattr(jung_rumination, "_call_rumination_llm", finish)
    world.admit()
    world.run("extro")
    assert not world.db.conn.execute(
        "SELECT 1 FROM rumination_fragments WHERE content LIKE ?", (f"%{ECHO}%",)).fetchone()
    # The digest that still ran after the erase wrote counts only, never text.
    for row in world.db.conn.execute("SELECT * FROM rumination_log"):
        assert ECHO not in json.dumps(dict(row)) and SRC not in json.dumps(dict(row))


def test_correction_that_lands_while_the_model_works_writes_nothing(world, monkeypatch):
    import jung_rumination
    original = jung_rumination._call_rumination_llm
    eid = world.admit()

    def finish(provider, prompt, **kwargs):
        answer = original(provider, prompt, **kwargs)
        if "RELATO DE EXPERIENCIA" in prompt:
            world.correct(eid, "retraction")
        return answer

    monkeypatch.setattr(jung_rumination, "_call_rumination_llm", finish)
    world.run("extro")
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments").fetchone()[0] == 0
    assert world.state(eid) != "derived_linked"
    assert world.phases()["rumination_extro"]["state"] != "available"


def test_intro_excludes_derivative(world):
    world.admit()
    world.run("extro")
    _recent(world)
    world.prompts.clear()
    world.run("intro", "intro_after_extro")
    assert not any(ECHO in p for p in world.prompts)


def test_detection_excludes_retracted_historical_derivative(world):
    eid = world.admit()
    world.run("extro")
    world.db.conn.execute("UPDATE rumination_fragments SET processed=1 WHERE source_kind='experience'")
    world.db.conn.commit()
    world.correct(eid, "retraction")
    _recent(world)
    world.prompts.clear()
    world.engine.detect_tensions("alice", relation_id=world.relation)
    assert not any(ECHO in p for p in world.prompts)


def test_ready_synthesis_excludes_retracted_tension(world):
    eid = world.admit()
    world.run("extro")
    fragment = _fragment_id(world)
    _tension(world, [fragment], status="ready_for_synthesis", text=ECHO)
    world.correct(eid, "retraction")
    world.prompts.clear()
    world.run("extro", "synthesis")
    assert not any(ECHO in p for p in world.prompts)
    tension = world.db.conn.execute("SELECT * FROM rumination_tensions").fetchone()
    assert world.engine._synthesize_tension(dict(tension)) is None  # direct callers too
    assert not any(ECHO in p for p in world.prompts)


def test_novelty_check_never_sends_a_retracted_insight(world):
    eid = world.admit()
    world.run("extro")
    tension = _tension(world, [_fragment_id(world)])
    world.db.conn.execute("UPDATE rumination_insights SET status='x'")
    _insight(world, tension, ECHO)
    world.correct(eid, "retraction")
    world.prompts.clear()
    assert world.engine._validate_novelty("outro insight", "alice", relation_id=world.relation)
    assert not any(ECHO in p for p in world.prompts)


def test_will_reads_skip_retracted_derivatives_from_earlier_cycles(world):
    from will_engine import WillEngine

    eid = world.admit()
    world.run("extro", "earlier_cycle")
    tension = _tension(world, [_fragment_id(world)], text=ECHO)
    _insight(world, tension, ECHO)
    will = WillEngine(world.db, agent_instance=_INSTANCE_A)
    args = dict(relation_id=world.relation, agent_instance=_INSTANCE_A)
    assert will._recent_rumination("alice", **args) and will._active_rumination_tensions("alice", **args)
    world.correct(eid, "retraction")
    assert will._recent_rumination("alice", **args) == []
    assert will._active_rumination_tensions("alice", **args) == []


def test_lineage_is_transitive_for_telegram_and_identity_blocks(world):
    world.admit()
    world.run("extro")
    root = _tension(world, [_fragment_id(world)])
    child = _tension(world, [], connected=[root])          # no experience fragment of its own
    insight = _insight(world, child, "texto", connected=[root])
    grand = _insight(world, child, "outro texto")          # via the connected tension only
    derived = retention.derived_ids(world.db, _INSTANCE_A, blocked_only=False)
    assert {root, child} <= derived["tensions"] and {insight, grand} <= derived["insights"]
    sql, params = world.engine._withheld_exclusion("insights", deliverable=True)
    assert insight in params and grand in params
    assert world.engine.check_and_deliver("alice", relation_id=world.relation) is None
    from identity_rumination_bridge import IdentityRuminationBridge
    bridge_sql, bridge_params = IdentityRuminationBridge(
        world.db, agent_instance=_INSTANCE_A)._experience_derived_exclusion(_INSTANCE_A, "tensions")
    assert child in bridge_params


# -- Corte 0 seal and lineage depth ----------------------------------------------------

def test_extro_preserves_complete_seal(world):
    from engines.circadian_interiority_bridge import ensure_schema
    ensure_schema(world.db)
    eid = world.admit()
    for consumer in asm.CONSUMERS:
        for state in (asm.STATE_ELIGIBLE, asm.STATE_INCLUDED, asm.STATE_PROCESSED, asm.STATE_LINKED):
            assert asm._advance(
                world.db, agent_instance=_INSTANCE_A, consumer=consumer, experience_id=eid,
                to_state=state, cycle_id="legacy",
                derived_ref="conversation#1" if state == asm.STATE_LINKED else None)

    def seal():
        return tuple(world.db.conn.execute(
            "SELECT derived_refs_json,state_updated_at FROM interiority_loop_feed_state "
            "WHERE experience_id=?", (eid,)).fetchone())
    before = seal()
    world.run("extro", "now")
    assert world.state(eid) == asm.STATE_LINKED and seal() == before


def test_actual_reference_walk_respects_depth(world):
    world.admit()
    world.run("extro")
    ref = [f"rumination_fragment#{_fragment_id(world)}"]
    kwargs = dict(agent_instance=_INSTANCE_A, relation_id=world.relation, participant_user_id="alice")
    assert trace_phase_sources(world.db, ref, max_depth=1, **kwargs).proven is False
    assert trace_phase_sources(world.db, ref, **kwargs).proven is True


# -- will_material tracked even without fragments --------------------------------------

def test_will_material_without_fragments_is_still_tracked(world, monkeypatch):
    import will_engine
    monkeypatch.setattr(will_engine, "load_latest_will_state",
                        lambda *_a, **_k: {"dominant_will": "saber", "daily_text": "texto sintetico"})
    world.admit()
    result, phase_id = world.run("extro")
    assert any("MATERIAL VOLITIVO" in p for p in world.prompts)
    assert world.db.conn.execute("SELECT COUNT(*) FROM rumination_fragments "
                                 "WHERE source_kind='loop_material'").fetchone()[0] == 0
    assert result["raw_result"]["rumination"]["injected_materials"]["untracked_inputs"] == [
        "will_material"]
    assert world.row(phase_id)["source_refs_complete"] == 0


# -- reads without writes --------------------------------------------------------------

def test_status_and_retrieve_write_nothing_context_retrieve_only_audits(world):
    """cycle.status/cycle.retrieve: zero writes. context.retrieve keeps the M3 audit row.

    ``interiority_mcp_events`` for ``context.retrieve`` is an M3 contract
    (``observability.query``; see ``test_m3_cross_session_http_mcp``): it is the
    ONLY write allowed there, and it carries no content.
    """
    world.admit()
    world.run("extro")
    conn = world.db.conn
    for name, args in (("cycle.status", {}), ("cycle.retrieve", {}),
                       ("context.retrieve", world.claims)):
        world.adapter.call(name, args)  # warm lazy schema creation outside the measured window
    audit = lambda: conn.execute("SELECT COUNT(*) FROM interiority_mcp_events").fetchone()[0]
    for name in ("cycle.status", "cycle.retrieve"):
        statements, before, events = [], conn.total_changes, audit()
        conn.set_trace_callback(statements.append)
        try:
            world.adapter.call(name, {})
        finally:
            conn.set_trace_callback(None)
        assert conn.total_changes == before and audit() == events, name
        assert not [s for s in statements if s.lstrip().split()[0].upper() in _WRITES], name
    statements, events = [], audit()
    conn.set_trace_callback(statements.append)
    try:
        world.adapter.call("context.retrieve", world.claims)
    finally:
        conn.set_trace_callback(None)
    # Idempotent ``CREATE TABLE IF NOT EXISTS`` from admission changes no data.
    dml = {"INSERT", "UPDATE", "DELETE", "REPLACE"}
    writes = [s for s in statements if s.lstrip().split()[0].upper() in dml]
    assert audit() == events + 1
    assert writes and all("interiority_mcp_events" in s for s in writes), writes
    row = conn.execute("SELECT * FROM interiority_mcp_events ORDER BY id DESC LIMIT 1").fetchone()
    assert row["operation"] == "context.retrieve" and ECHO not in json.dumps(dict(row))


def test_second_instance_cannot_see_phase(world):
    from engines.interiority_circuit import InteriorityCircuit
    from engines.interiority_mcp_adapter import InteriorityMCPAdapter
    from tests.m2_transport_identity_support import _INSTANCE_B, _generator, _issued, _register
    world.admit()
    world.run("extro")
    relation = _register(world.db, "alice", instance=_INSTANCE_B)
    binding = _issued(world.db, "alice", relation, instance=_INSTANCE_B)
    circuit = InteriorityCircuit(world.db, _generator, agent_instance=_INSTANCE_B)
    adapter = InteriorityMCPAdapter(world.db, circuit, binding["secret"])
    assert adapter.call("cycle.status")["phases"]["rumination_extro"]["state"] == "not_run"
    assert adapter.call("cycle.retrieve")["cycles"] == []


def test_extro_caps_ingestions_per_pass(world):
    ids = [world.admit(f"k{index}", f"Relato sintetico distinto {index}") for index in range(5)]
    world.run("extro", "first")
    assert len(world.extro_prompts()) == 3
    assert sum(world.state(eid) == asm.STATE_LINKED for eid in ids) == 3
    world.run("extro", "second")
    assert len(world.extro_prompts()) == 5
    assert sum(world.state(eid) == asm.STATE_LINKED for eid in ids) == 5
