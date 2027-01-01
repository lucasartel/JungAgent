"""I1 audit round 6: the metadata of identity.read is re-proven in the final guarded section.

Offline, synthetic, $0. ``truncated``, ``correction_withheld`` and ``meta_reading=withheld``
are claims about rows: the witness row that did not fit, the rows held by a correction and
the readings held by one. Each must still stand when the answer is served; if one changed
meanwhile the read restarts (so it never says ``truncated`` for a row that became hidden,
nor ``withheld`` for a reading that no longer exists) and fails closed under contention.
"""
import json

import pytest

from engines import identity_read
from engines.circadian_interiority_bridge import ensure_schema
from tests.i1_support import I1World, blob
from tests.test_i1_audit_round2 import ABSENT, _meta
from tests.test_i1_audit_round5 import _after_scan_once
from tests.test_i1_retention_influence import _derived


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = I1World(tmp_path, monkeypatch)
    ensure_schema(w.db)
    return w


def _hide_by_dream(world, table, number):
    """What a dream ancestor does to a row: the next judgment makes it invisible."""
    world.db.conn.execute(f"UPDATE {table} SET source_refs_json=? WHERE id=?",
                          (json.dumps(["dream#1"]), number))
    world.db.conn.commit()


def _core_rows(world, count):
    return [world.core(f"CORE{n}", certainty=0.9 - n / 20) for n in range(count)]


def test_truncated_is_dropped_when_the_only_excess_row_becomes_hidden(world, monkeypatch):
    first, excess = _core_rows(world, 2)
    assert world.read("identity.read", {"limit": 1})["core"]["truncated"] is True
    fired = _after_scan_once(monkeypatch, identity_read, "_meta_section",
                             lambda: _hide_by_dream(world, "agent_identity_core", excess))
    core = world.read("identity.read", {"limit": 1})["core"]
    assert fired and [i["id"] for i in core["items"]] == [first]
    assert core["truncated"] is False  # the witness of the truncation is gone


def test_truncated_is_dropped_when_the_only_excess_row_is_deleted(world, monkeypatch):
    _, excess = _core_rows(world, 2)
    _after_scan_once(monkeypatch, identity_read, "_meta_section", lambda: (
        world.db.conn.execute("DELETE FROM agent_identity_core WHERE id=?", (excess,)),
        world.db.conn.commit()))
    assert world.read("identity.read", {"limit": 1})["core"]["truncated"] is False


def test_truncated_stays_when_the_excess_row_is_still_visible(world, monkeypatch):
    _core_rows(world, 3)
    calls = []
    real = identity_read._meta_section
    monkeypatch.setattr(identity_read, "_meta_section",
                        lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    assert world.read("identity.read", {"limit": 1})["core"]["truncated"] is True
    assert len(calls) == 1  # a stable history is read once


def test_correction_withheld_is_dropped_when_the_held_row_disappears(world, monkeypatch):
    eid, *_ = _derived(world)
    world.correct(eid, "retraction")
    before = world.read("identity.read")["core"]
    assert before["state"] == "retained" and before["correction_withheld"] == 1
    _after_scan_once(monkeypatch, identity_read, "_meta_section", lambda: (
        world.db.conn.execute("DELETE FROM agent_identity_core"), world.db.conn.commit()))
    core = world.read("identity.read")["core"]
    assert core == {"state": "empty", "items": [], "correction_withheld": 0, "truncated": False}


def test_withheld_meta_becomes_absent_when_the_only_held_reading_is_removed(world, monkeypatch):
    eid, _, _, insight = _derived(world)
    held = _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.correct(eid, "retraction")
    assert world.read("identity.read")["meta_reading"] == {
        "state": "withheld", "reason_code": "correction_withheld"}
    _after_scan_once(monkeypatch, identity_read, "_meta_section", lambda: (
        world.db.conn.execute("DELETE FROM agent_meta_consciousness WHERE id=?", (held,)),
        world.db.conn.commit()))
    assert world.read("identity.read")["meta_reading"] == ABSENT


def test_withheld_meta_stays_while_its_correction_holds(world, monkeypatch):
    eid, _, _, insight = _derived(world)
    _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.correct(eid, "retraction")
    out = world.read("identity.read")
    assert out["meta_reading"] == {"state": "withheld", "reason_code": "correction_withheld"}
    assert '"_' not in blob(out)  # the evidence behind the flags is never served


def test_withheld_meta_follows_a_reading_that_stops_being_held(world, monkeypatch):
    eid, _, _, insight = _derived(world)
    held = _meta(world, {"rumination_derivative_refs": [f"rumination_insight#{insight}"]})
    world.correct(eid, "retraction")
    _after_scan_once(monkeypatch, identity_read, "_meta_section", lambda: (
        world.db.conn.execute(
            "UPDATE agent_meta_consciousness SET source_summary_json=? WHERE id=?",
            (json.dumps({"has_dream": 1}), held)), world.db.conn.commit()))
    assert world.read("identity.read")["meta_reading"] == ABSENT  # now dream-built, not held


def test_sustained_change_in_the_evidence_fails_closed(world, monkeypatch):
    rows = _core_rows(world, 5)
    hidden = []

    def hide_next_witness():
        number = rows[1 + len(hidden)]
        hidden.append(number)
        _hide_by_dream(world, "agent_identity_core", number)

    real = identity_read._meta_section

    def churning(*args, **kwargs):
        result = real(*args, **kwargs)
        hide_next_witness()
        return result

    monkeypatch.setattr(identity_read, "_meta_section", churning)
    with pytest.raises(identity_read.IdentityReadContended):
        world.read("identity.read", {"limit": 1})
    assert len(hidden) == identity_read.MAX_ATTEMPTS
    monkeypatch.setattr(identity_read, "_meta_section", real)
    assert world.read("identity.read", {"limit": 1})["core"]["truncated"] is True
