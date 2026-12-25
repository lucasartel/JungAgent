"""Offline regression tests for Phase VII essay reasoning budget and warnings."""
from __future__ import annotations

import logging
import sys
import types

import pytest


def _ensure_openai_stub(monkeypatch):
    existing = sys.modules.get("openai")
    if existing is None or not hasattr(existing, "OpenAI"):
        stub = types.ModuleType("openai")
        stub.OpenAI = object
        monkeypatch.setitem(sys.modules, "openai", stub)


class _FakeEssayDB:
    def __init__(self):
        self.agent_instance = "jung_test"
        self.saved = []

    def list_symbolic_triples(self, *, agent_instance, limit=10):
        return []

    def list_work_projects(self, *, status="active", limit=3):
        return []

    def add_philosophical_essay(self, **kwargs):
        self.saved.append(kwargs)
        return len(self.saved)


def test_generate_cycle_essay_sets_low_reasoning_and_headroom(monkeypatch):
    _ensure_openai_stub(monkeypatch)
    from engines.essay_engine import PhilosophicalEssayEngine

    captured = {}

    def _fake_llm(prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
        captured["temperature"] = temperature
        captured["max_tokens"] = max_tokens
        captured["reasoning_effort"] = reasoning_effort
        return (
            '{"title": "Tese de Teste", '
            '"thesis_statement": "Uma tese sintetica.", '
            '"epistemic_tension": "Forma vs sentido", '
            '"full_essay_markdown": "# Tese de Teste\\n\\nCorpo do ensaio."}'
        )

    monkeypatch.setattr("engines.essay_engine.get_llm_response", _fake_llm)
    db = _FakeEssayDB()
    engine = PhilosophicalEssayEngine(db, agent_instance="jung_test")

    result = engine.generate_cycle_essay(cycle_id="2026-12-25")

    assert result["status"] == "success"
    assert result["essay_id"] == 1
    assert captured["reasoning_effort"] == "low"
    assert captured["max_tokens"] == 3000
    assert captured["temperature"] == 0.7
    assert len(db.saved) == 1


def test_generate_cycle_essay_truncated_json_does_not_persist_or_log_content(monkeypatch, caplog):
    _ensure_openai_stub(monkeypatch)
    from engines.essay_engine import PhilosophicalEssayEngine

    secret_prompt_marker = "SECRET-PROMPT-WORLD-XYZ"
    secret_raw_marker = "SECRET-TRUNCATED-RAW-OUTPUT-999"

    monkeypatch.setattr(
        "engines.essay_engine.get_llm_response",
        lambda *args, **kwargs: f'{{"title": "{secret_raw_marker}',
    )
    db = _FakeEssayDB()
    engine = PhilosophicalEssayEngine(db, agent_instance="jung_test")

    with caplog.at_level(logging.WARNING, logger="engines.essay_engine"):
        result = engine.generate_cycle_essay(
            cycle_id="2026-12-25",
            world_state={"world_consciousness_headline": secret_prompt_marker},
        )

    assert result["status"] == "parsing_failed"
    assert db.saved == []
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("JSON parsing failed" in msg and "2026-12-25" in msg for msg in warnings)
    for msg in warnings:
        assert secret_prompt_marker not in msg
        assert secret_raw_marker not in msg


def test_loop_logs_content_free_warning_when_essay_not_success(monkeypatch, caplog):
    _ensure_openai_stub(monkeypatch)
    from consciousness_loop import ConsciousnessLoopManager
    from engines import essay_engine

    secret_raw_marker = "SECRET-RAW-ESSAY-CONTENT-ABC"

    class _StubEngine:
        def __init__(self, db_manager, *, agent_instance=None):
            pass

        def generate_cycle_essay(self, *, cycle_id):
            return {"status": "parsing_failed", "raw_text": secret_raw_marker}

    monkeypatch.setattr(essay_engine, "PhilosophicalEssayEngine", _StubEngine)
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = _FakeEssayDB()
    manager.agent_instance = "jung_test"
    manager.record_artifact = lambda *args, **kwargs: pytest.fail("must not record artifact on failure")

    with caplog.at_level(logging.WARNING, logger="consciousness_loop"):
        result = manager._run_epistemic_agency_essay({"cycle_id": "2026-12-25"})

    assert result["status"] == "parsing_failed"
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("status=parsing_failed" in msg and "cycle_id=2026-12-25" in msg for msg in warnings)
    for msg in warnings:
        assert secret_raw_marker not in msg


def test_loop_warns_without_exception_text_when_essay_raises(monkeypatch, caplog):
    _ensure_openai_stub(monkeypatch)
    from consciousness_loop import ConsciousnessLoopManager
    from engines import essay_engine

    secret_error_text = "SECRET-PROVIDER-ERROR-TEXT-XYZ"

    class _RaisingEngine:
        def __init__(self, db_manager, *, agent_instance=None):
            pass

        def generate_cycle_essay(self, *, cycle_id):
            raise RuntimeError(secret_error_text)

    monkeypatch.setattr(essay_engine, "PhilosophicalEssayEngine", _RaisingEngine)
    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = _FakeEssayDB()
    manager.agent_instance = "jung_test"
    manager.record_artifact = lambda *args, **kwargs: pytest.fail("must not record artifact on exception")

    with caplog.at_level(logging.WARNING, logger="consciousness_loop"):
        result = manager._run_epistemic_agency_essay({"cycle_id": "2026-12-25"})

    assert result is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        "cycle_id=2026-12-25" in msg and "error_type=RuntimeError" in msg
        for msg in warnings
    )
    for msg in warnings:
        assert secret_error_text not in msg


def test_generate_cycle_essay_save_error_logs_only_metadata_and_type(monkeypatch, caplog):
    _ensure_openai_stub(monkeypatch)
    from engines.essay_engine import PhilosophicalEssayEngine

    secret_db_error = "SECRET-DB-SAVE-ERROR-TOKEN-789"

    class _FailingSaveDB(_FakeEssayDB):
        def add_philosophical_essay(self, **kwargs):
            raise RuntimeError(secret_db_error)

    monkeypatch.setattr(
        "engines.essay_engine.get_llm_response",
        lambda *args, **kwargs: (
            '{"title": "Tese de Teste", '
            '"thesis_statement": "Uma tese sintetica.", '
            '"epistemic_tension": "Forma vs sentido", '
            '"full_essay_markdown": "# Tese de Teste\\n\\nCorpo do ensaio."}'
        ),
    )
    engine = PhilosophicalEssayEngine(_FailingSaveDB(), agent_instance="jung_test")

    with caplog.at_level(logging.WARNING, logger="engines.essay_engine"):
        result = engine.generate_cycle_essay(cycle_id="2026-12-25")

    assert result == {"status": "failure"}
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        "save error" in msg and "cycle_id=2026-12-25" in msg and "error_type=RuntimeError" in msg
        for msg in warnings
    )
    assert any(
        "essay not persisted" in msg and "cycle_id=2026-12-25" in msg
        for msg in warnings
    )
    for record in caplog.records:
        assert secret_db_error not in record.getMessage()
        assert secret_db_error not in (record.exc_text or "")
