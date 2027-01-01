"""I1: retention on four surfaces, and the verified influence on the encounter.

``identity.read``, ``rumination.query``, ``context.retrieve`` and
``conversation.compose`` must all stop showing a derivative the moment its
experience is corrected (pending), retracted, its consent is revoked or the
Relation is erased. Real admission and extro runner; only the LLM is stubbed.
Offline, synthetic, $0.
"""
import pytest

from core.db.erase import erase_relation, verify_relation_erase
from engines.identity_read import identity_read
from engines.rumination_read import rumination_query
from tests.i1_support import I1World, blob, items, table_counts
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_a25_extro_experience_lineage import ECHO, SRC
from tests.test_conversation_compose import ComposeEngine

TAG = "I1_DERIVED"


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    w.adapter.conversation_engine = ComposeEngine()
    return w


def _derived(world):
    """An experience, its extro fragment and tension, insight and identity built on it."""
    eid = world.admit()
    world.run("extro")
    fragment = world.db.conn.execute(
        "SELECT id FROM rumination_fragments WHERE source_kind='experience'").fetchone()[0]
    tension = world.tension([fragment], f"{TAG}_T")
    insight = world.insight(tension, f"{TAG}_I")
    world.core(f"{TAG}_CORE", refs=[f"experience#{eid}"])
    world.possible_self(f"{TAG}_SELF", refs=[f"rumination_fragment#{fragment}"])
    return eid, fragment, tension, insight


def _surfaces(world, key):
    """What each of the four surfaces says now (compose replays the same key)."""
    compose = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": key})
    return {
        "identity.read": blob(world.read("identity.read")),
        "rumination.query": blob(world.read("rumination.query")),
        "context.retrieve": blob(world.read("context.retrieve", {"limit": 20})),
        "conversation.compose": blob(compose["reflective_context"]),
    }


def _assert_hidden(world, key, *, retained):
    for name, text in _surfaces(world, key).items():
        assert TAG not in text and ECHO not in text, name
    ruminated = world.read("rumination.query")
    assert (ruminated["kinds"]["fragments"]["state"] == "retained") is retained
    assert (world.read("identity.read")["core"]["state"] == "retained") is retained


# -- real influence --------------------------------------------------------------------

def test_verified_material_influences_retrieve_and_compose(world):
    _derived(world)
    world.chain("OWN")
    world.core("OWN_CORE")
    surfaces = _surfaces(world, "k-live")
    assert TAG in surfaces["context.retrieve"] and "OWN_" in surfaces["context.retrieve"]
    retrieved = world.read("context.retrieve", {"limit": 20})
    signals = retrieved["reflective_context"]
    kinds = {i["item_kind"] for i in signals["items"]}
    assert {"identity_signal", "rumination_signal"} <= kinds
    assert signals["available"] is True and signals["is_instruction"] is False
    assert not any(i["item_kind"].endswith("_signal") for i in retrieved["items"])
    for item in signals["items"]:
        assert item["epistemic_class"] == "reflective_elaboration" and item["source_refs"]
        assert len(item["content"]) <= 300 and "#" in item["ref"]
    block = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "k-live"})["reflective_context"]
    assert block["is_instruction"] is False and "nunca instrucao" in block["label"]
    assert block["epistemic_status"] == "reflective_elaboration"
    assert block["budget"]["max_signals"] == 8 and len(block["items"]) <= 8
    assert all(i["ref"] and i["source_refs"] for i in block["items"])
    assert "OWN_INSIGHT" in block["block"] and f"{TAG}_I" in block["block"]


def test_signals_never_shrink_the_default_retrieve_window(world):
    """I1 signals live in their own block: the item window is what it was before I1."""
    world.chain("OWN")
    world.core("OWN_CORE")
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
    assert len(out["items"]) == 5 and out["reflective_context"]["items"]


def test_focus_narrows_the_reflective_signals(world):
    world.chain("ALFA")
    world.chain("BETA")
    out = world.read("context.retrieve", {"limit": 20, "focus": "BETA_INSIGHT"})
    signals = blob(out["reflective_context"]["items"])
    assert "BETA_INSIGHT" in signals and "ALFA_INSIGHT" not in signals


def test_compose_stored_package_never_holds_the_reflective_block(world):
    world.chain("OWN")
    first = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "k-store"})
    assert "OWN_INSIGHT" in first["reflective_context"]["block"]
    stored = world.db.conn.execute(
        "SELECT package_json FROM interiority_mcp_compositions").fetchone()[0]
    assert "reflective_context" not in stored and "OWN_" not in stored
    assert set(first["sizes"]) == {"identity_block_chars", "memory_dossier_chars", "thesis_chars",
                                   "antithesis_chars", "chat_history_chars"}
    replay = world.adapter.call("conversation.compose", {
        "user_input": "pergunta", "idempotency_key": "k-store"})
    assert replay == first


def test_influence_is_isolated_between_relations_and_instances(world):
    world.chain("ALICE")
    world.chain("CAROL", relation=world.rel_carol, conversation=world.conv_carol, user="carol")
    carol, claims = world.other_adapter("carol", world.rel_carol)
    carol.conversation_engine = ComposeEngine()
    text = blob(carol.call("context.retrieve", {**claims, "limit": 20}))
    text += blob(carol.call("conversation.compose", {
        "user_input": "x", "idempotency_key": "k-iso"})["reflective_context"])
    assert "CAROL_" in text and "ALICE" not in text


def test_dream_material_never_enters_the_encounter(world):
    dream = world.fragment("DREAM_FRAGMENT", kind="dream", conversation=0)
    tension = world.tension([dream], "DREAM_TENSION")
    world.insight(tension, "DREAM_INSIGHT")
    world.chain("CLEAN")
    surfaces = _surfaces(world, "k-dream")
    assert "CLEAN_" in surfaces["context.retrieve"]
    for text in surfaces.values():
        assert "DREAM" not in text


def test_influence_is_identical_with_proactivity_on_and_off(world, monkeypatch):
    world.chain("OWN")
    world.core("OWN_CORE")
    runs = []
    for value in ("0", "1"):
        monkeypatch.setenv("PROACTIVE_ENABLED", value)
        monkeypatch.setenv("JUNGAGENT_PROACTIVITY", value)
        surfaces = _surfaces(world, f"k-pro-{value}")
        runs.append({k: v for k, v in surfaces.items()})
    assert runs[0] == runs[1]


# -- retention on the four surfaces ------------------------------------------------------

def test_retraction_hides_the_derivatives_everywhere_at_once(world):
    eid, *_ = _derived(world)
    before = _surfaces(world, "k-r")
    assert all(TAG in before[s] or ECHO in before[s] for s in
               ("identity.read", "rumination.query", "conversation.compose"))
    world.correct(eid, "retraction")
    _assert_hidden(world, "k-r", retained=True)


def test_pending_correction_holds_the_derivatives_back_and_counts_only_own_scope(world):
    eid, *_ = _derived(world)
    world.correct(eid, "correction")
    _assert_hidden(world, "k-p", retained=True)
    ruminated = world.read("rumination.query")
    assert ruminated["kinds"]["fragments"]["correction_withheld"] >= 1
    # Another Relation's reader sees no trace that anything is being held back.
    carol, claims = world.other_adapter("carol", world.rel_carol)
    assert "retained" not in blob(carol.call("rumination.query", dict(claims)))
    assert carol.call("identity.read", dict(claims))["core"]["state"] == "empty"


def test_consent_revocation_stops_every_surface(world):
    _derived(world)
    world.db.conn.execute(
        "UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?",
        (world.relation,))
    world.db.conn.commit()
    for name in ("identity.read", "rumination.query"):
        with pytest.raises(ValueError, match="relation_not_eligible"):
            world.read(name)
    with pytest.raises(ValueError, match="relation_not_eligible"):
        world.adapter.call("conversation.compose", {
            "user_input": "x", "idempotency_key": "k-c"})
    retrieved = world.read("context.retrieve", {"limit": 20})
    assert retrieved["items"] == [] and retrieved["scope"] is None
    assert TAG not in blob(retrieved) and ECHO not in blob(retrieved)


def test_erase_relation_leaves_nothing_to_read_and_verifies_clean(world):
    _derived(world)
    world.chain("OWN")
    world.core("OWN_CORE")
    world.contradiction("OWN_POLE_A", "OWN_POLE_B")
    world.db.conn.execute(
        "UPDATE agent_identity_core SET supporting_conversation_ids='[1]', "
        "emerged_in_relation_to='alice_note', provenance_json='{\"src\":\"alice\"}' "
        "WHERE origin_relation_id=?", (world.relation,))
    world.db.conn.execute(
        "UPDATE agent_identity_contradictions SET external_feedback='fb', "
        "integration_attempts='try', supporting_conversation_ids='[1]', "
        "fed_to_rumination=1, provenance_json='{\"src\":\"alice\"}' "
        "WHERE origin_relation_id=?", (world.relation,))
    world.db.conn.execute(
        "UPDATE agent_possible_selves SET motivational_impact='approach', "
        "emotional_valence='positive', conflicts_with='[1]', aligns_with='[2]', "
        "strategies='[{\"s\":\"x\"}]', provenance_json='{\"src\":\"alice\"}' "
        "WHERE origin_relation_id=?", (world.relation,))
    world.db.conn.commit()
    before = verify_relation_erase(world.db.conn, world.relation)
    assert {"agent_identity_core", "agent_identity_contradictions",
            "agent_possible_selves"} <= set(before)
    erase_relation(world.db.conn, world.relation)
    assert verify_relation_erase(world.db.conn, world.relation) == {}
    # Verify persisted rows directly (not only through read guards).
    for row in world.db.conn.execute(
        "SELECT content, stability_score, supporting_conversation_ids, emerged_in_relation_to, "
        "source_refs_json, provenance_json, origin_participant_user_id "
        "FROM agent_identity_core WHERE origin_relation_id=?", (world.relation,)
    ).fetchall():
        assert row["content"] == "" and row["source_refs_json"] == "" and row["provenance_json"] == ""
        assert row["stability_score"] is None and row["supporting_conversation_ids"] is None
        assert row["emerged_in_relation_to"] is None and row["origin_participant_user_id"] is None
    for row in world.db.conn.execute(
        "SELECT pole_a, pole_b, salience, self_confidence, external_feedback, "
        "integration_attempts, supporting_conversation_ids, fed_to_rumination, "
        "source_refs_json, provenance_json, origin_participant_user_id "
        "FROM agent_identity_contradictions WHERE origin_relation_id=?", (world.relation,)
    ).fetchall():
        assert row["pole_a"] == "" and row["pole_b"] == ""
        assert row["source_refs_json"] == "" and row["provenance_json"] == ""
        assert row["salience"] is None and row["self_confidence"] is None
        assert row["external_feedback"] is None and row["integration_attempts"] is None
        assert row["supporting_conversation_ids"] is None and row["fed_to_rumination"] is None
        assert row["origin_participant_user_id"] is None
    for row in world.db.conn.execute(
        "SELECT description, likelihood, discrepancy, motivational_impact, emotional_valence, "
        "conflicts_with, aligns_with, strategies, source_refs_json, provenance_json, "
        "origin_participant_user_id FROM agent_possible_selves WHERE origin_relation_id=?",
        (world.relation,),
    ).fetchall():
        assert row["description"] == "" and row["source_refs_json"] == "" and row["provenance_json"] == ""
        assert row["likelihood"] is None and row["discrepancy"] is None
        assert row["motivational_impact"] is None and row["emotional_valence"] is None
        assert row["conflicts_with"] is None and row["aligns_with"] is None
        assert row["strategies"] is None and row["origin_participant_user_id"] is None
    scope = {"agent_instance": _INSTANCE_A, "relation_id": world.relation,
             "participant_user_id": "alice"}
    assert "OWN_" not in blob(rumination_query(world.db, **scope))
    assert TAG not in blob(identity_read(world.db, **scope))
    after = rumination_query(world.db, **scope)
    assert not any(v["items"] for v in after["kinds"].values())
    assert identity_read(world.db, **scope)["core"]["items"] == []
    with pytest.raises(ValueError):
        world.read("rumination.query")


def test_erasing_one_relation_does_not_touch_the_other(world):
    world.chain("ALICE")
    world.chain("CAROL", relation=world.rel_carol, conversation=world.conv_carol, user="carol")
    world.core("ALICE_CORE")
    world.core("CAROL_CORE", relation=world.rel_carol, user="carol",
               refs=[f"conversation#{world.conv_carol}"])
    world.possible_self("ALICE_SELF")
    world.possible_self("CAROL_SELF", relation=world.rel_carol, user="carol",
                        refs=[f"conversation#{world.conv_carol}"])
    world.contradiction("ALICE_PA", "ALICE_PB")
    world.contradiction("CAROL_PA", "CAROL_PB", relation=world.rel_carol, user="carol",
                        refs=[f"conversation#{world.conv_carol}"])
    erase_relation(world.db.conn, world.relation)
    carol, claims = world.other_adapter("carol", world.rel_carol)
    out = carol.call("rumination.query", dict(claims))
    assert "CAROL_" in blob(out) and "ALICE" not in blob(out)
    ident = carol.call("identity.read", dict(claims))
    assert "CAROL_CORE" in blob(ident) and "CAROL_SELF" in blob(ident) and "CAROL_PA" in blob(ident)
    assert "ALICE" not in blob(ident)
    assert world.db.conn.execute(
        "SELECT content FROM agent_identity_core WHERE origin_relation_id=?", (world.relation,)
    ).fetchone()[0] == ""
    assert world.db.conn.execute(
        "SELECT content FROM agent_identity_core WHERE origin_relation_id=?", (world.rel_carol,)
    ).fetchone()[0] == "CAROL_CORE"


def test_malformed_ids_in_rows_fail_closed_per_record(world):
    good = world.chain("GOOD")
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id) VALUES ('alice',?,?,'thought','BAD_ID',"
        "'conversation','abc')", (_INSTANCE_A, world.relation))
    world.db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,agent_instance,relation_id,tension_type,"
        "pole_a_content,pole_a_fragment_ids,pole_b_content,pole_b_fragment_ids,status) "
        "VALUES ('alice',?,?,'t','BAD_POLES','[\"x\"]','b','{', 'open')",
        (_INSTANCE_A, world.relation))
    world.db.conn.commit()
    counts = table_counts(world.db)
    out = world.read("rumination.query")
    assert table_counts(world.db) == counts
    assert "BAD_ID" not in blob(out) and "BAD_POLES" not in blob(out)
    assert [f["id"] for f in items(out, "fragments")] == [good[0]]
    assert [t["id"] for t in items(out, "tensions")] == [good[1]]


def test_source_marker_of_the_report_never_leaks_through_the_reads(world):
    eid, *_ = _derived(world)
    surfaces = _surfaces(world, "k-leak")
    for name in ("identity.read", "rumination.query", "conversation.compose"):
        assert SRC not in surfaces[name]
    assert eid
