"""Regression tests for Haiku 5.5 reasoning effort and WILL PULSE failure codes."""
from __future__ import annotations

import importlib.util
import logging
import sys
import types

import pytest

for _name, _client in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
    if not hasattr(sys.modules.get(_name), _client):
        _stub = types.ModuleType(_name)
        setattr(_stub, _client, object)
        sys.modules[_name] = _stub

import core.utils as core_utils
import jung_proactive_advanced as proactive
import llm_providers
from engines.will_delivery_evidence import _FAILED_RECEIPT_CODES
from engines.will_expression import WillExpressionEngine
from engines.will_pulse_scheduler_instances import sync_scheduled_will_pulses
from tests.m2_transport_identity_support import _db
from will_pressure import WillPressureEngine

CYCLE = "2026-12-21"


def _seed_jung_v1_high_pressure(db):
    db.agent_instance = "jung_v1"
    db.register_agent_instance(
        instance_id="jung_v1",
        display_name="jung_v1",
        host_kind="native",
    )
    db.update_agent_instance_proactivity("jung_v1", True)
    db.conn.execute(
        """INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id)
           VALUES ('lucas-v1', 'Lucas', 'telegram', 'chat-v1')"""
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS proactive_approaches (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT,
            archetype_primary TEXT, archetype_secondary TEXT, knowledge_domain TEXT,
            topic_extracted TEXT, autonomous_insight TEXT, complexity_score REAL,
            facts_used TEXT, timestamp TEXT
        )"""
    )
    db.conn.commit()
    relation_id = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="lucas-v1",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    engine = WillPressureEngine(db, agent_instance="jung_v1")
    state = engine._get_or_create_state(
        user_id="lucas-v1",
        cycle_id=CYCLE,
        relation_id=relation_id,
        agent_instance="jung_v1",
        scope_kind="relation",
    )
    engine._update_state(
        state["id"],
        saber_pressure=10.0,
        relacionar_pressure=90.0,
        expressar_pressure=10.0,
        dominant_pressure="relacionar",
        threshold_crossed=1,
    )
    return relation_id


def test_openrouter_provider_reasoning_effort_opt_in_and_empty_content_log(
    monkeypatch, caplog
):
    captured_calls = []
    responses = iter([
        types.SimpleNamespace(
            id="resp-empty-1",
            choices=[
                types.SimpleNamespace(
                    finish_reason="length",
                    message=types.SimpleNamespace(content=None),
                )
            ],
        ),
        types.SimpleNamespace(
            id="resp-blank-2",
            choices=[
                types.SimpleNamespace(
                    finish_reason=None,
                    message=types.SimpleNamespace(content="   "),
                )
            ],
        ),
        types.SimpleNamespace(
            id="resp-ok-3",
            choices=[
                types.SimpleNamespace(
                    finish_reason="stop",
                    message=types.SimpleNamespace(content='{"text":"Ola"}'),
                )
            ],
        ),
    ])

    class _FakeCompletions:
        def create(self, **kwargs):
            captured_calls.append(kwargs)
            return next(responses)

    class _FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            self.chat = types.SimpleNamespace(completions=_FakeCompletions())

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FakeOpenAI))

    provider = llm_providers.OpenRouterProvider(model="anthropic/claude-haiku-5.5")
    secret_prompt = "PRIVATE_CONVERSATION_PROMPT_SECRET"

    with caplog.at_level(logging.WARNING, logger="llm_providers"):
        assert provider.get_response(
            secret_prompt, temperature=0.8, max_tokens=2000, reasoning_effort="low"
        ) is None
        assert provider.get_response(secret_prompt, temperature=0.7, max_tokens=350) == "   "
        assert provider.get_response(
            secret_prompt, temperature=0.8, max_tokens=2000, reasoning_effort="low"
        ) == '{"text":"Ola"}'

    # First call opts into OpenRouter nested reasoning format (never flat reasoning_effort).
    assert captured_calls[0]["extra_body"] == {"reasoning": {"effort": "low"}}
    assert "reasoning_effort" not in captured_calls[0]
    assert captured_calls[0]["max_tokens"] == 2000
    assert "temperature" not in captured_calls[0]

    # Default call leaves reasoning unset, while still omitting temperature for Claude 5.5.
    assert "extra_body" not in captured_calls[1]
    assert "reasoning_effort" not in captured_calls[1]
    assert captured_calls[1]["max_tokens"] == 350
    assert "temperature" not in captured_calls[1]
    assert "temperature" not in captured_calls[2]

    warnings = [rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert "finish_reason=length" in warnings[0]
    assert "max_tokens=2000" in warnings[0]
    assert "response_id=resp-empty-1" in warnings[0]
    assert "model=anthropic/claude-haiku-5.5" in warnings[0]
    assert "finish_reason=unknown" in warnings[1]
    assert "max_tokens=350" in warnings[1]
    assert secret_prompt not in "\n".join(warnings)
    assert "test-key-not-real" not in "\n".join(warnings)


@pytest.mark.parametrize(
    "model",
    [
        "anthropic/claude-haiku-5.5",
        "anthropic/claude-sonnet-5.5",
        "anthropic/claude-opus-5.5",
        "anthropic/claude-haiku-5.5:nitro",
        "anthropic/claude-haiku-5.5-20260901",
        "claude-haiku-5.5",
    ],
)
@pytest.mark.parametrize("temperature", [0.8, 0.7, 1.0])
def test_openrouter_provider_omits_temperature_for_claude_5_5_family(
    monkeypatch, model, temperature
):
    captured_calls = []

    class _FakeCompletions:
        def create(self, **kwargs):
            captured_calls.append(kwargs)
            return types.SimpleNamespace(
                id="resp-ok",
                choices=[
                    types.SimpleNamespace(
                        finish_reason="stop",
                        message=types.SimpleNamespace(content="ok"),
                    )
                ],
            )

    class _FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            self.chat = types.SimpleNamespace(completions=_FakeCompletions())

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FakeOpenAI))

    provider = llm_providers.OpenRouterProvider(model=model)
    assert provider.get_response("hello", temperature=temperature, max_tokens=200) == "ok"
    assert len(captured_calls) == 1
    assert "temperature" not in captured_calls[0]


@pytest.mark.parametrize(
    "model",
    [
        "z-ai/glm-5",
        "anthropic/claude-haiku-4.5",
        "anthropic/claude-sonnet-4-5-20250929",
        "openai/gpt-5.5",
    ],
)
def test_openrouter_provider_preserves_temperature_for_other_models(monkeypatch, model):
    captured_calls = []

    class _FakeCompletions:
        def create(self, **kwargs):
            captured_calls.append(kwargs)
            return types.SimpleNamespace(
                id="resp-ok",
                choices=[
                    types.SimpleNamespace(
                        finish_reason="stop",
                        message=types.SimpleNamespace(content="ok"),
                    )
                ],
            )

    class _FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            self.chat = types.SimpleNamespace(completions=_FakeCompletions())

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FakeOpenAI))

    provider = llm_providers.OpenRouterProvider(model=model)
    assert provider.get_response("hello", temperature=0.8, max_tokens=200) == "ok"
    assert len(captured_calls) == 1
    assert captured_calls[0]["temperature"] == 0.8


def test_send_to_xai_and_get_llm_response_only_forward_reasoning_effort_when_set(
    monkeypatch,
):
    # Isolate from earlier test modules (e.g. test_expressive_handlers.py) that
    # overwrite sys.modules["llm_providers"].get_llm_response without restoring it.
    spec = importlib.util.spec_from_file_location(
        "_llm_providers_fresh_for_test", llm_providers.__file__
    )
    fresh_llm = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(fresh_llm)
    monkeypatch.setitem(sys.modules, "llm_providers", fresh_llm)

    received = []

    class _LegacyThreeArgProvider:
        def get_response(self, prompt, temperature=0.7, max_tokens=2000):
            received.append((prompt, temperature, max_tokens))
            return "ok"

        def get_model_name(self):
            return "legacy"

    monkeypatch.setattr(fresh_llm, "_provider_instance", _LegacyThreeArgProvider())
    assert core_utils.send_to_xai(prompt="hi", temperature=0.5, max_tokens=100) == "ok"
    assert received == [("hi", 0.5, 100)]

    forwarded = []

    class _ReasoningProvider:
        def get_response(self, prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
            forwarded.append((prompt, temperature, max_tokens, reasoning_effort))
            return "ok-low"

        def get_model_name(self):
            return "reasoning"

    monkeypatch.setattr(fresh_llm, "_provider_instance", _ReasoningProvider())
    assert (
        core_utils.send_to_xai(
            prompt="hi", temperature=0.8, max_tokens=2000, reasoning_effort="low"
        )
        == "ok-low"
    )
    assert forwarded == [("hi", 0.8, 2000, "low")]


@pytest.mark.parametrize("raw_response", [None, "", "   ", '{"text": "   "}'])
def test_proactive_message_uses_low_reasoning_headroom_and_logs_empty_reason(
    monkeypatch, caplog, raw_response
):
    captured = {}
    system = object.__new__(proactive.ProactiveAdvancedSystem)
    system.cooldown_hours = 6
    system._refresh_runtime_settings = lambda: None
    system._is_in_relational_cooldown = lambda *args, **kwargs: False
    system._get_rich_conversation_context = lambda *args, **kwargs: "SECRET_CONTEXT_MARKER"
    system._get_previous_proactive_messages = lambda *args, **kwargs: "SECRET_PREV_MARKER"
    system.db = types.SimpleNamespace(conn=None)

    monkeypatch.setattr(
        "core.db.relation_scope.resolve_relation_query_scope",
        lambda *args, **kwargs: None,
    )

    def fake_send(**kwargs):
        captured.update(kwargs)
        return raw_response

    monkeypatch.setattr(proactive, "send_to_xai", fake_send)

    with caplog.at_level(logging.WARNING, logger="jung_proactive_advanced"):
        payload, reason = system.generate_pressure_based_message_with_diagnostics(
            "lucas-v1", "Lucas", {}
        )

    assert payload is None
    assert reason == "empty_message"
    assert captured["max_tokens"] == 2000
    assert captured["reasoning_effort"] == "low"
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "reason=empty_message" in log_text
    assert "SECRET_CONTEXT_MARKER" not in log_text
    assert "SECRET_PREV_MARKER" not in log_text


def test_will_pulse_logs_proactive_empty_message_and_replay_reason(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    _seed_jung_v1_high_pressure(db)
    monkeypatch.setattr(
        WillPressureEngine,
        "recalculate_pressure",
        lambda self, **kwargs: self._get_or_create_state(
            user_id=kwargs["user_id"],
            cycle_id=CYCLE,
            relation_id=kwargs.get("relation_id"),
            agent_instance=kwargs.get("agent_instance"),
            scope_kind=kwargs.get("scope_kind"),
        ),
    )

    class _EmptyProactive:
        def generate_pressure_based_message_with_diagnostics(self, **kwargs):
            return None, "empty_message"

    with caplog.at_level(logging.INFO, logger="engines.will_pulse_scheduler_instances"):
        first = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _db, _inst: _EmptyProactive(),
        )
        second = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _db, _inst: _EmptyProactive(),
        )

    assert first[0]["status"] == "failed"
    assert first[0]["reason"] == "proactive_empty_message"
    assert second[0]["status"] == "expression_reused"
    assert second[0]["reason"] == "proactive_empty_message"

    logs = [rec.getMessage() for rec in caplog.records if "WILL PULSE instance=jung_v1" in rec.getMessage()]
    assert len(logs) == 2
    assert "status=failed" in logs[0] and "reason=proactive_empty_message" in logs[0]
    assert "status=expression_reused" in logs[1] and "reason=proactive_empty_message" in logs[1]


def test_will_pulse_logs_executor_error_type_without_leaking_exception_text(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    _seed_jung_v1_high_pressure(db)
    sentinel = "SUPER_SECRET_TRACE_MESSAGE_42"
    monkeypatch.setattr(
        WillPressureEngine,
        "recalculate_pressure",
        lambda self, **kwargs: self._get_or_create_state(
            user_id=kwargs["user_id"],
            cycle_id=CYCLE,
            relation_id=kwargs.get("relation_id"),
            agent_instance=kwargs.get("agent_instance"),
            scope_kind=kwargs.get("scope_kind"),
        ),
    )

    class _BoomProactive:
        def generate_pressure_based_message_with_diagnostics(self, **kwargs):
            raise RuntimeError(sentinel)

    with caplog.at_level(logging.INFO):
        outcomes = sync_scheduled_will_pulses(
            db,
            master_enabled_fn=lambda: True,
            proactive_system_factory=lambda _db, _inst: _BoomProactive(),
        )

    assert outcomes[0]["status"] == "failed"
    assert outcomes[0]["reason"] == "executor_error:RuntimeError"

    # Persisted receipt code stays in the strict evidence allowlist.
    receipt = db.conn.execute(
        "SELECT result_code FROM will_expression_receipts ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert receipt[0] == "executor_error"
    assert receipt[0] in _FAILED_RECEIPT_CODES

    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "error_type=RuntimeError" in log_text
    assert "reason=executor_error:RuntimeError" in log_text
    assert sentinel not in log_text
    assert "Will expression capability execution failed" in log_text


def test_proactive_generation_exception_logs_only_error_type(monkeypatch, caplog):
    sentinel = "SENSITIVE_API_BODY_TEXT"
    system = object.__new__(proactive.ProactiveAdvancedSystem)
    system.cooldown_hours = 6
    system._refresh_runtime_settings = lambda: None
    system._is_in_relational_cooldown = lambda *args, **kwargs: False
    system._get_rich_conversation_context = lambda *args, **kwargs: "ctx"
    system._get_previous_proactive_messages = lambda *args, **kwargs: "prev"
    system.db = types.SimpleNamespace(conn=None)

    monkeypatch.setattr(
        "core.db.relation_scope.resolve_relation_query_scope",
        lambda *args, **kwargs: None,
    )

    def boom(**kwargs):
        raise ValueError(sentinel)

    monkeypatch.setattr(proactive, "send_to_xai", boom)

    with caplog.at_level(logging.WARNING, logger="jung_proactive_advanced"):
        payload, reason = system.generate_pressure_based_message_with_diagnostics(
            "lucas-v1", "Lucas", {}
        )

    assert payload is None
    assert reason == "generation_error"
    log_text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "reason=generation_error" in log_text
    assert "error_type=ValueError" in log_text
    assert sentinel not in log_text
