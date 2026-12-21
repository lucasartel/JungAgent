"""Cross-instance isolation tests for saber_release, expressar_release,
WorldConsciousnessFetcher._resolve_will_state, and HobbyArtEngine._latest_will.

These tests intentionally do NOT mock WorldConsciousnessFetcher itself: cache,
history, provenance (knowledge_gaps), and will_state reads run against real
temp files and a real SQLite database with AGENT_INSTANCE pinned to jung_v1.
Only external network/LLM boundaries are stubbed.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from engines.instance_consciousness_scheduler import _InstanceDatabaseView
from hobby_art_engine import HobbyArtEngine
from tests.m2_transport_identity_support import HybridDatabaseManager
from will_pressure import WillPressureEngine
from world_consciousness import WorldConsciousnessFetcher


def _make_real_db(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "jung_hybrid.db"
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    monkeypatch.setenv("SQLITE_DB_PATH", str(db_file))
    monkeypatch.setenv("AGENT_INSTANCE", "jung_v1")

    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(db_file), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = "jung_v1"
    db._init_sqlite_schema()

    for inst, uid in (("jung_v1", "admin-shared"), ("jung_openbot", "admin-shared")):
        db.register_agent_instance(instance_id=inst, display_name=inst, host_kind="native")
    db.conn.execute(
        "INSERT OR REPLACE INTO users (user_id, user_name, platform, platform_id) VALUES (?, ?, 'openbot', ?)",
        ("admin-shared", "Admin", "chat-admin"),
    )
    rel_v1 = db.register_agent_relation(
        agent_instance="jung_v1",
        participant_user_id="admin-shared",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    rel_ob = db.register_agent_relation(
        agent_instance="jung_openbot",
        participant_user_id="admin-shared",
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )
    db.conn.execute(
        """CREATE TABLE IF NOT EXISTS rumination_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            relation_id TEXT,
            symbol_content TEXT,
            question_content TEXT,
            full_message TEXT
        )"""
    )
    db.conn.commit()
    return db, db_file, rel_v1, rel_ob


def _insert_will_state(
    db,
    *,
    user_id: str,
    cycle_id: str,
    agent_instance: str,
    relation_id: str | None,
    scope_kind: str,
    dominant_will: str,
    marker: str,
) -> int:
    cols = {row[1] for row in db.conn.execute("PRAGMA table_info(agent_will_states)")}
    base = {
        "user_id": user_id,
        "cycle_id": cycle_id,
        "phase": "will",
        "dominant_will": dominant_will,
        "secondary_will": "expressar" if dominant_will == "saber" else "saber",
        "will_conflict": f"conflito-{marker}",
        "attention_bias_note": f"vies-{marker}",
        "daily_text": f"texto-{marker}",
    }
    if "agent_instance" in cols:
        base["agent_instance"] = agent_instance
    if "relation_id" in cols:
        base["relation_id"] = relation_id
    if "scope_kind" in cols:
        base["scope_kind"] = scope_kind
    names = list(base.keys())
    cur = db.conn.execute(
        f"INSERT INTO agent_will_states ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
        tuple(base[n] for n in names),
    )
    db.conn.commit()
    return int(cur.lastrowid)


def _stub_external_world_io(monkeypatch):
    import firecrawl_client
    import world_consciousness as wc_mod

    monkeypatch.setattr(wc_mod.WorldConsciousnessFetcher, "_fetch_area_news", lambda self, dynamic_queries=None: {})
    monkeypatch.setattr(wc_mod.WorldConsciousnessFetcher, "_llm_enrich_lucidity", lambda self, state: {})
    monkeypatch.setattr(
        wc_mod.WorldConsciousnessFetcher,
        "_probe_knowledge_source",
        lambda self, gap, will_state, cached: {
            "knowledge_source_decision": "latent_sufficient",
            "knowledge_findings": f"achado-{self.agent_instance}",
        },
    )

    class _DisabledFirecrawl:
        enabled = False

        def is_available(self):
            return False

    monkeypatch.setattr(firecrawl_client, "get_firecrawl_client", lambda *_a, **_k: _DisabledFirecrawl())


def test_saber_release_does_not_cross_write_cache_history_or_gaps(tmp_path, monkeypatch):
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-shared")
    _stub_external_world_io(monkeypatch)

    db, _db_file, rel_v1, rel_ob = _make_real_db(tmp_path, monkeypatch)
    # Keep the module singleton pinned to jung_v1 just like production.
    import world_consciousness as wc_mod

    singleton = WorldConsciousnessFetcher(cache_dir=str(tmp_path), agent_instance="jung_v1")
    monkeypatch.setattr(wc_mod, "world_consciousness", singleton)

    will_v1_id = _insert_will_state(
        db,
        user_id="admin-shared",
        cycle_id="2026-12-21",
        agent_instance="jung_v1",
        relation_id=rel_v1,
        scope_kind="relation",
        dominant_will="saber",
        marker="MARKER_V1_ONLY",
    )
    will_ob_id = _insert_will_state(
        db,
        user_id="admin-shared",
        cycle_id="2026-12-21",
        agent_instance="jung_openbot",
        relation_id=rel_ob,
        scope_kind="relation",
        dominant_will="saber",
        marker="MARKER_OPENBOT_ONLY",
    )

    try:
        # 1) saber_release for jung_openbot writes ONLY jung_openbot files/rows.
        scoped_ob = _InstanceDatabaseView(db, "jung_openbot")
        eng_ob = WillPressureEngine(scoped_ob, threshold=51, agent_instance="jung_openbot")
        res_ob = eng_ob._execute_saber_release(
            "admin-shared",
            "2026-12-21",
            scope={
                "agent_instance": "jung_openbot",
                "scope_kind": "relation",
                "relation_id": rel_ob,
            },
        )
        assert res_ob["success"] is True

        ob_cache = tmp_path / "world_state_cache.jung_openbot.json"
        ob_history = tmp_path / "world_state_history.jung_openbot.jsonl"
        v1_cache = tmp_path / "world_state_cache.jung_v1.json"
        v1_history = tmp_path / "world_state_history.jung_v1.jsonl"
        legacy_cache = tmp_path / "world_state_cache.json"

        assert ob_cache.exists(), "jung_openbot must write its own cache file"
        assert ob_history.exists(), "jung_openbot must write its own history file"
        assert not v1_cache.exists(), "jung_openbot must NOT write jung_v1 cache"
        assert not v1_history.exists(), "jung_openbot must NOT write jung_v1 history"
        assert not legacy_cache.exists(), "jung_openbot must NOT write legacy cache"

        ob_payload = json.loads(ob_cache.read_text(encoding="utf-8"))
        assert ob_payload["agent_instance"] == "jung_openbot"
        assert ob_payload["will_signature"] == str(will_ob_id)
        assert "MARKER_V1_ONLY" not in json.dumps(ob_payload)

        ob_hist_lines = [json.loads(line) for line in ob_history.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(ob_hist_lines) == 1
        assert ob_hist_lines[0]["agent_instance"] == "jung_openbot"

        gaps_after_ob = [
            dict(r)
            for r in db.conn.execute("SELECT agent_instance, source_refs_json FROM knowledge_gaps").fetchall()
        ]
        assert gaps_after_ob, "expected saber_release to persist a knowledge gap"
        assert all(g["agent_instance"] == "jung_openbot" for g in gaps_after_ob)
        assert all(f"will#{will_ob_id}" in (g["source_refs_json"] or "") for g in gaps_after_ob)
        assert all(f"will#{will_v1_id}" not in (g["source_refs_json"] or "") for g in gaps_after_ob)

        ob_cache_before_v1 = ob_cache.read_text(encoding="utf-8")
        ob_hist_before_v1 = ob_history.read_text(encoding="utf-8")

        # 2) saber_release for jung_v1 writes ONLY jung_v1 files/rows.
        scoped_v1 = _InstanceDatabaseView(db, "jung_v1")
        eng_v1 = WillPressureEngine(scoped_v1, threshold=51, agent_instance="jung_v1")
        res_v1 = eng_v1._execute_saber_release(
            "admin-shared",
            "2026-12-21",
            scope={
                "agent_instance": "jung_v1",
                "scope_kind": "relation",
                "relation_id": rel_v1,
            },
        )
        assert res_v1["success"] is True
        assert v1_cache.exists()
        assert v1_history.exists()

        v1_payload = json.loads(v1_cache.read_text(encoding="utf-8"))
        assert v1_payload["agent_instance"] == "jung_v1"
        assert v1_payload["will_signature"] == str(will_v1_id)
        assert "MARKER_OPENBOT_ONLY" not in json.dumps(v1_payload)

        assert ob_cache.read_text(encoding="utf-8") == ob_cache_before_v1
        assert ob_history.read_text(encoding="utf-8") == ob_hist_before_v1

        all_gaps = [
            dict(r)
            for r in db.conn.execute("SELECT agent_instance, source_refs_json FROM knowledge_gaps").fetchall()
        ]
        v1_gaps = [g for g in all_gaps if g["agent_instance"] == "jung_v1"]
        ob_gaps = [g for g in all_gaps if g["agent_instance"] == "jung_openbot"]
        assert v1_gaps and all(f"will#{will_v1_id}" in (g["source_refs_json"] or "") for g in v1_gaps)
        assert len(ob_gaps) == len(gaps_after_ob)
    finally:
        db.conn.close()


def test_expressar_release_scopes_world_fetcher_and_hobby_will_state(tmp_path, monkeypatch):
    import hobby_art_engine
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-shared")
    monkeypatch.setattr(hobby_art_engine, "IMAGE_GENERATION_ENABLED", False)
    _stub_external_world_io(monkeypatch)

    db, _db_file, rel_v1, rel_ob = _make_real_db(tmp_path, monkeypatch)
    _insert_will_state(
        db,
        user_id="admin-shared",
        cycle_id="2026-12-21",
        agent_instance="jung_v1",
        relation_id=rel_v1,
        scope_kind="relation",
        dominant_will="expressar",
        marker="SECRET_V1_EXPRESSAR",
    )
    will_ob_id = _insert_will_state(
        db,
        user_id="admin-shared",
        cycle_id="2026-12-21",
        agent_instance="jung_openbot",
        relation_id=rel_ob,
        scope_kind="relation",
        dominant_will="expressar",
        marker="ONLY_OPENBOT_EXPRESSAR",
    )

    seen_inspirations = []

    def fake_compose(self, inspirations):
        seen_inspirations.append(inspirations)
        return {"title": "Peca", "summary": "Sintese"}

    monkeypatch.setattr(HobbyArtEngine, "_compose_textual_art_payload", fake_compose)

    try:
        scoped_ob = _InstanceDatabaseView(db, "jung_openbot")
        eng_ob = WillPressureEngine(scoped_ob, threshold=51, agent_instance="jung_openbot")
        res = eng_ob._execute_expressar_release(
            "admin-shared",
            "2026-12-21",
            scope={
                "agent_instance": "jung_openbot",
                "scope_kind": "relation",
                "relation_id": rel_ob,
            },
        )
        assert res["success"] is True
        assert len(seen_inspirations) == 1
        will_seen = seen_inspirations[0]["will"]
        assert "ONLY_OPENBOT_EXPRESSAR" in (will_seen.get("daily_text") or "")
        assert "SECRET_V1_EXPRESSAR" not in json.dumps(seen_inspirations[0])

        ob_cache = tmp_path / "world_state_cache.jung_openbot.json"
        v1_cache = tmp_path / "world_state_cache.jung_v1.json"
        assert ob_cache.exists()
        assert not v1_cache.exists()
        ob_payload = json.loads(ob_cache.read_text(encoding="utf-8"))
        assert ob_payload["agent_instance"] == "jung_openbot"
        assert ob_payload["will_signature"] == str(will_ob_id)
    finally:
        db.conn.close()


def test_resolve_will_state_and_hobby_latest_will_do_not_leak_v1_into_openbot(tmp_path, monkeypatch):
    import instance_config

    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_v1")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", "admin-shared")

    db, _db_file, rel_v1, rel_ob = _make_real_db(tmp_path, monkeypatch)
    # Seed ONLY jung_v1 global + relation will states; jung_openbot has NONE.
    _insert_will_state(
        db,
        user_id="admin-shared",
        cycle_id="2026-12-21",
        agent_instance="jung_v1",
        relation_id=None,
        scope_kind="global",
        dominant_will="saber",
        marker="V1_GLOBAL_SECRET",
    )
    _insert_will_state(
        db,
        user_id="admin-shared",
        cycle_id="2026-12-21",
        agent_instance="jung_v1",
        relation_id=rel_v1,
        scope_kind="relation",
        dominant_will="expressar",
        marker="V1_REL_SECRET",
    )

    try:
        wc_ob = WorldConsciousnessFetcher(cache_dir=str(tmp_path), agent_instance="jung_openbot")
        resolved_ob = wc_ob._resolve_will_state(None)
        assert "V1_GLOBAL_SECRET" not in json.dumps(resolved_ob)
        assert "V1_REL_SECRET" not in json.dumps(resolved_ob)
        assert resolved_ob.get("daily_text") is None

        wc_v1 = WorldConsciousnessFetcher(cache_dir=str(tmp_path), agent_instance="jung_v1")
        resolved_v1 = wc_v1._resolve_will_state(None)
        assert resolved_v1.get("daily_text") == "texto-V1_GLOBAL_SECRET"

        scoped_ob = _InstanceDatabaseView(db, "jung_openbot")
        art_ob = HobbyArtEngine(scoped_ob, agent_instance="jung_openbot")
        hobby_will_ob = art_ob._latest_will(
            "admin-shared",
            scope={
                "agent_instance": "jung_openbot",
                "scope_kind": "relation",
                "relation_id": rel_ob,
            },
        )
        assert hobby_will_ob is None or "V1_" not in json.dumps(hobby_will_ob)
    finally:
        db.conn.close()
