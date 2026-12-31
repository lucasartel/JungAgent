"""A2 round 2: strict transitive anti-echo and opaque results (negative cases).

Offline, synthetic, $0. Covers rootless cycles, fragments that only *claim* a
conversation, leaves recognised by prefix only, insights that omitted inputs, and
results whose existence is private (failed / corrected / privacy-uncertain /
foreign / dream-derived): all of them must look exactly like a phase that never
ran, in ``cycle.status`` and in ``cycle.retrieve`` (ordering, truncation,
``retained_phases`` and superseding included).
"""
import json

import pytest

from core.db import phase_source_lineage as lineage
from core.db.phase_source_lineage import trace_phase_sources
from engines import cycle_retrieve
from engines.insight_sources import build_record
from tests import rumination_lineage_support as rl
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _register
from tests.test_a2_real_provenance import _correct
from tests.test_circadian_interiority_bridge import _experience
from tests.test_cycle_retrieve import _event
from tests.test_m3_mcp_adapter import _setup

NOT_RUN = {"state": "not_run"}


@pytest.fixture
def env(tmp_path):
    db, relation, conversation, _, circuit, adapter, claims = _setup(tmp_path)
    rl.create_tables(db)
    bob = _register(db, "bob", instance=_INSTANCE_A)
    foreign = _conversation(db, bob, instance=_INSTANCE_A, user="bob")
    return db, relation, conversation, foreign, adapter


def _trace(db, relation, refs):
    return trace_phase_sources(db, refs, agent_instance=_INSTANCE_A, relation_id=relation)


def _experience_citing(db, relation, key, refs):
    eid = _experience(db, instance=_INSTANCE_A, user="alice", relation=relation, key=key)
    db.conn.execute("UPDATE interiority_experiences SET source_refs_json=? WHERE id=?",
                    (json.dumps(refs), eid))
    db.conn.commit()
    return eid


# ------------------------------------------------------------ rootless ------

def test_rootless_experience_cycle_is_never_proven(env):
    db, relation, conversation, *_ = env
    a = _experience_citing(db, relation, "a", [])
    b = _experience_citing(db, relation, "b", [f"experience#{a}"])
    db.conn.execute("UPDATE interiority_experiences SET source_refs_json=? WHERE id=?",
                    (json.dumps([f"experience#{b}"]), a))
    db.conn.commit()
    for start in (a, b):
        result = _trace(db, relation, [f"experience#{start}"])
        assert not result.proven and result.reason == lineage.REASON_ROOTLESS
    # A real root reached by one branch of the cycle proves it (the cycle is no loophole).
    db.conn.execute("UPDATE interiority_experiences SET source_refs_json=? WHERE id=?",
                    (json.dumps([f"experience#{b}", f"conversation#{conversation}"]), a))
    db.conn.commit()
    assert _trace(db, relation, [f"experience#{a}"]).proven


def test_rootless_tension_cycle_and_self_reference(env):
    db, relation, *_ = env
    first, second = rl.tension(db, relation, []), rl.tension(db, relation, [])
    for tension, other in ((first, second), (second, first)):
        db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                        (json.dumps([other]), tension))
    db.conn.commit()
    insight = rl.insight(db, relation, first, record="auto")
    assert not _trace(db, relation, [f"rumination_insight#{insight}"]).proven
    assert not _trace(db, relation, [f"rumination_tensionless#{first}"]).proven
    db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                    (json.dumps([first]), first))
    db.conn.commit()
    assert not _trace(db, relation, [f"rumination_tension#{first}"]).proven


# ---------------------------------------------- claims without a real root ---

@pytest.mark.parametrize("origin", ["null", "missing", "foreign", "dream_kind_as_conversation"])
def test_fragment_claiming_a_conversation_without_a_valid_one_is_not_proven(env, origin):
    db, relation, conversation, foreign, _ = env
    if origin == "null":
        fragment = rl.fragment(db, relation, conversation=0)
    elif origin == "missing":
        fragment = rl.fragment(db, relation, conversation=987654)
    elif origin == "foreign":
        fragment = rl.fragment(db, relation, conversation=foreign)
    else:
        fragment = rl.fragment(db, relation, "dream", conversation=conversation)
    result = _trace(db, relation, [f"rumination_fragment#{fragment}"])
    assert not result.proven
    assert result.private is (origin in {"foreign", "dream_kind_as_conversation"})
    tension = rl.tension(db, relation, [fragment])
    assert not _trace(db, relation, [f"rumination_insight#{rl.insight(db, relation, tension)}"]).proven


@pytest.mark.parametrize("ref", ["conversation#987654", "mcp_host#987654", "conversation#0",
                                 "conversation#-3", "conversation#1.5", "mcp_host#x"])
def test_leaf_recognised_by_prefix_only_is_not_proven(env, ref):
    db, relation, *_ = env
    assert not _trace(db, relation, [ref]).proven


def test_foreign_conversation_leaf_is_private_and_not_proven(env):
    db, relation, _, foreign, _ = env
    result = _trace(db, relation, [f"conversation#{foreign}"])
    assert not result.proven and result.private and result.reason == lineage.REASON_SCOPE


def test_fragment_of_another_relation_deeper_in_the_chain_blocks_everything(env):
    db, relation, _, foreign, _ = env
    bob = db.conn.execute("SELECT relation_id FROM agent_relations WHERE participant_user_id='bob'"
                          ).fetchone()[0]
    mixed = rl.tension(db, relation, [rl.fragment(db, relation),
                                      rl.fragment(db, bob, user="bob", own_relation=bob)])
    insight = rl.insight(db, relation, mixed)
    result = _trace(db, relation, [f"rumination_insight#{insight}"])
    assert not result.proven and result.private


# ---------------------------------------------- insights with omitted inputs --

def _clean_tension(db, relation, fragments=2):
    return rl.tension(db, relation, [rl.fragment(db, relation) for _ in range(fragments)])


def test_insight_that_omitted_inputs_is_never_proven(env):
    db, relation, conversation, *_ = env
    tension = _clean_tension(db, relation)
    ids = rl.tension_fragments(db, tension)
    ok = rl.insight(db, relation, tension, conversations=[conversation])
    assert _trace(db, relation, [f"rumination_insight#{ok}"]).proven
    cases = {
        "old_insight": None,
        "garbage": "not json",
        "missing_fragment": build_record(tension_id=tension, fragment_ids=ids[:1],
                                         conversation_ids=[conversation], living_questions_used=False),
        "living_questions": build_record(tension_id=tension, fragment_ids=ids,
                                         conversation_ids=[conversation], living_questions_used=True),
        "untracked_fragments": build_record(tension_id=tension, fragment_ids=None,
                                            conversation_ids=[conversation], living_questions_used=False),
        "other_tension": build_record(tension_id=tension + 100, fragment_ids=ids,
                                      conversation_ids=[conversation], living_questions_used=False),
        "bad_conversation": build_record(tension_id=tension, fragment_ids=ids,
                                         conversation_ids=["x"], living_questions_used=False),
        "forged_complete": json.dumps({"version": 1, "tension_id": tension, "refs": [],
                                       "untracked": [], "complete": True}),
        "forged_version": json.dumps({"version": 2, "tension_id": tension,
                                      "refs": [f"rumination_fragment#{ids[0]}"],
                                      "untracked": [], "complete": True}),
    }
    for name, record in cases.items():
        insight = rl.insight(db, relation, tension, record=record)
        result = _trace(db, relation, [f"rumination_insight#{insight}"])
        assert not result.proven, name
        assert result.reason == lineage.REASON_INSIGHT, name


def test_insight_conversation_outside_the_relation_is_not_proven(env):
    db, relation, _, foreign, _ = env
    tension = _clean_tension(db, relation)
    insight = rl.insight(db, relation, tension, conversations=[foreign])
    result = _trace(db, relation, [f"rumination_insight#{insight}"])
    assert not result.proven


def test_incomplete_insight_stays_retained_in_context_and_corrections(env):
    db, relation, _, _, adapter = env
    tension = _clean_tension(db, relation)
    insight = rl.insight(db, relation, tension, record=None)
    assert not _trace(db, relation, [f"rumination_insight#{insight}"]).proven
    event = _event(db, "c1", "rumination_intro", relation, [f"rumination_insight#{insight}"])
    db.conn.commit()
    assert event
    status = adapter.call("cycle.status")["phases"]["rumination_intro"]
    assert status == {"state": "withheld"}
    items = [item for item in adapter.call("context.retrieve")["items"]
             if item.get("item_kind") == "cycle_phase" and item.get("item_id") == event]
    assert items == []


# ----------------------------------------------------------- opacity --------

def _hide_variants(db, relation, foreign, conversation):
    """Five results that must be indistinguishable from absence, by distinct causes."""
    own = [f"conversation#{conversation}"]
    ids = {}
    ids["failed_foreign"] = _event(db, "c1", "identity", relation, [f"conversation#{foreign}"],
                                   status="failed")
    ids["uncertain"] = _event(db, "c1", "rumination_intro", relation, own)
    db.conn.execute("UPDATE consciousness_loop_phase_results SET source_privacy_uncertain=1 "
                    "WHERE id=?", (ids["uncertain"],))
    ids["dream"] = _event(db, "c1", "rumination_extro", relation, ["dream#1"])
    ids["foreign"] = _event(db, "c1", "will", relation, [f"conversation#{foreign}"])
    db.conn.commit()
    return ids


def test_private_results_look_exactly_like_absence_in_status(env):
    db, relation, conversation, foreign, adapter = env
    ids = _hide_variants(db, relation, foreign, conversation)
    phases = adapter.call("cycle.status")["phases"]
    assert phases == {"identity": NOT_RUN, "rumination_intro": NOT_RUN,
                      "rumination_extro": NOT_RUN, "will": NOT_RUN}
    # The same holds when the hidden phase is failed or its result was corrected.
    _correct(db, relation, "cycle_phase", ids["foreign"])
    _correct(db, relation, "cycle_phase", ids["failed_foreign"])
    assert adapter.call("cycle.status")["phases"] == phases


def test_failed_and_corrected_visible_phases_keep_their_own_state(env):
    db, relation, conversation, _, adapter = env
    own = [f"conversation#{conversation}"]
    failed = _event(db, "c1", "identity", relation, own, status="failed")
    corrected = _event(db, "c1", "will", relation, own)
    db.conn.commit()
    _correct(db, relation, "cycle_phase", corrected)
    phases = adapter.call("cycle.status")["phases"]
    assert phases["identity"] == {"state": "failed"} and failed
    assert phases["will"] == {"state": "withheld", "reason_code": "correction_withheld"}


def test_private_results_are_ignored_by_retrieve_in_every_projection(env):
    db, relation, conversation, foreign, adapter = env
    _hide_variants(db, relation, foreign, conversation)
    own = [f"conversation#{conversation}"]
    _event(db, "c0", "identity", relation, own, summary="visible")
    db.conn.commit()
    result = adapter.call("cycle.retrieve")
    assert [cycle["cycle_id"] for cycle in result["cycles"]] == ["c0"]
    assert set(result["cycles"][0]["phases"]) == {"identity"}
    chain = result["transformation_chain"]
    assert chain.get("retained_phases", {}) == {} and result["truncated"] is False
    # A cycle whose only results are private does not exist at all.
    only_hidden = adapter.call("cycle.retrieve", {"cycle_id": "c1"})
    assert only_hidden["cycles"] == []


def test_hidden_newer_result_supersedes_an_older_visible_one(env):
    db, relation, conversation, foreign, adapter = env
    own = [f"conversation#{conversation}"]
    _event(db, "c1", "identity", relation, own, summary="older visible")
    _event(db, "c1", "identity", relation, [f"conversation#{foreign}"], status="failed")
    db.conn.commit()
    assert adapter.call("cycle.status")["phases"]["identity"] == NOT_RUN
    assert adapter.call("cycle.retrieve")["cycles"] == []


def test_hidden_rows_take_no_ordering_slot_budget_or_truncation(env, monkeypatch):
    db, relation, conversation, foreign, adapter = env
    own = [f"conversation#{conversation}"]
    for number in range(40):
        _event(db, f"h{number:02d}", "will", relation, [f"conversation#{foreign}"], status="failed")
    _event(db, "visible-old", "identity", relation, own)
    for number in range(40, 80):
        _event(db, f"h{number:02d}", "will", relation, [f"conversation#{foreign}"])
    db.conn.commit()
    monkeypatch.setattr(cycle_retrieve, "MAX_SCAN_ROWS", 3)
    result = adapter.call("cycle.retrieve")
    assert [cycle["cycle_id"] for cycle in result["cycles"]] == ["visible-old"]
    assert result["truncated"] is False
    assert result["transformation_chain"].get("retained_phases", {}) == {}


# ------------------------- completeness is not opacity (round 3) ------------

def _dream_insights(db, relation, foreign):
    """Legacy and incomplete insights whose source tension holds a dream fragment."""
    dreamed = rl.tension(db, relation, [rl.fragment(db, relation), rl.fragment(db, relation, "dream")])
    ids = rl.tension_fragments(db, dreamed)
    return {
        "legacy": rl.insight(db, relation, dreamed, record=None),
        "garbage": rl.insight(db, relation, dreamed, record="not json"),
        "living_questions": rl.insight(db, relation, dreamed, living_questions=True),
        "partial": rl.insight(db, relation, dreamed, record=build_record(
            tension_id=dreamed, fragment_ids=ids[:1], conversation_ids=[], living_questions_used=False)),
        "foreign_recorded": rl.insight(db, relation, dreamed, record=json.dumps({
            "version": 1, "tension_id": dreamed, "complete": False, "untracked": ["x"],
            "refs": [f"conversation#{foreign}"]})),
    }


def test_incomplete_or_legacy_insight_still_exposes_a_dream_ancestor(env):
    db, relation, _, foreign, _ = env
    for name, insight in _dream_insights(db, relation, foreign).items():
        result = _trace(db, relation, [f"rumination_insight#{insight}"])
        assert not result.proven and result.private and result.dream, name
        assert result.reason == lineage.REASON_DREAM, name


def test_incomplete_insight_behind_a_foreign_scope_is_private_not_merely_withheld(env):
    db, relation, _, foreign, _ = env
    legacy = rl.insight(db, relation, _clean_tension(db, relation), record=json.dumps({
        "version": 1, "tension_id": 1, "complete": False, "untracked": ["x"],
        "refs": [f"conversation#{foreign}"]}))
    result = _trace(db, relation, [f"rumination_insight#{legacy}"])
    assert not result.proven and result.private and result.reason == lineage.REASON_SCOPE
    clean_legacy = rl.insight(db, relation, _clean_tension(db, relation), record=None)
    result = _trace(db, relation, [f"rumination_insight#{clean_legacy}"])
    assert not result.proven and not result.private and result.reason == lineage.REASON_INSIGHT


@pytest.mark.parametrize("status, corrected", [("success", False), ("failed", False),
                                               ("success", True), ("failed", True)])
def test_dream_behind_incomplete_insight_is_absent_under_failure_and_correction(
        env, status, corrected):
    db, relation, _, foreign, adapter = env
    insights = _dream_insights(db, relation, foreign)
    events = {}
    for number, (name, insight) in enumerate(insights.items()):
        phase = ("identity", "rumination_intro", "rumination_extro", "will", "will")[number]
        cycle = "c1" if number < 4 else "c2"
        events[name] = _event(db, cycle, phase, relation, [f"rumination_insight#{insight}"],
                              status=status)
    db.conn.commit()
    if corrected:
        for event in events.values():
            _correct(db, relation, "cycle_phase", event)
    assert adapter.call("cycle.status")["phases"] == {
        "identity": NOT_RUN, "rumination_intro": NOT_RUN, "rumination_extro": NOT_RUN, "will": NOT_RUN}
    result = adapter.call("cycle.retrieve")
    assert result["cycles"] == [] and result["truncated"] is False
    assert result["transformation_chain"].get("retained_phases", {}) == {}


# ----------------- hidden rows never spend the visible budget (round 3) ------

def test_cycle_retrieve_is_identical_with_and_without_hidden_rows_past_the_real_ceiling(env):
    db, relation, conversation, foreign, adapter = env
    own, hidden = [f"conversation#{conversation}"], ["dream#1"]
    rows = []

    def add(cycle, phase, refs, status="success"):
        rows.append((cycle, _INSTANCE_A, phase, status, f"summary {cycle} {phase}",
                     json.dumps(refs), None, relation, "alice", 1))

    for number in range(cycle_retrieve.MAX_SCAN_ROWS * 11):  # far past the real ceiling
        add(f"hidden-old-{number}", "will", hidden, "failed" if number % 2 else "success")
    visible_cycles = cycle_retrieve.MAX_SCAN_ROWS // 4 + 20
    for number in range(visible_cycles):
        for phase in ("identity", "rumination_intro", "rumination_extro", "will"):
            add(f"v{number:03d}", phase, own)
    for number in range(cycle_retrieve.MAX_SCAN_ROWS * 11):
        add(f"hidden-new-{number}", "identity", [f"conversation#{foreign}"])
    db.conn.executemany(
        "INSERT INTO consciousness_loop_phase_results (cycle_id,agent_instance,phase,status,"
        "output_summary,source_refs,source_empty_reason,source_owner_relation,"
        "source_owner_participant,source_refs_complete) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    # A newer hidden result of one visible phase must still suppress its older result.
    _event(db, "v100", "will", relation, hidden, status="failed")
    db.conn.commit()
    total_hidden = db.conn.execute(
        "SELECT COUNT(*) FROM consciousness_loop_phase_results WHERE cycle_id LIKE 'hidden-%'"
    ).fetchone()[0]
    assert total_hidden > cycle_retrieve.MAX_SCAN_ROWS * 10

    def snapshot():
        return {limit: adapter.call("cycle.retrieve", {"limit": limit}) for limit in (1, 3, 10)} | {
            "older": adapter.call("cycle.retrieve", {"cycle_id": "v050", "limit": 10})}

    with_hidden = snapshot()
    db.conn.execute("DELETE FROM consciousness_loop_phase_results WHERE cycle_id LIKE 'hidden-%'")
    db.conn.commit()
    without_hidden = snapshot()
    assert with_hidden == without_hidden
    assert with_hidden[10]["cycles"][0]["cycle_id"] == f"v{visible_cycles - 1:03d}"
    # Past the real ceiling the answer is truncated, with or without hidden rows.
    assert with_hidden[10]["truncated"] is True
    suppressed = adapter.call("cycle.retrieve", {"cycle_id": "v100", "limit": 1})["cycles"][0]
    assert suppressed["cycle_id"] == "v100" and "will" not in suppressed["phases"]
    assert set(suppressed["phases"]) == {"identity", "rumination_intro", "rumination_extro"}
