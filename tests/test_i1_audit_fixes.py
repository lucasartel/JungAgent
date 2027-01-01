"""I1 audit fixes: zero-write HTTP reads, opaque meta, dream-proof pages, replay and erase.

Offline, synthetic, $0. Each block maps to one audit group (1 writes, 2 isolation and
pagination, 3 retention/replay/erase, 4 cursor and window parity).
"""
import base64
import json

import pytest

from core.db.erase import erase_relation, verify_relation_erase
from engines import rumination_read
from engines.rumination_read import MAX_ROW_ID
from tests.i1_support import I1World, blob, items
from tests.m2_transport_identity_support import (
    _INSTANCE_A, _INSTANCE_B, _conversation, _db, _issued, _register)
from tests.test_a25_extro_experience_lineage import ECHO
from tests.test_conversation_compose import ComposeEngine
from tests.test_i1_retention_influence import TAG, _derived
from tests.test_i1_transports import _http
from tests.test_m3_http_mcp_routes import _load_routes


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    w.adapter.conversation_engine = ComposeEngine()
    return w


def _compose(world, key, **extra):
    return world.adapter.call("conversation.compose", {"user_input": "oi", "idempotency_key": key,
                                                         **extra})


# -- group 1: HTTP reads never write ---------------------------------------------------

def test_http_reads_write_nothing_even_with_a_pending_index(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    secret = _issued(db, "alice", relation)["secret"]
    routes.init_interiority_mcp_routes(db)  # the only place schema/index work is allowed
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")
    db.conn.execute("UPDATE interiority_index_state SET completed=0, last_experience_id=0")
    db.conn.commit()
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_index_state WHERE completed=0"
                           ).fetchone()[0] >= 1
    db.conn.execute("PRAGMA query_only=ON")  # a write of any kind now raises
    try:
        changes = db.conn.total_changes
        for number, name in enumerate(("identity.read", "rumination.query", "cycle.status",
                                       "cycle.retrieve"), start=10):
            reply = _http(routes, secret, number, "tools/call", {"name": name, "arguments": {}})
            assert reply["result"].get("isError") is not True, (name, reply)
            json.loads(reply["result"]["content"][0]["text"])
            assert db.conn.total_changes == changes, name
    finally:
        db.conn.execute("PRAGMA query_only=OFF")
    # Pending state is untouched: the read path never finishes the backfill.
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_index_state WHERE completed=0"
                           ).fetchone()[0] >= 1


def test_storage_is_prepared_once_at_startup_not_per_request(monkeypatch, tmp_path):
    routes = _load_routes(monkeypatch)
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    secret = _issued(db, "alice", relation)["secret"]
    routes.init_interiority_mcp_routes(db)
    monkeypatch.setenv("JUNGAGENT_VOICE_GENERATOR", "tests.test_m3_mcp_adapter:_generator")
    statements = []
    db.conn.set_trace_callback(statements.append)
    _http(routes, secret, 1, "tools/call", {"name": "cycle.status", "arguments": {}})
    db.conn.set_trace_callback(None)
    assert not [s for s in statements
                if s.lstrip().upper().startswith(("CREATE", "ALTER", "DROP", "INSERT", "UPDATE",
                                                  "DELETE", "REPLACE", "COMMIT"))]


# -- group 2: opacity, dream-proof pagination, window ----------------------------------

def test_hundred_dream_rows_in_front_do_not_hide_valid_rows_or_make_a_cursor(world):
    valid = [world.fragment(f"VALID{n}") for n in range(2)]
    for n in range(120):  # newer than the valid ones: they sit first in keyset order
        world.fragment(f"DREAM{n}", kind="dream", conversation=0)
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    page = items(out, "fragments")
    assert sorted(f["id"] for f in page) == sorted(valid)
    assert out["next_cursor"] is None and "DREAM" not in blob(out)


def test_full_page_with_hidden_rows_behind_has_no_cursor_and_with_valid_rows_has_one(world):
    for n in range(2):
        world.fragment(f"OLD{n}")
    for n in range(60):
        world.fragment(f"DREAM{n}", kind="dream", conversation=0)
    only = world.read("rumination.query", {"kinds": ["fragments"], "limit": 2})
    assert len(items(only, "fragments")) == 2 and only["next_cursor"] is None
    for n in range(3):
        world.fragment(f"MORE{n}")
    more = world.read("rumination.query", {"kinds": ["fragments"], "limit": 2})
    assert more["next_cursor"]
    rest = world.read("rumination.query", {"kinds": ["fragments"], "limit": 20,
                                           "cursor": more["next_cursor"]})
    seen = [f["id"] for f in items(more, "fragments") + items(rest, "fragments")]
    assert len(seen) == len(set(seen)) == 5 and "DREAM" not in blob(rest)


def test_dream_only_relation_is_empty_with_no_cursor(world):
    for n in range(30):
        world.fragment(f"DREAM{n}", kind="dream", conversation=0)
    out = world.read("rumination.query", {"kinds": ["fragments"]})
    assert items(out, "fragments") == [] and out["next_cursor"] is None
    assert out["kinds"]["fragments"]["state"] == "empty"


def _elsewhere(world):
    """A conversation of the participant that lives in another Relation.

    It exists and is the caller's, so the structural SQL filter lets rows built on
    it through; only the trace hides them. That is what exercises the scan ceiling.
    """
    if not hasattr(world, "_elsewhere_conv"):
        world._elsewhere_conv = _conversation(
            world.db, world.rel_carol, instance=_INSTANCE_A, user="alice")
    return world._elsewhere_conv


def test_hidden_rows_at_scan_limit_emit_no_cursor_and_bound_scan(world, monkeypatch):
    alone = blob(world.read("rumination.query", {"kinds": ["fragments"]}))
    for n in range(12):
        world.fragment(f"FOREIGN{n}", conversation=_elsewhere(world))
    calls = 0
    real_classify = rumination_read._classify

    def counting_classify(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_classify(*args, **kwargs)

    monkeypatch.setattr(rumination_read, "_classify", counting_classify)
    # Test both MAX_SCAN_ROWS < BATCH_ROWS (reproduces the reported case) and multi-batch.
    for batch_rows, cap in ((50, 5), (4, 8)):
        monkeypatch.setattr(rumination_read, "BATCH_ROWS", batch_rows)
        monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", cap)
        calls = 0
        out = world.read("rumination.query", {"kinds": ["fragments"]})
        assert blob(out) == alone
        assert out["next_cursor"] is None
        assert out["kinds"]["fragments"] == {
            "state": "empty", "items": [], "correction_withheld": 0}
        assert calls == cap


def test_visible_rows_before_hidden_limit_emit_no_cursor(world, monkeypatch):
    for n in range(10):
        world.fragment(f"FOREIGN{n}", conversation=_elsewhere(world))
    visible = [world.fragment(f"VISIBLE{n}") for n in range(2)]
    calls = 0
    real_classify = rumination_read._classify

    def counting_classify(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_classify(*args, **kwargs)

    monkeypatch.setattr(rumination_read, "_classify", counting_classify)
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 3)
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 6)
    for limit in (2, 5):  # both full page and partial page stop without leaking hidden rows
        calls = 0
        out = world.read("rumination.query", {"kinds": ["fragments"], "limit": limit})
        assert [f["id"] for f in items(out, "fragments")] == sorted(visible, reverse=True)
        assert out["next_cursor"] is None
        assert calls == 6


def test_visible_content_at_and_after_hidden_scan_limit(world, monkeypatch):
    older = world.fragment("OLDER_VISIBLE")
    for n in range(5):
        world.fragment(f"FOREIGN{n}", conversation=_elsewhere(world))
    calls = 0
    real_classify = rumination_read._classify

    def counting_classify(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_classify(*args, **kwargs)

    monkeypatch.setattr(rumination_read, "_classify", counting_classify)
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 3)

    # At limit (5 hidden + 1 visible = 6): visible row is reached within budget, no cursor.
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 6)
    at_limit = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert [f["id"] for f in items(at_limit, "fragments")] == [older]
    assert at_limit["next_cursor"] is None
    assert calls == 6

    # Past limit (5 hidden >= cap 5): scan stops at cap without leaking a cursor.
    calls = 0
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 5)
    past_limit = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert items(past_limit, "fragments") == []
    assert past_limit["kinds"]["fragments"]["state"] == "empty"
    assert past_limit["next_cursor"] is None
    assert calls == 5

    # Full page (limit=1) with visible content after hidden rows past the limit stops cleanly.
    newer = world.fragment("NEWER_VISIBLE")
    calls = 0
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 5)
    paged = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    assert [f["id"] for f in items(paged, "fragments")] == [newer]
    assert paged["next_cursor"] is None
    assert calls == 5

    # Same layout with cap big enough to see the next visible row (1 + 5 + 1 = 7) paginates.
    calls = 0
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 7)
    first = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    assert [f["id"] for f in items(first, "fragments")] == [newer]
    assert first["next_cursor"] is not None
    assert calls == 7
    calls = 0
    second = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1,
                                              "cursor": first["next_cursor"]})
    assert [f["id"] for f in items(second, "fragments")] == [older]
    assert second["next_cursor"] is None
    assert calls == 6


def test_signals_stay_outside_items_and_never_shrink_the_default_window(world):
    _derived(world)
    out = world.read("context.retrieve")
    assert not any(i["item_kind"].endswith("_signal") for i in out["items"])
    assert out["reflective_context"]["is_instruction"] is False
    assert out["reflective_context"]["items"]


def test_out_of_personal_scope_counts_sibling_relations_but_not_other_instances(world):
    """Same-instance sibling Relations stay visible in the aggregate (M1/M3 contract); a legacy
    NULL-instance row stamped with another instance's Relation is not counted."""
    def gap(relation, instance, user="alice"):
        world.db.conn.execute(
            "INSERT INTO knowledge_gaps (user_id, agent_instance, origin_relation_id, topic,"
            " the_gap, source_kind, question_state) VALUES (?, ?, ?, 't', 'g', 'conversation',"
            " 'active')", (user, instance, relation))
        world.db.conn.commit()
    before = world.read("context.retrieve")["out_of_personal_scope"].get("knowledge_gaps", 0)
    gap(world.rel_b, None)  # legacy row, Relation belongs to ANOTHER instance
    assert world.read("context.retrieve")["out_of_personal_scope"].get("knowledge_gaps", 0) == before
    gap(world.rel_carol, None, user="alice")  # legacy row, sibling Relation, same instance
    assert world.read("context.retrieve")["out_of_personal_scope"]["knowledge_gaps"] == before + 1
    gap(world.rel_b, _INSTANCE_B)
    assert world.read("context.retrieve")["out_of_personal_scope"]["knowledge_gaps"] == before + 1


# -- group 3: replay, revocation, erase ------------------------------------------------

@pytest.mark.parametrize("action", ["correction", "retraction"])
def test_replay_after_a_new_hold_withholds_every_derived_block(world, action):
    eid, *_ = _derived(world)
    first = _compose(world, "k-r")
    assert first["identity_block"] and first["memory_dossier"] and first["thesis"]
    assert not first.get("retention_withheld")
    assert _compose(world, "k-r")["identity_block"] == first["identity_block"]  # no hold: as stored
    world.correct(eid, action)
    replay = _compose(world, "k-r")  # same key: served from the stored package
    assert replay["retention_withheld"] is True and "retention_withheld" in replay["warnings"]
    assert replay["identity_block"] == "" and replay["memory_dossier"] == ""
    assert replay["thesis"] == "" and replay["antithesis"] == {}
    assert replay["sizes"]["identity_block_chars"] == 0
    assert "_retention" not in replay and ECHO not in blob(replay) and TAG not in blob(replay)


def test_replay_after_consent_revocation_is_refused_and_after_erase_too(world):
    world.core("GONE_CORE")
    _compose(world, "k-g")
    world.db.conn.execute("UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?",
                          (world.relation,))
    world.db.conn.commit()
    with pytest.raises(ValueError, match="relation_not_eligible"):
        _compose(world, "k-g")
    world.db.conn.execute("UPDATE agent_relations SET consent_status='granted' WHERE relation_id=?",
                          (world.relation,))
    world.db.conn.commit()
    erase_relation(world.db.conn, world.relation)
    with pytest.raises(ValueError):
        _compose(world, "k-g")


def _text_dump(conn):
    found = []
    for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        for row in conn.execute(f"SELECT * FROM {table}"):
            for value in row:
                if isinstance(value, (str, bytes)):
                    found.append((table, value if isinstance(value, str) else value.decode("utf-8",
                                                                                           "ignore")))
    return found


def test_erase_relation_leaves_no_identity_text_in_sqlite(world):
    markers = ("ID_CORE_TXT", "ID_SELF_TXT", "ID_POLE_A_TXT", "ID_POLE_B_TXT")
    world.core(markers[0])
    world.possible_self(markers[1])
    world.contradiction(markers[2], markers[3])
    world.chain("KEEP_CAROL", relation=world.rel_carol, conversation=world.conv_carol, user="carol")
    world.core("CAROL_CORE", relation=world.rel_carol, user="carol")
    assert verify_relation_erase(world.db.conn, world.relation) != {}  # the check can fail
    erase_relation(world.db.conn, world.relation)
    assert verify_relation_erase(world.db.conn, world.relation) == {}
    left = [t for t, text in _text_dump(world.db.conn) if any(m in text for m in markers)]
    assert left == []
    assert any("CAROL_CORE" in text for _, text in _text_dump(world.db.conn))


# -- group 4: cursor contract ----------------------------------------------------------

def _forge(payload):
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def test_cursor_never_leaks_overflow_and_is_bound_to_the_scope(world):
    for n in range(3):
        world.fragment(f"A{n}")
    good = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})["next_cursor"]
    raw = json.loads(base64.urlsafe_b64decode(good + "=" * (-len(good) % 4)))
    for value in (2 ** 63, 2 ** 64, 10 ** 40, -1):
        forged = _forge({**raw, "p": {"fragments": value}})
        with pytest.raises(ValueError, match="invalid_arguments"):
            world.read("rumination.query", {"kinds": ["fragments"], "cursor": forged})
    assert MAX_ROW_ID == 2 ** 63 - 1
    edge = _forge({**raw, "p": {"fragments": MAX_ROW_ID}})
    assert world.read("rumination.query", {"kinds": ["fragments"], "cursor": edge})
    with pytest.raises(ValueError, match="invalid_arguments"):
        world.read("rumination.query", {"kinds": ["fragments"], "cursor": _forge(
            {**raw, "s": "0" * 16})})  # a tag from some other scope
    # the same cursor in another instance for the same participant is refused too
    other, claims = world.other_adapter("alice", world.rel_b, instance=_INSTANCE_B)
    with pytest.raises(ValueError, match="invalid_arguments"):
        other.call("rumination.query", {**claims, "kinds": ["fragments"], "cursor": good})
    deep_json = '{"p":' + '{"x":' * 5000 + '{}' + '}' * 5000 + '}'
    with pytest.raises(ValueError, match="invalid_arguments"):
        world.read("rumination.query", {"cursor": base64.urlsafe_b64encode(
            deep_json.encode()).decode().rstrip("=")})


def test_non_ascii_or_oversized_scope_tags_are_invalid_arguments_over_tools_call(world):
    for n in range(3):
        world.fragment(f"N{n}")
    good = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})["next_cursor"]
    raw = json.loads(base64.urlsafe_b64decode(good + "=" * (-len(good) % 4)))
    for tag in ("é" * 16, "café", raw["s"][:-1] + "🚀", "x" * 5000):
        reply = world.adapter.handle({
            "jsonrpc": "2.0", "id": 9, "method": "tools/call",
            "params": {"name": "rumination.query", "arguments": {
                **world.claims, "kinds": ["fragments"], "cursor": _forge({**raw, "s": tag})}}})
        assert reply["result"]["isError"] is True
        assert reply["result"]["error"]["code"] == "invalid_arguments"
