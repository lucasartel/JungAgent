"""I1 audit round 3: meta proof of its own, structural scan filter, revoked-while-generating.

Offline, synthetic, $0. Blocks follow the audit: 1 meta reading (``source_lineage``,
no own proof, older valid reading), 2 rumination scan with tens of thousands of rows
without proof, 3 consent revoked while ``conversation.compose`` generates.
"""
import json

import pytest

from engines import rumination_read
from engines.circadian_interiority_bridge import ensure_schema
from tests.i1_support import I1World, blob, items
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation
from tests.test_conversation_compose import ComposeEngine
from tests.test_i1_audit_round2 import (
    ABSENT, WITHHELD, _dream_insight, _effects, _meta, _meta_state)
from tests.test_i1_retention_influence import _derived


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    w.adapter.conversation_engine = ComposeEngine()
    ensure_schema(w.db)  # the assimilation ledger exists in every real database
    return w


def _clean_lineage(world, **extra):
    return {"source_lineage": {"version": 1, "source_refs": [f"conversation#{world.conversation}"],
                               "source_refs_complete": 1, "untracked_inputs": [], **extra}}


# -- block 1: the meta reading must prove itself ---------------------------------------

def test_source_lineage_refs_are_inspected_and_a_clean_one_is_served(world):
    _meta(world, _clean_lineage(world))
    assert _meta_state(world)["state"] == "available"


def test_a_dream_ancestor_inside_source_lineage_source_refs_is_absent(world):
    insight = _dream_insight(world)
    for refs in ([f"rumination_insight#{insight}"], ["dream#3"],
                 [f"conversation#{world.conversation}", f"rumination_insight#{insight}"]):
        _meta(world, {"source_lineage": {"source_refs": refs, "source_refs_complete": 1,
                                         "untracked_inputs": []}})
        assert _meta_state(world) == ABSENT, refs  # opaque, never "withheld"
        world.db.conn.execute("DELETE FROM agent_meta_consciousness")
        world.db.conn.commit()


@pytest.mark.parametrize("extra", [{"untracked_inputs": ["loop_results"]},
                                   {"source_refs_complete": 0},
                                   {"source_refs": "conversation#1"}])
def test_source_lineage_that_is_incomplete_or_unreadable_is_absent(world, extra):
    lineage = _clean_lineage(world)
    lineage["source_lineage"].update(extra)
    _meta(world, lineage)
    assert _meta_state(world) == ABSENT


@pytest.mark.parametrize("summary", [None, {}, {"conversation_count": 3, "has_will": 1,
                                                "rumination_count": 2, "loop_result_count": 4},
                                     {"source_refs": []}, {"source_lineage": "x"}])
def test_a_clean_cycle_phase_never_stands_in_for_the_readings_own_proof(world, summary):
    _meta(world, summary)  # the cycle's identity phase is available and rooted
    assert _meta_state(world) == ABSENT


def test_a_hidden_newer_meta_never_masks_an_older_valid_one(world):
    older = _meta(world, _clean_lineage(world), cycle="cyc-old", form="OLDER_VALID")
    insight = _dream_insight(world)
    cases = [{"source_lineage": {"source_refs": [f"rumination_insight#{insight}"],
                                 "source_refs_complete": 1, "untracked_inputs": []}},
             {"has_dream": 1}, "not json", {}, {"derived_dependency_refs": ["will_state#999"]}]
    for n, summary in enumerate(cases):
        _meta(world, summary, cycle=f"cyc-new{n}", form=f"HIDDEN_FORM{n}")
    meta = _meta_state(world)
    assert meta["state"] == "available" and meta["item"]["ref"] == f"meta#{older}"
    assert meta["item"]["dominant_form"] == "OLDER_VALID"
    assert "HIDDEN_FORM" not in blob(world.read("identity.read"))


def test_the_search_for_an_older_meta_is_bounded(world, monkeypatch):
    from engines import identity_read
    monkeypatch.setattr(identity_read, "META_CANDIDATES", 25)
    monkeypatch.setattr(identity_read, "META_BATCH", 10)
    _meta(world, _clean_lineage(world), cycle="cyc-old", form="TOO_OLD")
    for n in range(identity_read.META_CANDIDATES):
        _meta(world, {}, cycle=f"cyc-h{n}", form=f"HIDDEN{n}")
    assert _meta_state(world) == ABSENT  # never an unbounded walk back in time


def test_a_held_newest_meta_falls_back_to_an_older_clean_one_else_is_withheld(world):
    eid, _, _, insight = _derived(world)
    held = {"rumination_derivative_refs": [f"rumination_insight#{insight}"]}
    _meta(world, held, cycle="cyc-held")
    assert _meta_state(world)["state"] == "available"
    world.correct(eid, "retraction")
    assert _meta_state(world) == WITHHELD  # only a real correction, and nothing else valid
    older = _meta(world, _clean_lineage(world), cycle="cyc-clean", form="CLEAN_OLDER")
    world.db.conn.execute("UPDATE agent_meta_consciousness SET id=id")  # ids stay ordered
    newest = _meta(world, held, cycle="cyc-held2")
    assert newest > older
    served = _meta_state(world)
    assert served["state"] == "available" and served["item"]["ref"] == f"meta#{older}"


# -- block 2: structural scan filter ---------------------------------------------------

def _flood(world, count, *, conversation, kind="conversation", relation=None):
    rows = [("alice", _INSTANCE_A, relation or world.relation, "thought", f"NOPROOF{n}",
             kind, conversation, 0.5) for n in range(count)]
    world.db.conn.executemany(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id,emotional_weight) VALUES (?,?,?,?,?,?,?,?)",
        rows)
    world.db.conn.commit()


def test_twenty_thousand_rows_without_proof_never_hide_a_valid_fragment(world):
    valid = world.fragment("VALID_FRAGMENT")  # the oldest row of the Relation
    _flood(world, 7000, conversation=None)          # no origin at all
    _flood(world, 7000, conversation=999999)        # origin conversation does not exist
    _flood(world, 3000, conversation=world.conv_carol)   # another participant's conversation
    _flood(world, 3000, conversation=None, kind="opinion")  # unsupported origin kind
    assert rumination_read.MAX_SCAN_ROWS == 20000
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert [f["id"] for f in items(out, "fragments")] == [valid]
    assert out["next_cursor"] is None
    assert "NOPROOF" not in blob(out)
    assert out["kinds"]["fragments"]["state"] == "available"


def test_rows_that_pass_the_structural_filter_still_face_the_trace_and_the_ceiling(world, monkeypatch):
    foreign = _conversation(world.db, world.rel_carol, instance=_INSTANCE_A, user="alice")
    valid = world.fragment("VALID_FRAGMENT")
    _flood(world, 150, conversation=foreign)  # exists, is alice's, but lives in another Relation
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 120)
    with_hidden = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert "NOPROOF" not in blob(with_hidden)
    assert [f["content"] for f in items(with_hidden, "fragments")] == ["VALID_FRAGMENT"]
    assert with_hidden["kinds"]["fragments"]["state"] == "available"
    assert with_hidden["next_cursor"] is None

    # Removing the visible row leaves only hidden rows past MAX_SCAN_ROWS:
    # must return an empty page with NO cursor (never reveal hidden rows or ids).
    world.db.conn.execute("DELETE FROM rumination_fragments WHERE id=?", (valid,))
    world.db.conn.commit()
    hidden_only = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert "NOPROOF" not in blob(hidden_only)
    assert hidden_only["kinds"]["fragments"] == {
        "state": "empty", "items": [], "correction_withheld": 0}
    assert hidden_only["next_cursor"] is None

    # Compare byte-for-byte against a world with no hidden rows.
    world.db.conn.execute("DELETE FROM rumination_fragments")
    world.db.conn.commit()
    assert blob(hidden_only) == blob(
        world.read("rumination.query", {"kinds": ["fragments"], "limit": 5}))
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (id,user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id,emotional_weight) "
        "VALUES (?,'alice',?,?,'thought','VALID_FRAGMENT','conversation',?,0.7)",
        (valid, _INSTANCE_A, world.relation, world.conversation))
    world.db.conn.commit()
    assert blob(with_hidden) == blob(
        world.read("rumination.query", {"kinds": ["fragments"], "limit": 5}))


def test_tensions_and_insights_without_any_structure_never_hide_valid_ones(world, monkeypatch):
    valid_fragment = world.fragment("VALID_F")
    valid_tension = world.tension([valid_fragment], "VALID_T")
    valid_insight = world.insight(valid_tension, "VALID_I")
    conn = world.db.conn
    conn.executemany(
        "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
        "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,status) "
        "VALUES ('alice',?,?, 'value_behavior',?,'[]',?,'[]','open')",
        [(_INSTANCE_A, world.relation, f"EMPTY{n}A", f"EMPTY{n}B") for n in range(300)])
    conn.executemany(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "full_message,status) VALUES ('alice',?,?,NULL,?,'ready')",
        [(_INSTANCE_A, world.relation, f"ORPHAN{n}") for n in range(300)])
    conn.commit()
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 100)
    out = world.read("rumination.query", {"limit": 5})
    assert [t["id"] for t in items(out, "tensions")] == [valid_tension]
    assert [i["id"] for i in items(out, "insights")] == [valid_insight]
    assert out["next_cursor"] is None and "EMPTY" not in blob(out) and "ORPHAN" not in blob(out)


def test_storage_preparation_adds_the_scope_indexes_idempotently(world):
    from engines.interiority_storage import prepare_interiority_storage
    assert prepare_interiority_storage(world.db) and prepare_interiority_storage(world.db)
    names = {r[0] for r in world.db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_rumination_%_scope'")}
    assert {"idx_rumination_fragments_scope", "idx_rumination_tensions_scope",
            "idx_rumination_insights_scope"} <= names


# -- block 3: consent revoked WHILE compose generates -----------------------------------

class RevokingEngine(ComposeEngine):
    """Revokes the Relation's consent (or erases it) in the middle of the generation."""

    def __init__(self, world, how="revoke"):
        super().__init__()
        self.world, self.how = world, how

    def _generate_thesis(self, user_input, history):
        conn = self.world.db.conn
        if self.how == "revoke":
            conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?",
                         (self.world.relation,))
        else:
            from core.db.erase import erase_relation
            erase_relation(conn, self.world.relation)
        conn.commit()
        return super()._generate_thesis(user_input, history)


def _compositions(world):
    return [tuple(r) for r in world.db.conn.execute(
        "SELECT idempotency_key, status, package_json FROM interiority_mcp_compositions")]


@pytest.mark.parametrize("how", ["revoke", "erase"])
def test_consent_revoked_during_generation_never_stores_a_completed_package(world, how):
    eid, *_ = _derived(world)
    engine = RevokingEngine(world, how)
    world.adapter.conversation_engine = engine
    with pytest.raises(ValueError, match="relation_not_eligible"):
        world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": "kr"})
    assert engine.calls == 1  # the provider ran: the refusal happened at the write
    rows = _compositions(world)
    # an erase removes the composition rows themselves; a revocation leaves a released key
    assert (rows or how == "erase") and all(
        status != "completed" and not package for _, status, package in rows)
    # a replay of the same key is refused too (an erase also drops the credential), and
    # still nothing completed is stored
    with pytest.raises(ValueError):
        world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": "kr"})
    assert all(status != "completed" for _, status, _ in _compositions(world))


def test_a_refused_write_does_not_consume_a_dream(world, monkeypatch):
    delivered = []
    monkeypatch.setattr(world.db, "mark_dream_delivered", lambda n: delivered.append(n) or True,
                        raising=False)

    class DreamEngine(RevokingEngine):
        pass

    world.adapter.conversation_engine = DreamEngine(world)
    with pytest.raises(ValueError, match="relation_not_eligible"):
        world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": "kd"})
    assert delivered == []


def test_eligible_compose_still_completes_normally(world):
    out = world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": "ok"})
    assert out["identity_block"]
    assert [s for _, s, _ in _compositions(world)] == ["completed"]
    assert _effects(world)
