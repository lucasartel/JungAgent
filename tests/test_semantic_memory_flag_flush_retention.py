"""Regression tests for memory_flush history retention on failure (PR #207).

Verifies that ``flush_if_needed`` keeps the original ``chat_history`` whenever
``_extract_and_persist`` cannot verify the Relation scope, lacks an LLM client,
hits a provider failure/empty response, or persists nothing; and trims only on
confirmed success (fragments persisted or explicit ``nenhum``).
"""
from __future__ import annotations

import logging
import sqlite3
import sys
import types
from types import SimpleNamespace

import pytest

from tests.semantic_memory_flag_review_support import _ensure_stub_modules


def _long_history(count: int = 25, secret: str = "texto de teste retencao"):
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"MSG_IDX_{i} {secret}",
        }
        for i in range(count)
    ]


def _make_relation_db(
    *,
    relation_id: str | None = "rel-u1-v1",
    status: str = "active",
    consent_status: str = "granted",
    agent_instance: str = "jung_v1",
    participant_user_id: str = "u1",
):
    return SimpleNamespace(
        agent_instance=agent_instance,
        resolve_relation_id=lambda agent_instance=None, participant_user_id=None, relation_id=None: relation_id,
        get_agent_relation=lambda rid: None
        if not relation_id or rid != relation_id
        else {
            "relation_id": relation_id,
            "agent_instance": agent_instance,
            "participant_user_id": participant_user_id,
            "status": status,
            "consent_status": consent_status,
        },
    )


def _install_fake_writer(monkeypatch, file_writes, *, fail_write: bool = False):
    def _write_session_entry(**kw):
        if fail_write:
            raise OSError("disk_full")
        file_writes.append(kw)

    fake_writer = types.ModuleType("user_profile_writer")
    fake_writer.write_session_entry = _write_session_entry
    monkeypatch.setitem(sys.modules, "user_profile_writer", fake_writer)

    fake_pf = types.ModuleType("engines.participant_files")
    fake_pf.relation_file_scope = lambda _db, _u, r=None, i=None: (i or "jung_v1", r or "rel-u1-v1")
    monkeypatch.setitem(sys.modules, "engines.participant_files", fake_pf)


def _make_client(llm_calls, *, text: str = "fragmento sintetico", exc: Exception | None = None):
    class _Messages:
        def create(self, **kwargs):
            llm_calls.append(kwargs)
            if exc is not None:
                raise exc
            return SimpleNamespace(content=[SimpleNamespace(text=text)])

    return SimpleNamespace(messages=_Messages())


def _run_engine_with_long_history(
    monkeypatch,
    caplog,
    *,
    db_obj,
    client,
    resolved_relation: str | None,
    long_history,
    file_writes,
    fail_write: bool = False,
):
    _ensure_stub_modules(monkeypatch)
    _install_fake_writer(monkeypatch, file_writes, fail_write=fail_write)
    from core.engine import JungianEngine

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT)")
    conn.execute("INSERT INTO users (user_id, user_name) VALUES ('u1', 'Alice')")
    conn.commit()
    db_obj.conn = conn
    db_obj.mem0 = None

    seen_history = {}

    def _capture_continuity(history, _user_input):
        seen_history["items"] = list(history)
        return "continuidade"

    engine = JungianEngine.__new__(JungianEngine)
    engine.db = db_obj
    engine.anthropic_client = client
    engine._active_consciousness_enabled_for_user = lambda _u: True
    engine._conversation_continuity_text = _capture_continuity
    engine._get_development_policy = lambda *_a, **_kw: {"policy": {}}
    engine._build_agent_identity_text = lambda **_kw: "id"
    engine._call_conversation_llm = lambda *_a, **_kw: "ok"
    engine._resolve_prompt_relation = lambda _u: resolved_relation

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "true")
    try:
        with caplog.at_level(logging.INFO, logger="memory_flush"):
            engine._generate_response("u1", "oi", "ctx", list(long_history))
    finally:
        conn.close()
    return seen_history["items"]


@pytest.mark.parametrize(
    "case",
    ["revoked_relation", "missing_relation", "client_none", "provider_error", "provider_empty", "write_failed"],
)
def test_engine_semantic_enabled_preserves_long_history_when_flush_not_persisted(
    monkeypatch, caplog, case
):
    """With SEMANTIC_MEMORY_ENABLED=true and a long history, any blocked or
    failed flush must keep all original messages intact and avoid unauthorized
    LLM calls or intimate log leaks."""
    secret = "texto privado de teste"
    history = _long_history(25, secret=secret)
    llm_calls = []
    file_writes = []
    fail_write = False

    if case == "revoked_relation":
        db_obj = _make_relation_db(consent_status="revoked")
        client = _make_client(llm_calls, text=secret)
        resolved = "rel-u1-v1"
    elif case == "missing_relation":
        db_obj = _make_relation_db(relation_id=None)
        client = _make_client(llm_calls, text=secret)
        resolved = None
    elif case == "client_none":
        db_obj = _make_relation_db()
        client = None
        resolved = "rel-u1-v1"
    elif case == "provider_error":
        db_obj = _make_relation_db()
        client = _make_client(llm_calls, exc=RuntimeError(f"boom {secret}"))
        resolved = "rel-u1-v1"
    elif case == "provider_empty":
        db_obj = _make_relation_db()
        client = _make_client(llm_calls, text="   ")
        resolved = "rel-u1-v1"
    else:
        db_obj = _make_relation_db()
        client = _make_client(llm_calls, text="fragmento sintetico")
        resolved = "rel-u1-v1"
        fail_write = True

    returned_history = _run_engine_with_long_history(
        monkeypatch,
        caplog,
        db_obj=db_obj,
        client=client,
        resolved_relation=resolved,
        long_history=history,
        file_writes=file_writes,
        fail_write=fail_write,
    )

    assert len(returned_history) == 25
    assert returned_history == history
    assert returned_history[0]["content"].startswith("MSG_IDX_0 ")
    assert file_writes == []
    assert secret not in caplog.text
    if case in {"revoked_relation", "missing_relation", "client_none"}:
        assert llm_calls == []
    else:
        assert len(llm_calls) == 1


def test_engine_semantic_enabled_trims_long_history_on_flush_success(monkeypatch, caplog):
    """When SEMANTIC_MEMORY_ENABLED=true, scope is eligible, and the flush
    persists fragments, core/engine.py receives only the last KEEP_RECENT msgs."""
    import memory_flush

    secret = "texto sucesso de teste"
    history = _long_history(25, secret=secret)
    llm_calls = []
    file_writes = []
    db_obj = _make_relation_db()
    client = _make_client(llm_calls, text=f"fato preservado {secret}")

    returned_history = _run_engine_with_long_history(
        monkeypatch,
        caplog,
        db_obj=db_obj,
        client=client,
        resolved_relation="rel-u1-v1",
        long_history=history,
        file_writes=file_writes,
    )

    assert len(llm_calls) == 1
    assert len(file_writes) == 1
    assert file_writes[0]["agent_instance"] == "jung_v1"
    assert file_writes[0]["relation_id"] == "rel-u1-v1"
    assert file_writes[0]["raise_on_error"] is True
    assert len(returned_history) == memory_flush.KEEP_RECENT
    assert returned_history == history[-memory_flush.KEEP_RECENT:]
    assert not any(m["content"].startswith("MSG_IDX_0 ") for m in returned_history)
    assert secret not in caplog.text


def test_extract_and_persist_reports_status_for_nenhum_and_failures(monkeypatch):
    """_extract_and_persist returns False on refusal/failure and True when
    fragments are persisted or the provider explicitly answers 'nenhum'."""
    import memory_flush

    file_writes = []
    _install_fake_writer(monkeypatch, file_writes)
    db_ok = _make_relation_db()
    db_revoked = _make_relation_db(status="paused")
    msgs = [{"role": "user", "content": "oi"}]

    assert (
        memory_flush._extract_and_persist(
            db_revoked, _make_client([]), "u1", "Alice", msgs,
            agent_instance="jung_v1", relation_id="rel-u1-v1",
        )
        is False
    )
    assert (
        memory_flush._extract_and_persist(
            db_ok, None, "u1", "Alice", msgs,
            agent_instance="jung_v1", relation_id="rel-u1-v1",
        )
        is False
    )
    assert (
        memory_flush._extract_and_persist(
            db_ok, _make_client([], exc=TimeoutError("timeout")), "u1", "Alice", msgs,
            agent_instance="jung_v1", relation_id="rel-u1-v1",
        )
        is False
    )
    assert (
        memory_flush._extract_and_persist(
            db_ok, _make_client([], text=""), "u1", "Alice", msgs,
            agent_instance="jung_v1", relation_id="rel-u1-v1",
        )
        is False
    )
    assert (
        memory_flush._extract_and_persist(
            db_ok, _make_client([], text="nenhum"), "u1", "Alice", msgs,
            agent_instance="jung_v1", relation_id="rel-u1-v1",
        )
        is True
    )
    assert file_writes == []

    history = _long_history(25)
    trimmed = memory_flush.flush_if_needed(
        db_ok, _make_client([], text="nenhum"), "u1", "Alice", history,
        agent_instance="jung_v1", relation_id="rel-u1-v1",
    )
    assert len(trimmed) == memory_flush.KEEP_RECENT
    assert trimmed == history[-memory_flush.KEEP_RECENT:]
