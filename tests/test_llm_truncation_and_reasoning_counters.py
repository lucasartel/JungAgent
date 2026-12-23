"""Offline tests for Passo 3: per-module truncation/empty counters and reasoning_effort wiring."""
from __future__ import annotations

import logging
import sys
import types

for _name, _client in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
    if not hasattr(sys.modules.get(_name), _client):
        _stub = types.ModuleType(_name)
        setattr(_stub, _client, object)
        sys.modules[_name] = _stub

import agent_diary
import agent_identity_extractor
import llm_providers
import will_pressure
import world_consciousness


def _make_resp(content, *, finish_reason="stop", resp_id="resp-test", usage=None):
    return types.SimpleNamespace(
        id=resp_id,
        usage=usage,
        choices=[
            types.SimpleNamespace(
                finish_reason=finish_reason,
                message=types.SimpleNamespace(content=content),
            )
        ],
    )


def test_anomaly_counters_track_empty_and_truncated_by_module_without_content(
    monkeypatch, caplog
):
    llm_providers.reset_llm_anomaly_counts()
    secret_prompt = "SECRET_PROMPT_DO_NOT_LOG_123"
    secret_text = "SECRET_RESPONSE_DO_NOT_LOG_456"

    responses = iter(
        [
            _make_resp(
                "",
                finish_reason="length",
                resp_id="r1",
                usage=types.SimpleNamespace(
                    prompt_tokens=100,
                    completion_tokens=700,
                    total_tokens=800,
                    completion_tokens_details=types.SimpleNamespace(
                        reasoning_tokens=700
                    ),
                ),
            ),
            _make_resp(
                secret_text,
                finish_reason="length",
                resp_id="r2",
                usage=types.SimpleNamespace(
                    prompt_tokens=100,
                    completion_tokens=1500,
                    total_tokens=1600,
                    completion_tokens_details=types.SimpleNamespace(
                        reasoning_tokens=900
                    ),
                ),
            ),
            _make_resp("ok", finish_reason="stop", resp_id="r3"),
        ]
    )

    class _FakeCompletions:
        def create(self, **kwargs):
            return next(responses)

    class _FakeClient:
        chat = types.SimpleNamespace(completions=_FakeCompletions())

    wrapper = llm_providers.AnthropicCompatWrapper(
        _FakeClient(), model="anthropic/claude-haiku-5.5"
    )
    with caplog.at_level(logging.WARNING, logger="llm_providers"):
        wrapper.messages.create(
            max_tokens=700,
            messages=[{"role": "user", "content": secret_prompt}],
            reasoning_effort="low",
        )
        wrapper.messages.create(
            max_tokens=1500,
            messages=[{"role": "user", "content": secret_prompt}],
        )
        wrapper.messages.create(
            max_tokens=2000,
            messages=[{"role": "user", "content": secret_prompt}],
            reasoning_effort="low",
        )

    counts = llm_providers.get_llm_anomaly_counts()
    bucket = counts[__name__]
    assert bucket == {"empty": 1, "truncated": 2, "total": 2}

    warnings = "\n".join(
        rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING
    )
    assert f"module={__name__}" in warnings
    assert "reasoning_effort=low" in warnings
    assert "reasoning_effort=unset" in warnings
    assert "module_empty_count=1" in warnings
    assert "module_truncated_count=2" in warnings
    assert secret_prompt not in warnings
    assert secret_text not in warnings


def test_priority_modules_send_low_reasoning_effort_and_safe_headroom(monkeypatch):
    captured = []

    def fake_get_llm_response(prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
        captured.append(
            {
                "max_tokens": max_tokens,
                "temperature": temperature,
                "reasoning_effort": reasoning_effort,
            }
        )
        return '{"zeitgeist":"ok","mean_of_truth":"ok","admin_summary":"ok","prompt_summary":"ok","winning_will":"saber","reason":"ok"}'

    # world_consciousness._llm_enrich_lucidity (hourly ~:47 caller)
    monkeypatch.setattr(llm_providers, "get_llm_response", fake_get_llm_response)
    fetcher = object.__new__(world_consciousness.WorldConsciousnessFetcher)
    enriched = fetcher._llm_enrich_lucidity(
        {
            "atmosphere": "calm",
            "dominant_tensions": [],
            "confidence_overall": 0.5,
            "consensus_map": {},
            "divergence_map": {},
            "continuity_note": "",
            "area_panels": {},
        }
    )
    assert enriched["zeitgeist"] == "ok"
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 2000

    # will_pressure._choose_winning_will (pulse arbitration)
    monkeypatch.setattr(will_pressure, "get_llm_response", fake_get_llm_response)
    wp = object.__new__(will_pressure.WillPressureEngine)
    wp.threshold = 50.0
    wp._truncate = lambda value, _limit: value
    winner, _reason = wp._choose_winning_will(
        pressure_state={
            "saber_pressure": 70.0,
            "relacionar_pressure": 65.0,
            "expressar_pressure": 10.0,
            "dominant_pressure": "saber",
        },
        will_state={"dominant_will": "saber"},
    )
    assert winner in {"saber", "relacionar"}
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 1600

    # agent_diary._render_llm_profile (1800 -> 2400 with low effort; imports from llm_providers)
    writer = object.__new__(agent_diary.AgentDiaryWriter)
    writer._strip_code_fence = lambda text: text
    writer._generate_llm_profile(
        {
            "window_start": "2026-12-16",
            "window_end": "2026-12-23",
            "cycle_id": "2026-12-23",
            "generated_at": "2026-12-23T00:00:00Z",
            "source_ids": ["loop#1"],
            "events": [
                {
                    "date": "2026-12-22",
                    "kind": "loop_phase",
                    "title": "dream",
                    "summary": "ok",
                    "source": "loop#1",
                }
            ],
        }
    )
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 2400


def test_agent_identity_extractor_forwards_reasoning_effort_when_supported():
    captured = []

    class _CompatMessages:
        def create(
            self,
            model=None,
            max_tokens=2000,
            temperature=0.7,
            messages=None,
            system=None,
            reasoning_effort=None,
        ):
            captured.append({"max_tokens": max_tokens, "reasoning_effort": reasoning_effort})
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(text='{"identities": []}')]
            )

    extractor = object.__new__(agent_identity_extractor.AgentIdentityExtractor)
    extractor.llm = types.SimpleNamespace(messages=_CompatMessages())
    extractor._strip_admin_thought_block = lambda text: text
    extractor._build_extraction_prompt = lambda user_input, agent_response: "extract"
    extractor.extract_from_conversation(
        conversation_id="c1",
        user_id=agent_identity_extractor.ADMIN_USER_ID,
        user_input="u",
        agent_response="a",
    )
    assert captured == [{"max_tokens": 4096, "reasoning_effort": "low"}]


def test_agent_identity_extractor_skips_reasoning_effort_for_legacy_clients():
    captured = []

    class _LegacyMessages:
        def create(self, model=None, max_tokens=2000, temperature=0.7, messages=None):
            captured.append({"max_tokens": max_tokens})
            return types.SimpleNamespace(
                content=[types.SimpleNamespace(text='{"identities": []}')]
            )

    extractor = object.__new__(agent_identity_extractor.AgentIdentityExtractor)
    extractor.llm = types.SimpleNamespace(messages=_LegacyMessages())
    extractor._strip_admin_thought_block = lambda text: text
    extractor._build_extraction_prompt = lambda user_input, agent_response: "extract"
    extractor.extract_from_conversation(
        conversation_id="c2",
        user_id=agent_identity_extractor.ADMIN_USER_ID,
        user_input="u",
        agent_response="a",
    )
    assert captured == [{"max_tokens": 4096}]
