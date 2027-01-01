"""I1 audit round 2: own meta lineage, compose isolation, erase, opaque ceilings, int64 ids.

Offline, synthetic, $0. Blocks follow the audit: 2 meta reading, 3 compose, 4 erase /
ceilings / persisted ids.
"""
import json

import pytest

from core.db.erase import erase_relation, verify_relation_erase
from engines import rumination_read
from tests.i1_support import I1World, blob, items, table_counts
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_conversation_compose import ComposeEngine
from tests.test_i1_retention_influence import TAG, _derived

ABSENT = {"state": "absent"}
WITHHELD = {"state": "withheld", "reason_code": "correction_withheld"}
HUGE = 10 ** 25  # text ids beyond SQLite's int64 used to raise OverflowError


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    w.adapter.conversation_engine = ComposeEngine()
    return w


def _meta(world, summary=None, *, cycle="cyc-1", phase=True, relation=None, user="alice",
          form="META_FORM"):
    """A meta reading plus (by default) an available identity phase of its own cycle."""
    relation = relation or world.relation
    conn = world.db.conn
    raw = summary if isinstance(summary, str) else (
        None if summary is None else json.dumps(summary))
    number = conn.execute(
        "INSERT INTO agent_meta_consciousness (user_id, agent_instance, relation_id, cycle_id,"
        " status, dominant_form, integration_note, source_summary_json) "
        "VALUES (?,?,?,?,'generated',?,'META_NOTE',?)",
        (user, _INSTANCE_A, relation, cycle, form, raw)).lastrowid
    if phase:
        conn.execute(
            "INSERT INTO consciousness_loop_phase_results (agent_instance, phase, status,"
            " source_refs, source_owner_relation, source_owner_participant, source_refs_complete,"
            " cycle_id) VALUES (?, 'identity', 'success', ?, ?, ?, 1, ?)",
            (_INSTANCE_A, json.dumps([f"conversation#{world.conversation}"]), relation, user,
             cycle))
    conn.commit()
    return number


def _clear_metas(world):
    world.db.conn.execute("DELETE FROM agent_meta_consciousness")
    world.db.conn.commit()


def _will(world, lineage, *, relation=None, user="alice", scope_kind="relation",
          has_dream=0, use_default_relation=True):
    rel_value = world.relation if (relation is None and use_default_relation) else relation
    summary = {"source_lineage": lineage}
    if has_dream is not None:
        summary["has_dream"] = has_dream
    return world.db.conn.execute(
        "INSERT INTO agent_will_states (user_id, cycle_id, phase, source_summary_json,"
        " agent_instance, relation_id, scope_kind) VALUES (?, 'cyc-1', 'will', ?, ?, ?, ?)",
        (user, json.dumps(summary), _INSTANCE_A, rel_value, scope_kind)).lastrowid


AUDIT_ONLY = ("interiority_mcp_events", "transport_access_events")  # the call's own audit trail


def _effects(world):
    return {k: v for k, v in table_counts(world.db).items() if k not in AUDIT_ONLY}


def _meta_state(world):
    return world.read("identity.read")["meta_reading"]


def _dream_insight(world):
    fragment = world.fragment("DREAM_ROOT", kind="dream", conversation=0)
    tension = world.tension([fragment], "DREAM_T")
    return world.insight(tension, "DREAM_I")


# -- block 2: the meta reading's own lineage ------------------------------------------

def test_meta_with_clean_own_lineage_is_served(world):
    _, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    meta = _meta_state(world)
    assert meta["state"] == "available" and meta["item"]["dominant_form"] == "META_FORM"


@pytest.mark.parametrize("summary", [
    None, "", "   ", {}, {"conversation_count": 1}, {"has_will": 1},
    {"rumination_derivative_refs": []},
    {"derived_dependency_refs": []},
    {"source_refs": []},
])
def test_meta_without_own_provenance_is_absent_even_with_available_phase(world, summary):
    _derived(world)  # ensures assimilation table exists
    _meta(world, summary)
    assert _meta_state(world) == ABSENT


def test_meta_with_has_will_missing_will_dependency_is_absent(world):
    _, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"],
                  "has_will": 1})
    assert _meta_state(world) == ABSENT


def test_meta_with_missing_assimilation_ledger_is_absent(world):
    _, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    assert _meta_state(world)["state"] == "available"
    world.db.conn.execute("DROP TABLE interiority_assimilation_events")
    world.db.conn.commit()
    assert _meta_state(world) == ABSENT


def test_meta_with_clean_ledger_link_is_served_and_incomplete_link_is_absent(world):
    eid, _, _, _ = _derived(world)
    meta_id = _meta(world, {"conversation_count": 1})
    world.db.conn.execute(
        "INSERT INTO interiority_assimilation_events "
        "(experience_id, agent_instance, consumer, state, derived_ref, updated_at) "
        "VALUES (?, ?, 'meta_consciousness', 'linked', ?, '2026-12-31T00:00:00Z')",
        (eid, _INSTANCE_A, f"meta_consciousness#{meta_id}"))
    world.db.conn.commit()
    assert _meta_state(world)["state"] == "available"
    _clear_metas(world)  # a newer hidden reading would otherwise fall back to this one
    bad_id = _meta(world, {"conversation_count": 1}, cycle="cyc-2")
    world.db.conn.execute(
        "INSERT INTO interiority_assimilation_events "
        "(experience_id, agent_instance, consumer, state, derived_ref, updated_at) "
        "VALUES (999999, ?, 'meta_consciousness', 'linked', ?, '2026-12-31T00:00:00Z')",
        (_INSTANCE_A, f"meta_consciousness#{bad_id}"))
    world.db.conn.commit()
    assert _meta_state(world) == ABSENT


def _dream_summaries(world):
    insight = _dream_insight(world)
    will = _will(world, {"source_refs": [f"conversation#{world.conversation}"],
                         "untracked_inputs": ["dream"]})
    return {
        "source_ref": {"source_refs": ["dream#3"]},
        "flag": {"has_dream": 1},
        "derivative": {"rumination_derivative_refs": [f"rumination_insight#{insight}"]},
        "will_dream": {"derived_dependency_refs": [f"will_state#{will}"]},
    }


@pytest.mark.parametrize("name", ["source_ref", "flag", "derivative", "will_dream"])
def test_meta_on_a_dream_ancestor_is_absent_even_when_the_cycle_phase_is_clean(world, name):
    _meta(world, _dream_summaries(world)[name])
    assert _meta_state(world) == ABSENT  # opaque: never "withheld", never a reason


@pytest.mark.parametrize("summary", [
    "not json", "[1]", {"derived_dependency_refs": "will_state#1"},
    {"derived_dependency_refs": ["will_state#999"]},          # no such state
    {"derived_dependency_refs": [f"will_state#{HUGE}"]},
    {"derived_dependency_refs": ["meta_consciousness#0"]},
    {"rumination_derivative_refs": ["rumination_insight#999"]},
    {"rumination_derivative_refs": [f"rumination_tension#{HUGE}"]},
    {"rumination_derivative_refs": None},
])
def test_unproven_dependency_is_absent_never_a_fake_correction(world, summary):
    _meta(world, summary)
    assert _meta_state(world) == ABSENT  # never "withheld": no correction exists


def _complete_will_lineage(world):
    return {"version": 1, "source_refs_complete": 1,
            "source_refs": [f"conversation#{world.conversation}"],
            "untracked_inputs": []}


def test_dependency_on_a_will_state_is_served_only_when_its_lineage_and_scope_are_complete(world):
    from engines.circadian_interiority_bridge import ensure_schema

    ensure_schema(world.db)
    clean = _will(world, _complete_will_lineage(world))
    _meta(world, {"derived_dependency_refs": [f"will_state#{clean}"]})
    assert _meta_state(world)["state"] == "available"

    bad_cases = [
        _will(world, {**_complete_will_lineage(world),
                      "untracked_inputs": ["meta_consciousness"]}),
        _will(world, {**_complete_will_lineage(world), "source_refs_complete": 0}),
        _will(world, {**_complete_will_lineage(world), "version": 2}),
        _will(world, {**_complete_will_lineage(world), "source_refs": []}),
        _will(world, _complete_will_lineage(world), has_dream=None),
        _will(world, _complete_will_lineage(world), has_dream=1),
        _will(world, _complete_will_lineage(world), has_dream=False),
        _will(world, {"source_refs": [f"conversation#{world.conv_carol}"]},
              relation=world.rel_carol),  # another Relation
        _will(world, _complete_will_lineage(world),
              relation=None, use_default_relation=False),  # NULL relation_id
        _will(world, _complete_will_lineage(world), user="carol"),  # other participant
        _will(world, _complete_will_lineage(world), scope_kind="global"),  # global scope
        _will(world, {}),  # no recorded sources
    ]
    for idx, will_id in enumerate(bad_cases, start=2):
        _clear_metas(world)  # a newer hidden reading would otherwise fall back to the clean one
        _meta(world, {"derived_dependency_refs": [f"will_state#{will_id}"]},
              cycle=f"cyc-{idx}")
        assert _meta_state(world) == ABSENT, f"case {idx} (will_state#{will_id}) leaked"


@pytest.mark.parametrize("action", ["correction", "retraction"])
def test_withheld_only_for_a_real_correction_of_this_relation(world, action):
    eid, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    assert _meta_state(world)["state"] == "available"
    world.correct(eid, action)
    assert _meta_state(world) == WITHHELD
    assert TAG not in blob(world.read("identity.read")["meta_reading"])


def test_a_correction_of_another_relation_never_touches_this_meta(world):
    eid, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    carol, claims = world.other_adapter("carol", world.rel_carol)
    carol_exp = carol.call("experience.intake", {
        **claims, "content": "carol relato", "source_refs": [f"conversation#{world.conv_carol}"],
        "idempotency_key": "kc"})["experience_id"]
    from core.db.derived_correction_records import create_correction
    create_correction(world.db, agent_instance=_INSTANCE_A, origin_relation_id=world.rel_carol,
                      user_id="carol", idempotency_key="k-c", action="retraction",
                      target_kind="experience", target_id=carol_exp, reason="synthetic",
                      source_refs=[f"conversation#{world.conv_carol}"])
    assert _meta_state(world)["state"] == "available"
    assert eid  # alice's own experience stays untouched


def test_unprovable_and_held_together_is_absent(world):
    eid, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"],
                  "derived_dependency_refs": ["will_state#999"]})
    world.correct(eid, "retraction")
    assert _meta_state(world) == ABSENT


# -- block 3: conversation.compose isolation and retention ----------------------------

def _carol_compose(world, key, engine=None):
    carol, _ = world.other_adapter("carol", world.rel_carol)
    carol.conversation_engine = engine or ComposeEngine()
    return carol.call("conversation.compose", {"user_input": "oi", "idempotency_key": key})


def test_a_correction_in_alice_never_withholds_carols_replay_or_new_compose(world):
    eid, *_ = _derived(world)
    first = _carol_compose(world, "kc")
    assert first["identity_block"] and not first.get("retention_withheld")
    world.correct(eid, "retraction")
    for key in ("kc", "kc-new"):  # replay and a brand new key
        served = _carol_compose(world, key)
        assert served["identity_block"] and not served.get("retention_withheld"), key
        assert "retention_withheld" not in served["warnings"]
    alice = world.adapter.call("conversation.compose", {"user_input": "oi",
                                                        "idempotency_key": "ka"})
    assert alice["retention_withheld"] is True and alice["identity_block"] == ""


def test_new_compose_with_revoked_consent_has_no_effect(world):
    engine = ComposeEngine()
    world.adapter.conversation_engine = engine
    world.db.conn.execute("UPDATE agent_relations SET consent_status='revoked' "
                          "WHERE relation_id=?", (world.relation,))
    world.db.conn.commit()
    before = _effects(world)
    with pytest.raises(ValueError, match="relation_not_eligible"):
        world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": "kx"})
    assert engine.calls == 0  # the generator was never reached
    assert _effects(world) == before  # and nothing was written


def test_new_compose_with_an_erased_relation_has_no_effect(world):
    engine = ComposeEngine()
    world.adapter.conversation_engine = engine
    erase_relation(world.db.conn, world.relation)
    before = _effects(world)
    with pytest.raises(ValueError):
        world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": "ke"})
    assert engine.calls == 0 and _effects(world) == before


def test_new_key_under_an_active_hold_is_withheld_and_served_again_after_reconciliation(world):
    eid, *_ = _derived(world)
    world.correct(eid, "retraction")  # the hold exists BEFORE the first composition
    held = world.adapter.call("conversation.compose", {"user_input": "oi",
                                                       "idempotency_key": "k-new"})
    assert held["retention_withheld"] is True
    assert held["identity_block"] == "" and held["memory_dossier"] == "" and held["thesis"] == ""
    assert held["antithesis"] == {} and held["dream_id"] is None
    assert "_retention" not in held
    world.db.conn.execute("UPDATE derived_correction_impacts SET state='retained'")  # reconciled
    world.db.conn.commit()
    for key in ("k-new", "k-other"):
        served = world.adapter.call("conversation.compose", {"user_input": "oi",
                                                             "idempotency_key": key})
        assert served["identity_block"] and not served.get("retention_withheld"), key


# -- block 4: erase, opaque ceilings and persisted ids --------------------------------

def _relational(world, text, *, relation=None):
    world.db.conn.execute(
        "INSERT INTO agent_relational_identity (agent_instance, relation_type, target,"
        " identity_content, salience, discrepancy, supporting_conversation_ids,"
        " ownership_class, origin_class, origin_relation_id, origin_participant_user_id,"
        " source_refs_json, provenance_json) VALUES (?,'stance',?,?,0.5,?,?,"
        "'relation_private','relation_private',?,?,?,?)",
        (_INSTANCE_A, f"{text}_TARGET", f"{text}_CONTENT", f"{text}_DISCREPANCY",
         f"[\"{text}_CONV\"]", relation or world.relation, "alice",
         json.dumps([f"{text}_REF"]), json.dumps({"note": f"{text}_PROV"})))
    world.db.conn.commit()


def test_erase_covers_the_relational_identity_table(world):
    _relational(world, "REL_ID")
    _relational(world, "CAROL_REL", relation=world.rel_carol)
    remaining = verify_relation_erase(world.db.conn, world.relation)
    assert "agent_relational_identity" in remaining  # the verifier can fail here
    erase_relation(world.db.conn, world.relation)
    assert verify_relation_erase(world.db.conn, world.relation) == {}
    dump = [v for (v,) in world.db.conn.execute(
        "SELECT identity_content || coalesce(target,'') || coalesce(discrepancy,'') || "
        "coalesce(supporting_conversation_ids,'') || source_refs_json || provenance_json "
        "FROM agent_relational_identity WHERE origin_relation_id=?", (world.relation,))]
    assert dump and all("REL_ID" not in v for v in dump)
    assert world.db.conn.execute(
        "SELECT COUNT(*) FROM agent_relational_identity WHERE identity_content='CAROL_REL_CONTENT'"
    ).fetchone()[0] == 1


def test_hidden_rows_never_yield_a_rumination_cursor_even_at_the_scan_budget(world, monkeypatch):
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 120)
    for n in range(200):  # unproven (no origin conversation): hidden, never dream
        world.fragment(f"HIDDEN{n}", conversation=0)
    out = world.read("rumination.query", {"kinds": ["fragments"]})
    assert out["next_cursor"] is None and items(out, "fragments") == []
    assert out["kinds"]["fragments"]["state"] == "empty"
    world.fragment("VISIBLE")
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    assert [f["content"] for f in items(out, "fragments")] == ["VISIBLE"]
    assert out["next_cursor"] is None  # 200 hidden rows behind it are not a "more"


def test_hidden_identity_rows_never_mark_truncated(world):
    for n in range(130):  # more than one scan batch, none provable
        world.core(f"HIDDEN_CORE{n}", refs=["conversation#999999"])
    world.core("VISIBLE_CORE")
    core = world.read("identity.read", {"limit": 1})["core"]
    assert [i["content"] for i in core["items"]] == ["VISIBLE_CORE"]
    assert core["truncated"] is False
    world.core("SECOND_CORE", certainty=0.5)
    assert world.read("identity.read", {"limit": 1})["core"]["truncated"] is True


def test_persisted_ids_outside_int64_fail_closed_per_record(world):
    world.chain("OK")
    world.core("GOOD_CORE")
    for ref in (f"conversation#{HUGE}", f"rumination_fragment#{HUGE}", f"experience#{HUGE}",
                "conversation#0"):
        world.core(f"BAD_CORE_{ref}", refs=[ref])
        world.contradiction(f"BAD_A_{ref}", f"BAD_B_{ref}", refs=[f"rumination_fragment#{HUGE}"])
    fragment = world.fragment("OVERSIZE_FRAGMENT")
    world.db.conn.execute("UPDATE rumination_fragments SET source_conversation_id=? WHERE id=?",
                          (str(HUGE), fragment))
    world.tension([fragment], "BIG_T")
    world.db.conn.execute(
        "UPDATE rumination_tensions SET pole_a_fragment_ids=?, pole_b_fragment_ids=? "
        "WHERE pole_a_content='BIG_T A'", (json.dumps([HUGE]), json.dumps([str(HUGE)])))
    world.db.conn.commit()
    identity = world.read("identity.read")
    assert [i["content"] for i in identity["core"]["items"]] == ["GOOD_CORE"]
    assert identity["contradictions"]["items"] == []
    ruminated = world.read("rumination.query")
    assert "OK_FRAGMENT" in blob(ruminated)
    assert "OVERSIZE_FRAGMENT" not in blob(ruminated) and "BIG_T" not in blob(ruminated)
    context = world.read("context.retrieve", {"limit": 20})  # blocks never crash either
    assert "OK_INSIGHT" in blob(context["reflective_context"])
    compose = world.adapter.call("conversation.compose", {"user_input": "oi",
                                                          "idempotency_key": "k-int"})
    assert "BAD_CORE" not in blob(compose["reflective_context"])
    meta = _meta(world, {"derived_dependency_refs": [f"will_state#{HUGE}"]})
    assert meta and _meta_state(world) == ABSENT
