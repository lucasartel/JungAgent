"""Synthetic scope and provenance checks for phase result reads."""
import json
import sqlite3
import threading

from engines.cycle_phase_context import phase_context_items
from core.db.derived_corrections import ensure_schema, load_target
from consciousness_loop import ConsciousnessLoopManager
from tests.m2_transport_identity_support import _db, _register


def test_additive_migration_keeps_legacy_provenance_unknown(tmp_path):
    from core.database import HybridDatabaseManager

    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "old.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = "legacy"
    db.conn.executescript("""
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT, cycle_id TEXT, agent_instance TEXT NOT NULL,
            phase TEXT NOT NULL, trigger_name TEXT, trigger_source TEXT, started_at DATETIME,
            completed_at DATETIME, duration_ms INTEGER, status TEXT NOT NULL, input_summary TEXT,
            output_summary TEXT, artifacts_created_json TEXT, warnings_json TEXT, errors_json TEXT,
            metrics_json TEXT, raw_result_json TEXT, source_refs TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO consciousness_loop_phase_results (agent_instance,phase,status,source_refs)
        VALUES ('legacy','identity','success',NULL);
    """)
    db._init_sqlite_schema()
    row = db.conn.execute("SELECT source_refs,source_empty_reason,source_refs_complete,source_privacy_uncertain "
                          "FROM consciousness_loop_phase_results").fetchone()
    assert row["source_refs"] is None
    assert row["source_empty_reason"] is None
    assert row["source_refs_complete"] == 0
    assert row["source_privacy_uncertain"] is None


def _conversation(db, *, user, relation, instance):
    cur = db.conn.execute(
        "INSERT INTO conversations (user_id,user_name,user_input,ai_response,relation_id,agent_instance) "
        "VALUES (?,?,?,?,?,?)", (user, user, "synthetic", "synthetic", relation, instance),
    )
    return cur.lastrowid


def _phase(db, instance, phase, refs, relation=None, participant=None):
    db.conn.execute(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,output_summary,source_refs,source_refs_complete,"
        "source_owner_relation,source_owner_participant) VALUES (?,?,?,?,?,1,?,?)",
        (instance, phase, "success", "synthetic phase result", json.dumps(refs) if refs is not None else None,
         relation, participant),
    )
    return db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_phase_sources_are_instance_scoped_and_dreams_and_nulls_are_hidden(tmp_path):
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance="cycle_a")
    rel_a2 = _register(db, "bob", instance="cycle_a")
    rel_b = _register(db, "carol", instance="cycle_b")
    conv = _conversation(db, user="alice", relation=rel_a, instance="cycle_a")
    phase_id = _phase(db, "cycle_a", "world", [f"conversation#{conv}"], rel_a, "alice")
    # Even an accessible source cannot authorize a result whose owner is
    # another Relation or unknown.
    _phase(db, "cycle_a", "work", [f"conversation#{conv}"], rel_a2, "bob")
    _phase(db, "cycle_a", "will", [f"conversation#{conv}"])
    _phase(db, "cycle_a", "identity", None)  # legacy/unknown provenance
    _phase(db, "cycle_a", "hobby", ["invalid-source"])
    _phase(db, "cycle_a", "work", [f"conversation#{conv}", "invalid-source"])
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
    assert alice["status"]["source_unavailable"] == 0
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
    # Relation B must not discover A's private correction.
    blocked_for_bob = phase_context_items(
        db, instance="cycle_a", relation=rel_a2,
        participant="bob", focus="", limit=10,
    )
    assert blocked_for_bob["items"] == []
    assert blocked_for_bob["status"]["correction_withheld"] == 0
    blocked_for_carol = phase_context_items(
        db, instance="cycle_b", relation=rel_b,
        participant="carol", focus="", limit=10,
    )
    assert blocked_for_carol["status"]["correction_withheld"] == 0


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
    result.update({"phase": "hobby", "source_refs": [],
                   "source_empty_reason": {"code": "no_world_hobby_seeds"}})
    manager._save_phase_result(result, register_post_commit=False)
    result.update({"phase": "work", "source_refs": None, "source_empty_reason": None})
    manager._save_phase_result(result, register_post_commit=False)
    rows = db.conn.execute(
        "SELECT source_refs, source_empty_reason FROM consciousness_loop_phase_results "
        "WHERE agent_instance=? ORDER BY id", ("cycle_writer",),
    ).fetchall()
    assert json.loads(rows[1]["source_refs"]) == []
    assert json.loads(rows[1]["source_empty_reason"]) == {"code": "no_world_hobby_seeds"}
    assert rows[2]["source_refs"] is None
    assert rows[2]["source_empty_reason"] is None


def test_private_rows_do_not_push_authorized_results_out_of_the_window(tmp_path):
    db = _db(tmp_path)
    alice_relation = _register(db, "alice", instance="cycle_window")
    bob_relation = _register(db, "bob", instance="cycle_window")
    alice_conv = _conversation(db, user="alice", relation=alice_relation, instance="cycle_window")
    bob_conv = _conversation(db, user="bob", relation=bob_relation, instance="cycle_window")
    alice_phase = _phase(db, "cycle_window", "world", [f"conversation#{alice_conv}"], alice_relation, "alice")
    for _ in range(5):
        _phase(db, "cycle_window", "world", [f"conversation#{bob_conv}"], bob_relation, "bob")
    db.conn.commit()
    result = phase_context_items(db, instance="cycle_window", relation=alice_relation,
                                 participant="alice", focus="", limit=1)
    assert [item["item_id"] for item in result["items"]] == [alice_phase]
    assert result["status"]["source_unavailable"] == 0


def test_dreams_on_caps_common_items_and_scan_work_with_few_dream_phases(tmp_path, monkeypatch):
    import engines.cycle_phase_context as cpc

    db = _db(tmp_path)
    instance = "cycle_cap"
    rel = _register(db, "alice", instance=instance)
    conv = _conversation(db, user="alice", relation=rel, instance=instance)
    db.conn.execute(
        "INSERT OR IGNORE INTO agent_instances (instance_id, display_name, status, "
        "created_at, updated_at) VALUES (?, ?, 'active', datetime('now'), datetime('now'))",
        (instance, instance),
    )
    db.conn.execute(
        "UPDATE agent_instances SET dream_reading_enabled=1 WHERE instance_id=?",
        (instance,),
    )
    dream_id = db.conn.execute(
        "INSERT INTO agent_dreams (user_id, agent_instance, ownership_class, origin_class, "
        "origin_relation_id, origin_participant_user_id, source_refs_json, provenance_json, "
        "dream_content, symbolic_theme, extracted_insight, status) "
        "VALUES ('alice', ?, 'instance_global', 'relation_private', ?, 'alice', ?, '{}', "
        "'sonho', 'tema', 'insight', 'pending')",
        (instance, rel, json.dumps([f"conversation#{conv}"])),
    ).lastrowid
    # Insert one dream-derived phase (fewer than MAX_DREAM_PHASES = 2) and more
    # common valid phases than MAX_SCAN_ROWS to prove both list and scan caps.
    dream_phase = _phase(db, instance, "identity", [f"dream#{dream_id}"], rel, "alice")
    total_common = cpc.MAX_SCAN_ROWS + 40
    db.conn.executemany(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,output_summary,source_refs,source_refs_complete,"
        "source_owner_relation,source_owner_participant) VALUES (?,?,?,?,?,1,?,?)",
        [
            (instance, "world", "success", "synthetic phase result",
             json.dumps([f"conversation#{conv}"]), rel, "alice")
            for _ in range(total_common)
        ],
    )
    db.conn.commit()

    calls = 0
    real_trace = cpc.trace_phase_sources

    def spy_trace(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_trace(*args, **kwargs)

    monkeypatch.setattr(cpc, "trace_phase_sources", spy_trace)
    result = phase_context_items(db, instance=instance, relation=rel,
                                 participant="alice", focus="", limit=3)
    assert len(result["items"]) == 3
    assert result["dream_items"] == []
    assert calls == cpc.MAX_SCAN_ROWS

    # Adding a recent dream-derived phase (still fewer than MAX_DREAM_PHASES)
    # surfaces it in dream_items without growing `items` past `limit`.
    recent_dream_phase = _phase(db, instance, "identity", [f"dream#{dream_id}"], rel, "alice")
    db.conn.commit()
    calls = 0
    result_with_one = phase_context_items(db, instance=instance, relation=rel,
                                          participant="alice", focus="", limit=3)
    assert len(result_with_one["items"]) == 3
    assert [i["item_id"] for i in result_with_one["dream_items"]] == [recent_dream_phase]
    assert result_with_one["dream_items"][0]["contains_dream_lineage"] is True
    assert result_with_one["dream_items"][0]["epistemic_status"] == "symbolic_dream"
    assert calls == cpc.MAX_SCAN_ROWS

    # A second dream-derived phase lets the scan stop early as soon as both
    # `limit` common items and `MAX_DREAM_PHASES` dream items are filled.
    second_dream_phase = _phase(db, instance, "identity", [f"dream#{dream_id}"], rel, "alice")
    db.conn.executemany(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,output_summary,source_refs,source_refs_complete,"
        "source_owner_relation,source_owner_participant) VALUES (?,?,?,?,?,1,?,?)",
        [
            (instance, "world", "success", "synthetic phase result",
             json.dumps([f"conversation#{conv}"]), rel, "alice")
            for _ in range(3)
        ],
    )
    db.conn.commit()
    calls = 0
    result_with_two = phase_context_items(db, instance=instance, relation=rel,
                                          participant="alice", focus="", limit=3)
    assert len(result_with_two["items"]) == 3
    assert [i["item_id"] for i in result_with_two["dream_items"]] == [
        second_dream_phase, recent_dream_phase
    ]
    assert calls == 5
    assert dream_phase not in [i["item_id"] for i in result_with_two["dream_items"]]

    # With the switch off, the scan still stops immediately at `limit`.
    db.conn.execute(
        "UPDATE agent_instances SET dream_reading_enabled=0 WHERE instance_id=?",
        (instance,),
    )
    db.conn.commit()
    calls = 0
    off = phase_context_items(db, instance=instance, relation=rel,
                              participant="alice", focus="", limit=3)
    assert len(off["items"]) == 3
    assert off["dream_items"] == []
    assert calls == 3


def test_dreams_off_preserves_older_valid_item_past_max_scan_rows(tmp_path):
    import engines.cycle_phase_context as cpc

    db = _db(tmp_path)
    instance = "cycle_off_unbounded"
    rel = _register(db, "alice", instance=instance)
    conv = _conversation(db, user="alice", relation=rel, instance=instance)
    db.conn.execute(
        "INSERT OR IGNORE INTO agent_instances (instance_id, display_name, status, "
        "created_at, updated_at) VALUES (?, ?, 'active', datetime('now'), datetime('now'))",
        (instance, instance),
    )
    db.conn.execute(
        "UPDATE agent_instances SET dream_reading_enabled=0 WHERE instance_id=?",
        (instance,),
    )
    # Older valid common item matching focus.
    older_valid = db.conn.execute(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,output_summary,source_refs,source_refs_complete,"
        "source_owner_relation,source_owner_participant) VALUES (?,?,?,?,?,1,?,?)",
        (instance, "world", "success", "alvo antigo valido",
         json.dumps([f"conversation#{conv}"]), rel, "alice"),
    ).lastrowid
    # Insert > MAX_SCAN_ROWS newer rows rejected by source, focus, and correction.
    invalid_count = cpc.MAX_SCAN_ROWS - 2
    unfocused_count = 3
    withheld_count = 2
    db.conn.executemany(
        "INSERT INTO consciousness_loop_phase_results "
        "(agent_instance,phase,status,output_summary,source_refs,source_refs_complete,"
        "source_owner_relation,source_owner_participant) VALUES (?,?,?,?,?,1,?,?)",
        [
            (instance, "world", "success", "alvo fonte invalida",
             json.dumps(["invalid-source"]), rel, "alice")
            for _ in range(invalid_count)
        ] + [
            (instance, "world", "success", "assunto diferente",
             json.dumps([f"conversation#{conv}"]), rel, "alice")
            for _ in range(unfocused_count)
        ],
    )
    db.conn.commit()
    ensure_schema(db)
    for idx in range(withheld_count):
        withheld_id = db.conn.execute(
            "INSERT INTO consciousness_loop_phase_results "
            "(agent_instance,phase,status,output_summary,source_refs,source_refs_complete,"
            "source_owner_relation,source_owner_participant) VALUES (?,?,?,?,?,1,?,?)",
            (instance, "world", "success", "alvo retido",
             json.dumps([f"conversation#{conv}"]), rel, "alice"),
        ).lastrowid
        correction_id = db.conn.execute(
            "INSERT INTO derived_corrections "
            "(agent_instance,origin_relation_id,user_id,idempotency_key,action,"
            "target_kind,target_id,reason,status,created_at,updated_at) "
            "VALUES (?,?,'alice',?,'correction','cycle_phase',?,'synthetic',"
            "'pending_reconciliation','now','now')",
            (instance, rel, f"off-cap-{idx}", withheld_id),
        ).lastrowid
        db.conn.execute(
            "INSERT INTO derived_correction_impacts "
            "(correction_id,agent_instance,origin_relation_id,record_kind,"
            "record_id,role,state,created_at,updated_at) "
            "VALUES (?,?,?,'cycle_phase',?,'source','pending','now','now')",
            (correction_id, instance, rel, withheld_id),
        )
    db.conn.commit()

    # With dream reading off, scanning stays unbounded and finds the older item.
    off = phase_context_items(db, instance=instance, relation=rel,
                              participant="alice", focus="alvo", limit=1)
    assert [item["item_id"] for item in off["items"]] == [older_valid]
    assert off["dream_items"] == []
    assert off["status"]["correction_withheld"] == withheld_count
    assert off["status"]["omitted_by_focus_or_window"] == unfocused_count

    # With dream reading on, MAX_SCAN_ROWS still bounds the query and loop.
    db.conn.execute(
        "UPDATE agent_instances SET dream_reading_enabled=1 WHERE instance_id=?",
        (instance,),
    )
    db.conn.commit()
    on = phase_context_items(db, instance=instance, relation=rel,
                             participant="alice", focus="alvo", limit=1)
    assert on["items"] == []
    assert on["dream_items"] == []
    assert on["status"]["correction_withheld"] == withheld_count
    assert on["status"]["omitted_by_focus_or_window"] == unfocused_count
