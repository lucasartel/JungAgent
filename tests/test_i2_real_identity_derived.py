"""Review I2 (final): the REAL identity builder serves no dream-derived will/meta/insight.

Offline, synthetic, $0. ``AgentIdentityContextBuilder`` runs unchanged (its will, meta
and rumination-insight readers are the real ones) over rows written with real lineage.
With ``allow_dreams=False`` (what ``conversation.compose`` asks for) a will state, meta
reading or insight with dream lineage, or whose lineage cannot be proven, never reaches
the prompt, whatever the instance switch says; the next older clean row is served
instead. The default path (``allow_dreams=True``, the legacy native chat) is unchanged.
"""
import json

import pytest

from agent_identity_context_builder import AgentIdentityContextBuilder
from tests.i2_support import I2World
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_i1_audit_round2 import _meta
from tests.test_i2_meta_dream_origin import _dream_chain
from tests.test_will_state import _lineage, _will

_DREAM_WILL, _CLEAN_WILL = "DREAM_WILL_TEXT", "CLEAN_WILL_TEXT"


@pytest.fixture
def world(tmp_path, monkeypatch):
    from engines.circadian_interiority_bridge import ensure_schema
    w = I2World(tmp_path, monkeypatch)
    ensure_schema(w.db)
    return w


def _builder(world):
    """Real builder; only readers of tables outside the test schema are emptied."""
    builder = AgentIdentityContextBuilder(world.db, agent_instance=_INSTANCE_A)
    builder.build_identity_context = lambda user_id=None, **_: {
        "agent_instance": _INSTANCE_A, "for_user": user_id, "relation_id": world.relation,
        "nuclear_beliefs": [], "active_contradictions": [], "possible_selves": [],
        "relational_identity": [], "knowledge_gaps": [], "meta_knowledge": []}
    builder._get_recent_agency_events = lambda *a, **k: []
    builder._get_latest_world_knowledge_signal = lambda *a, **k: None
    return builder


def _blob(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _signal(world, *, allow_dreams):
    cursor = world.db.conn.cursor()
    kwargs = {} if allow_dreams else {"allow_dreams": False}
    return _builder(world)._get_latest_will_signal(cursor, "alice", **kwargs)


def _clean_will(world, cycle="c-clean"):
    return _will(world.db, cycle, world.relation, "saber", "expressar", text=_CLEAN_WILL,
                 participant="alice", instance=_INSTANCE_A)


def _dream_will(world, cycle="c-dream", *, flag=1, with_ref=True):
    dream = world.dream("ONIRICO")
    refs = [f"conversation#{world.conversation}"] + ([f"dream#{dream}"] if with_ref else [])
    summary = {"has_dream": flag, "source_lineage": _lineage(refs)}
    world.db.conn.commit()
    return _will(world.db, cycle, world.relation, "expressar", "saber", text=_DREAM_WILL,
                 participant="alice", instance=_INSTANCE_A, summary=summary)


# -- will state -------------------------------------------------------------------------

@pytest.mark.parametrize("on", [False, True])
def test_a_dream_built_will_state_is_skipped_for_the_older_clean_one(world, on):
    _clean_will(world)
    _dream_will(world)
    world.enable(on)
    default = _signal(world, allow_dreams=True)
    assert default["dominant_will"] == "expressar" and _DREAM_WILL in _blob(default)
    served = _signal(world, allow_dreams=False)
    assert served["dominant_will"] == "saber" and _CLEAN_WILL in _blob(served)
    assert _DREAM_WILL not in _blob(served)


@pytest.mark.parametrize("variant", ["legacy_without_flag", "flag_without_dream_ref",
                                     "unproven_source", "global_scope", "incomplete_lineage"])
def test_an_unproven_will_state_is_never_served_when_dreams_are_not_allowed(world, variant):
    refs = [f"conversation#{world.conversation}"]
    summary = {"has_dream": 0, "source_lineage": _lineage(refs)}
    kwargs = {}
    if variant == "legacy_without_flag":
        summary.pop("has_dream")
    elif variant == "flag_without_dream_ref":
        summary["has_dream"] = 1
    elif variant == "unproven_source":
        summary["source_lineage"] = _lineage(["conversation#99999"])
    elif variant == "global_scope":
        kwargs["scope"] = "global"
    else:
        summary["source_lineage"] = _lineage(refs, complete=0)
    _will(world.db, "c-x", world.relation, "expressar", "saber", text=_DREAM_WILL,
          participant="alice", instance=_INSTANCE_A, summary=summary, **kwargs)
    world.db.conn.commit()
    world.enable(True)
    assert _DREAM_WILL in _blob(_signal(world, allow_dreams=True))  # the row is real
    assert _DREAM_WILL not in _blob(_signal(world, allow_dreams=False))


def test_the_prompt_and_the_mind_state_carry_no_dream_will_text(world):
    _clean_will(world)
    _dream_will(world)
    world.enable(True)
    builder = _builder(world)
    state = builder.build_current_mind_state(user_id="alice", allow_dreams=False)
    assert _DREAM_WILL not in _blob(state) and state["dominant_will"] == "saber"
    prompt = builder.build_context_summary_for_llm_v2(user_id="alice", allow_dreams=False)
    assert "SEU ESTADO MENTAL E IDENTIDADE ATUAL" in prompt and _DREAM_WILL not in prompt
    evidence = builder.build_architectural_self_awareness_context("alice", allow_dreams=False)
    refs = [item["source_ref"] for item in evidence["evidence"]]
    assert _DREAM_WILL not in _blob(evidence)
    clean_id = world.db.conn.execute(
        "SELECT id FROM agent_will_states WHERE cycle_id='c-clean'").fetchone()[0]
    assert f"will#{clean_id}" in refs
    legacy = builder.build_current_mind_state(user_id="alice")  # default path: unchanged
    assert legacy["dominant_will"] == "expressar" and _DREAM_WILL in _blob(legacy)


# -- meta reading -----------------------------------------------------------------------

def _meta_signal(world, *, allow_dreams):
    cursor = world.db.conn.cursor()
    kwargs = {} if allow_dreams else {"allow_dreams": False}
    return _builder(world)._get_latest_meta_consciousness(cursor, "alice", **kwargs)


def _clean_meta(world, cycle="m-clean"):
    lineage = _lineage([f"conversation#{world.conversation}"])
    return _meta(world, {"source_lineage": lineage}, cycle=cycle, form="CLEAN_META_FORM")


def _dream_meta(world, cycle="m-dream"):
    dream = world.dream("ONIRICO")
    lineage = _lineage([f"conversation#{world.conversation}", f"dream#{dream}"])
    return _meta(world, {"source_lineage": lineage}, cycle=cycle, form="DREAM_META_FORM")


@pytest.mark.parametrize("on", [False, True])
def test_a_dream_built_meta_reading_is_skipped_for_the_older_clean_one(world, on):
    _clean_meta(world)
    _dream_meta(world)
    world.enable(on)
    assert _meta_signal(world, allow_dreams=True)["dominant_form"] == "DREAM_META_FORM"
    served = _meta_signal(world, allow_dreams=False)
    assert served["dominant_form"] == "CLEAN_META_FORM"
    state = _builder(world).build_current_mind_state(user_id="alice", allow_dreams=False)
    assert "DREAM_META_FORM" not in _blob(state) and "ONIRICO" not in _blob(state)


@pytest.mark.parametrize("on", [False, True])
def test_only_a_dream_meta_reading_leaves_nothing(world, on):
    _dream_meta(world)
    world.enable(on)
    assert _meta_signal(world, allow_dreams=False) is None
    assert "DREAM_META_FORM" not in _blob(
        _builder(world).build_context_summary_for_llm_v2(user_id="alice", allow_dreams=False))


@pytest.mark.parametrize("summary", [None, {}, {"rumination_derivative_refs": []}])
def test_a_meta_reading_without_its_own_provenance_is_not_served(world, summary):
    _meta(world, summary, form="UNPROVEN_META_FORM")
    assert _meta_signal(world, allow_dreams=True)["dominant_form"] == "UNPROVEN_META_FORM"
    assert _meta_signal(world, allow_dreams=False) is None


def test_the_meta_reading_of_another_relation_is_never_served(world):
    *_, insight = world.chain("CAROL")
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]},
          relation=world.rel_carol, user="alice", form="FOREIGN_META_FORM")
    assert _meta_signal(world, allow_dreams=False) is None


# -- rumination insight evidence ---------------------------------------------------------

def test_a_dream_built_insight_is_not_architectural_evidence_but_the_clean_one_is(world):
    *_, clean = world.chain("PLAIN_INSIGHT")
    _, dream_insight = _dream_chain(world)
    builder = _builder(world)
    default = builder.build_architectural_self_awareness_context("alice")
    assert f"rumination_insight#{dream_insight}" in _blob(default)  # newest: the dream one
    served = builder.build_architectural_self_awareness_context("alice", allow_dreams=False)
    refs = [item["source_ref"] for item in served["evidence"]]
    assert f"rumination_insight#{clean}" in refs
    assert f"rumination_insight#{dream_insight}" not in refs


def test_the_meta_filter_refuses_a_reading_identity_read_would_serve_as_symbolic_dream(world):
    """Through a real dream chain (fragment -> tension -> insight) the lineage is CLEAN
    with a verified dream id once the instance opted in; the builder still refuses it."""
    from engines.identity_dream_free import meta_is_dream_free
    from engines.identity_meta_lineage import CLEAN, UNPROVEN, meta_lineage_detail

    _, dream_insight = _dream_chain(world)
    dream_meta = _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{dream_insight}"]},
                       cycle="m-chain-dream")
    *_, plain_insight = world.chain("PLAIN_CHAIN")
    plain_meta = _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{plain_insight}"]},
                       cycle="m-chain-plain")
    scope = {"agent_instance": _INSTANCE_A, "relation_id": world.relation,
             "participant_user_id": "alice"}
    world.enable(False)
    assert meta_lineage_detail(world.db, scope, dream_meta)[0] == UNPROVEN
    assert not meta_is_dream_free(world.db, scope, dream_meta)
    assert meta_is_dream_free(world.db, scope, plain_meta)
    world.enable(True)
    verdict, dream_ids = meta_lineage_detail(world.db, scope, dream_meta)
    assert verdict == CLEAN and dream_ids  # identity.read: symbolic_dream with dream#id
    assert not meta_is_dream_free(world.db, scope, dream_meta)
    assert meta_is_dream_free(world.db, scope, plain_meta)
    assert not meta_is_dream_free(world.db, scope, "not-a-number")
