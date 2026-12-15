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


def test_anchor_stale_migration_recovers_after_interruption_and_revalidation_finds_pending(
    tmp_path,
):
    """Interrupting ensure_focus_index_schema after ADD COLUMN anchor_stale resumes cleanly on retry."""
    from core.db.derived_corrections import ensure_schema as ensure_correction_schema
    from core.db.interiority_focus_index import (
        ANCHOR_STALE_MIGRATION_NAME,
        ensure_focus_index_schema,
    )

    db_path = str(tmp_path / "anchor_stale_interrupt.db")
    db = OfflineSQLiteDatabase(db_path, agent_instance="inst_mig")
    try:
        ensure_correction_schema(db)
        alice = setup_scope(db, instance_id="inst_mig", participant="alice")
        adapter, claims = alice["adapter"], alice["claims"]
        base_ref = f"conversation#{alice['conversation_id']}"

        auth_base = adapter.call("experience.intake", {
            **claims,
            "content": "Registro base autorizado sobre prisma selenita.",
            "source_refs": [base_ref],
            "idempotency_key": "mig-auth-base",
        })

        # Create two newer experiences backed by distinct conversations: one will become
        # contradicted and one will remain valid after a benign conversation edit.
        cid_contra = int(
            db.conn.execute(
                "INSERT INTO conversations "
                "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
                "VALUES ('alice', 'alice', 'O contrato foi aceito.', 'Confirmado.', ?, 'inst_mig')",
                (alice["relation_id"],),
            ).lastrowid
        )
        exp_contra = create_experience(
            db,
            agent_instance="inst_mig",
            user_id="alice",
            origin_relation_id=alice["relation_id"],
            origin_class="relation_private",
            idempotency_key="mig-exp-contra",
            content="O contrato foi aceito sobre prisma selenita.",
            source_refs=[f"conversation#{cid_contra}"],
            anchor_support={"supported": True, "refs": {f"conversation#{cid_contra}": "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED,
            refusal_reason=None,
            pending_review=False,
        )
        cid_valid = int(
            db.conn.execute(
                "INSERT INTO conversations "
                "(user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
                "VALUES ('alice', 'alice', 'O prazo foi mantido.', 'Confirmado.', ?, 'inst_mig')",
                (alice["relation_id"],),
            ).lastrowid
        )
        exp_valid = create_experience(
            db,
            agent_instance="inst_mig",
            user_id="alice",
            origin_relation_id=alice["relation_id"],
            origin_class="relation_private",
            idempotency_key="mig-exp-valid",
            content="O prazo foi mantido sobre prisma selenita.",
            source_refs=[f"conversation#{cid_valid}"],
            anchor_support={"supported": True, "refs": {f"conversation#{cid_valid}": "verified"}},
            lifecycle_state=EXPERIENCE_ADMITTED,
            refusal_reason=None,
            pending_review=False,
        )

        # Edit both source conversations so both refs are stale = 1.
        db.conn.execute(
            "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
            ("O contrato foi recusado e nao foi aceito.", "Cancelado.", cid_contra),
        )
        db.conn.execute(
            "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
            ("O prazo foi mantido sem alteracao.", "Confirmado novamente.", cid_valid),
        )
        db.conn.commit()

        # Simulate a pre-anchor_stale schema where refs already have stale = 1,
        # but interiority_experience_tokens lacks the anchor_stale column and migration state.
        for (trig_name,) in db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'trg_int_anc_%'"
        ).fetchall():
            db.conn.execute(f"DROP TRIGGER IF EXISTS {trig_name}")
        db.conn.execute(
            "CREATE TABLE interiority_experience_tokens_old ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " experience_id INTEGER NOT NULL REFERENCES interiority_experiences(id),"
            " agent_instance TEXT NOT NULL,"
            " user_id TEXT NOT NULL,"
            " origin_class TEXT NOT NULL,"
            " origin_relation_id TEXT,"
            " token TEXT NOT NULL,"
            " anchor_eligible INTEGER NOT NULL DEFAULT 1,"
            " UNIQUE(experience_id, token))"
        )
        db.conn.execute(
            "INSERT INTO interiority_experience_tokens_old"
            " (id, experience_id, agent_instance, user_id, origin_class, origin_relation_id, token, anchor_eligible)"
            " SELECT id, experience_id, agent_instance, user_id, origin_class, origin_relation_id, token, 1"
            " FROM interiority_experience_tokens"
        )
        db.conn.execute("DROP TABLE interiority_experience_tokens")
        db.conn.execute(
            "ALTER TABLE interiority_experience_tokens_old RENAME TO interiority_experience_tokens"
        )
        # Legacy pre-polarity-SQL DB already had stale = 1 on those two edited refs.
        db.conn.execute(
            "UPDATE interiority_experience_anchor_refs SET stale = 1 WHERE experience_id IN (?, ?)",
            (int(exp_contra["id"]), int(exp_valid["id"])),
        )
        db.conn.execute(
            "DELETE FROM interiority_index_state WHERE index_name = ?",
            (ANCHOR_STALE_MIGRATION_NAME,),
        )
        db.conn.commit()

        # Phase 1: interrupt ensure_focus_index_schema right after ADD COLUMN anchor_stale
        # (when the UPDATE backfill runs).
        class _InterruptOnStaleBackfillCursor:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, sql, params=()):
                if (
                    "UPDATE interiority_experience_tokens" in sql
                    and "SET anchor_stale =" in sql
                    and "CREATE TRIGGER" not in sql
                ):
                    raise RuntimeError("simulated_interrupt_after_add_column_anchor_stale")
                return self._inner.execute(sql, params) if params else self._inner.execute(sql)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        proxy = _InterruptOnStaleBackfillCursor(db.conn.cursor())
        try:
            ensure_focus_index_schema(proxy)
            assert False, "expected simulated interruption after ADD COLUMN anchor_stale"
        except RuntimeError as exc:
            assert "simulated_interrupt_after_add_column_anchor_stale" in str(exc)
        db.conn.rollback()

        # Verify the broken mid-migration state: column exists, ref is stale=1, token has anchor_stale=0.
        cols = {
            row[1]
            for row in db.conn.execute("PRAGMA table_info(interiority_experience_tokens)").fetchall()
        }
        assert "anchor_stale" in cols
        assert db.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
        ).fetchone()[0] == 2
        assert db.conn.execute(
            "SELECT MAX(anchor_stale) FROM interiority_experience_tokens WHERE experience_id IN (?, ?)",
            (int(exp_contra["id"]), int(exp_valid["id"])),
        ).fetchone()[0] == 0

        # Phase 2: rerun migration (via ensure_schema) and confirm recovery.
        ensure_schema(db)
        assert tuple(
            db.conn.execute(
                "SELECT MIN(anchor_stale), MAX(anchor_eligible) FROM interiority_experience_tokens"
                " WHERE experience_id IN (?, ?)",
                (int(exp_contra["id"]), int(exp_valid["id"])),
            ).fetchone()
        ) == (1, 0)
        assert db.conn.execute(
            "SELECT completed FROM interiority_index_state WHERE index_name = ?",
            (ANCHOR_STALE_MIGRATION_NAME,),
        ).fetchone()[0] == 1

        # Phase 3: focus search finds both pending rows through the anchor_stale index,
        # revalidates them, withholds the contradicted one, and returns the valid ones in order.
        ctx = adapter.call(
            "context.retrieve",
            {**claims, "focus": "prisma selenita", "limit": 2},
        )
        exp_items = [it for it in ctx["items"] if it["item_kind"] == "experience"]
        assert [it["item_id"] for it in exp_items] == [
            int(exp_valid["id"]),
            int(auth_base["experience_id"]),
        ]
        assert all(it["anchor_valid"] is True for it in exp_items)
        assert db.conn.execute(
            "SELECT COUNT(*) FROM interiority_experience_anchor_refs WHERE stale = 1"
        ).fetchone()[0] == 0
        assert tuple(
            db.conn.execute(
                "SELECT MAX(anchor_eligible), MAX(anchor_stale) FROM interiority_experience_tokens"
                " WHERE experience_id = ?",
                (int(exp_contra["id"]),),
            ).fetchone()
        ) == (0, 0)
        assert tuple(
            db.conn.execute(
                "SELECT MIN(anchor_eligible), MAX(anchor_stale) FROM interiority_experience_tokens"
                " WHERE experience_id = ?",
                (int(exp_valid["id"]),),
            ).fetchone()
        ) == (1, 0)
    finally:
        db.close()


def test_polarity_sql_trigger_parity_and_interrupted_claims_migration(tmp_path):
    """SQLite polarity trigger matches Python evaluator and polarity_claims_json migration resumes cleanly."""
    from core.db.derived_corrections import ensure_schema as ensure_correction_schema
    from core.db.interiority_anchor_eval import has_direct_polarity_conflict
    from core.db.interiority_focus_index import (
        ANCHOR_POLARITY_MIGRATION_NAME,
        ensure_focus_index_schema,
    )

    db = OfflineSQLiteDatabase(str(tmp_path / "polarity_parity.db"), agent_instance="inst_pol")
    try:
        ensure_correction_schema(db)
        alice = setup_scope(db, instance_id="inst_pol", participant="alice")
        rel_id = alice["relation_id"]

        cases = [
            ("O contrato foi aceito sobre prisma.", "O contrato foi recusado.", "Ok."),
            ("O contrato foi aceito sobre prisma.", "O contrato foi aceito com anexo.", "Multa recusada."),
            ("O pagamento foi quitado.", "O pagamento esta em aberto.", ""),
            ("A tarefa foi concluida.", "A tarefa nao foi concluida.", ""),
            ("A conta esta ativa.", "Ok.", "A conta foi cancelada."),
            ("A afirmacao e verdadeira.", "A afirmacao é falsa.", ""),
            ("O contrato foi aprovado.", "O contrato nao foi realmente aprovado.", ""),
            ("O contrato foi aceito.", "O contrato foi aceito\r\nO contrato foi recusado", ""),
            ("A caixa d'água foi aprovada.", "A caixa d'água foi recusada.", "Sem pendência d'água."),
            ("A caixa d'água foi aprovada.", "A caixa d'água foi aprovada hoje.", "'''"),
            ("O contrato foi aprovado.", "O contrato nao'foi aprovado.", ""),
            ("O contrato foi aceito.", "O contrato foi recusado ✅.", "Cancelado 🔥."),
            ("O contrato foi aceito.", "O contrato foi aceito 👍🏽 hoje.", "Ok 👨‍👩‍👧‍👦."),
            ("A tarefa foi concluida.", "A tarefa nao 😀 concluida.", ""),
            ("O prazo foi mantido.", "O contrato foi recusado \u00df.", ""),
            ("O contrato foi aceito.", "O contrato foi recusado Weiß.", "Ok."),
            ("O contrato foi aceito.", "O contrato foi aceito Weiß.", "Sem pendencia."),
            ("O contrato foi aceito.", "O contrato foi recusadoß.", ""),
            ("O contrato foi aceito.", "O contrato nao Привет foi aceito.", ""),
            ("O contrato foi aceito.", "O contrato foi recusadoЯ.", ""),
            ("O contrato foi aceito.", "O contrato foi recusado 日本語.", ""),
            ("O contrato foi aceito.", "O contrato foi recusado ﬁnal\u00a0e\u00a0a multa foi paga.", ""),
            ("O contrato foi aceito.", "O contrato nao\u2028foi aceito.", ""),
            ("O contrato foi aceito.", "O contrato foi 𝐫𝐞𝐜𝐮𝐬𝐚𝐝𝐨.", ""),
            ("O contrato foi aceito.", "O contrato foi ᴬceito.", ""),
            ("O contrato foi aceito.", "O contrato\x00 foi recusado.", ""),
            ("O contrato foi aceito.", "O contrato\x00 foi aceito.", ""),
            ("O contrato foi aceito.", "O contrato nao\x00foi aceito.", ""),
            ("O contrato\x00 foi aceito.", "O contrato\x00 Weiß\x00 foi recusado.", ""),
        ]
        for idx, (exp_text, u_in, ai_out) in enumerate(cases):
            cid = int(db.conn.execute(
                "INSERT INTO conversations (user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
                "VALUES ('alice', 'alice', 'Texto neutro inicial.', 'Ok.', ?, 'inst_pol')",
                (rel_id,),
            ).lastrowid)
            exp = create_experience(
                db, agent_instance="inst_pol", user_id="alice",
                origin_relation_id=rel_id, origin_class="relation_private",
                idempotency_key=f"pol-case-{idx}", content=exp_text,
                source_refs=[f"conversation#{cid}"],
                anchor_support={"supported": True, "refs": {f"conversation#{cid}": "verified"}},
                lifecycle_state=EXPERIENCE_ADMITTED, refusal_reason=None, pending_review=False,
            )
            db.conn.execute(
                "UPDATE conversations SET user_input = ?, ai_response = ? WHERE id = ?",
                (u_in, ai_out, cid),
            )
            db.conn.commit()
            expected_valid = 0 if (
                has_direct_polarity_conflict(exp_text, u_in)
                or has_direct_polarity_conflict(exp_text, ai_out)
            ) else 1
            row = db.conn.execute(
                "SELECT valid, stale FROM interiority_experience_anchor_refs WHERE experience_id = ?",
                (int(exp["id"]),),
            ).fetchone()
            assert (int(row[0]), int(row[1])) == (expected_valid, 0), f"mismatch on case {idx}: {row}"

        # Simulate interrupted polarity_claims_json migration (NULL claims + incomplete state).
        cid0 = int(db.conn.execute(
            "SELECT anchor_row_id FROM interiority_experience_anchor_refs WHERE anchor_table = 'conversations' LIMIT 1"
        ).fetchone()[0])
        db.conn.execute("UPDATE interiority_experience_anchor_refs SET polarity_claims_json = NULL WHERE anchor_row_id = ?", (cid0,))
        db.conn.execute("DELETE FROM interiority_index_state WHERE index_name = ?", (ANCHOR_POLARITY_MIGRATION_NAME,))
        db.conn.commit()

        # Even with NULL, malformed, or structurally invalid polarity_claims_json, trigger evaluates synchronously (stale=0).
        exp0 = int(db.conn.execute("SELECT experience_id FROM interiority_experience_anchor_refs WHERE anchor_row_id = ?", (cid0,)).fetchone()[0])
        for claims_val in (
            None, "{bad", '["inválido"]', "[{}]", '[["rejected"]]', '[["bogus","contrato"]]',
            '[["rejected",""]]', '[["rejected","contrato\\u0000"]]', '[["accepted","outro"],{}]',
        ):
            db.conn.execute("UPDATE interiority_experience_anchor_refs SET polarity_claims_json = ? WHERE anchor_row_id = ?", (claims_val, cid0))
            db.conn.execute("UPDATE conversations SET user_input = ? WHERE id = ?", ("O contrato foi recusado.", cid0))
            assert tuple(db.conn.execute("SELECT valid, stale FROM interiority_experience_anchor_refs WHERE anchor_row_id = ?", (cid0,)).fetchone()) == (0, 0)
            assert db.conn.execute("SELECT MAX(anchor_eligible) FROM interiority_experience_tokens WHERE experience_id = ?", (exp0,)).fetchone()[0] == 0
            db.conn.execute("UPDATE conversations SET user_input = ? WHERE id = ?", ("O contrato\x00 foi aceito.", cid0))
            assert tuple(db.conn.execute("SELECT valid, stale FROM interiority_experience_anchor_refs WHERE anchor_row_id = ?", (cid0,)).fetchone()) == (1, 0)
            db.conn.execute("UPDATE conversations SET user_input = ? WHERE id = ?", ("O contrato\x00 foi recusado.", cid0))
            assert tuple(db.conn.execute("SELECT valid, stale FROM interiority_experience_anchor_refs WHERE anchor_row_id = ?", (cid0,)).fetchone()) == (0, 0)
        db.conn.execute("UPDATE interiority_experience_anchor_refs SET polarity_claims_json = NULL WHERE anchor_row_id = ?", (cid0,))
        db.conn.commit()

        # Resuming ensure_focus_index_schema repopulates polarity_claims_json and marks completed.
        ensure_focus_index_schema(db.conn.cursor())
        db.conn.commit()
        assert db.conn.execute("SELECT completed FROM interiority_index_state WHERE index_name = ?", (ANCHOR_POLARITY_MIGRATION_NAME,)).fetchone()[0] == 1
        assert db.conn.execute("SELECT polarity_claims_json FROM interiority_experience_anchor_refs WHERE anchor_row_id = ?", (cid0,)).fetchone()[0] is not None

        db.conn.execute("UPDATE conversations SET user_input = 'O contrato foi aceito com anexo.' WHERE id = ?", (cid0,))
        db.conn.commit()
        row_after = db.conn.execute("SELECT valid, stale FROM interiority_experience_anchor_refs WHERE anchor_row_id = ?", (cid0,)).fetchone()
        assert (int(row_after[0]), int(row_after[1])) == (1, 0)
    finally:
        db.close()
