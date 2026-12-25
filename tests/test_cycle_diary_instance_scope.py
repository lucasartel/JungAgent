"""Offline security regression tests for instance-scoped cycle diaries."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import instance_config
from agent_diary import AgentDiaryWriter, resolve_agent_diary_dir, write_agent_daily_diary
from consciousness_loop import ConsciousnessLoopManager
from core.db.relations import RelationsDatabaseMixin
from engines.instance_consciousness_scheduler import _InstanceDatabaseView


class _MinimalRelationsDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, agent_instance: str = "jung_v1"):
        self.conn = conn
        self.agent_instance = agent_instance
        self._init_relations_schema()


def _create_diary_db(db_path: Path) -> _MinimalRelationsDB:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_instance TEXT,
            cycle_id TEXT,
            phase TEXT,
            status TEXT,
            started_at TEXT,
            completed_at TEXT,
            duration_ms INTEGER,
            input_summary TEXT,
            output_summary TEXT,
            artifacts_created_json TEXT,
            warnings_json TEXT,
            errors_json TEXT,
            metrics_json TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            timestamp TEXT,
            user_input TEXT,
            ai_response TEXT,
            tension_level REAL,
            affective_charge REAL,
            existential_depth REAL,
            platform TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE agent_dreams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            origin_relation_id TEXT,
            created_at TEXT,
            delivered_at TEXT,
            status TEXT,
            symbolic_theme TEXT,
            dream_mood TEXT,
            dream_content TEXT,
            extracted_insight TEXT,
            regulatory_function TEXT,
            compensated_attitude TEXT,
            image_status TEXT,
            image_url TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE rumination_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            agent_instance TEXT,
            relation_id TEXT,
            source_tension_id INTEGER,
            insight_type TEXT,
            symbol_content TEXT,
            question_content TEXT,
            full_message TEXT,
            depth_score REAL,
            novelty_score REAL,
            status TEXT,
            crystallized_at TEXT,
            delivered_at TEXT
        )
        """
    )
    conn.commit()
    return _MinimalRelationsDB(conn, agent_instance="jung_v1")


def _seed_instance_data(db: _MinimalRelationsDB, *, admin_id: str, cycle_id: str):
    cur = db.conn.cursor()
    cur.execute(
        """
        INSERT INTO consciousness_loop_phase_results
        (agent_instance, cycle_id, phase, status, started_at, output_summary)
        VALUES (?, ?, 'dream', 'success', ?, ?)
        """,
        ("jung_v1", cycle_id, f"{cycle_id}T01:00:00", "PHASE-MARKER-V1"),
    )
    cur.execute(
        """
        INSERT INTO consciousness_loop_phase_results
        (agent_instance, cycle_id, phase, status, started_at, output_summary)
        VALUES (?, ?, 'dream', 'success', ?, ?)
        """,
        ("jung_openbot", cycle_id, f"{cycle_id}T01:05:00", "PHASE-MARKER-OPENBOT"),
    )
    cur.execute(
        """
        INSERT INTO conversations
        (user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (?, 'jung_v1', NULL, ?, 'CONV-V1', 'RESP-V1', 'telegram')
        """,
        (admin_id, f"{cycle_id}T10:00:00"),
    )
    cur.execute(
        """
        INSERT INTO conversations
        (user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (?, NULL, NULL, ?, 'CONV-LEGACY-NULL', 'RESP-LEGACY-NULL', 'telegram')
        """,
        (admin_id, f"{cycle_id}T10:01:00"),
    )
    cur.execute(
        """
        INSERT INTO conversations
        (user_id, agent_instance, relation_id, timestamp, user_input, ai_response, platform)
        VALUES (?, 'jung_openbot', NULL, ?, 'CONV-OPENBOT', 'RESP-OPENBOT', 'openbot')
        """,
        (admin_id, f"{cycle_id}T10:02:00"),
    )
    cur.execute(
        """
        INSERT INTO agent_dreams
        (user_id, agent_instance, origin_relation_id, created_at, status, symbolic_theme, dream_content)
        VALUES (?, 'jung_v1', NULL, ?, 'generated', 'DREAM-V1', 'CONTENT-V1')
        """,
        (admin_id, f"{cycle_id}T01:00:00"),
    )
    cur.execute(
        """
        INSERT INTO agent_dreams
        (user_id, agent_instance, origin_relation_id, created_at, status, symbolic_theme, dream_content)
        VALUES (?, 'jung_openbot', NULL, ?, 'generated', 'DREAM-OPENBOT', 'CONTENT-OPENBOT')
        """,
        (admin_id, f"{cycle_id}T01:05:00"),
    )
    cur.execute(
        """
        INSERT INTO rumination_insights
        (user_id, agent_instance, relation_id, insight_type, symbol_content, full_message, status, crystallized_at)
        VALUES (?, 'jung_v1', NULL, 'symbol', 'INSIGHT-V1', 'MSG-V1', 'ready', ?)
        """,
        (admin_id, f"{cycle_id}T04:00:00"),
    )
    cur.execute(
        """
        INSERT INTO rumination_insights
        (user_id, agent_instance, relation_id, insight_type, symbol_content, full_message, status, crystallized_at)
        VALUES (?, 'jung_openbot', NULL, 'symbol', 'INSIGHT-OPENBOT', 'MSG-OPENBOT', 'ready', ?)
        """,
        (admin_id, f"{cycle_id}T04:05:00"),
    )
    db.conn.commit()


def test_explicit_default_instance_claim_fails_closed_on_bound_view(monkeypatch, tmp_path):
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")

    db = _create_diary_db(tmp_path / "mismatch.sqlite")
    bound_openbot = _InstanceDatabaseView(db, "jung_openbot")

    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        write_agent_daily_diary(
            bound_openbot,
            cycle_id="2026-12-25",
            base_dir=tmp_path / "diary",
            user_id="admin-main",
            agent_instance="jung_v1",
            regenerate_profile=False,
            evaluate_development=False,
        )
    db.conn.close()


def test_omitted_instance_uses_bound_view_instance_and_separates_files(monkeypatch, tmp_path):
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")

    db = _create_diary_db(tmp_path / "isolated.sqlite")
    _seed_instance_data(db, admin_id="admin-main", cycle_id="2026-12-25")
    diary_root = tmp_path / "agent"

    bound_v1 = _InstanceDatabaseView(db, "jung_v1")
    bound_openbot = _InstanceDatabaseView(db, "jung_openbot")

    res_v1 = write_agent_daily_diary(
        bound_v1,
        cycle_id="2026-12-25",
        base_dir=diary_root,
        regenerate_profile=False,
        evaluate_development=False,
    )
    res_openbot = write_agent_daily_diary(
        bound_openbot,
        cycle_id="2026-12-25",
        base_dir=diary_root,
        regenerate_profile=False,
        evaluate_development=False,
    )

    path_v1 = Path(res_v1["session_path"])
    path_openbot = Path(res_openbot["session_path"])
    assert path_v1 == diary_root / "sessions" / "2026-12-25.md"
    assert path_openbot == diary_root / "instances" / "jung_openbot" / "sessions" / "2026-12-25.md"
    assert path_v1 != path_openbot

    text_v1 = path_v1.read_text(encoding="utf-8")
    text_openbot = path_openbot.read_text(encoding="utf-8")
    assert "PHASE-MARKER-V1" in text_v1
    assert "PHASE-MARKER-OPENBOT" not in text_v1
    assert "CONV-OPENBOT" not in text_v1
    assert "DREAM-OPENBOT" not in text_v1
    assert "INSIGHT-OPENBOT" not in text_v1
    assert "MSG-OPENBOT" not in text_v1

    assert "PHASE-MARKER-OPENBOT" in text_openbot
    assert "PHASE-MARKER-V1" not in text_openbot
    assert "CONV-V1" not in text_openbot
    assert "CONV-LEGACY-NULL" not in text_openbot
    assert "DREAM-V1" not in text_openbot
    assert "INSIGHT-V1" not in text_openbot
    assert "MSG-V1" not in text_openbot
    assert "CONV-OPENBOT" in text_openbot
    assert "DREAM-OPENBOT" in text_openbot
    assert "MSG-OPENBOT" in text_openbot
    db.conn.close()


def test_loop_write_cycle_diary_passes_instance_and_admin(monkeypatch, tmp_path):
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")

    db = _create_diary_db(tmp_path / "loop_diary.sqlite")
    _seed_instance_data(db, admin_id="admin-main", cycle_id="2026-12-25")
    bound_openbot = _InstanceDatabaseView(db, "jung_openbot")

    manager = ConsciousnessLoopManager.__new__(ConsciousnessLoopManager)
    manager.db = bound_openbot
    manager.agent_instance = "jung_openbot"
    manager.admin_user_id = "admin-main"

    captured = {}
    import agent_diary

    real_write = agent_diary.write_agent_daily_diary

    def _spy(db_conn, cycle_id=None, **kwargs):
        captured["cycle_id"] = cycle_id
        captured["user_id"] = kwargs.get("user_id")
        captured["agent_instance"] = kwargs.get("agent_instance")
        return real_write(
            db_conn,
            cycle_id=cycle_id,
            base_dir=tmp_path / "agent",
            regenerate_profile=False,
            evaluate_development=False,
            **kwargs,
        )

    monkeypatch.setattr(agent_diary, "write_agent_daily_diary", _spy)

    result = manager._write_cycle_diary("2026-12-25")
    assert result is not None
    assert result["success"] is True
    assert captured == {
        "cycle_id": "2026-12-25",
        "user_id": "admin-main",
        "agent_instance": "jung_openbot",
    }
    assert Path(result["session_path"]) == tmp_path / "agent" / "instances" / "jung_openbot" / "sessions" / "2026-12-25.md"
    db.conn.close()


def test_non_admin_without_relation_stays_fail_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")

    db = _create_diary_db(tmp_path / "fail_closed.sqlite")
    bound_openbot = _InstanceDatabaseView(db, "jung_openbot")
    writer = AgentDiaryWriter(
        bound_openbot,
        base_dir=tmp_path / "agent",
        user_id="stranger-no-relation",
        agent_instance="jung_openbot",
    )

    with pytest.raises(ValueError, match="relation_scope_required_for_production"):
        writer.write_daily_entry("2026-12-25", regenerate_profile=False, evaluate_development=False)

    assert not (tmp_path / "agent" / "instances" / "jung_openbot" / "sessions" / "2026-12-25.md").exists()
    db.conn.close()


@pytest.mark.parametrize("bad_instance", ["../escape", "a/b", "a\\b", "..", "."])
def test_resolve_agent_diary_dir_rejects_path_traversal(monkeypatch, tmp_path, bad_instance):
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    with pytest.raises(ValueError, match="invalid_agent_instance_path"):
        resolve_agent_diary_dir(tmp_path, agent_instance=bad_instance)


def test_autobiographical_profile_block_isolates_instances_and_rejects_mismatch(monkeypatch, tmp_path):
    import sys
    import types

    if "openai" not in sys.modules or not hasattr(sys.modules["openai"], "OpenAI"):
        stub = types.ModuleType("openai")
        stub.OpenAI = object
        monkeypatch.setitem(sys.modules, "openai", stub)

    from core.engine import JungianEngine

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")
    monkeypatch.setenv("AGENT_INSTANCE", "jung_v1")
    monkeypatch.setenv("AGENT_DIARY_DIR", str(tmp_path / "agent"))

    root_dir = tmp_path / "agent"
    openbot_dir = root_dir / "instances" / "jung_openbot"
    root_dir.mkdir(parents=True)
    openbot_dir.mkdir(parents=True)

    (root_dir / "profile.md").write_text(
        "## Quem eu era\nPROFILE-V1-UNIQUE memoria consolidada suficientemente longa para leitura autobiografica.\n",
        encoding="utf-8",
    )
    (openbot_dir / "profile.md").write_text(
        "## Quem eu era\nPROFILE-OPENBOT-UNIQUE memoria consolidada suficientemente longa para leitura autobiografica.\n",
        encoding="utf-8",
    )

    db = _create_diary_db(tmp_path / "profile_iso.sqlite")
    engine_v1 = JungianEngine.__new__(JungianEngine)
    engine_v1.db = _InstanceDatabaseView(db, "jung_v1")
    engine_openbot = JungianEngine.__new__(JungianEngine)
    engine_openbot.db = _InstanceDatabaseView(db, "jung_openbot")

    block_v1 = engine_v1._build_autobiographical_profile_block()
    block_openbot = engine_openbot._build_autobiographical_profile_block()
    assert "PROFILE-V1-UNIQUE" in block_v1
    assert "PROFILE-OPENBOT-UNIQUE" not in block_v1
    assert "PROFILE-OPENBOT-UNIQUE" in block_openbot
    assert "PROFILE-V1-UNIQUE" not in block_openbot

    with pytest.raises(ValueError, match="agent_instance_authentication_mismatch"):
        engine_openbot._build_autobiographical_profile_block(agent_instance="jung_v1")

    (openbot_dir / "profile.md").unlink()
    assert engine_openbot._build_autobiographical_profile_block() == ""
    db.conn.close()


def test_compose_essay_draft_reads_only_authorized_instance_dir(monkeypatch, tmp_path):
    import sys
    import types

    from engines.expressive_action import handle_compose_essay_draft

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-main")
    monkeypatch.setenv("AGENT_INSTANCE", "jung_v1")
    monkeypatch.setenv("AGENT_DIARY_DIR", str(tmp_path / "agent"))

    db = _create_diary_db(tmp_path / "essay_iso.sqlite")
    db.conn.execute(
        """
        CREATE TABLE work_artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT, title TEXT, excerpt TEXT, body TEXT,
            content_type TEXT, voice_mode TEXT, editorial_note TEXT,
            org_id TEXT, agent_instance TEXT, origin_class TEXT,
            origin_relation_id TEXT, created_at DATETIME, updated_at DATETIME
        )
        """
    )
    db.conn.commit()

    root_dir = tmp_path / "agent"
    openbot_dir = root_dir / "instances" / "jung_openbot"
    (root_dir / "sessions").mkdir(parents=True)
    (openbot_dir / "sessions").mkdir(parents=True)

    (root_dir / "profile.md").write_text("V1-PROFILE-MARKER", encoding="utf-8")
    (root_dir / "timeline.json").write_text('[{"event": "V1-TIMELINE-MARKER"}]', encoding="utf-8")
    (root_dir / "sessions" / "2026-12-25.md").write_text("V1-DIARY-MARKER", encoding="utf-8")

    (openbot_dir / "profile.md").write_text("OPENBOT-PROFILE-MARKER", encoding="utf-8")
    (openbot_dir / "timeline.json").write_text('[{"event": "OPENBOT-TIMELINE-MARKER"}]', encoding="utf-8")
    (openbot_dir / "sessions" / "2026-12-25.md").write_text("OPENBOT-DIARY-MARKER", encoding="utf-8")

    prompts = {}
    llm_stub = types.ModuleType("llm_providers")

    def _capture_llm(prompt, temperature=0.6, max_tokens=1500):
        prompts["last"] = prompt
        return "Ensaio de teste."

    llm_stub.get_llm_response = _capture_llm
    monkeypatch.setitem(sys.modules, "llm_providers", llm_stub)

    res_v1 = handle_compose_essay_draft(_InstanceDatabaseView(db, "jung_v1"), {}, "admin-main")
    prompt_v1 = prompts["last"]
    res_openbot = handle_compose_essay_draft(_InstanceDatabaseView(db, "jung_openbot"), {}, "admin-main")
    prompt_openbot = prompts["last"]
    res_empty = handle_compose_essay_draft(_InstanceDatabaseView(db, "jung_empty"), {}, "admin-main")
    prompt_empty = prompts["last"]

    assert res_v1["status"] == "composed"
    assert res_openbot["status"] == "composed"
    assert res_empty["status"] == "composed"

    for marker in ("V1-PROFILE-MARKER", "V1-TIMELINE-MARKER", "V1-DIARY-MARKER"):
        assert marker in prompt_v1
        assert marker not in prompt_openbot
        assert marker not in prompt_empty
    for marker in ("OPENBOT-PROFILE-MARKER", "OPENBOT-TIMELINE-MARKER", "OPENBOT-DIARY-MARKER"):
        assert marker in prompt_openbot
        assert marker not in prompt_v1
        assert marker not in prompt_empty
    db.conn.close()


def test_resolve_agent_diary_dir_is_stable_across_processes_sharing_root(tmp_path):
    import json
    import os
    import subprocess
    import sys
    import textwrap

    shared_root = tmp_path / "agent"
    repo_root = str(Path(__file__).resolve().parents[1])

    child_code = textwrap.dedent(
        """
        import json
        import os
        from pathlib import Path
        import agent_diary
        import instance_config

        root = Path(os.environ["TEST_SHARED_ROOT"])
        proc_inst = os.environ["AGENT_INSTANCE"]
        marker = os.environ.get("TEST_WRITE_MARKER")
        own = agent_diary.resolve_agent_diary_dir(root)
        explicit = agent_diary.resolve_agent_diary_dir(root, agent_instance=proc_inst)
        v1 = agent_diary.resolve_agent_diary_dir(root, agent_instance="jung_v1")
        openbot = agent_diary.resolve_agent_diary_dir(root, agent_instance="jung_openbot")
        if marker:
            own.mkdir(parents=True, exist_ok=True)
            (own / "profile.md").write_text(marker, encoding="utf-8")
        profile_file = own / "profile.md"
        print(json.dumps({
            "default_instance": instance_config.DEFAULT_AGENT_INSTANCE,
            "process_instance": instance_config.AGENT_INSTANCE,
            "own": str(own),
            "explicit": str(explicit),
            "v1": str(v1),
            "openbot": str(openbot),
            "own_profile": profile_file.read_text(encoding="utf-8") if profile_file.exists() else None,
        }))
        """
    )

    def _run_in_process(process_instance: str, write_marker: str | None = None) -> dict:
        env = os.environ.copy()
        env["AGENT_INSTANCE"] = process_instance
        env["INSTANCE_ID"] = process_instance
        env["AGENT_DIARY_DIR"] = str(shared_root)
        env["ADMIN_USER_ID"] = "admin-main"
        env["TEST_SHARED_ROOT"] = str(shared_root)
        if write_marker is not None:
            env["TEST_WRITE_MARKER"] = write_marker
        else:
            env.pop("TEST_WRITE_MARKER", None)
        proc = subprocess.run(
            [sys.executable, "-c", child_code],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout.strip().splitlines()[-1])

    proc_v1 = _run_in_process("jung_v1", write_marker="PROC-V1-MARKER")
    proc_openbot = _run_in_process("jung_openbot", write_marker="PROC-OPENBOT-MARKER")
    proc_other = _run_in_process("jung_alpha", write_marker="PROC-ALPHA-MARKER")

    expected_v1 = str(shared_root)
    expected_openbot = str(shared_root / "instances" / "jung_openbot")
    expected_alpha = str(shared_root / "instances" / "jung_alpha")

    for res in (proc_v1, proc_openbot, proc_other):
        assert res["default_instance"] == "jung_v1"
        assert res["v1"] == expected_v1
        assert res["openbot"] == expected_openbot

    assert proc_v1["own"] == expected_v1
    assert proc_v1["explicit"] == expected_v1
    assert proc_openbot["own"] == expected_openbot
    assert proc_openbot["explicit"] == expected_openbot
    assert proc_other["own"] == expected_alpha
    assert proc_other["explicit"] == expected_alpha

    assert proc_v1["own_profile"] == "PROC-V1-MARKER"
    assert proc_openbot["own_profile"] == "PROC-OPENBOT-MARKER"
    assert proc_other["own_profile"] == "PROC-ALPHA-MARKER"

    # Re-read in both processes to confirm neither overwrote or read the other's file.
    reread_v1 = _run_in_process("jung_v1")
    reread_openbot = _run_in_process("jung_openbot")
    assert reread_v1["own_profile"] == "PROC-V1-MARKER"
    assert reread_openbot["own_profile"] == "PROC-OPENBOT-MARKER"


def test_resolve_agent_diary_dir_fails_closed_without_canonical_root(monkeypatch, tmp_path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    assert (
        resolve_agent_diary_dir(tmp_path, agent_instance="jung_v1")
        == tmp_path / "instances" / "jung_v1"
    )
    assert (
        resolve_agent_diary_dir(tmp_path, agent_instance=None)
        == tmp_path / "instances" / "jung_v1"
    )
