"""A4: two defects seen in the production loop logs.

* the Phase VII essay called a method that does not exist (``record_artifact``);
* the relational refresh raised ``'tuple' object has no attribute 'get'`` when no
  conversation fell inside the recent window.

Real loop manager, real engines and SQLite schema; only the LLM is stubbed.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from consciousness_loop import ConsciousnessLoopManager
from engines import essay_engine
from tests.m2_transport_identity_support import _INSTANCE_A, _conversation, _db, _register


def _result(phase):
    return {"phase": phase, "cycle_id": "2027-01-02", "artifacts_created": [], "warnings": [],
            "metrics": {}, "raw_result": {}, "source_refs": None}


def _essay_llm(*_args, **_kwargs):
    return json.dumps({"title": "Ensaio sintetico", "thesis_statement": "Tese.",
                       "epistemic_tension": "Tensao.", "full_essay_markdown": "## Corpo",
                       "philosophical_framework": "sintetico"})


def test_philosophical_essay_is_recorded_as_a_cycle_artifact(tmp_path, monkeypatch, caplog):
    db = _db(tmp_path)
    monkeypatch.setattr(essay_engine, "get_llm_response", _essay_llm)
    manager = ConsciousnessLoopManager(db)
    result = _result("will")

    essay = manager._run_epistemic_agency_essay(result)

    assert essay is not None and essay["status"] == "success"
    (artifact,) = result["artifacts_created"]
    assert artifact == {"artifact_type": "philosophical_essay",
                        "artifact_id": str(essay["essay_id"]),
                        "artifact_table": "agent_philosophical_essays",
                        "summary": "Ensaio sintetico"}
    assert result["metrics"]["artifacts_created_count"] == 1
    assert "Ensaio filosofico falhou" not in caplog.text
    stored = db.conn.execute("SELECT title FROM agent_philosophical_essays").fetchone()
    assert stored["title"] == "Ensaio sintetico"

    # A Will run fed by MCP experiences keeps references only, the essay included.
    ConsciousnessLoopManager._keep_references_only_in_will_result(result, 1)
    assert result["artifacts_created"][0]["summary"] == "philosophical_essay (referencia)"


@pytest.mark.parametrize("phase", ["identity", "will"])
@pytest.mark.parametrize("ages_in_days", [(45, 40), (20, 15, 10), (3, 1)],
                         ids=["older_than_baseline", "nothing_recent", "recent"])
def test_relational_refresh_handles_every_window_without_warning(
        tmp_path, caplog, phase, ages_in_days):
    db = _db(tmp_path)
    relation = _register(db, "alice", instance=_INSTANCE_A)
    for age in ages_in_days:
        conversation = _conversation(db, relation, instance=_INSTANCE_A, user="alice")
        db.conn.execute("UPDATE conversations SET timestamp=? WHERE id=?",
                        ((datetime.utcnow() - timedelta(days=age)).isoformat(sep=" "),
                         conversation))
    db.conn.commit()
    manager = ConsciousnessLoopManager(db)
    manager.admin_user_id = "alice"
    result = _result(phase)

    snapshot = manager._refresh_relational_state_snapshot(result)

    assert snapshot is not None and snapshot.get("id")
    assert result["warnings"] == []
    assert result["metrics"]["relational_state_refreshed"] == 1
    assert result["metrics"]["relational_state_persisted"] == 1
    assert result["raw_result"]["relational_state"]["available"] is True
    assert "refresh failed" not in caplog.text
