"""Regression tests for PR #156 review invariants:

1. Withheld text of revoked-anchor experiences never alters authorized
   focus-search selection or ordering via ``context.retrieve`` when hard caps
   are active (same IDs, permissions, recency, and query).
2. Unlinked focus search (``relation_id=None``) bounds real SQLite VM
   instruction work via scoped index ranges when out-of-scope history grows
   from 16 to 4,096 rows.
3. Anchor revocation/re-authorization across anchor types, upgrade backfill,
   and Relation erasure stay consistent with ``interiority_experience_anchor_refs``.
"""
from __future__ import annotations

from typing import Any

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from core.db.erase import erase_relation, verify_relation_erase
from core.db.interiority_focus_index import ANCHOR_ELIGIBILITY_INDEX_NAME
from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    _select_focus_candidate_hits,
    create_experience,
    ensure_schema,
    list_experiences_in_scope,
)
from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase


def _measure_sqlite_vm_steps(conn: Any, fn) -> tuple[Any, int]:
    """Run ``fn()`` while counting exact SQLite VM instructions via progress handler."""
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


def _seed_revoked_comparison_db(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    revoked_text_template: str,
    revoked_count: int = 256,
    revocation_mode: str = "reassign",
) -> dict[str, Any]:
    """Seed identical IDs, permissions, and recency; only revoked text varies."""
    ensure_correction_schema(db)
    alice = setup_scope(db, instance_id=instance_id, participant="alice")
    carol = setup_scope(db, instance_id=instance_id, participant="carol")
    adapter, claims = alice["adapter"], alice["claims"]
    valid_ref = f"conversation#{alice['conversation_id']}"

    auth_second = adapter.call("experience.intake", {
        **claims, "content": "Registro autorizado secundario sobre prisma comum.",
        "source_refs": [valid_ref], "idempotency_key": "inv-auth-second",
    })
    auth_best = adapter.call("experience.intake", {
        **claims, "content": "Registro autorizado principal sobre prisma selenita.",
        "source_refs": [valid_ref], "idempotency_key": "inv-auth-best",
    })

    revoked_conv_ids: list[int] = []
    revoked_exp_ids: list[int] = []
    for idx in range(revoked_count):
        cur = db.conn.execute(
            "INSERT INTO conversations "
            "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("alice", "alice", f"fonte rev {idx}", "ok", alice["relation_id"], instance_id),
        )
        cid = int(cur.lastrowid)
        exp = create_experience(
            db, agent_instance=instance_id, user_id="alice",
            origin_relation_id=alice["relation_id"], origin_class="relation_private",
            idempotency_key=f"inv-rev-{idx}",
            content=revoked_text_template.format(idx=idx),
            source_refs=[f"conversation#{cid}"],
            anchor_support={"supported": True, "refs": {f"conversation#{cid}": "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
        )
        revoked_conv_ids.append(cid)
        revoked_exp_ids.append(int(exp["id"]))

    if revocation_mode == "reassign":
        db.conn.executemany(
            "UPDATE conversations SET user_id = ?, relation_id = ? WHERE id = ?",
            [("carol", carol["relation_id"], cid) for cid in revoked_conv_ids],
        )
    elif revocation_mode == "delete":
        db.conn.executemany(
            "DELETE FROM conversations WHERE id = ?",
            [(cid,) for cid in revoked_conv_ids],
        )
    else:
        raise ValueError(f"unsupported revocation_mode={revocation_mode}")
    db.conn.commit()
    return {
        "alice": alice,
        "carol": carol,
        "auth_best_id": auth_best["experience_id"],
        "auth_second_id": auth_second["experience_id"],
        "revoked_conv_ids": revoked_conv_ids,
        "revoked_exp_ids": revoked_exp_ids,
    }


def test_withheld_revoked_text_never_alters_authorized_results_under_active_caps(
    tmp_path, monkeypatch
):
    """Changing only revoked-anchor text keeps identical authorized selection/order under caps."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_CANDIDATES", 2)
    monkeypatch.setattr(store, "_MAX_CANDIDATE_ROWS", 2)
    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    for mode in ("reassign", "delete"):
        db_u = OfflineSQLiteDatabase(
            str(tmp_path / f"unrelated_{mode}.db"), agent_instance="inst_nonint"
        )
        db_m = OfflineSQLiteDatabase(
            str(tmp_path / f"matching_{mode}.db"), agent_instance="inst_nonint"
        )
        try:
            seed_u = _seed_revoked_comparison_db(
                db_u, instance_id="inst_nonint",
                revoked_text_template="Registro revogado neutro {idx} sobre cafe e clima.",
                revoked_count=256, revocation_mode=mode,
            )
            seed_m = _seed_revoked_comparison_db(
                db_m, instance_id="inst_nonint",
                revoked_text_template="Registro revogado {idx} sobre prisma selenita.",
                revoked_count=256, revocation_mode=mode,
            )

            assert seed_u["auth_best_id"] == seed_m["auth_best_id"]
            assert seed_u["auth_second_id"] == seed_m["auth_second_id"]
            assert seed_u["revoked_exp_ids"] == seed_m["revoked_exp_ids"]

            ctx_u, steps_u = _measure_sqlite_vm_steps(
                db_u.conn,
                lambda: seed_u["alice"]["adapter"].call(
                    "context.retrieve",
                    {**seed_u["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
                ),
            )
            ctx_m, steps_m = _measure_sqlite_vm_steps(
                db_m.conn,
                lambda: seed_m["alice"]["adapter"].call(
                    "context.retrieve",
                    {**seed_m["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
                ),
            )

            exp_u = [it for it in ctx_u["items"] if it["item_kind"] == "experience"]
            exp_m = [it for it in ctx_m["items"] if it["item_kind"] == "experience"]
            expected_ids = [seed_u["auth_best_id"], seed_u["auth_second_id"]]
            assert [it["item_id"] for it in exp_u] == expected_ids
            assert [it["item_id"] for it in exp_m] == expected_ids
            assert all(it["anchor_valid"] is True for it in exp_u)
            assert all(it["anchor_valid"] is True for it in exp_m)
            assert [it["content"] for it in exp_u] == [it["content"] for it in exp_m]
            assert steps_m <= steps_u * 2 + 500

            if mode == "reassign":
                target_cid = seed_m["revoked_conv_ids"][-1]
                target_eid = seed_m["revoked_exp_ids"][-1]
                db_m.conn.execute(
                    "UPDATE conversations SET user_id = ?, relation_id = ? WHERE id = ?",
                    ("alice", seed_m["alice"]["relation_id"], target_cid),
                )
                db_m.conn.commit()
                restored = seed_m["alice"]["adapter"].call(
                    "context.retrieve",
                    {**seed_m["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
                )
                restored_exp = [it for it in restored["items"] if it["item_kind"] == "experience"]
                assert restored_exp[0]["item_id"] == target_eid
                assert restored_exp[0]["anchor_valid"] is True
        finally:
            db_u.close()
            db_m.close()


def test_anchor_eligibility_syncs_corrections_upgrade_backfill_and_erasure(tmp_path):
    """Correction blocking, upgrade backfill, and relation erasure keep anchor_refs in sync."""
    db = OfflineSQLiteDatabase(str(tmp_path / "sync_refs.db"), agent_instance="inst_sync")
    try:
        ensure_correction_schema(db)
        alice = setup_scope(db, instance_id="inst_sync", participant="alice")
        carol = setup_scope(db, instance_id="inst_sync", participant="carol")
        adapter, claims = alice["adapter"], alice["claims"]
        valid_ref = f"conversation#{alice['conversation_id']}"

        base_exp = adapter.call("experience.intake", {
            **claims, "content": "Experiencia base autorizada sobre safira.",
            "source_refs": [valid_ref], "idempotency_key": "sync-base-exp",
        })
        dep_exp = create_experience(
            db, agent_instance="inst_sync", user_id="alice",
            origin_relation_id=alice["relation_id"], origin_class="relation_private",
            idempotency_key="sync-dep-exp",
            content="Experiencia derivada ancorada em base sobre opala rara.",
            source_refs=[f"experience#{base_exp['experience_id']}"],
            anchor_support={
                "supported": True,
                "refs": {f"experience#{base_exp['experience_id']}": "verified"},
            },
            lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
        )
        assert db.conn.execute(
            "SELECT MIN(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (dep_exp["id"],),
        ).fetchone()[0] == 1

        corr = adapter.call("correction.apply", {
            **claims, "idempotency_key": "sync-block-base", "action": "correction",
            "target_kind": "experience", "target_id": base_exp["experience_id"],
            "reason": "bloqueio de experiencia ancora", "source_refs": [valid_ref],
        })
        assert corr["correction_id"] > 0
        assert db.conn.execute(
            "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (dep_exp["id"],),
        ).fetchone()[0] == 0

        # Simulate upgrade backfill on a DB that had stale anchor_eligible=1 for a revoked row.
        db.conn.execute(
            "UPDATE interiority_experience_tokens SET anchor_eligible = 1 WHERE experience_id = ?",
            (dep_exp["id"],),
        )
        db.conn.execute(
            "DELETE FROM interiority_index_state WHERE index_name = ?",
            (ANCHOR_ELIGIBILITY_INDEX_NAME,),
        )
        db.conn.commit()
        ensure_schema(db)
        assert db.conn.execute(
            "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (dep_exp["id"],),
        ).fetchone()[0] == 0

        carol_ref = f"conversation#{carol['conversation_id']}"
        create_experience(
            db, agent_instance="inst_sync", user_id="carol",
            origin_relation_id=carol["relation_id"], origin_class="relation_private",
            idempotency_key="sync-carol-exp", content="Experiencia de carol sobre quartzo.",
            source_refs=[carol_ref], anchor_support={"supported": True, "refs": {carol_ref: "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
        )
        erase_relation(db.conn, alice["relation_id"])
        assert verify_relation_erase(db.conn, alice["relation_id"]) == {}
        assert db.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE origin_relation_id = ?",
            (alice["relation_id"],),
        ).fetchone()[0] == 0
        assert db.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE origin_relation_id = ?",
            (carol["relation_id"],),
        ).fetchone()[0] > 0
    finally:
        db.close()


def _seed_unlinked_vm_db(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    oos_count: int,
    admin_user_id: str,
) -> tuple[int, int]:
    """Seed 1 global row + 1 unlinked admin row + ``oos_count`` out-of-scope private rows."""
    alice = setup_scope(db, instance_id=instance_id, participant="alice")
    ensure_schema(db)
    valid_ref = f"conversation#{alice['conversation_id']}"

    global_exp = create_experience(
        db, agent_instance=instance_id, user_id="system", origin_relation_id=None,
        origin_class="instance_global", idempotency_key="vm-global-target",
        content="Nota global autorizada sobre berilo unico.", source_refs=[valid_ref],
        anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
        lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
    )
    admin_exp = create_experience(
        db, agent_instance=instance_id, user_id=admin_user_id, origin_relation_id=None,
        origin_class="relation_private", idempotency_key="vm-admin-unlinked-target",
        content="Nota admin sem vinculo sobre topazio unico.", source_refs=[valid_ref],
        anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
        lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
    )

    now = "2026-12-15T00:00:00+00:00"
    cur = db.conn.cursor()
    cur.executemany(
        "INSERT INTO interiority_experiences"
        " (agent_instance, user_id, origin_relation_id, origin_class, idempotency_key,"
        "  content, source_refs_json, anchor_support_json, lifecycle_state,"
        "  refusal_reason, pending_review, version, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                instance_id, "alice", alice["relation_id"], "relation_private",
                f"vm-oos-{idx}", f"Registro privado fora do escopo {idx} sobre berilo topazio.",
                f'["{valid_ref}"]', '{"supported": true}', EXPERIENCE_ADMITTED,
                None, 0, 1, now, now,
            )
            for idx in range(oos_count)
        ],
    )
    oos_ids = [
        int(row[0])
        for row in cur.execute(
            "SELECT id FROM interiority_experiences WHERE id > ?", (int(admin_exp["id"]),)
        ).fetchall()
    ]
    cur.executemany(
        "INSERT OR IGNORE INTO interiority_experience_tokens"
        " (experience_id, agent_instance, user_id, origin_class,"
        "  origin_relation_id, token, anchor_eligible) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (eid, instance_id, "alice", "relation_private", alice["relation_id"], tok, 1)
            for eid in oos_ids for tok in ("berilo", "topazio")
        ],
    )
    db.conn.commit()
    return int(global_exp["id"]), int(admin_exp["id"])


def test_unlinked_focus_search_bounds_sqlite_vm_work_against_4096_out_of_scope_rows(
    tmp_path, monkeypatch
):
    """Unlinked focus search keeps SQLite VM instructions O(1) from 16 to 4,096 out-of-scope rows."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    results_by_size: dict[int, dict[str, int]] = {}
    for oos_count in (16, 4096):
        db = OfflineSQLiteDatabase(
            str(tmp_path / f"vm_unlinked_{oos_count}.db"), agent_instance="inst_vm"
        )
        try:
            global_id, admin_id = _seed_unlinked_vm_db(
                db, instance_id="inst_vm", oos_count=oos_count, admin_user_id="test_admin_ci"
            )
            vis_global = "origin_class IN (?, ?)"
            params_global = ("inst_vm", "instance_global", "authorized_aggregate")

            hits_g, steps_hits_g = _measure_sqlite_vm_steps(
                db.conn,
                lambda: _select_focus_candidate_hits(
                    db.conn, vis_global, params_global, relation_id=None, tokens=["berilo"],
                    per_token_limit=8, excluded=set(), focus_validator=lambda _item: True,
                ),
            )
            assert hits_g == {global_id: 1}

            items_g, steps_list_g = _measure_sqlite_vm_steps(
                db.conn,
                lambda: list_experiences_in_scope(
                    db, vis_global, params_global, 2, focus="berilo",
                    relation_id=None, focus_validator=lambda _item: True,
                ),
            )
            assert [it["id"] for it in items_g] == [global_id]

            vis_admin = "(origin_class IN (?, ?) OR (origin_relation_id IS NULL AND user_id = ?))"
            params_admin = ("inst_vm", "instance_global", "authorized_aggregate", "test_admin_ci")

            hits_a, steps_hits_a = _measure_sqlite_vm_steps(
                db.conn,
                lambda: _select_focus_candidate_hits(
                    db.conn, vis_admin, params_admin, relation_id=None, tokens=["topazio"],
                    per_token_limit=8, excluded=set(), focus_validator=lambda _item: True,
                ),
            )
            assert hits_a == {admin_id: 1}

            items_a, steps_list_a = _measure_sqlite_vm_steps(
                db.conn,
                lambda: list_experiences_in_scope(
                    db, vis_admin, params_admin, 2, focus="topazio",
                    relation_id=None, focus_validator=lambda _item: True,
                ),
            )
            assert [it["id"] for it in items_a] == [admin_id, global_id]

            plan_class = [
                row[3]
                for row in db.conn.execute(
                    "EXPLAIN QUERY PLAN SELECT experience_id FROM interiority_experience_tokens "
                    "WHERE agent_instance = ? AND origin_class = ? AND token = ? "
                    "AND anchor_eligible = 1 AND (origin_class IN (?, ?)) "
                    "ORDER BY experience_id DESC LIMIT 8",
                    ("inst_vm", "instance_global", "berilo", "instance_global", "authorized_aggregate"),
                ).fetchall()
            ]
            assert any("COVERING INDEX" in step for step in plan_class)
            assert not any("TEMP B-TREE" in step for step in plan_class)

            plan_unlinked = [
                row[3]
                for row in db.conn.execute(
                    "EXPLAIN QUERY PLAN SELECT experience_id FROM interiority_experience_tokens "
                    "WHERE agent_instance = ? AND origin_relation_id IS NULL "
                    "AND user_id = ? AND token = ? AND anchor_eligible = 1 "
                    f"AND ({vis_admin}) ORDER BY experience_id DESC LIMIT 8",
                    ("inst_vm", "test_admin_ci", "topazio", "instance_global", "authorized_aggregate", "test_admin_ci"),
                ).fetchall()
            ]
            assert any("COVERING INDEX" in step for step in plan_unlinked)
            assert not any("TEMP B-TREE" in step for step in plan_unlinked)

            results_by_size[oos_count] = {
                "hits_global": steps_hits_g,
                "list_global": steps_list_g,
                "hits_admin": steps_hits_a,
                "list_admin": steps_list_a,
            }
        finally:
            db.close()

    small, large = results_by_size[16], results_by_size[4096]
    assert large["hits_global"] < 1000
    assert large["hits_admin"] < 1000
    assert large["hits_global"] <= small["hits_global"] * 2 + 200
    assert large["hits_admin"] <= small["hits_admin"] * 2 + 200
    assert large["list_global"] <= small["list_global"] * 2 + 500
    assert large["list_admin"] <= small["list_admin"] * 2 + 500
