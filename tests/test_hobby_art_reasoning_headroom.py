"""Regression tests for HobbyArtEngine reasoning token headroom."""
from __future__ import annotations

import types

import hobby_art_engine as hae
from hobby_art_engine import HobbyArtEngine


def _make_engine() -> HobbyArtEngine:
    return HobbyArtEngine(types.SimpleNamespace(conn=None, agent_instance="jung_v1"))


def test_compose_textual_art_payload_uses_safe_headroom_and_low_reasoning(monkeypatch):
    captured = []

    def _fake_llm(prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
        captured.append(
            {
                "temperature": temperature,
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        return '{"title": "Forma breve", "summary": "Um gesto textual direto."}'

    monkeypatch.setattr(hae, "get_llm_response", _fake_llm)

    payload = _make_engine()._compose_textual_art_payload({"cycle_id": "2026-12-23"})

    assert payload == {
        "title": "Forma breve",
        "summary": "Um gesto textual direto.",
    }
    assert captured == [
        {"temperature": 0.7, "max_tokens": 1800, "reasoning_effort": "low"}
    ]


def test_compose_textual_art_payload_fallback_when_llm_returns_empty(monkeypatch):
    monkeypatch.setattr(hae, "get_llm_response", lambda *args, **kwargs: "")

    payload = _make_engine()._compose_textual_art_payload({"cycle_id": "2026-12-23"})

    assert payload == {
        "title": "Gesto Textual do Ciclo",
        "summary": "O ciclo pede uma pausa breve para ganhar forma em palavras.",
    }


def test_compose_art_payload_uses_safe_headroom_and_low_reasoning(monkeypatch):
    captured = []

    def _fake_llm(prompt, temperature=0.7, max_tokens=2000, reasoning_effort=None):
        captured.append(
            {
                "temperature": temperature,
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        return '{"title": "Gesto Pictorico", "summary": "Sintese.", "image_prompt": "Luz difusa."}'

    monkeypatch.setattr(hae, "get_llm_response", _fake_llm)

    payload = _make_engine()._compose_art_payload({"cycle_id": "2026-12-23"})

    assert payload["title"] == "Gesto Pictorico"
    assert payload["summary"] == "Sintese."
    assert "Luz difusa." in payload["image_prompt"]
    assert captured == [
        {"temperature": 0.7, "max_tokens": 1800, "reasoning_effort": "low"}
    ]
