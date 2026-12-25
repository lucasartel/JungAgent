"""Memory flush privacy and Relation isolation tests for PR #207."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
import threading
import types
from contextlib import contextmanager
from types import SimpleNamespace

from tests.semantic_memory_flag_review_support import _ensure_stub_modules


def test_engine_long_history_sql_mode_skips_flush_and_logs_no_intimate_content(
    monkeypatch, caplog
):
    """In SQL-only mode (SEMANTIC_MEMORY_ENABLED=false), a long chat_history
    must NOT trigger memory_flush, must NOT call Anthropic, and must NOT log
    intimate conversation excerpts."""
    _ensure_stub_modules(monkeypatch)
    from core.engine import JungianEngine

    secret_excerpt = "SEGREDO_INTIMO_XYZ_987"
    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i} {secret_excerpt}"}
        for i in range(25)
    ]

    anthropic_calls = []

    class _FakeAnthropicMessages:
        def create(self, **kwargs):
            anthropic_calls.append(kwargs)
            return SimpleNamespace(content=[SimpleNamespace(text=secret_excerpt)])

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT)")
    conn.execute("INSERT INTO users (user_id, user_name) VALUES ('u1', 'Alice')")
    conn.commit()

    engine = JungianEngine.__new__(JungianEngine)
    engine.db = SimpleNamespace(conn=conn, mem0=None, agent_instance="jung_v1")
    engine.anthropic_client = SimpleNamespace(messages=_FakeAnthropicMessages())
    engine._active_consciousness_enabled_for_user = lambda _u: False
    engine._get_development_policy = lambda *_a, **_kw: {"policy": {}}
    engine._build_agent_identity_text = lambda **_kw: "id"
    engine._call_conversation_llm = lambda *_a, **_kw: "ok"
    engine._resolve_prompt_relation = lambda _u: "rel-u1-v1"

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    with caplog.at_level(logging.INFO):
        engine._generate_response("u1", "oi", "ctx", long_history)

    assert anthropic_calls == []
    assert secret_excerpt not in caplog.text
    conn.close()


def test_memory_flush_blocks_ineligible_and_redacts_logs(monkeypatch, caplog):
    """Direct memory_flush calls fail closed BEFORE contacting Anthropic when
    the Relation is revoked/pending/missing, and never log intimate fragments."""
    import memory_flush

    secret_fragment = "CONFISSAO_PRIVADA_12345"
    llm_calls = []
    file_writes = []

    class _FakeMessages:
        def create(self, **kwargs):
            llm_calls.append(kwargs)
            return SimpleNamespace(content=[SimpleNamespace(text=secret_fragment)])

    fake_client = SimpleNamespace(messages=_FakeMessages())

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **kw: file_writes.append(kw)
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)

    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i or "jung_v1", r or "rel-1")
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    for status, consent in [("active", "revoked"), ("active", "pending"), ("paused", "granted")]:
        db_ineligible = SimpleNamespace(
            agent_instance="jung_v1",
            resolve_relation_id=lambda agent_instance=None, participant_user_id=None, relation_id=None: "rel-1",
            get_agent_relation=lambda _r, s=status, c=consent: {
                "relation_id": "rel-1",
                "agent_instance": "jung_v1",
                "participant_user_id": "u1",
                "status": s,
                "consent_status": c,
            },
        )
        memory_flush._extract_and_persist(
            db=db_ineligible,
            anthropic_client=fake_client,
            user_id="u1",
            user_name="Alice",
            messages=[{"role": "user", "content": secret_fragment}],
            agent_instance="jung_v1",
            relation_id="rel-1",
        )

    assert llm_calls == []
    assert file_writes == []

    # Eligible relation calls LLM once, writes scoped session entry, and NEVER logs fragment text.
    db_ok = SimpleNamespace(
        agent_instance="jung_v1",
        resolve_relation_id=lambda agent_instance=None, participant_user_id=None, relation_id=None: "rel-1",
        get_agent_relation=lambda _r: {
            "relation_id": "rel-1",
            "agent_instance": "jung_v1",
            "participant_user_id": "u1",
            "status": "active",
            "consent_status": "granted",
        },
    )
    with caplog.at_level(logging.INFO, logger="memory_flush"):
        memory_flush._extract_and_persist(
            db=db_ok,
            anthropic_client=fake_client,
            user_id="u1",
            user_name="Alice",
            messages=[{"role": "user", "content": secret_fragment}],
            agent_instance="jung_v1",
            relation_id="rel-1",
        )

    assert len(llm_calls) == 1
    assert len(file_writes) == 1
    assert file_writes[0]["agent_instance"] == "jung_v1"
    assert file_writes[0]["relation_id"] == "rel-1"
    assert secret_fragment not in caplog.text


def test_memory_flush_same_user_two_relations_isolated(monkeypatch):
    """Two distinct Relations of the SAME user_id must not read each other's
    facts or write facts/gaps/logs into the other Relation or instance."""
    import memory_flush
    from core.db.fact_extraction import FactExtractionDatabaseMixin
    from llm_fact_extractor import ExtractedFact, KnowledgeGap

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            status TEXT NOT NULL,
            consent_status TEXT NOT NULL
        );
        CREATE TABLE user_facts_v2 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            fact_category TEXT,
            fact_type TEXT,
            fact_attribute TEXT,
            fact_value TEXT,
            confidence REAL DEFAULT 1.0,
            extraction_method TEXT,
            context TEXT,
            source_conversation_id INTEGER,
            relation_id TEXT,
            agent_instance TEXT,
            version INTEGER DEFAULT 1,
            is_current INTEGER DEFAULT 1,
            replaced_by INTEGER,
            updated_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        INSERT INTO agent_relations VALUES ('rel-v1', 'jung_v1', 'u1', 'active', 'granted');
        INSERT INTO agent_relations VALUES ('rel-v2', 'jung_v2', 'u1', 'active', 'granted');
        INSERT INTO user_facts_v2
            (user_id, fact_category, fact_type, fact_attribute, fact_value, confidence, extraction_method, context, relation_id, agent_instance, is_current)
        VALUES
            ('u1', 'TRABALHO', 'profissao', 'cargo', 'engenheiro_v1', 0.9, 'llm', 'ctx1', 'rel-v1', 'jung_v1', 1);
        """
    )
    conn.commit()

    captured = {"existing_facts": None, "gaps": [], "files": []}

    class _ScopedDB(FactExtractionDatabaseMixin):
        def __init__(self):
            self.conn = conn
            self._lock = threading.RLock()
            # Intentionally point db.agent_instance at jung_v1 while flushing jung_v2
            self.agent_instance = "jung_v1"
            self.fact_extractor = SimpleNamespace(extract_facts=self._extract)

        def _extract(self, *, user_input, user_id, existing_facts):
            captured["existing_facts"] = existing_facts
            return (
                [ExtractedFact("TRABALHO", "profissao", "cargo", "musico_v2", 0.9, "ctx2")],
                [],
                [KnowledgeGap("musica", "qual instrumento", 0.7)],
            )

        def get_agent_relation(self, relation_id: str):
            row = self.conn.execute(
                "SELECT * FROM agent_relations WHERE relation_id = ?", (relation_id,)
            ).fetchone()
            return dict(row) if row else None

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            if relation_id:
                row = self.conn.execute(
                    "SELECT relation_id FROM agent_relations WHERE relation_id = ? AND agent_instance = ? AND participant_user_id = ?",
                    (relation_id, agent_instance, participant_user_id),
                ).fetchone()
                return row[0] if row else None
            row = self.conn.execute(
                "SELECT relation_id FROM agent_relations WHERE agent_instance = ? AND participant_user_id = ?",
                (agent_instance, participant_user_id),
            ).fetchone()
            return row[0] if row else None

        def add_knowledge_gap(
            self, user_id, topic, the_gap, importance=0.5, *, relation_id=None, agent_instance=None, source_kind=None
        ):
            captured["gaps"].append(
                {
                    "user_id": user_id,
                    "topic": topic,
                    "the_gap": the_gap,
                    "relation_id": relation_id,
                    "agent_instance": agent_instance,
                    "source_kind": source_kind,
                }
            )
            return 1

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **kw: captured["files"].append(kw)
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)

    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i, r)
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    fake_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=lambda **_kw: SimpleNamespace(
                content=[SimpleNamespace(text="toca violao")]
            )
        )
    )

    memory_flush._extract_and_persist(
        db=_ScopedDB(),
        anthropic_client=fake_client,
        user_id="u1",
        user_name="Alice",
        messages=[{"role": "user", "content": "toco violao"}],
        agent_instance="jung_v2",
        relation_id="rel-v2",
    )

    # Flush for rel-v2 must NOT read rel-v1's fact!
    assert captured["existing_facts"] == []
    # Saved fact must carry rel-v2 and jung_v2, leaving rel-v1 current and untouched
    rows = conn.execute(
        "SELECT relation_id, agent_instance, fact_value, is_current FROM user_facts_v2 ORDER BY id"
    ).fetchall()
    assert [(r[0], r[1], r[2], r[3]) for r in rows] == [
        ("rel-v1", "jung_v1", "engenheiro_v1", 1),
        ("rel-v2", "jung_v2", "musico_v2", 1),
    ]
    # Knowledge gap and session log must both carry verified rel-v2 + jung_v2
    assert captured["gaps"] == [
        {
            "user_id": "u1",
            "topic": "musica",
            "the_gap": "qual instrumento",
            "relation_id": "rel-v2",
            "agent_instance": "jung_v2",
            "source_kind": "conversation",
        }
    ]
    assert len(captured["files"]) == 1
    assert captured["files"][0]["agent_instance"] == "jung_v2"
    assert captured["files"][0]["relation_id"] == "rel-v2"
    conn.close()


def test_memory_flush_blocks_unscoped_read_and_write_methods(monkeypatch):
    """If DB read/write helpers do not accept relation_id, memory_flush refuses
    unscoped fact reads, fact writes, and knowledge-gap writes."""
    import memory_flush
    from llm_fact_extractor import ExtractedFact, KnowledgeGap

    calls = {"read": 0, "save": 0, "gap": 0, "existing_facts": None}

    class _UnscopedDB:
        agent_instance = "jung_v1"

        def __init__(self):
            self.fact_extractor = SimpleNamespace(
                extract_facts=lambda user_input, user_id, existing_facts: (
                    calls.__setitem__("existing_facts", existing_facts)
                    or (
                        [ExtractedFact("TRABALHO", "profissao", "cargo", "x", 0.9, "ctx")],
                        [],
                        [KnowledgeGap("t", "g", 0.5)],
                    )
                )
            )

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            return "rel-1"

        def get_agent_relation(self, _rid):
            return {
                "relation_id": "rel-1",
                "agent_instance": "jung_v1",
                "participant_user_id": "u1",
                "status": "active",
                "consent_status": "granted",
            }

        def _get_current_facts(self, user_id):
            calls["read"] += 1
            return [{"fact_value": "LEAKED_FROM_OTHER_RELATION"}]

        def _save_fact_v2(self, user_id, category, fact_type, attribute, value):
            calls["save"] += 1

        def add_knowledge_gap(self, user_id, topic, the_gap, importance=0.5):
            calls["gap"] += 1

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = lambda **_kw: None
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)
    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i, r)
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)

    fake_client = SimpleNamespace(
        messages=SimpleNamespace(
            create=lambda **_kw: SimpleNamespace(
                content=[SimpleNamespace(text="algum fato")]
            )
        )
    )

    memory_flush._extract_and_persist(
        db=_UnscopedDB(),
        anthropic_client=fake_client,
        user_id="u1",
        user_name="Alice",
        messages=[{"role": "user", "content": "oi"}],
        agent_instance="jung_v1",
        relation_id="rel-1",
    )

    assert calls["read"] == 0
    assert calls["existing_facts"] == []
    assert calls["save"] == 0
    assert calls["gap"] == 0
