"""Offline tests for Passo 3: per-module truncation/empty counters and reasoning_effort wiring."""
from __future__ import annotations

import importlib
import logging
import sys
import types

import pytest


_STUB_SPECS = (("openai", "OpenAI"), ("anthropic", "Anthropic"))
_STUB_MARKER = "_jungagent_test_stub"


def _import_modules_with_isolated_sdk_stubs():
    """Import modules that reference SDK classes without leaking global sys.modules stubs."""
    saved: dict[str, object] = {}
    try:
        for name, client in _STUB_SPECS:
            existing = sys.modules.get(name)
            if existing is None:
                try:
                    existing = importlib.import_module(name)
                except ImportError:
                    existing = None
            if not hasattr(existing, client):
                saved[name] = sys.modules.get(name)
                stub = types.ModuleType(name)
                setattr(stub, client, object)
                setattr(stub, _STUB_MARKER, True)
                sys.modules[name] = stub

        import agent_diary
        import agent_identity_extractor
        import llm_providers
        import will_pressure
        import world_consciousness

        return types.SimpleNamespace(
            agent_diary=agent_diary,
            agent_identity_extractor=agent_identity_extractor,
            llm_providers=llm_providers,
            will_pressure=will_pressure,
            world_consciousness=world_consciousness,
        )
    finally:
        for name, orig in saved.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig


@pytest.fixture(scope="module")
def target_modules():
    return _import_modules_with_isolated_sdk_stubs()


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


def test_sdk_stubs_are_not_leaked_globally(target_modules):
    assert target_modules.llm_providers is not None
    for name, _client in _STUB_SPECS:
        mod = sys.modules.get(name)
        assert not getattr(mod, _STUB_MARKER, False), f"{name} stub leaked into sys.modules"


def test_anomaly_counters_track_empty_and_truncated_by_module_without_content(
    target_modules, caplog
):
    llm_providers = target_modules.llm_providers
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


def test_priority_modules_send_low_reasoning_effort_and_safe_headroom(
    target_modules, monkeypatch
):
    agent_diary = target_modules.agent_diary
    llm_providers = target_modules.llm_providers
    will_pressure = target_modules.will_pressure
    world_consciousness = target_modules.world_consciousness

    captured = []

    def fake_get_llm_response(prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
        captured.append(
            {
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        return '{"zeitgeist": "ok", "winning_will": "saber", "reason": "ok"}'

    monkeypatch.setattr(llm_providers, "get_llm_response", fake_get_llm_response)

    # world_consciousness._llm_enrich_lucidity (hourly tick)
    monkeypatch.setattr(world_consciousness, "get_llm_response", fake_get_llm_response)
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


def test_world_consciousness_secondary_calls_keep_reasoning_headroom(
    target_modules, monkeypatch
):
    world_consciousness = target_modules.world_consciousness
    captured = []
    responses = iter(
        [
            '{"gap_label": "Lacuna teste", "gap_question": "O que mudou?", "source_origin": "world", "knowledge_kind": "factual", "psychic_motive": "acompanhar ciclo", "target_area": "tecnologia", "target_scope": "mundo", "focus_terms": ["ia"], "source_reason": "relevante"}',
            '{"knowledge_source_decision": "latent_sufficient", "latent_probe_summary": "base clara", "knowledge_findings": "achado curto", "knowledge_seed": "semente curta", "query_terms": ["ia"]}',
            '"Hoje percebi melhor o contorno da pergunta."',
            '{"knowledge_findings": "sintese curta", "knowledge_seed": "semente web", "firecrawl_findings": "resumo web"}',
        ]
    )

    def fake_get_llm_response(prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
        captured.append(
            {
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        return next(responses)

    monkeypatch.setattr(world_consciousness, "get_llm_response", fake_get_llm_response)
    fetcher = object.__new__(world_consciousness.WorldConsciousnessFetcher)

    will_state = {"dominant_will": "saber", "saber_pressure": 80.0}
    gap = fetcher._formulate_knowledge_gap(will_state=will_state, cached_data={})
    assert gap["gap_label"] == "Lacuna teste"
    assert gap["target_area"] == "tecnologia"
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 1600

    probe = fetcher._probe_knowledge_source(
        knowledge_gap=gap, will_state=will_state, cached_data={}
    )
    assert probe["knowledge_source_decision"] == "latent_sufficient"
    assert probe["knowledge_findings"] == "achado curto"
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 1600

    journal = fetcher._build_knowledge_journal_entry(
        knowledge_decision="latent_sufficient",
        knowledge_gap=gap,
        knowledge_probe=probe,
        knowledge_summary="resumo",
    )
    assert journal == "Hoje percebi melhor o contorno da pergunta."
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 1600

    summary = fetcher._summarize_firecrawl_research(
        knowledge_gap=gap,
        firecrawl_result={
            "documents": [
                {
                    "url": "https://example.com/a",
                    "title": "Artigo A",
                    "description": "Resumo",
                    "markdown_excerpt": "Conteudo de teste.",
                }
            ]
        },
        knowledge_probe=probe,
    )
    assert summary["knowledge_findings"] == "sintese curta"
    assert summary["firecrawl_findings"] == "resumo web"
    assert captured[-1]["reasoning_effort"] == "low"
    assert captured[-1]["max_tokens"] >= 1800


def test_agent_identity_extractor_forwards_reasoning_effort_when_supported(target_modules):
    agent_identity_extractor = target_modules.agent_identity_extractor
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


def test_agent_identity_extractor_skips_reasoning_effort_for_legacy_clients(target_modules):
    agent_identity_extractor = target_modules.agent_identity_extractor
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
