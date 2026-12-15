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
    """Same-relation, same-topic stale backlog scales O(1) under caps=8 while withholding contradicted rows."""
    import core.db.interiority_store as store
    from core.db.derived_corrections import ensure_schema as ensure_correction_schema
    from core.db.interiority_store import (
        EXPERIENCE_ADMITTED,
        create_experience,
        list_experiences_in_scope,
    )
    from engines.m4_offline_helpers import setup_scope

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    metrics = {}
    for stale_count in (16, 256):
        db = OfflineSQLiteDatabase(
            str(tmp_path / f"same_topic_stale_{stale_count}.db"),
            agent_instance="inst_stale_cap",
        )
        try:
            ensure_correction_schema(db)
            alice = setup_scope(db, instance_id="inst_stale_cap", participant="alice")
            adapter, claims = alice["adapter"], alice["claims"]
            valid_ref = f"conversation#{alice['conversation_id']}"

            auth_second = adapter.call("experience.intake", {
                **claims,
                "content": "Registro autorizado secundario sobre prisma comum.",
                "source_refs": [valid_ref],
                "idempotency_key": "cap-stale-auth-second",
            })
            auth_best = adapter.call("experience.intake", {
                **claims,
                "content": "Registro autorizado principal sobre prisma selenita.",
                "source_refs": [valid_ref],
                "idempotency_key": "cap-stale-auth-best",
            })

            conv_ids = []
            contra_exp_ids = []
            for idx in range(stale_count):
                cid = int(
                    db.conn.execute(
                        "INSERT INTO conversations "
                        "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
                        "VALUES ('alice', 'alice', 'O contrato foi aceito.', 'Confirmado.', ?, 'inst_stale_cap')",
                        (alice["relation_id"],),
                    ).lastrowid
                )
                exp = create_experience(
                    db,
                    agent_instance="inst_stale_cap",
                    user_id="alice",
                    origin_relation_id=alice["relation_id"],
                    origin_class="relation_private",
                    idempotency_key=f"cap-stale-contra-{idx}",
                    content=f"O contrato foi aceito sobre prisma selenita registro {idx}.",
                    source_refs=[f"conversation#{cid}"],
                    anchor_support={"supported": True, "refs": {f"conversation#{cid}": "verified"}},
                    lifecycle_state=EXPERIENCE_ADMITTED,
                    refusal_reason=None,
                    pending_review=False,
                )
                conv_ids.append(cid)
                contra_exp_ids.append(int(exp["id"]))

            # Edit all conversations in the same relation & topic to contradict their experiences.
            db.conn.executemany(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                [
                    ("O contrato foi recusado e nao foi aceito.", "Contrato cancelado.", cid)
                    for cid in conv_ids
                ],
            )
            db.conn.commit()
            assert db.conn.execute(
                "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
            ).fetchone()[0] == stale_count

            ctx_res, ctx_steps = _measure_vm_steps(
                db.conn,
                lambda: adapter.call(
                    "context.retrieve",
                    {**claims, "focus": "prisma selenita", "limit": 2},
                ),
            )
            expected_ids = [int(auth_best["experience_id"]), int(auth_second["experience_id"])]
            exp_ctx = [it for it in ctx_res["items"] if it["item_kind"] == "experience"]
            assert [it["item_id"] for it in exp_ctx] == expected_ids
            assert all(it["anchor_valid"] is True for it in exp_ctx)
            assert set(contra_exp_ids).isdisjoint({it["item_id"] for it in exp_ctx})

            # At most cap (8) stale refs were reconciled on this single query.
            remaining_stale = db.conn.execute(
                "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
            ).fetchone()[0]
            reconciled = stale_count - remaining_stale
            assert 1 <= reconciled <= 8

            # All contradicted rows stay ineligible in the partial index (fail-closed).
            assert db.conn.execute(
                "SELECT COUNT(*) FROM interiority_experience_tokens"
                " WHERE anchor_eligible = 1 AND experience_id NOT IN (?, ?)",
                (expected_ids[0], expected_ids[1]),
            ).fetchone()[0] == 0

            # list_experiences_in_scope also stays O(1) on subsequent query with remaining stale backlog.
            vis = "(origin_relation_id = ? OR origin_class IN (?, ?))"
            params = ("inst_stale_cap", alice["relation_id"], "instance_global", "authorized_aggregate")
            list_res, list_steps = _measure_vm_steps(
                db.conn,
                lambda: list_experiences_in_scope(
                    db,
                    vis,
                    params,
                    2,
                    focus="prisma selenita",
                    relation_id=alice["relation_id"],
                    focus_validator=lambda _item: True,
                ),
            )
            assert [int(it["id"]) for it in list_res] == expected_ids

            # Restoring the newest conversation to non-contradicting recovers it immediately at #1.
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                ("O contrato foi aceito.", "Confirmado que o contrato foi aceito.", conv_ids[-1]),
            )
            db.conn.commit()
            restored = adapter.call(
                "context.retrieve",
                {**claims, "focus": "prisma selenita", "limit": 2},
            )
            restored_exp = [it for it in restored["items"] if it["item_kind"] == "experience"]
            assert restored_exp[0]["item_id"] == contra_exp_ids[-1]
            assert restored_exp[0]["anchor_valid"] is True

            metrics[stale_count] = {
                "ids": [it["item_id"] for it in exp_ctx],
                "ctx_steps": ctx_steps,
                "list_steps": list_steps,
            }
        finally:
            db.close()

    small, large = metrics[16], metrics[256]
    assert small["ids"] == large["ids"]
    assert large["ctx_steps"] <= small["ctx_steps"] * 1.3 + 500
    assert large["list_steps"] <= small["list_steps"] * 1.3 + 500
