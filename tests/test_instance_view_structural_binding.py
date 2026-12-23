"""Offline structural isolation tests for _InstanceDatabaseView (SQLite real)."""
from __future__ import annotations

import inspect
import json
import sqlite3
import sys
import threading
from datetime import datetime, timedelta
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


class _FakeDreamMessages:
    def __init__(self):
        self.prompts: list[str] = []

    def create(self, **kwargs):
        messages = kwargs.get("messages") or []
        prompt = messages[0]["content"] if messages else ""
        self.prompts.append(str(prompt))
        if "RESIDUO SIMBOLICO" in str(prompt):
            text = "O sonho preservou a escuta lenta e simbolica do ciclo v2."
        else:
            text = json.dumps(
                {
                    "dream_narrative": (
                        "Atravessei um observatorio de pedra sob chuva fina onde lanternas "
                        "marcavam o compasso da mare.\n\n"
                        "No centro, um caderno aberto guardava apenas perguntas sem pressa."
                    ),
                    "symbolic_theme": "Observatorio sob chuva fina",
                    "regulatory_function": "Compensar urgencia interpretativa.",
                    "compensated_attitude": "Pressa conceitual.",
                    "dream_mood": "atencao serena",
                }
            )
        return SimpleNamespace(content=[SimpleNamespace(text=text)])


class _FakeDreamLLM:
    def __init__(self):
        self.messages = _FakeDreamMessages()


def _make_sqlite_db(tmp_path, monkeypatch):
    """Build a real file-backed SQLite HybridDatabaseManager bound to jung_v1."""
    monkeypatch.setenv("AGENT_INSTANCE", "jung_v1")
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")

    db_path = tmp_path / "jung_isolation.db"
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.db_path = str(db_path)
    db.sqlite_path = str(db_path)
    db.conn = sqlite3.connect(str(db_path), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.RLock()
    db.agent_instance = "jung_v1"
    db.mem0 = None
    db._init_sqlite_schema()
    db.anthropic_client = _FakeDreamLLM()

    user_id = "participant-dual"
    db.conn.execute(
        "INSERT OR IGNORE INTO users (user_id, user_name) VALUES (?, ?)",
        (user_id, "Participant Dual"),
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

    # Ensure rumination tables exist on the real SQLite database.
    RuminationEngine(db, agent_instance="jung_v1")
    return db, user_id, rel_v1, rel_openbot


def _seed_conversation(
    db: HybridDatabaseManager,
    *,
    user_id: str,
    agent_instance: str,
    relation_id: str,
    user_input: str,
    ai_response: str,
) -> int:
    cols = {row[1] for row in db.conn.execute("PRAGMA table_info(conversations)")}
    if "agent_instance" not in cols:
        db.conn.execute("ALTER TABLE conversations ADD COLUMN agent_instance TEXT")
    if "relation_id" not in cols:
        db.conn.execute("ALTER TABLE conversations ADD COLUMN relation_id TEXT")
    cur = db.conn.execute(
        """
        INSERT INTO conversations (
            user_id, user_name, user_input, ai_response,
            agent_instance, relation_id, platform, timestamp
        ) VALUES (?, 'Participant Dual', ?, ?, ?, ?, 'openbot', ?)
        """,
        (user_id, user_input, ai_response, agent_instance, relation_id, datetime.now().isoformat()),
    )
    db.conn.commit()
    return int(cur.lastrowid)


def _seed_ready_tension(
    db: HybridDatabaseManager,
    *,
    user_id: str,
    agent_instance: str,
    relation_id: str,
    description: str,
) -> int:
    detected = (datetime.now() - timedelta(days=3)).isoformat()
    cur = db.conn.execute(
        """
        INSERT INTO rumination_tensions (
            user_id, agent_instance, relation_id, tension_type,
            pole_a_content, pole_b_content, tension_description,
            intensity, evidence_count, revisit_count, maturity_score,
            status, first_detected_at, last_revisited_at
        ) VALUES (?, ?, ?, 'paradoxo', 'buscar sentido', 'suportar silencio', ?,
                  0.8, 3, 2, 0.9, 'ready_for_synthesis', ?, ?)
        """,
        (user_id, agent_instance, relation_id, description, detected, detected),
    )
    db.conn.commit()
    return int(cur.lastrowid)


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


def test_rumination_digest_and_synthesis_work_through_openbot_view_with_v1_env(
    tmp_path, monkeypatch
):
    db, user_id, _rel_v1, rel_openbot = _make_sqlite_db(tmp_path, monkeypatch)

    _seed_conversation(
        db,
        user_id=user_id,
        agent_instance="jung_v1",
        relation_id=_rel_v1,
        user_input="V1_PRIVATE_CONVERSATION_SENTINEL",
        ai_response="resposta v1",
    )
    _seed_conversation(
        db,
        user_id=user_id,
        agent_instance="jung_openbot",
        relation_id=rel_openbot,
        user_input="OPENBOT_CONVERSATION_SENTINEL",
        ai_response="resposta openbot",
    )
    tension_id = _seed_ready_tension(
        db,
        user_id=user_id,
        agent_instance="jung_openbot",
        relation_id=rel_openbot,
        description="Tensao pronta exclusiva do v2",
    )

    captured_prompts: list[str] = []

    class _FakeClaudeProvider:
        def get_response(self, prompt, **_kwargs):
            captured_prompts.append(str(prompt or ""))
            return json.dumps(
                {
                    "core_image": "Lanterna no limiar do silencio",
                    "internal_question": "O que nasce quando pauso a pressa?",
                    "internal_thought": "A tensao madura do v2 abriu uma imagem inedita de escuta serena no limiar.",
                    "depth_score": 0.85,
                    "novelty_score": 0.92,
                }
            )

    import llm_providers

    monkeypatch.setattr(llm_providers, "create_llm_provider", lambda _name: _FakeClaudeProvider())

    view_openbot = _InstanceDatabaseView(db, "jung_openbot")
    ruminator = RuminationEngine(view_openbot, agent_instance="jung_openbot")
    # Avoid invoking external embeddings/novelty LLM during offline test.
    ruminator._validate_novelty = lambda *_a, **_kw: True

    stats = ruminator.digest(user_id, relation_id=rel_openbot)
    assert isinstance(stats, dict)

    tension_row = db.conn.execute(
        "SELECT status, synthesis_generated_at FROM rumination_tensions WHERE id = ?",
        (tension_id,),
    ).fetchone()
    assert tension_row["status"] == "synthesized"
    assert tension_row["synthesis_generated_at"] is not None

    insights = db.conn.execute(
        "SELECT agent_instance, relation_id, full_message FROM rumination_insights"
    ).fetchall()
    assert len(insights) == 1
    assert insights[0]["agent_instance"] == "jung_openbot"
    assert insights[0]["relation_id"] == rel_openbot

    assert len(captured_prompts) == 1
    assert "OPENBOT_CONVERSATION_SENTINEL" in captured_prompts[0]
    assert "V1_PRIVATE_CONVERSATION_SENTINEL" not in captured_prompts[0]


def test_rumination_synthesize_tension_direct_and_negative_scope_checks(
    tmp_path, monkeypatch
):
    db, user_id, rel_v1, rel_openbot = _make_sqlite_db(tmp_path, monkeypatch)

    _seed_conversation(
        db,
        user_id=user_id,
        agent_instance="jung_v1",
        relation_id=rel_v1,
        user_input="ONLY_V1_CONV",
        ai_response="v1",
    )
    _seed_conversation(
        db,
        user_id=user_id,
        agent_instance="jung_openbot",
        relation_id=rel_openbot,
        user_input="ONLY_OPENBOT_CONV",
        ai_response="v2",
    )

    view_v1 = _InstanceDatabaseView(db, "jung_v1")
    view_openbot = _InstanceDatabaseView(db, "jung_openbot")

    # Bidirectional isolation for get_user_conversations (no agent_instance param).
    v1_convs = view_v1.get_user_conversations(user_id, limit=10)
    ob_convs = view_openbot.get_user_conversations(user_id, limit=10)
    assert [c["user_input"] for c in v1_convs] == ["ONLY_V1_CONV"]
    assert [c["user_input"] for c in ob_convs] == ["ONLY_OPENBOT_CONV"]

    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        view_openbot.get_user_conversations(user_id, limit=10, relation_id=rel_v1)
    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        view_v1.get_user_conversations(user_id, limit=10, relation_id=rel_openbot)

    # save_conversation rebound to view instance without mem0 / LLM / disk side effects.
    monkeypatch.setattr(db, "extract_and_save_facts_v2", lambda *_a, **_kw: [])
    import user_profile_writer

    monkeypatch.setattr(user_profile_writer, "write_session_entry", lambda *_a, **_kw: None)
    saved_id = view_openbot.save_conversation(
        user_id=user_id,
        user_name="Participant Dual",
        user_input="NEW_OPENBOT_MSG",
        ai_response="ok",
        platform="openbot",
        relation_id=rel_openbot,
    )
    saved_row = db.conn.execute(
        "SELECT agent_instance, relation_id FROM conversations WHERE id = ?",
        (saved_id,),
    ).fetchone()
    assert saved_row["agent_instance"] == "jung_openbot"
    assert saved_row["relation_id"] == rel_openbot

    with pytest.raises(ValueError, match="relation_agent_instance_mismatch"):
        view_openbot.save_conversation(
            user_id=user_id,
            user_name="Participant Dual",
            user_input="SHOULD_FAIL",
            ai_response="nope",
            platform="openbot",
            relation_id=rel_v1,
        )

    # Knowledge gaps isolation when caller omits agent_instance (identity & will_pressure pattern).
    gap_v1 = view_v1.add_knowledge_gap(
        user_id, "v1_topic", "Lacuna apenas da instancia v1", 0.7,
        relation_id=rel_v1, source_kind="conversation",
    )
    gap_ob = view_openbot.add_knowledge_gap(
        user_id, "ob_topic", "Lacuna apenas da instancia openbot", 0.7,
        relation_id=rel_openbot, source_kind="conversation",
    )
    assert gap_v1 is not None and gap_ob is not None
    v1_gaps = view_v1.get_active_knowledge_gaps(user_id, limit=10)
    ob_gaps = view_openbot.get_active_knowledge_gaps(user_id, limit=10)
    assert {g["topic"] for g in v1_gaps} == {"v1_topic"}
    assert {g["topic"] for g in ob_gaps} == {"ob_topic"}

    # Conflicting explicit agent_instance (keyword and positional) must fail closed.
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.resolve_relation_id(
            agent_instance="jung_v1",
            participant_user_id=user_id,
            relation_id=rel_v1,
        )
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.get_agent_relation_for_participant(
            agent_instance="jung_v1", participant_user_id=user_id
        )
    # Positional agent_instance conflict must also fail closed.
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.count_conversations(user_id, None, "jung_v1")
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.get_active_knowledge_gaps(user_id, agent_instance="jung_v1")
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.get_latest_relational_state(agent_instance="jung_v1", user_id=user_id)
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        view_openbot.save_dream(user_id, "x", "y", relation_id=rel_openbot, agent_instance="jung_v1")
    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        _InstanceDatabaseView(view_openbot, "jung_v1")


def test_dream_and_identity_phase_isolate_through_instance_view(tmp_path, monkeypatch):
    monkeypatch.setattr("dream_engine.IMAGE_GENERATION_ENABLED", False)
    db, user_id, rel_v1, rel_openbot = _make_sqlite_db(tmp_path, monkeypatch)

    # Seed distinct fragments, conversations, gaps, and will states.
    db.conn.execute(
        """
        INSERT INTO rumination_fragments (
            user_id, agent_instance, relation_id, fragment_type,
            content, tension_level, emotional_weight
        ) VALUES (?, 'jung_openbot', ?, 'tensao', 'Fragmento v2 para sonho', 0.8, 0.7)
        """,
        (user_id, rel_openbot),
    )
    _seed_conversation(
        db,
        user_id=user_id,
        agent_instance="jung_v1",
        relation_id=rel_v1,
        user_input="V1_IDENTITY_CONV",
        ai_response="v1",
    )
    _seed_conversation(
        db,
        user_id=user_id,
        agent_instance="jung_openbot",
        relation_id=rel_openbot,
        user_input="OPENBOT_IDENTITY_CONV",
        ai_response="v2",
    )
    _seed_will_state(
        db,
        user_id=user_id,
        agent_instance="jung_v1",
        cycle_id="2026-12-23-v1",
        daily_text="V1_WILL_RESIDUE",
    )
    _seed_will_state(
        db,
        user_id=user_id,
        agent_instance="jung_openbot",
        cycle_id="2026-12-23-ob",
        daily_text="OPENBOT_WILL_RESIDUE",
    )
    db.conn.commit()

    view_openbot = _InstanceDatabaseView(db, "jung_openbot")
    view_v1 = _InstanceDatabaseView(db, "jung_v1")

    view_v1.add_knowledge_gap(
        user_id, "v1_gap", "Gap exclusivo v1", 0.6,
        relation_id=rel_v1, source_kind="conversation",
    )
    view_openbot.add_knowledge_gap(
        user_id, "ob_gap", "Gap exclusivo openbot", 0.6,
        relation_id=rel_openbot, source_kind="conversation",
    )

    # 1. Dream phase via view_openbot.
    dream_engine = DreamEngine(view_openbot, agent_instance="jung_openbot")
    dream_engine._get_agent_identity = lambda _uid: "Identidade de teste v2"
    assert dream_engine.generate_dream(user_id) is True

    dream_row = db.conn.execute(
        "SELECT agent_instance, origin_relation_id FROM agent_dreams"
    ).fetchone()
    assert dream_row["agent_instance"] == "jung_openbot"
    assert dream_row["origin_relation_id"] == rel_openbot
    dream_prompt = db.anthropic_client.messages.prompts[0]
    assert "OPENBOT_WILL_RESIDUE" in dream_prompt
    assert "V1_WILL_RESIDUE" not in dream_prompt

    # 2. Identity phase (ConsciousnessLoopManager._run_identity_phase) via view_openbot.
    import types
    import agent_meta_consciousness
    from agent_identity_context_builder import AgentIdentityContextBuilder
    from consciousness_loop import ConsciousnessLoopManager
    from will_engine import WillEngine

    async def _fake_consolidation(**_kwargs):
        return {"processed_count": 0, "elements_total": 0, "status": "no_conversations"}

    fake_consolidation_mod = types.ModuleType("agent_identity_consolidation_job")
    fake_consolidation_mod.run_agent_identity_consolidation = _fake_consolidation
    monkeypatch.setitem(sys.modules, "agent_identity_consolidation_job", fake_consolidation_mod)
    monkeypatch.setattr(
        agent_meta_consciousness.AgentMetaConsciousnessEngine,
        "generate_cycle_reading",
        lambda self, **_kw: {"id": 1, "internal_questions": [], "dominant_form": "observacao"},
    )
    monkeypatch.setattr(
        WillEngine,
        "refresh_cycle_state",
        lambda self, **_kw: {"id": 1, "dominant_will": "saber"},
    )
    monkeypatch.setattr(
        AgentIdentityContextBuilder,
        "build_current_mind_state",
        lambda self, user_id, style="concise": {
            "current_phase": {"name": "escuta"},
            "knowledge_gaps": [g["topic"] for g in self.db.get_active_knowledge_gaps(user_id, limit=5)],
        },
    )

    manager = ConsciousnessLoopManager(view_openbot, agent_instance="jung_openbot")
    manager.admin_user_id = user_id
    phase_result = {
        "cycle_id": "2026-12-23-ob",
        "phase": "identity",
        "status": "running",
        "warnings": [],
        "metrics": {},
        "raw_result": {},
        "artifacts_created": [],
        "source_refs": [],
    }
    db.conn.execute(
        "CREATE TABLE IF NOT EXISTS agent_identity_extractions (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id INTEGER)"
    )
    db.conn.commit()
    manager._run_identity_phase(phase_result)

    assert phase_result["raw_result"]["current_mind_state"]["knowledge_gaps"] == ["ob_gap"]
    rel_rows = db.conn.execute(
        "SELECT agent_instance, relation_id FROM relational_state"
    ).fetchall()
    assert len(rel_rows) == 1
    assert rel_rows[0]["agent_instance"] == "jung_openbot"
    assert rel_rows[0]["relation_id"] == rel_openbot


def test_structural_guard_rejects_conflicting_explicit_instance_on_all_db_methods(
    tmp_path, monkeypatch
):
    db, _user_id, _rel_v1, _rel_openbot = _make_sqlite_db(tmp_path, monkeypatch)
    view_openbot = _InstanceDatabaseView(db, "jung_openbot")

    checked = 0
    for name in sorted(dir(HybridDatabaseManager)):
        if name.startswith("_"):
            continue
        raw = inspect.getattr_static(HybridDatabaseManager, name, None)
        if not callable(raw):
            continue
        try:
            params = inspect.signature(raw).parameters
        except (TypeError, ValueError):
            continue
        if "bound_instance" in params:
            target_param = "bound_instance"
        elif "agent_instance" in params:
            target_param = "agent_instance"
        else:
            continue

        # Build minimal dummy args for required parameters only.
        kwargs = {target_param: "jung_v1"}
        for pname, param in params.items():
            if pname in ("self", target_param):
                continue
            if param.default is inspect.Parameter.empty and param.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                kwargs[pname] = "dummy"
        method = getattr(view_openbot, name)
        with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
            method(**kwargs)
        checked += 1

    assert checked >= 30
