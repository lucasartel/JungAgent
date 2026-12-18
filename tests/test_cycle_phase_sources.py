"""Synthetic scope and provenance checks for phase result reads."""
import json

from engines.cycle_phase_context import phase_context_items
from core.db.derived_corrections import ensure_schema, load_target
from consciousness_loop import ConsciousnessLoopManager
from tests.m2_transport_identity_support import _db, _register


def _conversation(db, *, user, relation, instance):
    cur = db.conn.execute(
        "INSERT INTO conversations (user_id,user_name,user_input,ai_response,relation_id,agent_instance) "
        "VALUES (?,?,?,?,?,?)", (user, user, "synthetic", "synthetic", relation, instance),
    )
    return cur.lastrowid


def _phase(db, instance, phase, refs):
    db.conn.execute(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,output_summary,source_refs) VALUES (?,?,?,?,?)",
        (instance, phase, "success", "synthetic phase result", json.dumps(refs) if refs is not None else None),
    )
    return db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_phase_sources_are_instance_scoped_and_dreams_and_nulls_are_hidden(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance="cycle_a")
    rel_a2 = _register(db, "bob", instance="cycle_a")
    rel_b = _register(db, "carol", instance="cycle_b")
    conv = _conversation(db, user="alice", relation=rel_a, instance="cycle_a")
    phase_id = _phase(db, "cycle_a", "world", [f"conversation#{conv}"])
    _phase(db, "cycle_a", "identity", None)  # legacy/unknown provenance
    _phase(db, "cycle_a", "dream", [f"conversation#{conv}"])
    db.conn.commit()

    alice = phase_context_items(db, instance="cycle_a", relation=rel_a,
                                participant="alice", focus="", limit=10)
    bob = phase_context_items(db, instance="cycle_a", relation=rel_a2,
                              participant="bob", focus="", limit=10)
    carol = phase_context_items(db, instance="cycle_b", relation=rel_b,
                                participant="carol", focus="", limit=10)
    assert [item["phase"] for item in alice["items"]] == ["world"]
    assert alice["items"][0]["anchor"].startswith("cycle_phase#cycle_a:world:")
    assert alice["status"]["source_unavailable"] == 1
    assert all(item["phase"] != "dream" for item in alice["items"])
    assert bob["items"] == []  # Relation B cannot read Relation A's private source
    assert carol["items"] == []  # no instance crossover

    # The new ledger kind resolves the instance-owned row without inventing a
    # Relation column on the phase result; the impact remains relation-scoped.
    assert load_target(db, "cycle_phase", phase_id, agent_instance="cycle_a",
                       origin_relation_id=rel_a)["phase"] == "world"
    ensure_schema(db)
    db.conn.execute(
        "INSERT INTO derived_corrections "
        "(agent_instance,origin_relation_id,user_id,idempotency_key,action,target_kind,target_id,reason,status,created_at,updated_at) "
        "VALUES ('cycle_a',?,'alice','phase-correction','correction','cycle_phase',?,'synthetic','pending_reconciliation','now','now')",
        (rel_a, phase_id),
    )
    correction_id = db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.conn.execute(
        "INSERT INTO derived_correction_impacts "
        "(correction_id,agent_instance,origin_relation_id,record_kind,record_id,role,state,created_at,updated_at) "
        "VALUES (?,?,?,'cycle_phase',?,'source','pending','now','now')",
        (correction_id, "cycle_a", rel_a, phase_id),
    )
    blocked = phase_context_items(db, instance="cycle_a", relation=rel_a,
                                  participant="alice", focus="", limit=10)
    assert blocked["items"] == []
    assert blocked["status"]["correction_withheld"] == 1
    # A correction created by Relation A withholds an instance-owned phase
    # result for Relation B of the same instance as well.
    blocked_for_bob = phase_context_items(
        db, instance="cycle_a", relation=rel_a2,
        participant="bob", focus="", limit=10,
    )
    assert blocked_for_bob["items"] == []
    assert blocked_for_bob["status"]["correction_withheld"] == 1


def test_phase_result_writer_persists_explicit_sources_and_legacy_null(tmp_path):
    db = _db(tmp_path)
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = db
    manager.agent_instance = "cycle_writer"
    result = {
        "cycle_id": "synthetic", "phase": "identity", "trigger_name": "test",
        "trigger_source": "synthetic", "started_at": "now", "completed_at": "now",
        "duration_ms": 1, "status": "success", "input_summary": "synthetic",
        "output_summary": "synthetic result", "artifacts_created": [],
        "warnings": [], "errors": [], "metrics": {}, "raw_result": {},
        "source_refs": ["conversation#1"],
    }
    manager._save_phase_result(result, register_post_commit=False)
    saved = db.conn.execute(
        "SELECT source_refs FROM consciousness_loop_phase_results WHERE agent_instance=?",
        ("cycle_writer",),
    ).fetchone()[0]
    assert json.loads(saved) == ["conversation#1"]
