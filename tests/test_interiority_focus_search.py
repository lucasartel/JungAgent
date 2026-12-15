"""Regression tests for indexed experience focus search and withheld-content privacy.

Covers PR #156 review findings:
1. Content withheld due to invalid/unauthorized anchors must never influence
   focus-search ordering, inclusion, or truncation.
2. Focus search over admitted experiences uses bounded indexed lookups and
   recovers old pertinent records across large histories without full scans.
3. Relation erasure removes derived rows from ``interiority_experience_tokens``.
"""
from __future__ import annotations

from core.db.erase import erase_relation, verify_relation_erase
from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    create_experience,
    ensure_schema,
)
from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase


def test_withheld_content_after_source_auth_loss_does_not_influence_focus_slice(tmp_path):
    """After a source loses authorization, its withheld text must not alter ranking or slice."""
    db = OfflineSQLiteDatabase(str(tmp_path / "focus_privacy.db"), agent_instance="inst_priv")
    try:
        alice = setup_scope(db, instance_id="inst_priv", participant="alice")
        carol = setup_scope(db, instance_id="inst_priv", participant="carol")
        adapter = alice["adapter"]
        claims = alice["claims"]

        # Create a second live conversation owned by alice that will later lose authorization.
        db.conn.execute(
            "INSERT INTO conversations "
            "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("alice", "alice", "fonte privada original", "ok", alice["relation_id"], "inst_priv"),
        )
        db.conn.commit()
        revoked_conv_id = int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        revoked_ref = f"conversation#{revoked_conv_id}"
        valid_ref = f"conversation#{alice['conversation_id']}"

        exp_valid_old = adapter.call("experience.intake", {
            **claims,
            "content": "nota antiga valida sobre criptograma",
            "source_refs": [valid_ref],
            "idempotency_key": "priv-exp-valid-old",
        })
        exp_secret = adapter.call("experience.intake", {
            **claims,
            "content": "criptograma confidencial zircao exclusiva",
            "source_refs": [revoked_ref],
            "idempotency_key": "priv-exp-secret",
        })
        exp_n1 = adapter.call("experience.intake", {
            **claims,
            "content": "registro neutro recente um",
            "source_refs": [valid_ref],
            "idempotency_key": "priv-exp-n1",
        })
        exp_n2 = adapter.call("experience.intake", {
            **claims,
            "content": "registro neutro recente dois",
            "source_refs": [valid_ref],
            "idempotency_key": "priv-exp-n2",
        })

        # Before losing authorization, exp_secret matches both tokens and ranks #1.
        before = adapter.call("context.retrieve", {
            **claims,
            "focus": "zircao exclusiva",
            "limit": 2,
        })
        assert [it["item_id"] for it in before["items"]] == [
            exp_secret["experience_id"],
            exp_n2["experience_id"],
        ]
        assert before["items"][0]["anchor_valid"] is True
        assert "zircao" in str(before["items"][0]["content"])

        # Source loses authorization (conversation now belongs to another relation/participant).
        db.conn.execute(
            "UPDATE conversations SET user_id = ?, relation_id = ? WHERE id = ?",
            ("carol", carol["relation_id"], revoked_conv_id),
        )
        db.conn.commit()

        # Comparing focus matching withheld tokens vs an unrelated focus at limit=2:
        # both slices MUST be identical (withheld text cannot pull exp_secret into the slice).
        after_secret_focus = adapter.call("context.retrieve", {
            **claims,
            "focus": "zircao exclusiva",
            "limit": 2,
        })
        after_unrelated_focus = adapter.call("context.retrieve", {
            **claims,
            "focus": "termo_inexistente_xyz",
            "limit": 2,
        })
        assert [it["item_id"] for it in after_secret_focus["items"]] == [
            exp_n2["experience_id"],
            exp_n1["experience_id"],
        ]
        assert [it["item_id"] for it in after_secret_focus["items"]] == [
            it["item_id"] for it in after_unrelated_focus["items"]
        ]
        assert after_secret_focus["truncated"] == after_unrelated_focus["truncated"]

        # At limit=5, exp_secret only appears at its pure recency position with content=None.
        full_secret_focus = adapter.call("context.retrieve", {
            **claims,
            "focus": "zircao exclusiva",
            "limit": 5,
        })
        full_unrelated_focus = adapter.call("context.retrieve", {
            **claims,
            "focus": "termo_inexistente_xyz",
            "limit": 5,
        })
        assert [it["item_id"] for it in full_secret_focus["items"]] == [
            exp_n2["experience_id"],
            exp_n1["experience_id"],
            exp_secret["experience_id"],
            exp_valid_old["experience_id"],
        ]
        assert [it["item_id"] for it in full_secret_focus["items"]] == [
            it["item_id"] for it in full_unrelated_focus["items"]
        ]
        withheld_item = next(
            it for it in full_secret_focus["items"]
            if it["item_id"] == exp_secret["experience_id"]
        )
        assert withheld_item["content"] is None
        assert withheld_item["anchor_valid"] is False
        assert withheld_item["anchor_support"]["refs"][revoked_ref] == "unauthorized"

        # Mixed focus ("criptograma zircao"): valid exp_valid_old (1 token) MUST rank #1,
        # never displaced by unauthorized exp_secret (which had 2 withheld tokens).
        mixed = adapter.call("context.retrieve", {
            **claims,
            "focus": "criptograma zircao",
            "limit": 2,
        })
        assert [it["item_id"] for it in mixed["items"]] == [
            exp_valid_old["experience_id"],
            exp_n2["experience_id"],
        ]
        assert mixed["items"][0]["anchor_valid"] is True
    finally:
        db.close()


def test_indexed_focus_search_recovers_old_record_with_bounded_work_in_large_history(tmp_path):
    """Old pertinent record stays recoverable across 350 distractors via covering token index."""
    db = OfflineSQLiteDatabase(str(tmp_path / "focus_large.db"), agent_instance="inst_large")
    try:
        alice = setup_scope(db, instance_id="inst_large", participant="alice")
        carol = setup_scope(db, instance_id="inst_large", participant="carol")
        ensure_schema(db)

        alice_ref = f"conversation#{alice['conversation_id']}"
        carol_ref = f"conversation#{carol['conversation_id']}"

        old_target = create_experience(
            db,
            agent_instance="inst_large",
            user_id="alice",
            origin_relation_id=alice["relation_id"],
            origin_class="relation_private",
            idempotency_key="large-old-target",
            content="Decisao antiga essencial sobre protocolo quantico de auditoria.",
            source_refs=[alice_ref],
            anchor_support={"supported": True, "refs": {alice_ref: "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED,
            refusal_reason=None,
            pending_review=False,
        )

        # Insert 350 newer distractors in alice's scope.
        for idx in range(350):
            create_experience(
                db,
                agent_instance="inst_large",
                user_id="alice",
                origin_relation_id=alice["relation_id"],
                origin_class="relation_private",
                idempotency_key=f"large-distractor-{idx}",
                content=f"Registro rotineiro numero {idx} sobre cafe e clima diario.",
                source_refs=[alice_ref],
                anchor_support={"supported": True, "refs": {alice_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )

        # Insert 150 experiences matching the target keywords in CAROL's relation to ensure
        # another relation's volume never starves alice's per-relation indexed lookup.
        for idx in range(150):
            create_experience(
                db,
                agent_instance="inst_large",
                user_id="carol",
                origin_relation_id=carol["relation_id"],
                origin_class="relation_private",
                idempotency_key=f"carol-overlap-{idx}",
                content=f"Nota de carol {idx} sobre protocolo quantico de auditoria.",
                source_refs=[carol_ref],
                anchor_support={"supported": True, "refs": {carol_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )

        # Verify SQLite uses COVERING INDEX without temp B-tree for per-relation token lookup.
        plan = [
            row[3]
            for row in db.conn.execute(
                "EXPLAIN QUERY PLAN "
                "SELECT experience_id FROM interiority_experience_tokens "
                "WHERE agent_instance = ? AND origin_relation_id = ? AND token = ? "
                "ORDER BY experience_id DESC LIMIT 64",
                ("inst_large", alice["relation_id"], "quantico"),
            ).fetchall()
        ]
        assert any("COVERING INDEX" in step for step in plan)
        assert not any("TEMP B-TREE" in step for step in plan)

        traced_sql: list[str] = []
        db.conn.set_trace_callback(traced_sql.append)
        try:
            ctx = alice["adapter"].call("context.retrieve", {
                **alice["claims"],
                "focus": "protocolo quantico",
                "limit": 3,
            })
        finally:
            db.conn.set_trace_callback(None)

        exp_items = [it for it in ctx["items"] if it["item_kind"] == "experience"]
        assert exp_items[0]["item_id"] == old_target["id"]
        assert exp_items[0]["anchor_valid"] is True
        assert "quantico" in str(exp_items[0]["content"])

        # Confirm bounded work: no OFFSET pagination loop over interiority_experiences.
        exp_queries = [
            sql for sql in traced_sql
            if "FROM interiority_experiences" in sql and "COUNT(*)" not in sql
        ]
        assert len(exp_queries) <= 2
        assert all("OFFSET" not in sql.upper() for sql in exp_queries)

        # Verify Relation erasure removes derived token rows for alice without touching carol.
        erase_relation(db.conn, alice["relation_id"])
        assert verify_relation_erase(db.conn, alice["relation_id"]) == {}
        alice_tokens = db.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_tokens WHERE origin_relation_id = ?",
            (alice["relation_id"],),
        ).fetchone()[0]
        carol_tokens = db.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_tokens WHERE origin_relation_id = ?",
            (carol["relation_id"],),
        ).fetchone()[0]
        assert alice_tokens == 0
        assert carol_tokens > 0
    finally:
        db.close()


def test_withheld_blocked_and_out_of_scope_records_do_not_displace_authorized_results_at_candidate_limits(
    tmp_path, monkeypatch
):
    """Out-of-scope, correction-blocked, and invalid-anchor records cannot occupy candidate limits."""
    import core.db.interiority_store as store
    from core.db.derived_corrections import ensure_schema as ensure_correction_schema

    def _run_direct_case(db_file: str, *, add_noise: bool):
        db = OfflineSQLiteDatabase(db_file, agent_instance="inst_cap")
        try:
            alice = setup_scope(db, instance_id="inst_cap", participant="alice")
            valid_ref = f"conversation#{alice['conversation_id']}"
            ensure_schema(db)

            # Two authorized target records (best matches 2 tokens, second matches 1).
            auth_second = create_experience(
                db,
                agent_instance="inst_cap",
                user_id="alice",
                origin_relation_id=alice["relation_id"],
                origin_class="relation_private",
                idempotency_key="cap-auth-second",
                content="Nota autorizada antiga sobre zircao comum.",
                source_refs=[valid_ref],
                anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )
            auth_best = create_experience(
                db,
                agent_instance="inst_cap",
                user_id="alice",
                origin_relation_id=alice["relation_id"],
                origin_class="relation_private",
                idempotency_key="cap-auth-best",
                content="Nota autorizada principal sobre zircao exclusiva.",
                source_refs=[valid_ref],
                anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )
            invalid_ids: set[int] = set()
            blocked_ids: set[int] = set()
            if add_noise:
                # 1) Out-of-scope records under restrictive visibility (origin_class=instance_global).
                for idx in range(10):
                    create_experience(
                        db,
                        agent_instance="inst_cap",
                        user_id="alice",
                        origin_relation_id=None,
                        origin_class="instance_global",
                        idempotency_key=f"cap-oos-{idx}",
                        content=f"Global fora do escopo {idx} zircao exclusiva.",
                        source_refs=[valid_ref],
                        anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                        lifecycle_state=EXPERIENCE_ADMITTED,
                        refusal_reason=None,
                        pending_review=False,
                    )
                # 2) Correction-blocked records (newer IDs matching both tokens).
                for idx in range(10):
                    blk = create_experience(
                        db,
                        agent_instance="inst_cap",
                        user_id="alice",
                        origin_relation_id=alice["relation_id"],
                        origin_class="relation_private",
                        idempotency_key=f"cap-blk-{idx}",
                        content=f"Bloqueado por correcao {idx} zircao exclusiva.",
                        source_refs=[valid_ref],
                        anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                        lifecycle_state=EXPERIENCE_ADMITTED,
                        refusal_reason=None,
                        pending_review=False,
                    )
                    blocked_ids.add(int(blk["id"]))
                # 3) Invalid-anchor records (newer IDs matching both tokens, rejected by focus_validator).
                for idx in range(10):
                    inv = create_experience(
                        db,
                        agent_instance="inst_cap",
                        user_id="alice",
                        origin_relation_id=alice["relation_id"],
                        origin_class="relation_private",
                        idempotency_key=f"cap-inv-{idx}",
                        content=f"Ancora invalida retida {idx} zircao exclusiva.",
                        source_refs=["conversation#999999"],
                        anchor_support={"supported": False, "refs": {"conversation#999999": "missing"}},
                        lifecycle_state=EXPERIENCE_ADMITTED,
                        refusal_reason=None,
                        pending_review=False,
                    )
                    invalid_ids.add(int(inv["id"]))

            # Tight candidate caps so unfiltered records would immediately saturate both limits.
            monkeypatch.setattr(store, "_MAX_TOKEN_CANDIDATES", 2)
            monkeypatch.setattr(store, "_MAX_CANDIDATE_ROWS", 2)
            results = store.list_experiences_in_scope(
                db,
                "origin_relation_id = ?",
                ("inst_cap", alice["relation_id"]),
                2,
                focus="zircao exclusiva",
                relation_id=alice["relation_id"],
                exclude_ids=blocked_ids,
                focus_validator=lambda item: int(item["id"]) not in invalid_ids,
            )
            return [item["idempotency_key"] for item in results]
        finally:
            db.close()

    clean_keys = _run_direct_case(str(tmp_path / "cap_clean.db"), add_noise=False)
    polluted_keys = _run_direct_case(str(tmp_path / "cap_polluted.db"), add_noise=True)
    assert clean_keys == ["cap-auth-best", "cap-auth-second"]
    assert polluted_keys == clean_keys

    # End-to-end through context.retrieve at default limits (per_token_limit=32) with >40 withheld/blocked rows.
    monkeypatch.undo()
    db_e2e = OfflineSQLiteDatabase(str(tmp_path / "cap_e2e.db"), agent_instance="inst_cap_e2e")
    try:
        ensure_correction_schema(db_e2e)
        alice = setup_scope(db_e2e, instance_id="inst_cap_e2e", participant="alice")
        carol = setup_scope(db_e2e, instance_id="inst_cap_e2e", participant="carol")
        adapter = alice["adapter"]
        claims = alice["claims"]
        valid_ref = f"conversation#{alice['conversation_id']}"

        db_e2e.conn.execute(
            "INSERT INTO conversations "
            "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("alice", "alice", "fonte revogada depois", "ok", alice["relation_id"], "inst_cap_e2e"),
        )
        db_e2e.conn.commit()
        revoked_conv_id = int(db_e2e.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
        revoked_ref = f"conversation#{revoked_conv_id}"

        auth_old = adapter.call("experience.intake", {
            **claims,
            "content": "Registro autorizado antigo sobre prisma selenita.",
            "source_refs": [valid_ref],
            "idempotency_key": "e2e-auth-old",
        })
        # 20 correction-blocked + 25 soon-to-be-unauthorized experiences (> default per_token_limit=32).
        for idx in range(20):
            blk = adapter.call("experience.intake", {
                **claims,
                "content": f"Registro bloqueado {idx} sobre prisma selenita.",
                "source_refs": [valid_ref],
                "idempotency_key": f"e2e-blk-{idx}",
            })
            adapter.call("correction.apply", {
                **claims,
                "idempotency_key": f"e2e-corr-{idx}",
                "action": "correction",
                "target_kind": "experience",
                "target_id": blk["experience_id"],
                "reason": "bloqueio de teste",
                "source_refs": [valid_ref],
            })
        for idx in range(25):
            adapter.call("experience.intake", {
                **claims,
                "content": f"Registro revogado {idx} sobre prisma selenita.",
                "source_refs": [revoked_ref],
                "idempotency_key": f"e2e-rev-{idx}",
            })
        # Revoke authorization on revoked_conv_id.
        db_e2e.conn.execute(
            "UPDATE conversations SET user_id = ?, relation_id = ? WHERE id = ?",
            ("carol", carol["relation_id"], revoked_conv_id),
        )
        db_e2e.conn.commit()

        traced_sql: list[str] = []
        db_e2e.conn.set_trace_callback(traced_sql.append)
        try:
            ctx = adapter.call("context.retrieve", {
                **claims,
                "focus": "prisma selenita",
                "limit": 2,
            })
        finally:
            db_e2e.conn.set_trace_callback(None)

        exp_items = [it for it in ctx["items"] if it["item_kind"] == "experience"]
        assert exp_items[0]["item_id"] == auth_old["experience_id"]
        assert exp_items[0]["anchor_valid"] is True
        assert "selenita" in str(exp_items[0]["content"])
        exp_and_token_queries = [
            sql for sql in traced_sql
            if (
                "FROM interiority_experiences" in sql
                or "FROM interiority_experience_tokens" in sql
            )
            and "COUNT(*)" not in sql
        ]
        assert exp_and_token_queries
        assert all("OFFSET" not in sql.upper() for sql in exp_and_token_queries)

        # Adversarial bound: capping _MAX_TOKEN_SCAN_ROWS caps work strictly.
        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 16)
        traced_bounded: list[str] = []
        db_e2e.conn.set_trace_callback(traced_bounded.append)
        try:
            store.list_experiences_in_scope(
                db_e2e,
                "origin_relation_id = ?",
                ("inst_cap_e2e", alice["relation_id"]),
                2,
                focus="prisma",
                relation_id=alice["relation_id"],
                focus_validator=lambda _item: False,
            )
        finally:
            db_e2e.conn.set_trace_callback(None)
        token_queries = [
            sql for sql in traced_bounded
            if "FROM interiority_experience_tokens" in sql
        ]
        assert len(token_queries) <= 4
        assert all("OFFSET" not in sql.upper() for sql in traced_bounded)
    finally:
        db_e2e.close()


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

    # Simulate a pre-upgrade DB: drop token index and progress tables while keeping experiences.
    db.conn.execute("DROP TABLE interiority_experience_tokens")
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
