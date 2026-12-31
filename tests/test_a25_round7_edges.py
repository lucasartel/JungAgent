"""A2.5 review round 7: indirect Will <-> meta text in phases, Scholar consent,
malformed ref ids (fail-closed per record).

Same real harness as ``test_a25_retention_review``; synthetic text, offline.
"""
import json
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from engines import interiority_assimilation as asm
from engines.interiority_derived_guard import (
    DEPENDENCY_KEY, DERIVED_META, DERIVED_WILL, experience_derived_ids, withheld_derived_ids)
from engines.rumination_experience_retention import SUMMARY_REFS_KEY, safe_record_id
from tests.test_a25_reader_propagation import _derivative, _held, _meta, _will
from tests.test_a25_retention_review import ECHO, _INSTANCE_A, _insight, _tension, world  # noqa: F401


def _link_will_to_experience(world, eid, will_id):
    """Corte 0 ledger link: ``will_state#id`` derived from the experience."""
    for step in (asm.STATE_ELIGIBLE, asm.STATE_INCLUDED, asm.STATE_PROCESSED, asm.STATE_LINKED):
        assert asm._advance(
            world.db, agent_instance=_INSTANCE_A, consumer=asm.CONSUMER_WILL, experience_id=eid,
            to_state=step, cycle_id="old_cycle",
            derived_ref=f"will_state#{will_id}" if step == asm.STATE_LINKED else None)


# -- 1. indirect Will <-> meta text keeps the phases reference-only ----------------------

def test_indirect_experience_edge_is_detected_in_both_directions(world):
    eid = world.admit()
    world.run("extro", "old_cycle")
    will = _will(world, {})
    _link_will_to_experience(world, eid, will)
    meta_reads_will = _meta(world, {DEPENDENCY_KEY: [f"will_state#{will}"]})
    will_reads_meta = _will(world, {DEPENDENCY_KEY: [f"meta_consciousness#{meta_reads_will}"]})
    unrelated = _meta(world, {DEPENDENCY_KEY: []})
    meta_ids = experience_derived_ids(world.db, agent_instance=_INSTANCE_A, kind=DERIVED_META)
    will_ids = experience_derived_ids(world.db, agent_instance=_INSTANCE_A, kind=DERIVED_WILL)
    assert meta_ids == {meta_reads_will} and will_ids == {will, will_reads_meta}
    assert unrelated not in meta_ids


def test_identity_phase_keeps_meta_text_inherited_through_will_reference_only(world, monkeypatch):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine
    from engines.circadian_interiority_bridge import fetch_pending_for_loop
    from will_engine import WillEngine

    eid = world.admit()
    world.run("extro", "old_cycle")
    will = _will(world, {})
    _link_will_to_experience(world, eid, will)
    meta = _meta(world, {DEPENDENCY_KEY: [f"will_state#{will}"]})
    for consumer in (asm.CONSUMER_META,):
        for step in (asm.STATE_ELIGIBLE, asm.STATE_INCLUDED, asm.STATE_PROCESSED, asm.STATE_LINKED):
            assert asm._advance(
                world.db, agent_instance=_INSTANCE_A, consumer=consumer, experience_id=eid,
                to_state=step, cycle_id="old_cycle",
                derived_ref="meta_consciousness#999" if step == asm.STATE_LINKED else None)
    assert not fetch_pending_for_loop(world.db, agent_instance=_INSTANCE_A,
                                      relation_id=world.relation, admin_user_id="alice")

    async def consolidate(**_kwargs):
        return {"success": True, "status": "no_conversations"}

    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job",
                        SimpleNamespace(run_agent_identity_consolidation=consolidate))
    monkeypatch.setattr(AgentMetaConsciousnessEngine, "generate_cycle_reading",
                        lambda *_a, **_k: {"id": meta, "dominant_form": ECHO})
    monkeypatch.setattr(WillEngine, "_generate_with_llm",
                        lambda self, payload, phase: {**self._fallback_state(payload, phase),
                                                      "daily_text": ECHO})
    result = world.result("later_cycle", "identity")
    world.manager._run_identity_phase(result)
    assert result["metrics"]["will_interiority_derivatives_read"] >= 1
    assert ECHO not in json.dumps(result["raw_result"])
    phase_id = world.save(result)
    row = world.row(phase_id)
    assert not any(ECHO in (row[c] or "") for c in
                   ("raw_result_json", "artifacts_created_json", "output_summary"))


def test_meta_engine_counts_the_derived_will_it_read(world):
    from agent_meta_consciousness import AgentMetaConsciousnessEngine

    eid = world.admit()
    world.run("extro", "old_cycle")
    will = _will(world, {})
    world.db.conn.execute("UPDATE agent_will_states SET relation_id=? WHERE id=?",
                          (world.relation, will))
    world.db.conn.commit()
    engine = AgentMetaConsciousnessEngine(world.db, agent_instance=_INSTANCE_A)
    engine._build_source_payload("alice", "c", {})
    assert engine.experience_derivatives_read == 0
    _link_will_to_experience(world, eid, will)
    engine._build_source_payload("alice", "c", {})
    assert engine.experience_derivatives_read == 1


# -- 2. Scholar fallback honours the Relation's consent ------------------------------------

def test_scholar_fallback_skips_relation_without_consent(world):
    from scholar_engine import ScholarEngine

    _derivative(world)
    world.db.conn.execute("UPDATE rumination_insights SET symbol_content='TEMA_ORDINARIO', "
                          "source_tension_id=NULL")
    world.db.conn.execute(
        "CREATE TABLE IF NOT EXISTS agent_identity_contradictions (id INTEGER PRIMARY KEY, "
        "contradiction_type TEXT, pole_a TEXT, pole_b TEXT, status TEXT, salience REAL, "
        "last_activated_at TEXT, updated_at TEXT, created_at TEXT)")
    scholar = ScholarEngine(world.db)
    assert "TEMA_ORDINARIO" in scholar._derive_fallback_topic("alice", "", "", "")["topic"]
    world.db.conn.execute("UPDATE agent_relations SET consent_status='pending' WHERE relation_id=?",
                          (world.relation,))
    world.db.conn.commit()
    # Pending consent: the insight branch is skipped (the fixture has no next source).
    with pytest.raises(sqlite3.OperationalError, match="agent_identity_core"):
        scholar._derive_fallback_topic("alice", "", "", "")


# -- 3. malformed ids never raise, only the affected record is withheld --------------------

BAD_IDS = ["\u00b2", "\u0663", "9" * 30, str(2 ** 63), "0", "-1", " 7", "1.5", "", "#"]


def test_safe_record_id_accepts_only_positive_sqlite_ints():
    assert [safe_record_id(v) for v in (1, "12", 2 ** 63 - 1)] == [1, 12, 2 ** 63 - 1]
    assert not any(safe_record_id(v) for v in (*BAD_IDS, True, 1.0, None, 2 ** 63, -3, b"1"))


def test_giant_digit_ref_does_not_abort_the_instance_read(world):
    eid, ref = _derivative(world)
    giant = "9" * 5000
    assert safe_record_id(giant) is None and safe_record_id("0" * 5000 + "1") is None
    good = _will(world, {SUMMARY_REFS_KEY: [ref]})
    bad = _will(world, {SUMMARY_REFS_KEY: [f"rumination_insight#{giant}"]})
    good_meta = _meta(world, {DEPENDENCY_KEY: [f"will_state#{good}"]})
    bad_meta = _meta(world, {DEPENDENCY_KEY: [f"will_state#{giant}"]})
    assert _held(world, DERIVED_WILL) == {bad} and _held(world, DERIVED_META) == {bad_meta}
    assert good not in _held(world, DERIVED_WILL) and good_meta not in _held(world, DERIVED_META)
    world.correct(eid, "retraction")
    assert _held(world, DERIVED_WILL) == {good, bad}


def test_malformed_ref_ids_withhold_only_the_affected_record(world):
    eid, ref = _derivative(world)
    good_will = _will(world, {SUMMARY_REFS_KEY: [ref]})
    bad_wills = [_will(world, {SUMMARY_REFS_KEY: [f"rumination_insight#{bad}"]}) for bad in BAD_IDS]
    good_meta = _meta(world, {DEPENDENCY_KEY: [f"will_state#{good_will}"]})
    bad_metas = [_meta(world, {DEPENDENCY_KEY: [f"will_state#{bad}"]}) for bad in BAD_IDS]
    held_will, held_meta = _held(world, DERIVED_WILL), _held(world, DERIVED_META)
    assert held_will == set(bad_wills) and held_meta == set(bad_metas)
    assert good_will not in held_will and good_meta not in held_meta
    # downstream consumers of the same reads do not raise either
    assert experience_derived_ids(world.db, agent_instance=_INSTANCE_A, kind=DERIVED_WILL)
    world.correct(eid, "retraction")
    assert good_will in _held(world, DERIVED_WILL) and good_meta in _held(world, DERIVED_META)


def test_malformed_ledger_refs_do_not_break_the_read(world):
    eid = world.admit()
    world.run("extro", "old_cycle")
    world.correct(eid, "retraction")
    for bad in BAD_IDS:
        world.db.conn.execute(
            "UPDATE interiority_assimilation_events SET derived_ref=? WHERE experience_id=?",
            (f"will_state#{bad}", eid))
        assert withheld_derived_ids(world.db, agent_instance=_INSTANCE_A, kind=DERIVED_WILL) == set()


def test_ref_to_a_row_of_another_instance_is_withheld(world):
    _, ref = _derivative(world)
    other = world.db.conn.execute(
        "INSERT INTO agent_will_states (user_id, cycle_id, phase, status, agent_instance, "
        "source_summary_json) VALUES ('alice','c','will','generated','other_instance','{}')"
    ).lastrowid
    world.db.conn.commit()
    foreign = _meta(world, {DEPENDENCY_KEY: [f"will_state#{other}"]})
    assert foreign in _held(world, DERIVED_META)
