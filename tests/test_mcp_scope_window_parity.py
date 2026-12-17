"""Parity tests between MCP scope probe and real InteriorityCircuit/MCPAdapter windows."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name, _attr in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
    _mod = sys.modules.get(_name) or types.ModuleType(_name)
    if not hasattr(_mod, _attr):
        setattr(_mod, _attr, object)
        sys.modules.setdefault(_name, _mod)

from core.db.derived_corrections import ensure_schema as ensure_corrections_schema
from core.db.interiority_store import ensure_schema as ensure_interiority_schema
from core.db.mcp_scope_probe import probe_mcp_scope_declared
from core.db.relations import RelationsDatabaseMixin
from engines.interiority_circuit import InteriorityCircuit
from engines.interiority_mcp_adapter import InteriorityMCPAdapter
from scripts.remote_db_probe import connect_read_only


class _TestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _seed_parity_db(db_path: Path) -> None:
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

    conn.execute("INSERT INTO users (user_id, user_name) VALUES ('user-a', 'Alice')")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        ("rel-a1", "inst-a", "user-a", now, now, now),
    )
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "user-a", "Alice", "SEGREDO_CONVERSA_PRIVADA contrato ativo.", "Ok.", "rel-a1", "inst-a"),
            (2, "user-a", "Alice", "O contrato foi revogado hoje.", "Anotado.", "rel-a1", "inst-a"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO agent_identity_core (
            agent_instance, attribute_type, content, certainty,
            last_reaffirmed_at, supporting_conversation_ids, emerged_in_relation_to,
            is_current, origin_class, origin_relation_id, origin_participant_user_id,
            source_kind, source_refs_json, provenance_json
        ) VALUES ('inst-a', 'trait', ?, ?, ?, ?, 'rel-a1', 1, 'relation_private', 'rel-a1', 'user-a', 'conversation', ?, '{}')
        """,
        [
            ("crenca 1", 0.99, "2026-10-05", "[1]", '["conversation#1"]'),
            ("contrato ativo. contradita", 0.95, "2026-10-04", "[2]", '["conversation#2"]'),
            ("crenca 3", 0.90, "2026-10-03", "[1]", '["conversation#1"]'),
            ("crenca 4", 0.85, "2026-10-02", "[1]", '["conversation#1"]'),
        ],
    )
    gap_rows = [
        (
            "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
            '["conversation#1"]', f"SEGREDO_QUESTAO_REL_A {idx}", f"gap {idx}",
            f"pub {idx}", "conversation", "factual_absence", "active", f"justificativa {idx}",
        )
        for idx in range(1, 13)
    ]
    gap_rows.append(
        (
            "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
            '["conversation#999"]', "SEGREDO_QUESTAO_REL_A 13", "gap 13",
            "pub 13", "conversation", "factual_absence", "active", "justificativa 13",
        )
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
    conn.commit()
    conn.close()


def test_probe_matches_real_mcp_adapter_and_circuit_windows(tmp_path: Path):
    db_path = tmp_path / "parity.db"
    _seed_parity_db(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    db = _TestDB(conn, "inst-a")
    circuit = InteriorityCircuit(db, agent_instance="inst-a")
    adapter = InteriorityMCPAdapter(db, circuit, credential="secret")

    reflected = adapter._current_identity_reflection(
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    ctx_5 = circuit.retrieve_context(
        participant_user_id="user-a",
        relation_id="rel-a1",
        agent_instance="inst-a",
        limit=5,
    )
    ctx_20 = circuit.retrieve_context(
        participant_user_id="user-a",
        relation_id="rel-a1",
        agent_instance="inst-a",
        limit=20,
    )
    q_10 = circuit.query_questions(
        participant_user_id="user-a",
        relation_id="rel-a1",
        agent_instance="inst-a",
        limit=10,
    )
    q_50 = circuit.query_questions(
        participant_user_id="user-a",
        relation_id="rel-a1",
        agent_instance="inst-a",
        limit=50,
    )
    conn.close()

    ro_conn = connect_read_only(str(db_path))
    try:
        report_default = probe_mcp_scope_declared(
            ro_conn,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            context_limit=5,
            question_query_limit=10,
        )
        report_max = probe_mcp_scope_declared(
            ro_conn,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            context_limit=20,
            question_query_limit=50,
        )
    finally:
        ro_conn.close()

    assert report_default["beliefs"]["mcp_window"]["in_mcp_window"] == len(reflected)
    assert report_default["questions"]["mcp_window"]["in_mcp_context_window"] == sum(
        1 for item in ctx_5["items"] if item["item_kind"] == "question"
    )
    assert report_default["questions"]["mcp_window"]["in_mcp_question_query_window"] == len(q_10["items"])

    assert report_max["questions"]["mcp_window"]["in_mcp_context_window"] == sum(
        1 for item in ctx_20["items"] if item["item_kind"] == "question"
    ) == 13
    assert report_max["questions"]["mcp_window"]["truncated_in_context_window"] == 0
    assert report_max["questions"]["mcp_window"]["in_mcp_question_query_window"] == len(q_50["items"]) == 13
    assert report_max["questions"]["mcp_window"]["truncated_in_question_query_window"] == 0


def test_parity_invalid_anchor_in_window_outside_focus_and_malformed_metadata(tmp_path: Path):
    db_path = tmp_path / "questions_parity.db"
    _seed_parity_db(db_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executemany(
        """
        INSERT INTO knowledge_gaps (
            user_id, agent_instance, ownership_class, origin_class, origin_relation_id,
            origin_participant_user_id, origin_quarantined, source_refs_json,
            topic, the_gap, public_question, source_kind, question_kind,
            question_state, importance_score, relevance_justification
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
                '["conversation#999"]', "contrato invalido", "contrato sem ancora",
                "Qual contrato sem ancora?", "conversation", "factual_absence",
                "active", 0.95, "justificativa contrato",
            ),
            (
                "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
                '["conversation#1"]', "astronomia foguete", "foguete fora do foco",
                "Qual a cor do foguete?", "conversation", "factual_absence",
                "active", 0.99, "justificativa astronomia",
            ),
            (
                "user-a", "inst-a", "relation_private", "relation_private", "rel-a1", "user-a", 0,
                '["conversation#1"]', "contrato valido", "detalhe do contrato",
                "Qual detalhe do contrato?", "conversation", "factual_absence",
                "active", 0.80, "justificativa contrato",
            ),
        ],
    )
    conn.commit()

    db = _TestDB(conn, "inst-a")
    circuit = InteriorityCircuit(db, agent_instance="inst-a")
    ctx_focus = circuit.retrieve_context(
        participant_user_id="user-a",
        relation_id="rel-a1",
        agent_instance="inst-a",
        focus="contrato",
        limit=2,
    )
    qry_focus = circuit.query_questions(
        participant_user_id="user-a",
        relation_id="rel-a1",
        agent_instance="inst-a",
        query="contrato",
        limit=10,
    )
    conn.close()

    ro = connect_read_only(str(db_path))
    try:
        focus_report = probe_mcp_scope_declared(
            ro,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            context_limit=2,
            question_query_limit=10,
            focus="contrato",
        )
    finally:
        ro.close()

    q_win = focus_report["questions"]["mcp_window"]
    assert q_win["window_available"] is True
    assert q_win["focus_mode"] == "lexical_focus"
    assert q_win["empty_focus"] is False
    assert q_win["excluded_by_focus"] >= 1
    ctx_q_items = [item for item in ctx_focus["items"] if item["item_kind"] == "question"]
    assert q_win["in_mcp_context_window"] == len(ctx_q_items) == 2
    assert q_win["in_mcp_context_window_with_text"] == sum(
        1 for item in ctx_q_items if item["content"] is not None
    ) == 1
    assert q_win["in_mcp_context_window_without_text"] == sum(
        1 for item in ctx_q_items if item["content"] is None
    ) == 1
    assert q_win["in_mcp_question_query_window"] == len(qry_focus["items"]) == 2
    assert q_win["in_mcp_question_query_window_valid_anchors"] == 1
    assert q_win["in_mcp_question_query_window_invalid_anchors"] == 1

    rw = sqlite3.connect(str(db_path))
    rw.row_factory = sqlite3.Row
    rw.execute(
        "UPDATE knowledge_gaps SET question_interpretation_json = '{' WHERE topic = 'contrato valido'"
    )
    rw.commit()
    rw_db = _TestDB(rw, "inst-a")
    rw_circuit = InteriorityCircuit(rw_db, agent_instance="inst-a")
    with pytest.raises(json.JSONDecodeError):
        rw_circuit.query_questions(
            participant_user_id="user-a",
            relation_id="rel-a1",
            agent_instance="inst-a",
            limit=10,
        )
    rw.close()

    ro2 = connect_read_only(str(db_path))
    try:
        broken_report = probe_mcp_scope_declared(
            ro2,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            context_limit=5,
            question_query_limit=10,
        )
    finally:
        ro2.close()

    broken_win = broken_report["questions"]["mcp_window"]
    assert broken_win["window_available"] is False
    assert broken_win["unavailable_reason"] == "invalid_question_metadata"
    assert broken_win["malformed_metadata_rows"] == 1
    assert broken_win["in_mcp_context_window"] is None
    assert broken_win["in_mcp_question_query_window"] is None
    serialized = json.dumps(broken_report, ensure_ascii=False)
    assert "SEGREDO_QUESTAO_REL_A" not in serialized
    assert "SEGREDO_CONVERSA_PRIVADA" not in serialized
