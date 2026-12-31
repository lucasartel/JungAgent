"""Regression tests for read-only, text-free MCP scope counts and isolation."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db.derived_corrections import ensure_schema as ensure_corrections_schema
from core.db.interiority_store import ensure_schema as ensure_interiority_schema
from core.db.mcp_scope_probe import probe_mcp_scope_declared
from core.db.relations import RelationsDatabaseMixin
from scripts.remote_db_probe import connect_read_only

CANARY_TEXTS = (
    "SEGREDO_CRENCA_REL_A",
    "SEGREDO_CRENCA_REL_B",
    "SEGREDO_CRENCA_CONTRADITA",
    "SEGREDO_CRENCA_GLOBAL",
    "SEGREDO_CRENCA_LEGADA",
    "SEGREDO_QUESTAO_REL_A",
    "SEGREDO_QUESTAO_REL_B",
    "SEGREDO_QUESTAO_LEGADA_SEM_KIND",
    "SEGREDO_QUESTAO_QUARANTINED",
    "SEGREDO_CONVERSA_PRIVADA",
)


class _TestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_scope_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc).isoformat()
    conn.executescript(
        """
        CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT NOT NULL);
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY, agent_instance TEXT NOT NULL, org_id TEXT,
            participant_user_id TEXT NOT NULL, participant_kind TEXT NOT NULL DEFAULT 'human',
            relation_type TEXT NOT NULL DEFAULT 'participant', role TEXT,
            status TEXT NOT NULL DEFAULT 'active', consent_status TEXT NOT NULL DEFAULT 'pending',
            consented_at DATETIME, revoked_at DATETIME, scope_json TEXT NOT NULL DEFAULT '{}',
            cadence_baseline_hours REAL, last_interaction_at DATETIME,
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL, UNIQUE(agent_instance, participant_user_id)
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            user_name TEXT NOT NULL, user_input TEXT NOT NULL, ai_response TEXT NOT NULL,
            relation_id TEXT, agent_instance TEXT
        );
        CREATE TABLE agent_identity_core (
            id INTEGER PRIMARY KEY AUTOINCREMENT, agent_instance TEXT NOT NULL,
            attribute_type TEXT NOT NULL, content TEXT NOT NULL, certainty REAL NOT NULL,
            stability_score REAL, first_crystallized_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_reaffirmed_at TIMESTAMP, last_challenged_at TIMESTAMP,
            contradiction_count INTEGER DEFAULT 0, supporting_conversation_ids TEXT,
            emerged_in_relation_to TEXT, version INTEGER DEFAULT 1,
            is_current INTEGER DEFAULT 1, replaced_by INTEGER,
            origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped', origin_relation_id TEXT,
            origin_participant_user_id TEXT, origin_quarantined INTEGER NOT NULL DEFAULT 0,
            source_kind TEXT, source_refs_json TEXT NOT NULL DEFAULT '[]',
            provenance_json TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE knowledge_gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            agent_instance TEXT, ownership_class TEXT NOT NULL DEFAULT 'legacy_unscoped',
            origin_class TEXT NOT NULL DEFAULT 'legacy_unscoped', origin_relation_id TEXT,
            origin_participant_user_id TEXT, origin_quarantined INTEGER NOT NULL DEFAULT 0,
            source_refs_json TEXT NOT NULL DEFAULT '[]', provenance_json TEXT NOT NULL DEFAULT '{}',
            topic TEXT NOT NULL, the_gap TEXT NOT NULL, importance_score REAL DEFAULT 0.5,
            public_question TEXT, status TEXT DEFAULT 'open', source_kind TEXT,
            question_kind TEXT, question_state TEXT, question_state_reason TEXT,
            question_version INTEGER DEFAULT 1, relevance_justification TEXT,
            question_interpretation_json TEXT NOT NULL DEFAULT '{}',
            linked_unit_ids TEXT NOT NULL DEFAULT '[]', question_support_json TEXT NOT NULL DEFAULT '{}',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    db = _TestDB(conn, "inst-a")
    ensure_interiority_schema(db)
    ensure_corrections_schema(db)

    conn.executemany(
        "INSERT INTO users (user_id, user_name) VALUES (?, ?)",
        [("user-a", "Alice"), ("user-b", "Bob"), ("user-rev", "Carol")],
    )
    conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, status,
            consent_status, consented_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("rel-a1", "inst-a", "user-a", "active", "granted", now, now, now),
            ("rel-a2", "inst-a", "user-b", "active", "granted", now, now, now),
            ("rel-b1", "inst-b", "user-a", "active", "granted", now, now, now),
            ("rel-rev", "inst-a", "user-rev", "revoked", "revoked", None, now, now),
        ],
    )
    conn.executemany(
        """
        INSERT INTO conversations (
            id, user_id, user_name, user_input, ai_response, relation_id, agent_instance
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (1, "user-a", "Alice", f"{CANARY_TEXTS[9]} contrato ativo.", "Ok.", "rel-a1", "inst-a"),
            (2, "user-a", "Alice", "O contrato foi revogado hoje.", "Anotado.", "rel-a1", "inst-a"),
            (3, "user-b", "Bob", "Conversa da relacao B.", "Ok.", "rel-a2", "inst-a"),
            (4, "user-a", "Alice", "Conversa da instancia B.", "Ok.", "rel-b1", "inst-b"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO agent_identity_core (
            agent_instance, attribute_type, content, certainty,
            last_reaffirmed_at, supporting_conversation_ids, emerged_in_relation_to,
            is_current, origin_class, origin_relation_id, origin_participant_user_id,
            source_kind, source_refs_json, provenance_json
        ) VALUES (?, 'trait', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("inst-a", f"{CANARY_TEXTS[0]} 1", 0.99, "2026-10-05", "[1]", "rel-a1", 1, "relation_private", "rel-a1", "user-a", "conversation", '["conversation#1"]', "{}"),
            ("inst-a", f"contrato ativo. {CANARY_TEXTS[2]}", 0.95, "2026-10-04", "[2]", "rel-a1", 1, "relation_private", "rel-a1", "user-a", "conversation", '["conversation#2"]', "{}"),
            ("inst-a", f"{CANARY_TEXTS[0]} 3", 0.90, "2026-10-03", "[1]", "rel-a1", 1, "relation_private", "rel-a1", "user-a", "conversation", '["conversation#1"]', "{}"),
            ("inst-a", f"{CANARY_TEXTS[0]} 4", 0.85, "2026-10-02", "[1]", "rel-a1", 1, "relation_private", "rel-a1", "user-a", "conversation", '["conversation#1"]', "{}"),
            ("inst-a", f"{CANARY_TEXTS[0]} 5", 0.80, "2026-10-01", "[]", "rel-a1", 1, "relation_private", "rel-a1", "user-a", "conversation", "[]", "{}"),
            ("inst-a", f"{CANARY_TEXTS[0]} hist", 0.70, "2026-09-01", "[1]", "rel-a1", 0, "relation_private", "rel-a1", "user-a", "conversation", '["conversation#1"]', "{}"),
            ("inst-a", CANARY_TEXTS[3], 0.65, "2026-09-02", "[]", "global", 1, "instance_global", None, None, "world", '["dream#1"]', "{}"),
            ("inst-a", "SEGREDO_AGG_UNREADABLE", 0.60, "2026-09-03", "[]", "agg", 1, "authorized_aggregate", None, None, "conversation", "[]", '{"private_derived": true}'),
            ("inst-a", CANARY_TEXTS[4], 0.55, "2026-09-04", "[]", "legacy", 1, "legacy_unscoped", None, None, None, "[]", "{}"),
            ("inst-a", CANARY_TEXTS[1], 0.92, "2026-10-05", "[3]", "rel-a2", 1, "relation_private", "rel-a2", "user-b", "conversation", '["conversation#3"]', "{}"),
            ("inst-b", "SEGREDO_INST_B", 0.92, "2026-10-05", "[4]", "rel-b1", 1, "relation_private", "rel-b1", "user-a", "conversation", '["conversation#4"]', "{}"),
        ],
    )

    gap_rows = []
    for idx in range(1, 12):
        gap_rows.append(
            (
                "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
                '["conversation#1"]', f"{CANARY_TEXTS[5]} {idx}", f"{CANARY_TEXTS[5]} gap {idx}",
                f"{CANARY_TEXTS[5]} pub {idx}", "conversation", "factual_absence", "active",
                f"justificativa {idx}",
            )
        )
    gap_rows.extend(
        [
            ("user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0, '["conversation#999"]', f"{CANARY_TEXTS[5]} 12", f"{CANARY_TEXTS[5]} gap 12", f"{CANARY_TEXTS[5]} pub 12", "conversation", "factual_absence", "active", "justificativa 12"),
            ("user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0, '["conversation#1"]', "answered topic", "answered gap", "answered pub", "conversation", "factual_absence", "answered", "just"),
            ("user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 1, '["conversation#1"]', CANARY_TEXTS[8], CANARY_TEXTS[8], CANARY_TEXTS[8], "conversation", "factual_absence", "active", "just"),
            ("user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0, '["conversation#1"]', "blocked topic", "blocked gap", "blocked pub", "conversation", "factual_absence", "active", "just"),
            ("user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0, '["conversation#1"]', CANARY_TEXTS[7], CANARY_TEXTS[7], None, "conversation", None, None, None),
            ("user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0, '["conversation#1"]', CANARY_TEXTS[7], CANARY_TEXTS[7], None, "conversation", None, None, None),
            ("user-a", "inst-a", "instance_global", "instance_global", None, None, 0, '["conversation#1"]', "global topic", "global gap", "global pub", "world", "sense_question", "active", "just"),
            ("user-a", "inst-a", "legacy_unscoped", "legacy_unscoped", None, None, 0, "[]", "legacy topic", "legacy gap", None, None, None, None, None),
            ("user-b", "inst-a", "relation_private", "relation_private", "rel-a2", "user-b", 0, '["conversation#3"]', CANARY_TEXTS[6], CANARY_TEXTS[6], CANARY_TEXTS[6], "conversation", "factual_absence", "active", "just"),
            ("user-a", "inst-b", "relation_private", "relation_private", "rel-b1", "user-a", 0, '["conversation#4"]', "inst b topic", "inst b gap", "inst b pub", "conversation", "factual_absence", "active", "just"),
        ]
    )
    conn.executemany(
        """
        INSERT INTO knowledge_gaps (
            user_id, agent_instance, ownership_class, origin_class, origin_relation_id,
            origin_participant_user_id, origin_quarantined, source_refs_json,
            topic, the_gap, public_question, source_kind, question_kind,
            question_state, relevance_justification
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        gap_rows,
    )
    blocked_q_id = conn.execute(
        "SELECT id FROM knowledge_gaps WHERE topic = 'blocked topic'"
    ).fetchone()[0]
    conn.execute(
        """
        INSERT INTO derived_corrections (
            id, agent_instance, origin_relation_id, user_id, idempotency_key,
            action, target_kind, target_id, reason, status, created_at, updated_at
        ) VALUES (1, 'inst-a', 'rel-a1', 'user-a', 'corr-1', 'correction', 'question', ?, 'revisar', 'pending_reconciliation', ?, ?)
        """,
        (blocked_q_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO derived_correction_impacts (
            correction_id, agent_instance, origin_relation_id, record_kind, record_id,
            role, state, created_at, updated_at
        ) VALUES (1, 'inst-a', 'rel-a1', 'question', ?, 'source', 'pending', ?, ?)
        """,
        (blocked_q_id, now, now),
    )
    conn.commit()
    conn.close()


def test_probe_counts_isolation_window_limits_and_zero_private_text(tmp_path: Path):
    db_path = tmp_path / "probe.db"
    _seed_scope_db(db_path)
    Path(f"{db_path}.guard").unlink(missing_ok=True)
    before_hash = _sha256(db_path)

    conn = connect_read_only(str(db_path))
    conn.execute("PRAGMA query_only = ON")
    conn.execute("BEGIN")
    try:
        report = probe_mcp_scope_declared(
            conn,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            context_limit=5,
            question_query_limit=10,
        )
    finally:
        conn.rollback()
        conn.close()

    assert _sha256(db_path) == before_hash
    assert not Path(f"{db_path}.guard").exists()
    assert report["probe"] == "mcp_scope"
    assert report["mode"] == "read_only"
    assert report["text_free"] is True
    assert report["refused"] is False
    assert report["reason"] is None
    serialized = json.dumps(report, ensure_ascii=False)
    for canary in CANARY_TEXTS:
        assert canary not in serialized

    assert report["scope"]["relation_registered"] is True
    assert report["scope"]["relation_eligible"] is True
    assert report["scope"]["verification_mode"] == "declared_identifiers"
    assert report["scope"]["credential_verified"] is False
    assert report["scope"]["credential_id"] is None

    b_counts = report["beliefs"]["counts_by_scope"]
    for forbidden in (
        "total_rows",
        "other_relations_same_instance",
        "other_or_missing_instance",
        "historical_non_current_instance",
    ):
        assert forbidden not in b_counts
    assert b_counts["target_relation_current"] == 5
    assert b_counts["target_relation_historical"] == 1
    assert b_counts["instance_global_current"] == 1
    assert b_counts["instance_global_globally_readable"] == 1
    assert b_counts["instance_authorized_aggregate_current"] == 1
    assert b_counts["instance_authorized_aggregate_globally_readable"] == 0
    assert b_counts["instance_legacy_unscoped_current"] == 1

    b_win = report["beliefs"]["mcp_window"]
    assert b_win["window_available"] is True
    assert b_win["visible_candidates"] == 6
    assert b_win["eligible"] == 3
    assert b_win["ineligible_by_evidence"] == 3
    assert b_win["in_mcp_window"] == 2
    assert b_win["truncated_by_window"] == 1
    assert b_win["window_truncated"] is True

    q_counts = report["questions"]["counts_by_scope"]
    assert "total_rows" not in q_counts
    assert "other_relations_same_instance" not in q_counts
    assert "other_or_missing_instance" not in q_counts
    assert q_counts["target_relation"]["total"] == 17
    assert q_counts["target_relation"]["question_registered"] == 15
    assert q_counts["target_relation"]["legacy_without_question_kind"] == 2
    assert q_counts["target_relation"]["active_retrieval_states"] == 14
    assert q_counts["target_relation"]["closed_or_blocked_states"] == 1
    assert q_counts["target_relation"]["quarantined"] == 1
    assert q_counts["target_relation"]["correction_blocked"] == 1
    assert q_counts["instance_global"]["question_registered"] == 1
    assert q_counts["instance_legacy_unscoped"]["legacy_without_question_kind"] == 1

    q_win = report["questions"]["mcp_window"]
    assert q_win["window_available"] is True
    assert q_win["focus_mode"] == "empty_focus"
    assert q_win["empty_focus"] is True
    assert q_win["eligible"] == 13
    assert q_win["eligible_valid_anchors"] == 12
    assert q_win["eligible_invalid_anchors"] == 1
    assert q_win["excluded_by_focus"] == 0
    assert q_win["withheld_by_correction"] == 1
    # I1 reserves 2 of 5 slots in context.retrieve for the 2 verified identity signals seeded above.
    assert q_win["in_mcp_context_window"] == 3
    assert q_win["in_mcp_context_window_with_text"] == 3
    assert q_win["in_mcp_context_window_without_text"] == 0
    assert q_win["truncated_in_context_window"] == 10
    assert q_win["context_window_truncated"] is True
    assert q_win["in_mcp_question_query_window"] == 10
    assert q_win["truncated_in_question_query_window"] == 3
    assert q_win["question_query_window_truncated"] is True


def test_revoked_relation_and_mismatched_scope_refuse_before_querying_corpus(tmp_path: Path):
    db_path = tmp_path / "probe.db"
    _seed_scope_db(db_path)

    traced_sql: list[str] = []
    conn = connect_read_only(str(db_path))
    conn.set_trace_callback(traced_sql.append)
    try:
        revoked = probe_mcp_scope_declared(
            conn,
            agent_instance="inst-a",
            relation_id="rel-rev",
            participant_user_id="user-rev",
        )
        mismatched = probe_mcp_scope_declared(
            conn,
            agent_instance="inst-a",
            relation_id="rel-b1",
            participant_user_id="user-a",
        )
        wrong_participant = probe_mcp_scope_declared(
            conn,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-b",
        )
    finally:
        conn.set_trace_callback(None)
        conn.close()

    corpus_queries = [
        sql for sql in traced_sql
        if any(tbl in sql for tbl in ("agent_identity_core", "knowledge_gaps", "derived_correction_impacts"))
    ]
    assert corpus_queries == []

    for refused_report in (revoked, mismatched, wrong_participant):
        assert refused_report["refused"] is True
        assert refused_report["beliefs"]["refused"] is True
        assert refused_report["beliefs"]["counts_by_scope"] == {}
        assert refused_report["beliefs"]["mcp_window"]["eligible"] == 0
        assert refused_report["beliefs"]["mcp_window"]["in_mcp_window"] == 0
        assert refused_report["questions"]["refused"] is True
        assert refused_report["questions"]["counts_by_scope"] == {}
        assert refused_report["questions"]["mcp_window"]["eligible"] == 0
        assert refused_report["questions"]["mcp_window"]["in_mcp_context_window"] == 0

    assert revoked["scope"]["relation_registered"] is True
    assert revoked["scope"]["relation_eligible"] is False
    assert mismatched["scope"]["relation_registered"] is False
    assert mismatched["scope"]["relation_status"] is None
    assert wrong_participant["scope"]["relation_registered"] is False
    assert wrong_participant["scope"]["relation_eligible"] is False


def test_correction_counts_exceeding_sqlite_999_variable_limit(tmp_path: Path):
    db_path = tmp_path / "many_corrections.db"
    _seed_scope_db(db_path)

    conn = sqlite3.connect(str(db_path))
    now = datetime.now(timezone.utc).isoformat()
    extra_gaps = [
        (
            "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
            '["conversation#1"]', f"bulk topic {i}", f"bulk gap {i}", f"bulk pub {i}",
            "conversation", "factual_absence", "active", "just",
        )
        for i in range(1050)
    ]
    conn.executemany(
        """
        INSERT INTO knowledge_gaps (
            user_id, agent_instance, ownership_class, origin_class, origin_relation_id,
            origin_participant_user_id, origin_quarantined, source_refs_json,
            topic, the_gap, public_question, source_kind, question_kind,
            question_state, relevance_justification
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        extra_gaps,
    )
    bulk_ids = [
        row[0]
        for row in conn.execute(
            "SELECT id FROM knowledge_gaps WHERE topic LIKE 'bulk topic %'"
        ).fetchall()
    ]
    assert len(bulk_ids) == 1050
    conn.executemany(
        """
        INSERT INTO derived_correction_impacts (
            correction_id, agent_instance, origin_relation_id, record_kind, record_id,
            role, state, created_at, updated_at
        ) VALUES (1, 'inst-a', 'rel-a1', 'question', ?, 'source', 'pending', ?, ?)
        """,
        [(qid, now, now) for qid in bulk_ids],
    )
    conn.commit()
    conn.close()

    ro = connect_read_only(str(db_path))
    try:
        report = probe_mcp_scope_declared(
            ro,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
        )
    finally:
        ro.close()

    assert report["questions"]["counts_by_scope"]["target_relation"]["correction_blocked"] == 1051
    assert report["questions"]["mcp_window"]["withheld_by_correction"] == 1051
