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


def _measure_vm_steps(conn, fn):
    steps = [0]

    def _on_step() -> int:
        steps[0] += 1
        return 0

    conn.set_progress_handler(_on_step, 1)
    try:
        result = fn()
    finally:
        conn.set_progress_handler(None, 0)
    return result, steps[0]


def test_same_scope_and_topic_stale_revalidation_respects_caps_and_withholds_contradicted(
    tmp_path, monkeypatch
):
    """Benign-edited valid rows keep exact IDs/order on query #1 under caps=8 across Unicode & stale=1 batches."""
    import core.db.interiority_store as store
    from core.db.derived_corrections import ensure_schema as ensure_correction_schema
    from core.db.interiority_polarity_sql import encode_polarity_claims_json
    from core.db.interiority_store import EXPERIENCE_ADMITTED, create_experience
    from engines.m4_offline_helpers import setup_scope

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    def _insert_conv_exp(db, rel_id, key, content, user_input="O contrato foi aceito."):
        cid = int(
            db.conn.execute(
                "INSERT INTO conversations "
                "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
                "VALUES ('alice', 'alice', ?, 'Confirmado.', ?, 'inst_stale_cap')",
                (user_input, rel_id),
            ).lastrowid
        )
        exp = create_experience(
            db, agent_instance="inst_stale_cap", user_id="alice",
            origin_relation_id=rel_id, origin_class="relation_private",
            idempotency_key=key, content=content, source_refs=[f"conversation#{cid}"],
            anchor_support={"supported": True, "refs": {f"conversation#{cid}": "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
        )
        return cid, int(exp["id"])

    def _assert_ctx_query(db, adapter, claims, expected_ids, contra_set):
        res, steps = _measure_vm_steps(
            db.conn,
            lambda: adapter.call("context.retrieve", {**claims, "focus": "prisma selenita", "limit": 2}),
        )
        exp_items = [it for it in res["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_items] == expected_ids
        assert all(it["anchor_valid"] is True and it["content"] for it in exp_items)
        assert contra_set.isdisjoint({it["item_id"] for it in exp_items})
        assert all("registro " not in it["content"] and "antigo " not in it["content"] for it in exp_items)
        return exp_items, steps

    metrics = {}
    for stale_count in (16, 256):
        db = OfflineSQLiteDatabase(str(tmp_path / f"same_topic_stale_{stale_count}.db"), agent_instance="inst_stale_cap")
        try:
            ensure_correction_schema(db)
            alice = setup_scope(db, instance_id="inst_stale_cap", participant="alice")
            adapter, claims, rel_id = alice["adapter"], alice["claims"], alice["relation_id"]
            valid_ref = f"conversation#{alice['conversation_id']}"

            auth_second = adapter.call("experience.intake", {
                **claims, "content": "Registro autorizado secundario sobre prisma comum.",
                "source_refs": [valid_ref], "idempotency_key": "cap-stale-auth-second",
            })
            older_cids, older_eids = [], []
            for idx in range(10):
                cid, eid = _insert_conv_exp(db, rel_id, f"cap-older-contra-{idx}", f"O contrato foi aceito sobre prisma selenita antigo {idx}.")
                older_cids.append(cid); older_eids.append(eid)

            benign_cid, auth_best_id = _insert_conv_exp(db, rel_id, "cap-stale-auth-best", "O contrato foi aceito sobre prisma selenita principal.")
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                ("O contrato foi aceito com anexo, mas a multa foi recusada.", "Sem pendencias.", benign_cid),
            )
            db.conn.executemany(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                [("O contrato foi recusado e nao foi aceito.", "Cancelado.", cid) for cid in older_cids],
            )
            db.conn.commit()

            expected_ids = [auth_best_id, int(auth_second["experience_id"])]
            assert expected_ids == [12, 1]
            baseline = adapter.call("context.retrieve", {**claims, "focus": "prisma selenita", "limit": 2})
            assert [it["item_id"] for it in baseline["items"] if it["item_kind"] == "experience"] == expected_ids

            # Add 16 / 256 NEWER valid experiences in the same relation & topic.
            newer_cids, newer_eids = [], []
            for idx in range(stale_count):
                cid, eid = _insert_conv_exp(db, rel_id, f"cap-stale-contra-{idx}", f"O contrato foi aceito sobre prisma selenita registro {idx}.")
                newer_cids.append(cid); newer_eids.append(eid)
            contra_set = set(older_eids) | set(newer_eids)

            batch_eids = [auth_best_id, *newer_eids]
            batch_cids = [benign_cid, *newer_cids]
            ph_batch = ",".join("?" for _ in batch_eids)

            def _reset_all_valid():
                db.conn.executemany(
                    "UPDATE conversations SET user_input = 'O contrato foi aceito.', ai_response = 'Confirmado.' WHERE id = ?",
                    [(cid,) for cid in batch_cids],
                )
                db.conn.commit()
                assert db.conn.execute(
                    f"SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE experience_id IN ({ph_batch}) AND valid = 1 AND stale = 0",
                    batch_eids,
                ).fetchone()[0] == len(batch_eids)

            def _assert_only_expected_eligible():
                assert db.conn.execute("SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1").fetchone()[0] == 0
                assert db.conn.execute(
                    f"SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE experience_id IN ({','.join('?' for _ in newer_eids)}) AND (valid != 0 OR stale != 0)",
                    newer_eids,
                ).fetchone()[0] == 0
                assert db.conn.execute(
                    "SELECT COUNT(*) FROM interiority_experience_tokens WHERE anchor_eligible = 1 AND experience_id NOT IN (?, ?)",
                    (expected_ids[0], expected_ids[1]),
                ).fetchone()[0] == 0

            # Batch 1 (ALL-VALID -> embedded NUL bytes): benign + 16/256 newer contradicted.
            _reset_all_valid()
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                ("O contrato\x00 foi aceito hoje.", "Confirmado\x00.", benign_cid),
            )
            db.conn.executemany(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                [("O contrato\x00 foi recusado e nao foi aceito.", "Cancelado\x00.", cid) for cid in newer_cids],
            )
            db.conn.commit()
            _assert_only_expected_eligible()
            exp_ctx, nul_steps = _assert_ctx_query(db, adapter, claims, expected_ids, contra_set)

            # Batch 2 (ALL-VALID -> missing/invalid polarity_claims_json): benign + 16/256 newer contradicted.
            _reset_all_valid()
            bad_claims = ('["inválido"]', "[{}]", "{bad", None, '[["rejected"]]', '[["bogus","contrato"]]')
            db.conn.executemany(
                "UPDATE interiority_experience_anchor_refs SET polarity_claims_json = ? WHERE experience_id = ?",
                [(bad_claims[i % len(bad_claims)], eid) for i, eid in enumerate(batch_eids)],
            )
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                ("O contrato foi aceito hoje Weiß\x00.", "Confirmado.", benign_cid),
            )
            db.conn.executemany(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                [("O contrato foi recusado hoje Weiß\x00.", "Cancelado.", cid) for cid in newer_cids],
            )
            db.conn.commit()
            _assert_only_expected_eligible()
            _, null_claims_steps = _assert_ctx_query(db, adapter, claims, expected_ids, contra_set)

            # Restore claims & ALL-VALID, then Batch 3 (ALL-VALID -> full Unicode + emojis).
            db.conn.executemany(
                "UPDATE interiority_experience_anchor_refs SET polarity_claims_json = ? WHERE experience_id = ?",
                [(encode_polarity_claims_json("O contrato foi aceito."), eid) for eid in batch_eids],
            )
            _reset_all_valid()
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                ("O contrato foi aceito Weiß Привет 日本語 ✅.", "Confirmado 👍🏽.", benign_cid),
            )
            db.conn.executemany(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                [("O contrato foi recusado Weiß Привет 日本語 ✅.", "Cancelado ✅.", cid) for cid in newer_cids],
            )
            db.conn.commit()
            _assert_only_expected_eligible()
            _, unicode_steps = _assert_ctx_query(db, adapter, claims, expected_ids, contra_set)

            # Batch 4 (pre-existing legacy stale=1 backlog): prioritizes valid over invalid & respects cap=8.
            db.conn.executemany(
                "UPDATE interiority_experience_anchor_refs SET stale = 1 WHERE experience_id = ?",
                [(eid,) for eid in batch_eids],
            )
            db.conn.execute(
                "UPDATE interiority_experience_tokens SET anchor_eligible = 0, anchor_stale = 1 WHERE experience_id = ?",
                (auth_best_id,),
            )
            db.conn.executemany(
                "UPDATE interiority_experience_tokens SET anchor_eligible = 0, anchor_stale = 2 WHERE experience_id = ?",
                [(eid,) for eid in newer_eids],
            )
            db.conn.commit()
            total_stale = len(batch_eids)
            _, stale_steps = _assert_ctx_query(db, adapter, claims, expected_ids, contra_set)
            reconciled = total_stale - db.conn.execute(
                "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
            ).fetchone()[0]
            assert 1 <= reconciled <= 8

            # Restoring a middle contradicted conversation recovers it at #1.
            mid_idx = stale_count // 2
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                ("O contrato foi aceito.", "Confirmado.", newer_cids[mid_idx]),
            )
            db.conn.commit()
            restored = adapter.call("context.retrieve", {**claims, "focus": "prisma selenita", "limit": 2})
            restored_exp = [it for it in restored["items"] if it["item_kind"] == "experience"]
            assert restored_exp[0]["item_id"] == newer_eids[mid_idx] and restored_exp[0]["anchor_valid"] is True

            metrics[stale_count] = {
                "ids": [it["item_id"] for it in exp_ctx],
                "nul_steps": nul_steps,
                "null_claims_steps": null_claims_steps,
                "unicode_steps": unicode_steps,
                "stale_steps": stale_steps,
            }
        finally:
            db.close()

    small, large = metrics[16], metrics[256]
    assert small["ids"] == large["ids"]
    for key in ("nul_steps", "null_claims_steps", "unicode_steps", "stale_steps"):
        assert large[key] <= small[key] * 1.3 + 500
