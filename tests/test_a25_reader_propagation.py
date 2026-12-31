"""A2.5 review round 6: Will <-> meta propagation, fail-closed refs, sibling readers.

Same real harness as ``test_a25_retention_review``; synthetic text, offline.
"""
import json
import sqlite3

import pytest

from core.config import Config
from engines.interiority_derived_guard import (
    DEPENDENCY_KEY, DERIVED_META, DERIVED_WILL, withheld_derived_ids)
from engines.rumination_experience_retention import SUMMARY_REFS_KEY
from tests.test_a25_retention_review import (
    ECHO, _INSTANCE_A, _fragment_id, _insight, _tension, world)


def _will(world, summary):
    cur = world.db.conn.execute(
        "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, "
        "source_summary_json) VALUES ('alice','c','will','generated',?,?)",
        (_INSTANCE_A, json.dumps(summary)))
    world.db.conn.commit()
    return cur.lastrowid


def _meta(world, summary):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine

    engine = AgentMetaConsciousnessEngine(world.db, agent_instance=_INSTANCE_A)
    return engine._save_reading(
        "alice", "c", {"dominant_form": ECHO}, summary, "identity_phase", "generated")


def _held(world, kind):
    return withheld_derived_ids(world.db, agent_instance=_INSTANCE_A, kind=kind)


def _derivative(world):
    eid = world.admit()
    world.run("extro", "old_cycle")
    insight = _insight(world, _tension(world, [_fragment_id(world)], text=ECHO), ECHO)
    return eid, f"rumination_insight#{insight}"


def test_retention_propagates_will_to_meta_and_meta_to_will(world):
    eid, ref = _derivative(world)
    will = _will(world, {SUMMARY_REFS_KEY: [ref]})
    meta_reads_will = _meta(world, {DEPENDENCY_KEY: [f"will_state#{will}"]})
    meta = _meta(world, {SUMMARY_REFS_KEY: [ref]})
    will_reads_meta = _will(world, {DEPENDENCY_KEY: [f"meta_consciousness#{meta}"]})
    chain = _will(world, {DEPENDENCY_KEY: [f"meta_consciousness#{meta_reads_will}"]})
    assert not (_held(world, DERIVED_META) | _held(world, DERIVED_WILL))
    world.correct(eid, "retraction")
    assert _held(world, DERIVED_META) == {meta_reads_will, meta}
    assert _held(world, DERIVED_WILL) == {will, will_reads_meta, chain}


def test_propagation_terminates_on_cycles_and_keeps_unrelated_rows(world):
    eid, ref = _derivative(world)
    a = _will(world, {DEPENDENCY_KEY: []})
    b = _meta(world, {DEPENDENCY_KEY: [f"will_state#{a}"], SUMMARY_REFS_KEY: [ref]})
    world.db.conn.execute(
        "UPDATE agent_will_states SET source_summary_json=? WHERE id=?",
        (json.dumps({DEPENDENCY_KEY: [f"meta_consciousness#{b}"]}), a))
    clean = _meta(world, {DEPENDENCY_KEY: []})
    world.db.conn.commit()
    world.correct(eid, "retraction")
    assert _held(world, DERIVED_WILL) == {a} and _held(world, DERIVED_META) == {b}
    assert clean not in _held(world, DERIVED_META)


def test_invalid_or_missing_refs_are_withheld(world):
    eid, ref = _derivative(world)
    gone = _will(world, {SUMMARY_REFS_KEY: [f"rumination_insight#{9999}"]})
    null_key = _will(world, {SUMMARY_REFS_KEY: None})
    null_ref = _will(world, {SUMMARY_REFS_KEY: [None]})
    wrong_type = _will(world, {SUMMARY_REFS_KEY: [7, {"a": 1}]})
    ok = _will(world, {SUMMARY_REFS_KEY: [ref]})
    missing_dep = _meta(world, {DEPENDENCY_KEY: ["will_state#9999"]})
    bad_dep = _meta(world, {DEPENDENCY_KEY: [None]})
    null_dep = _meta(world, {DEPENDENCY_KEY: None})
    assert _held(world, DERIVED_WILL) == {gone, null_key, null_ref, wrong_type}
    assert _held(world, DERIVED_META) == {missing_dep, bad_dep, null_dep}
    assert ok not in _held(world, DERIVED_WILL)
    # a ref that points to a derivative deleted later is released only by proof
    world.db.conn.execute("DELETE FROM rumination_insights")
    world.db.conn.commit()
    assert ok in _held(world, DERIVED_WILL)


def test_readers_record_the_will_and_meta_they_read(world):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from will_engine import WillEngine

    world.admit()
    meta_id = _meta(world, {})
    will_id = _will(world, {})
    world.db.conn.execute(
        "UPDATE agent_will_states SET relation_id=? WHERE id=?", (world.relation, will_id))
    world.db.conn.commit()
    will = WillEngine(world.db, agent_instance=_INSTANCE_A)
    will.derived_dependency_refs = set()
    assert will._latest_meta_consciousness("alice", agent_instance=_INSTANCE_A)
    assert will.derived_dependency_refs == {f"meta_consciousness#{meta_id}"}
    meta = AgentMetaConsciousnessEngine(world.db, agent_instance=_INSTANCE_A)
    meta._derived_dependency_refs = set()
    meta._latest_will("alice")
    assert all(ref.startswith("will_state#") for ref in meta._derived_dependency_refs)


def test_scholar_fallback_topic_stays_in_instance_and_hides_retracted(world):
    from scholar_engine import ScholarEngine

    eid, _ = _derivative(world)
    world.db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,symbol_content,"
        "full_message,status) VALUES ('alice','other_instance',NULL,'OTHER_INSTANCE_INSIGHT',"
        "'OTHER_INSTANCE_INSIGHT','ready')")
    world.db.conn.execute("UPDATE rumination_insights SET symbol_content=? WHERE agent_instance=?",
                          (ECHO, _INSTANCE_A))
    world.db.conn.commit()
    world.db.conn.execute(
        "CREATE TABLE IF NOT EXISTS agent_identity_contradictions (id INTEGER PRIMARY KEY, "
        "contradiction_type TEXT, pole_a TEXT, pole_b TEXT, status TEXT, salience REAL, "
        "last_activated_at TEXT, updated_at TEXT, created_at TEXT)")
    scholar = ScholarEngine(world.db)
    assert scholar.agent_instance == _INSTANCE_A
    first = scholar._derive_fallback_topic("alice", "", "", "")
    assert "OTHER_INSTANCE_INSIGHT" not in json.dumps(first) and ECHO in first["topic"]
    world.correct(eid, "retraction")
    # With the insight withheld the fallback moves on to its next source (a table
    # this minimal fixture does not create), instead of returning the insight.
    with pytest.raises(sqlite3.OperationalError, match="agent_identity_core"):
        scholar._derive_fallback_topic("alice", "", "", "")


def test_chat_engine_rumination_reader_hides_experience_insights(world, monkeypatch):
    from core.engine import JungianEngine

    eid, _ = _derivative(world)
    _insight(world, _tension(world, [], text="ordinaria"), "INSIGHT_ORDINARIO")
    monkeypatch.setattr(Config, "AGENT_INSTANCE", _INSTANCE_A)
    engine = JungianEngine.__new__(JungianEngine)
    engine.db = world.db
    items = engine._fetch_recent_rumination_insights("alice", limit=5, relation_id=world.relation)
    assert ECHO not in items and "INSIGHT_ORDINARIO" in items
    world.correct(eid, "retraction")
    assert ECHO not in engine._fetch_recent_rumination_insights(
        "alice", limit=5, relation_id=world.relation)
