"""I1 audit round 5: declared dreams, no meta ceiling, and lock / currency between batches.

Offline, synthetic, $0. Blocks: 1 a meta reading that declares a dream is absent even
when its lineage claims to be complete; 2 hundreds of hidden readings never hide an
older valid one; 3 the adapter never holds the database lock across a scan and a
correction or erase landing between batches is never served.
"""
import threading
from contextlib import contextmanager

import pytest

from core.db import db_lock as lock_module
from core.db.db_lock import db_lock
from core.db.erase import erase_relation
from engines import identity_read, rumination_read
from engines.circadian_interiority_bridge import ensure_schema
from tests.i1_support import I1World, blob, items
from tests.test_i1_audit_round2 import ABSENT, _clear_metas, _meta, _meta_state
from tests.test_i1_retention_influence import TAG, _derived


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    ensure_schema(w.db)
    return w


def _complete(world, /, **extra):
    """A reading whose lineage claims to be complete, citing only a conversation."""
    return {"conversation_count": 1,
            "source_lineage": {"version": 1, "source_refs": [f"conversation#{world.conversation}"],
                               "source_refs_complete": 1, "untracked_inputs": []},
            **extra}


# -- block 1: a declared dream is never vouched for --------------------------------------

DREAMS = ({"dream_count": 1}, {"dreams_count": 2}, {"has_dream": True}, {"has_dream": 1},
          {"dream": {"id": 7, "symbol": "x"}}, {"dreams": [{"id": 1}]},
          {"loop_results": [{"phase": "dream", "status": "success"}]},
          {"loop_results": [{"phase_name": "Dream"}]}, {"loop_results": ["dream"]},
          {"loop_results": [{"phase": "identity"}, {"phase": "dream"}]},
          {"world": {"dream_count": 3}})


@pytest.mark.parametrize("extra", DREAMS, ids=lambda e: next(iter(e)) + str(len(str(e))))
def test_a_declared_dream_is_absent_even_with_a_complete_lineage(world, extra):
    _meta(world, _complete(world))
    assert _meta_state(world)["state"] == "available"  # the lineage alone is sound
    _clear_metas(world)
    _meta(world, _complete(world, **extra), cycle="cyc-dream", form="DREAM_FORM")
    out = world.read("identity.read")
    assert out["meta_reading"] == ABSENT and "DREAM_FORM" not in blob(out), extra


def test_no_dream_declared_stays_served_with_a_complete_lineage(world):
    _meta(world, _complete(world, dream_count=0, has_dream=0,
                           loop_results=[{"phase": "identity"}, {"phase": "will"}]))
    assert _meta_state(world)["state"] == "available"


def test_a_newer_dream_reading_falls_back_to_the_older_valid_one(world):
    older = _meta(world, _complete(world), cycle="cyc-ok", form="VALID_OLDER")
    _meta(world, _complete(world, dream_count=1), cycle="cyc-dream", form="DREAM_NEWER")
    out = world.read("identity.read")
    assert out["meta_reading"]["item"]["ref"] == f"meta#{older}"
    assert "DREAM_NEWER" not in blob(out)


# -- block 2: no artificial ceiling on hidden readings -----------------------------------

def test_hundreds_of_hidden_readings_never_hide_the_valid_older_one(world):
    older = _meta(world, _complete(world), cycle="cyc-ok", form="VALID_OLDER")
    conn = world.db.conn
    conn.executemany(
        "INSERT INTO agent_meta_consciousness (user_id, agent_instance, relation_id, cycle_id,"
        " status, dominant_form, source_summary_json) VALUES (?,?,?,?,'generated',?,?)",
        [("alice", "A", world.relation, f"cyc-h{n}", f"HIDDEN{n}", '{"has_dream": 1}')
         for n in range(identity_read.META_BATCH * 25 + 7)])  # well past the old 400
    conn.execute("UPDATE agent_meta_consciousness SET agent_instance=? WHERE agent_instance='A'",
                 (world.db.conn.execute(
                     "SELECT agent_instance FROM agent_meta_consciousness WHERE id=?",
                     (older,)).fetchone()[0],))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM agent_meta_consciousness").fetchone()[0] > 400
    out = world.read("identity.read")
    meta = out["meta_reading"]
    assert meta["state"] == "available" and meta["item"]["ref"] == f"meta#{older}"
    assert "HIDDEN" not in blob(out) and "truncated" not in meta
    # Remove the valid one: nothing is said at all about the hundreds that remain.
    conn.execute("DELETE FROM agent_meta_consciousness WHERE id=?", (older,))
    conn.commit()
    assert _meta_state(world) == ABSENT


# -- block 3: the lock is free between batches and nothing retracted is served -------------

def _free_while_unlocked(db):
    got = []

    def grab():
        with db_lock(db):
            got.append(True)

    thread = threading.Thread(target=grab, daemon=True)
    thread.start()
    thread.join(0.5)
    return bool(got)


def _probe_between_batches(monkeypatch, module, world, limit=4):
    """After each section of ``module`` releases the lock, can another thread take it?"""
    real, log = module.db_lock, []

    @contextmanager
    def spy(db):
        with real(db):
            yield
        if len(log) < limit:
            log.append(_free_while_unlocked(world.db))

    monkeypatch.setattr(module, "db_lock", spy)
    return log


def test_rumination_query_does_not_hold_the_adapter_lock_between_batches(world, monkeypatch):
    for n in range(7):
        world.fragment(f"VISIBLE{n}")
    monkeypatch.setattr(rumination_read, "BATCH_ROWS", 2)
    log = _probe_between_batches(monkeypatch, rumination_read, world)
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 20})
    assert len(items(out, "fragments")) == 7
    assert log and all(log), log  # a second thread got the lock after every batch


def test_identity_read_does_not_hold_the_adapter_lock_between_meta_batches(world, monkeypatch):
    older = _meta(world, _complete(world), cycle="cyc-ok", form="VALID_OLDER")
    for n in range(45):
        _meta(world, {"has_dream": 1}, cycle=f"cyc-h{n}", phase=False)
    log = _probe_between_batches(monkeypatch, identity_read, world, limit=6)
    out = world.read("identity.read")
    assert out["meta_reading"]["item"]["ref"] == f"meta#{older}"
    assert len(log) == 6 and all(log), log


def test_the_scan_entry_points_run_without_any_lock_held(world, monkeypatch):
    held = []
    for module, name in ((rumination_read, "_build"), (identity_read, "_meta_section")):
        real = getattr(module, name)

        def wrapped(*args, _real=real, **kwargs):
            held.append(bool(getattr(lock_module._local, "held", [])))
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, name, wrapped)
    world.fragment("VISIBLE")
    world.read("rumination.query")
    world.read("identity.read")
    assert held == [False, False]


def _after_scan_once(monkeypatch, module, name, action):
    """Run ``action`` once, right after the first scan of ``module.name`` finished."""
    real, fired = getattr(module, name), []

    def wrapped(*args, **kwargs):
        result = real(*args, **kwargs)
        if not fired:
            fired.append(True)
            action()
        return result

    monkeypatch.setattr(module, name, wrapped)
    return fired


def test_a_retraction_between_batches_never_serves_the_retracted_fragment(world, monkeypatch):
    eid, fragment, _tension, _insight = _derived(world)
    newer = world.fragment("NEWER_VISIBLE")
    fired = _after_scan_once(monkeypatch, rumination_read, "_build",
                             lambda: world.correct(eid, "retraction"))
    out = world.read("rumination.query", {"kinds": ["fragments"], "limit": 20})
    assert fired and TAG not in blob(out)
    assert [f["id"] for f in items(out, "fragments")] == [newer]
    assert fragment not in [f["id"] for f in items(out, "fragments")]


def test_a_retraction_between_sections_never_serves_the_retracted_identity(world, monkeypatch):
    eid, *_ = _derived(world)
    assert TAG in blob(world.read("identity.read"))
    fired = _after_scan_once(monkeypatch, identity_read, "_meta_section",
                             lambda: world.correct(eid, "retraction"))
    out = world.read("identity.read")
    assert fired and f"{TAG}_CORE" not in blob(out) and f"{TAG}_SELF" not in blob(out)


def test_an_erase_between_batches_serves_nothing(world, monkeypatch):
    world.fragment("VISIBLE_BEFORE_ERASE")
    fired = _after_scan_once(monkeypatch, rumination_read, "_build",
                             lambda: erase_relation(world.db.conn, world.relation))
    with pytest.raises(ValueError):  # the erase also revoked the credential: fail closed
        world.read("rumination.query", {"kinds": ["fragments"]})
    assert fired
    scope = {"agent_instance": world.claims["agent_instance"], "relation_id": world.relation,
             "participant_user_id": "alice"}
    out = rumination_read.rumination_query(world.db, **scope)  # no admission: the guard alone
    assert items(out, "fragments") == [] and "VISIBLE_BEFORE_ERASE" not in blob(out)


def test_admission_is_checked_again_in_the_final_guarded_section(world):
    world.fragment("VISIBLE")
    seen = []
    scope = {"agent_instance": world.claims["agent_instance"], "relation_id": world.relation,
             "participant_user_id": "alice"}
    assert rumination_read.rumination_query(world.db, **scope, confirm=lambda: seen.append(1))
    assert identity_read.identity_read(world.db, **scope, confirm=lambda: seen.append(2))
    assert seen == [1, 2]
    for call in (rumination_read.rumination_query, identity_read.identity_read):
        with pytest.raises(RuntimeError, match="revoked"):
            call(world.db, **scope, confirm=lambda: (_ for _ in ()).throw(RuntimeError("revoked")))


def test_real_contention_fails_closed(world, monkeypatch):
    world.fragment("VISIBLE")
    real, calls = rumination_read._build, []

    def churning(*args, **kwargs):
        response, erased = real(*args, **kwargs)
        calls.append(1)
        world.fragment(f"CHURN{len(calls)}")  # new rows never change what was served...
        response["kinds"]["fragments"]["items"][0]["content"] = "STALE"  # ...a stale item does
        return response, erased

    monkeypatch.setattr(rumination_read, "_build", churning)
    with pytest.raises(rumination_read.RuminationReadContended):
        world.read("rumination.query", {"kinds": ["fragments"]})
    assert len(calls) == rumination_read.MAX_ATTEMPTS
