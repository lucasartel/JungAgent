"""I1 audit round 4: opaque cursor (no hidden ids) and complete meta inputs.

Offline, synthetic, $0. Blocks: 1 cursor never exists on an empty page and never
points at a hidden row; 2 a meta reading that declares inputs (loop results, ...)
without complete provenance is absent, and more than ten hidden readings never hide
an older valid one.
"""
import base64
import json

import pytest

from engines import identity_read, rumination_read
from engines.circadian_interiority_bridge import ensure_schema
from tests.i1_support import I1World, blob, items
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation
from tests.test_i1_audit_round2 import ABSENT, _meta, _meta_state
from tests.test_i1_retention_influence import _derived


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    ensure_schema(w.db)
    return w


def _cursor_ids(cursor):
    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    return json.loads(raw)["p"]


def _elsewhere(world):
    return _conversation(world.db, world.rel_carol, instance=_INSTANCE_A, user="alice")


# -- block 1: opaque cursor --------------------------------------------------------------

def test_dream_derived_tensions_at_the_ceiling_yield_empty_without_cursor(world, monkeypatch):
    dream = world.fragment("DREAM_F", kind="dream", conversation=0)
    for n in range(40):
        world.tension([dream], f"DREAMT{n}")
    for cap, batch in ((10, 4), (40, 50), (20000, 50)):
        monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", cap)
        monkeypatch.setattr(rumination_read, "BATCH_ROWS", batch)
        out = world.read("rumination.query", {"kinds": ["tensions"], "limit": 3})
        assert out["kinds"]["tensions"]["state"] == "empty"
        assert out["next_cursor"] is None and "DREAMT" not in blob(out)
        assert out == world.read("rumination.query", {"kinds": ["tensions"], "limit": 3})


def test_a_cursor_names_only_the_last_visible_item_never_a_hidden_row(world, monkeypatch):
    elsewhere = _elsewhere(world)
    visible = []
    for n in range(4):
        visible.append(world.fragment(f"VISIBLE{n}"))
        for m in range(3):
            world.fragment(f"HIDDEN{n}{m}", conversation=elsewhere)  # passes SQL, hidden by trace
    hidden = {r[0] for r in world.db.conn.execute(
        "SELECT id FROM rumination_fragments WHERE content LIKE 'HIDDEN%'")}
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 3)
    seen, cursor, pages = [], None, 0
    while pages < 6:
        args = {"kinds": ["fragments"], "limit": 2, **({"cursor": cursor} if cursor else {})}
        out = world.read("rumination.query", args)
        page = [f["id"] for f in items(out, "fragments")]
        seen += page
        assert "HIDDEN" not in blob(out)
        cursor, pages = out["next_cursor"], pages + 1
        if cursor is None:
            break
        position = _cursor_ids(cursor)["fragments"]
        assert position == page[-1] and position not in hidden
    assert seen == sorted(visible, reverse=True) and cursor is None


def test_a_page_of_hidden_rows_only_never_carries_a_cursor(world, monkeypatch):
    elsewhere = _elsewhere(world)
    for n in range(12):
        world.fragment(f"HIDDEN{n}", conversation=elsewhere)
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 8)
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 3)
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 2})
    assert out["kinds"]["fragments"]["state"] == "empty" and out["next_cursor"] is None
    assert "HIDDEN" not in blob(out)
    world.fragment("VISIBLE_NOW")  # the same Relation, once something visible exists
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 2})
    assert [f["content"] for f in items(out, "fragments")] == ["VISIBLE_NOW"]
    assert out["next_cursor"] is None


# -- block 2: complete inputs and unbounded-enough search --------------------------------

def _producer_summary(insight, **extra):
    return {"conversation_count": 0, "rumination_count": 1, "loop_result_count": 0,
            "artwork_count": 0, "has_will": 0,
            "rumination_derivative_refs": [f"rumination_insight#{insight}"], **extra}


def test_a_proven_insight_does_not_vouch_for_unsourced_loop_results(world):
    _, _, _, insight = _derived(world)
    _meta(world, _producer_summary(insight))
    assert _meta_state(world)["state"] == "available"  # nothing else declared
    for extra in ({"loop_result_count": 1}, {"conversation_count": 2}, {"artwork_count": 1},
                  {"dream_count": 1}, {"has_world": 1}, {"loop_results": [{"phase": "dream"}]}):
        world.db.conn.execute("DELETE FROM agent_meta_consciousness")
        world.db.conn.commit()
        _meta(world, _producer_summary(insight, **extra), cycle="cyc-x")
        assert _meta_state(world) == ABSENT, extra


def test_declared_inputs_are_served_only_under_a_complete_recorded_lineage(world):
    _, _, _, insight = _derived(world)
    lineage = {"version": 1, "source_refs": [f"conversation#{world.conversation}"],
               "source_refs_complete": 1, "untracked_inputs": []}
    summary = _producer_summary(insight, loop_result_count=1, conversation_count=1,
                                source_lineage=lineage)
    _meta(world, summary)
    assert _meta_state(world)["state"] == "available"
    for bad in ({**lineage, "source_refs_complete": 0}, {**lineage, "untracked_inputs": ["loop"]},
                {**lineage, "source_refs": []}):
        world.db.conn.execute("DELETE FROM agent_meta_consciousness")
        world.db.conn.commit()
        _meta(world, {**summary, "source_lineage": bad}, cycle="cyc-y")
        assert _meta_state(world) == ABSENT, bad


def test_more_than_ten_hidden_newer_readings_never_hide_the_valid_older_one(world):
    older = _meta(world, {"source_lineage": {
        "version": 1, "source_refs": [f"conversation#{world.conversation}"],
        "source_refs_complete": 1, "untracked_inputs": []}}, cycle="cyc-ok", form="VALID_OLDER")
    for n in range(25):
        _meta(world, {"has_dream": 1}, cycle=f"cyc-h{n}", form=f"HIDDEN{n}")
    out = world.read("identity.read")
    meta = out["meta_reading"]
    assert meta["state"] == "available" and meta["item"]["ref"] == f"meta#{older}"
    assert "HIDDEN" not in blob(out) and "truncated" not in meta


def test_the_meta_search_has_a_broad_but_finite_ceiling(world, monkeypatch):
    _meta(world, {"source_lineage": {
        "version": 1, "source_refs": [f"conversation#{world.conversation}"],
        "source_refs_complete": 1, "untracked_inputs": []}}, cycle="cyc-ok")
    for n in range(12):
        _meta(world, {"has_dream": 1}, cycle=f"cyc-h{n}")
    assert identity_read.META_CANDIDATES >= 200
    monkeypatch.setattr(identity_read, "META_CANDIDATES", 12)
    monkeypatch.setattr(identity_read, "META_BATCH", 5)
    assert _meta_state(world) == ABSENT  # ceiling reached: silent, never truncated/withheld
