"""Regression tests for resumable token index backfill on legacy SQLite upgrades."""
from __future__ import annotations

from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    create_experience,
    ensure_schema,
)
from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase


def test_initial_token_index_backfill_recovers_after_interruption_and_reopen(
    tmp_path, monkeypatch
):
    """Upgrading a pre-existing DB resumes token backfill cleanly after mid-migration crash."""
    import core.db.interiority_store as store

    db_path = str(tmp_path / "legacy_upgrade.db")
    db = OfflineSQLiteDatabase(db_path, agent_instance="inst_legacy")
    alice = setup_scope(db, instance_id="inst_legacy", participant="alice")
    alice_ref = f"conversation#{alice['conversation_id']}"
    ensure_schema(db)

    admitted_ids: list[int] = []
    for idx in range(12):
        exp = create_experience(
            db,
            agent_instance="inst_legacy",
            user_id="alice",
            origin_relation_id=alice["relation_id"],
            origin_class="relation_private",
            idempotency_key=f"legacy-adm-{idx}",
            content=f"Registro legado {idx} com termo unico legado_{idx:02d} compartilhado.",
            source_refs=[alice_ref],
            anchor_support={"supported": True, "refs": {alice_ref: "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED,
            refusal_reason=None,
            pending_review=False,
        )
        admitted_ids.append(int(exp["id"]))

    refused_exp = create_experience(
        db,
        agent_instance="inst_legacy",
        user_id="alice",
        origin_relation_id=alice["relation_id"],
        origin_class="relation_private",
        idempotency_key="legacy-refused",
        content="Experiencia recusada nunca deve entrar no indice legado_recusado.",
        source_refs=[alice_ref],
        anchor_support={"supported": False, "refs": {}},
        lifecycle_state="refused",
        refusal_reason="no_anchor",
        pending_review=False,
    )

    # Simulate a pre-upgrade DB: drop token/anchor index tables, triggers, and progress state.
    for (trig_name,) in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_int_anc_%'"
    ).fetchall():
        db.conn.execute(f"DROP TRIGGER IF EXISTS {trig_name}")
    db.conn.execute("DROP TABLE interiority_experience_tokens")
    db.conn.execute("DROP TABLE interiority_experience_anchor_refs")
    db.conn.execute("DROP TABLE interiority_index_state")
    db.conn.commit()
    db.close()

    # Phase 1: crash BEFORE batch 1 commits (table is already created by DDL before DML).
    orig_index_fn = store._index_experience_tokens
    monkeypatch.setattr(store, "_TOKEN_BACKFILL_BATCH_SIZE", 4)

    def _crash_immediately(*args, **kwargs):
        raise RuntimeError("simulated_crash_before_first_batch")

    monkeypatch.setattr(store, "_index_experience_tokens", _crash_immediately)
    db_crash1 = OfflineSQLiteDatabase(db_path, agent_instance="inst_legacy")
    try:
        try:
            ensure_schema(db_crash1)
            assert False, "expected simulated crash before first batch"
        except RuntimeError as exc:
            assert "simulated_crash_before_first_batch" in str(exc)
        # Table exists even though backfill did not finish.
        assert db_crash1.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='interiority_experience_tokens'"
        ).fetchone() is not None
        assert db_crash1.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_tokens"
        ).fetchone()[0] == 0
    finally:
        db_crash1.close()

    # Phase 2: reopen, complete batch 1 (4 rows), then crash halfway through batch 2 (6th row).
    calls = {"count": 0}

    def _crash_in_second_batch(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 6:
            raise RuntimeError("simulated_crash_mid_batch_2")
        return orig_index_fn(*args, **kwargs)

    monkeypatch.setattr(store, "_index_experience_tokens", _crash_in_second_batch)
    db_crash2 = OfflineSQLiteDatabase(db_path, agent_instance="inst_legacy")
    try:
        try:
            ensure_schema(db_crash2)
            assert False, "expected simulated crash in batch 2"
        except RuntimeError as exc:
            assert "simulated_crash_mid_batch_2" in str(exc)
        state = db_crash2.conn.execute(
            "SELECT last_experience_id, completed FROM interiority_index_state"
            " WHERE index_name = 'experience_tokens'"
        ).fetchone()
        assert state is not None
        assert int(state[0]) == admitted_ids[3]
        assert int(state[1]) == 0
        # Batch 2 was rolled back; only the first 4 experiences have tokens so far.
        indexed_exp_ids = {
            int(row[0])
            for row in db_crash2.conn.execute(
                "SELECT DISTINCT experience_id FROM interiority_experience_tokens"
            ).fetchall()
        }
        assert indexed_exp_ids == set(admitted_ids[:4])
    finally:
        db_crash2.close()

    # Phase 3: reopen cleanly and confirm backfill resumes from id > admitted_ids[3] to completion.
    monkeypatch.setattr(store, "_index_experience_tokens", orig_index_fn)
    db_recovered = OfflineSQLiteDatabase(db_path, agent_instance="inst_legacy")
    try:
        ensure_schema(db_recovered)
        final_state = db_recovered.conn.execute(
            "SELECT last_experience_id, completed FROM interiority_index_state"
            " WHERE index_name = 'experience_tokens'"
        ).fetchone()
        assert final_state is not None
        assert int(final_state[0]) == admitted_ids[-1]
        assert int(final_state[1]) == 1

        indexed_exp_ids = {
            int(row[0])
            for row in db_recovered.conn.execute(
                "SELECT DISTINCT experience_id FROM interiority_experience_tokens"
            ).fetchall()
        }
        assert indexed_exp_ids == set(admitted_ids)
        assert int(refused_exp["id"]) not in indexed_exp_ids

        # Focus search recovers both the first and the last legacy experience.
        first_hit = store.list_experiences_in_scope(
            db_recovered,
            "origin_relation_id = ?",
            ("inst_legacy", alice["relation_id"]),
            1,
            focus="legado_00",
            relation_id=alice["relation_id"],
        )
        last_hit = store.list_experiences_in_scope(
            db_recovered,
            "origin_relation_id = ?",
            ("inst_legacy", alice["relation_id"]),
            1,
            focus="legado_11",
            relation_id=alice["relation_id"],
        )
        assert [item["id"] for item in first_hit] == [admitted_ids[0]]
        assert [item["id"] for item in last_hit] == [admitted_ids[-1]]
    finally:
        db_recovered.close()
