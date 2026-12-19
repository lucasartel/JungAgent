import json

import pytest

from tests.m2_transport_identity_support import _db, _register


def _experience(db, *, instance, user, relation, key, content="private synthetic fact"):
    from core.db.interiority_store import ensure_schema

    ensure_schema(db)
    now = "2026-12-19T00:00:00+00:00"
    with db.conn:
        db.conn.execute("""INSERT INTO interiority_experiences
            (agent_instance,user_id,origin_relation_id,origin_class,idempotency_key,
             content,source_refs_json,anchor_support_json,lifecycle_state,created_at,updated_at)
            VALUES (?,?,?,'authorized',?,?, '[]','{}','admitted',?,?)""",
            (instance,user,relation,key,content,now,now))
    return db.conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_bridge_reads_only_admin_relation_for_each_instance(tmp_path):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    rel_v1 = _register(db, "admin", instance="jung_v1")
    rel_open = _register(db, "admin", instance="jung_openbot")
    v1_id = _experience(db, instance="jung_v1", user="admin", relation=rel_v1, key="v1")
    open_id = _experience(db, instance="jung_openbot", user="admin", relation=rel_open, key="open")
    assert [x["id"] for x in fetch_pending_for_loop(db, agent_instance="jung_v1", relation_id=rel_v1, admin_user_id="admin")] == [v1_id]
    assert [x["id"] for x in fetch_pending_for_loop(db, agent_instance="jung_openbot", relation_id=rel_open, admin_user_id="admin")] == [open_id]


def test_bridge_excludes_other_user_and_relation(tmp_path):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    admin_rel = _register(db, "admin", instance="jung_v1")
    user_rel = _register(db, "other", instance="jung_v1")
    admin_id = _experience(db, instance="jung_v1", user="admin", relation=admin_rel, key="admin")
    _experience(db, instance="jung_v1", user="other", relation=user_rel, key="other")
    rows = fetch_pending_for_loop(db, agent_instance="jung_v1", relation_id=admin_rel, admin_user_id="admin")
    assert [row["id"] for row in rows] == [admin_id]


def test_bridge_marks_once_and_returns_empty_when_consumed(tmp_path):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop, mark_consumed

    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    eid = _experience(db, instance="jung_v1", user="admin", relation=relation, key="once")
    args = dict(agent_instance="jung_v1", relation_id=relation, admin_user_id="admin")
    mark_consumed(db, agent_instance="jung_v1", experience_ids=[eid])
    assert fetch_pending_for_loop(db, **args) == []


def test_bridge_empty_when_no_new_experience_and_logs_no_content(tmp_path, caplog):
    from engines.circadian_interiority_bridge import fetch_pending_for_loop

    db = _db(tmp_path)
    relation = _register(db, "admin", instance="jung_v1")
    assert fetch_pending_for_loop(db, agent_instance="jung_v1", relation_id=relation, admin_user_id="admin") == []
    assert "private synthetic fact" not in caplog.text
