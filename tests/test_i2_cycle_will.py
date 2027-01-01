"""I2: cycle.status, cycle.retrieve and will.state unlock dream lineage only when opted in.

The ``dream`` phase itself stays outside the four-phase cycle surface; what the
switch unlocks is a visible phase or will whose recorded sources include a
dream OWNED by the authenticated Relation. Offline, synthetic, $0.
"""
import json

import pytest

from tests.m2_transport_identity_support import _INSTANCE_A
from tests.test_cycle_retrieve import _event
from tests.test_cycle_status import _phase
from tests.test_m3_mcp_adapter import _setup
from tests.test_will_state import _lineage, _will


def _enable(db, on=True, instance=_INSTANCE_A):
    db.conn.execute(
        "INSERT OR IGNORE INTO agent_instances (instance_id, display_name, status, created_at, "
        "updated_at) VALUES (?, ?, 'active', datetime('now'), datetime('now'))",
        (instance, instance))
    db.conn.execute("UPDATE agent_instances SET dream_reading_enabled=? WHERE instance_id=?",
                    (1 if on else 0, instance))
    db.conn.commit()


def _dream(db, relation, conversation, *, user="alice", refs=None, instance=_INSTANCE_A):
    refs = [f"conversation#{conversation}"] if refs is None else refs
    cur = db.conn.execute(
        "INSERT INTO agent_dreams (user_id,agent_instance,ownership_class,origin_class,"
        "origin_relation_id,origin_participant_user_id,source_refs_json,provenance_json,"
        "dream_content,symbolic_theme,extracted_insight,status) "
        "VALUES (?,?,'relation_private','relation_private',?,?,?,'{}','C','T','I','pending')",
        (user, instance, relation, user, json.dumps(refs)))
    db.conn.commit()
    return cur.lastrowid


def test_cycle_status_and_retrieve_unlock_an_owned_dream_source(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    dream = _dream(db, relation, conversation)
    _phase(db, phase="identity", relation=relation, refs=[f"dream#{dream}"])
    _event(db, "c1", "rumination_intro", relation, [f"dream#{dream}"], summary="texto onirico")
    db.conn.commit()
    off_status = adapter.call("cycle.status")["phases"]
    assert off_status["identity"] == {"state": "not_run"}
    assert "texto onirico" not in json.dumps(adapter.call("cycle.retrieve"))
    _enable(db)
    status = adapter.call("cycle.status")["phases"]["identity"]
    assert status["state"] == "available" and status["source_refs"] == [f"dream#{dream}"]
    assert status["contains_dream_lineage"] is True and status["epistemic_status"] == "symbolic_dream"
    phases = adapter.call("cycle.retrieve")["cycles"][0]["phases"]
    assert phases["rumination_intro"]["summary"] == "texto onirico"
    assert phases["rumination_intro"]["contains_dream_lineage"] is True
    assert "dream" not in adapter.call("cycle.status")["phases"]
    _enable(db, False)
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "not_run"}


def test_a_dream_of_another_relation_stays_opaque_even_when_on(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    from tests.m2_transport_identity_support import _conversation, _register
    other = _register(db, "carol", instance=_INSTANCE_A)
    other_conv = _conversation(db, other, instance=_INSTANCE_A, user="carol")
    foreign = _dream(db, other, other_conv, user="carol")
    _phase(db, phase="identity", relation=relation, refs=[f"dream#{foreign}"])
    db.conn.commit()
    _enable(db)
    assert adapter.call("cycle.status")["phases"]["identity"] == {"state": "not_run"}


def test_will_state_requires_the_dream_in_the_recorded_lineage(tmp_path):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    dream = _dream(db, relation, conversation)
    lineage = _lineage([f"conversation#{conversation}", f"dream#{dream}"])
    _will(db, "c1", relation, summary={"has_dream": 1, "source_lineage": lineage})
    db.conn.commit()
    assert adapter.call("will.state")["current"]["state"] != "available"
    _enable(db)
    current = adapter.call("will.state")["current"]
    assert current["state"] == "available" and current["contains_dream_lineage"] is True
    assert current["symbolic_origin"] == "symbolic_dream"
    # a declared dream with no dream in the lineage is still withheld
    _will(db, "c2", relation, summary={"has_dream": 1, "source_lineage": _lineage(
        [f"conversation#{conversation}"])})
    db.conn.commit()
    assert adapter.call("will.state")["current"]["state"] != "available"
    _enable(db, False)
    assert adapter.call("will.state")["current"]["state"] != "available"
