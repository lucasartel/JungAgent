"""A2 round 4: undetermined (NULL) scope is private; owner index and bounded reads.

Offline, synthetic, $0.

* An ancestor whose instance or Relation is NULL has an undetermined owner: the
  result must look exactly like a phase that never ran (``not_run`` in
  ``cycle.status``, absent from ``cycle.retrieve``), also under failure and
  correction. A legacy insight whose own scope is provably the holder's and that
  only lacks its sources record stays visible as ``withheld``.
* ``cycle.status`` / ``cycle.retrieve`` read through ``idx_phase_results_owner_id``
  without a temporary sort, and ``cycle.retrieve`` holds the shared database lock
  one small page at a time, so writers are never blocked by a hidden history.
"""
import contextlib
import json
import threading
import time

import pytest

from core.db import phase_source_lineage as lineage
from core.db.phase_source_lineage import trace_phase_sources
from engines import cycle_retrieve, cycle_status
from tests import rumination_lineage_support as rl
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _register
from tests.test_a2_real_provenance import _correct
from tests.test_cycle_retrieve import _event
from tests.test_m3_mcp_adapter import _setup

NOT_RUN = {"state": "not_run"}
ALL_NOT_RUN = {"identity": NOT_RUN, "rumination_intro": NOT_RUN,
               "rumination_extro": NOT_RUN, "will": NOT_RUN}


@pytest.fixture
def env(tmp_path):
    db, relation, conversation, issued, circuit, adapter, claims = _setup(tmp_path)
    rl.create_tables(db)
    adapter.credential_id = issued["credential_id"]
    return db, relation, conversation, adapter


def _trace(db, relation, refs):
    return trace_phase_sources(db, refs, agent_instance=_INSTANCE_A, relation_id=relation)


def _clean_tension(db, relation):
    return rl.tension(db, relation, [rl.fragment(db, relation), rl.fragment(db, relation)])


def _null_chains(db, relation):
    """Refs whose chain crosses one ancestor with a NULL instance or Relation."""
    chains = {}
    for column in ("agent_instance", "relation_id"):
        fragment = rl.fragment(db, relation)
        db.conn.execute(f"UPDATE rumination_fragments SET {column}=NULL WHERE id=?", (fragment,))
        chains[f"fragment_{column}"] = f"rumination_fragment#{fragment}"
        tension = _clean_tension(db, relation)
        db.conn.execute(f"UPDATE rumination_tensions SET {column}=NULL WHERE id=?", (tension,))
        chains[f"tension_{column}"] = f"rumination_insight#{rl.insight(db, relation, tension)}"
        insight = rl.insight(db, relation, _clean_tension(db, relation))
        db.conn.execute(f"UPDATE rumination_insights SET {column}=NULL WHERE id=?", (insight,))
        chains[f"insight_{column}"] = f"rumination_insight#{insight}"
        # An incomplete insight over a NULL-scope tension is private, not merely withheld.
        legacy = rl.insight(db, relation, tension, record=None)
        chains[f"legacy_over_{column}"] = f"rumination_insight#{legacy}"
    db.conn.commit()
    return chains


def test_null_scope_ancestor_is_private_in_the_tracer(env):
    db, relation, *_ = env
    for name, ref in _null_chains(db, relation).items():
        result = _trace(db, relation, [ref])
        assert not result.proven and result.private, name
        assert result.reason == lineage.REASON_SCOPE_UNDETERMINED, name


@pytest.mark.parametrize("status, corrected", [("success", False), ("failed", False),
                                               ("success", True), ("failed", True)])
def test_null_scope_ancestor_is_absent_under_failure_and_correction(env, status, corrected):
    db, relation, _, adapter = env
    chains = list(_null_chains(db, relation).values())
    phases = ("identity", "rumination_intro", "rumination_extro", "will")
    events = []
    for number, ref in enumerate(chains):
        events.append(_event(db, f"c{number // 4}", phases[number % 4], relation, [ref],
                             status=status))
    db.conn.commit()
    if corrected:
        for event in events:
            _correct(db, relation, "cycle_phase", event)
    assert adapter.call("cycle.status")["phases"] == ALL_NOT_RUN
    result = adapter.call("cycle.retrieve")
    assert result["cycles"] == [] and result["truncated"] is False
    assert result["transformation_chain"].get("retained_phases", {}) == {}


def test_legacy_insight_with_provable_scope_stays_withheld(env):
    db, relation, conversation, adapter = env
    legacy = rl.insight(db, relation, _clean_tension(db, relation), record=None)
    ref = f"rumination_insight#{legacy}"
    result = _trace(db, relation, [ref])
    assert not result.proven and not result.private
    assert result.reason == lineage.REASON_INSIGHT
    _event(db, "c1", "rumination_intro", relation, [ref])
    _event(db, "c1", "rumination_extro", relation, [ref], status="failed")
    corrected = _event(db, "c1", "will", relation, [ref])
    db.conn.commit()
    _correct(db, relation, "cycle_phase", corrected)
    phases = adapter.call("cycle.status")["phases"]
    assert phases["rumination_intro"] == {"state": "withheld"}  # unproven lineage: no reason leaked
    assert phases["rumination_extro"] == {"state": "failed"}
    assert phases["will"] == {"state": "withheld", "reason_code": "correction_withheld"}
    assert set(adapter.call("cycle.retrieve")["cycles"][0]["phases"]) >= {"rumination_intro"}


# ------------------------------------------------------ owner index ---------

def _plan(db, sql, params):
    return " | ".join(str(row[3]) for row in db.conn.execute("EXPLAIN QUERY PLAN " + sql, params))


def test_owner_reads_use_the_owner_indexes_without_a_temporary_sort(env):
    db, relation, *_ = env
    names = {row[1] for row in db.conn.execute(
        "PRAGMA index_list(consciousness_loop_phase_results)")}
    assert {"idx_phase_results_owner_id", "idx_phase_results_owner_phase_id"} <= names
    owner = (_INSTANCE_A, relation, "alice")
    plans = {
        "status": (_plan(db, cycle_status.PHASE_ROW_SQL, owner + ("will",)),
                   "idx_phase_results_owner_phase_id"),
        "retrieve": (_plan(db, cycle_retrieve.page_query(None), owner + (10 ** 9, 100)),
                     "idx_phase_results_owner_id"),
        "retrieve_phase": (_plan(db, cycle_retrieve.page_query("will"),
                                 owner + ("will", 10 ** 9, 100)),
                           "idx_phase_results_owner_phase_id"),
    }
    for name, (plan, index) in plans.items():
        assert index in plan, (name, plan)
        assert "TEMP B-TREE" not in plan.upper(), (name, plan)


def test_index_creation_is_idempotent_and_additive(env):
    db, relation, conversation, _ = env
    _event(db, "c1", "identity", relation, [f"conversation#{conversation}"])
    db.conn.commit()
    db._init_sqlite_schema()  # a second start-up must neither fail nor touch the rows
    assert db.conn.execute(
        "SELECT COUNT(*) FROM consciousness_loop_phase_results").fetchone()[0] == 1
    assert db.conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name='idx_phase_results_owner_id'").fetchone()[0] == 1


# ------------------------------------------------ bounded work under lock ----

def _fill_hidden_history(db, relation, conversation, hidden_rows, visible_cycles=3):
    rows = []
    for number in range(hidden_rows):
        rows.append((f"hidden-{number}", _INSTANCE_A, "will", "failed" if number % 2 else "success",
                     "x", json.dumps(["dream#1"]), None, relation, "alice", 1))
    for number in range(visible_cycles):
        for phase in ("identity", "rumination_intro", "rumination_extro", "will"):
            rows.append((f"v{number}", _INSTANCE_A, phase, "success", f"s {number}",
                         json.dumps([f"conversation#{conversation}"]), None, relation, "alice", 1))
    # The oldest rows are the visible ones: the scan must cross every hidden page.
    rows = rows[hidden_rows:] + rows[:hidden_rows]
    db.conn.executemany(
        "INSERT INTO consciousness_loop_phase_results (cycle_id,agent_instance,phase,status,"
        "output_summary,source_refs,source_empty_reason,source_owner_relation,"
        "source_owner_participant,source_refs_complete) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    db.conn.commit()


def test_retrieve_releases_the_database_lock_between_pages(env, monkeypatch):
    db, relation, conversation, adapter = env
    _fill_hidden_history(db, relation, conversation, cycle_retrieve.PAGE_ROWS * 12 + 7)
    real_lock, sections, written = cycle_retrieve.db_lock, [], []

    def writer():
        from core.db.db_lock import db_lock
        started = time.monotonic()
        with db_lock(db):
            db.conn.execute(
                "INSERT INTO consciousness_loop_phase_results (cycle_id,agent_instance,phase,status)"
                " VALUES ('writer', 'other', 'will', 'success')")
            db.conn.commit()
        written.append(time.monotonic() - started)

    @contextlib.contextmanager
    def recording_lock(target):
        started = time.monotonic()
        with real_lock(target):
            yield
        sections.append(time.monotonic() - started)
        if len(sections) == 3:  # lock released between pages: a writer must get through
            thread = threading.Thread(target=writer)
            thread.start()
            thread.join(timeout=10)
            assert not thread.is_alive(), "writer blocked: the lock was held across pages"

    monkeypatch.setattr(cycle_retrieve, "db_lock", recording_lock)
    result = adapter.call("cycle.retrieve", {"limit": 10})
    assert len(written) == 1 and written[0] < 5
    assert len(sections) >= 12  # one column check plus one section per page
    assert max(sections) < 2.0
    assert [cycle["cycle_id"] for cycle in result["cycles"]] == ["v2", "v1", "v0"]
    assert result["truncated"] is False


def test_hidden_history_is_invisible_to_the_response(env):
    db, relation, conversation, adapter = env
    _fill_hidden_history(db, relation, conversation, cycle_retrieve.PAGE_ROWS * 6 + 3)
    with_hidden = adapter.call("cycle.retrieve", {"limit": 10})
    db.conn.execute("DELETE FROM consciousness_loop_phase_results WHERE cycle_id LIKE 'hidden-%'")
    db.conn.commit()
    assert adapter.call("cycle.retrieve", {"limit": 10}) == with_hidden
    assert [cycle["cycle_id"] for cycle in with_hidden["cycles"]] == ["v2", "v1", "v0"]


def test_revocation_during_the_paged_scan_serves_nothing(env, monkeypatch):
    from engines.transport_identity import revoke_transport_credential
    db, relation, conversation, adapter = env
    _fill_hidden_history(db, relation, conversation, cycle_retrieve.PAGE_ROWS * 4)
    real_scan, calls = cycle_retrieve._scan, []

    def revoking_scan(*args, **kwargs):
        calls.append(1)
        revoke_transport_credential(db, adapter.credential_id)
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(cycle_retrieve, "_scan", revoking_scan)
    with pytest.raises(ValueError, match="transport_identity_unproven"):
        adapter.call("cycle.retrieve", {"limit": 10})
    assert calls
