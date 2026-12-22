"""Regression tests for dream and _InstanceDatabaseView instance isolation."""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
from types import SimpleNamespace

import pytest

if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.database import HybridDatabaseManager  # noqa: E402
from dream_engine import DreamEngine  # noqa: E402
from engines.instance_consciousness_scheduler import _InstanceDatabaseView  # noqa: E402
from jung_rumination import RuminationEngine  # noqa: E402


class _FakeMessagesAPI:
    def __init__(self):
        self.prompts: list[str] = []

    def create(self, **kwargs):
        messages = kwargs.get("messages") or []
        prompt = messages[0]["content"] if messages else ""
        self.prompts.append(str(prompt))
        if "RESIDUO SIMBOLICO" in str(prompt):
            text = "O sonho manteve viva a escuta sobre travessia e ritmo sem apressar conclusoes."
        else:
            text = json.dumps(
                {
                    "dream_narrative": (
                        "Caminhei por uma biblioteca suspensa onde relogios de areia respiravam "
                        "no compasso de uma mare lenta.\n\n"
                        "No centro da sala, uma porta sem fechadura abria para o silencio do observatorio."
                    ),
                    "symbolic_theme": "Biblioteca das mares lentas",
                    "regulatory_function": "Compensar urgencia analitica com escuta paciente.",
                    "compensated_attitude": "Excessiva pressa interpretativa.",
                    "dream_mood": "serena expectativa",
                }
            )
        return SimpleNamespace(content=[SimpleNamespace(text=text)])


class _FakeLLM:
    def __init__(self):
        self.messages = _FakeMessagesAPI()


def _make_db() -> tuple[HybridDatabaseManager, str, str, str]:
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:", check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.RLock()
    db.agent_instance = "jung_v1"
    db._init_sqlite_schema()
    db.anthropic_client = _FakeLLM()

    user_id = "participant-alpha"
    db.conn.execute(
        "INSERT OR IGNORE INTO users (user_id, user_name) VALUES (?, ?)",
        (user_id, "Participant Alpha"),
    )
    db.register_agent_instance(
        instance_id="jung_v1", display_name="Jung V1", host_kind="native"
    )
    db.register_agent_instance(
        instance_id="jung_openbot", display_name="Jung OpenBot", host_kind="openbot"
    )
    rel_v1 = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id=user_id,
        status="active",
        consent_status="granted",
    )
    rel_openbot = db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id=user_id,
        status="active",
        consent_status="granted",
    )
    db.conn.commit()
    RuminationEngine(db, agent_instance="jung_v1")
    return db, user_id, rel_v1, rel_openbot


def _seed_will_state(
    db: HybridDatabaseManager,
    *,
    user_id: str,
    agent_instance: str,
    cycle_id: str,
    daily_text: str,
) -> None:
    cols = {row[1] for row in db.conn.execute("PRAGMA table_info(agent_will_states)")}
    if "agent_instance" not in cols:
        db.conn.execute("ALTER TABLE agent_will_states ADD COLUMN agent_instance TEXT")
    if "relation_id" not in cols:
        db.conn.execute("ALTER TABLE agent_will_states ADD COLUMN relation_id TEXT")
    if "scope_kind" not in cols:
        db.conn.execute("ALTER TABLE agent_will_states ADD COLUMN scope_kind TEXT")
    db.conn.execute(
        """
        INSERT INTO agent_will_states (
            user_id, agent_instance, relation_id, scope_kind,
            cycle_id, phase, dominant_will, daily_text
        ) VALUES (?, ?, NULL, 'global', ?, 'will', 'saber', ?)
        """,
        (user_id, agent_instance, cycle_id, daily_text),
    )
    db.conn.commit()


def test_dream_engine_with_instance_database_view_saves_and_scopes_will_residue(monkeypatch):
    monkeypatch.setattr("dream_engine.IMAGE_GENERATION_ENABLED", False)
    db_v1, user_id, _rel_v1, rel_openbot = _make_db()

    db_v1.conn.execute(
        """
        INSERT INTO rumination_fragments (
            user_id, agent_instance, relation_id, fragment_type,
            content, tension_level, emotional_weight
        ) VALUES (?, ?, ?, 'tensao', ?, 0.8, 0.7)
        """,
        (user_id, "jung_openbot", rel_openbot, "Fragmento exclusivo do openbot"),
    )
    db_v1.conn.commit()

    _seed_will_state(
        db_v1,
        user_id=user_id,
        agent_instance="jung_v1",
        cycle_id="2026-12-22-v1",
        daily_text="V1_ONLY_WILL_RESIDUE",
    )
    _seed_will_state(
        db_v1,
        user_id=user_id,
        agent_instance="jung_openbot",
        cycle_id="2026-12-22-ob",
        daily_text="OPENBOT_ONLY_WILL_RESIDUE",
    )

    view_openbot = _InstanceDatabaseView(db_v1, "jung_openbot")
    engine = DreamEngine(view_openbot, agent_instance="jung_openbot")
    engine._get_agent_identity = lambda _uid: "Identidade de teste OpenBot"

    assert engine.generate_dream(user_id) is True

    dream_row = db_v1.conn.execute(
        "SELECT agent_instance, origin_class, origin_relation_id FROM agent_dreams"
    ).fetchone()
    assert dream_row is not None
    assert dream_row["agent_instance"] == "jung_openbot"
    assert dream_row["origin_class"] == "relation_private"
    assert dream_row["origin_relation_id"] == rel_openbot

    dream_prompt = db_v1.anthropic_client.messages.prompts[0]
    assert "OPENBOT_ONLY_WILL_RESIDUE" in dream_prompt
    assert "V1_ONLY_WILL_RESIDUE" not in dream_prompt


def test_save_dream_rejects_cross_instance_relation_and_conflicting_explicit_instance():
    db_v1, user_id, rel_v1, rel_openbot = _make_db()
    view_openbot = _InstanceDatabaseView(db_v1, "jung_openbot")

    # Direct write on db_v1 with explicit agent_instance="jung_v1" must still reject rel_openbot.
    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        db_v1.save_dream(
            user_id,
            "Sonho cruzado",
            "Tema cruzado",
            relation_id=rel_openbot,
            agent_instance="jung_v1",
        )

    # View bound to jung_openbot must reject rel_v1 even when agent_instance is omitted.
    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        view_openbot.save_dream(
            user_id,
            "Sonho cruzado via view",
            "Tema cruzado",
            relation_id=rel_v1,
        )

    # Explicit conflicting agent_instance passed to the view must fail closed.
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.save_dream(
            user_id,
            "Sonho com override",
            "Tema cruzado",
            relation_id=rel_openbot,
            agent_instance="jung_v1",
        )

    assert db_v1.conn.execute("SELECT COUNT(*) FROM agent_dreams").fetchone()[0] == 0


def test_instance_database_view_binds_knowledge_gap_writers_fail_closed():
    db_v1, user_id, rel_v1, rel_openbot = _make_db()
    view_openbot = _InstanceDatabaseView(db_v1, "jung_openbot")

    gap_id = view_openbot.add_knowledge_gap(
        user_id,
        "tema_ob",
        "Qual lacuna pertence somente ao jung_openbot?",
        0.6,
        relation_id=rel_openbot,
        source_kind="conversation",
    )
    assert gap_id is not None
    row = db_v1.conn.execute(
        "SELECT agent_instance, origin_relation_id FROM knowledge_gaps WHERE id = ?",
        (gap_id,),
    ).fetchone()
    assert row["agent_instance"] == "jung_openbot"
    assert row["origin_relation_id"] == rel_openbot

    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        view_openbot.add_knowledge_gap(
            user_id,
            "tema_v1",
            "Tentativa cruzada",
            0.5,
            relation_id=rel_v1,
            source_kind="conversation",
        )

    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.add_knowledge_gap(
            user_id,
            "tema_override",
            "Tentativa de override",
            0.5,
            relation_id=rel_openbot,
            agent_instance="jung_v1",
            source_kind="conversation",
        )

    upsert_id = view_openbot.upsert_epistemic_knowledge_gap(
        user_id,
        {
            "gap_label": "lacuna_epistemica_ob",
            "gap_question": "Como validar esta lacuna apenas no jung_openbot?",
        },
        relation_id=rel_openbot,
        source_kind="goal_manager",
    )
    assert upsert_id is not None
    upsert_row = db_v1.conn.execute(
        "SELECT agent_instance, origin_relation_id FROM knowledge_gaps WHERE id = ?",
        (upsert_id,),
    ).fetchone()
    assert upsert_row["agent_instance"] == "jung_openbot"
    assert upsert_row["origin_relation_id"] == rel_openbot

    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        view_openbot.upsert_epistemic_knowledge_gap(
            user_id,
            {"gap_label": "cruzada", "gap_question": "Lacuna cruzada"},
            relation_id=rel_v1,
            source_kind="goal_manager",
        )

    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.upsert_epistemic_knowledge_gap(
            user_id,
            {"gap_label": "override", "gap_question": "Override"},
            relation_id=rel_openbot,
            agent_instance="jung_v1",
            source_kind="goal_manager",
        )
