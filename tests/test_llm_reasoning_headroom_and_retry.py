"""Offline regression tests for expanded reasoning token headroom, low reasoning effort,
and bounded empty-content retry across will, meta, rumination, dream, and development."""
from __future__ import annotations

import ast
import importlib
import sys
import types
from pathlib import Path

import pytest

# Stub openai before importing project modules that touch it at module load time.
if "openai" not in sys.modules:
    _oai = types.SimpleNamespace(OpenAI=object)
    sys.modules["openai"] = _oai
elif not hasattr(sys.modules["openai"], "OpenAI"):
    sys.modules["openai"].OpenAI = object

import agent_development
import dream_engine
import jung_rumination
import llm_providers
from engines.fallback_diagnostics import (
    DEFAULT_RETRY_POLICY,
    REASON_EMPTY_RESPONSE,
    execute_with_bounded_retry,
    parse_and_classify_json_response,
)


def _make_completion(content, *, finish_reason="stop", resp_id="r-1"):
    return types.SimpleNamespace(
        id=resp_id,
        usage=None,
        choices=[
            types.SimpleNamespace(
                finish_reason=finish_reason,
                message=types.SimpleNamespace(content=content),
            )
        ],
    )


def test_expanded_retry_max_tokens_helper():
    assert llm_providers.expanded_retry_max_tokens(1000, ceiling=6000) == 2500
    assert llm_providers.expanded_retry_max_tokens(2400, ceiling=8000) == 4800
    assert llm_providers.expanded_retry_max_tokens(4500, ceiling=8000) == 8000
    # Never shrinks an already-larger explicit budget.
    assert llm_providers.expanded_retry_max_tokens(9000, ceiling=8000) == 9000


def test_compat_wrapper_forwards_reasoning_effort_as_nested_extra_body():
    captured = []

    class _FakeCompletions:
        def create(self, **kwargs):
            captured.append(kwargs)
            return _make_completion("ok")

    fake_client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=_FakeCompletions())
    )
    wrapper = llm_providers.AnthropicCompatWrapper(
        fake_client, model="anthropic/claude-haiku-5.5"
    )
    resp = wrapper.messages.create(
        model="ignored",
        max_tokens=4500,
        temperature=0.8,
        messages=[{"role": "user", "content": "hi"}],
        reasoning_effort="low",
    )
    assert resp.content[0].text == "ok"
    assert len(captured) == 1
    assert captured[0]["max_tokens"] == 4500
    assert "temperature" not in captured[0]
    assert "reasoning_effort" not in captured[0]
    assert captured[0]["extra_body"] == {"reasoning": {"effort": "low"}}


def test_execute_with_bounded_retry_forwards_reasoning_and_recovers_from_empty():
    assert DEFAULT_RETRY_POLICY.policy_version == "r3b_retry_v3"
    assert DEFAULT_RETRY_POLICY.min_attempt_max_tokens == 2400
    assert DEFAULT_RETRY_POLICY.max_tokens_ceiling == 4800

    calls = []

    def flaky_empty(prompt, temperature=0.45, max_tokens=2400, reasoning_effort=None):
        calls.append({"max_tokens": max_tokens, "reasoning_effort": reasoning_effort})
        if len(calls) == 1:
            return "   "
        return '{"ok": true}'

    data, diag = execute_with_bounded_retry(
        component="will_engine:will",
        base_prompt="test",
        temperature=0.45,
        max_tokens=700,
        llm_Point=flaky_empty,
        validator=lambda raw: parse_and_classify_json_response(
            raw, required_non_empty_keys=("ok",)
        ),
        reasoning_effort="low",
    )
    assert data == {"ok": True}
    assert calls == [
        {"max_tokens": 2400, "reasoning_effort": "low"},
        {"max_tokens": 4200, "reasoning_effort": "low"},
    ]
    assert diag["recovered_on_retry"] is True
    assert diag["retry_trigger_reason"] == REASON_EMPTY_RESPONSE
    assert diag["reasoning_effort"] == "low"

    # Legacy 3-arg callable without reasoning_effort still works.
    legacy_calls = []

    def legacy_fn(prompt, temperature=0.45, max_tokens=700):
        legacy_calls.append(max_tokens)
        return '{"ok": true}'

    data_legacy, _ = execute_with_bounded_retry(
        component="legacy",
        base_prompt="test",
        temperature=0.45,
        max_tokens=700,
        llm_Point=legacy_fn,
        validator=lambda raw: parse_and_classify_json_response(
            raw, required_non_empty_keys=("ok",)
        ),
        reasoning_effort="low",
    )
    assert data_legacy == {"ok": True}
    assert legacy_calls == [2400]


def test_rumination_helper_passes_low_reasoning_and_retries_on_empty():
    calls = []

    class _Provider:
        def get_response(self, prompt, temperature=0.3, max_tokens=3000, reasoning_effort=None):
            calls.append(
                {
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "reasoning_effort": reasoning_effort,
                }
            )
            if len(calls) == 1:
                return ""
            return '{"fragments": []}'

    out = jung_rumination._call_rumination_llm(
        _Provider(), "prompt", temperature=0.3, max_tokens=3000
    )
    assert out == '{"fragments": []}'
    assert calls == [
        {"temperature": 0.3, "max_tokens": 3000, "reasoning_effort": "low"},
        {"temperature": 0.3, "max_tokens": 6000, "reasoning_effort": "low"},
    ]

    # Verify all 4 rumination call sites use >= 3x budgets via helper.
    src = (Path(__file__).resolve().parents[1] / "jung_rumination.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    budgets = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_call_rumination_llm":
            for kw in node.keywords:
                if kw.arg == "max_tokens" and isinstance(kw.value, ast.Constant):
                    budgets.append(kw.value.value)
    assert sorted(budgets) == [2400, 3000, 3600, 4500]


def test_dream_engine_retries_internal_empty_before_openrouter_fallback(monkeypatch):
    internal_calls = []
    fallback_calls = []

    class _FakeCompletions:
        def create(self, **kwargs):
            internal_calls.append(kwargs)
            if len(internal_calls) == 1:
                return _make_completion("", finish_reason="length", resp_id="d-1")
            return _make_completion('{"dream_narrative": "Sonho completo"}', resp_id="d-2")

    wrapper = llm_providers.AnthropicCompatWrapper(
        types.SimpleNamespace(chat=types.SimpleNamespace(completions=_FakeCompletions())),
        model="anthropic/claude-haiku-5.5",
    )

    engine = object.__new__(dream_engine.DreamEngine)
    engine.agent_instance = "jung_v1"
    engine.model = "anthropic/claude-haiku-5.5"
    engine.text_fallback_model = "anthropic/claude-haiku-5.5"
    engine.llm = wrapper
    engine._call_openrouter_text_fallback = lambda *a, **kw: fallback_calls.append(kw) or "fb"

    text = engine._generate_llm_text(
        "prompt", max_tokens=4500, temperature=0.8, purpose="geracao_do_sonho"
    )
    assert text == '{"dream_narrative": "Sonho completo"}'
    assert fallback_calls == []
    assert [c["max_tokens"] for c in internal_calls] == [4500, 8000]
    assert all(c["extra_body"] == {"reasoning": {"effort": "low"}} for c in internal_calls)
    assert all("temperature" not in c for c in internal_calls)

    # When internal retry also stays empty, fallback receives expanded budget + reasoning low.
    or_captured = []

    class _FakeOpenAI:
        def __init__(self, base_url=None, api_key=None):
            def _create(**kwargs):
                or_captured.append(kwargs)
                return _make_completion("fallback text", resp_id="fb-1")

            self.chat = types.SimpleNamespace(
                completions=types.SimpleNamespace(create=_create)
            )

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setattr(dream_engine, "OpenAI", _FakeOpenAI)
    engine2 = object.__new__(dream_engine.DreamEngine)
    engine2.agent_instance = "jung_v1"
    engine2.model = "anthropic/claude-haiku-5.5"
    engine2.text_fallback_model = "anthropic/claude-haiku-5.5"
    engine2.llm = wrapper
    engine2._call_internal_llm = lambda *a, **kw: ""
    fb_out = engine2._generate_llm_text(
        "prompt", max_tokens=2400, temperature=0.25, purpose="extracao_de_residuo_onirico"
    )
    assert fb_out == "fallback text"
    assert len(or_captured) == 1
    assert or_captured[0]["max_tokens"] == 4800
    assert or_captured[0]["extra_body"] == {"reasoning": {"effort": "low"}}
    assert "temperature" not in or_captured[0]


def test_agent_development_passes_low_reasoning_and_retries_empty(monkeypatch):
    calls = []

    def fake_llm(prompt, temperature=0.15, max_tokens=3600, reasoning_effort=None):
        calls.append(
            {
                "temperature": temperature,
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        if len(calls) == 1:
            return "   "
        return '{"recommended_phase": 2, "confidence": 0.8, "rationale": "ok", "evidence_sources": ["loop#1"]}'

    monkeypatch.setattr(llm_providers, "get_llm_response", fake_llm)
    evaluator = object.__new__(agent_development.NarrativeDevelopmentEvaluator)
    evidence = {
        "kind_counts": {"loop_phase": 1},
        "source_ids": ["loop#1"],
        "events": [{"source_id": "loop#1", "kind": "loop_phase", "summary": "s"}],
        "profile_excerpt": "perfil",
    }
    parsed = evaluator._evaluate_with_llm(1, evidence)
    assert parsed["recommended_phase"] == 2
    assert calls == [
        {"temperature": 0.15, "max_tokens": 3600, "reasoning_effort": "low"},
        {"temperature": 0.15, "max_tokens": 6000, "reasoning_effort": "low"},
    ]
