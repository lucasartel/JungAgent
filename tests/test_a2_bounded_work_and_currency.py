"""A2 round 5: bounded SQLite work per lock section and a current-by-construction answer.

Offline, synthetic, $0.

* A history made of one phase (or of retired phases) never makes a lock section
  examine more than one page, for ``cycle.status`` and ``cycle.retrieve`` alike,
  also with a phase filter or a phase that never ran.
* A correction (or a newer result) written between two pages of
  ``cycle.retrieve`` never leaves the corrected summary or anchor ``available``
  in that same call.
"""
import contextlib
import json

import pytest

from engines import cycle_retrieve, cycle_status
from tests import rumination_lineage_support as rl
from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_a2_real_provenance import _correct
from tests.test_cycle_retrieve import _event
from tests.test_m3_mcp_adapter import _setup

NOT_RUN = {"state": "not_run"}
_INSERT = (
    "INSERT INTO consciousness_loop_phase_results (cycle_id,agent_instance,phase,status,"
    "output_summary,source_refs,source_empty_reason,source_owner_relation,"
    "source_owner_participant,source_refs_complete) VALUES (?,?,?,?,?,?,?,?,?,?)")


@pytest.fixture
def env(tmp_path):
    db, relation, conversation, _, circuit, adapter, claims = _setup(tmp_path)
    rl.create_tables(db)
    return db, relation, conversation, adapter


def _bulk(db, relation, phase, count, refs, label):
    db.conn.executemany(_INSERT, [
        (f"{label}-{number}", _INSTANCE_A, phase, "success", f"{label} {number}",
         json.dumps(refs), None, relation, "alice", 1) for number in range(count)])
    db.conn.commit()


@contextlib.contextmanager
def _vm_steps(db):
    """Count SQLite virtual-machine steps (in blocks of 100) spent inside the block."""
    counter = [0]

    def tick():
        counter[0] += 1
        return 0

    db.conn.set_progress_handler(tick, 100)
    try:
        yield counter
    finally:
        db.conn.set_progress_handler(None, 0)


def test_status_and_phase_filter_ignore_a_huge_single_phase_history(env):
    db, relation, conversation, adapter = env
    own = [f"conversation#{conversation}"]
    _bulk(db, relation, "identity", 30000, own, "id")
    _bulk(db, relation, "world", 30000, own, "retired")
    with _vm_steps(db) as status_steps:
        phases = adapter.call("cycle.status")["phases"]
    assert phases["will"] == NOT_RUN and phases["rumination_intro"] == NOT_RUN
    assert phases["identity"]["state"] == "available"
    with _vm_steps(db) as filtered_steps:
        result = adapter.call("cycle.retrieve", {"phase": "will"})
    assert result["cycles"] == []
    # An unindexed walk of 60k rows costs hundreds of thousands of steps.
    assert status_steps[0] * 100 < 100000, status_steps
    assert filtered_steps[0] * 100 < 100000, filtered_steps


def test_every_lock_section_examines_at_most_one_page(env, monkeypatch):
    db, relation, conversation, adapter = env
    own = [f"conversation#{conversation}"]
    _bulk(db, relation, "identity", 2 * cycle_retrieve.PAGE_ROWS, own, "id")
    _bulk(db, relation, "world", 20 * cycle_retrieve.PAGE_ROWS, own, "retired")  # newest
    real_lock, sections = cycle_retrieve.db_lock, []

    @contextlib.contextmanager
    def measured(target):
        with _vm_steps(db) as steps, real_lock(target):
            yield
        sections.append(steps[0] * 100)

    monkeypatch.setattr(cycle_retrieve, "db_lock", measured)
    adapter.call("cycle.retrieve", {"limit": 10})
    assert len(sections) > 20, sections
    # Retired-phase rows are skipped in Python inside a page of 100 rows: those
    # 20 pages are cheap and the busiest page (100 classified events) stays bounded.
    assert max(sections[1:21]) < 30000, sections
    assert max(sections) < 500000, sections


def _history(db, relation, conversation):
    """Old hidden pages first, then the visible newest cycles inside page one."""
    _bulk(db, relation, "will", cycle_retrieve.PAGE_ROWS * 3, ["dream#1"], "hidden")
    ids = {}
    for number in range(3):
        for phase in ("identity", "rumination_intro", "rumination_extro", "will"):
            ids[(number, phase)] = _event(
                db, f"v{number}", phase, relation, [f"conversation#{conversation}"],
                summary=f"secret summary {number} {phase}")
    db.conn.commit()
    return ids


@pytest.mark.parametrize("change", ["correction", "newer_hidden_result"])
def test_change_between_pages_never_leaves_the_old_result_available(env, monkeypatch, change):
    db, relation, conversation, adapter = env
    ids = _history(db, relation, conversation)
    target = ids[(2, "will")]
    real_lock, sections, done = cycle_retrieve.db_lock, [], []

    @contextlib.contextmanager
    def watching(db_):
        with real_lock(db_):
            yield
        sections.append(1)
        if len(sections) == 2 and not done:  # right after page one, before page two
            done.append(1)
            if change == "correction":
                _correct(db, relation, "cycle_phase", target)
            else:
                _event(db, "v2", "will", relation, ["dream#1"], status="failed")
                db.conn.commit()

    monkeypatch.setattr(cycle_retrieve, "db_lock", watching)
    result = adapter.call("cycle.retrieve", {"limit": 3})
    text = json.dumps(result)
    assert done
    if change == "correction":
        newest = result["cycles"][0]["phases"]["will"]
        assert newest == {"state": "withheld", "reason_code": "correction_withheld"}
        assert f"cycle_phase#{_INSTANCE_A}:will:{target}" not in text
    else:
        assert "will" not in result["cycles"][0]["phases"]
    assert "secret summary 2 will" not in text
    # The untouched phases of the same cycle are still served.
    assert result["cycles"][0]["phases"]["identity"]["state"] == "available"


def test_final_confirmation_runs_in_the_same_section_as_the_currency_proof(env):
    db, relation, conversation, adapter = env
    _history(db, relation, conversation)
    seen = []
    result = cycle_retrieve.cycle_retrieve(
        db, agent_instance=_INSTANCE_A, relation_id=relation, participant_user_id="alice",
        limit=3, confirm=lambda: seen.append("confirmed"))
    assert seen == ["confirmed"] and result["cycles"]
    with pytest.raises(RuntimeError, match="revoked"):
        cycle_retrieve.cycle_retrieve(
            db, agent_instance=_INSTANCE_A, relation_id=relation, participant_user_id="alice",
            limit=3, confirm=lambda: (_ for _ in ()).throw(RuntimeError("revoked")))


def _count_scans(monkeypatch):
    """Count the complete scans (one per attempt) of ``cycle_retrieve``."""
    original, calls = cycle_retrieve._scan, []

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(cycle_retrieve, "_scan", counting)
    return calls


def test_stable_filtered_read_finishes_on_the_first_attempt(env, monkeypatch):
    db, relation, conversation, adapter = env
    _history(db, relation, conversation)
    # A newer row of ANOTHER phase must not make a stable `will` read look stale.
    _event(db, "v3", "identity", relation, [f"conversation#{conversation}"])
    db.conn.commit()
    calls = _count_scans(monkeypatch)
    assert adapter.call("cycle.retrieve", {"phase": "will", "limit": 3})["cycles"]
    assert len(calls) == 1
    assert adapter.call("cycle.retrieve", {"limit": 3})["cycles"]
    assert len(calls) == 2


def test_real_contention_fails_closed_without_a_single_lock_sweep(env, monkeypatch):
    from core.db import db_lock as lock_module
    db, relation, conversation, adapter = env
    _history(db, relation, conversation)
    original, calls, held_during = cycle_retrieve._scan, [], []

    def churning(*args, **kwargs):
        calls.append(1)
        held_during.append(bool(getattr(lock_module._local, "held", [])))
        scan = original(*args, **kwargs)
        # A new owned result lands right after every scan: the answer is never current.
        _event(db, f"churn-{len(calls)}", "will", relation, ["dream#1"])
        db.conn.commit()
        return scan

    monkeypatch.setattr(cycle_retrieve, "_scan", churning)
    with pytest.raises(cycle_retrieve.CycleReadContended):
        adapter.call("cycle.retrieve", {"limit": 3})
    assert len(calls) == cycle_retrieve.MAX_ATTEMPTS  # no fourth, whole-history attempt
    assert held_during == [False] * cycle_retrieve.MAX_ATTEMPTS  # never scanned under one lock
    # Once the history is quiet again the same call succeeds.
    monkeypatch.setattr(cycle_retrieve, "_scan", original)
    assert adapter.call("cycle.retrieve", {"limit": 3})["cycles"]
