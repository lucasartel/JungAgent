"""Regression tests for S3: scoped interiority_experiences feed into relacionar pressure."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.db.interiority_store import ensure_schema as ensure_interiority_schema
from engines.circadian_interiority_bridge import summarize_recent_for_pressure
from tests.m2_transport_identity_support import _db
from will_pressure import WillPressureEngine


USER_V1 = "admin-v1"
USER_V2 = "admin-v2"
CYCLE = "2026-12-21"


def _ensure_pressure_dep_tables(db):
    db.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS rumination_tensions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, status TEXT,
            intensity REAL, relation_id TEXT, agent_instance TEXT, scope_kind TEXT
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, platform TEXT,
            tension_level REAL, affective_charge REAL, existential_depth REAL,
            timestamp TEXT, relation_id TEXT, agent_instance TEXT, scope_kind TEXT
        );
        CREATE TABLE IF NOT EXISTS consciousness_loop_phase_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT, cycle_id TEXT, phase TEXT, status TEXT
        );
        CREATE TABLE IF NOT EXISTS agent_dreams (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, symbolic_theme TEXT,
            extracted_insight TEXT, relation_id TEXT, agent_instance TEXT, scope_kind TEXT
        );
        CREATE TABLE IF NOT EXISTS agent_meta_consciousness (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, agent_instance TEXT
        );
        """
    )
    db.conn.commit()


def _seed_instance_and_relation(db, instance_id: str, user_id: str, *, last_seen: str | None = None) -> str:
    _ensure_pressure_dep_tables(db)
    db.register_agent_instance(
        instance_id=instance_id,
        display_name=instance_id,
        host_kind="native",
    )
    db.conn.execute(
        "INSERT OR REPLACE INTO users (user_id, user_name, last_seen) VALUES (?, ?, ?)",
        (user_id, f"User {user_id}", last_seen),
    )
    db.conn.commit()
    return db.register_agent_relation(
        agent_instance=instance_id,
        participant_user_id=user_id,
        relation_type="operator",
        role="admin",
        status="active",
        consent_status="granted",
    )


def _insert_experience(
    db,
    *,
    instance_id: str,
    user_id: str,
    relation_id: str,
    key: str,
    created_at: datetime,
    lifecycle_state: str = "admitted",
    content: str = "private experience",
):
    ensure_interiority_schema(db)
    iso = created_at.astimezone(timezone.utc).isoformat()
    db.conn.execute(
        """INSERT INTO interiority_experiences (
            agent_instance, user_id, origin_relation_id, origin_class,
            idempotency_key, content, lifecycle_state, created_at, updated_at
        ) VALUES (?, ?, ?, 'relation_admin', ?, ?, ?, ?, ?)""",
        (instance_id, user_id, relation_id, key, content, lifecycle_state, iso, iso),
    )
    db.conn.commit()


def test_interiority_silence_and_recent_contact_update_relacionar_pressure(tmp_path):
    now = datetime(2026, 12, 21, 15, 0, 0)
    now_utc = now.replace(tzinfo=timezone.utc)
    db = _db(tmp_path)
    try:
        rel_v1 = _seed_instance_and_relation(db, "jung_v1", USER_V1, last_seen=None)

        # 1. Prolonged silence (18h since last admitted experience, users.last_seen is None).
        _insert_experience(
            db,
            instance_id="jung_v1",
            user_id=USER_V1,
            relation_id=rel_v1,
            key="exp-old-1",
            created_at=now_utc - timedelta(hours=18),
        )
        db.agent_instance = "jung_v1"
        engine = WillPressureEngine(db, agent_instance="jung_v1")
        engine._utcnow = lambda: now
        state = engine._get_or_create_state(USER_V1, CYCLE, relation_id=rel_v1, agent_instance="jung_v1")
        engine._update_state(state["id"], relacionar_pressure=10.0)

        after_silence = engine.recalculate_pressure(
            USER_V1, CYCLE, relation_id=rel_v1, agent_instance="jung_v1"
        )
        # 18h // 6 = 3 buckets -> +30.0 (10.0 -> 40.0), no recent-contact reduction.
        assert after_silence["relacionar_pressure"] == pytest.approx(40.0)
        assert any("silencio prolongado" in r for r in after_silence["accumulation_reasons"])

        # 2. Recent admitted experience (1h ago) stops silence spike and lowers pressure (-8.0).
        _insert_experience(
            db,
            instance_id="jung_v1",
            user_id=USER_V1,
            relation_id=rel_v1,
            key="exp-recent-1",
            created_at=now_utc - timedelta(hours=1),
        )
        after_contact = engine.recalculate_pressure(
            USER_V1, CYCLE, relation_id=rel_v1, agent_instance="jung_v1"
        )
        assert after_contact["relacionar_pressure"] == pytest.approx(32.0)
        assert any("conversa recente" in r for r in after_contact["accumulation_reasons"])

        # 3. Four admitted experiences in last 12h trigger both <=3h (-8) and >=4 recent (-6) reductions.
        for idx in range(2, 5):
            _insert_experience(
                db,
                instance_id="jung_v1",
                user_id=USER_V1,
                relation_id=rel_v1,
                key=f"exp-recent-{idx}",
                created_at=now_utc - timedelta(minutes=20 * idx),
            )
        after_burst = engine.recalculate_pressure(
            USER_V1, CYCLE, relation_id=rel_v1, agent_instance="jung_v1"
        )
        assert after_burst["relacionar_pressure"] == pytest.approx(18.0)

        # Summary helper never exposes experience content.
        summary = summarize_recent_for_pressure(
            db, agent_instance="jung_v1", relation_id=rel_v1, admin_user_id=USER_V1, hours=12, now=now
        )
        assert set(summary.keys()) == {"latest_created_at", "recent_count"}
        assert summary["recent_count"] == 4
    finally:
        db.conn.close()


def test_interiority_pressure_is_strictly_isolated_between_v1_and_v2(tmp_path):
    now = datetime(2026, 12, 21, 15, 0, 0)
    now_utc = now.replace(tzinfo=timezone.utc)
    db = _db(tmp_path)
    try:
        stale_seen = (now - timedelta(hours=24)).isoformat()
        rel_v1 = _seed_instance_and_relation(db, "jung_v1", USER_V1, last_seen=stale_seen)
        rel_v2 = _seed_instance_and_relation(db, "jung_v2", USER_V2, last_seen=stale_seen)

        # jung_v2 has fresh admitted experiences and jung_v1 has only a refused one.
        for idx in range(5):
            _insert_experience(
                db,
                instance_id="jung_v2",
                user_id=USER_V2,
                relation_id=rel_v2,
                key=f"v2-exp-{idx}",
                created_at=now_utc - timedelta(minutes=30),
            )
        _insert_experience(
            db,
            instance_id="jung_v1",
            user_id=USER_V1,
            relation_id=rel_v1,
            key="v1-refused",
            created_at=now_utc - timedelta(minutes=10),
            lifecycle_state="refused",
        )

        # Cross-relation experience written under jung_v1 with jung_v2's relation_id is ignored.
        _insert_experience(
            db,
            instance_id="jung_v1",
            user_id=USER_V1,
            relation_id=rel_v2,
            key="v1-wrong-rel",
            created_at=now_utc - timedelta(minutes=5),
        )

        db.agent_instance = "jung_v1"
        eng_v1 = WillPressureEngine(db, agent_instance="jung_v1")
        eng_v1._utcnow = lambda: now
        s1 = eng_v1._get_or_create_state(USER_V1, CYCLE, relation_id=rel_v1, agent_instance="jung_v1")
        eng_v1._update_state(s1["id"], relacionar_pressure=10.0)
        res_v1 = eng_v1.recalculate_pressure(USER_V1, CYCLE, relation_id=rel_v1, agent_instance="jung_v1")

        # jung_v1 still sees 24h silence (4 buckets -> +40.0) and zero recent contact.
        assert res_v1["relacionar_pressure"] == pytest.approx(50.0)

        # jung_v2 sees fresh contact and >=4 recent experiences (-8.0 - 6.0 = -14.0).
        db.agent_instance = "jung_v2"
        eng_v2 = WillPressureEngine(db, agent_instance="jung_v2")
        eng_v2._utcnow = lambda: now
        s2 = eng_v2._get_or_create_state(USER_V2, CYCLE, relation_id=rel_v2, agent_instance="jung_v2")
        eng_v2._update_state(s2["id"], relacionar_pressure=30.0)
        res_v2 = eng_v2.recalculate_pressure(USER_V2, CYCLE, relation_id=rel_v2, agent_instance="jung_v2")
        assert res_v2["relacionar_pressure"] == pytest.approx(16.0)

        # Unverified cross-instance relation fails closed (canonical sentinel); missing relation returns empty.
        db.agent_instance = "jung_v1"
        with pytest.raises(ValueError, match="relation_scope_required_for_production"):
            summarize_recent_for_pressure(
                db, agent_instance="jung_v1", relation_id=rel_v2, admin_user_id=USER_V1, now=now
            )
        assert summarize_recent_for_pressure(
            db, agent_instance="jung_v1", relation_id=None, admin_user_id=USER_V1, now=now
        ) == {"latest_created_at": None, "recent_count": 0}
    finally:
        db.conn.close()
