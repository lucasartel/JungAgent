"""A3: what the novelty check may read, what a retraction reaches, and gap reopening.

Real engine, schema and loop runner; only the LLM is stubbed. Offline, synthetic, $0.
"""
import json

import pytest

import jung_rumination
from core.db import knowledge_questions as kq
from engines import rumination_experience_retention as retention
from engines import rumination_novelty_inputs as novelty_inputs
from tests import test_a25_extro_experience_lineage as a25
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_a2_real_producers import _no_network  # noqa: F401
from tests.test_a3_rumination_epistemology import BOND, SOLITUDE, World
from tests.test_i2_cycle_will import _dream, _enable
from tests.test_r1complement_questions import (
    _conversation as _turn, _db, _question, _register, _revisions, _row)

COMPARE = "Compare o novo insight"
LEGACY = "INSIGHT_SEM_LINHAGEM"


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def _proven_insight(world, ids_a, ids_b):
    (tension,) = world.detect(ids_a, ids_b)
    insight = world.synthesize(tension)
    assert insight
    world.db.conn.execute(
        "UPDATE rumination_tensions SET status='synthesized' WHERE id=?", (tension,))
    world.db.conn.commit()
    return insight


def _legacy_insight(world, user="alice", relation=None, text=LEGACY):
    tension, _ = world.ready_tension()
    world.db.conn.execute(
        "UPDATE rumination_tensions SET status='synthesized' WHERE id=?", (tension,))
    insight = world.db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "full_message,status,crystallized_at) VALUES (?,?,?,?,?,'ready',datetime('now','+1 day'))",
        (user, _INSTANCE_A, relation, tension, text)).lastrowid
    world.db.conn.commit()
    return insight


# -- novelty check ------------------------------------------------------------

def test_novelty_registers_every_insight_it_read(world):
    known = _proven_insight(world, *world.pair())
    legacy = _legacy_insight(world, relation=world.relation)
    world.ready_tension()
    world.prompts.clear()

    _, phase_id = world.run("intro")

    (compared,) = world.seen(COMPARE)
    assert LEGACY not in compared
    row = world.row(phase_id)
    refs = json.loads(row["source_refs"])
    assert f"rumination_insight#{known}" in refs
    assert f"rumination_insight#{legacy}" not in refs
    assert row["source_refs_complete"] == 1
    assert world.adapter.call("cycle.status")["phases"]["rumination_intro"]["state"] == "available"


def test_novelty_reads_a_dream_insight_only_where_dreams_may_be_read(world):
    dream = _dream(world.db, world.relation, world.conversation)
    ids = world.pair("dream", table="agent_dreams", source=dream)
    _enable(world.db)
    insight = _proven_insight(world, *ids)
    ref = f"rumination_insight#{insight}"

    def read():
        return novelty_inputs.previous_insights(world.engine, "alice", world.relation)[1]

    assert read() == [ref]
    world.engine._retention_scope = retention.SCOPE_BLOCKED  # rumination_extro
    assert read() == []
    world.engine._retention_scope = retention.SCOPE_ALL
    _enable(world.db, False)
    assert read() == []


def test_relationless_history_keeps_the_phase_incomplete(world):
    admin = world.engine.admin_user_id  # only the admin has a Relation-less history
    _legacy_insight(world, user=admin)
    world.engine._phase_source_refs, world.engine._phase_untracked = [], set()

    assert world.engine._validate_novelty("novo", admin) is True

    (compared,) = world.seen(COMPARE)
    assert LEGACY in compared
    assert world.engine._phase_source_refs == []
    assert world.engine._phase_untracked == {novelty_inputs.UNTRACKED_HISTORY}


# -- retraction after consolidation -------------------------------------------

def test_a_retracted_experience_withholds_the_tension_it_matured(tmp_path, monkeypatch):
    world = a25.World(tmp_path, monkeypatch)
    conn = world.db.conn

    def conversation_fragment():
        fragment = conn.execute(
            "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
            "content,source_kind,source_conversation_id,emotional_weight) "
            "VALUES ('alice',?,?,'desejo','f','conversation',?,0.8)",
            (_INSTANCE_A, world.relation, world.conversation)).lastrowid
        conn.commit()
        return fragment

    def detect(id_a, id_b):
        answer = json.dumps({"tensions": [{
            "type": "desejo_medo", "description": "d", "intensity": 0.8,
            "pole_a": {"content": SOLITUDE, "fragment_ids": [id_a]},
            "pole_b": {"content": BOND, "fragment_ids": [id_b]}}]})
        with monkeypatch.context() as patch:
            patch.setattr(jung_rumination, "_call_rumination_llm", lambda *_a, **_k: answer)
            (tension,) = world.engine.detect_tensions("alice", relation_id=world.relation)
        return tension

    tension = detect(conversation_fragment(), conversation_fragment())
    eid = world.admit()
    world.run("extro")
    derived = conn.execute(
        "SELECT id FROM rumination_fragments WHERE source_kind='experience'").fetchone()[0]
    conn.execute("UPDATE rumination_fragments SET processed=0 WHERE id=?", (derived,))
    assert detect(derived, conversation_fragment()) == tension

    def blocked():
        return retention.withheld(world.db, _INSTANCE_A, "tensions", retention.SCOPE_BLOCKED)

    assert tension not in blocked()
    world.correct(eid, "retraction")
    assert tension in blocked()
    successor = detect(conversation_fragment(), conversation_fragment())
    row = dict(conn.execute(
        "SELECT * FROM rumination_tensions WHERE id=?", (successor,)).fetchone())
    assert successor != tension and successor not in blocked()
    assert derived not in json.loads(row["pole_a_fragment_ids"])


# -- knowledge gaps -----------------------------------------------------------

def _gap(db, relation, conversation):
    return db.add_knowledge_gap(
        "alice", "tema", "o que sustenta o vinculo?", source_kind="conversation",
        source_refs=[f"conversation#{conversation}"], relation_id=relation)


def test_new_anchor_on_a_closed_gap_is_traced_without_reopening_it(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "alice")
    first, second = (_turn(db, relation, num=n) for n in (1, 2))
    gap = _gap(db, relation, first)
    db.resolve_knowledge_gap(gap)

    assert _gap(db, relation, first) == gap  # retry of the same event
    assert _revisions(db, gap) == []
    assert _gap(db, relation, second) == gap

    (trace,) = _revisions(db, gap)
    assert trace["change_kind"] == "evidence_after_closure"
    assert trace["origin_relation_id"] == relation
    assert f"conversation#{second}" in trace["snapshot_json"]
    assert _row(db, gap)["status"] == "resolved"


def test_an_open_gap_recurrence_adds_no_history(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "alice")
    first, second = (_turn(db, relation, num=n) for n in (1, 2))
    gap = _gap(db, relation, first)
    assert _gap(db, relation, second) == gap
    assert _revisions(db, gap) == []


def test_an_answered_question_can_be_reopened_with_its_history(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "alice")
    first, second = (_turn(db, relation, num=n) for n in (1, 2))
    gap = _question(db, relation, num=first)["gap_id"]
    kq.transition_question_state(db, gap, "answered", reason="fonte lida")

    again = _question(db, relation, num=second)

    assert again["reused"] and again["question_state"] == "answered"
    reopened = kq.transition_question_state(db, gap, "active", reason="objecao nova")
    assert reopened["question_state"] == "active"
    history = sorted(_revisions(db, gap), key=lambda item: item["id"])
    assert [(item["change_kind"], item["question_state"]) for item in history][-2] == (
        "evidence_after_closure", "answered")
    assert [item["question_state"] for item in history] == [
        "active", "answered", "answered", "active"]
