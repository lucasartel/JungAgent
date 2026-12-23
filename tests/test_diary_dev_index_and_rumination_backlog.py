"""Offline regression tests for Passo 4: idx_agent_dev_user race/legacy handling
and rumination drain_detection_backlog diagnostics / overlaid fragment filtering."""
from __future__ import annotations

import logging
import sqlite3
import threading

import pytest

import agent_development
from core.db.agent_development import ensure_agent_state
from jung_rumination import RuminationEngine


def _make_dev_db(*, legacy_single_column_index: bool = False):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            phase INTEGER DEFAULT 0,
            total_interactions INTEGER DEFAULT 0,
            relation_id TEXT,
            agent_instance TEXT,
            narrative_phase_key TEXT,
            narrative_phase_name TEXT,
            phase_confidence REAL DEFAULT 0.0,
            narrative_evaluation_json TEXT,
            narrative_evidence_json TEXT,
            narrative_review_cycle_id TEXT,
            last_narrative_review_at DATETIME,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    if legacy_single_column_index:
        conn.execute(
            "CREATE UNIQUE INDEX idx_agent_dev_user ON agent_development(user_id)"
        )
    else:
        conn.execute(
            "CREATE UNIQUE INDEX idx_agent_dev_user "
            "ON agent_development(user_id, COALESCE(relation_id, ''), COALESCE(agent_instance, ''))"
        )
    conn.commit()

    class _Manager:
        def __init__(self):
            self.conn = conn
            self._lock = threading.RLock()
            self.agent_instance = "jung_openbot"

        def resolve_relation_id(self, *, agent_instance=None, participant_user_id=None, relation_id=None):
            return "rel-v2" if agent_instance == "jung_openbot" else "rel-v1"

    return _Manager()


def test_get_or_create_state_recovers_from_concurrent_scoped_insert(monkeypatch):
    db = _make_dev_db(legacy_single_column_index=False)
    evaluator = agent_development.NarrativeDevelopmentEvaluator(db, user_id="admin-1")

    orig_adopt = __import__(
        "core.db.agent_development", fromlist=["_adopt_legacy_state"]
    )._adopt_legacy_state

    def fake_adopt(manager, user_id, instance, relation):
        # Simulate another thread inserting the exact scoped row between SELECT and INSERT.
        manager.conn.execute(
            "INSERT INTO agent_development (user_id, phase, relation_id, agent_instance) "
            "VALUES (?, 2, ?, ?)",
            (user_id, relation, instance),
        )
        manager.conn.commit()
        return orig_adopt(manager, user_id, instance, relation)

    monkeypatch.setattr("core.db.agent_development._adopt_legacy_state", fake_adopt)
    state = evaluator._get_or_create_state()
    assert state["phase"] == 2
    assert state["relation_id"] == "rel-v2"
    assert state["agent_instance"] == "jung_openbot"


def test_get_or_create_state_reraises_and_warns_on_legacy_single_column_index(caplog):
    db = _make_dev_db(legacy_single_column_index=True)
    db.conn.execute(
        "INSERT INTO agent_development (user_id, phase, relation_id, agent_instance) "
        "VALUES ('admin-1', 3, 'rel-v1', 'jung_v1')"
    )
    db.conn.commit()

    evaluator = agent_development.NarrativeDevelopmentEvaluator(db, user_id="admin-1")
    with caplog.at_level(logging.WARNING, logger="agent_development"):
        with pytest.raises(sqlite3.IntegrityError, match="agent_development.user_id"):
            evaluator._get_or_create_state()

    warnings = "\n".join(r.getMessage() for r in caplog.records)
    assert "idx_agent_dev_user" in warnings

    with pytest.raises(sqlite3.IntegrityError, match="agent_development.user_id"):
        ensure_agent_state(db, "admin-1")


def test_expression_index_error_message_names_idx_agent_dev_user():
    """Documents why prod error 'index idx_agent_dev_user' points to the C12b 3-column index."""
    db = _make_dev_db(legacy_single_column_index=False)
    db.conn.execute(
        "INSERT INTO agent_development (user_id, phase, relation_id, agent_instance) "
        "VALUES ('admin-1', 1, 'rel-v2', 'jung_openbot')"
    )
    db.conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="index 'idx_agent_dev_user'"):
        db.conn.execute(
            "INSERT INTO agent_development (user_id, phase, relation_id, agent_instance) "
            "VALUES ('admin-1', 0, 'rel-v2', 'jung_openbot')"
        )


def _make_rumination_engine():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            user_name TEXT,
            platform TEXT
        )
        """
    )
    conn.execute("INSERT INTO users (user_id, user_name, platform) VALUES ('admin-1', 'Lucas', 'telegram')")
    conn.commit()

    class _DB:
        def __init__(self):
            self.conn = conn
            self.agent_instance = "jung_v1"

        def resolve_relation_id(self, **_kwargs):
            return None

    return RuminationEngine(_DB(), agent_instance="jung_v1")


def test_drain_detection_backlog_skips_overlaid_knowledge_fragments_without_mutating(
    caplog, monkeypatch
):
    engine = _make_rumination_engine()
    user_id = engine.admin_user_id
    conn = engine.db.conn
    overlaid = "ab cd ef gh ij kl mn op"
    monkeypatch.setattr("jung_rumination.has_overlaid_words", lambda text: text == overlaid)
    monkeypatch.setattr(
        engine, "promote_pending_knowledge_tensions", lambda *args, **kwargs: 0
    )
    monkeypatch.setattr(
        engine, "promote_pending_knowledge_questions", lambda *args, **kwargs: 0
    )
    detect_calls = []
    monkeypatch.setattr(
        engine,
        "detect_tensions",
        lambda *args, **kwargs: (detect_calls.append(1) or []),
    )

    conn.executemany(
        """
        INSERT INTO rumination_fragments (
            user_id, agent_instance, fragment_type, content, processed, detection_attempts
        ) VALUES (?, 'jung_v1', 'knowledge_fragment', ?, 0, 0)
        """,
        [(user_id, overlaid), (user_id, overlaid)],
    )
    conn.commit()

    with caplog.at_level(logging.INFO, logger="jung_rumination"):
        stats = engine.drain_detection_backlog(user_id, max_batches=3)

    assert detect_calls == []
    assert stats["batches_processed"] == 0
    assert stats["pending_fragments"] == 2
    assert "no progress" not in "\n".join(r.getMessage() for r in caplog.records)
    assert "overlaid" in "\n".join(r.getMessage() for r in caplog.records)
    # Rows remain untouched (no silent deletion or mutation).
    rows = conn.execute(
        "SELECT processed, detection_attempts FROM rumination_fragments"
    ).fetchall()
    assert [(r["processed"], r["detection_attempts"]) for r in rows] == [(0, 0), (0, 0)]


def test_drain_detection_backlog_logs_safe_outcome_on_llm_error(caplog, monkeypatch):
    engine = _make_rumination_engine()
    user_id = engine.admin_user_id
    conn = engine.db.conn
    monkeypatch.setattr(
        engine, "promote_pending_knowledge_tensions", lambda *args, **kwargs: 0
    )
    monkeypatch.setattr(
        engine, "promote_pending_knowledge_questions", lambda *args, **kwargs: 0
    )
    conn.executemany(
        """
        INSERT INTO rumination_fragments (
            user_id, agent_instance, fragment_type, content, processed, detection_attempts
        ) VALUES (?, 'jung_v1', 'thought', ?, 0, 0)
        """,
        [(user_id, "SECRET_FRAG_A"), (user_id, "SECRET_FRAG_B")],
    )
    conn.commit()

    import llm_providers

    class _BrokenProvider:
        def get_response(self, *args, **kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr(llm_providers, "create_llm_provider", lambda *_a, **_kw: _BrokenProvider())

    with caplog.at_level(logging.WARNING, logger="jung_rumination"):
        stats = engine.drain_detection_backlog(user_id, max_batches=3)

    assert stats["batches_processed"] == 1
    assert stats["pending_fragments"] == 2
    warnings = "\n".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "Rumination backlog made no progress" in warnings
    assert "last_outcome=error:RuntimeError" in warnings
    assert "eligible=2" in warnings
    assert "SECRET_FRAG_A" not in warnings
    assert "SECRET_FRAG_B" not in warnings


def test_drain_detection_backlog_selects_valid_fragments_after_twelve_overlaid(
    caplog, monkeypatch
):
    engine = _make_rumination_engine()
    user_id = engine.admin_user_id
    conn = engine.db.conn
    overlaid = "ab cd ef gh ij kl mn op"
    monkeypatch.setattr("jung_rumination.has_overlaid_words", lambda text: text == overlaid)
    monkeypatch.setattr(
        engine, "promote_pending_knowledge_tensions", lambda *args, **kwargs: 0
    )
    monkeypatch.setattr(
        engine, "promote_pending_knowledge_questions", lambda *args, **kwargs: 0
    )

    # Insert 2 valid fragments first (older, lower id) and 12 overlaid knowledge
    # fragments afterwards (newer, higher id) so overlaid rows occupy positions 1..12
    # under the ORDER BY clause.
    conn.executemany(
        """
        INSERT INTO rumination_fragments (
            user_id, agent_instance, fragment_type, content, processed, detection_attempts, created_at
        ) VALUES (?, 'jung_v1', 'knowledge_fragment', ?, 0, 0, ?)
        """,
        [
            (user_id, "VALID_FRAGMENT_ONE", "2026-12-22 10:00:00"),
            (user_id, "VALID_FRAGMENT_TWO", "2026-12-22 10:01:00"),
            *[
                (user_id, overlaid, f"2026-12-23 10:{i:02d}:00")
                for i in range(12)
            ],
        ],
    )
    conn.commit()

    import llm_providers

    seen_prompts = []

    class _NoTensionProvider:
        def get_response(self, prompt, *args, **kwargs):
            seen_prompts.append(prompt)
            return '{"tensions": []}'

    monkeypatch.setattr(
        llm_providers, "create_llm_provider", lambda *_a, **_kw: _NoTensionProvider()
    )

    with caplog.at_level(logging.WARNING, logger="jung_rumination"):
        stats = engine.drain_detection_backlog(user_id, max_batches=1)

    assert stats["batches_processed"] == 1
    assert len(seen_prompts) == 1
    assert "VALID_FRAGMENT_ONE" in seen_prompts[0]
    assert "VALID_FRAGMENT_TWO" in seen_prompts[0]
    assert overlaid not in seen_prompts[0]
    warnings = "\n".join(
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
    )
    assert "Rumination backlog made no progress" not in warnings

    rows = conn.execute(
        "SELECT content, processed, detection_attempts FROM rumination_fragments ORDER BY id ASC"
    ).fetchall()
    valid_rows = [(r["processed"], r["detection_attempts"]) for r in rows[:2]]
    overlaid_rows = [(r["processed"], r["detection_attempts"]) for r in rows[2:]]
    assert valid_rows == [(0, 1), (0, 1)]
    assert overlaid_rows == [(0, 0)] * 12
