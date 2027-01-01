"""I2: ``dream.query`` (opt-in, read-only, strictly the caller's own Relation).

Offline, synthetic, $0. Every call is checked to leave every table untouched.
"""
import base64
import json

import pytest

from tests.i1_support import blob, table_counts
from tests.i2_support import I2World
from tests.m2_transport_identity_support import _INSTANCE_A, _INSTANCE_B


@pytest.fixture
def world(tmp_path, monkeypatch):
    return I2World(tmp_path, monkeypatch)


def _read(world, args=None, **kwargs):
    changes = world.db.conn.total_changes
    before = table_counts(world.db)
    out = world.dream_query(args, **kwargs)
    assert world.db.conn.total_changes == changes and table_counts(world.db) == before
    return out


def test_switch_defaults_to_off_and_answers_disabled_without_leaks(world):
    world.dream("SECRETO")
    world.enable(False)
    out = _read(world)
    assert out["enabled"] is False and out["state"] == "disabled"
    assert out["items"] == [] and out["next_cursor"] is None
    assert out["read_only"] is True and out["authorizes_action"] is False
    assert "SECRETO" not in blob(out) and "dream#" not in blob(out)
    # an instance that has no row at all reads as off, too
    assert _read(world)["state"] == "disabled"


def test_enabled_lists_only_own_verified_dreams_with_label_and_provenance(world):
    dream = world.dream("PROPRIO")
    world.enable()
    out = _read(world)
    assert out["enabled"] is True and out["state"] == "available"
    (item,) = out["items"]
    assert item["ref"] == f"dream#{dream}" and item["kind"] == "dream"
    assert item["epistemic_status"] == "symbolic_dream" and item["is_instruction"] is False
    assert item["source_refs"] == [f"conversation#{world.conversation}"]
    assert item["dream_content"] == "PROPRIO_CONTENT" and item["symbolic_theme"] == "PROPRIO_THEME"
    for hidden in ("status", "image_url", "delivered_at"):
        assert hidden not in item
    assert out["next_cursor"] is None


def test_two_relations_two_instances_and_null_scope_never_leak(world):
    world.dream("ALICE")
    world.dream("CAROL", relation=world.rel_carol, user="carol",
                refs=[f"conversation#{world.conv_carol}"])
    world.dream("OUTRAINST", relation=world.rel_b, instance=_INSTANCE_B,
                refs=[f"conversation#{world.conv_b}"])
    world.dream("SEMESCOPO", null_scope=True)
    world.dream("LEGADO", ownership="legacy_unscoped", origin="legacy_unscoped")
    world.dream("OUTROUSER", user="mallory")
    world.enable()
    world.enable(instance=_INSTANCE_B)
    carol, carol_claims = world.other_adapter("carol", world.rel_carol)
    other, other_claims = world.other_adapter("alice", world.rel_b, instance=_INSTANCE_B)
    mine = blob(_read(world))
    assert "ALICE_" in mine
    for foreign in ("CAROL", "OUTRAINST", "SEMESCOPO", "LEGADO", "OUTROUSER"):
        assert foreign not in mine
    # carol's Relation sees only her dream (the instance switch is on for her instance)
    theirs = blob(carol.call("dream.query", dict(carol_claims)))
    assert "CAROL_" in theirs and "ALICE" not in theirs and "OUTRAINST" not in theirs
    third = blob(other.call("dream.query", dict(other_claims)))
    assert "OUTRAINST_" in third and "ALICE" not in third and "CAROL" not in third


def test_switch_is_per_instance(world):
    world.dream("ALICE")
    world.enable(True, instance=_INSTANCE_B)   # the OTHER instance opts in
    assert _read(world)["state"] == "disabled"


def test_dream_without_verifiable_sources_is_absent(world):
    world.dream("SEMFONTE", refs=[])
    world.dream("FONTEFALSA", refs=["conversation#99999"])
    world.dream("FONTEALHEIA", refs=[f"conversation#{world.conv_carol}"])
    world.enable()
    out = _read(world)
    assert out["items"] == [] and "SEM" not in blob(out) and "FONTE" not in blob(out)


def test_pagination_cursor_is_bound_opaque_and_never_on_an_empty_page(world):
    ids = [world.dream(f"D{n}") for n in range(5)]
    world.enable()
    first = _read(world, {"limit": 2})
    assert [i["id"] for i in first["items"]] == ids[::-1][:2] and first["next_cursor"]
    second = _read(world, {"limit": 2, "cursor": first["next_cursor"]})
    assert [i["id"] for i in second["items"]] == ids[::-1][2:4]
    last = _read(world, {"limit": 2, "cursor": second["next_cursor"]})
    assert [i["id"] for i in last["items"]] == ids[:1] and last["next_cursor"] is None
    # the cursor belongs to the scope that got it
    carol, carol_claims = world.other_adapter("carol", world.rel_carol)
    with pytest.raises(ValueError, match="invalid_arguments"):
        carol.call("dream.query", {**carol_claims, "cursor": first["next_cursor"]})
    # nothing hidden in the cursor, and a forged/out-of-range one is refused
    decoded = base64.urlsafe_b64decode(first["next_cursor"] + "==").decode()
    assert "D" not in decoded
    for bad in ("x", "!!!", base64.urlsafe_b64encode(b'{"v":1,"s":"x","p":-1}').decode(),
                base64.urlsafe_b64encode(json.dumps(
                    {"v": 1, "s": "x", "p": 2 ** 70}).encode()).decode(), 5, ""):
        with pytest.raises(ValueError, match="invalid_arguments"):
            world.dream_query({"cursor": bad})
    for bad in (0, 21, True, "3", -1):
        with pytest.raises(ValueError, match="invalid_arguments"):
            world.dream_query({"limit": bad})


def test_disabled_response_has_no_cursor_even_when_one_is_sent(world):
    world.dream("A")
    world.enable()
    cursor = None
    world.dream("B")
    cursor = _read(world, {"limit": 1})["next_cursor"]
    world.enable(False)
    out = _read(world, {"cursor": cursor})
    assert out["state"] == "disabled" and out["next_cursor"] is None and out["items"] == []


def test_switch_turned_off_mid_scan_fails_closed(world, monkeypatch):
    world.dream("A")
    world.dream("B")
    world.enable()
    from engines import dream_read
    real = dream_read._page
    calls = {"n": 0}

    def flip(*args, **kwargs):
        calls["n"] += 1
        result = real(*args, **kwargs)
        world.enable(False)                      # the admin switches it off mid-read
        return result
    monkeypatch.setattr(dream_read, "_page", flip)
    out = world.dream_query()
    assert out["state"] == "disabled" and out["items"] == [] and out["next_cursor"] is None
    assert "_CONTENT" not in blob(out)


def test_correction_of_the_source_holds_the_dream_and_only_counts_it(world):
    eid = world.admit()
    dream = world.dream("CORRIGIDO", refs=[f"experience#{eid}"])
    world.dream("LIVRE")
    world.enable()
    assert {i["id"] for i in _read(world)["items"]} == {dream, dream + 1}
    world.correct(eid, "retraction")
    out = _read(world)
    assert [i["symbolic_theme"] for i in out["items"]] == ["LIVRE_THEME"]
    assert out["correction_withheld"] == 1 and "CORRIGIDO" not in blob(out)


def test_consent_revocation_and_erase_relation_end_the_reading(world):
    from core.db.erase import erase_relation, verify_relation_erase
    dream = world.dream("APAGAR")
    world.enable()
    assert len(_read(world)["items"]) == 1
    erase_relation(world.db.conn, world.relation)
    assert verify_relation_erase(world.db.conn, world.relation) == {}
    row = world.db.conn.execute("SELECT * FROM agent_dreams WHERE id=?", (dream,)).fetchone()
    assert row is not None and "APAGAR" not in json.dumps(dict(row))
    with pytest.raises(ValueError):           # the Relation is no longer eligible
        world.dream_query()


def test_old_visible_dream_is_reachable_past_bounded_retained_pages(world, monkeypatch):
    """I2 item 3: retained rows are bounded per page and never block older dreams."""
    from engines import dream_read

    monkeypatch.setattr(dream_read, "MAX_RETAINED_IDS", 5)
    old_dream = world.dream("ANTIGO")
    eid = world.admit()
    for n in range(12):
        world.dream(f"RET{n}", refs=[f"experience#{eid}"])
    world.correct(eid, "retraction")
    world.enable()

    checked_under_lock = []
    real_is_current = dream_read._is_current

    def spy_is_current(db, page, scope):
        total = len(page["items"]) + len(page["retained_ids"]) + (
            1 if page["probe_id"] is not None else 0)
        checked_under_lock.append(total)
        return real_is_current(db, page, scope)

    monkeypatch.setattr(dream_read, "_is_current", spy_is_current)

    # The cap bounds what is tracked and re-proven, never the search: the older
    # readable dream is reached in the same page, with no cursor on an empty or
    # retained-only position.
    out = _read(world, {"limit": 2})
    assert [item["id"] for item in out["items"]] == [old_dream]
    assert out["correction_withheld"] == 5  # tracked up to MAX_RETAINED_IDS (12 exist)
    assert out["next_cursor"] is None
    assert all(count <= 2 + 5 + 1 for count in checked_under_lock)


def test_101_retained_dreams_before_one_readable_dream_yield_it_without_a_cursor(world):
    """Review I2 (final): the retained cap never ends the hunt for a readable dream."""
    from engines import dream_read

    assert dream_read.MAX_RETAINED_IDS == 100
    readable = world.dream("LEGIVEL")
    eid = world.admit()
    retained = [world.dream(f"RET{n}", refs=[f"experience#{eid}"]) for n in range(101)]
    world.correct(eid, "retraction")
    world.enable()

    out = _read(world, {"limit": 5})
    assert [item["id"] for item in out["items"]] == [readable]
    assert out["correction_withheld"] == 100
    assert out["next_cursor"] is None
    assert not any(f"dream#{n}" in json.dumps(out) for n in retained)


def test_retained_only_page_never_carries_a_cursor_and_a_cursor_sits_on_a_visible_item(world):
    """Review I2 (final): cursor only from the last disclosed visible dream, with another one behind."""
    first = world.dream("V1")
    eid = world.admit()
    retained = [world.dream(f"RET{n}", refs=[f"experience#{eid}"]) for n in range(101)]
    second = world.dream("V2")
    world.correct(eid, "retraction")
    world.enable()

    page = _read(world, {"limit": 1})
    assert [item["id"] for item in page["items"]] == [second]
    assert page["next_cursor"] is not None
    nxt = _read(world, {"limit": 1, "cursor": page["next_cursor"]})
    assert [item["id"] for item in nxt["items"]] == [first]
    assert nxt["next_cursor"] is None
    raw = page["next_cursor"]
    position = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))["p"]
    decoded = position
    assert decoded == second and decoded not in retained


def test_retained_cap_with_only_hidden_rows_below_emits_no_cursor(world, monkeypatch):
    """I2 item 3: hidden rows below a full retained page never leak via cursor."""
    from engines import dream_read

    monkeypatch.setattr(dream_read, "MAX_RETAINED_IDS", 5)
    for n in range(5):
        world.dream(f"HID{n}", refs=["conversation#99999"])
    eid = world.admit()
    for n in range(5):
        world.dream(f"RET{n}", refs=[f"experience#{eid}"])
    world.correct(eid, "retraction")
    world.enable()

    out = _read(world, {"limit": 2})
    assert out["state"] == "retained"
    assert out["correction_withheld"] == 5
    assert out["next_cursor"] is None


def test_old_visible_dream_is_reachable_past_20k_hidden_rows(world):
    """I2 item 3: >20k hidden dreams never make an older visible dream unreachable."""
    old_dream = world.dream("ANTIGO_20K")
    world.db.conn.executemany(
        "INSERT INTO agent_dreams (user_id,agent_instance,ownership_class,origin_class,"
        "origin_relation_id,origin_participant_user_id,source_refs_json,provenance_json,"
        "dream_content,symbolic_theme,extracted_insight,status) "
        "VALUES ('alice',?,'relation_private','relation_private',?,'alice',"
        "'[\"conversation#99999\"]','{}','H','H','H','pending')",
        [(_INSTANCE_A, world.relation)] * 20050,
    )
    world.db.conn.commit()
    world.enable()

    out = _read(world, {"limit": 5})
    assert out["state"] == "available"
    assert [i["id"] for i in out["items"]] == [old_dream]
    assert out["next_cursor"] is None


def test_concurrent_purge_or_erase_mid_scan_restarts_or_fails_closed(world, monkeypatch):
    """I2 item 3: deleting a retained/probe dream or erasing mid-scan never serves stale data."""
    from engines import dream_read
    from core.db.erase import erase_relation

    world.dream("OLD")
    eid = world.admit()
    retained = world.dream("RET", refs=[f"experience#{eid}"])
    world.correct(eid, "retraction")
    world.enable()

    real_page = dream_read._page
    calls = {"n": 0}

    def purge_retained(*args, **kwargs):
        result = real_page(*args, **kwargs)
        calls["n"] += 1
        world.db.conn.execute("DELETE FROM agent_dreams WHERE id=?", (retained,))
        world.db.conn.commit()
        return result

    monkeypatch.setattr(dream_read, "_page", purge_retained)
    out = world.dream_query({"limit": 5})
    assert calls["n"] >= 2
    assert out["correction_withheld"] == 0 and [i["symbolic_theme"] for i in out["items"]] == ["OLD_THEME"]

    # Repeated contention fails closed with DreamReadContended.
    def always_contend(*args, **kwargs):
        result = real_page(*args, **kwargs)
        if result is not None and result["items"]:
            world.db.conn.execute(
                "UPDATE agent_dreams SET symbolic_theme=? WHERE id=?",
                (f"T_{time.monotonic_ns()}", result["items"][0]["id"]))
            world.db.conn.commit()
        return result

    import time
    monkeypatch.setattr(dream_read, "_page", always_contend)
    with pytest.raises(dream_read.DreamReadContended):
        world.dream_query({"limit": 5})

    # Concurrent erase_relation fails closed: adapter's confirm() refuses the
    # revoked credential, and direct dream_query() returns an empty response.
    def erase_mid_scan(*args, **kwargs):
        result = real_page(*args, **kwargs)
        erase_relation(world.db.conn, world.relation)
        return result

    monkeypatch.setattr(dream_read, "_page", erase_mid_scan)
    with pytest.raises(ValueError, match="transport_identity_unproven"):
        world.dream_query({"limit": 5})
    erased = dream_read.dream_query(
        world.db, agent_instance=_INSTANCE_A, relation_id=world.relation,
        participant_user_id="alice", limit=5)
    assert erased["state"] == "empty" and erased["items"] == [] and erased["next_cursor"] is None


def test_verified_latest_pending_dream_caps_total_scanned_rows(world, monkeypatch):
    """I2 item 1: verified_latest_pending_dream stops at MAX_SCAN_ROWS over hidden rows."""
    from engines import dream_read

    monkeypatch.setattr(dream_read, "MAX_SCAN_ROWS", 10)
    monkeypatch.setattr(dream_read, "BATCH_ROWS", 4)
    old_dream = world.dream("VALIDO_ANTIGO")
    for n in range(15):
        world.dream(f"OCULTO_{n}", refs=["conversation#99999"])
    world.db.conn.execute(
        "UPDATE agent_dreams SET created_at=datetime('now', '-10 minutes') WHERE id=?",
        (old_dream,))
    world.db.conn.commit()
    world.enable()

    checked = []
    real_verify = dream_read.verify_owned_pending_dream

    def spy_verify(*args, **kwargs):
        checked.append(args[1])
        return real_verify(*args, **kwargs)

    monkeypatch.setattr(dream_read, "verify_owned_pending_dream", spy_verify)
    out = dream_read.verified_latest_pending_dream(
        world.db,
        agent_instance=_INSTANCE_A,
        relation_id=world.relation,
        participant_user_id="alice",
        require_switch=True,
    )
    assert out is None
    assert len(checked) == 10


def test_pending_dream_releases_db_lock_between_batches_and_allows_concurrent_progress(
    world, monkeypatch
):
    """I2: dream_delivery.pending_dream releases db_lock between scan batches."""
    import contextlib
    import threading

    from core.db import db_lock as lock_module
    from core.db.db_lock import db_lock
    from engines import dream_delivery, dream_read

    monkeypatch.setattr(dream_read, "BATCH_ROWS", 2)
    valid_id = world.dream("VALIDO_NO_LOTE_3")
    world.db.conn.execute(
        "UPDATE agent_dreams SET created_at=datetime('now', '-10 minutes') WHERE id=?",
        (valid_id,),
    )
    for n in range(4):
        hidden_id = world.dream(f"OCULTO_{n}", refs=["conversation#99999"])
        world.db.conn.execute(
            "UPDATE agent_dreams SET created_at=datetime('now', ?) WHERE id=?",
            (f"-{n + 1} minutes", hidden_id),
        )
    world.db.conn.commit()
    world.enable()

    real_lock = dream_read.db_lock
    held_before_batch = []
    writer_ran = threading.Event()
    writer_error = []

    def concurrent_write():
        try:
            with db_lock(world.db):
                world.db.conn.execute(
                    "UPDATE agent_dreams SET symbolic_theme='UPDATED_MID_SCAN' "
                    "WHERE id=-1"
                )
                world.db.conn.commit()
                writer_ran.set()
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            writer_error.append(exc)

    @contextlib.contextmanager
    def observing_lock(db):
        held_before_batch.append(bool(getattr(lock_module._local, "held", [])))
        if len(held_before_batch) == 2:
            t = threading.Thread(target=concurrent_write)
            t.start()
            t.join(timeout=5.0)
            assert not t.is_alive(), "concurrent operation blocked by outer db_lock"
        with real_lock(db):
            yield

    monkeypatch.setattr(dream_read, "db_lock", observing_lock)
    found = dream_delivery.pending_dream(
        world.db,
        instance=_INSTANCE_A,
        relation=world.relation,
        participant="alice",
        require_switch=True,
    )
    assert found is not None and int(found["id"]) == valid_id
    assert len(held_before_batch) >= 3
    assert all(not held for held in held_before_batch), held_before_batch
    assert writer_ran.is_set() and not writer_error


@pytest.mark.parametrize("change", ["revoked", "switch_off", "erased"])
def test_pending_dream_revalidates_security_gates_between_batches(
    world, monkeypatch, change
):
    """I2: revocation, switch-off or erasure between batches stops pending_dream."""
    import contextlib

    from core.db.erase import _ensure_audit_table
    from engines import dream_delivery, dream_read

    monkeypatch.setattr(dream_read, "BATCH_ROWS", 2)
    valid_id = world.dream("VALIDO_BLOQUEADO")
    world.db.conn.execute(
        "UPDATE agent_dreams SET created_at=datetime('now', '-10 minutes') WHERE id=?",
        (valid_id,),
    )
    for n in range(4):
        hidden_id = world.dream(f"OCULTO_GATE_{n}", refs=["conversation#99999"])
        world.db.conn.execute(
            "UPDATE agent_dreams SET created_at=datetime('now', ?) WHERE id=?",
            (f"-{n + 1} minutes", hidden_id),
        )
    if change == "erased":
        _ensure_audit_table(world.db.conn.cursor())
    world.db.conn.commit()
    world.enable()

    checked = []
    real_verify = dream_read.verify_owned_pending_dream

    def spy_verify(*args, **kwargs):
        checked.append(args[1])
        return real_verify(*args, **kwargs)

    real_lock = dream_read.db_lock
    exits = [0]

    @contextlib.contextmanager
    def mutate_after_first_batch(db):
        with real_lock(db):
            yield
        exits[0] += 1
        if exits[0] == 1:
            if change == "revoked":
                world.db.conn.execute(
                    "UPDATE agent_relations SET consent_status='revoked' "
                    "WHERE relation_id=?",
                    (world.relation,),
                )
                world.db.conn.commit()
            elif change == "switch_off":
                world.enable(False)
            elif change == "erased":
                world.db.conn.execute(
                    "INSERT INTO relation_erase_events (event_key, relation_id, event_type) "
                    "VALUES ('ev-pending-dream', ?, 'erase_relation')",
                    (world.relation,),
                )
                world.db.conn.commit()

    monkeypatch.setattr(dream_read, "verify_owned_pending_dream", spy_verify)
    monkeypatch.setattr(dream_read, "db_lock", mutate_after_first_batch)
    out = dream_delivery.pending_dream(
        world.db,
        instance=_INSTANCE_A,
        relation=world.relation,
        participant="alice",
        require_switch=True,
    )
    assert out is None
    assert exits[0] == 2
    assert valid_id not in checked
