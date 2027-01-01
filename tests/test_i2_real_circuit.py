"""I2: the real producer (``save_dream``), labels, the shared window and pagination edges.

Dreams here are written by ``db.save_dream`` (the real writer: ownership
``instance_global`` + origin ``relation_private``), never by a hand-made INSERT.
Offline, synthetic, $0.
"""
import pytest

from tests.i1_support import blob, items
from tests.i2_support import I2World
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_cycle_status import _phase
from tests.test_conversation_compose import ComposeEngine
from tests.test_i2_unlock import _dream_fragment


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I2World(tmp_path, monkeypatch)
    w.adapter.conversation_engine = ComposeEngine()
    return w


def test_real_save_dream_stamps_are_what_the_reader_accepts(world):
    dream = world.real_dream("REAL")
    row = world.db.conn.execute("SELECT * FROM agent_dreams WHERE id=?", (dream,)).fetchone()
    assert (row["ownership_class"], row["origin_class"]) == ("instance_global", "relation_private")
    assert row["origin_relation_id"] == world.relation and row["origin_participant_user_id"] == "alice"
    assert world.dream_query()["state"] == "disabled"
    world.enable()
    out = world.dream_query()
    assert out["state"] == "available"
    (item,) = out["items"]
    assert item["ref"] == f"dream#{dream}" and item["epistemic_status"] == "symbolic_dream"
    assert item["symbolic_theme"] == "REAL_THEME" and item["extracted_insight"] == "REAL_INSIGHT"
    # derivatives and the reflective context see it too
    fragment = _dream_fragment(world, dream, "REAL_FRAG")
    assert fragment
    assert "REAL_FRAG" in blob(world.read("rumination.query"))
    retrieved = world.read("context.retrieve", {"limit": 20})
    signals = [i for i in retrieved["reflective_context"]["items"] if i["item_kind"] == "dream_signal"]
    assert [s["ref"] for s in signals] == [f"dream#{dream}"]
    composed = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "real-1"})["reflective_context"]
    assert f"(dream#{dream})" in composed["block"]


def test_real_producer_shapes_that_are_not_a_relation_private_dream_stay_blocked(world):
    carol = world.real_dream("CAROL", user="carol", relation=world.rel_carol,
                             refs=[f"conversation#{world.conv_carol}"])
    null_scope = world.real_dream("NULO", with_relation=False, origin_class="legacy_unscoped")
    aggregate = world.real_dream("AGREGADO")
    world.db.conn.execute(
        "UPDATE agent_dreams SET origin_class='authorized_aggregate', origin_relation_id=NULL, "
        "origin_participant_user_id=NULL WHERE id=?", (aggregate,))
    glob = world.real_dream("GLOBAL")
    world.db.conn.execute("UPDATE agent_dreams SET origin_class='instance_global', "
                          "origin_relation_id=NULL WHERE id=?", (glob,))
    world.db.conn.commit()
    assert carol and null_scope
    world.enable()
    world.enable(instance="outra", on=True)
    text = blob(world.dream_query())
    for absent in ("CAROL", "NULO", "AGREGADO", "GLOBAL"):
        assert absent not in text
    assert world.dream_query()["items"] == []
    # carol's own Relation reads only her dream
    reader, claims = world.other_adapter("carol", world.rel_carol)
    mine = blob(reader.call("dream.query", dict(claims)))
    assert "CAROL_" in mine and "NULO" not in mine and "AGREGADO" not in mine


def test_dream_derivatives_keep_the_symbolic_label_in_the_reflective_context(world):
    dream = world.real_dream("ROT")
    fragment = _dream_fragment(world, dream, "ROT_FRAG")
    tension = world.tension([fragment], "ROT_TENS")
    world.insight(tension, "ROT_INS")
    world.chain("PLANO")
    world.enable()
    out = world.read("context.retrieve", {"limit": 20})
    reflective = out["reflective_context"]["items"]
    derived = [i for i in reflective if "ROT_INS" in i["content"]]
    assert derived and all(i["epistemic_class"] == "symbolic_dream"
                           and i["contains_dream_lineage"] is True for i in derived)
    plain = [i for i in reflective if "PLANO" in i["content"]]
    assert plain and all(i["epistemic_class"] != "symbolic_dream" for i in plain)
    composed = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "lbl-1"})["reflective_context"]
    lineage = [i for i in composed["items"] if i.get("contains_dream_lineage")]
    assert lineage and all(i["epistemic_status"] == "symbolic_dream" for i in lineage)
    dream_part = composed["block"].split("[material onirico")[1]
    assert "ROT_INS" in dream_part and "PLANO" not in dream_part


def test_budget_names_the_dream_slot_only_while_the_switch_is_on(world):
    world.real_dream("B")
    off = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "bud-off"})["reflective_context"]
    assert "max_dream_signals" not in off["budget"] and off["budget"]["max_signals"] == 8
    world.enable()
    on = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "bud-on"})["reflective_context"]
    assert on["budget"]["max_dream_signals"] == 2


def test_dream_derived_phases_never_take_a_slot_of_the_main_window(world):
    dream = world.real_dream("FASE")
    _phase(world.db, phase="identity", relation=world.relation, refs=[f"dream#{dream}"])
    world.db.conn.commit()
    for n in range(6):
        world.db.conn.execute(
            "INSERT INTO knowledge_gaps (user_id, agent_instance, ownership_class, origin_class,"
            " origin_relation_id, origin_participant_user_id, origin_quarantined, source_refs_json,"
            " topic, the_gap, public_question, source_kind, question_kind, question_state,"
            " relevance_justification) VALUES ('alice', ?, 'relation_private', 'relation_private',"
            " ?, 'alice', 0, ?, 't', 'gap', ?, 'conversation', 'factual_absence', 'active', 'j')",
            (_INSTANCE_A, world.relation, f'["conversation#{world.conversation}"]', f"Q{n}"))
    world.db.conn.commit()
    world.enable()
    out = world.read("context.retrieve", {"limit": 5})
    kinds = [i["item_kind"] for i in out["items"]]
    assert kinds.count("question") == 5 and "cycle_phase" not in kinds
    phases = [i for i in out["reflective_context"]["items"] if i["item_kind"] == "cycle_phase"]
    assert len(phases) == 1 and phases[0]["epistemic_class"] == "symbolic_dream"
    assert phases[0]["contains_dream_lineage"] is True
    world.enable(False)
    off = world.read("context.retrieve", {"limit": 5})
    assert "cycle_phase" not in [i["item_kind"] for i in off["items"]]
    assert "FASE" not in blob(off) and not any(
        i["item_kind"] == "cycle_phase" for i in off["reflective_context"]["items"])


def test_a_held_row_after_the_page_never_yields_a_cursor(world):
    eid = world.admit()
    world.dream("ANTIGO_RETRATADO", refs=[f"experience#{eid}"])
    world.dream("NOVO")
    world.enable()
    world.correct(eid, "retraction")
    out = world.dream_query({"limit": 1})
    assert [i["symbolic_theme"] for i in out["items"]] == ["NOVO_THEME"]
    assert out["next_cursor"] is None and "RETRATADO" not in blob(out)
    # a visible dream past the page still yields the cursor
    world.dream("ENTRE")
    both = world.dream_query({"limit": 1})
    assert both["next_cursor"] and [i["symbolic_theme"] for i in both["items"]] == ["ENTRE_THEME"]


def test_the_largest_int64_id_is_served_on_the_first_page(world):
    top = 2 ** 63 - 1
    low = world.real_dream("BAIXO")
    dream = world.real_dream("TOPO")
    world.db.conn.execute("UPDATE agent_dreams SET id=? WHERE id=?", (top, dream))
    world.db.conn.commit()
    world.enable()
    first = world.dream_query({"limit": 1})
    assert [i["id"] for i in first["items"]] == [top] and first["next_cursor"]
    second = world.dream_query({"limit": 1, "cursor": first["next_cursor"]})
    assert [i["id"] for i in second["items"]] == [low] and second["next_cursor"] is None
