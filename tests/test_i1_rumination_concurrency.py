"""Adapter-level concurrency and final revalidation tests for ``rumination.query``.

Offline, synthetic, $0. Proves that on the MCP adapter path:
* ``db_lock`` is genuinely released between batches (not held by an outer lock),
  so another thread can acquire the lock and write mid-scan;
* credential revocation, consent revocation, Relation erasure, corrections,
  content edits, retained reconciliations and hidden continuation probes landing
  between batches are never served stale;
* sustained concurrent churn fails closed with ``RuminationReadContended`` after
  ``MAX_ATTEMPTS`` without falling back to one locked sweep.
"""
import contextlib
import threading

import pytest

from core.db import db_lock as lock_module
from core.db.db_lock import db_lock
from engines import rumination_read
from engines.rumination_read import RuminationReadContended
from tests.i1_support import I1World, blob, items
from tests.test_a2_real_provenance import _correct


@pytest.fixture
def world(tmp_path, monkeypatch):
    return I1World(tmp_path, monkeypatch)


def _seed_experience_fragment(world, text="EXP_TEXT"):
    eid = world.admit()
    fid = world.db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,agent_instance,relation_id,fragment_type,"
        "content,source_kind,source_table,source_id,source_conversation_id) "
        "VALUES ('alice',?,?, 'thought', ?, 'experience', 'interiority_experiences', ?, NULL)",
        (world.claims["agent_instance"], world.relation, text, str(eid)),
    ).lastrowid
    world.db.conn.commit()
    return eid, fid


def test_adapter_releases_db_lock_between_batches_and_allows_concurrent_writer(world, monkeypatch):
    for n in range(4):
        world.fragment(f"CONC_{n}")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    real_lock = rumination_read.db_lock
    held_between = []
    writer_ran = threading.Event()
    writer_error = []

    def concurrent_write():
        try:
            with db_lock(world.db):
                world.db.conn.execute(
                    "UPDATE rumination_fragments SET content='STILL_SAFE' WHERE content='CONC_999'"
                )
                world.db.conn.commit()
                writer_ran.set()
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            writer_error.append(exc)

    triggered = []

    @contextlib.contextmanager
    def observing_lock(db):
        # Before entering each batch lock inside rumination_read, no outer lock
        # may already be held by this thread on the MCP adapter path.
        held_between.append(bool(getattr(lock_module._local, "held", [])))
        if len(held_between) == 3 and not triggered:
            triggered.append(True)
            t = threading.Thread(target=concurrent_write)
            t.start()
            t.join(timeout=5.0)
        with real_lock(db):
            yield

    monkeypatch.setattr(rumination_read, "db_lock", observing_lock)
    out = world.adapter.call(
        "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 2}
    )
    assert len(items(out, "fragments")) == 2
    assert len(held_between) >= 4
    assert all(not held for held in held_between), held_between
    assert writer_ran.is_set() and not writer_error


def _inject_between_batches(monkeypatch, *, on_batch_exit, action):
    real_lock = rumination_read.db_lock
    exits = [0]
    done = []

    @contextlib.contextmanager
    def watching_lock(db):
        with real_lock(db):
            yield
        exits[0] += 1
        if exits[0] == on_batch_exit and not done:
            done.append(True)
            action()

    monkeypatch.setattr(rumination_read, "db_lock", watching_lock)
    return done


def test_credential_revocation_between_batches_refuses_response(world, monkeypatch):
    for n in range(4):
        world.fragment(f"CRED_{n}")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def revoke_credential():
        world.db.conn.execute("UPDATE transport_credentials SET revoked_at='2027-01-01T00:00:00+00:00'")
        world.db.conn.commit()

    done = _inject_between_batches(monkeypatch, on_batch_exit=2, action=revoke_credential)
    with pytest.raises(ValueError, match="transport_identity_unproven"):
        world.adapter.call(
            "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 2}
        )
    assert done


def test_consent_revocation_between_batches_refuses_response(world, monkeypatch):
    for n in range(4):
        world.fragment(f"CONS_{n}")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def revoke_consent():
        world.db.conn.execute(
            "UPDATE agent_relations SET consent_status='revoked' WHERE relation_id=?",
            (world.relation,),
        )
        world.db.conn.commit()

    done = _inject_between_batches(monkeypatch, on_batch_exit=2, action=revoke_consent)
    with pytest.raises(ValueError, match="relation_not_eligible"):
        world.adapter.call(
            "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 2}
        )
    assert done


def test_correction_between_batches_never_serves_retracted_fragment(world, monkeypatch):
    world.fragment("CLEAN_OLDER")
    eid, fid = _seed_experience_fragment(world, text="SENSITIVE_EXP_SECRET")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def correct_experience():
        _correct(world.db, world.relation, "experience", eid)

    done = _inject_between_batches(monkeypatch, on_batch_exit=2, action=correct_experience)
    out = world.adapter.call(
        "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 2}
    )
    assert done
    assert "SENSITIVE_EXP_SECRET" not in blob(out)
    assert [f["content"] for f in items(out, "fragments")] == ["CLEAN_OLDER"]
    assert out["kinds"]["fragments"]["correction_withheld"] == 1
    assert all(f["id"] != fid for f in items(out, "fragments"))


def test_content_edit_and_scrub_between_batches_retry_with_current_state(world, monkeypatch):
    f1 = world.fragment("OLD_TEXT_1")
    f2 = world.fragment("OLD_TEXT_2")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def scrub_and_edit():
        world.db.conn.execute("UPDATE rumination_fragments SET content='' WHERE id=?", (f2,))
        world.db.conn.execute(
            "UPDATE rumination_fragments SET content='NEW_TEXT_1' WHERE id=?", (f1,)
        )
        world.db.conn.commit()

    done = _inject_between_batches(monkeypatch, on_batch_exit=2, action=scrub_and_edit)
    out = world.adapter.call(
        "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 2}
    )
    assert done
    assert "OLD_TEXT" not in blob(out)
    assert [f["content"] for f in items(out, "fragments")] == ["NEW_TEXT_1"]


def test_relation_erasure_between_batches_returns_empty_for_all_kinds(world, monkeypatch):
    from core.db.erase import _ensure_audit_table

    world.chain("ERASE_ME")
    _ensure_audit_table(world.db.conn.cursor())
    world.db.conn.commit()
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def erase_relation():
        world.db.conn.execute(
            "INSERT INTO relation_erase_events (event_key, relation_id, event_type) "
            "VALUES ('ev-1', ?, 'erase_relation')",
            (world.relation,),
        )
        world.db.conn.commit()

    done = _inject_between_batches(monkeypatch, on_batch_exit=2, action=erase_relation)
    out = world.adapter.call("rumination.query", dict(world.claims))
    assert done
    assert "ERASE_ME" not in blob(out)
    assert out["next_cursor"] is None
    assert all(
        out["kinds"][k] == {"state": "empty", "items": [], "correction_withheld": 0}
        for k in ("fragments", "tensions", "insights")
    )


def test_reconciled_retained_row_between_batches_retries(world, monkeypatch):
    eid, fid = _seed_experience_fragment(world, text="RECONCILED_TEXT")
    world.fragment("NEWER_VISIBLE")
    _correct(world.db, world.relation, "experience", eid)
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def release_correction():
        world.db.conn.execute("DELETE FROM derived_correction_impacts")
        world.db.conn.commit()

    done = _inject_between_batches(monkeypatch, on_batch_exit=3, action=release_correction)
    out = world.adapter.call(
        "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 2}
    )
    assert done
    assert out["kinds"]["fragments"]["correction_withheld"] == 0
    assert {f["id"] for f in items(out, "fragments")} >= {fid}
    assert "RECONCILED_TEXT" in blob(out)


def test_hidden_probe_row_between_batches_retries_without_stale_cursor(world, monkeypatch):
    probe = world.fragment("PROBE_ROW")
    newest = world.fragment("ONLY_VISIBLE")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 1)

    def hide_probe():
        world.db.conn.execute("UPDATE rumination_fragments SET content='' WHERE id=?", (probe,))
        world.db.conn.commit()

    done = _inject_between_batches(monkeypatch, on_batch_exit=2, action=hide_probe)
    out = world.adapter.call(
        "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 1}
    )
    assert done
    assert [f["id"] for f in items(out, "fragments")] == [newest]
    assert out["next_cursor"] is None


def test_sustained_contention_fails_closed_after_max_attempts(world, monkeypatch):
    fid = world.fragment("CHURN_0")
    original_page = rumination_read._page
    calls = []
    held_during = []

    def churning_page(*args, **kwargs):
        calls.append(1)
        held_during.append(bool(getattr(lock_module._local, "held", [])))
        page = original_page(*args, **kwargs)
        world.db.conn.execute(
            "UPDATE rumination_fragments SET content=? WHERE id=?",
            (f"CHURN_{len(calls)}", fid),
        )
        world.db.conn.commit()
        return page

    monkeypatch.setattr(rumination_read, "_page", churning_page)
    with pytest.raises(RuminationReadContended):
        world.adapter.call(
            "rumination.query", {**world.claims, "kinds": ["fragments"], "limit": 1}
        )
    assert len(calls) == rumination_read.MAX_ATTEMPTS
    assert held_during == [False] * rumination_read.MAX_ATTEMPTS
