"""Review I2 (final): the REAL identity builder opens no parallel dream path.

Offline, synthetic, $0. Unlike the compose fixtures that replace the builder, these
tests run ``AgentIdentityContextBuilder`` itself over dreams written by the real
producer ``save_dream``. In ``conversation.compose`` the only dream text that may
reach ``identity_block`` is the one delivered by ``engines/dream_delivery.py``
(``dream_id`` + fingerprint + ``dream#id``); the builder's own "Dream Residue"
(and the dream evidence of its architectural block) must never appear, on a new
composition or on a replay, with the switch off, on, edited or switched off.
"""
import json

from tests.test_conversation_compose import (
    _legacy_dream_world, _status, _switch_dream_reading)

_SECRET = "pending synthetic insight"
_RESIDUE_MARKERS = ("Dream Residue", "residuo onirico")
_REAL_BLOCK = "SEU ESTADO MENTAL E IDENTIDADE ATUAL"  # proof the real builder ran


def _builder(db):
    """The real builder. Only readers of tables that are not part of the test schema
    and have nothing to do with dreams are emptied; every dream path stays real,
    including the will-state and meta-reading readers (their dream-lineage filter is
    covered in ``test_i2_real_identity_derived.py`` and end to end below)."""
    from agent_identity_context_builder import AgentIdentityContextBuilder

    builder = AgentIdentityContextBuilder(db, agent_instance="jung_openbot")
    builder.build_identity_context = lambda user_id=None, **_: {
        "agent_instance": "jung_openbot", "for_user": user_id, "relation_id": None,
        "nuclear_beliefs": [], "active_contradictions": [], "possible_selves": [],
        "relational_identity": [], "knowledge_gaps": [], "meta_knowledge": []}
    builder._get_recent_agency_events = lambda *a, **k: []
    builder._get_latest_world_knowledge_signal = lambda *a, **k: None
    return builder


def _real_world(tmp_path, *, with_dream=True):
    db, adapter, dream_id = _legacy_dream_world(tmp_path, with_dream=with_dream)
    adapter.conversation_engine.identity_context_builder = _builder(db)
    return db, adapter, dream_id


def _compose(adapter, key):
    return adapter.call("conversation.compose", {"user_input": "t", "idempotency_key": key})


def _no_residue(text):
    return not any(marker in text for marker in _RESIDUE_MARKERS)


def _edit(db, dream_id, insight="EDITED_REAL_BUILDER_TEXT"):
    db.conn.execute("UPDATE agent_dreams SET extracted_insight=? WHERE id=?", (insight, dream_id))
    db.conn.commit()


def test_the_real_builder_does_leak_a_residue_by_default_so_the_guard_is_what_closes_it(tmp_path):
    db, _, dream_id = _real_world(tmp_path)
    from instance_config import ADMIN_USER_ID

    builder = _builder(db)
    legacy = builder.build_context_summary_for_llm_v2(user_id=str(ADMIN_USER_ID))
    assert _SECRET in legacy and not _no_residue(legacy)  # legacy native path: unchanged
    guarded = builder.build_context_summary_for_llm_v2(
        user_id=str(ADMIN_USER_ID), allow_dreams=False)
    assert _SECRET not in guarded and _no_residue(guarded) and f"dream#{dream_id}" not in guarded
    state = builder.build_current_mind_state(user_id=str(ADMIN_USER_ID), allow_dreams=False)
    assert state["dream_residue"] is None
    assert _SECRET not in json.dumps(state, ensure_ascii=False, default=str)


def test_switch_off_new_composition_and_replay_carry_no_residue_even_after_an_edit(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    first = _compose(adapter, "rb-off")
    assert first["dream_id"] is None and _REAL_BLOCK in first["identity_block"]
    assert _SECRET not in json.dumps(first, ensure_ascii=False) and _no_residue(first["identity_block"])
    _edit(db, dream_id)
    replay = _compose(adapter, "rb-off")
    assert replay == first
    blob = json.dumps({k: v for k, v in replay.items() if k != "reflective_context"},
                      ensure_ascii=False)
    assert "EDITED_REAL_BUILDER_TEXT" not in blob and _SECRET not in blob
    assert "_dream_guard" not in replay and _status(db, dream_id) == "pending"


def test_switch_on_has_one_verified_origin_and_an_edit_withholds_the_replay(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    _switch_dream_reading(db, True)
    first = _compose(adapter, "rb-on")
    assert first["dream_id"] == dream_id and first["dream_delivered"] is True
    assert _REAL_BLOCK in first["identity_block"]
    assert _SECRET in first["identity_block"] and f"dream#{dream_id}" in first["identity_block"]
    assert _no_residue(first["identity_block"])  # not a second, unvalidated copy
    assert first["identity_block"].count(_SECRET) == 1
    assert "_dream_guard" not in first and "_dream_digest" not in first
    assert _compose(adapter, "rb-on") == first
    _edit(db, dream_id)
    replay = _compose(adapter, "rb-on")
    blob = json.dumps({k: v for k, v in replay.items() if k != "reflective_context"},
                      ensure_ascii=False)
    assert replay["dream_id"] is None and replay["identity_block"] == ""
    assert "dream_withheld" in replay["warnings"]
    assert _SECRET not in blob and "EDITED_REAL_BUILDER_TEXT" not in blob


def test_switching_off_after_a_delivery_withholds_the_replay_with_the_real_builder(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    _switch_dream_reading(db, True)
    assert _compose(adapter, "rb-sw")["dream_id"] == dream_id
    _switch_dream_reading(db, False)
    replay = _compose(adapter, "rb-sw")
    assert replay["identity_block"] == "" and "dream_reading_disabled" in replay["warnings"]
    assert _SECRET not in json.dumps(replay, ensure_ascii=False)


def test_switch_on_without_a_provable_dream_adds_no_residue(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    db.conn.execute("UPDATE agent_dreams SET source_refs_json='[]' WHERE id=?", (dream_id,))
    db.conn.commit()
    _switch_dream_reading(db, True)
    out = _compose(adapter, "rb-unproven")
    assert out["dream_id"] is None and _REAL_BLOCK in out["identity_block"]
    assert _SECRET not in out["identity_block"]
    assert _no_residue(out["identity_block"])


def _store_legacy_package(db, adapter, key, *, residue, keep_dream=True):
    """Rewrite ONE stored package as an older build would have: no guard proof (and,
    with ``keep_dream=False``, no ``dream_id``: the residue sat inside the text)."""
    _compose(adapter, key)
    package = json.loads(db.conn.execute(
        "SELECT package_json FROM interiority_mcp_compositions WHERE idempotency_key=?",
        (key,)).fetchone()[0])
    package.pop("_dream_guard", None)
    package["identity_block"] = "identity " + ("context " * 20) + (residue or "")
    if not keep_dream:
        package["dream_id"], package["dream_delivered"] = None, False
    db.conn.execute("UPDATE interiority_mcp_compositions SET package_json=? "
                    "WHERE idempotency_key=?", (json.dumps(package, sort_keys=True), key))
    db.conn.commit()


def test_legacy_package_without_guard_proof_is_withheld_when_a_dream_could_be_in_it(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    old = "### Dream Residue OLD_UNPROVEN_RESIDUE"
    for on in (False, True):
        _switch_dream_reading(db, on)
        db.conn.execute("DELETE FROM interiority_mcp_compositions")
        db.conn.commit()
        _store_legacy_package(db, adapter, f"rb-legacy-{on}", residue=old)
        replay = _compose(adapter, f"rb-legacy-{on}")
        assert replay["identity_block"] == "" and "dream_withheld" in replay["warnings"]
        assert replay["sizes"]["identity_block_chars"] == 0
        assert "OLD_UNPROVEN_RESIDUE" not in json.dumps(replay, ensure_ascii=False)
        assert replay["thesis"] == "thesis"  # only the unproven text is withheld


def test_legacy_package_is_withheld_even_when_the_switch_is_on_and_there_is_no_dream(tmp_path):
    db, adapter, _ = _real_world(tmp_path, with_dream=False)
    for on in (False, True):
        _switch_dream_reading(db, on)
        db.conn.execute("DELETE FROM interiority_mcp_compositions")
        db.conn.commit()
        _store_legacy_package(db, adapter, f"rb-legacy-clean-{on}", residue="")
        replay = _compose(adapter, f"rb-legacy-clean-{on}")
        assert replay["identity_block"] == "" and "dream_withheld" in replay["warnings"]
        assert replay["thesis"] == "thesis"


def test_legacy_package_stays_withheld_after_the_dream_row_is_deleted(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    _switch_dream_reading(db, True)
    _store_legacy_package(db, adapter, "rb-legacy-purge", keep_dream=False,
                          residue="### Dream Residue OLD_RESIDUE")
    first = _compose(adapter, "rb-legacy-purge")
    assert first["identity_block"] == "" and "dream_withheld" in first["warnings"]
    db.conn.execute("DELETE FROM agent_dreams WHERE id=?", (dream_id,))
    db.conn.commit()
    replay = _compose(adapter, "rb-legacy-purge")
    live = "reflective_context"  # recomputed at serve time from current rows, not stored text
    assert {k: v for k, v in replay.items() if k != live} == {
        k: v for k, v in first.items() if k != live}
    assert replay["identity_block"] == "" and "dream_withheld" in replay["warnings"]
    assert "OLD_RESIDUE" not in json.dumps(replay, ensure_ascii=False)


def _foreign_instance_dream(db):
    from instance_config import ADMIN_USER_ID
    from tests.test_conversation_compose import _insert_dream
    return _insert_dream(db, user=ADMIN_USER_ID, instance="jung_second_instance",
                         relation=None, refs=[])


def test_a_dream_written_in_a_second_instance_does_not_change_the_first_replay(tmp_path):
    db, adapter, _ = _real_world(tmp_path, with_dream=False)
    _switch_dream_reading(db, True)
    guarded = _compose(adapter, "rb-iso-guarded")  # built now: carries the guard proof
    assert guarded["identity_block"] and "dream_withheld" not in guarded["warnings"]
    _store_legacy_package(db, adapter, "rb-iso-legacy", residue="")
    before = _compose(adapter, "rb-iso-legacy")
    assert before["identity_block"] == "" and "dream_withheld" in before["warnings"]
    _foreign_instance_dream(db)
    assert _compose(adapter, "rb-iso-guarded") == guarded      # unaffected, still served
    assert _compose(adapter, "rb-iso-legacy") == before        # same deterministic answer
    db.conn.execute("DELETE FROM agent_dreams")
    db.conn.commit()
    assert _compose(adapter, "rb-iso-guarded") == guarded
    assert _compose(adapter, "rb-iso-legacy") == before


def _dream_will_state(db):
    """A relation will state whose recorded lineage names a verified dream, plus an older
    clean one, in the admin Relation of the legacy world."""
    from instance_config import ADMIN_USER_ID
    from tests.test_will_state import _lineage, _will

    admin = str(ADMIN_USER_ID)
    relation = db.resolve_relation_id(agent_instance="jung_openbot", participant_user_id=admin)
    conversation = db.conn.execute(
        "SELECT id FROM conversations WHERE relation_id=?", (relation,)).fetchone()[0]
    dream = db.conn.execute("SELECT id FROM agent_dreams").fetchone()[0]
    _will(db, "c-clean", relation, "saber", "expressar", text="CLEAN_WILL_TEXT",
          participant=admin, instance="jung_openbot")
    lineage = _lineage([f"conversation#{conversation}", f"dream#{dream}"])
    _will(db, "c-dream", relation, "expressar", "saber", text="DREAM_WILL_TEXT",
          participant=admin, instance="jung_openbot",
          summary={"has_dream": 1, "source_lineage": lineage})
    db.conn.commit()


def test_a_dream_built_will_state_never_reaches_the_identity_block(tmp_path):
    db, adapter, dream_id = _real_world(tmp_path)
    _dream_will_state(db)
    from instance_config import ADMIN_USER_ID

    legacy = _builder(db).build_context_summary_for_llm_v2(user_id=str(ADMIN_USER_ID))
    assert "DREAM_WILL_TEXT" in legacy  # native chat path: unchanged
    for on, key in ((False, "rb-will-off"), (True, "rb-will-on")):
        _switch_dream_reading(db, on)
        first = _compose(adapter, key)
        assert _REAL_BLOCK in first["identity_block"]
        assert "DREAM_WILL_TEXT" not in json.dumps(first, ensure_ascii=False)
        assert "CLEAN_WILL_TEXT" in first["identity_block"]  # the older clean state instead
        assert _compose(adapter, key) == first
