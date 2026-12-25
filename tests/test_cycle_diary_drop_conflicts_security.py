"""Security regression tests for PR #210 (JSON escapes, TOCTOU, fail-closed provenance)."""
from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Optional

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
import scripts.migrate_legacy_agent_diary as mod
from core.db.relations import RelationsDatabaseMixin
from scripts.legacy_diary_fs import MANIFEST_FILENAME
from scripts.migrate_legacy_agent_diary import (
    main as migrate_cli,
    migrate_legacy_agent_diary,
    verify_legacy_agent_diary,
)


class _SecTestDB(RelationsDatabaseMixin):
    def __init__(self, conn: sqlite3.Connection, *, agent_instance: str = "jung_v1") -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._init_relations_schema()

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
        return None


def _setup_db(tmp_path: Path, name: str = "sec.sqlite") -> sqlite3.Connection:
    conn = sqlite3.connect(str(tmp_path / name))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT
        );
        CREATE TABLE agent_development (
            id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT,
            phase INTEGER DEFAULT 0
        );
        INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', NULL);
        INSERT INTO agent_development VALUES (1, 'admin-main', 'jung_v1', NULL, 2);
        INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2', 1);
        """
    )
    conn.commit()
    return conn


def _register_relations(db: _SecTestDB) -> None:
    db.conn.executemany(
        """
        INSERT INTO agent_relations (
            relation_id, agent_instance, participant_user_id, relation_type,
            status, consent_status, created_at, updated_at
        ) VALUES (?, ?, ?, 'operator', 'active', 'granted', '2026-12-01', '2026-12-01')
        """,
        [
            ("rel-owner", "jung_v1", "admin-main"),
            ("rel-other", "jung_v1", "other-user"),
            ("rel-v2", "jung_openbot", "admin-main"),
        ],
    )
    db.conn.commit()


@pytest.mark.parametrize(
    "payload",
    [
        '[{"event_id": "ok-1", "source": "conversation#1"}, '
        '{"event_id": "esc-val", "source": "agent_development\\u002331", "summary": "SECRET-V2"}]',
        '[{"event_id": "ok-1", "source": "conversation#1"}, '
        '{"event_id": "esc-key", "\\u0061gent_development\\u002331": "SECRET-V2"}]',
    ],
    ids=["escaped-value", "escaped-key"],
)
def test_json_unicode_escape_detected_and_sanitized_in_timeline(monkeypatch, tmp_path: Path, payload: str):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = _setup_db(tmp_path)
    db = _SecTestDB(conn)
    _register_relations(db)
    root = tmp_path / "agent"
    root.mkdir()
    (root / "timeline.json").write_text(payload, encoding="utf-8")

    # Default mode must block without claiming or copying.
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:agent_development#31"):
        migrate_legacy_agent_diary(
            db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (root / MANIFEST_FILENAME).exists()
    assert not (root / "instances").exists()

    # Opt-in drop mode omits ONLY the escaped entry, keeps ok-1, passes --verify.
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert res["status"] == "complete"
    dest = root / "instances" / "jung_v1" / "relations" / "rel-owner" / "timeline.json"
    copied = json.loads(dest.read_text(encoding="utf-8"))
    assert [item["event_id"] for item in copied] == ["ok-1"]
    assert "SECRET-V2" not in dest.read_text(encoding="utf-8")
    assert "SECRET-V2" not in (root / MANIFEST_FILENAME).read_text(encoding="utf-8")
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True
    conn.close()


def test_json_unicode_escape_mixed_duplicate_profile_meta_and_invalid_json(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = _setup_db(tmp_path)
    db = _SecTestDB(conn)
    _register_relations(db)

    # 1. Mixed valid + escaped key -> abort.
    r_mix = tmp_path / "mix"
    r_mix.mkdir()
    (r_mix / "timeline.json").write_text(
        '[{"event_id": "m1", "summary": "conversation#1", "\\u0061gent_development\\u002331": "x"}]',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="legacy_diary_mixed_source_entry:timeline.json:0"):
        migrate_legacy_agent_diary(
            db, r_mix, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert not (r_mix / MANIFEST_FILENAME).exists()

    # 2. Duplicate key shadowing an escaped conflict -> abort.
    r_dup = tmp_path / "dup"
    r_dup.mkdir()
    (r_dup / "timeline.json").write_text(
        '[{"event_id": "d1", "note": "agent_development\\u002331", "note": "safe"}]',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:agent_development#31"):
        migrate_legacy_agent_diary(
            db, r_dup, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    with pytest.raises(ValueError, match="legacy_diary_unsanitizable_conflict:timeline.json:duplicate_key"):
        migrate_legacy_agent_diary(
            db, r_dup, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
        )
    assert not (r_dup / MANIFEST_FILENAME).exists()

    # 3. Escaped key and value inside profile_meta.json -> abort both ways.
    for idx, meta_raw in enumerate((
        '{"note": "agent_development\\u002331"}',
        '{"agent_development\\u002331": "x"}',
    )):
        r_meta = tmp_path / f"meta_{idx}"
        r_meta.mkdir()
        (r_meta / "profile_meta.json").write_text(meta_raw, encoding="utf-8")
        with pytest.raises(ValueError, match="legacy_diary_source_provenance_conflict:agent_development#31"):
            migrate_legacy_agent_diary(
                db, r_meta, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True,
            )
        with pytest.raises(ValueError, match="legacy_diary_unsanitizable_conflict:profile_meta.json"):
            migrate_legacy_agent_diary(
                db, r_meta, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
            )
        assert not (r_meta / MANIFEST_FILENAME).exists()

    # 4. Malformed JSON fails closed before claim/copy.
    r_bad = tmp_path / "bad_json"
    r_bad.mkdir()
    (r_bad / "profile_meta.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError, match="legacy_diary_invalid_json:profile_meta.json"):
        migrate_legacy_agent_diary(
            db, r_bad, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
            apply=True, confirm_legacy_owner=True,
        )
    assert not (r_bad / MANIFEST_FILENAME).exists()
    conn.close()


def test_concurrent_source_mutation_never_copies_unverified_bytes(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = _setup_db(tmp_path)
    db = _SecTestDB(conn)
    _register_relations(db)

    root = tmp_path / "agent"
    root.mkdir()
    clean_profile = "## Perfil\nMemoria limpa conversation#1.\n"
    clean_timeline = json.dumps([{"event_id": "ok-1", "source": "conversation#1"}])
    (root / "profile.md").write_text(clean_profile, encoding="utf-8")
    (root / "timeline.json").write_text(clean_timeline, encoding="utf-8")

    real_verify = mod._verify_source_provenance

    def _mutate_after_verify(*args, **kwargs):
        result = real_verify(*args, **kwargs)
        # Simulate another writer injecting a conflicting reference between check and copy.
        (root / "profile.md").write_text(
            "## Perfil\nINJECTED agent_development#31\n", encoding="utf-8"
        )
        (root / "timeline.json").write_text(
            json.dumps([{"event_id": "injected", "source": "agent_development#31"}]),
            encoding="utf-8",
        )
        return result

    monkeypatch.setattr(mod, "_verify_source_provenance", _mutate_after_verify)
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True,
    )
    assert res["status"] == "complete"

    dest = root / "instances" / "jung_v1" / "relations" / "rel-owner"
    copied_profile = (dest / "profile.md").read_text(encoding="utf-8")
    copied_timeline = (dest / "timeline.json").read_text(encoding="utf-8")
    assert copied_profile == clean_profile
    assert copied_timeline == clean_timeline
    assert "agent_development#31" not in copied_profile
    assert "agent_development#31" not in copied_timeline

    # Verify must detect that on-disk source diverged from the verified snapshot copy.
    monkeypatch.setattr(mod, "_verify_source_provenance", real_verify)
    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is False
    assert set(ver["mismatches"]) == {"profile.md", "timeline.json"}
    conn.close()


def test_concurrent_source_mutation_with_drop_conflicting_sources(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = _setup_db(tmp_path)
    db = _SecTestDB(conn)
    _register_relations(db)

    root = tmp_path / "agent"
    (root / "sessions").mkdir(parents=True)
    orig_session = "- Valida (conversation#1).\n- V2 (agent_development#31).\n"
    (root / "sessions" / "2026-12-20.md").write_text(orig_session, encoding="utf-8")

    real_write = mod._write_bytes_no_overwrite

    def _mutate_before_write(data: bytes, destination: Path) -> bool:
        (root / "sessions" / "2026-12-20.md").write_text(
            "- Valida (conversation#1).\n- RACE-INJECTED (agent_development#31).\n",
            encoding="utf-8",
        )
        return real_write(data, destination)

    monkeypatch.setattr(mod, "_write_bytes_no_overwrite", _mutate_before_write)
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert res["status"] == "complete"
    dest_file = root / "instances" / "jung_v1" / "relations" / "rel-owner" / "sessions" / "2026-12-20.md"
    assert dest_file.read_text(encoding="utf-8") == "- Valida (conversation#1).\n"
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is False
    conn.close()


@pytest.mark.parametrize(
    "case,expected_gap",
    [
        ("missing_table", "table_missing:agent_dreams"),
        ("missing_row", "row_missing:conversation#999"),
        ("missing_user_col", "user_column_missing:conversation#1"),
        ("empty_user_id", "user_id_empty:conversation#2"),
        ("null_user_id", "user_id_empty:conversation#3"),
    ],
)
def test_unverifiable_provenance_blocks_apply_and_marks_dry_run(
    monkeypatch, tmp_path: Path, case: str, expected_gap: str
):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    db_path = tmp_path / f"{case}.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    if case == "missing_user_col":
        conn.executescript(
            """
            CREATE TABLE conversations (id INTEGER PRIMARY KEY, agent_instance TEXT, relation_id TEXT);
            INSERT INTO conversations VALUES (1, 'jung_v1', NULL);
            """
        )
    else:
        conn.executescript(
            """
            CREATE TABLE conversations (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);
            INSERT INTO conversations VALUES (1, 'admin-main', 'jung_v1', NULL);
            INSERT INTO conversations VALUES (2, '   ', 'jung_v1', NULL);
            INSERT INTO conversations VALUES (3, NULL, 'jung_v1', NULL);
            CREATE TABLE agent_development (id INTEGER PRIMARY KEY, user_id TEXT, agent_instance TEXT, relation_id TEXT);
            INSERT INTO agent_development VALUES (31, 'admin-main', 'jung_openbot', 'rel-v2');
            """
        )
    conn.commit()
    db = _SecTestDB(conn)
    _register_relations(db)

    root = tmp_path / f"agent_{case}"
    root.mkdir()
    ref_map = {
        "missing_table": "dream#7",
        "missing_row": "conversation#999",
        "missing_user_col": "conversation#1",
        "empty_user_id": "conversation#2",
        "null_user_id": "conversation#3",
    }
    (root / "profile.md").write_text(f"Fonte {ref_map[case]}.\n", encoding="utf-8")

    # Dry-run marks unverified and CLI returns exit code 1.
    dry = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main", apply=False,
    )
    assert dry["status"] == "unverified"
    assert not (root / MANIFEST_FILENAME).exists()
    rc = migrate_cli([
        "--root-dir", str(root), "--db-path", str(db_path),
        "--instance", "jung_v1", "--relation-id", "rel-owner", "--user-id", "admin-main",
    ])
    assert rc == 1

    # Both normal --apply and --drop-conflicting-sources --apply fail closed before claim/copy.
    for drop_flag in (False, True):
        with pytest.raises(ValueError, match=f"legacy_diary_source_provenance_unverified:.*{expected_gap}"):
            migrate_legacy_agent_diary(
                db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
                apply=True, confirm_legacy_owner=True, drop_conflicting_sources=drop_flag,
            )
        assert not (root / MANIFEST_FILENAME).exists()
        assert not (root / "instances").exists()
    conn.close()


def test_verify_fails_when_provenance_gap_appears_after_sanitized_migration(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(instance_config, "DEFAULT_AGENT_INSTANCE", "jung_v1")
    conn = _setup_db(tmp_path)
    db = _SecTestDB(conn)
    _register_relations(db)

    root = tmp_path / "agent"
    root.mkdir()
    (root / "timeline.json").write_text(
        json.dumps([
            {"event_id": "ok-1", "source": "conversation#1"},
            {"event_id": "bad-1", "source": "agent_development#31"},
        ]),
        encoding="utf-8",
    )
    res = migrate_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main",
        apply=True, confirm_legacy_owner=True, drop_conflicting_sources=True,
    )
    assert res["status"] == "complete"
    assert verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )["ok"] is True

    # Delete the referenced owner row after migration -> verify must fail.
    conn.execute("DELETE FROM conversations WHERE id = 1")
    conn.commit()
    ver = verify_legacy_agent_diary(
        db, root, instance="jung_v1", relation_id="rel-owner", user_id="admin-main"
    )
    assert ver["ok"] is False
    assert "row_missing:conversation#1" in ver["provenance_gaps"]
    conn.close()
