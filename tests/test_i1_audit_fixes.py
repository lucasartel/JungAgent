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


def _unproven_experience_fragment(world, text, *, experience_id=999999):
    """Experience fragment: nonexistent id is SQL-filtered; dream-backed id passes SQL."""
    cur = world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_table,source_id,source_conversation_id,emotional_weight) "
        "VALUES ('alice',?,?,'thought',?,'experience','interiority_experiences',?,NULL,0.7)",
        (_INSTANCE_A, world.relation, text, experience_id))
    world.db.conn.commit()
    return cur.lastrowid


def _hidden_dream_backed_experience(world):
    """Own-scope experience row whose source_refs point to a dream (hidden by _classify)."""
    cur = world.db.conn.execute(
        "INSERT INTO interiority_experiences (agent_instance,user_id,origin_relation_id,"
        "origin_class,idempotency_key,content,source_refs_json,anchor_support_json,"
        "lifecycle_state,pending_review,version,created_at,updated_at) "
        "VALUES (?,'alice',?,'relation_private','dream-exp','DREAM_EXP','[\"dream#1\"]','{}',"
        "'admitted',0,1,'2026-12-31T00:00:00Z','2026-12-31T00:00:00Z')",
        (_INSTANCE_A, world.relation))
    world.db.conn.commit()
    return cur.lastrowid


def _decode_cursor_positions(cursor):
    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    return json.loads(raw.decode("utf-8"))["p"]


def test_hidden_rows_at_scan_limit_emit_no_cursor_and_bound_scan(world, monkeypatch):
    alone = blob(world.read("rumination.query", {"kinds": ["fragments"]}))
    for n in range(12):
        world.fragment(f"FOREIGN{n}", conversation=world.conv_carol)
    for n in range(12):
        world.fragment(f"ELSEWHERE{n}", conversation=_elsewhere(world))
    for n in range(12):
        _unproven_experience_fragment(world, f"MISSING_EXP{n}")
    calls = 0
    real_classify = rumination_read._classify

    def counting_classify(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_classify(*args, **kwargs)

    monkeypatch.setattr(rumination_read, "_classify", counting_classify)
    # Foreign-conversation, sibling-Relation, and missing-experience fragments are
    # excluded in SQL: zero trace cost, no cursor, identical to an empty Relation.
    for batch_rows, cap in ((50, 5), (4, 8)):
        monkeypatch.setattr(rumination_read, "BATCH_ROWS", batch_rows)
        monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", cap)
        calls = 0
        out = world.read("rumination.query", {"kinds": ["fragments"]})
        assert blob(out) == alone
        assert out["next_cursor"] is None
        assert out["kinds"]["fragments"] == {
            "state": "empty", "items": [], "correction_withheld": 0}
        assert calls == 0


def test_visible_rows_before_hidden_limit_emit_no_cursor(world, monkeypatch):
    for n in range(10):
        world.fragment(f"FOREIGN{n}", conversation=world.conv_carol)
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
    for limit in (2, 5):
        calls = 0
        out = world.read("rumination.query", {"kinds": ["fragments"], "limit": limit})
        assert [f["id"] for f in items(out, "fragments")] == sorted(visible, reverse=True)
        assert out["next_cursor"] is None
        # Two rows judged by the scan (hidden rows are skipped in SQL), then each
        # served row once more in the final guarded section.
        assert calls == 2 + len(visible)


def test_visible_content_at_and_after_hidden_scan_limit(world, monkeypatch):
    # Baseline with no hidden rows at all.
    empty_baseline = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert empty_baseline["next_cursor"] is None
    assert empty_baseline["kinds"]["fragments"]["state"] == "empty"

    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 3)
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 5)

    # Natural keyset order: older < hidden block (> MAX_SCAN_ROWS) < newer.
    older = world.fragment("OLDER_VISIBLE")
    dream_exp = _hidden_dream_backed_experience(world)
    hidden_ids = [_unproven_experience_fragment(world, f"HIDDEN_EXP{n}", experience_id=dream_exp)
                  for n in range(12)]
    for n in range(5):
        world.fragment(f"FOREIGN{n}", conversation=world.conv_carol)
    newer = world.fragment("NEWER_VISIBLE")
    assert older < min(hidden_ids) < max(hidden_ids) < newer
    # Fixed timestamps: the rows recreated below must compare equal to these, so
    # nothing here may depend on the clock (a second boundary used to flake it).
    for number, stamp in ((older, "2026-12-30 10:00:00"), (newer, "2026-12-31 10:00:00")):
        world.db.conn.execute("UPDATE rumination_fragments SET created_at=? WHERE id=?",
                              (stamp, number))
    world.db.conn.commit()
    stamps = {older: "2026-12-30 10:00:00", newer: "2026-12-31 10:00:00"}

    locks = 0
    real_lock = rumination_read.db_lock

    def counting_lock(db):
        nonlocal locks
        locks += 1
        return real_lock(db)

    monkeypatch.setattr(rumination_read, "db_lock", counting_lock)

    # Newer visible + hidden block (> MAX_SCAN_ROWS) + older visible.
    p1_hidden = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    assert [f["id"] for f in items(p1_hidden, "fragments")] == [newer]
    assert p1_hidden["next_cursor"] is not None
    cursor_pos = _decode_cursor_positions(p1_hidden["next_cursor"])["fragments"]
    assert cursor_pos == newer and cursor_pos not in hidden_ids
    assert locks >= 5  # db_lock acquired per bounded batch (released between batches)
    p2_hidden = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1,
                                                "cursor": p1_hidden["next_cursor"]})
    assert [f["id"] for f in items(p2_hidden, "fragments")] == [older]
    assert p2_hidden["next_cursor"] is None
    full_hidden = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert "HIDDEN_EXP" not in blob(full_hidden) and "FOREIGN" not in blob(full_hidden)

    # Only the older visible row behind the hidden block: still reachable, no cursor.
    world.db.conn.execute("DELETE FROM rumination_fragments WHERE id=?", (newer,))
    world.db.conn.commit()
    older_with_hidden = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert [f["id"] for f in items(older_with_hidden, "fragments")] == [older]
    assert older_with_hidden["next_cursor"] is None

    # Only SQL-passing hidden rows (> MAX_SCAN_ROWS): empty page, NO cursor,
    # identical to the empty baseline.
    world.db.conn.execute("DELETE FROM rumination_fragments WHERE id=?", (older,))
    world.db.conn.commit()
    hidden_only = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert blob(hidden_only) == blob(empty_baseline)
    assert hidden_only["next_cursor"] is None
    assert "HIDDEN_EXP" not in blob(hidden_only) and "FOREIGN" not in blob(hidden_only)

    # Recreate only the visible rows with the same ids (no hidden rows) and compare.
    world.db.conn.execute("DELETE FROM rumination_fragments")
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (id,user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id,emotional_weight,created_at) "
        "VALUES (?,'alice',?,?,'thought','OLDER_VISIBLE','conversation',?,0.7,?)",
        (older, _INSTANCE_A, world.relation, world.conversation, stamps[older]))
    world.db.conn.commit()
    assert blob(older_with_hidden) == blob(
        world.read("rumination.query", {"kinds": ["fragments"], "limit": 5}))
    world.db.conn.execute(
        "INSERT INTO rumination_fragments (id,user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_conversation_id,emotional_weight,created_at) "
        "VALUES (?,'alice',?,?,'thought','NEWER_VISIBLE','conversation',?,0.7,?)",
        (newer, _INSTANCE_A, world.relation, world.conversation, stamps[newer]))
    world.db.conn.commit()
    p1_clean = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1})
    p2_clean = world.read("rumination.query", {"kinds": ["fragments"], "limit": 1,
                                               "cursor": p1_clean["next_cursor"]})
    full_clean = world.read("rumination.query", {"kinds": ["fragments"], "limit": 5})
    assert blob(p1_hidden) == blob(p1_clean)
    assert blob(p2_hidden) == blob(p2_clean)
    assert blob(full_hidden) == blob(full_clean)


def test_hidden_tensions_and_insights_past_scan_limit_match_clean_pages(world, monkeypatch):
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 3)
    monkeypatch.setattr(rumination_read, "MAX_SCAN_ROWS", 5)

    clean_empty = world.read("rumination.query", {"kinds": ["tensions", "insights"], "limit": 5})
    assert clean_empty["next_cursor"] is None

    # Visible older chain created first so it sits strictly behind the hidden block.
    vf = world.fragment("VIS_F")
    vt = world.tension([vf], "VIS_T")
    vi = world.insight(vt, "VIS_I")
    clean_older = world.read("rumination.query", {"kinds": ["tensions", "insights"], "limit": 5})
    assert [t["id"] for t in items(clean_older, "tensions")] == [vt]
    assert [i["id"] for i in items(clean_older, "insights")] == [vi]
    assert clean_older["next_cursor"] is None

    dream = world.fragment("DREAM_ROOT", kind="dream", conversation=0)
    hidden_tensions = [world.tension([dream], f"HT{n}") for n in range(10)]
    hidden_insights = [world.insight(t, f"HI{n}") for n, t in enumerate(hidden_tensions)]
    assert vt < min(hidden_tensions) and vi < min(hidden_insights)

    with_hidden_older = world.read(
        "rumination.query", {"kinds": ["tensions", "insights"], "limit": 5})
    assert blob(with_hidden_older) == blob(clean_older)
    assert with_hidden_older["next_cursor"] is None
    assert "HT" not in blob(with_hidden_older) and "HI" not in blob(with_hidden_older)

    # Remove the visible rows so only hidden rows (> MAX_SCAN_ROWS) remain.
    world.db.conn.execute("DELETE FROM rumination_insights WHERE id=?", (vi,))
    world.db.conn.execute("DELETE FROM rumination_tensions WHERE id=?", (vt,))
    world.db.conn.commit()
    with_hidden_empty = world.read(
        "rumination.query", {"kinds": ["tensions", "insights"], "limit": 5})
    assert blob(with_hidden_empty) == blob(clean_empty)
    assert with_hidden_empty["next_cursor"] is None
    assert hidden_insights and hidden_tensions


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
