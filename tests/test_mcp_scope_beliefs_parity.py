"""Beliefs MCP window parity tests (duplicates, old refs, ties, and weird digits)."""
from __future__ import annotations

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


def _seed_beliefs_db(db_path: Path) -> None:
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
        """
    )
    db = _TestDB(conn, "inst-a")
    ensure_interiority_schema(db)

    conn.executemany(
        "INSERT INTO users (user_id, user_name) VALUES (?, ?)",
        [("user-a", "Alice"), ("user-b", "Bob")],
    )
    conn.executemany(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        [
            ("rel-a1", "inst-a", "user-a", now, now, now),
            ("rel-a2", "inst-a", "user-b", now, now, now),
        ],
    )
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "user-a", "Alice", "Conversa 1 valida.", "Ok.", "rel-a1", "inst-a"),
            (2, "user-a", "Alice", "O contrato foi revogado hoje.", "Ok.", "rel-a1", "inst-a"),
            (3, "user-b", "Bob", "Conversa outra relacao.", "Ok.", "rel-a2", "inst-a"),
        ],
    )
    conn.executemany(
        """
        INSERT INTO agent_identity_core (
            agent_instance, attribute_type, content, certainty,
            last_reaffirmed_at, supporting_conversation_ids, emerged_in_relation_to,
            is_current, origin_class, origin_relation_id, origin_participant_user_id,
            source_kind, source_refs_json, provenance_json
        ) VALUES ('inst-a', 'trait', ?, ?, ?, ?, 'rel-a1', 1, 'relation_private', 'rel-a1', 'user-a', 'conversation', '["conversation#1"]', '{}')
        """,
        [
            ("duplicata", 0.99, "2026-10-05", "[1, 1]"),
            ("ref antiga", 0.98, "2026-10-05", "[999]"),
            ("ref outra rel", 0.97, "2026-10-05", "[3]"),
            ("empate 1 valida", 0.90, "2026-10-03", "[1]"),
            ("contrato ativo. empate 2", 0.90, "2026-10-03", "[2]"),
            ("empate 3 valida", 0.90, "2026-10-03", "[1]"),
            ("empate 4 valida fora top3", 0.90, "2026-10-03", "[1]"),
            ("digito estranho fora top3", 0.10, "2026-10-01", '["²"]'),
        ],
    )
    conn.commit()
    conn.close()


def test_beliefs_parity_duplicates_old_refs_ties_and_weird_digits(tmp_path: Path):
    db_path = tmp_path / "beliefs_parity.db"
    _seed_beliefs_db(db_path)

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

    b_win = report["beliefs"]["mcp_window"]
    assert b_win["window_available"] is True
    assert b_win["in_mcp_window"] == len(reflected) == 0
    assert b_win["eligible"] == 3
    assert b_win["malformed_metadata_rows"] == 1

    rw = sqlite3.connect(str(db_path))
    rw.row_factory = sqlite3.Row
    rw.execute("DELETE FROM agent_identity_core WHERE certainty > 0.95")
    rw.commit()
    rw_db = _TestDB(rw, "inst-a")
    rw_adapter = InteriorityMCPAdapter(
        rw_db, InteriorityCircuit(rw_db, agent_instance="inst-a"), credential="secret"
    )
    reflected_ties = rw_adapter._current_identity_reflection(
        agent_instance="inst-a",
        participant_user_id="user-a",
        relation_id="rel-a1",
    )
    rw.close()

    ro2 = connect_read_only(str(db_path))
    try:
        ties_report = probe_mcp_scope_declared(
            ro2,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
        )
    finally:
        ro2.close()
    assert ties_report["beliefs"]["mcp_window"]["in_mcp_window"] == len(reflected_ties) == 2

    rw2 = sqlite3.connect(str(db_path))
    rw2.row_factory = sqlite3.Row
    rw2.execute(
        "UPDATE agent_identity_core SET certainty = 0.999 WHERE content = 'digito estranho fora top3'"
    )
    rw2.commit()
    rw2_db = _TestDB(rw2, "inst-a")
    rw2_adapter = InteriorityMCPAdapter(
        rw2_db, InteriorityCircuit(rw2_db, agent_instance="inst-a"), credential="secret"
    )
    with pytest.raises(ValueError):
        rw2_adapter._current_identity_reflection(
            agent_instance="inst-a",
            participant_user_id="user-a",
            relation_id="rel-a1",
        )
    rw2.close()

    ro3 = connect_read_only(str(db_path))
    try:
        broken_beliefs = probe_mcp_scope_declared(
            ro3,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
        )
    finally:
        ro3.close()
    assert broken_beliefs["beliefs"]["mcp_window"]["window_available"] is False
    assert broken_beliefs["beliefs"]["mcp_window"]["unavailable_reason"] == "invalid_belief_metadata"
    assert broken_beliefs["beliefs"]["mcp_window"]["in_mcp_window"] is None
