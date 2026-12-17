"""Regression tests for credential-authenticated MCP scope probe refusals."""
from __future__ import annotations

import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db.derived_corrections import ensure_schema as ensure_corrections_schema
from core.db.interiority_store import ensure_schema as ensure_interiority_schema
from core.db.mcp_scope_probe import probe_mcp_scope, probe_mcp_scope_authenticated
from core.db.relations import RelationsDatabaseMixin
from engines.transport_identity import issue_transport_credential, revoke_transport_credential
from scripts.remote_db_probe import connect_read_only


class _AuthTestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _seed_auth_probe_db(db_path: Path) -> None:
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
    db = _AuthTestDB(conn, "inst-a")
    ensure_interiority_schema(db)
    ensure_corrections_schema(db)

    conn.execute("INSERT INTO users (user_id, user_name) VALUES ('user-a', 'Alice')")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        ("rel-a1", "inst-a", "user-a", now, now, now),
    )
    conn.execute(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (1, 'user-a', 'Alice', 'Conversa valida.', 'Ok.', 'rel-a1', 'inst-a')"
    )
    conn.execute(
        "INSERT INTO agent_identity_core (agent_instance, attribute_type, content, certainty, "
        "supporting_conversation_ids, emerged_in_relation_to, is_current, origin_class, "
        "origin_relation_id, origin_participant_user_id, source_kind, source_refs_json) "
        "VALUES ('inst-a', 'trait', 'crenca valida', 0.9, '[1]', 'rel-a1', 1, "
        "'relation_private', 'rel-a1', 'user-a', 'conversation', '[\"conversation#1\"]')"
    )
    conn.execute(
        "INSERT INTO knowledge_gaps (user_id, agent_instance, ownership_class, origin_class, "
        "origin_relation_id, origin_participant_user_id, origin_quarantined, source_refs_json, "
        "topic, the_gap, public_question, source_kind, question_kind, question_state, "
        "relevance_justification) VALUES ('user-a', 'inst-a', 'relation_private', "
        "'relation_private', 'rel-a1', 'user-a', 0, '[\"conversation#1\"]', 't', 'g', 'p', "
        "'conversation', 'factual_absence', 'active', 'just')"
    )
    conn.commit()
    conn.close()


def test_authenticated_probe_refuses_before_corpus_on_missing_mismatched_revoked_or_expired_credential(tmp_path: Path):
    db_path = tmp_path / "auth_probe.db"
    _seed_auth_probe_db(db_path)

    rw = sqlite3.connect(str(db_path))
    rw.row_factory = sqlite3.Row
    db = _AuthTestDB(rw, "inst-a")
    valid_cred = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    revoked_cred = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    assert revoke_transport_credential(db, revoked_cred["credential_id"]) is True
    expired_cred = issue_transport_credential(
        db,
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
        ttl_seconds=60,
    )
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    rw.execute(
        "UPDATE transport_credentials SET expires_at = ? WHERE credential_id = ?",
        (past, expired_cred["credential_id"]),
    )
    rw.commit()
    rw.close()

    traced_sql: list[str] = []
    ro = connect_read_only(str(db_path))
    ro.set_trace_callback(traced_sql.append)
    try:
        missing = probe_mcp_scope(ro)
        unknown = probe_mcp_scope_authenticated(ro, credential="unknown-secret-value-1234567890")
        short = probe_mcp_scope_authenticated(ro, credential="short")
        revoked = probe_mcp_scope_authenticated(ro, credential=revoked_cred["secret"])
        expired = probe_mcp_scope_authenticated(ro, credential=expired_cred["secret"])
        wrong_inst = probe_mcp_scope_authenticated(
            ro, credential=valid_cred["secret"], agent_instance="inst-b"
        )
        wrong_rel = probe_mcp_scope_authenticated(
            ro, credential=valid_cred["secret"], relation_id="rel-a2"
        )
        wrong_part = probe_mcp_scope_authenticated(
            ro, credential=valid_cred["secret"], participant_user_id="user-b"
        )
    finally:
        ro.set_trace_callback(None)
        ro.close()

    corpus_queries = [
        sql for sql in traced_sql
        if any(
            tbl in sql
            for tbl in ("agent_relations", "agent_identity_core", "knowledge_gaps", "derived_correction_impacts")
        )
    ]
    assert corpus_queries == []

    expected_reasons = (
        (missing, "transport_identity_required"),
        (unknown, "transport_identity_unproven"),
        (short, "transport_identity_unproven"),
        (revoked, "transport_identity_unproven"),
        (expired, "transport_identity_unproven"),
        (wrong_inst, "agent_instance_authentication_mismatch"),
        (wrong_rel, "relation_scope_required_for_production"),
        (wrong_part, "relation_scope_required_for_production"),
    )
    for refused_report, expected_reason in expected_reasons:
        assert refused_report["refused"] is True
        assert refused_report["reason"] == expected_reason
        assert refused_report["scope"]["verification_mode"] == "transport_credential"
        assert refused_report["scope"]["credential_verified"] is False
        assert refused_report["beliefs"]["refused"] is True
        assert refused_report["questions"]["refused"] is True

    ro_ok = connect_read_only(str(db_path))
    try:
        ok_report = probe_mcp_scope(ro_ok, credential=valid_cred["secret"])
    finally:
        ro_ok.close()

    assert ok_report["refused"] is False
    assert ok_report["scope"]["verification_mode"] == "transport_credential"
    assert ok_report["scope"]["credential_verified"] is True
    assert ok_report["scope"]["credential_id"] == valid_cred["credential_id"]
    assert ok_report["scope"]["agent_instance"] == "inst-a"
    assert ok_report["scope"]["relation_id"] == "rel-a1"
    assert ok_report["beliefs"]["counts_by_scope"]["target_relation_current"] == 1
    assert ok_report["questions"]["counts_by_scope"]["target_relation"]["total"] == 1

    rw2 = sqlite3.connect(str(db_path))
    rw2.execute("UPDATE agent_relations SET status = 'revoked' WHERE relation_id = 'rel-a1'")
    rw2.commit()
    rw2.close()

    traced_revoked_rel: list[str] = []
    ro_rev_rel = connect_read_only(str(db_path))
    ro_rev_rel.set_trace_callback(traced_revoked_rel.append)
    try:
        rel_revoked_report = probe_mcp_scope_authenticated(ro_rev_rel, credential=valid_cred["secret"])
    finally:
        ro_rev_rel.set_trace_callback(None)
        ro_rev_rel.close()

    assert rel_revoked_report["refused"] is True
    assert rel_revoked_report["reason"] == "relation_not_eligible"
    assert [
        sql for sql in traced_revoked_rel
        if any(tbl in sql for tbl in ("agent_identity_core", "knowledge_gaps", "derived_correction_impacts"))
    ] == []
