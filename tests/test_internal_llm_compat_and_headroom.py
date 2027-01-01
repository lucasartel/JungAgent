"""Regression tests for AnthropicCompatWrapper Claude 5.5 compat, OpenRouter diagnostics, and token headroom."""
from __future__ import annotations

import logging
import sys
import types

import pytest

for _name, _client in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
    if not hasattr(sys.modules.get(_name), _client):
        _stub = types.ModuleType(_name)
        setattr(_stub, _client, object)
        sys.modules[_name] = _stub

import dream_engine
import llm_providers
from engines.fallback_diagnostics import (
    FallbackRetryPolicy,
    REASON_TRUNCATED_RESPONSE,
    execute_with_bounded_retry,
    parse_and_classify_json_response,
)
from jung_rumination import RuminationEngine


def _make_fake_client(responses):
    captured = []
    it = iter(responses)

    class _Completions:
        def create(self, **kwargs):
            captured.append(kwargs)
            return next(it)

    client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=_Completions())
    )
    return client, captured


def _make_resp(
    *,
    content,
    finish_reason="stop",
    resp_id="resp-1",
    usage=None,
    reasoning=None,
):
    return types.SimpleNamespace(
        id=resp_id,
        usage=usage,
        choices=[
            types.SimpleNamespace(
                finish_reason=finish_reason,
                message=types.SimpleNamespace(content=content, reasoning=reasoning),
            )
        ],
    )


@pytest.mark.parametrize(
    "model",
    [
        "anthropic/claude-haiku-5.5",
        "anthropic/claude-sonnet-5.5",
        "anthropic/claude-opus-5.5",
        "anthropic/claude-haiku-5.5:nitro",
    ],
)
def test_anthropic_compat_wrapper_omits_temperature_for_claude_5_5(model):
    resp = _make_resp(content="ok", finish_reason="stop")
    client, captured = _make_fake_client([resp])
    wrapper = llm_providers.AnthropicCompatWrapper(client, model=model)

    out = wrapper.messages.create(
        model="ignored-model",
        max_tokens=1200,
        temperature=0.8,
        system="sys",
        messages=[{"role": "user", "content": "hi"}],
    )

    assert out.content[0].text == "ok"
    assert len(captured) == 1
    assert captured[0]["model"] == model
    assert "temperature" not in captured[0]


@pytest.mark.parametrize(
    "model",
    [
        "z-ai/glm-5",
        "deepseek/deepseek-v4-flash-0731",
        "anthropic/claude-haiku-4.5",
        "openai/gpt-4o-mini",
    ],
)
def test_anthropic_compat_wrapper_preserves_temperature_for_other_models(model):
    resp = _make_resp(content="ok", finish_reason="stop")
    client, captured = _make_fake_client([resp])
    wrapper = llm_providers.AnthropicCompatWrapper(client, model=model)

    wrapper.messages.create(
        max_tokens=1200,
        temperature=0.25,
        messages=[{"role": "user", "content": "hi"}],
    )

    assert captured[0]["temperature"] == 0.25


def test_anthropic_compat_wrapper_logs_empty_and_truncated_usage_without_content(caplog):
    secret_prompt = "INTIMATE_USER_PROMPT_XYZ"
    secret_system = "INTIMATE_SYSTEM_XYZ"
    secret_reasoning = "HIDDEN_REASONING_TRACE_XYZ"
    secret_partial = '{"dream_narrative": "INTIMATE_PARTIAL_DREAM_XYZ'

    usage_empty = types.SimpleNamespace(
        prompt_tokens=111,
        completion_tokens=220,
        total_tokens=331,
        completion_tokens_details=types.SimpleNamespace(reasoning_tokens=220),
    )
    usage_trunc = {
        "prompt_tokens": 200,
        "completion_tokens": 800,
        "total_tokens": 1000,
        "completion_tokens_details": {"reasoning_tokens": 640},
    }

    client, _ = _make_fake_client([
        _make_resp(
            content="",
            finish_reason="length",
            resp_id="resp-empty-dream",
            usage=usage_empty,
            reasoning=secret_reasoning,
        ),
        _make_resp(
            content=secret_partial,
            finish_reason="length",
            resp_id="resp-trunc-dream",
            usage=usage_trunc,
            reasoning=secret_reasoning,
        ),
        _make_resp(
            content="normal complete text",
            finish_reason="stop",
            resp_id="resp-ok-dream",
        ),
    ])
    wrapper = llm_providers.AnthropicCompatWrapper(client, model="deepseek/deepseek-v4-flash-0731")

    with caplog.at_level(logging.WARNING, logger="llm_providers"):
        wrapper.messages.create(
            max_tokens=220,
            temperature=0.25,
            system=secret_system,
            messages=[{"role": "user", "content": secret_prompt}],
        )
        wrapper.messages.create(
            max_tokens=800,
            temperature=0.8,
            messages=[{"role": "user", "content": secret_prompt}],
        )
        wrapper.messages.create(
            max_tokens=800,
            temperature=0.8,
            messages=[{"role": "user", "content": secret_prompt}],
        )

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert "empty content" in warnings[0]
    assert "finish_reason=length" in warnings[0]
    assert "prompt_tokens=111" in warnings[0]
    assert "completion_tokens=220" in warnings[0]
    assert "reasoning_tokens=220" in warnings[0]
    assert "total_tokens=331" in warnings[0]
    assert "response_id=resp-empty-dream" in warnings[0]

    assert "truncated response" in warnings[1]
    assert "finish_reason=length" in warnings[1]
    assert "prompt_tokens=200" in warnings[1]
    assert "completion_tokens=800" in warnings[1]
    assert "reasoning_tokens=640" in warnings[1]
    assert "total_tokens=1000" in warnings[1]
    assert "response_id=resp-trunc-dream" in warnings[1]

    joined = "\n".join(warnings)
    for secret in (secret_prompt, secret_system, secret_reasoning, secret_partial):
        assert secret not in joined


def test_openrouter_provider_logs_truncated_response_with_usage(monkeypatch, caplog):
    secret_prompt = "PRIVATE_WILL_PROMPT_999"
    secret_partial = '{"saber_score": 0.5, "daily_text": "PRIVATE_WILL_TEXT_999'

    usage = types.SimpleNamespace(
        prompt_tokens=300,
        completion_tokens=700,
        total_tokens=1000,
        completion_tokens_details=types.SimpleNamespace(reasoning_tokens=512),
    )
    fake_client, _ = _make_fake_client([
        _make_resp(
            content=secret_partial,
            finish_reason="length",
            resp_id="resp-trunc-will",
            usage=usage,
        )
    ])

    class _FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            self.chat = fake_client.chat

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_FakeOpenAI))

    provider = llm_providers.OpenRouterProvider(model="anthropic/claude-haiku-5.5")
    with caplog.at_level(logging.WARNING, logger="llm_providers"):
        out = provider.get_response(secret_prompt, temperature=0.45, max_tokens=700)

    assert out == secret_partial
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "llm_providers"
    ]
    assert len(warnings) == 1
    assert "truncated response" in warnings[0]
    assert "finish_reason=length" in warnings[0]
    assert "max_tokens=700" in warnings[0]
    assert "reasoning_tokens=512" in warnings[0]
    assert "completion_tokens=700" in warnings[0]
    assert secret_prompt not in warnings[0]
    assert secret_partial not in warnings[0]


def test_execute_with_bounded_retry_applies_reasoning_headroom_floor():
    seen_tokens = []

    def always_truncated(prompt, temperature=0.45, max_tokens=700):
        seen_tokens.append(max_tokens)
        return '{"dominant_form": "cut'

    data, diag = execute_with_bounded_retry(
        component="will_engine:will",
        base_prompt="prompt",
        temperature=0.45,
        max_tokens=700,
        llm_Point=always_truncated,
        validator=lambda raw: parse_and_classify_json_response(
            raw, required_non_empty_keys=("dominant_form",)
        ),
    )

    assert data is None
    assert diag["fallback_reason"] == REASON_TRUNCATED_RESPONSE
    assert seen_tokens == [2400, 4200]
    assert diag["attempts"][0]["max_tokens"] == 2400
    assert diag["attempts"][1]["max_tokens"] == 4200

    # Higher explicit max_tokens must not be shrunk on retry.
    seen_high = []

    def ok_high(prompt, temperature=0.2, max_tokens=3000):
        seen_high.append(max_tokens)
        if len(seen_high) == 1:
            return '{"dominant_form": "cut'
        return '{"dominant_form": "ok"}'

    policy = FallbackRetryPolicy()
    data2, diag2 = execute_with_bounded_retry(
        component="test_high",
        base_prompt="prompt",
        temperature=0.2,
        max_tokens=3000,
        llm_Point=ok_high,
        validator=lambda raw: parse_and_classify_json_response(
            raw, required_non_empty_keys=("dominant_form",)
        ),
        policy=policy,
    )
    assert data2 == {"dominant_form": "ok"}
    assert seen_high == [3000, 4800]
    assert diag2["recovered_on_retry"] is True


def test_dream_engine_uses_expanded_max_tokens_and_safe_fallback_kwargs(monkeypatch, caplog):
    seen_calls = []

    engine = object.__new__(dream_engine.DreamEngine)
    engine.agent_instance = "jung_v1"
    engine.text_fallback_model = "anthropic/claude-haiku-5.5"
    engine.model = "anthropic/claude-haiku-5.5"
    engine.llm = None
    engine.db = types.SimpleNamespace(
        update_dream_with_insight=lambda *a, **kw: None,
        save_dream=lambda *a, **kw: None,
    )

    def fake_generate(prompt, *, max_tokens, temperature, purpose):
        seen_calls.append((purpose, max_tokens))
        return ""

    engine._generate_llm_text = fake_generate
    engine._extract_dream_insight(1, "u1", "Um sonho simbolico.", "tema")
    assert seen_calls == [("extracao_de_residuo_onirico", 2400)]

    # Verify dream generation call budget (stops right after empty payload).
    seen_calls.clear()
    engine.llm = object()
    engine._get_recent_fragment_material = lambda *a, **kw: ("mem", ["ref-1"], "rel-1")
    engine._get_agent_identity = lambda *a, **kw: "id"
    engine._get_latest_will_residue = lambda *a, **kw: "will"
    engine._select_dream_motif = lambda: "espelho"
    engine._build_regulatory_dream_prompt = lambda **kw: "prompt"
    assert engine.generate_dream("u1", relation_id="rel-1") is False
    assert seen_calls == [("geracao_do_sonho", 4500)]

    # Fallback OpenRouter call omits temperature for Claude 5.5 and logs usage anomaly safely.
    secret_prompt = "PRIVATE_FALLBACK_DREAM_PROMPT"
    fake_client, captured = _make_fake_client([
        _make_resp(
            content="",
            finish_reason="length",
            resp_id="resp-dream-fb",
            usage=types.SimpleNamespace(
                prompt_tokens=90,
                completion_tokens=200,
                total_tokens=290,
                completion_tokens_details=types.SimpleNamespace(reasoning_tokens=200),
            ),
        )
    ])

    class _FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            self.chat = fake_client.chat

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setattr(dream_engine, "OpenAI", _FakeOpenAI)
    with caplog.at_level(logging.WARNING, logger="llm_providers"):
        assert engine._call_openrouter_text_fallback(
            secret_prompt, max_tokens=200, temperature=0.8
        ) == ""

    assert "temperature" not in captured[0]
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == "llm_providers"
    ]
    assert len(warnings) == 1
    assert "reasoning_tokens=200" in warnings[0]
    assert secret_prompt not in warnings[0]


def test_rumination_novelty_validation_uses_expanded_max_tokens(monkeypatch):
    seen = []

    class _FakeConn:
        def execute(self, *args, **kwargs):
            return []  # retention schema/correction reads: nothing withheld

    class _FakeProvider:
        def get_response(self, prompt, temperature=0.3, max_tokens=300):
            seen.append((temperature, max_tokens))
            return '{"novelty_score": 0.9}'

    monkeypatch.setattr(llm_providers, "create_llm_provider", lambda *_a, **_kw: _FakeProvider())
    # A selecao dos insights comparados (A3) e coberta em tests/test_a3_*.
    monkeypatch.setattr(
        "engines.rumination_novelty_inputs.previous_insights",
        lambda *a, **kw: (["Insight anterior sobre limites."], [], set()),
    )
    engine = object.__new__(RuminationEngine)
    engine.db = types.SimpleNamespace(conn=_FakeConn())
    engine._parse_json_response = lambda raw: {"novelty_score": 0.9}
    monkeypatch.setattr(
        "core.db.relation_scope.resolve_relation_query_scope",
        lambda *a, **kw: types.SimpleNamespace(allowed=True, relation_id="rel-1", denied=None),
    )
    monkeypatch.setattr(
        "core.db.relation_scope.personal_scope_clause",
        lambda *a, **kw: ("", ()),
    )

    assert engine._validate_novelty("Novo insight simbolico.", "u1", relation_id="rel-1") is True
    assert seen == [(0.3, 3600)]
