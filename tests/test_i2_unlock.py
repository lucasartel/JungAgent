"""I2: what the switch unlocks in the derivative readers, and what it never does.

With ``dream_reading_enabled = 0`` every reader behaves exactly as in I1 (dream
lineage is opaque). With 1, only dream lineage owned by the authenticated
Relation is served, labelled ``symbolic_dream``. Offline, synthetic, $0.
"""
import json

import pytest

from core.db.erase import erase_relation, verify_relation_erase
from tests.i1_support import blob, items
from tests.i2_support import I2World
from tests.m2_transport_identity_support import _INSTANCE_A, _INSTANCE_B
from tests.test_conversation_compose import ComposeEngine


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I2World(tmp_path, monkeypatch)
    w.adapter.conversation_engine = ComposeEngine()
    return w


def _dream_fragment(world, dream, text="SONHO_FRAG", *, relation=None, instance=_INSTANCE_A,
                    user="alice"):
    cur = world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_table,source_id,emotional_weight) "
        "VALUES (?,?,?,'thought',?,'dream','agent_dreams',?,0.7)",
        (user, instance, relation or world.relation, text, str(dream)))
    world.db.conn.commit()
    return cur.lastrowid


def _dream_chain(world, tag="SONHO"):
    dream = world.dream(tag)
    fragment = _dream_fragment(world, dream, f"{tag}_FRAG")
    tension = world.tension([fragment], f"{tag}_TENS")
    insight = world.insight(tension, f"{tag}_INS")
    return dream, fragment, tension, insight


def test_switch_off_keeps_the_i1_opacity_on_every_reader(world):
    _dream_chain(world)
    world.core("VIA_SONHO", refs=["dream#1"])
    world.enable(False)
    for name in ("rumination.query", "identity.read", "context.retrieve", "cycle.status",
                 "cycle.retrieve", "will.state"):
        text = blob(world.read(name))
        assert "SONHO" not in text and "symbolic_dream" not in text, name
        assert "contains_dream_lineage" not in text, name
    assert blob(world.read("rumination.query"))


def test_switch_on_unlocks_rumination_with_dream_flags_and_provenance(world):
    dream, fragment, tension, insight = _dream_chain(world)
    world.chain("PLAIN")
    world.enable()
    out = world.read("rumination.query")
    text = blob(out)
    assert "SONHO_FRAG" in text and "SONHO_TENS" in text and "SONHO_INS" in text
    flagged = [i for k in ("fragments", "tensions", "insights") for i in items(out, k)
               if i.get("contains_dream_lineage")]
    assert len(flagged) == 3
    assert all(i["epistemic_status"] == "symbolic_dream" and i["source_refs"] for i in flagged)
    assert f"dream#{dream}" in blob([i["source_refs"] for i in flagged])
    plain = [i for i in items(out, "insights") if "PLAIN" in i["content"]]
    assert plain and "contains_dream_lineage" not in plain[0]
    assert plain[0]["epistemic_status"] == "reflective_elaboration"


def test_unlock_never_crosses_relation_instance_or_null_scope(world):
    own = world.dream("ALICE")
    foreign = world.dream("CAROL", relation=world.rel_carol, user="carol",
                          refs=[f"conversation#{world.conv_carol}"])
    world.dream("NULO", null_scope=True)
    # alice's fragments pointing at dreams that are not hers stay opaque
    _dream_fragment(world, foreign, "VIA_CAROL_FRAG")
    null_id = world.db.conn.execute(
        "SELECT id FROM agent_dreams WHERE symbolic_theme='NULO_THEME'").fetchone()[0]
    _dream_fragment(world, null_id, "VIA_NULO_FRAG")
    _dream_fragment(world, own, "VIA_PROPRIO_FRAG")
    world.enable()
    text = blob(world.read("rumination.query"))
    assert "VIA_PROPRIO_FRAG" in text
    assert "VIA_CAROL_FRAG" not in text and "VIA_NULO_FRAG" not in text
    world.enable(instance=_INSTANCE_B)
    other, claims = world.other_adapter("alice", world.rel_b, instance=_INSTANCE_B)
    assert "VIA_" not in blob(other.call("rumination.query", dict(claims)))


def test_identity_cycle_and_will_unlock_only_through_an_owned_dream(world):
    dream = world.dream("IDENT")
    world.core("IDENT_CORE", refs=[f"dream#{dream}"])
    world.core("ALHEIO_CORE", refs=[f"dream#{world.dream('CAROL', relation=world.rel_carol, user='carol', refs=[f'conversation#{world.conv_carol}'])}"])
    assert "IDENT_CORE" not in blob(world.read("identity.read"))
    world.enable()
    out = world.read("identity.read")
    core = items(out, "core") if "kinds" in out else out["core"]["items"]
    served = [c for c in core if c["content"] == "IDENT_CORE"]
    assert len(served) == 1
    assert served[0]["contains_dream_lineage"] is True
    assert served[0]["epistemic_status"] == "symbolic_dream"
    assert "ALHEIO_CORE" not in blob(out)


def test_reflective_context_carries_own_dreams_only_when_on(world):
    dream = world.dream("INFLUENCIA")
    world.dream("CAROL", relation=world.rel_carol, user="carol",
                refs=[f"conversation#{world.conv_carol}"])
    off = world.read("context.retrieve", {"limit": 20})
    assert "INFLUENCIA" not in blob(off)
    world.enable()
    out = world.read("context.retrieve", {"limit": 20})
    signals = out["reflective_context"]
    (signal,) = [i for i in signals["items"] if i["item_kind"] == "dream_signal"]
    assert signal["ref"] == f"dream#{dream}" and signal["epistemic_class"] == "symbolic_dream"
    assert signal["source_refs"] and "CAROL" not in blob(out)
    assert not any(i["item_kind"] == "dream_signal" for i in out["items"])
    block = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "i2-k"})["reflective_context"]
    assert block["budget"]["max_signals"] == 8 and block["budget"]["max_dream_signals"] == 2
    assert f"(dream#{dream})" in block["block"] and "nunca fato externo" in block["block"]
    assert block["is_instruction"] is False
    world.enable(False)
    replay = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "i2-k"})["reflective_context"]
    assert "INFLUENCIA" not in blob(replay)


def test_dream_signals_never_shrink_the_default_question_window(world):
    world.dream("A")
    world.dream("B")
    world.dream("C")
    world.enable()
    for n in range(7):
        world.db.conn.execute(
            "INSERT INTO knowledge_gaps (user_id, agent_instance, ownership_class, origin_class,"
            " origin_relation_id, origin_participant_user_id, origin_quarantined, source_refs_json,"
            " topic, the_gap, public_question, source_kind, question_kind, question_state,"
            " relevance_justification) VALUES ('alice', ?, 'relation_private', 'relation_private',"
            " ?, 'alice', 0, ?, 't', 'gap', ?, 'conversation', 'factual_absence', 'active', 'j')",
            (_INSTANCE_A, world.relation, f'["conversation#{world.conversation}"]', f"Q{n}"))
    world.db.conn.commit()
    out = world.read("context.retrieve", {"limit": 5})
    assert [i["item_kind"] for i in out["items"]].count("question") == 5
    signals = [i for i in out["reflective_context"]["items"] if i["item_kind"] == "dream_signal"]
    assert len(signals) == 2        # the fixed dream slot, outside ``items``


def test_a_dream_source_correction_withholds_every_derivative(world):
    eid = world.admit()
    dream = world.dream("HELD", refs=[f"experience#{eid}"])
    _dream_fragment(world, dream, "HELD_FRAG")
    world.enable()
    assert "HELD_FRAG" in blob(world.read("rumination.query"))
    world.correct(eid, "correction")
    for name in ("rumination.query", "context.retrieve", "dream.query"):
        assert "HELD" not in blob(world.read(name, {"limit": 20} if name == "context.retrieve" else None)), name


def test_erase_relation_clears_dreams_and_every_dream_derivative(world):
    dream, *_ = _dream_chain(world, "ERASE")
    world.enable()
    assert "ERASE_INS" in blob(world.read("rumination.query"))
    erase_relation(world.db.conn, world.relation)
    assert verify_relation_erase(world.db.conn, world.relation) == {}
    row = world.db.conn.execute("SELECT * FROM agent_dreams WHERE id=?", (dream,)).fetchone()
    assert "ERASE_CONTENT" not in json.dumps(dict(row))
    assert row["origin_relation_id"] == world.relation   # the shell stays, redacted
    for name in ("rumination.query", "dream.query"):
        with pytest.raises(ValueError):
            world.read(name)
