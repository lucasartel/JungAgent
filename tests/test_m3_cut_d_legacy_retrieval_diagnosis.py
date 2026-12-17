"""M3/Cut D synthetic diagnostics using the canonical legacy and MCP readers."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.database import HybridDatabaseManager
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from engines.transport_identity import (
    issue_transport_credential,
    revoke_transport_credential,
)

_INST_A = "jung_cut_d_a"
_INST_B = "jung_cut_d_b"
_CANARIES = (
    "SEGREDO_CONVERSA_LEGADA_A1",
    "SEGREDO_BOB_A2",
    "SEGREDO_ALICE_B1",
    "SEGREDO_REVOGADA",
    "SEGREDO_LEGADO_UNSCOPED",
)


def _new_db(tmp_path: Path, name: str = "cut_d.db") -> HybridDatabaseManager:
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / name), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.RLock()
    db.agent_instance = _INST_A
    db.mem0 = None
    db._init_sqlite_schema()
    return db


def _seed_relation(
    db: HybridDatabaseManager,
    user_id: str,
    instance: str,
    *,
    status: str = "active",
    consent: str = "granted",
) -> str:
    db.conn.execute(
        "INSERT OR IGNORE INTO users (user_id, user_name, platform) VALUES (?, ?, 'telegram')",
        (user_id, user_id),
    )
    db.conn.commit()
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=user_id,
        status=status,
        consent_status=consent,
    )


def _insert_conv(
    db: HybridDatabaseManager,
    *,
    user_id: str,
    user_input: str,
    ai_response: str,
    relation_id: str | None,
    agent_instance: str | None,
) -> int:
    cur = db.conn.cursor()
    cur.execute(
        "INSERT INTO conversations (user_id, user_name, user_input, ai_response, relation_id, agent_instance, platform) "
        "VALUES (?, ?, ?, ?, ?, ?, 'telegram')",
        (user_id, user_id, user_input, ai_response, relation_id, agent_instance),
    )
    db.conn.commit()
    return int(cur.lastrowid)


def _adapter(db: HybridDatabaseManager, instance: str, secret: str) -> InteriorityMCPAdapter:
    return InteriorityMCPAdapter(db, InteriorityCircuit(db, agent_instance=instance), secret)


def _intake(adapter: InteriorityMCPAdapter, content: str, ref: str, key: str) -> dict:
    return adapter.call(
        "experience.intake",
        {"content": content, "source_refs": [ref], "idempotency_key": key},
    )


def _propose(
    adapter: InteriorityMCPAdapter,
    *,
    topic: str,
    the_gap: str,
    kind: str,
    justification: str,
    ref: str,
) -> dict:
    return adapter.call(
        "question.propose",
        {
            "topic": topic,
            "the_gap": the_gap,
            "question_kind": kind,
            "source_kind": "conversation",
            "relevance_justification": justification,
            "source_refs": [ref],
        },
    )


def _assert_no_canary(payload: dict) -> None:
    dumped = json.dumps(payload, ensure_ascii=False)
    for canary in _CANARIES:
        assert canary not in dumped


def test_same_link_legacy_conversation_missing_derivation_and_question_requires_kind(tmp_path: Path):
    db = _new_db(tmp_path)
    rel_a1 = _seed_relation(db, "alice", _INST_A)
    cred = issue_transport_credential(
        db, agent_instance=_INST_A, participant_user_id="alice", relation_id=rel_a1
    )
    conv_id = _insert_conv(
        db,
        user_id="alice",
        user_input="SEGREDO_CONVERSA_LEGADA_A1 sobre viagem antiga",
        ai_response="Entendido",
        relation_id=rel_a1,
        agent_instance=_INST_A,
    )
    # Legacy knowledge_gap without question_kind must NOT satisfy question.query or context.retrieve.
    db.add_knowledge_gap(
        "alice",
        "viagem",
        "Lacuna legada sem question_kind",
        relation_id=rel_a1,
        agent_instance=_INST_A,
        source_kind="conversation",
        source_refs=[f"conversation#{conv_id}"],
    )

    assert len(db.get_user_conversations("alice", relation_id=rel_a1)) == 1
    assert db.count_conversations("alice", relation_id=rel_a1, agent_instance=_INST_A) == 1

    adapter = _adapter(db, _INST_A, cred["secret"])
    ctx = adapter.call("context.retrieve", {"focus": "viagem", "limit": 10})
    qry = adapter.call("question.query", {"query": "viagem", "limit": 10})
    exp = adapter.call("export.export", {})

    for resp in (ctx, qry, exp):
        _assert_no_canary(resp)
        assert resp["items"] == []
    assert ctx["out_of_personal_scope"] == {
        "interiority_experiences": 0,
        "interiority_elaborations": 0,
        "knowledge_gaps": 0,
    }
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_experiences").fetchone()[0] == 0
    assert db.conn.execute("SELECT COUNT(*) FROM interiority_elaborations").fetchone()[0] == 0
    assert db.conn.execute(
        "SELECT COUNT(*) FROM knowledge_gaps WHERE question_kind IS NOT NULL"
    ).fetchone()[0] == 0


def test_focus_short_window_invalid_distractor_and_distinct_question_state(tmp_path: Path):
    db = _new_db(tmp_path)
    rel_a1 = _seed_relation(db, "alice", _INST_A)
    cred = issue_transport_credential(
        db, agent_instance=_INST_A, participant_user_id="alice", relation_id=rel_a1
    )
    adapter = _adapter(db, _INST_A, cred["secret"])

    conv_target = _insert_conv(
        db, user_id="alice", user_input="piano classico", ai_response="Vamos explorar",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_target_1 = _intake(adapter, "estudo inicial de piano classico", f"conversation#{conv_target}", "exp-target-1")
    exp_target_2 = _intake(adapter, "repertorio de piano classico", f"conversation#{conv_target}", "exp-target-2")
    q_target = _propose(
        adapter,
        topic="piano",
        the_gap="como equilibrar piano e rotina?",
        kind="sense_question",
        justification="tema recorrente da participante",
        ref=f"experience#{exp_target_1['experience_id']}",
    )
    assert q_target["accepted"] is True

    # Distractor experience with matching focus and newer id whose source is later deleted.
    conv_bad = _insert_conv(
        db, user_id="alice", user_input="piano avancado distrator", ai_response="Certo",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_bad = _intake(adapter, "distrator sobre piano com fonte removida", f"conversation#{conv_bad}", "exp-bad")
    db.conn.execute("DELETE FROM conversations WHERE id = ?", (conv_bad,))
    db.conn.commit()

    # Focus-indexed search ranks valid experiences ahead of recency backfill, and question.query matches focus.
    ctx_piano = adapter.call("context.retrieve", {"focus": "piano", "limit": 3})
    assert [(i["item_kind"], i["item_id"], i["anchor_valid"]) for i in ctx_piano["items"]] == [
        ("question", q_target["gap_id"], True),
        ("experience", exp_target_2["experience_id"], True),
        ("experience", exp_target_1["experience_id"], True),
    ]
    assert all(i["content"] is not None for i in ctx_piano["items"])
    assert adapter.call("question.query", {"query": "piano", "limit": 5})["items"][0]["id"] == q_target["gap_id"]
    assert adapter.call("question.query", {"query": "botanica", "limit": 5})["items"] == []

    # Empty focus falls back to recency without focus_validator: invalid distractor surfaces first with content=None.
    ctx_recency = adapter.call("context.retrieve", {"focus": "", "limit": 5})
    recency_exps = [i for i in ctx_recency["items"] if i["item_kind"] == "experience"]
    assert recency_exps[0]["item_id"] == exp_bad["experience_id"]
    assert recency_exps[0]["anchor_valid"] is False
    assert recency_exps[0]["content"] is None

    # Higher-importance open question truncates target under limit=1.
    conv_astro = _insert_conv(
        db, user_id="alice", user_input="astronomia observacional", ai_response="Certo",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_astro = _intake(adapter, "relato sobre astronomia", f"conversation#{conv_astro}", "exp-astro")
    q_astro = _propose(
        adapter,
        topic="astronomia",
        the_gap="qual telescopio usar em astronomia?",
        kind="factual_absence",
        justification="duvida recente",
        ref=f"experience#{exp_astro['experience_id']}",
    )
    db.conn.execute("UPDATE knowledge_gaps SET importance_score = 0.99 WHERE id = ?", (q_astro["gap_id"],))
    db.conn.commit()

    ctx_short = adapter.call("context.retrieve", {"focus": "", "limit": 1})
    assert ctx_short["truncated"] is True
    assert [(i["item_kind"], i["item_id"]) for i in ctx_short["items"]] == [("question", q_astro["gap_id"])]

    # Moving q_target to 'answered' removes it from question.query & context.retrieve, while export keeps it.
    # With limit=1 and focus="piano", focus_validator fills max_items+1 from valid piano experiences without exp_bad.
    adapter.call("question.revise", {"gap_id": q_target["gap_id"], "new_state": "answered"})
    assert adapter.call("question.query", {"query": "piano", "limit": 5})["items"] == []
    ctx_after_answer = adapter.call("context.retrieve", {"focus": "piano", "limit": 1})
    assert ctx_after_answer["truncated"] is True
    assert [(i["item_kind"], i["item_id"], i["anchor_valid"]) for i in ctx_after_answer["items"]] == [
        ("experience", exp_target_2["experience_id"], True)
    ]
    exported_q = {
        i["item_id"]: i for i in adapter.call("export.export", {})["items"] if i["item_kind"] == "question"
    }
    assert exported_q[q_target["gap_id"]]["question_state"] == "answered"
    assert exported_q[q_target["gap_id"]]["withheld"] is False


def test_authenticated_adapter_scope_refusals_without_existence_oracle(tmp_path: Path):
    db = _new_db(tmp_path)
    rel_a1 = _seed_relation(db, "alice", _INST_A)
    rel_a2 = _seed_relation(db, "bob", _INST_A)
    rel_b1 = _seed_relation(db, "alice", _INST_B)
    rel_rev = _seed_relation(db, "carol", _INST_A, status="revoked", consent="revoked")

    _insert_conv(db, user_id="bob", user_input="SEGREDO_BOB_A2", ai_response="ok", relation_id=rel_a2, agent_instance=_INST_A)
    conv_b1 = _insert_conv(
        db, user_id="alice", user_input="SEGREDO_ALICE_B1", ai_response="ok", relation_id=rel_b1, agent_instance=_INST_B
    )
    _insert_conv(db, user_id="carol", user_input="SEGREDO_REVOGADA", ai_response="ok", relation_id=rel_rev, agent_instance=_INST_A)

    # Seed derived experience in instance B (isolated from A) and one historical relation row for alice in instance A.
    cred_b1 = issue_transport_credential(db, agent_instance=_INST_B, participant_user_id="alice", relation_id=rel_b1)
    _intake(_adapter(db, _INST_B, cred_b1["secret"]), "SEGREDO_ALICE_B1 derivado", f"conversation#{conv_b1}", "exp-b1")
    db.conn.execute(
        "INSERT INTO knowledge_gaps (user_id, topic, the_gap, agent_instance, origin_relation_id, origin_class, question_kind) "
        "VALUES ('alice', 'historico', 'lacuna historica', ?, 'rel-hist-a', 'relation_private', 'sense_question')",
        (_INST_A,),
    )
    db.conn.commit()

    cred_a1 = issue_transport_credential(db, agent_instance=_INST_A, participant_user_id="alice", relation_id=rel_a1)
    cred_revoked_secret = issue_transport_credential(
        db, agent_instance=_INST_A, participant_user_id="alice", relation_id=rel_a1
    )
    revoke_transport_credential(db, cred_revoked_secret["credential_id"])

    # Missing/unknown/revoked credentials fail uniformly without an existence oracle.
    with pytest.raises(ValueError, match="^transport_identity_required$"):
        _adapter(db, _INST_A, "").call("context.retrieve", {})
    with pytest.raises(ValueError, match="^transport_identity_unproven$"):
        _adapter(db, _INST_A, "unknown-secret-value-0000").call("context.retrieve", {})
    with pytest.raises(ValueError, match="^transport_identity_unproven$"):
        _adapter(db, _INST_A, cred_revoked_secret["secret"]).call("context.retrieve", {})

    adapter_a1 = _adapter(db, _INST_A, cred_a1["secret"])
    # Claiming another Relation, another instance's Relation, or a nonexistent Relation yields the exact same error.
    for op in ("context.retrieve", "question.query", "export.export"):
        errors = []
        for claimed_rel in (rel_a2, rel_b1, "rel-inexistente-999"):
            with pytest.raises(ValueError) as exc_info:
                adapter_a1.call(op, {"relation_id": claimed_rel})
            errors.append(str(exc_info.value))
        assert errors == ["relation_scope_required_for_production"] * 3

        with pytest.raises(ValueError, match="^relation_scope_required_for_production$"):
            adapter_a1.call(op, {"participant_user_id": "bob"})
        with pytest.raises(ValueError, match="^relation_scope_required_for_production$"):
            adapter_a1.call(op, {"participant_user_id": "usuario-inexistente"})
        with pytest.raises(ValueError, match="^agent_instance_authentication_mismatch$"):
            adapter_a1.call(op, {"agent_instance": _INST_B})

    # Authorized read under rel_a1 leaks no cross-scope text and isolates cross-instance counts.
    ctx_a1 = adapter_a1.call("context.retrieve", {"focus": "", "limit": 10})
    _assert_no_canary(ctx_a1)
    assert ctx_a1["items"] == []
    assert ctx_a1["out_of_personal_scope"] == {
        "interiority_experiences": 0,
        "interiority_elaborations": 0,
        "knowledge_gaps": 1,
    }

    # Revoked Relation fails closed in legacy reader and returns closed envelope across all MCP readers.
    with pytest.raises(ValueError, match="relation_not_eligible"):
        db.get_user_conversations("carol", relation_id=rel_rev)
    cred_rev = issue_transport_credential(db, agent_instance=_INST_A, participant_user_id="carol", relation_id=rel_rev)
    rev_adapter = _adapter(db, _INST_A, cred_rev["secret"])
    for op in ("context.retrieve", "question.query", "export.export"):
        closed = rev_adapter.call(op, {})
        _assert_no_canary(closed)
        assert closed["scope"] is None
        assert closed["items"] == []
        assert closed["reason"] == "relation_scope_required_for_production"
        assert closed["out_of_personal_scope"] == {}


def test_source_missing_contradicted_correction_and_unverifiable_ownership_readers(tmp_path: Path):
    db = _new_db(tmp_path)
    rel_a1 = _seed_relation(db, "alice", _INST_A)
    cred = issue_transport_credential(
        db, agent_instance=_INST_A, participant_user_id="alice", relation_id=rel_a1
    )
    adapter = _adapter(db, _INST_A, cred["secret"])

    # 1) Missing source affecting both an experience and a question.
    conv_missing = _insert_conv(
        db, user_id="alice", user_input="fonte desaparecida", ai_response="ok",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_miss = _intake(adapter, "relato com fonte desaparecida", f"conversation#{conv_missing}", "exp-miss")
    q_miss = _propose(
        adapter,
        topic="desaparecida",
        the_gap="por que a fonte desaparecida sumiu?",
        kind="factual_absence",
        justification="lacuna sobre fonte removida",
        ref=f"conversation#{conv_missing}",
    )
    db.conn.execute("DELETE FROM conversations WHERE id = ?", (conv_missing,))
    db.conn.commit()

    # 2) Valid experience vs newer contradicted source (polarity reversal).
    conv_ok = _insert_conv(
        db, user_id="alice", user_input="Aluguel da garagem quitado", ai_response="ok",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_aluguel_ok = _intake(adapter, "Aluguel da garagem quitado", f"conversation#{conv_ok}", "exp-ok")
    conv_contra = _insert_conv(
        db, user_id="alice", user_input="Aluguel do estudio ja quitado", ai_response="ok",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_contra = _intake(adapter, "Aluguel do estudio ja quitado", f"conversation#{conv_contra}", "exp-contra")
    db.conn.execute("UPDATE conversations SET user_input = 'Aluguel do estudio em aberto' WHERE id = ?", (conv_contra,))
    db.conn.commit()

    # 3) Correction withheld (pending) on one experience and one question.
    conv_corr = _insert_conv(
        db, user_id="alice", user_input="tema em correcao", ai_response="ok",
        relation_id=rel_a1, agent_instance=_INST_A,
    )
    exp_corr = _intake(adapter, "relato que entra em correcao", f"conversation#{conv_corr}", "exp-corr")
    q_corr = _propose(
        adapter,
        topic="correcao",
        the_gap="questao sobre tema em correcao",
        kind="sense_question",
        justification="em revisao",
        ref=f"conversation#{conv_corr}",
    )
    for key, kind, target_id in (
        ("corr-exp-1", "experience", exp_corr["experience_id"]),
        ("corr-q-1", "question", q_corr["gap_id"]),
    ):
        adapter.call(
            "correction.apply",
            {
                "idempotency_key": key,
                "action": "correction",
                "target_kind": kind,
                "target_id": target_id,
                "reason": "em revisao",
                "source_refs": [f"conversation#{conv_corr}"],
            },
        )

    # 4) Legacy unscoped conversation (NULL agent_instance and NULL relation_id).
    conv_legacy = _insert_conv(
        db, user_id="alice", user_input="SEGREDO_LEGADO_UNSCOPED", ai_response="ok",
        relation_id=None, agent_instance=None,
    )
    exp_legacy = _intake(adapter, "referencia a conversa sem escopo", f"conversation#{conv_legacy}", "exp-leg")
    q_legacy = _propose(
        adapter,
        topic="legado",
        the_gap="como tratar registro legado sem posse?",
        kind="interpretation_limit",
        justification="ancora sem escopo",
        ref=f"conversation#{conv_legacy}",
    )
    assert exp_legacy["pending_review"] is True
    assert exp_legacy["anchor_support"]["refs"][f"conversation#{conv_legacy}"] == "unverifiable"

    # Legacy reader does NOT include legacy_unscoped under rel_a1.
    legacy_rows = db.get_user_conversations("alice", relation_id=rel_a1, limit=20)
    assert all(row["id"] != conv_legacy for row in legacy_rows)
    assert db.count_conversations("alice", relation_id=rel_a1, agent_instance=_INST_A) == 3

    # context.retrieve: keeps missing/contradicted/unverifiable items with content=None, hides pending corrections.
    ctx = adapter.call("context.retrieve", {"focus": "", "limit": 20})
    assert ctx["correction_withheld"] == {"pending": 2, "retracted": 0}
    ctx_items = {(i["item_kind"], i["item_id"]): i for i in ctx["items"]}
    assert ("experience", exp_corr["experience_id"]) not in ctx_items
    assert ("question", q_corr["gap_id"]) not in ctx_items
    assert ctx_items[("experience", exp_aluguel_ok["experience_id"])]["anchor_valid"] is True
    assert ctx_items[("experience", exp_aluguel_ok["experience_id"])]["content"] == "Aluguel da garagem quitado"
    for key, expected_verdict in (
        (("experience", exp_miss["experience_id"]), "missing"),
        (("question", q_miss["gap_id"]), "missing"),
        (("experience", exp_contra["experience_id"]), "contradicted"),
        (("experience", exp_legacy["experience_id"]), "unverifiable"),
        (("question", q_legacy["gap_id"]), "unverifiable"),
    ):
        item = ctx_items[key]
        assert item["anchor_valid"] is False
        assert item["content"] is None
        assert list(item["anchor_support"]["refs"].values()) == [expected_verdict]
    assert ctx_items[("question", q_legacy["gap_id"])]["anchor_support"]["pending_review"] is True

    # Under focus="Aluguel" and short limit=1, focus_validator prefers valid exp_aluguel_ok over newer contradicted exp_contra.
    ctx_aluguel = adapter.call("context.retrieve", {"focus": "Aluguel", "limit": 1})
    assert [(i["item_kind"], i["item_id"], i["anchor_valid"]) for i in ctx_aluguel["items"]] == [
        ("experience", exp_aluguel_ok["experience_id"], True)
    ]

    # question.query: excludes corrected question (counts only question in correction_withheld), keeps missing/unverifiable.
    qry_all = adapter.call("question.query", {"query": "", "limit": 10})
    assert qry_all["correction_withheld"] == {"pending": 1, "retracted": 0}
    qry_ids = {item["id"] for item in qry_all["items"]}
    assert q_corr["gap_id"] not in qry_ids
    assert q_miss["gap_id"] in qry_ids
    assert q_legacy["gap_id"] in qry_ids
    assert adapter.call("question.query", {"query": "desaparecida", "limit": 1})["items"][0]["id"] == q_miss["gap_id"]

    # export.export: exports all rows, withholding content only for corrected targets.
    exported = {(i["item_kind"], i["item_id"]): i for i in adapter.call("export.export", {})["items"]}
    assert exported[("experience", exp_corr["experience_id"])]["withheld"] is True
    assert exported[("experience", exp_corr["experience_id"])]["content"] is None
    assert exported[("question", q_corr["gap_id"])]["withheld"] is True
    assert exported[("question", q_corr["gap_id"])]["content"] is None
    assert exported[("question", q_miss["gap_id"])]["withheld"] is False
    assert exported[("experience", exp_legacy["experience_id"])]["pending_review"] == 1

    # Confirm legacy_unscoped row was never modified or assigned a Relation.
    leg_row = db.conn.execute(
        "SELECT agent_instance, relation_id FROM conversations WHERE id = ?", (conv_legacy,)
    ).fetchone()
    assert leg_row["agent_instance"] is None and leg_row["relation_id"] is None
