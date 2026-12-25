"""Multi-instance SQLite/file scoping tests for PR #207 user deletion."""
from __future__ import annotations

from tests.semantic_memory_flag_review_support import (
    _EraseDB,
    _FakeVectorAdapter,
    _ensure_stub_modules,
    _make_full_scoped_erase_conn,
)


def test_delete_user_preserves_other_instance_sqlite_files_and_account(
    monkeypatch, tmp_path
):
    """Deleting u1 from jung_v1 when u1 also has a Relation in jung_v2 must
    ONLY erase jung_v1's scoped data and preserve jung_v2's rows, files,
    vectors, and the shared users/org account records."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    users_root = tmp_path / "users"
    v1_file = users_root / "instances" / "jung_v1" / "relations" / "rel-u1-v1" / "users" / "u1" / "sessions" / "s1.md"
    v2_file = users_root / "instances" / "jung_v2" / "relations" / "rel-u1-v2" / "users" / "u1" / "sessions" / "s2.md"
    v1_file.parent.mkdir(parents=True)
    v2_file.parent.mkdir(parents=True)
    v1_file.write_text("segredo v1", encoding="utf-8")
    v2_file.write_text("segredo v2", encoding="utf-8")

    store = {"relation:rel-u1-v1": 2, "relation:rel-u1-v2": 4, "u1": 0}
    adapter = _FakeVectorAdapter(store)
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(mem0_memory_adapter, "create_mem0_adapter", lambda: adapter)

    conn = _make_full_scoped_erase_conn(tmp_path / "two_instances.sqlite")
    conn.executescript(
        """
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
            VALUES ('rel-u1-v2', 'jung_v2', 'u1', 'active', 'granted');
        INSERT INTO conversations (user_id, agent_instance, relation_id, user_input, ai_response)
            VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'msg v2', 'resp v2');
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
            VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'vida', 'profissao', 'cargo', 'arquiteta', 0.9, 'ctx v2');
        INSERT INTO knowledge_gaps (user_id, agent_instance, relation_id, topic, the_gap)
            VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'tema v2', 'duvida v2');
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1", users_root=users_root)
    assert report["sqlite_deleted"] is True
    assert report["sqlite_clean"] is False
    assert report["vectors_clean"] is False
    assert report["clean"] is False
    assert report["reason"] == "other_instance_relations_present"
    assert report["vectors_reason"] == "other_instance_relations_present"

    # jung_v1 scoped content is erased
    v1_fact = conn.execute(
        "SELECT fact_value, context FROM user_facts_v2 WHERE relation_id = 'rel-u1-v1'"
    ).fetchone()
    assert v1_fact["fact_value"] in (None, "")
    assert v1_fact["context"] in (None, "")
    v1_conv = conn.execute(
        "SELECT user_input, ai_response FROM conversations WHERE relation_id = 'rel-u1-v1'"
    ).fetchone()
    assert v1_conv["user_input"] in (None, "")
    assert v1_conv["ai_response"] in (None, "")
    assert not v1_file.exists()
    assert store["relation:rel-u1-v1"] == 0

    # jung_v2 scoped content, files, vectors, and shared account records remain intact
    v2_fact = conn.execute(
        "SELECT fact_value, context FROM user_facts_v2 WHERE relation_id = 'rel-u1-v2'"
    ).fetchone()
    assert v2_fact["fact_value"] == "arquiteta"
    assert v2_fact["context"] == "ctx v2"
    v2_conv = conn.execute(
        "SELECT user_input, ai_response FROM conversations WHERE relation_id = 'rel-u1-v2'"
    ).fetchone()
    assert v2_conv["user_input"] == "msg v2"
    assert v2_conv["ai_response"] == "resp v2"
    v2_gap = conn.execute(
        "SELECT topic, the_gap FROM knowledge_gaps WHERE relation_id = 'rel-u1-v2'"
    ).fetchone()
    assert v2_gap["topic"] == "tema v2"
    assert v2_gap["the_gap"] == "duvida v2"
    assert v2_file.exists()
    assert v2_file.read_text(encoding="utf-8") == "segredo v2"
    assert store["relation:rel-u1-v2"] == 4
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn.close()


def test_delete_user_blocks_success_on_remote_failure_with_two_instances(
    monkeypatch, tmp_path
):
    """Remote vector failure combined with a second instance preserves the other
    instance and never claims clean or leaks raw exception text."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    class _FailingAdapter:
        def relation_state(self, _rel_id):
            raise RuntimeError("SECRET_QDRANT_TOKEN_DO_NOT_LEAK")

        def delete_relation(self, _rel_id):
            raise AssertionError("delete_relation must not run after failed preflight")

        def namespace_state(self, _ns):
            raise RuntimeError("SECRET_QDRANT_TOKEN_DO_NOT_LEAK")

    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FailingAdapter()
    )

    conn = _make_full_scoped_erase_conn(tmp_path / "two_inst_fail.sqlite")
    conn.execute(
        """
        INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, consent_status)
        VALUES ('rel-u1-v2', 'jung_v2', 'u1', 'active', 'granted')
        """
    )
    conn.execute(
        """
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
        VALUES ('u1', 'jung_v2', 'rel-u1-v2', 'vida', 'profissao', 'cargo', 'arquiteta', 0.9, 'ctx v2')
        """
    )
    conn.commit()
    db = _EraseDB(conn, agent_instance="jung_v1", mem0=None)

    report = db.delete_user_with_report("u1", users_root=tmp_path / "users")
    assert report["clean"] is False
    assert report["sqlite_clean"] is False
    assert report["vectors_clean"] is False
    assert "SECRET_QDRANT_TOKEN_DO_NOT_LEAK" not in repr(report)
    assert db.get_user("u1") is not None
    assert (
        conn.execute(
            "SELECT fact_value FROM user_facts_v2 WHERE relation_id = 'rel-u1-v2'"
        ).fetchone()[0]
        == "arquiteta"
    )
    conn.close()


def test_delete_user_covers_user_facts_v2_and_files_and_blocks_legacy_data(
    monkeypatch, tmp_path
):
    """Verify full erasure covers user_facts_v2, conversations, knowledge_gaps,
    and participant files; legacy unscoped SQLite rows and legacy files are
    never deleted by inference and prevent claiming clean=True."""
    _ensure_stub_modules(monkeypatch)
    import mem0_memory_adapter

    # Case A: Single instance, clean erasure leaves zero content in any covered surface
    users_root_a = tmp_path / "users_a"
    rel_file = users_root_a / "instances" / "jung_v1" / "relations" / "rel-u1-v1" / "users" / "u1" / "sessions" / "s1.md"
    rel_file.parent.mkdir(parents=True)
    rel_file.write_text("diario privado", encoding="utf-8")

    store_a = {"relation:rel-u1-v1": 2, "u1": 0}
    monkeypatch.setenv("SEMANTIC_MEMORY_ENABLED", "false")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.example.invalid")
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store_a)
    )

    conn_a = _make_full_scoped_erase_conn(tmp_path / "clean.sqlite")
    db_a = _EraseDB(conn_a, agent_instance="jung_v1", mem0=None)
    rep_a = db_a.delete_user_with_report("u1", users_root=users_root_a)
    assert rep_a["clean"] is True
    assert rep_a["sqlite_clean"] is True
    assert rep_a["files_clean"] is True
    assert rep_a["vectors_clean"] is True
    assert rep_a["reason"] is None
    assert not rel_file.exists()
    assert db_a.get_user("u1") is None
    assert (
        conn_a.execute(
            "SELECT COUNT(*) FROM user_facts_v2 WHERE fact_value IS NOT NULL AND fact_value <> ''"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn_a.execute(
            "SELECT COUNT(*) FROM conversations WHERE user_input IS NOT NULL AND user_input <> ''"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn_a.execute(
            "SELECT COUNT(*) FROM knowledge_gaps WHERE the_gap IS NOT NULL AND the_gap <> ''"
        ).fetchone()[0]
        == 0
    )
    conn_a.close()

    # Case B: Legacy unscoped user_facts_v2 row (relation_id IS NULL) blocks clean=True
    users_root_b = tmp_path / "users_b"
    store_b = {"relation:rel-u1-v1": 0, "u1": 0}
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store_b)
    )
    conn_b = _make_full_scoped_erase_conn(tmp_path / "legacy_sql.sqlite")
    conn_b.execute(
        """
        INSERT INTO user_facts_v2 (user_id, agent_instance, relation_id, fact_category, fact_type, fact_attribute, fact_value, confidence, context)
        VALUES ('u1', NULL, NULL, 'vida', 'cidade', 'atual', 'Curitiba', 0.8, 'legado')
        """
    )
    conn_b.commit()
    db_b = _EraseDB(conn_b, agent_instance="jung_v1", mem0=None)
    rep_b = db_b.delete_user_with_report("u1", users_root=users_root_b)
    assert rep_b["clean"] is False
    assert rep_b["sqlite_clean"] is False
    assert rep_b["reason"] == "legacy_sqlite_remaining"
    assert rep_b["legacy_sqlite_remaining"] == {"user_facts_v2": 1}
    # Legacy row and users row preserved (not deleted by inference)
    assert (
        conn_b.execute(
            "SELECT fact_value FROM user_facts_v2 WHERE relation_id IS NULL"
        ).fetchone()[0]
        == "Curitiba"
    )
    assert db_b.get_user("u1") is not None
    conn_b.close()

    # Case C: Legacy file in users_root/u1/profile.md blocks clean=True and stays intact
    users_root_c = tmp_path / "users_c"
    legacy_file = users_root_c / "u1" / "profile.md"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("perfil legado", encoding="utf-8")
    store_c = {"relation:rel-u1-v1": 0, "u1": 0}
    monkeypatch.setattr(
        mem0_memory_adapter, "create_mem0_adapter", lambda: _FakeVectorAdapter(store_c)
    )
    conn_c = _make_full_scoped_erase_conn(tmp_path / "legacy_file.sqlite")
    db_c = _EraseDB(conn_c, agent_instance="jung_v1", mem0=None)
    rep_c = db_c.delete_user_with_report("u1", users_root=users_root_c)
    assert rep_c["clean"] is False
    assert rep_c["files_clean"] is False
    assert rep_c["reason"] == "legacy_files_present"
    assert legacy_file.exists()
    assert db_c.get_user("u1") is not None
    assert (
        conn_c.execute(
            "SELECT COUNT(*) FROM user_organization_mapping WHERE user_id = 'u1'"
        ).fetchone()[0]
        == 1
    )
    conn_c.close()
