"""will.state over states produced by the REAL WillEngine (synthetic data only).

Reviewer findings blocked here: a rumination insight born from a dream
fragment, or any untracked input (dream, meta-consciousness, hobby, world...),
must never reach a client as an ``available`` state; old rows without a
producer lineage proof are withheld too.
"""
import json

import pytest

from tests.test_m3_mcp_adapter import _setup
from tests.m2_transport_identity_support import _INSTANCE_A
from will_engine import WillEngine

_TABLES = (
    "CREATE TABLE IF NOT EXISTS rumination_fragments (id INTEGER PRIMARY KEY, user_id TEXT, "
    "relation_id TEXT, agent_instance TEXT, source_kind TEXT)",
    "CREATE TABLE IF NOT EXISTS rumination_tensions (id INTEGER PRIMARY KEY, user_id TEXT, "
    "tension_type TEXT, pole_a_content TEXT, pole_b_content TEXT, tension_description TEXT, "
    "intensity REAL, maturity_score REAL, status TEXT, relation_id TEXT, agent_instance TEXT, "
    "pole_a_fragment_ids TEXT, pole_b_fragment_ids TEXT)",
    "CREATE TABLE IF NOT EXISTS rumination_insights (id INTEGER PRIMARY KEY, user_id TEXT, "
    "symbol_content TEXT, question_content TEXT, full_message TEXT, crystallized_at TEXT, "
    "relation_id TEXT, agent_instance TEXT, source_tension_id INTEGER)",
)


def _rig(tmp_path, monkeypatch, *, world=False):
    db, relation, conversation, _, _, adapter, _ = _setup(tmp_path)
    for ddl in _TABLES:
        db.conn.execute(ddl)
    engine = WillEngine(db, agent_instance=_INSTANCE_A)

    def _no_llm(*_a, **_k):
        raise RuntimeError("synthetic: force the heuristic fallback path")

    monkeypatch.setattr(engine, "_generate_with_llm", _no_llm)
    if not world:
        monkeypatch.setattr(engine, "_latest_world_state", lambda *_a, **_k: {})
    return db, relation, conversation, adapter, engine


def _fragment(db, relation, kind):
    return db.conn.execute(
        "INSERT INTO rumination_fragments (user_id,relation_id,agent_instance,source_kind) "
        "VALUES ('alice',?,?,?)", (relation, _INSTANCE_A, kind)).lastrowid


def _tension(db, relation, fragments, status="open"):
    ids = json.dumps(fragments)
    return db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,tension_type,pole_a_content,pole_b_content,"
        "tension_description,intensity,maturity_score,status,relation_id,agent_instance,"
        "pole_a_fragment_ids,pole_b_fragment_ids) VALUES ('alice','t','a','b','d',0.5,0.5,?,?,?,?,?)",
        (status, relation, _INSTANCE_A, ids, ids)).lastrowid


def _insight(db, relation, tension_id):
    return db.conn.execute(
        "INSERT INTO rumination_insights (user_id,symbol_content,question_content,full_message,"
        "crystallized_at,relation_id,agent_instance,source_tension_id) "
        "VALUES ('alice','sym','q','msg','2026-01-01',?,?,?)",
        (relation, _INSTANCE_A, tension_id)).lastrowid


def _refresh(engine, db, relation, cycle="c1", **kwargs):
    saved = engine.refresh_cycle_state(
        user_id="alice", cycle_id=cycle, trigger_source="test", relation_id=relation,
        agent_instance=_INSTANCE_A, scope_kind="relation", **kwargs)
    db.conn.commit()
    return saved


def _lineage(saved):
    return saved["source_summary"]["source_lineage"]


def test_clean_conversation_only_state_is_available(tmp_path, monkeypatch):
    db, relation, conversation, adapter, engine = _rig(tmp_path, monkeypatch)
    saved = _refresh(engine, db, relation)
    lineage = _lineage(saved)
    assert lineage["source_refs_complete"] == 1 and lineage["untracked_inputs"] == []
    assert lineage["source_refs"] == [f"conversation#{conversation}"]
    current = adapter.call("will.state")["current"]
    assert current["state"] == "available" and current["cycle_id"] == "c1"
    assert set(current["scores"]) == {"saber", "relacionar", "expressar"}


def test_conversation_derived_rumination_is_available(tmp_path, monkeypatch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    fragment = _fragment(db, relation, "conversation")
    _insight(db, relation, _tension(db, relation, [fragment], status="closed"))
    db.conn.commit()
    lineage = _lineage(_refresh(engine, db, relation))
    assert lineage["source_refs_complete"] == 1 and any(
        ref.startswith("rumination_insight#") for ref in lineage["source_refs"])
    assert adapter.call("will.state")["current"]["state"] == "available"


def test_insight_born_from_dream_fragment_is_withheld_without_score_leak(tmp_path, monkeypatch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    _insight(db, relation, _tension(db, relation, [_fragment(db, relation, "dream")], "closed"))
    db.conn.commit()
    saved = _refresh(engine, db, relation)
    # The producer reports the rumination lineage it consumed ...
    assert any(ref.startswith("rumination_insight#") for ref in _lineage(saved)["source_refs"])
    # ... the old reader trusted has_dream=0 here; the dream-free proof now fails.
    assert saved["source_summary"]["has_dream"] == 0
    result = adapter.call("will.state")
    assert result["current"] == {"state": "withheld"}
    assert all(entry == {"state": "withheld"} for entry in result["cycles"])
    serialised = json.dumps(result)
    for value in (saved["saber_score"], saved["dominant_will"]):
        assert str(value) not in serialised


def test_active_tension_from_dream_fragment_is_withheld(tmp_path, monkeypatch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    _tension(db, relation, [_fragment(db, relation, "dream")], status="open")
    db.conn.commit()
    lineage = _lineage(_refresh(engine, db, relation))
    assert any(ref.startswith("rumination_fragment#") for ref in lineage["source_refs"])
    assert adapter.call("will.state")["current"] == {"state": "withheld"}


def test_tension_with_unparseable_lineage_marks_the_state_incomplete(tmp_path, monkeypatch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    db.conn.execute(
        "INSERT INTO rumination_tensions (user_id,tension_type,pole_a_content,pole_b_content,"
        "tension_description,intensity,maturity_score,status,relation_id,agent_instance,"
        "pole_a_fragment_ids,pole_b_fragment_ids) VALUES "
        "('alice','t','a','b','d',0.5,0.5,'open',?,?,'not json','[]')", (relation, _INSTANCE_A))
    db.conn.commit()
    lineage = _lineage(_refresh(engine, db, relation))
    assert lineage["source_refs_complete"] == 0 and "rumination_tension" in lineage["untracked_inputs"]
    assert adapter.call("will.state")["current"] == {"state": "withheld"}


def test_legacy_rows_without_lineage_proof_are_withheld(tmp_path, monkeypatch):
    db, relation, conversation, adapter, engine = _rig(tmp_path, monkeypatch)
    saved = _refresh(engine, db, relation)
    row = json.loads(db.conn.execute(
        "SELECT source_summary_json FROM agent_will_states WHERE id=?", (saved["id"],)).fetchone()[0])
    assert adapter.call("will.state")["current"]["state"] == "available"
    legacy_variants = (
        {k: v for k, v in row.items() if k != "source_lineage"},
        {**{k: v for k, v in row.items() if k != "source_lineage"},
         "source_refs": [f"conversation#{conversation}"]},
    )
    for legacy in legacy_variants:
        db.conn.execute("UPDATE agent_will_states SET source_summary_json=? WHERE id=?",
                        (json.dumps(legacy), saved["id"]))
        db.conn.commit()
        assert adapter.call("will.state")["current"] == {"state": "withheld"}


@pytest.mark.parametrize("flag,patch", [
    ("dream", ("_latest_dream", {"id": 1, "symbolic_theme": "t", "extracted_insight": "i"})),
    ("meta_consciousness", ("_latest_meta_consciousness", {"id": 1, "insight": "x"})),
    ("hobby", ("_latest_hobby", {"id": 1, "title": "x"})),
])
def test_untracked_inputs_make_the_lineage_incomplete_and_the_state_withheld(
        tmp_path, monkeypatch, flag, patch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    method, value = patch
    monkeypatch.setattr(engine, method, lambda *_a, **_k: dict(value))
    lineage = _lineage(_refresh(engine, db, relation))
    assert lineage["source_refs_complete"] == 0 and flag in lineage["untracked_inputs"]
    assert adapter.call("will.state")["current"] == {"state": "withheld"}


def test_world_cache_and_live_message_are_untracked(tmp_path, monkeypatch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    monkeypatch.setattr(engine, "_latest_world_state", lambda *_a, **_k: {"headline": "x"})
    lineage = _lineage(_refresh(engine, db, relation, current_user_message="live private text"))
    assert {"world", "current_user_message"} <= set(lineage["untracked_inputs"])
    assert adapter.call("will.state")["current"] == {"state": "withheld"}
    assert "live private text" not in json.dumps(adapter.call("will.state"))


def test_lineage_is_persisted_but_never_sent_to_the_llm_prompt(tmp_path, monkeypatch):
    import will_engine

    db, relation, conversation, adapter, engine = _rig(tmp_path, monkeypatch)
    monkeypatch.undo()  # keep the real LLM path; only the provider call is faked
    monkeypatch.setattr(engine, "_latest_world_state", lambda *_a, **_k: {})
    prompts = []

    def _fake_llm(*args, **kwargs):
        prompts.append(" ".join(str(a) for a in args) + " ".join(str(v) for v in kwargs.values()))
        return json.dumps({
            "saber_score": 0.5, "relacionar_score": 0.3, "expressar_score": 0.2,
            "dominant_will": "saber", "secondary_will": "relacionar",
            "constrained_will": "expressar", "will_conflict": "c",
            "attention_bias_note": "n", "daily_text": "t"})

    monkeypatch.setattr(will_engine, "get_llm_response", _fake_llm)
    saved = _refresh(engine, db, relation)
    assert saved["status"] != "fallback" and prompts, "the real LLM path must have been used"
    prompt = prompts[0]
    for leaked in ("source_lineage", "untracked_inputs", "source_refs_complete",
                   f"conversation#{conversation}"):
        assert leaked not in prompt
    # The judgement payload keeps exactly the pre-lineage source_summary keys.
    assert '"has_dream": 0' in prompt and '"message_signal_count"' in prompt
    stored = json.loads(db.conn.execute(
        "SELECT source_summary_json FROM agent_will_states WHERE id=?",
        (saved["id"],)).fetchone()[0])
    assert stored["source_lineage"]["source_refs"] == [f"conversation#{conversation}"]
    assert stored["source_lineage"]["source_refs_complete"] == 1
    current = adapter.call("will.state")["current"]
    assert current["state"] == "available" and current["epistemic_status"] == "validated_deliberation"


def test_lineage_never_survives_into_a_run_whose_builder_does_not_report_it(tmp_path, monkeypatch):
    db, relation, _, adapter, engine = _rig(tmp_path, monkeypatch)
    _refresh(engine, db, relation, cycle="c1")
    real = engine._build_source_payload

    def _builder_without_lineage(*args, **kwargs):
        payload = real(*args, **kwargs)
        engine._candidate_source_lineage = None  # a custom builder that reports nothing
        return payload

    monkeypatch.setattr(engine, "_build_source_payload", _builder_without_lineage)
    saved = _refresh(engine, db, relation, cycle="c2")
    assert "source_lineage" not in saved["source_summary"]
    assert adapter.call("will.state")["current"] == {"state": "withheld"}
