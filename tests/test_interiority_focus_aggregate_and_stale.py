"""Regression tests for authorized_aggregate SQL alignment and scoped stale revalidation."""
from __future__ import annotations

import json
from typing import Any

import pytest

from core.db.cognitive_ownership import is_globally_readable
from core.db.derived_corrections import ensure_schema as ensure_correction_schema
from core.db.interiority_store import (
    EXPERIENCE_ADMITTED,
    create_experience,
    list_experiences_in_scope,
)
from core.db.knowledge_question_anchors import verify_anchor_support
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
        db,
        agent_instance=instance_id,
        user_id="alice",
        origin_relation_id=relation_id,
        origin_class="relation_private",
        idempotency_key=key,
        content=content,
        source_refs=[ref],
        anchor_support={"supported": True, "refs": {ref: "verified"}},
        lifecycle_state=EXPERIENCE_ADMITTED,
        refusal_reason=None,
        pending_review=False,
    )


def _seed_aggregate_comparison_db(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    text_template: str,
    count: int = 16,
) -> dict[str, Any]:
    ensure_correction_schema(db)
    alice = setup_scope(db, instance_id=instance_id, participant="alice")
    adapter, claims = alice["adapter"], alice["claims"]
    valid_ref = f"conversation#{alice['conversation_id']}"

    auth_second = adapter.call("experience.intake", {
        **claims,
        "content": "Registro autorizado secundario sobre prisma comum.",
        "source_refs": [valid_ref],
        "idempotency_key": "agg-edge-auth-second",
    })
    auth_best = adapter.call("experience.intake", {
        **claims,
        "content": "Registro autorizado principal sobre prisma selenita.",
        "source_refs": [valid_ref],
        "idempotency_key": "agg-edge-auth-best",
    })

    gap_ids: list[int] = []
    exp_ids: list[int] = []
    for idx in range(count):
        gid = _insert_aggregate_gap(
            db, instance_id=instance_id, topic=f"tema_edge_{idx}", source_kind="world",
        )
        exp = _create_admitted(
            db,
            instance_id=instance_id,
            relation_id=alice["relation_id"],
            key=f"agg-edge-exp-{idx}",
            content=text_template.format(idx=idx),
            ref=f"knowledge_gap#{gid}",
        )
        gap_ids.append(gid)
        exp_ids.append(int(exp["id"]))
    db.conn.commit()
    return {
        "alice": alice,
        "auth_best_id": int(auth_best["experience_id"]),
        "auth_second_id": int(auth_second["experience_id"]),
        "gap_ids": gap_ids,
        "exp_ids": exp_ids,
    }


@pytest.mark.parametrize("mode", ["malformed_json", "duplicate_private_derived"])
def test_aggregate_malformed_json_and_duplicate_private_derived_stay_ineligible_under_caps(
    tmp_path, monkeypatch, mode: str
):
    """Refused aggregate metadata drops anchor_eligible before caps without trigger errors."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    db_u = OfflineSQLiteDatabase(str(tmp_path / f"{mode}_unmatched.db"), agent_instance="inst_ag_edge")
    db_m = OfflineSQLiteDatabase(str(tmp_path / f"{mode}_matching.db"), agent_instance="inst_ag_edge")
    try:
        seed_u = _seed_aggregate_comparison_db(
            db_u,
            instance_id="inst_ag_edge",
            text_template="Registro agregado retido {idx} sobre cafe e clima.",
            count=16,
        )
        seed_m = _seed_aggregate_comparison_db(
            db_m,
            instance_id="inst_ag_edge",
            text_template="Registro agregado retido {idx} sobre prisma selenita.",
            count=16,
        )
        assert seed_u["auth_best_id"] == seed_m["auth_best_id"]
        assert seed_u["auth_second_id"] == seed_m["auth_second_id"]
        assert seed_u["exp_ids"] == seed_m["exp_ids"]

        for db, seed in ((db_u, seed_u), (db_m, seed_m)):
            if mode == "malformed_json":
                for idx, gid in enumerate(seed["gap_ids"]):
                    if idx % 3 == 0:
                        db.conn.execute(
                            "UPDATE knowledge_gaps SET provenance_json = ? WHERE id = ?",
                            ("{bad", gid),
                        )
                    elif idx % 3 == 1:
                        db.conn.execute(
                            "UPDATE knowledge_gaps SET source_refs_json = ? WHERE id = ?",
                            ("[bad", gid),
                        )
                    else:
                        db.conn.execute(
                            "UPDATE knowledge_gaps SET provenance_json = ? WHERE id = ?",
                            ('{"private_derived": null}', gid),
                        )
            else:
                db.conn.executemany(
                    "UPDATE knowledge_gaps SET provenance_json = ? WHERE id = ?",
                    [('{"private_derived": false, "private_derived": true}', gid) for gid in seed["gap_ids"]],
                )
            db.conn.commit()

            # Reader contract refuses every modified gap, and triggers kept anchor_eligible=0 before caps.
            for gid in seed["gap_ids"]:
                row = dict(db.conn.execute("SELECT * FROM knowledge_gaps WHERE id = ?", (gid,)).fetchone())
                assert is_globally_readable(row, agent_instance="inst_ag_edge") is False
                verdict = verify_anchor_support(
                    db, [f"knowledge_gap#{gid}"],
                    agent_instance="inst_ag_edge",
                    relation_id=seed["alice"]["relation_id"],
                    participant_user_id="alice",
                )["refs"][f"knowledge_gap#{gid}"]
                assert verdict in {"unauthorized", "unverifiable"}

            ph = ",".join("?" for _ in seed["exp_ids"])
            assert db.conn.execute(
                f"SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id IN ({ph})",
                seed["exp_ids"],
            ).fetchone()[0] == 0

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

        # Restoring valid metadata (and last-key-false duplicate matching json.loads) restores eligibility.
        target_gid, target_eid = seed_m["gap_ids"][-1], seed_m["exp_ids"][-1]
        restored_prov = (
            '{"private_derived": false}'
            if mode == "malformed_json"
            else '{"private_derived": true, "private_derived": false}'
        )
        db_m.conn.execute(
            "UPDATE knowledge_gaps SET provenance_json = ?, source_refs_json = ? WHERE id = ?",
            (restored_prov, '["research#1"]', target_gid),
        )
        db_m.conn.commit()
        restored_row = dict(db_m.conn.execute("SELECT * FROM knowledge_gaps WHERE id = ?", (target_gid,)).fetchone())
        assert is_globally_readable(restored_row, agent_instance="inst_ag_edge") is True
        assert db_m.conn.execute(
            "SELECT MIN(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
            (target_eid,),
        ).fetchone()[0] == 1

        restored_ctx = seed_m["alice"]["adapter"].call(
            "context.retrieve",
            {**seed_m["alice"]["claims"], "focus": "prisma selenita", "limit": 2},
        )
        restored_exp = [it for it in restored_ctx["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in restored_exp] == [target_eid, seed_m["auth_best_id"]]
        assert all(it["anchor_valid"] is True for it in restored_exp)
    finally:
        db_u.close()
        db_m.close()


def _insert_stale_conv_exp(
    db: OfflineSQLiteDatabase,
    *,
    instance_id: str,
    relation_id: str,
    user_id: str,
    key: str,
    content: str,
) -> int:
    cur = db.conn.execute(
        "INSERT INTO conversations "
        "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, 'O contrato foi aceito.', 'Confirmado.', ?, ?)",
        (user_id, user_id, relation_id, instance_id),
    )
    cid = int(cur.lastrowid)
    exp = create_experience(
        db,
        agent_instance=instance_id,
        user_id=user_id,
        origin_relation_id=relation_id,
        origin_class="relation_private",
        idempotency_key=key,
        content=f"O contrato foi aceito. {content}",
        source_refs=[f"conversation#{cid}"],
        anchor_support={"supported": True, "refs": {f"conversation#{cid}": "verified"}},
        lifecycle_state=EXPERIENCE_ADMITTED,
        refusal_reason=None,
        pending_review=False,
    )
    # Unmigrated polarity_claims_json=NULL produces a genuine stale=1 ref on conversation update.
    db.conn.execute(
        "UPDATE interiority_experience_anchor_refs SET polarity_claims_json = NULL WHERE experience_id = ?",
        (int(exp["id"]),),
    )
    db.conn.execute(
        "UPDATE conversations SET user_input = 'O contrato foi aceito novamente Weiß.' WHERE id = ?",
        (cid,),
    )
    return int(exp["id"])


def test_stale_anchor_revalidation_scoped_to_query_and_bounds_sqlite_work(
    tmp_path, monkeypatch
):
    """Out-of-scope and unrelated-topic stale anchors stay untouched and O(1)."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    metrics: dict[int, dict[str, Any]] = {}
    for stale_count in (16, 256):
        db = OfflineSQLiteDatabase(
            str(tmp_path / f"stale_scope_{stale_count}.db"),
            agent_instance="inst_query",
        )
        try:
            ensure_correction_schema(db)
            alice = setup_scope(db, instance_id="inst_query", participant="alice")
            carol = setup_scope(db, instance_id="inst_query", participant="carol")
            bob = setup_scope(db, instance_id="inst_other", participant="bob")
            valid_ref = f"conversation#{alice['conversation_id']}"

            auth_second = alice["adapter"].call("experience.intake", {
                **alice["claims"],
                "content": "Registro autorizado secundario sobre prisma comum.",
                "source_refs": [valid_ref],
                "idempotency_key": "stale-auth-second",
            })
            auth_best = alice["adapter"].call("experience.intake", {
                **alice["claims"],
                "content": "Registro autorizado principal sobre prisma selenita.",
                "source_refs": [valid_ref],
                "idempotency_key": "stale-auth-best",
            })

            out_of_scope_exp_ids: list[int] = []
            for idx in range(stale_count):
                # Other instance matching focus tokens.
                out_of_scope_exp_ids.append(
                    _insert_stale_conv_exp(
                        db,
                        instance_id="inst_other",
                        relation_id=bob["relation_id"],
                        user_id="bob",
                        key=f"other-inst-{idx}",
                        content=f"Outra instancia {idx} sobre prisma selenita.",
                    )
                )
                # Same instance, other relation matching focus tokens.
                out_of_scope_exp_ids.append(
                    _insert_stale_conv_exp(
                        db,
                        instance_id="inst_query",
                        relation_id=carol["relation_id"],
                        user_id="carol",
                        key=f"other-rel-{idx}",
                        content=f"Outra relacao {idx} sobre prisma selenita.",
                    )
                )
            # Same instance and same relation, unrelated topic tokens (scaled with stale_count).
            for idx in range(stale_count):
                out_of_scope_exp_ids.append(
                    _insert_stale_conv_exp(
                        db,
                        instance_id="inst_query",
                        relation_id=alice["relation_id"],
                        user_id="alice",
                        key=f"other-tok-{idx}",
                        content=f"Topico diverso {idx} sobre cafe e clima.",
                    )
                )
            db.conn.commit()

            expected_stale = len(out_of_scope_exp_ids)
            assert db.conn.execute(
                "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
            ).fetchone()[0] == expected_stale

            vis = "(origin_relation_id = ? OR origin_class IN (?, ?))"
            params = ("inst_query", alice["relation_id"], "instance_global", "authorized_aggregate")

            list_res, list_steps = _measure_sqlite_vm_steps(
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
            ctx_res, ctx_steps = _measure_sqlite_vm_steps(
                db.conn,
                lambda: alice["adapter"].call(
                    "context.retrieve",
                    {**alice["claims"], "focus": "prisma selenita", "limit": 2},
                ),
            )

            expected_ids = [int(auth_best["experience_id"]), int(auth_second["experience_id"])]
            assert [int(it["id"]) for it in list_res] == expected_ids
            exp_ctx = [it for it in ctx_res["items"] if it["item_kind"] == "experience"]
            assert [it["item_id"] for it in exp_ctx] == expected_ids
            assert all(it["anchor_valid"] is True for it in exp_ctx)

            # Out-of-scope and unrelated-token stale rows were NEVER reconciled by alice's query.
            assert db.conn.execute(
                "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
            ).fetchone()[0] == expected_stale

            metrics[stale_count] = {
                "ids": [it["item_id"] for it in exp_ctx],
                "list_steps": list_steps,
                "ctx_steps": ctx_steps,
            }
        finally:
            db.close()

    small, large = metrics[16], metrics[256]
    assert small["ids"] == large["ids"]
    assert large["list_steps"] <= small["list_steps"] * 1.2 + 200
    assert large["ctx_steps"] <= small["ctx_steps"] * 1.3 + 500


def test_aggregate_edge_whitespace_and_unicode_digits_stay_eligible_on_update(
    tmp_path, monkeypatch
):
    """Source updates accepted by is_globally_readable keep anchor_eligible=1 and focus results."""
    import core.db.interiority_store as store

    monkeypatch.setattr(store, "_MAX_TOKEN_SCAN_ROWS", 8)
    monkeypatch.setattr(store, "_MAX_TOTAL_VALIDATED_ROWS", 8)

    db = OfflineSQLiteDatabase(
        str(tmp_path / "agg_unicode_ws.db"), agent_instance="inst_ag_norm"
    )
    try:
        seed = _seed_aggregate_comparison_db(
            db,
            instance_id="inst_ag_norm",
            text_template="Registro agregado valido {idx} sobre prisma selenita.",
            count=2,
        )
        alice = seed["alice"]
        target_gid, target_eid = seed["gap_ids"][-1], seed["exp_ids"][-1]
        other_eid = seed["exp_ids"][0]

        cases = [
            (json.dumps(["\t research#1 \n"]), "\tworld\n"),
            (json.dumps(["\r\nwork_run#7\t"]), "world"),
            (json.dumps(["research#\u0661\u0662"], ensure_ascii=False), "world"),
            (json.dumps(["\tresearch#\uff11\uff12\n"], ensure_ascii=False), "\nwork_reading\r"),
        ]
        for refs_json, source_kind in cases:
            # First drop eligibility via invalid JSON, then update to accepted form.
            db.conn.execute(
                "UPDATE knowledge_gaps SET source_refs_json = ? WHERE id = ?",
                ("[bad", target_gid),
            )
            assert db.conn.execute(
                "SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
                (target_eid,),
            ).fetchone()[0] == 0

            db.conn.execute(
                "UPDATE knowledge_gaps SET source_refs_json = ?, source_kind = ?, provenance_json = ? WHERE id = ?",
                (refs_json, source_kind, '{"private_derived": false}', target_gid),
            )
            db.conn.commit()

            row = dict(
                db.conn.execute("SELECT * FROM knowledge_gaps WHERE id = ?", (target_gid,)).fetchone()
            )
            assert is_globally_readable(row, agent_instance="inst_ag_norm") is True
            verdict = verify_anchor_support(
                db,
                [f"knowledge_gap#{target_gid}"],
                agent_instance="inst_ag_norm",
                relation_id=alice["relation_id"],
                participant_user_id="alice",
            )["refs"][f"knowledge_gap#{target_gid}"]
            assert verdict == "verified"
            assert db.conn.execute(
                "SELECT MIN(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?",
                (target_eid,),
            ).fetchone()[0] == 1

            ctx = alice["adapter"].call(
                "context.retrieve",
                {**alice["claims"], "focus": "prisma selenita", "limit": 2},
            )
            exp_items = [it for it in ctx["items"] if it["item_kind"] == "experience"]
            assert [it["item_id"] for it in exp_items] == [target_eid, other_eid]
            assert all(it["anchor_valid"] is True for it in exp_items)
    finally:
        db.close()
