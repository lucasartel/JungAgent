"""Regression tests for fail-closed public provenance in saber release text."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import will_engine
from will_pressure import WillPressureEngine, _SABER_DELIVERY_MAX_CHARS


_PUBLIC_PROVENANCE = {
    "producer": "world_consciousness",
    "private_derived": False,
    "raw_relational_text_used": False,
}


def _field_pub(source_origin: str = "world", knowledge_kind: str = "factual", **overrides):
    meta = {
        "producer": "world_consciousness",
        "source_origin": source_origin,
        "knowledge_kind": knowledge_kind,
        "private_derived": False,
        "raw_relational_text_used": False,
        "will_state_used": False,
        "cached_private_used": False,
    }
    meta.update(overrides)
    return meta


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


def _all_private_markers_state(**overrides):
    state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "knowledge_findings": "MARKER_FINDINGS_PRIVATE",
        "knowledge_journal_entry": "MARKER_JOURNAL_PRIVATE",
        "work_seeds": ["MARKER_TOP_SEED_PRIVATE"],
        "will_bias_summary": "MARKER_WILL_BIAS_PRIVATE",
        "area_panels": {
            "cultura": {
                "dominant_reading": "MARKER_DOMINANT_READING_PRIVATE",
                "seed_candidates": {"work": ["MARKER_PANEL_WORK_SEED_PRIVATE"]},
            }
        },
    }
    state.update(overrides)
    return state


def test_saber_delivery_includes_proven_public_world_synthesis(monkeypatch):
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "field_provenance": {
            "knowledge_journal_entry": _field_pub("world", "factual"),
            "knowledge_findings": _field_pub("web", "factual"),
        },
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "epistemic_object": {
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
        "will_bias_summary": "MARKER_WILL_BIAS_INTERNAL",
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
        assert "MARKER_WILL_BIAS_INTERNAL" not in text
        assert len(text) <= _SABER_DELIVERY_MAX_CHARS
    finally:
        conn.close()


def test_saber_delivery_deduplicates_fallback_journal_and_adds_seed(monkeypatch):
    finding = "Pesquisas abertas sobre preservacao digital ganharam tracao na America Latina"
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "field_provenance": {
            "knowledge_journal_entry": _field_pub("world", "conceitual"),
            "knowledge_findings": _field_pub("world", "conceitual"),
            "knowledge_seed": _field_pub("world", "conceitual"),
            "top_seed": _field_pub("world", "conceitual"),
        },
        "knowledge_source_decision": "latent_sufficient",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "conceitual",
        },
        "knowledge_journal_entry": f"Aprendi neste ciclo: {finding}.",
        "knowledge_findings": finding,
        "knowledge_seed": "Mapear iniciativas de preservacao digital de baixo custo",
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


@pytest.mark.parametrize(
    "overrides",
    [
        # Missing or non-global ownership_class
        {"ownership_class": None},
        {"ownership_class": "legacy_unscoped"},
        # Missing, incomplete, legacy, or private provenance
        {"provenance": None},
        {"provenance": {}},
        {"provenance": {"producer": "unknown", "private_derived": False, "raw_relational_text_used": False}},
        {"provenance": {"producer": "world_consciousness", "private_derived": None, "raw_relational_text_used": False}},
        {"provenance": {"producer": "world_consciousness", "private_derived": True, "raw_relational_text_used": False}},
        {"provenance": {"producer": "world_consciousness", "private_derived": False, "raw_relational_text_used": True}},
        {"provenance": {"producer": "world_consciousness", "private_derived": False, "raw_relational_text_used": False, "legacy_world_file": True}},
        # Private, missing, or unknown source_origin / knowledge_kind on knowledge_gap
        {"knowledge_gap": {"target_area": "cultura"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "unknown", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "conversation", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "rumination", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "dream", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "will", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "identity", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "work", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "world", "knowledge_kind": "relacional"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "world", "knowledge_kind": "autobiografico"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "world", "knowledge_kind": "unknown"}},
        # epistemic_object private/unknown even if knowledge_gap says world/factual
        {"epistemic_object": {"source_origin": "conversation", "knowledge_kind": "factual"}},
        {"epistemic_object": {"source_origin": "world", "knowledge_kind": "relacional"}},
        {"epistemic_object": {"source_origin": "unknown", "knowledge_kind": "unknown"}},
    ],
)
def test_saber_delivery_fails_closed_for_all_paths_when_unverified_or_private(monkeypatch, overrides):
    world_state = _all_private_markers_state(**overrides)
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        result = engine._execute_saber_release("admin", "2026-12-23")
        text = result["pending_delivery"]["text"]

        assert text == (
            "Area de interesse neste transbordo: Cultura e Entretenimento. "
            "A elaboracao do saber precisou de atualizacao externa do mundo."
        )
        for marker in (
            "MARKER_FINDINGS_PRIVATE",
            "MARKER_JOURNAL_PRIVATE",
            "MARKER_TOP_SEED_PRIVATE",
            "MARKER_WILL_BIAS_PRIVATE",
            "MARKER_DOMINANT_READING_PRIVATE",
            "MARKER_PANEL_WORK_SEED_PRIVATE",
        ):
            assert marker not in text
    finally:
        conn.close()


@pytest.mark.parametrize(
    "overrides",
    [
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "conversation", "knowledge_kind": "relacional"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "will", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "identity", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "work", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "unknown", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "origem_desconhecida", "knowledge_kind": "factual"}},
        {"knowledge_gap": {"target_area": "cultura"}},
        {"knowledge_gap": {"target_area": "cultura", "source_origin": "world", "knowledge_kind": "unknown"}},
        {"epistemic_object": {"source_origin": "will", "knowledge_kind": "factual"}},
        {"epistemic_object": {"source_origin": "identity", "knowledge_kind": "factual"}},
        {"epistemic_object": {"source_origin": "work", "knowledge_kind": "factual"}},
        {"epistemic_object": {"source_origin": "unknown", "knowledge_kind": "factual"}},
    ],
)
def test_saber_delivery_rejects_panel_with_internal_unknown_or_private_context(monkeypatch, overrides):
    world_state = _all_private_markers_state(
        area_panels={
            "cultura": {
                "provenance": {
                    "producer": "world_consciousness",
                    "source_origin": "world",
                    "private_derived": False,
                    "raw_relational_text_used": False,
                },
                "dominant_reading": "MARKER_DOMINANT_READING_PRIVATE",
                "seed_candidates": {"work": ["MARKER_PANEL_WORK_SEED_PRIVATE"]},
            }
        },
        **overrides,
    )
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        text = engine._execute_saber_release("admin", "2026-12-23")["pending_delivery"]["text"]
        assert "MARKER_DOMINANT_READING_PRIVATE" not in text
        assert "MARKER_PANEL_WORK_SEED_PRIVATE" not in text
        assert text == (
            "Area de interesse neste transbordo: Cultura e Entretenimento. "
            "A elaboracao do saber precisou de atualizacao externa do mundo."
        )
    finally:
        conn.close()


def test_saber_delivery_allows_panel_only_with_explicit_public_provenance(monkeypatch):
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "work_seeds": ["MARKER_UNVERIFIED_TOP_SEED"],
        "will_bias_summary": "MARKER_UNVERIFIED_WILL_BIAS",
        "area_panels": {
            "cultura": {
                "provenance": {
                    "producer": "world_consciousness",
                    "source_origin": "web",
                    "private_derived": False,
                    "raw_relational_text_used": False,
                },
                "field_provenance": {
                    "dominant_reading": _field_pub("web", "factual"),
                    "seed_candidates": _field_pub("web", "factual"),
                },
                "dominant_reading": "Museus publicos ampliaram programacao gratuita no semestre.",
                "seed_candidates": {
                    "work": ["Cultura e Entretenimento: acompanhar programacao gratuita em museus."]
                },
            }
        },
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        text = engine._execute_saber_release("admin", "2026-12-23")["pending_delivery"]["text"]
        assert "MARKER_UNVERIFIED_TOP_SEED" not in text
        assert "MARKER_UNVERIFIED_WILL_BIAS" not in text
        assert "Museus publicos ampliaram programacao gratuita no semestre." in text
        assert "acompanhar programacao gratuita em museus." in text
    finally:
        conn.close()


@pytest.mark.parametrize(
    "overrides",
    [
        {"work_seeds": ["MARKER_SEED_SEM_ORIGEM"]},
        {"knowledge_seed": "Outra semente publica", "work_seeds": ["MARKER_SEED_DIFERENTE"]},
        {"work_seeds": [], "hobby_seeds": ["MARKER_HOBBY_SEM_ORIGEM"]},
        {
            "knowledge_seed": "MARKER_SEED_SEM_ORIGEM",
            "work_seeds": ["MARKER_SEED_SEM_ORIGEM"],
            "knowledge_gap": {"target_area": "cultura", "source_origin": "conversation", "knowledge_kind": "relacional"},
        },
        {
            "knowledge_seed": "MARKER_SEED_SEM_ORIGEM",
            "work_seeds": ["MARKER_SEED_SEM_ORIGEM"],
            "knowledge_gap": {"target_area": "cultura", "source_origin": "will", "knowledge_kind": "factual"},
        },
        {
            "knowledge_seed": "MARKER_SEED_SEM_ORIGEM",
            "work_seeds": ["MARKER_SEED_SEM_ORIGEM"],
            "knowledge_gap": {"target_area": "cultura", "source_origin": "identity", "knowledge_kind": "factual"},
        },
        {
            "knowledge_seed": "MARKER_SEED_SEM_ORIGEM",
            "work_seeds": ["MARKER_SEED_SEM_ORIGEM"],
            "epistemic_object": {"source_origin": "rumination", "knowledge_kind": "factual"},
        },
    ],
)
def test_saber_delivery_omits_top_seed_without_proven_public_origin(monkeypatch, overrides):
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
    }
    world_state.update(overrides)
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        text = engine._execute_saber_release("admin", "2026-12-23")["pending_delivery"]["text"]
        assert "Semente principal:" not in text
        for marker in (
            "MARKER_SEED_SEM_ORIGEM",
            "MARKER_SEED_DIFERENTE",
            "MARKER_HOBBY_SEM_ORIGEM",
        ):
            assert marker not in text
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("extra_state", "expected_seed"),
    [
        (
            {
                "field_provenance": {
                    "knowledge_seed": _field_pub("web", "factual"),
                    "top_seed": _field_pub("web", "factual"),
                },
                "knowledge_seed": "Mapear acervos digitais abertos de cinema brasileiro.",
                "work_seeds": ["Mapear acervos digitais abertos de cinema brasileiro"],
            },
            "Semente principal: Mapear acervos digitais abertos de cinema brasileiro.",
        ),
        (
            {
                "field_provenance": {
                    "top_seed": _field_pub("web", "conceitual"),
                },
                "epistemic_object": {
                    "source_origin": "web",
                    "knowledge_kind": "conceitual",
                    "field_provenance": {
                        "conceptual_shape": _field_pub("web", "conceitual"),
                    },
                    "conceptual_shape": "Catalogar mostras gratuitas de arquivo historico",
                },
                "work_seeds": ["Catalogar mostras gratuitas de arquivo historico"],
            },
            "Semente principal: Catalogar mostras gratuitas de arquivo historico.",
        ),
        (
            {
                "field_provenance": {
                    "top_seed": _field_pub("world", "factual"),
                },
                "epistemic_object": {
                    "source_origin": "world",
                    "knowledge_kind": "factual",
                    "field_provenance": {
                        "found_fact": _field_pub("world", "factual"),
                    },
                    "found_fact": "Bibliotecas publicas ampliaram acesso remoto ao catalogo",
                },
                "work_seeds": ["Bibliotecas publicas ampliaram acesso remoto ao catalogo"],
            },
            "Semente principal: Bibliotecas publicas ampliaram acesso remoto ao catalogo.",
        ),
    ],
)
def test_saber_delivery_includes_top_seed_with_matching_proven_public_origin(
    monkeypatch,
    extra_state,
    expected_seed,
):
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
    }
    world_state.update(extra_state)
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        text = engine._execute_saber_release("admin", "2026-12-23")["pending_delivery"]["text"]
        assert expected_seed in text
    finally:
        conn.close()


def test_saber_delivery_respects_900_char_limit_with_oversized_fields(monkeypatch):
    long_journal = "Aprendi que " + ("a leitura publica de ciencias e cultura " * 30)
    long_finding = "Panorama externo indica " + ("expansao de acervos digitais abertos " * 30)
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "field_provenance": {
            "knowledge_journal_entry": _field_pub("world", "factual"),
            "knowledge_findings": _field_pub("web", "factual"),
        },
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


@pytest.mark.parametrize(
    ("field_name", "marker", "state_builder"),
    [
        (
            "knowledge_findings",
            "PRIVATE_FINDING_MIXED",
            lambda fp: {
                "field_provenance": fp("knowledge_findings"),
                "knowledge_findings": "PRIVATE_FINDING_MIXED",
            },
        ),
        (
            "knowledge_journal_entry",
            "PRIVATE_JOURNAL_MIXED",
            lambda fp: {
                "field_provenance": fp("knowledge_journal_entry"),
                "knowledge_journal_entry": "PRIVATE_JOURNAL_MIXED",
            },
        ),
        (
            "top_seed",
            "PRIVATE_TOP_SEED_MIXED",
            lambda fp: {
                "field_provenance": {
                    **fp("top_seed"),
                    "knowledge_seed": _field_pub("web", "factual"),
                },
                "knowledge_seed": "PRIVATE_TOP_SEED_MIXED",
                "work_seeds": ["PRIVATE_TOP_SEED_MIXED"],
            },
        ),
        (
            "top_seed_source",
            "PRIVATE_KNOWLEDGE_SEED_MIXED",
            lambda fp: {
                "field_provenance": {
                    "top_seed": _field_pub("web", "factual"),
                    **fp("knowledge_seed"),
                },
                "knowledge_seed": "PRIVATE_KNOWLEDGE_SEED_MIXED",
                "work_seeds": ["PRIVATE_KNOWLEDGE_SEED_MIXED"],
            },
        ),
        (
            "epistemic_conceptual_shape",
            "PRIVATE_CONCEPTUAL_SEED_MIXED",
            lambda fp: {
                "field_provenance": {
                    "top_seed": _field_pub("web", "factual"),
                },
                "epistemic_object": {
                    "source_origin": "web",
                    "knowledge_kind": "conceitual",
                    "field_provenance": fp("conceptual_shape"),
                    "conceptual_shape": "PRIVATE_CONCEPTUAL_SEED_MIXED",
                },
                "work_seeds": ["PRIVATE_CONCEPTUAL_SEED_MIXED"],
            },
        ),
        (
            "panel_dominant_reading",
            "PRIVATE_DOMINANT_READING_MIXED",
            lambda fp: {
                "area_panels": {
                    "cultura": {
                        "provenance": {
                            "producer": "world_consciousness",
                            "source_origin": "web",
                            "private_derived": False,
                            "raw_relational_text_used": False,
                        },
                        "field_provenance": fp("dominant_reading"),
                        "dominant_reading": "PRIVATE_DOMINANT_READING_MIXED",
                        "seed_candidates": {"work": []},
                    }
                },
            },
        ),
        (
            "panel_seed_candidates",
            "PRIVATE_PANEL_SEED_MIXED",
            lambda fp: {
                "area_panels": {
                    "cultura": {
                        "provenance": {
                            "producer": "world_consciousness",
                            "source_origin": "web",
                            "private_derived": False,
                            "raw_relational_text_used": False,
                        },
                        "field_provenance": fp("seed_candidates"),
                        "dominant_reading": "",
                        "seed_candidates": {"work": ["PRIVATE_PANEL_SEED_MIXED"]},
                    }
                },
            },
        ),
    ],
)
@pytest.mark.parametrize(
    "bad_marker",
    [
        None,
        {"will_state_used": True},
        {"will_state_used": None},
        {"cached_private_used": True},
        {"private_derived": True},
        {"raw_relational_text_used": True},
        {"legacy_world_file": True},
        {"source_origin": "rumination"},
        {"source_origin": "conversation"},
        {"source_origin": "dream"},
        {"source_origin": "will"},
        {"knowledge_kind": "relacional"},
    ],
)
def test_saber_delivery_omits_each_field_without_clean_per_field_provenance(
    monkeypatch,
    field_name,
    marker,
    state_builder,
    bad_marker,
):
    """Even under public top-level/gap/panel metadata, each field fails closed on its own marker."""
    def _fp(target_key):
        if bad_marker is None:
            return {}
        meta = _field_pub("web", "factual")
        meta.update(bad_marker)
        return {target_key: meta}

    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        **state_builder(_fp),
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        text = engine._execute_saber_release("admin", "2026-12-23")["pending_delivery"]["text"]
        assert marker not in text
        assert text == (
            "Area de interesse neste transbordo: Cultura e Entretenimento. "
            "A elaboracao do saber precisou de atualizacao externa do mundo."
        )
    finally:
        conn.close()


def test_saber_delivery_does_not_inherit_field_provenance_from_sibling_fields(monkeypatch):
    """Marking one field public must never unlock sibling fields without their own marker."""
    world_state = {
        "ownership_class": "instance_global",
        "provenance": dict(_PUBLIC_PROVENANCE),
        "field_provenance": {
            "knowledge_findings": _field_pub("web", "factual"),
        },
        "knowledge_source_decision": "web_required",
        "knowledge_gap": {
            "target_area": "cultura",
            "source_origin": "world",
            "knowledge_kind": "factual",
        },
        "knowledge_findings": "Achado publico com marcador proprio.",
        "knowledge_journal_entry": "SIBLING_JOURNAL_NO_MARKER",
        "knowledge_seed": "SIBLING_SEED_NO_MARKER",
        "work_seeds": ["SIBLING_SEED_NO_MARKER"],
        "area_panels": {
            "cultura": {
                "provenance": {
                    "producer": "world_consciousness",
                    "source_origin": "web",
                    "private_derived": False,
                    "raw_relational_text_used": False,
                },
                "field_provenance": {
                    "dominant_reading": _field_pub("web", "factual"),
                },
                "dominant_reading": "Leitura publica com marcador proprio.",
                "seed_candidates": {"work": ["SIBLING_PANEL_SEED_NO_MARKER"]},
            }
        },
    }
    engine, conn = _make_engine(monkeypatch, world_state)
    try:
        text = engine._execute_saber_release("admin", "2026-12-23")["pending_delivery"]["text"]
        assert "Achado publico com marcador proprio." in text
        assert "Leitura publica com marcador proprio." in text
        assert "SIBLING_JOURNAL_NO_MARKER" not in text
        assert "SIBLING_SEED_NO_MARKER" not in text
        assert "SIBLING_PANEL_SEED_NO_MARKER" not in text
    finally:
        conn.close()
