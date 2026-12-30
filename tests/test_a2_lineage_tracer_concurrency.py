"""A2: transitive anti-echo, assimilation concurrency, retention reasons and opacity.

Offline, synthetic, $0. Phase results are written through the real phase writer.
"""
import json

import pytest

from core.db import phase_source_lineage as lineage
from core.db.phase_source_lineage import (
    phase_sources_include_dream, phase_sources_may_include_private_dream, trace_phase_sources)
from engines import interiority_assimilation as asm
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.phase_provenance import insight_retention, max_insight_id
from engines.will_lineage import with_experience_refs
from tests.m2_transport_identity_support import (
    _INSTANCE_A, _conversation, _db, _issued, _register)
from tests.test_circadian_interiority_bridge import _experience
from tests.test_cycle_status_real_writer import _manager, _save
from tests.test_m3_mcp_adapter import _setup
from tests.test_will_state_lineage import _TABLES, _fragment, _insight, _tension

CORE_PHASES = ("identity", "rumination_intro", "rumination_extro", "will")


@pytest.fixture
def env(tmp_path):
    db, relation, conversation, _, circuit, adapter, claims = _setup(tmp_path)
    for ddl in _TABLES:
        db.conn.execute(ddl)
    db.conn.execute("ALTER TABLE rumination_tensions ADD COLUMN connected_tension_ids TEXT")
    db.conn.execute("ALTER TABLE rumination_insights ADD COLUMN connected_tension_ids TEXT")
    return db, relation, conversation, circuit, adapter, claims


def _trace(db, refs, relation=None, **kwargs):
    scope = {"agent_instance": _INSTANCE_A, "relation_id": relation} if relation else {}
    return trace_phase_sources(db, refs, **scope, **kwargs)


# ---------------------------------------------------------------- tracer ----

def test_direct_conversation_and_multi_hop_chain_are_proven(env):
    db, relation, conversation, *_ = env
    assert _trace(db, [f"conversation#{conversation}"]).proven
    fragment = _fragment(db, relation, "conversation")
    tension = _tension(db, relation, [fragment])
    insight = _insight(db, relation, tension)
    assert _trace(db, [f"rumination_insight#{insight}"]).proven
    # Insight -> connected tension -> second tension -> conversation fragment.
    second = _tension(db, relation, [_fragment(db, relation, "conversation")])
    db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                    (json.dumps([second]), tension))
    assert _trace(db, [f"rumination_insight#{insight}"]).proven


def test_dream_ancestor_anywhere_in_the_chain_blocks_and_flags(env):
    db, relation, *_ = env
    clean = _tension(db, relation, [_fragment(db, relation, "conversation")])
    dreamed = _tension(db, relation, [_fragment(db, relation, "dream")])
    db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                    (json.dumps([dreamed]), clean))
    insight = _insight(db, relation, clean)
    result = _trace(db, [f"rumination_insight#{insight}"])
    assert not result.proven and result.dream and result.reason == lineage.REASON_DREAM
    assert phase_sources_include_dream(db, [f"rumination_insight#{insight}"]) is True
    assert not _trace(db, ["dream#1"]).proven


def test_cycles_terminate_and_depth_is_bounded(env):
    db, relation, *_ = env
    first = _tension(db, relation, [_fragment(db, relation, "conversation")])
    second = _tension(db, relation, [_fragment(db, relation, "conversation")])
    db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                    (json.dumps([second]), first))
    db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                    (json.dumps([first]), second))
    insight = _insight(db, relation, first)
    assert _trace(db, [f"rumination_insight#{insight}"]).proven  # loop is not an ancestor
    chain = [_tension(db, relation, [_fragment(db, relation, "conversation")]) for _ in range(6)]
    for upper, lower in zip(chain, chain[1:]):
        db.conn.execute("UPDATE rumination_tensions SET connected_tension_ids=? WHERE id=?",
                        (json.dumps([lower]), upper))
    deep = _insight(db, relation, chain[0])
    assert _trace(db, [f"rumination_insight#{deep}"]).proven
    shallow = _trace(db, [f"rumination_insight#{deep}"], max_depth=3)
    assert not shallow.proven and shallow.reason == lineage.REASON_DEPTH
    small = _trace(db, [f"rumination_insight#{deep}"], max_nodes=3)
    assert not small.proven and small.reason == lineage.REASON_DEPTH


@pytest.mark.parametrize("ref, reason", [
    ("rumination_fragment#9999", lineage.REASON_UNKNOWN),
    ("rumination_insight#9999", lineage.REASON_UNKNOWN),
    ("meta#1", lineage.REASON_UNPROVEN),
    ("will_state#1", lineage.REASON_UNPROVEN),
    ("loop#1", lineage.REASON_UNPROVEN),
    ("conversation#bad", lineage.REASON_INVALID),
])
def test_unknown_or_unclassified_origin_is_never_proven(env, ref, reason):
    db, *_ = env
    result = _trace(db, [ref])
    assert not result.proven and result.reason == reason


def test_non_conversation_fragment_and_missing_support_are_not_proven(env):
    db, relation, *_ = env
    material = _fragment(db, relation, "loop_material")
    assert not _trace(db, [f"rumination_fragment#{material}"]).proven
    assert not trace_phase_sources(db, []).proven
    insight = _insight(db, relation, None)
    assert not _trace(db, [f"rumination_insight#{insight}"]).proven


def test_experience_lineage_is_scoped_and_reaches_its_roots(env):
    db, relation, conversation, circuit, *_ = env

    def experience(key, refs, relation_id=relation, user="alice"):
        eid = _experience(db, instance=_INSTANCE_A, user=user, relation=relation_id, key=key)
        db.conn.execute("UPDATE interiority_experiences SET source_refs_json=? WHERE id=?",
                        (json.dumps(refs), eid))
        return eid

    good = experience("good", [f"conversation#{conversation}"])
    assert _trace(db, [f"experience#{good}"], relation).proven
    # Unscoped traces never decide ownership of an experience.
    assert phase_sources_may_include_private_dream(db, [f"experience#{good}"]) is True
    assert phase_sources_may_include_private_dream(
        db, [f"experience#{good}"], agent_instance=_INSTANCE_A, relation_id=relation) is False
    assert not _trace(db, [f"experience#{good}"], "another-relation").proven
    assert not _trace(db, [f"experience#{experience('none', [])}"], relation).proven
    dreamed = experience("dream", ["dream#7"])
    result = _trace(db, [f"experience#{dreamed}"], relation)
    assert not result.proven and result.dream
    bob = _register(db, "bob", instance=_INSTANCE_A)
    foreign = _conversation(db, bob, instance=_INSTANCE_A, user="bob")
    assert not _trace(db, [f"experience#{experience('foreign', [f'conversation#{foreign}'])}"],
                      relation).proven
    chained = experience("chained", [f"conversation#{conversation}"])
    insight = _insight(db, relation, _tension(db, relation, [_fragment(db, relation, "conversation")]))
    db.conn.execute("UPDATE interiority_experiences SET source_refs_json=? WHERE id=?",
                    (json.dumps([f"rumination_insight#{insight}"]), chained))
    assert _trace(db, [f"experience#{chained}"], relation).proven


def test_with_experience_refs_clears_only_the_experience_input():
    base = {"version": 1, "source_refs": [], "source_refs_complete": 0,
            "untracked_inputs": ["interiority_experiences", "pressure"]}
    partial = with_experience_refs(base, ["experience#4"])
    assert partial["source_refs"] == ["experience#4"]
    assert partial["untracked_inputs"] == ["pressure"] and partial["source_refs_complete"] == 0
    alone = with_experience_refs(
        {"version": 1, "source_refs": [], "source_refs_complete": 0,
         "untracked_inputs": ["interiority_experiences"]}, ["experience#4"])
    assert alone["untracked_inputs"] == [] and alone["source_refs_complete"] == 1


def test_insight_retention_records_traceability_without_a_new_channel(env):
    db, relation, *_ = env
    watermark = max_insight_id(db)
    _insight(db, relation, _tension(db, relation, [_fragment(db, relation, "conversation")]))
    _insight(db, relation, _tension(db, relation, [_fragment(db, relation, "dream")]))
    _insight(db, relation, None)
    summary = insight_retention(db, after_id=watermark, agent_instance=_INSTANCE_A,
                                relation_id=relation)
    assert summary == {"created": 3, "traceable": 1,
                       "retained": {"dream_ancestor": 1, "unproven_origin": 1}}


# ----------------------------------------------------------- concurrency ----

def _rig(tmp_path):
    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    eid = _experience(db, instance="jung_v1", user="admin", relation=relation, key="k",
                      content="SYNTHETIC_CONCURRENT")
    return db, relation, eid


def _tracker(db, cycle):
    return asm.prepare_consumer(
        db, agent_instance="jung_v1", user_id="admin", consumer=asm.CONSUMER_WILL,
        cycle_id=cycle, current_state={asm.IDS_KEY: [1]})


def _drive(tracker):
    prompt = "\n".join(f"{i['ref']} {i['content']}" for i in tracker.items)
    tracker.wrap(lambda _p: "answer")(prompt)
    tracker.mark_processed()


def test_second_run_of_the_same_consumer_cannot_write_an_unlinked_artifact(tmp_path):
    db, _, eid = _rig(tmp_path)
    first, second = _tracker(db, "c1"), _tracker(db, "c2")
    assert first is not None and second is not None
    _drive(first)
    first.link_derived("will_state#1")
    _drive(second)  # the experience is already linked to another artifact
    with pytest.raises(asm.AssimilationLinkError):
        second.link_derived("will_state#2")
    entry = asm.summarize_states(db, agent_instance="jung_v1", experience_ids=[eid])[eid]
    assert entry["consumers"]["will"] == "derived_linked"
    assert entry["derived_refs"]["will"] == "will_state#1"
    assert _tracker(db, "c3") is None  # linked experiences are not fed again


def test_overtaken_run_never_links_after_a_newer_run_restarted_the_item(tmp_path):
    db, _, eid = _rig(tmp_path)
    older = _tracker(db, "c1")
    _drive(older)
    newer = _tracker(db, "c2")  # restarts the item while the older run is mid-flight
    assert newer is not None
    with pytest.raises(asm.AssimilationLinkError):
        older.link_derived("will_state#1")
    _drive(newer)
    newer.link_derived("will_state#2")
    states = asm.summarize_states(db, agent_instance="jung_v1", experience_ids=[eid])[eid]
    assert states["derived_refs"]["will"] == "will_state#2"


def test_run_prepared_before_a_link_is_refused_at_inclusion(tmp_path):
    db, _, eid = _rig(tmp_path)
    late = _tracker(db, "c1")
    winner = _tracker(db, "c2")
    _drive(winner)
    winner.link_derived("will_state#1")
    _drive(late)  # its inclusion step is refused: the item is already linked
    with pytest.raises(asm.AssimilationLinkError):
        late.link_derived("will_state#2")
    entry = asm.summarize_states(db, agent_instance="jung_v1", experience_ids=[eid])[eid]
    assert entry["derived_refs"]["will"] == "will_state#1"


# ------------------------------------------------------ retention reasons ----

def _held(manager, db, phase, kind, conversation):
    """One owned event per retention reason, all through the real writer."""
    ref = [f"conversation#{conversation}"]
    if kind == "unknown_provenance":
        return _save(manager, phase, refs=None)
    if kind == "incomplete_provenance":
        return _save(manager, phase, refs=ref)
    if kind == "anchor_unsupported":
        return _save(manager, phase, refs=["conversation#999999"], complete=1)
    if kind == "correction_withheld":
        phase_id = _save(manager, phase, refs=ref, complete=1)
        correction = db.conn.execute(
            "INSERT INTO derived_corrections (agent_instance,origin_relation_id,user_id,"
            "idempotency_key,action,target_kind,target_id,reason,status,created_at,updated_at) "
            "VALUES (?,?,?,?,'correction','cycle_phase',?,'t','pending_reconciliation','now','now')",
            (_INSTANCE_A, manager.relation, "alice", f"k-{phase}", phase_id)).lastrowid
        db.conn.execute(
            "INSERT INTO derived_correction_impacts (correction_id,agent_instance,"
            "origin_relation_id,record_kind,record_id,role,state,created_at,updated_at) "
            "VALUES (?,?,?,'cycle_phase',?,'source','pending','now','now')",
            (correction, _INSTANCE_A, manager.relation, phase_id))
        return phase_id
    if kind == "empty":
        phase_id = _save(manager, phase, refs=[], complete=1)
        db.conn.execute("UPDATE consciousness_loop_phase_results SET source_empty_reason=? WHERE id=?",
                        (json.dumps({"code": "no_eligible_material"}), phase_id))
        return phase_id
    return _save(manager, phase, status="failed")


EXPECTED = {
    "unknown_provenance": {"state": "withheld", "reason_code": "unknown_provenance"},
    "incomplete_provenance": {"state": "withheld", "reason_code": "incomplete_provenance"},
    "anchor_unsupported": {"state": "withheld", "reason_code": "anchor_unsupported"},
    "correction_withheld": {"state": "withheld", "reason_code": "correction_withheld"},
    "empty": {"state": "empty", "reason": {"code": "no_eligible_material"}},
    "failed": {"state": "failed"},
}


@pytest.mark.parametrize("phase", CORE_PHASES)
@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_holder_sees_the_structured_reason_and_other_relations_see_nothing(env, phase, kind):
    db, relation, conversation, circuit, adapter, _ = env
    bob = _register(db, "bob", instance=_INSTANCE_A)
    bob_adapter = InteriorityMCPAdapter(db, circuit, _issued(db, "bob", bob)["secret"])
    manager = _manager(db)
    manager.relation = relation
    _held(manager, db, phase, kind, conversation)
    db.conn.commit()
    assert adapter.call("cycle.status")["phases"][phase] == EXPECTED[kind]
    assert bob_adapter.call("cycle.status")["phases"][phase] == {"state": "not_run"}
    assert bob_adapter.call("cycle.retrieve")["cycles"] == []
    mine = adapter.call("cycle.retrieve")
    retained = mine["transformation_chain"].get("retained_phases", {})
    if kind in ("unknown_provenance", "incomplete_provenance", "anchor_unsupported",
                "correction_withheld"):
        assert retained == {phase: kind}
    else:
        assert retained == {}
    dumped = json.dumps(bob_adapter.call("cycle.retrieve"))
    assert kind not in dumped and "retained_phases" not in dumped and "reason_code" not in dumped


def test_dream_and_dream_derived_results_stay_fully_opaque(env):
    db, relation, conversation, circuit, adapter, _ = env
    manager = _manager(db)
    for phase in CORE_PHASES:
        _save(manager, phase, refs=["dream#1"], complete=1)
        assert adapter.call("cycle.status")["phases"][phase] == {"state": "not_run"}
    _save(manager, "will", refs=["meta#1"], complete=1)
    held = adapter.call("cycle.status")["phases"]["will"]
    assert set(held) <= {"state", "reason_code"}
    assert adapter.call("cycle.retrieve")["cycles"][0]["phases"].get("will", {}).get("state") != "available"
    assert "dream" not in json.dumps(adapter.call("cycle.retrieve"))
    # A privacy-uncertain event gives no reason at all.
    phase_id = _save(manager, "identity", refs=[f"conversation#{conversation}"], complete=1)
    db.conn.execute("UPDATE consciousness_loop_phase_results SET source_privacy_uncertain=1 WHERE id=?",
                    (phase_id,))
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "withheld"}


def test_the_same_21_tools_remain(env):
    *_, adapter, _ = env
    assert len(adapter.tools) == 21
    assert {"cycle.status", "cycle.retrieve", "will.state"} <= set(adapter.tools)
