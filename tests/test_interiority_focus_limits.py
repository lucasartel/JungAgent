"""Regression tests for focus-search candidate limits and hard work caps.

Verifies that:
1. Out-of-scope, correction-blocked, and invalid-anchor records (with distinct
   anchors) never occupy result/candidate limits (`per_token_limit`,
   `_MAX_CANDIDATE_ROWS`), preserving exact selection and ranking order.
2. `_MAX_TOKEN_SCAN_ROWS` and `_MAX_TOTAL_VALIDATED_ROWS` strictly bound REAL
   work (token-index rows read, experience rows fetched, validator calls, and
   distinct-anchor DB checks) — including 256 newer invalid-anchor rows with
   distinct anchors under caps=8 — without `OFFSET`.
3. Valid-row saturation across multiple tokens remains strictly bounded by both
   caps while preserving exact multi-token ranking.
"""
from __future__ import annotations

from typing import Any

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    create_experience,
    ensure_schema,
)
from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase


class _CountingCursor:
    def __init__(self, cursor: Any, tracker: "_SQLWorkTracker", sql: str = "") -> None:
        self._cursor = cursor
        self._tracker = tracker
        self._sql = sql

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> "_CountingCursor":
        self._sql = sql
        self._tracker.sql_log.append(sql)
        self._cursor.execute(sql, *args, **kwargs)
        return self

    def fetchall(self):
        rows = self._cursor.fetchall()
        self._tracker.record_rows(self._sql, len(rows))
        return rows

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is not None:
            self._tracker.record_rows(self._sql, 1)
        return row

    def __iter__(self):
        for row in self._cursor:
            self._tracker.record_rows(self._sql, 1)
            yield row

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class _SQLWorkTracker:
    """Thin sqlite3.Connection proxy counting actual rows read per table."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self.sql_log: list[str] = []
        self.rows_by_table: dict[str, int] = {
            "interiority_experience_tokens": 0,
            "interiority_experiences": 0,
            "conversations": 0,
        }

    def exp_and_token_queries(self) -> list[str]:
        return [
            sql for sql in self.sql_log
            if (
                "FROM interiority_experiences" in sql
                or "FROM interiority_experience_tokens" in sql
            )
            and "COUNT(*)" not in sql
        ]

    def record_rows(self, sql: str, count: int) -> None:
        for table in self.rows_by_table:
            if f"FROM {table}" in sql and "COUNT(*)" not in sql:
                self.rows_by_table[table] += count

    def execute(self, sql: str, *args: Any, **kwargs: Any) -> _CountingCursor:
        self.sql_log.append(sql)
        return _CountingCursor(self._conn.execute(sql, *args, **kwargs), self, sql)

    def cursor(self, *args: Any, **kwargs: Any) -> _CountingCursor:
        return _CountingCursor(self._conn.cursor(*args, **kwargs), self)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


def _create_admitted(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    relation_id: str | None,
    origin_class: str,
    key: str,
    content: str,
    ref: str,
) -> dict[str, Any]:
    return create_experience(
        db,
        agent_instance=instance_id,
        user_id="alice",
        origin_relation_id=relation_id,
        origin_class=origin_class,
        idempotency_key=key,
        content=content,
        source_refs=[ref],
        anchor_support={"supported": True, "refs": {ref: "verified"}},
        lifecycle_state=EXPERIENCE_ADMITTED,
        refusal_reason=None,
        pending_review=False,
    )


def _seed_distinct_conv_experience(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    relation_id: str,
    key: str,
    content: str,
) -> tuple[int, int]:
    """Create an admitted experience backed by its own distinct conversation row."""
    cur = db.conn.execute(
        "INSERT INTO conversations "
        "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("alice", "alice", f"fonte {key}", "ok", relation_id, instance_id),
    )
    conv_id = int(cur.lastrowid)
    exp = _create_admitted(
        db,
        instance_id=instance_id,
        relation_id=relation_id,
        origin_class="relation_private",
        key=key,
        content=content,
        ref=f"conversation#{conv_id}",
    )
    return int(exp["id"]), conv_id


def _seed_polluted_scope(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    add_noise: bool,
    invalid_count: int = 20,
    blocked_count: int = 12,
    oos_count: int = 12,
):
    alice = setup_scope(db, instance_id=instance_id, participant="alice")
    valid_ref = f"conversation#{alice['conversation_id']}"
    ensure_schema(db)

    _create_admitted(
        db, instance_id=instance_id, relation_id=alice["relation_id"],
        origin_class="relation_private", key="cap-auth-second",
        content="Nota autorizada antiga sobre zircao comum.", ref=valid_ref,
    )
    _create_admitted(
        db, instance_id=instance_id, relation_id=alice["relation_id"],
        origin_class="relation_private", key="cap-auth-best",
        content="Nota autorizada principal sobre zircao exclusiva.", ref=valid_ref,
    )
    invalid_ids: set[int] = set()
    blocked_ids: set[int] = set()
    if add_noise:
        for idx in range(oos_count):
            _create_admitted(
                db, instance_id=instance_id, relation_id=None,
                origin_class="instance_global", key=f"cap-oos-{idx}",
                content=f"Global fora do escopo {idx} zircao exclusiva.", ref=valid_ref,
            )
        for idx in range(blocked_count):
            blk = _create_admitted(
                db, instance_id=instance_id, relation_id=alice["relation_id"],
                origin_class="relation_private", key=f"cap-blk-{idx}",
                content=f"Bloqueado por correcao {idx} zircao exclusiva.", ref=valid_ref,
            )
            blocked_ids.add(int(blk["id"]))
        for idx in range(invalid_count):
            inv_id, _ = _seed_distinct_conv_experience(
                db, instance_id=instance_id, relation_id=alice["relation_id"],
                key=f"cap-inv-{idx}", content=f"Ancora invalida {idx} zircao exclusiva.",
            )
            invalid_ids.add(inv_id)
        db.conn.commit()
    return alice, blocked_ids, invalid_ids


def test_focus_search_filters_out_of_scope_blocked_and_invalid_before_limits(
    tmp_path, monkeypatch
):
    """Withheld/excluded/out-of-scope rows never occupy candidate limits or reorder hits."""
    import core.db.interiority_store as store

    db_clean = OfflineSQLiteDatabase(str(tmp_path / "clean.db"), agent_instance="inst_cap")
    db_polluted = OfflineSQLiteDatabase(str(tmp_path / "polluted.db"), agent_instance="inst_cap")
    try:
        alice_c, _, _ = _seed_polluted_scope(db_clean, instance_id="inst_cap", add_noise=False)
        alice_p, blocked_ids, invalid_ids = _seed_polluted_scope(
            db_polluted, instance_id="inst_cap", add_noise=True,
        )
        monkeypatch.setattr(store, "_MAX_TOKEN_CANDIDATES", 2)
        monkeypatch.setattr(store, "_MAX_CANDIDATE_ROWS", 2)

        def _query(db, alice, *, excluded=(), invalid=()):
            validator_calls = 0
            tracker = _SQLWorkTracker(db.conn)
            orig_conn = db.conn
            db.conn = tracker
            try:
                def _validator(item):
                    nonlocal validator_calls
                    validator_calls += 1
                    return int(item["id"]) not in invalid

                results = store.list_experiences_in_scope(
                    db, "origin_relation_id = ?", ("inst_cap", alice["relation_id"]), 2,
                    focus="zircao exclusiva", relation_id=alice["relation_id"],
                    exclude_ids=excluded, focus_validator=_validator,
                )
            finally:
                db.conn = orig_conn
            return results, tracker, validator_calls

        clean_res, _, _ = _query(db_clean, alice_c)
        polluted_res, tracker, validator_calls = _query(
            db_polluted, alice_p, excluded=blocked_ids, invalid=invalid_ids
        )
        assert [item["idempotency_key"] for item in polluted_res] == [
            item["idempotency_key"] for item in clean_res
        ] == ["cap-auth-best", "cap-auth-second"]
        assert validator_calls == 22  # 20 distinct invalid + 2 authorized (oos/blocked filtered in SQL)
        assert tracker.rows_by_table["interiority_experience_tokens"] <= 2 * 22
        assert all("OFFSET" not in sql.upper() for sql in tracker.sql_log)
    finally:
        db_clean.close()
        db_polluted.close()


def test_focus_search_hard_caps_bound_rows_read_and_validator_calls_with_256_invalid_anchors(
    tmp_path, monkeypatch
):
    """Hard caps=8 strictly bound rows read and validator calls against 256 invalid anchors."""
    import core.db.interiority_store as store

    db = OfflineSQLiteDatabase(str(tmp_path / "hard_cap.db"), agent_instance="inst_hard_cap")
    try:
        alice = setup_scope(db, instance_id="inst_hard_cap", participant="alice")
        valid_ref = f"conversation#{alice['conversation_id']}"
        ensure_schema(db)

        _create_admitted(
            db, instance_id="inst_hard_cap", relation_id=alice["relation_id"],
            origin_class="relation_private", key="hc-authorized-old",
            content="Registro autorizado antigo sobre berilo exclusivo.", ref=valid_ref,
        )
        invalid_ids: set[int] = set()
        for idx in range(256):
            inv_id, _ = _seed_distinct_conv_experience(
                db, instance_id="inst_hard_cap", relation_id=alice["relation_id"],
                key=f"hc-invalid-{idx}", content=f"Registro invalido {idx} sobre berilo exclusivo.",
            )
            invalid_ids.add(inv_id)
        db.conn.commit()

        def _run_with_caps(scan_cap: int, val_cap: int, *, focus: str):
            monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", scan_cap)
            monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", val_cap)
            validator_calls = 0
            tracker = _SQLWorkTracker(db.conn)
            orig_conn = db.conn
            db.conn = tracker
            try:
                def _counting_validator(item):
                    nonlocal validator_calls
                    validator_calls += 1
                    return int(item["id"]) not in invalid_ids

                store.list_experiences_in_scope(
                    db, "origin_relation_id = ?", ("inst_hard_cap", alice["relation_id"]), 2,
                    focus=focus, relation_id=alice["relation_id"],
                    focus_validator=_counting_validator,
                )
            finally:
                db.conn = orig_conn
            return tracker, validator_calls

        # 1) Single-token reproduction: 256 invalid + 1 authorized, both caps = 8.
        t1, calls1 = _run_with_caps(8, 8, focus="berilo")
        assert calls1 <= 8
        assert t1.rows_by_table["interiority_experience_tokens"] <= 8
        assert all("OFFSET" not in sql.upper() for sql in t1.sql_log)

        # 2) Multi-token query: 2 tokens, both caps = 8.
        t2, calls2 = _run_with_caps(8, 8, focus="berilo exclusivo")
        assert calls2 <= 8
        assert t2.rows_by_table["interiority_experience_tokens"] <= 16
        assert all("OFFSET" not in sql.upper() for sql in t2.sql_log)

        # 3) _MAX_TOKEN_SCAN_ROWS = 8 alone still bounds single-token scan and validation.
        t3, calls3 = _run_with_caps(8, 100, focus="berilo")
        assert t3.rows_by_table["interiority_experience_tokens"] <= 8
        assert calls3 <= 8

        # 4) _MAX_TOTAL_VALIDATED_ROWS = 8 alone still bounds total validations across tokens.
        t4, calls4 = _run_with_caps(100, 8, focus="berilo exclusivo")
        assert calls4 <= 8
        assert t4.rows_by_table["interiority_experience_tokens"] <= 16
    finally:
        db.close()


def test_e2e_context_retrieve_bounds_distinct_anchors_and_preserves_authorized_ranking(
    tmp_path, monkeypatch
):
    """E2E context.retrieve bounds distinct-anchor work under caps and preserves order within budget."""
    import core.db.interiority_store as store
    import engines.interiority_context as ctx_mod

    db = OfflineSQLiteDatabase(str(tmp_path / "cap_e2e.db"), agent_instance="inst_cap_e2e")
    try:
        ensure_correction_schema(db)
        alice = setup_scope(db, instance_id="inst_cap_e2e", participant="alice")
        carol = setup_scope(db, instance_id="inst_cap_e2e", participant="carol")
        adapter = alice["adapter"]
        claims = alice["claims"]
        valid_ref = f"conversation#{alice['conversation_id']}"
        orig_support = ctx_mod._current_anchor_support
        orig_conn = db.conn

        def _call_tracked(focus: str, limit: int = 2):
            anchor_calls = 0

            def _counting_support(*args, **kwargs):
                nonlocal anchor_calls
                anchor_calls += 1
                return orig_support(*args, **kwargs)

            monkeypatch.setattr(ctx_mod, "_current_anchor_support", _counting_support)
            tracker = _SQLWorkTracker(orig_conn)
            db.conn = tracker
            try:
                res = adapter.call("context.retrieve", {**claims, "focus": focus, "limit": limit})
            finally:
                db.conn = orig_conn
                monkeypatch.setattr(ctx_mod, "_current_anchor_support", orig_support)
            return res, tracker, anchor_calls

        auth_second = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado secundario sobre prisma comum.",
            "source_refs": [valid_ref], "idempotency_key": "e2e-auth-second",
        })
        auth_best = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado principal sobre prisma selenita.",
            "source_refs": [valid_ref], "idempotency_key": "e2e-auth-best",
        })
        for idx in range(10):
            blk = adapter.call("experience.intake", {
                **claims, "content": f"Registro bloqueado {idx} sobre prisma selenita.",
                "source_refs": [valid_ref], "idempotency_key": f"e2e-blk-{idx}",
            })
            adapter.call("correction.apply", {
                **claims, "idempotency_key": f"e2e-corr-{idx}", "action": "correction",
                "target_kind": "experience", "target_id": blk["experience_id"],
                "reason": "bloqueio de teste", "source_refs": [valid_ref],
            })

        def _seed_revoked_batch(start: int, stop: int) -> None:
            conv_ids = []
            for idx in range(start, stop):
                _, cid = _seed_distinct_conv_experience(
                    db, instance_id="inst_cap_e2e", relation_id=alice["relation_id"],
                    key=f"e2e-rev-distinct-{idx}",
                    content=f"Registro revogado distinto {idx} sobre prisma selenita.",
                )
                conv_ids.append(cid)
            db.conn.executemany(
                "UPDATE conversations SET user_id = ?, relation_id = ? WHERE id = ?",
                [("carol", carol["relation_id"], cid) for cid in conv_ids],
            )
            db.conn.commit()

        # Part A: 25 distinct revoked anchors exceed candidate limits (2) within work caps (64) ->
        # authorized results keep exact selection and order.
        _seed_revoked_batch(0, 25)
        monkeypatch.setattr(store, "_MAX_TOKEN_CANDIDATES", 2)
        monkeypatch.setattr(store, "_MAX_CANDIDATE_ROWS", 2)
        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 64)
        monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 64)

        ctx_a, tracker_a, calls_a = _call_tracked("prisma selenita")
        exp_a = [it for it in ctx_a["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_a] == [
            auth_best["experience_id"], auth_second["experience_id"],
        ]
        assert all(it["anchor_valid"] is True for it in exp_a)
        assert calls_a <= 3  # revoked anchors excluded in partial index before scan/validation
        assert tracker_a.rows_by_table["interiority_experience_tokens"] <= 128
        assert tracker_a.exp_and_token_queries()
        assert all("OFFSET" not in sql.upper() for sql in tracker_a.exp_and_token_queries())
        monkeypatch.undo()

        # Part B: 256 distinct revoked anchors under hard caps = 8 ->
        # scans, validator calls, and distinct-anchor SQL queries are strictly bounded.
        _seed_revoked_batch(25, 256)
        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
        monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

        ctx_b, tracker_b, calls_b = _call_tracked("prisma selenita")
        exp_b = [it for it in ctx_b["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_b] == [
            auth_best["experience_id"], auth_second["experience_id"],
        ]
        assert all(it["anchor_valid"] is True for it in exp_b)
        assert calls_b <= 8
        assert tracker_b.rows_by_table["interiority_experience_tokens"] <= 16
        assert len([s for s in tracker_b.sql_log if "FROM conversations" in s]) <= 8
        assert tracker_b.rows_by_table["interiority_experiences"] <= 11  # val_cap(8) + recency(limit+1)
        assert tracker_b.exp_and_token_queries()
        assert all("OFFSET" not in sql.upper() for sql in tracker_b.exp_and_token_queries())
        monkeypatch.undo()

        # Part C: 40 newer valid single-token rows ("prisma") saturate caps = 8,
        # yet work stays strictly bounded and the older multi-token hit still ranks #1.
        auth_multi = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado multi-termo sobre prisma topazio.",
            "source_refs": [valid_ref], "idempotency_key": "e2e-auth-multi-topazio",
        })
        for idx in range(40):
            _create_admitted(
                db, instance_id="inst_cap_e2e", relation_id=alice["relation_id"],
                origin_class="relation_private", key=f"e2e-valid-prisma-{idx}",
                content=f"Registro valido recente {idx} apenas sobre prisma.", ref=valid_ref,
            )

        monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
        monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

        ctx_c, tracker_c, calls_c = _call_tracked("prisma topazio")
        exp_c = [it for it in ctx_c["items"] if it["item_kind"] == "experience"]
        assert exp_c[0]["item_id"] == auth_multi["experience_id"]
        assert exp_c[0]["anchor_valid"] is True
        assert calls_c <= 8
        assert tracker_c.rows_by_table["interiority_experience_tokens"] <= 16
        assert tracker_c.rows_by_table["interiority_experiences"] <= 8
        assert tracker_c.exp_and_token_queries()
        assert all("OFFSET" not in sql.upper() for sql in tracker_c.exp_and_token_queries())
    finally:
        db.close()
