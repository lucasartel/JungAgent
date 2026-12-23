"""Regression tests for world-only synthesis text in saber release deliveries."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import will_engine
from will_pressure import WillPressureEngine, _SABER_DELIVERY_MAX_CHARS


def _make_engine(monkeypatch, world_state):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db = SimpleNamespace(
        conn=conn,
        get_user=lambda uid: {"user_id": uid, "user_name": "Admin"},
    )
    engine = WillPressureEngine(db, threshold=51, agent_instance="jung_v1")
    monkeypatch.setattr(will_engine, "load_latest_will_state", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        engine,
        "_world_fetcher",
        lambda agent_instance=None: SimpleNamespace(
            get_world_state=lambda **kwargs: world_state
        ),
    )
    return engine, conn


def test_saber_delivery_includes_world_synthesis_without_llm(monkeypatch):
    world_state = {
        "provenance": {
            "producer": "world_consciousness",
            "private_derived": False,
            "raw_relational_text_used": False,
        },
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "knowledge_journal_entry": (
            "Aprendi que mostras independentes estao aproximando cinema e arquivo historico."
        ),
        "knowledge_findings": (
            "Festivais regionais passaram a combinar acervo digital e debates presenciais."
        ),
        "work_seeds": [
            "Cultura e Entretenimento: produzir leitura sobre memoria audiovisual."
        ],
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        result = engine._execute_saber_release("admin", "2026-12-23")
        text = result["pending_delivery"]["text"]

        assert result["success"] is True
        assert "Area de interesse neste transbordo: Cultura e Entretenimento." in text
        assert "A elaboracao do saber precisou de atualizacao externa do mundo." in text
        assert "Aprendi que mostras independentes estao aproximando cinema e arquivo historico." in text
        assert "Festivais regionais passaram a combinar acervo digital e debates presenciais." in text
        assert len(text) <= _SABER_DELIVERY_MAX_CHARS
    finally:
        conn.close()


def test_saber_delivery_deduplicates_fallback_journal_and_adds_seed(monkeypatch):
    finding = "Pesquisas abertas sobre preservacao digital ganharam tracao na America Latina"
    world_state = {
        "knowledge_source_decision": "latent_sufficient",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "conceitual",
        },
        "knowledge_journal_entry": f"Aprendi neste ciclo: {finding}.",
        "knowledge_findings": finding,
        "work_seeds": ["Mapear iniciativas de preservacao digital de baixo custo"],
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        result = engine._execute_saber_release("admin", "2026-12-23")
        text = result["pending_delivery"]["text"]

        assert text.count(finding) == 1
        assert "A elaboracao do saber foi resolvida sobretudo por aprofundamento interno." in text
        assert "Semente principal: Mapear iniciativas de preservacao digital de baixo custo." in text
        assert len(text) <= _SABER_DELIVERY_MAX_CHARS
    finally:
        conn.close()


def test_saber_delivery_omits_private_origin_fields_and_uses_public_world_panel(monkeypatch):
    private_marker = "CONVERSA_INTIMA_SECRETA_123"
    world_state = {
        "provenance": {
            "producer": "world_consciousness",
            "private_derived": False,
            "raw_relational_text_used": False,
        },
        "knowledge_source_decision": "already_integrated",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "conversation",
            "knowledge_kind": "relacional",
        },
        "knowledge_journal_entry": f"Aprendi sobre {private_marker}.",
        "knowledge_findings": f"Relacao revelou {private_marker}.",
        "work_seeds": [f"Semente derivada de {private_marker}"],
        "area_panels": {
            "cultura": {
                "dominant_reading": "Museus publicos ampliaram programacao gratuita no semestre.",
                "seed_candidates": {
                    "work": ["Cultura e Entretenimento: acompanhar programacao gratuita em museus."]
                },
            }
        },
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        result = engine._execute_saber_release("admin", "2026-12-23")
        text = result["pending_delivery"]["text"]

        assert private_marker not in text
        assert "Area de interesse neste transbordo: Cultura e Entretenimento." in text
        assert "Museus publicos ampliaram programacao gratuita no semestre." in text
        assert "acompanhar programacao gratuita em museus." in text
        assert len(text) <= _SABER_DELIVERY_MAX_CHARS
    finally:
        conn.close()


def test_saber_delivery_respects_900_char_limit_with_oversized_fields(monkeypatch):
    long_journal = "Aprendi que " + ("a leitura publica de ciencias e cultura " * 30)
    long_finding = "Panorama externo indica " + ("expansao de acervos digitais abertos " * 30)
    world_state = {
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "ciencia",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "knowledge_journal_entry": long_journal,
        "knowledge_findings": long_finding,
        "work_seeds": ["Ciencia e Pesquisa: consolidar indicadores abertos"],
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        result = engine._execute_saber_release("admin", "2026-12-23")
        text = result["pending_delivery"]["text"]

        assert text.startswith("Area de interesse neste transbordo:")
        assert "a leitura publica de ciencias e cultura" in text
        assert len(text) <= _SABER_DELIVERY_MAX_CHARS
    finally:
        conn.close()


def test_saber_delivery_handles_provenance_private_derived_flag(monkeypatch):
    private_marker = "SONHO_PRIVADO_999"
    world_state = {
        "provenance": {
            "producer": "world_consciousness",
            "private_derived": True,
            "raw_relational_text_used": False,
        },
        "knowledge_source_decision": "latent_sufficient",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "knowledge_journal_entry": private_marker,
        "knowledge_findings": private_marker,
        "work_seeds": [private_marker],
        "will_bias_summary": "a vontade de saber inclina a atencao para Cultura e Entretenimento",
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        result = engine._execute_saber_release("admin", "2026-12-23")
        text = result["pending_delivery"]["text"]

        assert private_marker not in text
        assert "Area de interesse neste transbordo: Cultura e Entretenimento." in text
        assert "a vontade de saber inclina a atencao para Cultura e Entretenimento." in text
        assert len(text) <= _SABER_DELIVERY_MAX_CHARS
    finally:
        conn.close()
