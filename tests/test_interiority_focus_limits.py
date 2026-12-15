"""Regression tests for focus-search candidate limits and internal cap saturation.

Verifies that:
1. Out-of-scope, correction-blocked, and invalid-anchor records never occupy
   candidate limits (`per_token_limit`, `_MAX_CANDIDATE_ROWS`).
2. Saturating `_MAX_TOKEN_SCAN_ROWS` or `_MAX_TOTAL_VALIDATED_ROWS` with
   invalid-anchor candidates preserves the exact selection and order of older
   authorized results while keeping SQL work bounded and OFFSET-free.
3. Valid-row saturation across multiple tokens remains strictly bounded and
   preserves exact multi-token ranking.
"""
from __future__ import annotations

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    create_experience,
    ensure_schema,
)
from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase


def _seed_polluted_scope(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    add_noise: bool,
    invalid_count: int = 10,
    blocked_count: int = 10,
    oos_count: int = 10,
    unrelated_count: int = 0,
):
    alice = setup_scope(db, instance_id=instance_id, participant="alice")
    valid_ref = f"conversation#{alice['conversation_id']}"
    ensure_schema(db)

    create_experience(
        db,
        agent_instance=instance_id,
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
    create_experience(
        db,
        agent_instance=instance_id,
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
        for idx in range(oos_count):
            create_experience(
                db,
                agent_instance=instance_id,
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
        for idx in range(blocked_count):
            blk = create_experience(
                db,
                agent_instance=instance_id,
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
        for idx in range(invalid_count):
            inv = create_experience(
                db,
                agent_instance=instance_id,
                user_id="alice",
                origin_relation_id=alice["relation_id"],
                origin_class="relation_private",
                idempotency_key=f"cap-inv-{idx}",
                content=f"Ancora invalida {idx} zircao exclusiva.",
                source_refs=[valid_ref],
                anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )
            invalid_ids.add(int(inv["id"]))
        for idx in range(unrelated_count):
            create_experience(
                db,
                agent_instance=instance_id,
                user_id="alice",
                origin_relation_id=alice["relation_id"],
                origin_class="relation_private",
                idempotency_key=f"cap-unrel-{idx}",
                content=f"Registro rotineiro sem relacao {idx} sobre clima e cafe.",
                source_refs=[valid_ref],
                anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )
    return alice, invalid_ids, blocked_ids


def test_withheld_blocked_and_out_of_scope_records_do_not_displace_authorized_results_at_candidate_limits(
    tmp_path, monkeypatch
):
    """Out-of-scope, correction-blocked, and invalid-anchor records cannot occupy candidate limits."""
    import core.db.interiority_store as store

    def _run_case(db_file: str, *, add_noise: bool):
        db = OfflineSQLiteDatabase(db_file, agent_instance="inst_cap")
        try:
            alice, invalid_ids, blocked_ids = _seed_polluted_scope(
                db, instance_id="inst_cap", add_noise=add_noise
            )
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

    clean_keys = _run_case(str(tmp_path / "cap_clean.db"), add_noise=False)
    polluted_keys = _run_case(str(tmp_path / "cap_polluted.db"), add_noise=True)
    assert clean_keys == ["cap-auth-best", "cap-auth-second"]
    assert polluted_keys == clean_keys


def test_saturating_scan_and_validation_caps_preserves_authorized_selection_and_order(
    tmp_path, monkeypatch
):
    """Saturating _MAX_TOKEN_SCAN_ROWS or _MAX_TOTAL_VALIDATED_ROWS never drops older authorized hits."""
    import core.db.interiority_store as store

    db_clean = OfflineSQLiteDatabase(str(tmp_path / "sat_clean.db"), agent_instance="inst_sat")
    db_polluted = OfflineSQLiteDatabase(str(tmp_path / "sat_polluted.db"), agent_instance="inst_sat")
    try:
        alice_c, _, _ = _seed_polluted_scope(db_clean, instance_id="inst_sat", add_noise=False)
        alice_p, invalid_ids, blocked_ids = _seed_polluted_scope(
            db_polluted,
            instance_id="inst_sat",
            add_noise=True,
            invalid_count=28,
            blocked_count=12,
            oos_count=10,
            unrelated_count=80,
        )

        clean_keys = [
            item["idempotency_key"]
            for item in store.list_experiences_in_scope(
                db_clean,
                "origin_relation_id = ?",
                ("inst_sat", alice_c["relation_id"]),
                2,
                focus="zircao exclusiva",
                relation_id=alice_c["relation_id"],
            )
        ]
        assert clean_keys == ["cap-auth-best", "cap-auth-second"]

        # 1) Saturate _MAX_TOKEN_SCAN_ROWS (28 invalid > cap=8).
        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
        traced_scan: list[str] = []
        db_polluted.conn.set_trace_callback(traced_scan.append)
        try:
            scan_results = store.list_experiences_in_scope(
                db_polluted,
                "origin_relation_id = ?",
                ("inst_sat", alice_p["relation_id"]),
                2,
                focus="zircao exclusiva",
                relation_id=alice_p["relation_id"],
                exclude_ids=blocked_ids,
                focus_validator=lambda item: int(item["id"]) not in invalid_ids,
            )
        finally:
            db_polluted.conn.set_trace_callback(None)
        assert [item["idempotency_key"] for item in scan_results] == clean_keys
        token_queries_scan = [
            sql for sql in traced_scan if "FROM interiority_experience_tokens" in sql
        ]
        assert len(token_queries_scan) <= 12
        assert all("OFFSET" not in sql.upper() for sql in traced_scan)
        monkeypatch.undo()

        # 2) Saturate _MAX_TOTAL_VALIDATED_ROWS (28 invalid > cap=8).
        monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)
        traced_val: list[str] = []
        db_polluted.conn.set_trace_callback(traced_val.append)
        try:
            val_results = store.list_experiences_in_scope(
                db_polluted,
                "origin_relation_id = ?",
                ("inst_sat", alice_p["relation_id"]),
                2,
                focus="zircao exclusiva",
                relation_id=alice_p["relation_id"],
                exclude_ids=blocked_ids,
                focus_validator=lambda item: int(item["id"]) not in invalid_ids,
            )
        finally:
            db_polluted.conn.set_trace_callback(None)
        assert [item["idempotency_key"] for item in val_results] == clean_keys
        token_queries_val = [
            sql for sql in traced_val if "FROM interiority_experience_tokens" in sql
        ]
        assert len(token_queries_val) <= 12
        assert all("OFFSET" not in sql.upper() for sql in traced_val)
        monkeypatch.undo()

        # 3) Saturate BOTH caps simultaneously (28 invalid > cap=6 for both).
        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 6)
        monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 6)
        both_results = store.list_experiences_in_scope(
            db_polluted,
            "origin_relation_id = ?",
            ("inst_sat", alice_p["relation_id"]),
            2,
            focus="zircao exclusiva",
            relation_id=alice_p["relation_id"],
            exclude_ids=blocked_ids,
            focus_validator=lambda item: int(item["id"]) not in invalid_ids,
        )
        assert [item["idempotency_key"] for item in both_results] == clean_keys
    finally:
        db_clean.close()
        db_polluted.close()


def test_e2e_context_retrieve_preserves_authorized_hits_under_saturated_caps_and_bounds_work(
    tmp_path, monkeypatch
):
    """End-to-end context.retrieve keeps authorized hits under saturated caps with bounded work."""
    import core.db.interiority_store as store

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

        auth_second = adapter.call("experience.intake", {
            **claims,
            "content": "Registro autorizado secundario sobre prisma comum.",
            "source_refs": [valid_ref],
            "idempotency_key": "e2e-auth-second",
        })
        auth_best = adapter.call("experience.intake", {
            **claims,
            "content": "Registro autorizado principal sobre prisma selenita.",
            "source_refs": [valid_ref],
            "idempotency_key": "e2e-auth-best",
        })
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
        db_e2e.conn.execute(
            "UPDATE conversations SET user_id = ?, relation_id = ? WHERE id = ?",
            ("carol", carol["relation_id"], revoked_conv_id),
        )
        db_e2e.conn.commit()

        # Saturate both caps below the 25 revoked rows.
        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
        monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)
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
        assert [it["item_id"] for it in exp_items] == [
            auth_best["experience_id"],
            auth_second["experience_id"],
        ]
        assert all(it["anchor_valid"] is True for it in exp_items)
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
        conv_queries = [sql for sql in traced_sql if "FROM conversations" in sql]
        assert len(conv_queries) <= 4

        # Valid-row saturation: 40 newer valid single-token matches saturate the caps,
        # yet work stays bounded and the older multi-token match still ranks #1.
        for idx in range(40):
            create_experience(
                db_e2e,
                agent_instance="inst_cap_e2e",
                user_id="alice",
                origin_relation_id=alice["relation_id"],
                origin_class="relation_private",
                idempotency_key=f"e2e-valid-prisma-{idx}",
                content=f"Registro valido recente {idx} apenas sobre prisma.",
                source_refs=[valid_ref],
                anchor_support={"supported": True, "refs": {valid_ref: "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED,
                refusal_reason=None,
                pending_review=False,
            )
        traced_valid_cap: list[str] = []
        db_e2e.conn.set_trace_callback(traced_valid_cap.append)
        try:
            ctx_valid_cap = adapter.call("context.retrieve", {
                **claims,
                "focus": "prisma selenita",
                "limit": 2,
            })
        finally:
            db_e2e.conn.set_trace_callback(None)

        valid_cap_exps = [it for it in ctx_valid_cap["items"] if it["item_kind"] == "experience"]
        assert valid_cap_exps[0]["item_id"] == auth_best["experience_id"]
        assert valid_cap_exps[0]["anchor_valid"] is True
        token_queries = [
            sql for sql in traced_valid_cap if "FROM interiority_experience_tokens" in sql
        ]
        assert len(token_queries) <= 12
        valid_cap_exp_queries = [
            sql for sql in traced_valid_cap
            if (
                "FROM interiority_experiences" in sql
                or "FROM interiority_experience_tokens" in sql
            )
            and "COUNT(*)" not in sql
        ]
        assert valid_cap_exp_queries
        assert all("OFFSET" not in sql.upper() for sql in valid_cap_exp_queries)
    finally:
        db_e2e.close()
