"""Same-root, same-instance, multi-Relation diary file & reader isolation tests (PR #209)."""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Dict, Optional

import pytest

if not hasattr(sys.modules.get("openai"), "OpenAI"):
    _openai = types.ModuleType("openai")
    _openai.OpenAI = object
    sys.modules["openai"] = _openai
if not hasattr(sys.modules.get("anthropic"), "Anthropic"):
    _anthropic = types.ModuleType("anthropic")
    _anthropic.Anthropic = object
    sys.modules["anthropic"] = _anthropic

import instance_config
from agent_diary import AgentDiaryWriter, resolve_agent_diary_dir


class _MultiRelationDB:
    def __init__(
        self,
        conn: sqlite3.Connection,
        relations: Dict[str, dict],
        *,
        agent_instance: str = "jung_v1",
        resolved_relation: Optional[str] = None,
    ) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._relations = relations
        self._resolved_relation = resolved_relation

    def get_agent_relation(self, relation_id: str):
        return self._relations.get(str(relation_id))

    def resolve_relation_id(
        self,
        *,
        agent_instance: Optional[str] = None,
        participant_user_id: Optional[str] = None,
        relation_id: Optional[str] = None,
    ) -> Optional[str]:
        if relation_id:
            rel = self.get_agent_relation(relation_id)
            if not rel:
                return None
            if participant_user_id and str(rel["participant_user_id"]) != str(participant_user_id):
                raise ValueError("relation_participant_mismatch")
            if agent_instance and str(rel["agent_instance"]) != str(agent_instance):
                return None
            return str(relation_id)
        if self._resolved_relation is not None:
            return self._resolved_relation
        for rid, rel in self._relations.items():
            if (
                str(rel["agent_instance"]) == str(agent_instance or self.agent_instance)
                and str(rel["participant_user_id"]) == str(participant_user_id or "")
            ):
                return rid
        return None


def _make_full_diary_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT, agent_instance TEXT, relation_id TEXT,
            timestamp TEXT, user_input TEXT, ai_response TEXT,
            tension_level REAL, affective_charge REAL, existential_depth REAL,
            platform TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL, agent_instance TEXT, relation_id TEXT,
            phase INTEGER DEFAULT 0, total_interactions INTEGER DEFAULT 0,
            self_awareness_score REAL DEFAULT 0.0,
            moral_complexity_score REAL DEFAULT 0.0,
            emotional_depth_score REAL DEFAULT 0.0,
            autonomy_score REAL DEFAULT 0.0,
            depth_level REAL DEFAULT 0.0, autonomy_level REAL DEFAULT 0.0,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE work_artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT, title TEXT, excerpt TEXT, body TEXT,
            content_type TEXT, voice_mode TEXT, editorial_note TEXT,
            org_id TEXT, agent_instance TEXT, origin_class TEXT,
            origin_relation_id TEXT, created_at DATETIME, updated_at DATETIME
        );
        """
    )
    conn.commit()
    return conn


def test_same_root_same_instance_two_relations_isolate_sessions_timeline_profile_and_readers(
    monkeypatch, tmp_path: Path
):
    """Two Relations sharing the exact same root dir and jung_v1 instance must
    keep sessions, timeline, profile, profile_meta, JungianEngine reader, and
    handle_compose_essay_draft strictly isolated (and never touch legacy root)."""
    from core.engine import JungianEngine
    from engines.expressive_action import handle_compose_essay_draft

    shared_root = tmp_path / "agent"
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")
    monkeypatch.setenv("AGENT_INSTANCE", "jung_v1")
    monkeypatch.setenv("AGENT_DIARY_DIR", str(shared_root))

    # Pre-seed legacy root files to verify neither Relation overwrites or reads them.
    (shared_root / "sessions").mkdir(parents=True)
    legacy_session = shared_root / "sessions" / "2026-12-25.md"
    legacy_timeline = shared_root / "timeline.json"
    legacy_profile = shared_root / "profile.md"
    legacy_session.write_text("LEGACY-ROOT-SESSION-MARKER", encoding="utf-8")
    legacy_timeline.write_text('[{"event_id": "legacy", "summary": "LEGACY-ROOT-TIMELINE"}]', encoding="utf-8")
    legacy_profile.write_text(
        "## Quem eu era\nLEGACY-ROOT-PROFILE-MARKER memoria consolidada suficientemente longa para leitura.\n",
        encoding="utf-8",
    )

    conn = _make_full_diary_conn()
    conn.execute(
        """
        INSERT INTO conversations
            (user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES ('admin-main', 'jung_v1', 'rel-a', '2026-12-25T10:00:00',
                'CONV-REL-A-SECRET', 'RESP-REL-A-SECRET', 'openbot'),
               ('admin-main', 'jung_v1', 'rel-b', '2026-12-25T10:05:00',
                'CONV-REL-B-SECRET', 'RESP-REL-B-SECRET', 'openbot')
        """
    )
    conn.execute(
        """
        INSERT INTO agent_development
            (user_id, agent_instance, relation_id, phase, total_interactions)
        VALUES ('admin-main', 'jung_v1', 'rel-a', 2, 111),
               ('admin-main', 'jung_v1', 'rel-b', 4, 222)
        """
    )
    conn.commit()

    relations = {
        "rel-a": {
            "relation_id": "rel-a",
            "agent_instance": "jung_v1",
            "participant_user_id": "admin-main",
            "status": "active",
            "consent_status": "granted",
        },
        "rel-b": {
            "relation_id": "rel-b",
            "agent_instance": "jung_v1",
            "participant_user_id": "admin-main",
            "status": "active",
            "consent_status": "granted",
        },
    }
    db_a = _MultiRelationDB(conn, relations, resolved_relation="rel-a")
    db_b = _MultiRelationDB(conn, relations, resolved_relation="rel-b")

    writer_a = AgentDiaryWriter(db_a, shared_root, user_id="admin-main", agent_instance="jung_v1")
    writer_b = AgentDiaryWriter(db_b, shared_root, user_id="admin-main", agent_instance="jung_v1")

    expected_a = shared_root / "instances" / "jung_v1" / "relations" / "rel-a"
    expected_b = shared_root / "instances" / "jung_v1" / "relations" / "rel-b"
    assert writer_a.base_dir == expected_a
    assert writer_b.base_dir == expected_b

    writer_a.write_daily_entry(
        "2026-12-25",
        regenerate_profile=False,
        evaluate_development=False,
    )
    writer_b.write_daily_entry(
        "2026-12-25",
        regenerate_profile=False,
        evaluate_development=False,
    )
    prof_a = writer_a.write_weekly_profile("2026-12-25", force=True, use_llm=False)
    prof_b = writer_b.write_weekly_profile("2026-12-25", force=True, use_llm=False)
    assert prof_a["success"] is True and prof_b["success"] is True

    # Legacy root files must remain untouched.
    assert legacy_session.read_text(encoding="utf-8") == "LEGACY-ROOT-SESSION-MARKER"
    assert "LEGACY-ROOT-TIMELINE" in legacy_timeline.read_text(encoding="utf-8")
    assert "LEGACY-ROOT-PROFILE-MARKER" in legacy_profile.read_text(encoding="utf-8")

    # Sessions, timeline, profile, and profile_meta must be isolated.
    session_a = (expected_a / "sessions" / "2026-12-25.md").read_text(encoding="utf-8")
    session_b = (expected_b / "sessions" / "2026-12-25.md").read_text(encoding="utf-8")
    tl_a = json.dumps(json.loads((expected_a / "timeline.json").read_text(encoding="utf-8")))
    tl_b = json.dumps(json.loads((expected_b / "timeline.json").read_text(encoding="utf-8")))
    profile_a = (expected_a / "profile.md").read_text(encoding="utf-8")
    profile_b = (expected_b / "profile.md").read_text(encoding="utf-8")
    assert (expected_a / "profile_meta.json").exists()
    assert (expected_b / "profile_meta.json").exists()

    # Sessions, timeline, profile, and profile_meta must be isolated.
    assert "CONV-REL-A-SECRET" in session_a
    assert "CONV-REL-B-SECRET" not in session_a
    assert "LEGACY-ROOT" not in session_a
    assert "CONV-REL-B-SECRET" in session_b
    assert "CONV-REL-A-SECRET" not in session_b
    assert "LEGACY-ROOT" not in session_b

    assert "agent_development#1" in tl_a
    assert "agent_development#2" not in tl_a
    assert "LEGACY-ROOT" not in tl_a
    assert "agent_development#2" in tl_b
    assert "agent_development#1" not in tl_b
    assert "LEGACY-ROOT" not in tl_b

    assert "agent_development#1" in profile_a
    assert "agent_development#2" not in profile_a
    assert "LEGACY-ROOT" not in profile_a
    assert "agent_development#2" in profile_b
    assert "agent_development#1" not in profile_b
    assert "LEGACY-ROOT" not in profile_b

    # Reader 1: JungianEngine._build_autobiographical_profile_block
    engine_a = JungianEngine.__new__(JungianEngine)
    engine_a.db = db_a
    engine_b = JungianEngine.__new__(JungianEngine)
    engine_b.db = db_b
    block_a = engine_a._build_autobiographical_profile_block(
        agent_instance="jung_v1", relation_id="rel-a", user_id="admin-main"
    )
    block_b = engine_b._build_autobiographical_profile_block(
        agent_instance="jung_v1", relation_id="rel-b", user_id="admin-main"
    )
    assert "agent_development#1" in block_a
    assert "agent_development#2" not in block_a
    assert "LEGACY-ROOT" not in block_a
    assert "agent_development#2" in block_b
    assert "agent_development#1" not in block_b
    assert "LEGACY-ROOT" not in block_b

    # Revoking rel-b must block the profile reader fail-closed.
    relations["rel-b"]["consent_status"] = "revoked"
    assert (
        engine_b._build_autobiographical_profile_block(
            agent_instance="jung_v1", relation_id="rel-b", user_id="admin-main"
        )
        == ""
    )
    relations["rel-b"]["consent_status"] = "granted"

    # Reader 2: engines.expressive_action.handle_compose_essay_draft
    prompts = {}
    llm_stub = types.ModuleType("llm_providers")
    llm_stub.get_llm_response = lambda prompt, temperature=0.6, max_tokens=1500: (
        prompts.__setitem__("last", prompt) or "Ensaio sintetico."
    )
    monkeypatch.setitem(sys.modules, "llm_providers", llm_stub)

    res_a = handle_compose_essay_draft(db_a, {}, "admin-main")
    prompt_a = prompts["last"]
    res_b = handle_compose_essay_draft(db_b, {}, "admin-main")
    prompt_b = prompts["last"]

    assert res_a["status"] == "composed" and res_b["status"] == "composed"
    assert "CONV-REL-A-SECRET" in prompt_a
    assert "agent_development#1" in prompt_a
    assert "CONV-REL-B-SECRET" not in prompt_a
    assert "agent_development#2" not in prompt_a
    assert "LEGACY-ROOT" not in prompt_a
    assert "CONV-REL-B-SECRET" in prompt_b
    assert "agent_development#2" in prompt_b
    assert "CONV-REL-A-SECRET" not in prompt_b
    assert "agent_development#1" not in prompt_b
    assert "LEGACY-ROOT" not in prompt_b
    conn.close()


def test_resolve_agent_diary_dir_preserves_legacy_root_only_without_relation(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    assert resolve_agent_diary_dir(tmp_path, agent_instance="jung_v1", relation_id=None) == tmp_path
    assert (
        resolve_agent_diary_dir(tmp_path, agent_instance="jung_v1", relation_id="rel-a")
        == tmp_path / "instances" / "jung_v1" / "relations" / "rel-a"
    )
    assert (
        resolve_agent_diary_dir(tmp_path, agent_instance="jung_openbot", relation_id=None)
        == tmp_path / "instances" / "jung_openbot"
    )


@pytest.mark.parametrize("bad_rel", ["../escape", "a/b", "a\\b", "..", "."])
def test_resolve_agent_diary_dir_rejects_relation_path_traversal(
    monkeypatch, tmp_path: Path, bad_rel: str
):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    with pytest.raises(ValueError, match="invalid_relation_id_path"):
        resolve_agent_diary_dir(tmp_path, agent_instance="jung_v1", relation_id=bad_rel)
