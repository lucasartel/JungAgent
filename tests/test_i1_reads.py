"""I1: ``identity.read`` and ``rumination.query`` over the real A2.5 world.

Reads only: every call is checked to leave every table untouched. Isolation
(2 Relations, 2 instances), dream opacity, pagination and malformed input.
Offline, synthetic, $0.
"""
import base64
import json

import pytest

from tests.i1_support import I1World, blob, items, table_counts
from tests.m2_transport_identity_support import _INSTANCE_A, _INSTANCE_B
from tests.test_a25_extro_experience_lineage import ECHO, SRC  # noqa: F401


@pytest.fixture
def world(tmp_path, monkeypatch):
    return I1World(tmp_path, monkeypatch)


def _no_writes(world, name, args=None, **kwargs):
    changes = world.db.conn.total_changes
    before = table_counts(world.db)
    result = world.read(name, args, **kwargs)
    assert world.db.conn.total_changes == changes and table_counts(world.db) == before
    return result


# -- rumination.query -----------------------------------------------------------------

def test_query_serves_the_verified_chain_with_provenance_and_no_writes(world):
    fragment, tension, insight = world.chain("OWN")
    out = _no_writes(world, "rumination.query")
    assert out["read_only"] is True and out["authorizes_action"] is False
    assert out["is_instruction"] is False and out["epistemic_status"] == "reflective_elaboration"
    (f,), (t,), (i,) = items(out, "fragments"), items(out, "tensions"), items(out, "insights")
    assert (f["ref"], f["content"]) == (f"rumination_fragment#{fragment}", "OWN_FRAGMENT")
    assert f["source_refs"] == [f"conversation#{world.conversation}"]
    assert t["ref"] == f"rumination_tension#{tension}" and t["pole_a"] == "OWN_TENSION A"
    assert t["source_refs"] == [f"rumination_fragment#{fragment}"]
    assert i["ref"] == f"rumination_insight#{insight}" and i["content"] == "OWN_INSIGHT"
    assert f"conversation#{world.conversation}" in i["source_refs"]
    for item in (f, t, i):
        assert item["label"] == "elaboracao_reflexiva"
        assert item["epistemic_status"] == "reflective_elaboration"
    assert out["next_cursor"] is None
    assert {k: v["state"] for k, v in out["kinds"].items()} == {
        "fragments": "available", "tensions": "available", "insights": "available"}


def test_query_carries_the_experience_ref_of_a_real_derivative(world):
    eid = world.admit()
    world.run("extro")
    (item,) = items(_no_writes(world, "rumination.query", {"kinds": ["fragments"]}), "fragments")
    assert item["source_refs"] == [f"experience#{eid}"] and ECHO in item["content"]


def test_query_kinds_filter_and_empty_state(world):
    out = _no_writes(world, "rumination.query", {"kinds": ["insights"]})
    assert list(out["kinds"]) == ["insights"] and out["kinds"]["insights"]["state"] == "empty"
    assert out["next_cursor"] is None


def test_second_relation_and_second_instance_never_see_foreign_items(world):
    world.chain("ALICE")
    world.chain("CAROL", relation=world.rel_carol, conversation=world.conv_carol, user="carol")
    world.chain("OTHERINST", relation=world.rel_b, conversation=world.conv_b,
                instance=_INSTANCE_B)
    carol, carol_claims = world.other_adapter("carol", world.rel_carol)
    other, other_claims = world.other_adapter("alice", world.rel_b, instance=_INSTANCE_B)
    seen = {}
    for label, adapter, claims in (("alice", world.adapter, world.claims),
                                   ("carol", carol, carol_claims), ("b", other, other_claims)):
        out = adapter.call("rumination.query", dict(claims))
        seen[label] = blob(out)
        assert all(v["state"] == "available" and len(v["items"]) == 1
                   for v in out["kinds"].values())
    assert "ALICE_" in seen["alice"] and "CAROL" not in seen["alice"] and "OTHERINST" not in seen["alice"]
    assert "CAROL_" in seen["carol"] and "ALICE" not in seen["carol"] and "OTHERINST" not in seen["carol"]
    assert "OTHERINST_" in seen["b"] and "ALICE" not in seen["b"] and "CAROL" not in seen["b"]


def test_foreign_rows_leave_no_count_time_or_trace(world):
    alone = blob(world.read("rumination.query"))
    world.chain("CAROL", relation=world.rel_carol, conversation=world.conv_carol, user="carol")
    world.chain("OTHERINST", relation=world.rel_b, conversation=world.conv_b,
                instance=_INSTANCE_B)
    # A row stamped for this Relation but resting on someone else's conversation is absent too.
    world.fragment("STOLEN", conversation=world.conv_carol)
    assert blob(world.read("rumination.query")) == alone
    assert "retained" not in alone and "STOLEN" not in alone


def test_dream_fragments_and_dream_ancestors_are_opaque(world):
    dream = world.fragment("DREAM_FRAGMENT", kind="dream", conversation=0)
    tension = world.tension([dream], "DREAM_TENSION")
    world.db.conn.execute(
        "INSERT INTO rumination_insights (user_id,agent_instance,relation_id,source_tension_id,"
        "full_message,status,synthesis_refs_json) VALUES ('alice',?,?,?,'DREAM_INSIGHT','ready',"
        "?)", (_INSTANCE_A, world.relation, tension, json.dumps({"v": 1, "refs": [
            f"rumination_fragment#{dream}", f"dream#9"], "complete": True})))
    world.db.conn.commit()
    clean = world.chain("CLEAN")
    out = _no_writes(world, "rumination.query")
    text = blob(out)
    assert "DREAM" not in text and "dream" not in text.replace("reflective", "")
    for kind in ("fragments", "tensions", "insights"):
        assert out["kinds"][kind]["state"] == "available"
        assert out["kinds"][kind]["correction_withheld"] == 0
        assert len(items(out, kind)) == 1
    assert clean[0] in {f["id"] for f in items(out, "fragments")}
    ident = _no_writes(world, "identity.read")
    assert "DREAM" not in blob(ident)


def test_null_scope_and_unproven_ancestors_are_absent(world):
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id) VALUES ('alice',NULL,NULL,'thought',"
        "'NULLSCOPE','conversation',?)", (world.conversation,))
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id) VALUES ('alice',?,?,'thought',"
        "'NO_ORIGIN','conversation',NULL)", (_INSTANCE_A, world.relation))
    world.db.conn.commit()
    out = _no_writes(world, "rumination.query")
    assert "NULLSCOPE" not in blob(out) and "NO_ORIGIN" not in blob(out)
    assert out["kinds"]["fragments"]["state"] == "empty"


def test_pagination_is_stable_keyset_and_bounded(world):
    ids = [world.chain(f"P{n}")[0] for n in range(7)]
    seen, cursor, pages = [], None, 0
    while True:
        args = {"kinds": ["fragments"], "limit": 3, **({"cursor": cursor} if cursor else {})}
        out = _no_writes(world, "rumination.query", args)
        page = items(out, "fragments")
        assert len(page) <= 3
        seen += [f["id"] for f in page]
        pages += 1
        cursor = out["next_cursor"]
        if cursor is None:
            break
        world.fragment(f"LATE{pages}")  # new rows never shift what is left to read
    assert seen == sorted(ids, reverse=True) and pages == 3
    assert len(items(world.read("rumination.query", {"kinds": ["fragments"]}), "fragments")) == 5


def test_default_and_maximum_limits(world):
    for n in range(25):
        world.fragment(f"B{n}")
    assert len(items(world.read("rumination.query", {"kinds": ["fragments"]}), "fragments")) == 5
    big = world.read("rumination.query", {"kinds": ["fragments"], "limit": 20})
    assert len(items(big, "fragments")) == 20 and big["next_cursor"]


@pytest.mark.parametrize("args", [
    {"kinds": []}, {"kinds": ["dreams"]}, {"kinds": "fragments"}, {"kinds": ["fragments"] * 2},
    {"kinds": [1]}, {"limit": 0}, {"limit": 21}, {"limit": True}, {"limit": "3"}, {"limit": 1.5},
    {"cursor": ""}, {"cursor": "!!!"}, {"cursor": 7}, {"cursor": "e30"}, {"surprise": 1},
])
def test_malformed_arguments_are_refused(world, args):
    world.chain("X")
    counts = table_counts(world.db)
    with pytest.raises(ValueError, match="invalid_arguments"):
        world.read("rumination.query", args)
    assert table_counts(world.db) == counts


def test_foreign_or_mismatched_cursors_are_refused(world):
    from engines.rumination_read import MAX_ROW_ID, _cursor_scope

    for n in range(4):
        world.fragment(f"C{n}")
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    with pytest.raises(ValueError, match="invalid_arguments"):  # another kinds set
        world.read("rumination.query", {"kinds": ["tensions"], "cursor": out["next_cursor"]})

    def forge(payload):
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    own_scope = _cursor_scope(_INSTANCE_A, world.relation)
    for payload in ({"v": 2, "s": own_scope, "p": {"fragments": 1}},
                    {"v": 1, "p": {"fragments": 1}},
                    {"v": 1, "s": "0" * len(own_scope), "p": {"fragments": 1}},
                    {"v": 1, "s": "é" * len(own_scope), "p": {"fragments": 1}},
                    {"v": 1, "s": "café", "p": {"fragments": 1}},
                    {"v": 1, "s": own_scope[:-1] + "🚀", "p": {"fragments": 1}},
                    {"v": 1, "s": own_scope, "p": {"fragments": -1}},
                    {"v": 1, "s": own_scope, "p": {"fragments": MAX_ROW_ID + 1}},
                    {"v": 1, "s": own_scope, "p": {"fragments": 10 ** 30}},
                    {"v": 1, "s": own_scope, "p": {"fragments": "1"}},
                    {"v": 1, "s": own_scope, "p": {"fragments": True}},
                    {"v": 1, "s": own_scope, "p": {"fragments": 1, "tensions": 1}},
                    {"v": 1, "s": own_scope, "p": {"fragments": 1}, "extra": 1}, [1]):
        with pytest.raises(ValueError, match="invalid_arguments"):
            world.read("rumination.query", {"kinds": ["fragments"], "cursor": forge(payload)})
    # Non-ASCII scope tags must surface as invalid_arguments over tools/call, never TypeError.
    for bad_tag in ("é" * len(own_scope), "café", own_scope[:-1] + "🚀"):
        non_ascii_cursor = forge({"v": 1, "s": bad_tag, "p": {"fragments": 1}})
        reply = world.adapter.handle({
            "jsonrpc": "2.0", "id": 9, "method": "tools/call",
            "params": {"name": "rumination.query",
                       "arguments": {**world.claims, "kinds": ["fragments"],
                                     "cursor": non_ascii_cursor}}})
        assert reply["result"]["isError"] is True
        assert reply["result"]["error"]["code"] == "invalid_arguments"
    # Upper SQLite signed 64-bit bound is accepted cleanly without OverflowError.
    edge = forge({"v": 1, "s": own_scope, "p": {"fragments": MAX_ROW_ID}})
    assert len(items(world.read("rumination.query", {"kinds": ["fragments"], "limit": 1, "cursor": edge}),
                     "fragments")) == 1


def test_cursor_cannot_be_reused_across_relations_or_instances(world):
    for n in range(3):
        world.fragment(f"A{n}")
    world.fragment("CAROLS", relation=world.rel_carol, conversation=world.conv_carol, user="carol")
    world.fragment("OTHER_B", relation=world.rel_b, conversation=world.conv_b,
                   instance=_INSTANCE_B)
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    carol, claims = world.other_adapter("carol", world.rel_carol)
    with pytest.raises(ValueError, match="invalid_arguments"):
        carol.call("rumination.query", {**claims, "kinds": ["fragments"], "limit": 5,
                                        "cursor": out["next_cursor"]})
    other, other_claims = world.other_adapter("alice", world.rel_b, instance=_INSTANCE_B)
    with pytest.raises(ValueError, match="invalid_arguments"):
        other.call("rumination.query", {**other_claims, "kinds": ["fragments"], "limit": 5,
                                        "cursor": out["next_cursor"]})


# -- identity.read --------------------------------------------------------------------

def test_identity_read_serves_verified_rows_labelled_and_without_writes(world):
    core = world.core("SOU_PROFUNDO")
    selves = world.possible_self("EU_IDEAL")
    contradiction = world.contradiction("POLO_X", "POLO_Y")
    out = _no_writes(world, "identity.read")
    assert out["read_only"] is True and out["is_instruction"] is False
    assert out["epistemic_status"] == "reflective_elaboration" and "nunca instrucao" in out["label"]
    (c,) = out["core"]["items"]
    assert c["ref"] == f"identity_core#{core}" and c["content"] == "SOU_PROFUNDO"
    assert c["source_refs"] == [f"conversation#{world.conversation}"]
    assert out["possible_selves"]["items"][0]["ref"] == f"possible_self#{selves}"
    assert out["contradictions"]["items"][0]["ref"] == f"identity_contradiction#{contradiction}"
    for section in ("core", "possible_selves", "contradictions"):
        assert out[section]["state"] == "available"
        assert all(i["epistemic_status"] == "reflective_elaboration" for i in out[section]["items"])
    assert out["meta_reading"]["state"] == "absent"


def test_identity_read_empty_and_unprovable_rows_are_absent(world):
    assert _no_writes(world, "identity.read")["core"]["state"] == "empty"
    world.core("SEM_FONTE", refs=[])                          # nothing cited
    world.core("FONTE_ALHEIA", refs=[f"conversation#{world.conv_carol}"])
    world.core("MALFORMADA", refs=["conversation#abc", "x"])
    world.core("DE_OUTRA_RELACAO", relation=world.rel_carol, user="carol",
               refs=[f"conversation#{world.conv_carol}"])
    world.core("DE_OUTRA_INSTANCIA", relation=world.rel_b, instance=_INSTANCE_B,
               refs=[f"conversation#{world.conv_b}"])
    out = _no_writes(world, "identity.read")
    assert out["core"] == {"state": "empty", "items": [], "correction_withheld": 0,
                           "truncated": False}
    assert not any(t in blob(out) for t in ("SEM_FONTE", "FONTE_ALHEIA", "MALFORMADA",
                                           "DE_OUTRA"))


def test_identity_read_isolation_between_relations_and_instances(world):
    world.core("DA_ALICE")
    world.core("DA_CAROL", relation=world.rel_carol, user="carol",
               refs=[f"conversation#{world.conv_carol}"])
    world.core("DA_B", relation=world.rel_b, instance=_INSTANCE_B,
               refs=[f"conversation#{world.conv_b}"])
    carol, carol_claims = world.other_adapter("carol", world.rel_carol)
    other, other_claims = world.other_adapter("alice", world.rel_b, instance=_INSTANCE_B)
    mine = blob(world.read("identity.read"))
    theirs = blob(carol.call("identity.read", dict(carol_claims)))
    third = blob(other.call("identity.read", dict(other_claims)))
    assert "DA_ALICE" in mine and "DA_CAROL" not in mine and "DA_B" not in mine
    assert "DA_CAROL" in theirs and "DA_ALICE" not in theirs and "DA_B" not in theirs
    assert "DA_B" in third and "DA_ALICE" not in third and "DA_CAROL" not in third


def test_identity_dream_ancestor_is_opaque(world):
    world.core("COM_SONHO", refs=["dream#1"])
    dream = world.fragment("DREAM_FRAGMENT", kind="dream", conversation=0)
    world.core("VIA_FRAGMENTO", refs=[f"rumination_fragment#{dream}"])
    out = _no_writes(world, "identity.read")
    assert out["core"]["state"] == "empty" and out["core"]["correction_withheld"] == 0
    assert "COM_SONHO" not in blob(out) and "VIA_FRAGMENTO" not in blob(out)


def test_identity_bridge_contradiction_resolves_to_its_tension(world):
    fragment = world.fragment("F")
    tension = world.tension([fragment], "BR")
    own = world.contradiction("BR A", "BR B", refs=[f"rumination_fragment#{tension}"])
    other = world.contradiction("outro", "polo", refs=[f"rumination_fragment#{tension}"])
    out = _no_writes(world, "identity.read")
    shown = {i["id"]: i for i in out["contradictions"]["items"]}
    assert shown[own]["source_refs"] == [f"rumination_tension#{tension}"]
    assert other not in shown  # the poles do not match that tension


def test_identity_read_reports_truncation_past_scan_cap(world):
    from engines.identity_read import MAX_SCAN_ROWS

    # First MAX_SCAN_ROWS rows have higher certainty but unproven sources; valid item sits after cap.
    for n in range(MAX_SCAN_ROWS):
        world.core(f"HIDDEN_{n}", refs=[], certainty=0.95)
    world.core("VALID_AFTER_CAP", certainty=0.1)
    core = _no_writes(world, "identity.read", {"limit": 5})["core"]
    assert core["items"] == []
    assert core["truncated"] is True


def test_identity_read_limit_and_validation(world):
    for n in range(7):
        world.core(f"C{n}", certainty=0.5 + n / 20)
    assert len(world.read("identity.read")["core"]["items"]) == 5
    capped = world.read("identity.read", {"limit": 3})["core"]
    assert len(capped["items"]) == 3 and capped["truncated"] is True
    assert capped["items"][0]["content"] == "C6"            # most certain first
    for bad in (0, 21, True, "5", 2.5):
        with pytest.raises(ValueError, match="invalid_arguments"):
            world.read("identity.read", {"limit": bad})
    with pytest.raises(ValueError, match="invalid_arguments"):
        world.read("identity.read", {"kinds": ["core"]})


def test_meta_reading_is_withheld_unless_its_lineage_is_proven(world):
    world.db.conn.execute(
        "INSERT INTO agent_meta_consciousness (user_id, agent_instance, relation_id, cycle_id) "
        "VALUES ('alice',?,?,'cycle-x')", (_INSTANCE_A, world.relation))
    world.db.conn.commit()
    meta = _no_writes(world, "identity.read")["meta_reading"]
    assert meta == {"state": "withheld", "reason_code": "unverifiable_lineage"}


def test_identity_and_rumination_do_not_depend_on_proactivity(world, monkeypatch):
    world.chain("PRO")
    world.core("PRO_CORE")
    reference = (blob(world.read("identity.read")), blob(world.read("rumination.query")))
    for value in ("0", "1"):
        monkeypatch.setenv("PROACTIVE_ENABLED", value)
        monkeypatch.setenv("JUNGAGENT_PROACTIVITY", value)
        again = (blob(world.read("identity.read")), blob(world.read("rumination.query")))
        assert again == reference


def test_both_tools_are_advertised_over_json_rpc_with_closed_schemas(world):
    listed = world.adapter.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert len(tools) == 23
    for name in ("identity.read", "rumination.query"):
        assert tools[name]["inputSchema"]["additionalProperties"] is False
        assert tools[name]["description"]
    assert set(tools["rumination.query"]["inputSchema"]["properties"]) >= {
        "kinds", "limit", "cursor"}
    called = world.adapter.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "rumination.query", "arguments": dict(world.claims)}})
    assert called["result"].get("isError") is not True
    caps = world.adapter.call("capabilities")
    assert caps["identity_read_read_only"] is True and caps["rumination_query_read_only"] is True
