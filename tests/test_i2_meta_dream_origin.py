"""Review I2 (final): a meta reading built on a dream keeps its symbolic label in identity.read.

Offline, synthetic, $0. With the switch off the reading is absent (unchanged). With
it on, the reading is served only as ``symbolic_dream``, flagged
``contains_dream_lineage`` and citing the verified ``dream#id`` behind it, found
transitively (fragment -> tension -> insight -> meta). A dream that cannot be proven
keeps the reading absent; it is never served as plain reflective elaboration.
"""
import json

import pytest

from engines import identity_meta_lineage
from tests.i1_support import blob
from tests.i2_support import I2World
from tests.test_i1_audit_round2 import ABSENT, _meta


@pytest.fixture
def world(tmp_path, monkeypatch):
    from engines.circadian_interiority_bridge import ensure_schema
    w = I2World(tmp_path, monkeypatch)
    ensure_schema(w.db)
    return w


def _dream_chain(world, **dream_kwargs):
    """dream -> fragment (residue of the dream) -> tension -> insight."""
    dream = world.dream("ONIRICO", **dream_kwargs)
    fragment = world.fragment("FRAG_DE_SONHO", kind="dream", conversation=0)
    world.db.conn.execute(
        "UPDATE rumination_fragments SET source_table='agent_dreams', source_id=? WHERE id=?",
        (dream, fragment))
    world.db.conn.commit()
    tension = world.tension([fragment], "T_ONIRICA")
    insight = world.insight(tension, "I_ONIRICA")
    return dream, insight


def _meta_item(world):
    return world.read("identity.read")["meta_reading"]


def test_meta_built_on_an_indirect_dream_is_absent_with_the_switch_off(world):
    _, insight = _dream_chain(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.enable(False)
    assert _meta_item(world) == ABSENT


def test_meta_built_on_an_indirect_dream_is_symbolic_and_cites_the_dream_when_on(world):
    dream, insight = _dream_chain(world)
    number = _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.enable(True)
    meta = _meta_item(world)
    assert meta["state"] == "available"
    item = meta["item"]
    assert item["ref"] == f"meta#{number}"
    assert item["epistemic_status"] == "symbolic_dream"
    assert item["contains_dream_lineage"] is True
    assert item["label"] == "leitura_reflexiva_com_material_onirico"
    assert f"dream#{dream}" in item["source_refs"]
    assert f"conversation#{world.conversation}" in item["source_refs"]  # the phase's own root
    assert world.read("identity.read")["meta_reading"] == meta  # stable, read-only


def test_meta_without_a_dream_keeps_its_plain_reflective_status(world):
    *_, insight = world.chain("PLAIN")
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.enable(True)
    item = _meta_item(world)["item"]
    assert item["epistemic_status"] == "reflective_elaboration"
    assert "contains_dream_lineage" not in item
    assert not any(ref.startswith("dream#") for ref in item["source_refs"])


@pytest.mark.parametrize("break_it", ["foreign_scope", "unproven_sources"])
def test_meta_on_an_unprovable_dream_stays_absent_even_with_the_switch_on(world, break_it):
    if break_it == "foreign_scope":
        _, insight = _dream_chain(world, relation=world.rel_carol, user="carol",
                                  refs=[f"conversation#{world.conv_carol}"])
    else:
        _, insight = _dream_chain(world, refs=["conversation#99999"])
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.enable(True)
    meta = _meta_item(world)
    assert meta == ABSENT and "ONIRICO" not in blob(meta)


def test_phase_on_a_dream_without_a_provable_dream_id_is_held_back(world, monkeypatch):
    dream, insight = _dream_chain(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.enable(True)
    real = identity_meta_lineage.meta_lineage_detail
    monkeypatch.setattr(
        "engines.identity_read.meta_lineage_detail",
        lambda db, scope, number: (lambda v, ids: (v, []))(*real(db, scope, number)))
    monkeypatch.setattr(
        "engines.cycle_status.classify_phase_event",
        lambda *a, **k: {"state": "available", "source_refs": [f"conversation#{world.conversation}"],
                         "contains_dream_lineage": True, "epistemic_status": "symbolic_dream"})
    assert _meta_item(world) == ABSENT
