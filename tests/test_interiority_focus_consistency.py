"""Regression tests for PR #156 review round 3 fixes:

1. Contradicted conversation edits drop ``anchor_eligible`` before focus scan
   so withheld contradicted text cannot displace authorized results under hard
   caps, and restoring the conversation restores eligibility.
2. ``authorized_aggregate`` anchor eligibility follows the canonical
   ``is_globally_readable`` rule on insert, backfill, metadata revocation, and
   metadata restoration (``source_kind``, ``provenance_json``, ``source_refs_json``).
3. Large exclusion sets (500 and 501+ IDs) remain filtered in SQL before limits
   in both focus search and multi-branch recency search without hitting
   SQLite's 999 SQL variable limit.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from core.db.interiority_focus_index import ANCHOR_ELIGIBILITY_INDEX_NAME
from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    create_experience,
    ensure_schema,
    list_experiences_in_scope,
)
from core.db.knowledge_question_anchors import verify_anchor_support
from engines.m4_offline_helpers import setup_scope
from engines.m4_offline_protocol import OfflineSQLiteDatabase


def _insert_conversation(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    relation_id: str,
    user_input: str = "O contrato foi aceito.",
    ai_response: str = "Registrado com clareza.",
) -> int:
    cur = db.conn.execute(
        "INSERT INTO conversations "
        "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES ('alice', 'alice', ?, ?, ?, ?)",
        (user_input, ai_response, relation_id, instance_id),
    )
    return int(cur.lastrowid)


def _insert_aggregate_gap(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    topic: str,
    source_kind: str = "world",
    source_refs_json: str = '["research#1"]',
    provenance_json: str = "{}",
) -> int:
    cur = db.conn.execute(
        "INSERT INTO knowledge_gaps "
        "(user_id, agent_instance, ownership_class, origin_class, origin_relation_id,"
        " source_refs_json, provenance_json, topic, the_gap, source_kind, origin_quarantined) "
        "VALUES ('system', ?, 'authorized_aggregate', 'authorized_aggregate', NULL,"
        " ?, ?, ?, ?, ?, 0)",
        (instance_id, source_refs_json, provenance_json, topic, f"Lacuna sobre {topic}", source_kind),
    )
    return int(cur.lastrowid)


def _create_admitted(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    relation_id: str,
    key: str,
    content: str,
    ref: str,
) -> dict[str, Any]:
    return create_experience(
        db, agent_instance=instance_id, user_id="alice", origin_relation_id=relation_id,
        origin_class="relation_private", idempotency_key=key, content=content,
        source_refs=[ref], anchor_support={"supported": True, "refs": {ref: "verified"}},
        lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
    )


def _seed_contradiction_db(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    contradicted_template: str,
    contradicted_count: int = 16,
) -> dict[str, Any]:
    ensure_correction_schema(db)
    alice = setup_scope(db, instance_id=instance_id, participant="alice")
    adapter, claims = alice["adapter"], alice["claims"]
    valid_ref = f"conversation#{alice['conversation_id']}"

    auth_second = adapter.call("experience.intake", {
        **claims, "content": "Registro autorizado secundario sobre prisma comum.",
        "source_refs": [valid_ref], "idempotency_key": "contra-auth-second",
    })
    auth_best = adapter.call("experience.intake", {
        **claims, "content": "Registro autorizado principal sobre prisma selenita.",
        "source_refs": [valid_ref], "idempotency_key": "contra-auth-best",
    })

    conv_ids: list[int] = []
    exp_ids: list[int] = []
    for idx in range(contradicted_count):
        cid = _insert_conversation(
            db, instance_id=instance_id, relation_id=alice["relation_id"],
            user_input="O contrato foi aceito.", ai_response="Confirmado que o contrato foi aceito.",
        )
        exp = _create_admitted(
            db, instance_id=instance_id, relation_id=alice["relation_id"],
            key=f"contra-exp-{idx}", content=contradicted_template.format(idx=idx),
            ref=f"conversation#{cid}",
        )
        conv_ids.append(cid)
        exp_ids.append(int(exp["id"]))

    # Edit source conversations after intake so all 16 become contradicted
    # (half via user_input, half via ai_response).
    for idx, cid in enumerate(conv_ids):
        col = "user_input" if idx % 2 == 0 else "ai_response"
        text = "O contrato foi recusado." if idx % 2 == 0 else "Na revisao, o contrato foi recusado."
        db.conn.execute(f"UPDATE conversations SET {col} = ? WHERE id = ?", (text, cid))
    db.conn.commit()
    return {
        "alice": alice,
        "auth_best_id": int(auth_best["experience_id"]),
        "auth_second_id": int(auth_second["experience_id"]),
        "conv_ids": conv_ids,
        "exp_ids": exp_ids,
    }


def test_contradicted_conversation_edit_preserves_authorized_ids_and_order_under_caps(
    tmp_path, monkeypatch
):
    """Editing source conversations to contradict 16 newer rows never alters authorized results."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    db_u = OfflineSQLiteDatabase(str(tmp_path / "contra_unmatched.db"), agent_instance="inst_contra")
    db_m = OfflineSQLiteDatabase(str(tmp_path / "contra_matching.db"), agent_instance="inst_contra")
    try:
        seed_u = _seed_contradiction_db(
            db_u, instance_id="inst_contra",
            contradicted_template="O contrato foi aceito sobre cafe e clima {idx}.",
            contradicted_count=16,
        )
        seed_m = _seed_contradiction_db(
            db_m, instance_id="inst_contra",
            contradicted_template="O contrato foi aceito sobre prisma selenita {idx}.",
            contradicted_count=16,
        )

        assert seed_u["auth_best_id"] == seed_m["auth_best_id"]
        assert seed_u["auth_second_id"] == seed_m["auth_second_id"]
        assert seed_u["exp_ids"] == seed_m["exp_ids"]

        ctx_u = seed_u["alice"]["adapter"].call(
            "context.retrieve",
            {**seed_u["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
        )
        ctx_m = seed_m["alice"]["adapter"].call(
            "context.retrieve",
            {**seed_m["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
        )
        exp_u = [it for it in ctx_u["items"] if it["item_kind"] == "experience"]
        exp_m = [it for it in ctx_m["items"] if it["item_kind"] == "experience"]

        expected_ids = [seed_u["auth_best_id"], seed_u["auth_second_id"]]
        assert [it["item_id"] for it in exp_u] == expected_ids
        assert [it["item_id"] for it in exp_m] == expected_ids
        assert all(it["anchor_valid"] is True for it in exp_u)
        assert all(it["anchor_valid"] is True for it in exp_m)

        # Contradicted rows are all ineligible (fail-closed) and revalidation respects caps=8.
        ph = ",".join("?" for _ in seed_m["exp_ids"])
        assert db_m.conn.execute(
            f"SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id IN ({ph})",
            seed_m["exp_ids"],
        ).fetchone()[0] == 0
        remaining_stale = db_m.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
        ).fetchone()[0]
        assert 8 <= remaining_stale < len(seed_m["exp_ids"])

        # Editing the newest source conversation back removes contradiction and restores retrieval.
        target_cid, target_eid = seed_m["conv_ids"][-1], seed_m["exp_ids"][-1]
        db_m.conn.execute(
            "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
            ("O contrato foi aceito.", "Confirmado que o contrato foi aceito.", target_cid),
        )
        db_m.conn.commit()
        restored = seed_m["alice"]["adapter"].call(
            "context.retrieve",
            {**seed_m["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
        )
        restored_exp = [it for it in restored["items"] if it["item_kind"] == "experience"]
        assert restored_exp[0]["item_id"] == target_eid
        assert restored_exp[0]["anchor_valid"] is True

        # Creating an experience against an already-contradicting conversation starts ineligible.
        pre_cid = _insert_conversation(
            db_m, instance_id="inst_contra", relation_id=seed_m["alice"]["relation_id"],
            user_input="O pagamento ficou pendente.", ai_response="Entendido.",
        )
        pre_exp = _create_admitted(
            db_m, instance_id="inst_contra", relation_id=seed_m["alice"]["relation_id"],
            key="contra-preexisting", content="O pagamento foi quitado sobre prisma selenita.",
            ref=f"conversation#{pre_cid}",
        )
        assert db_m.conn.execute(
            "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (pre_exp["id"],),
        ).fetchone()[0] == 0
    finally:
        db_u.close()
        db_m.close()


def test_authorized_aggregate_metadata_revocation_and_restoration_matches_canonical_rule(
    tmp_path, monkeypatch
):
    """Aggregate eligibility tracks ``is_globally_readable`` on insert, update, restore, and backfill."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    db = OfflineSQLiteDatabase(str(tmp_path / "agg_meta.db"), agent_instance="inst_agg")
    try:
        ensure_correction_schema(db)
        alice = setup_scope(db, instance_id="inst_agg", participant="alice")
        adapter, claims = alice["adapter"], alice["claims"]
        valid_ref = f"conversation#{alice['conversation_id']}"

        auth_second = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado secundario sobre prisma comum.",
            "source_refs": [valid_ref], "idempotency_key": "agg-auth-second",
        })
        auth_best = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado principal sobre prisma selenita.",
            "source_refs": [valid_ref], "idempotency_key": "agg-auth-best",
        })

        def _verdict(gid: int) -> str:
            ref = f"knowledge_gap#{gid}"
            return verify_anchor_support(
                db, [ref], agent_instance="inst_agg",
                relation_id=alice["relation_id"], participant_user_id="alice",
            )["refs"][ref]

        # Already-unauthorized aggregate gap must be indexed with anchor_eligible = 0.
        bad_gap_id = _insert_aggregate_gap(
            db, instance_id="inst_agg", topic="topico_conversa", source_kind="conversation",
        )
        db.conn.commit()
        bad_exp = _create_admitted(
            db, instance_id="inst_agg", relation_id=alice["relation_id"],
            key="agg-init-invalid",
            content="Experiencia com agregado invalido inicial sobre prisma selenita.",
            ref=f"knowledge_gap#{bad_gap_id}",
        )
        assert _verdict(bad_gap_id) == "unauthorized"
        assert db.conn.execute(
            "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (bad_exp["id"],),
        ).fetchone()[0] == 0

        # Seed 16 valid authorized_aggregate gaps + experiences matching the focus.
        gap_ids: list[int] = []
        exp_ids: list[int] = []
        for idx in range(16):
            gid = _insert_aggregate_gap(
                db, instance_id="inst_agg", topic=f"tema_publico_{idx}", source_kind="world",
            )
            exp = _create_admitted(
                db, instance_id="inst_agg", relation_id=alice["relation_id"],
                key=f"agg-exp-{idx}", content=f"Experiencia agregada {idx} sobre prisma selenita.",
                ref=f"knowledge_gap#{gid}",
            )
            gap_ids.append(gid)
            exp_ids.append(int(exp["id"]))
        db.conn.commit()

        ph = ",".join("?" for _ in exp_ids)
        assert db.conn.execute(
            f"SELECT MIN(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id IN ({ph})",
            exp_ids,
        ).fetchone()[0] == 1

        # Revoke all 16 by changing source_kind from world -> conversation.
        db.conn.executemany(
            "UPDATE knowledge_gaps SET source_kind = ? WHERE id = ?",
            [("conversation", gid) for gid in gap_ids],
        )
        db.conn.commit()

        assert _verdict(gap_ids[-1]) == "unauthorized"
        assert db.conn.execute(
            f"SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id IN ({ph})",
            exp_ids,
        ).fetchone()[0] == 0

        # With caps=8, both authorized hits are preserved in order (16 unauthorized aggregates skipped).
        ctx_revoked = adapter.call(
            "context.retrieve", {**claims, "focus": "prisma selenita", "limit": 2},
        )
        exp_revoked = [it for it in ctx_revoked["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_revoked] == [
            int(auth_best["experience_id"]),
            int(auth_second["experience_id"]),
        ]
        assert all(it["anchor_valid"] is True for it in exp_revoked)

        # Restore newest gap (conversation -> world): becomes eligible and ranks #1 again.
        target_gid, target_eid = gap_ids[-1], exp_ids[-1]
        db.conn.execute("UPDATE knowledge_gaps SET source_kind = 'world' WHERE id = ?", (target_gid,))
        db.conn.commit()
        assert db.conn.execute(
            "SELECT MIN(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (target_eid,),
        ).fetchone()[0] == 1
        ctx_restored = adapter.call(
            "context.retrieve", {**claims, "focus": "prisma selenita", "limit": 2},
        )
        exp_restored = [it for it in ctx_restored["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_restored] == [target_eid, int(auth_best["experience_id"])]
        assert all(it["anchor_valid"] is True for it in exp_restored)

        # Metadata revocation & restoration via provenance_json and source_refs_json.
        for column, bad_val, good_val in (
            ("provenance_json", '{"private_derived": true}', '{"private_derived": false}'),
            ("source_refs_json", "[]", '["research#1"]'),
        ):
            db.conn.execute(f"UPDATE knowledge_gaps SET {column} = ? WHERE id = ?", (bad_val, target_gid))
            db.conn.commit()
            assert _verdict(target_gid) == "unauthorized"
            assert db.conn.execute(
                "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
                (target_eid,),
            ).fetchone()[0] == 0

            db.conn.execute(f"UPDATE knowledge_gaps SET {column} = ? WHERE id = ?", (good_val, target_gid))
            db.conn.commit()
            assert _verdict(target_gid) == "verified"
            assert db.conn.execute(
                "SELECT MIN(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
                (target_eid,),
            ).fetchone()[0] == 1

        # Backfill repairs stale anchor_eligible=1 on an unauthorized aggregate gap.
        db.conn.execute(
            "UPDATE interiority_experience_tokens SET anchor_eligible = 1 WHERE experience_id = ?",
            (bad_exp["id"],),
        )
        db.conn.execute(
            "DELETE FROM interiority_index_state WHERE index_name = ?",
            (ANCHOR_ELIGIBILITY_INDEX_NAME,),
        )
        db.conn.commit()
        ensure_schema(db)
        assert db.conn.execute(
            "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (bad_exp["id"],),
        ).fetchone()[0] == 0
    finally:
        db.close()


def test_large_exclusions_over_500_filter_before_caps_and_respect_999_sql_variable_limit(
    tmp_path, monkeypatch
):
    """500 and 501+ excluded IDs stay filtered in SQL before caps and under 999 SQL variables."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    db = OfflineSQLiteDatabase(str(tmp_path / "large_excl.db"), agent_instance="inst_excl")
    try:
        ensure_correction_schema(db)
        alice = setup_scope(db, instance_id="inst_excl", participant="alice")
        adapter, claims = alice["adapter"], alice["claims"]
        valid_ref = f"conversation#{alice['conversation_id']}"

        auth_second = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado secundario sobre prisma comum.",
            "source_refs": [valid_ref], "idempotency_key": "excl-auth-second",
        })
        auth_best = adapter.call("experience.intake", {
            **claims, "content": "Registro autorizado principal sobre prisma selenita.",
            "source_refs": [valid_ref], "idempotency_key": "excl-auth-best",
        })

        # Insert 501 newer admitted experiences matching the focus and mark them blocked.
        now = "2026-12-15T00:00:00+00:00"
        cur = db.conn.cursor()
        blocked_ids: list[int] = []
        for idx in range(501):
            cur.execute(
                "INSERT INTO interiority_experiences"
                " (agent_instance, user_id, origin_relation_id, origin_class, idempotency_key,"
                "  content, source_refs_json, anchor_support_json, lifecycle_state,"
                "  refusal_reason, pending_review, version, created_at, updated_at)"
                " VALUES ('inst_excl', 'alice', ?, 'relation_private', ?, ?, ?, ?,"
                "  ?, NULL, 0, 1, ?, ?)",
                (
                    alice["relation_id"], f"excl-blk-{idx}",
                    f"Registro bloqueado {idx} sobre prisma selenita.",
                    f'["{valid_ref}"]', '{"supported": true}', EXPERIENCE_ADMITTED, now, now,
                ),
            )
            blocked_ids.append(int(cur.lastrowid))
        cur.executemany(
            "INSERT INTO interiority_experience_tokens"
            " (experience_id, agent_instance, user_id, origin_class,"
            "  origin_relation_id, token, anchor_eligible)"
            " VALUES (?, 'inst_excl', 'alice', 'relation_private', ?, ?, 1)",
            [(eid, alice["relation_id"], tok) for eid in blocked_ids for tok in ("prisma", "selenita")],
        )
        db.conn.commit()
        corr = adapter.call("correction.apply", {
            **claims, "idempotency_key": "excl-bulk-corr", "action": "correction",
            "target_kind": "experience", "target_id": blocked_ids[0],
            "reason": "bloqueio em massa para regressao", "source_refs": [valid_ref],
        })
        corr_id = int(corr["correction_id"])
        db.conn.executemany(
            "INSERT OR IGNORE INTO derived_correction_impacts"
            " (correction_id, agent_instance, origin_relation_id, record_kind,"
            "  record_id, role, state, material_version, created_at, updated_at)"
            " VALUES (?, 'inst_excl', ?, 'experience', ?, 'derived', 'pending', 1, ?, ?)",
            [(corr_id, alice["relation_id"], eid, now, now) for eid in blocked_ids[1:]],
        )
        db.conn.commit()

        # Enforce classic SQLite 999-parameter ceiling.
        if hasattr(db.conn, "setlimit") and hasattr(sqlite3, "SQLITE_LIMIT_VARIABLE_NUMBER"):
            db.conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)

        vis = "(origin_relation_id = ? OR origin_class IN (?, ?))"
        params = ("inst_excl", alice["relation_id"], "instance_global", "authorized_aggregate")
        expected_ids = [int(auth_best["experience_id"]), int(auth_second["experience_id"])]

        # 1) Focus search with 501 excluded IDs under caps=8 preserves authorized hits in order.
        focus_501 = list_experiences_in_scope(
            db, vis, params, 2, focus="prisma selenita",
            relation_id=alice["relation_id"], exclude_ids=set(blocked_ids),
            focus_validator=lambda _item: True,
        )
        assert [int(item["id"]) for item in focus_501] == expected_ids

        # 2) Multi-branch recency search with 500 AND 501 excluded IDs under 999-variable limit.
        recency_500 = list_experiences_in_scope(
            db, vis, params, 2, focus="", relation_id=alice["relation_id"],
            exclude_ids=set(blocked_ids[:500]),
        )
        assert [int(item["id"]) for item in recency_500] == [blocked_ids[-1], expected_ids[0]]

        recency_501 = list_experiences_in_scope(
            db, vis, params, 2, focus="", relation_id=alice["relation_id"],
            exclude_ids=set(blocked_ids),
        )
        assert [int(item["id"]) for item in recency_501] == expected_ids

        # 3) End-to-end context.retrieve for both focus and recency with 501 pending impacts.
        ctx_focus = adapter.call("context.retrieve", {**claims, "focus": "prisma selenita", "limit": 2})
        exp_focus = [it for it in ctx_focus["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_focus] == expected_ids
        assert all(it["anchor_valid"] is True for it in exp_focus)
        assert ctx_focus["correction_withheld"]["pending"] == 501

        ctx_recency = adapter.call("context.retrieve", {**claims, "focus": "", "limit": 2})
        exp_recency = [it for it in ctx_recency["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_recency] == expected_ids
        assert all(it["anchor_valid"] is True for it in exp_recency)
    finally:
        db.close()
