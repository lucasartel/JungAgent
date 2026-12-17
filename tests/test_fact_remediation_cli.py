"""CLI, V1 handling, and legacy-unscoped review tests for fact remediation."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db.fact_remediation import (
    FactRemediationError,
    apply_fact_replacement,
    preview_fact_remediation,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_v1_and_legacy_db(db_path: Path, *, include_v2: bool = True) -> None:
    conn = sqlite3.connect(str(db_path))
    now = datetime.now(timezone.utc).isoformat()
    conn.executescript(
        """
        CREATE TABLE users (user_id TEXT PRIMARY KEY, user_name TEXT NOT NULL);
        CREATE TABLE agent_relations (
            relation_id TEXT PRIMARY KEY, agent_instance TEXT NOT NULL, org_id TEXT,
            participant_user_id TEXT NOT NULL, participant_kind TEXT NOT NULL DEFAULT 'human',
            relation_type TEXT NOT NULL DEFAULT 'participant', role TEXT,
            status TEXT NOT NULL DEFAULT 'active', consent_status TEXT NOT NULL DEFAULT 'pending',
            consented_at DATETIME, revoked_at DATETIME, scope_json TEXT NOT NULL DEFAULT '{}',
            cadence_baseline_hours REAL, last_interaction_at DATETIME,
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL, UNIQUE(agent_instance, participant_user_id)
        );
        CREATE TABLE conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            user_name TEXT NOT NULL, user_input TEXT NOT NULL, ai_response TEXT NOT NULL,
            relation_id TEXT, agent_instance TEXT
        );
        CREATE TABLE user_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
            fact_category TEXT NOT NULL, fact_subcategory TEXT,
            fact_key TEXT NOT NULL, fact_value TEXT NOT NULL,
            first_mentioned_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            source_conversation_id INTEGER, confidence REAL DEFAULT 1.0,
            version INTEGER DEFAULT 1, is_current BOOLEAN DEFAULT 1,
            relation_id TEXT, agent_instance TEXT
        );
        """
    )
    if include_v2:
        conn.executescript(
            """
            CREATE TABLE user_facts_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
                fact_category TEXT NOT NULL, fact_type TEXT NOT NULL,
                fact_attribute TEXT NOT NULL, fact_value TEXT NOT NULL,
                confidence REAL DEFAULT 1.0, extraction_method TEXT DEFAULT 'llm',
                context TEXT, source_conversation_id INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                is_current BOOLEAN DEFAULT 1, version INTEGER DEFAULT 1,
                replaced_by INTEGER, relation_id TEXT, agent_instance TEXT
            );
            """
        )
    conn.execute("INSERT INTO users VALUES ('user-a', 'Alice')")
    conn.execute(
        "INSERT INTO agent_relations (relation_id, agent_instance, participant_user_id, status, "
        "consent_status, consented_at, created_at, updated_at) VALUES (?, ?, ?, 'active', 'granted', ?, ?, ?)",
        ("rel-a1", "inst-a", "user-a", now, now, now),
    )
    conn.execute(
        "INSERT INTO conversations VALUES (1, 'user-a', 'Alice', 'O status do contrato foi revogado.', 'Ok.', 'rel-a1', 'inst-a')"
    )
    conn.executemany(
        "INSERT INTO user_facts (id, user_id, fact_category, fact_key, fact_value, "
        "source_conversation_id, version, is_current, relation_id, agent_instance) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (20, "user-a", "TRABALHO", "profissao", "professor", 1, 1, 1, "rel-a1", "inst-a"),
            (21, "user-a", "TRABALHO", "legacy_v1", "SEGREDO_V1_UNSCOPED", None, 1, 1, None, None),
        ],
    )
    if include_v2:
        conn.executemany(
            "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, "
            "fact_value, source_conversation_id, version, is_current, relation_id, agent_instance) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (10, "user-a", "TRABALHO", "contrato", "status", "contrato ativo", 1, 1, 1, "rel-a1", "inst-a"),
                (13, "user-a", "TRABALHO", "legado", "cargo", "SEGREDO_UNSCOPED", None, 1, 1, None, "inst-a"),
            ],
        )
    conn.commit()
    conn.close()


def test_v1_explicit_handling_and_legacy_unscoped_review_without_relation_inference(tmp_path: Path):
    db_path = tmp_path / "v1_legacy.db"
    _seed_v1_and_legacy_db(db_path, include_v2=True)
    before_hash = _sha256(db_path)

    v1_preview = preview_fact_remediation(
        str(db_path),
        table="user_facts",
        fact_id=20,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
    )
    assert v1_preview["table_schema"] == "v1"
    assert v1_preview["status"] == "v1_explicit_review"
    assert v1_preview["eligible_for_apply"] is False
    assert v1_preview["reason"] == "v1_table_requires_explicit_v1_migration"

    with pytest.raises(FactRemediationError) as v1_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts",
            fact_id=20,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="pastor",
            source_conversation_id=1,
        )
    assert v1_exc.value.code == "v1_table_requires_explicit_v1_migration"

    legacy_preview = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=13,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
    )
    assert legacy_preview["status"] == "needs_review"
    assert legacy_preview["reason"] == "legacy_unscoped_requires_review"
    assert legacy_preview["relation_inferred"] is False
    assert legacy_preview["eligible_for_apply"] is False
    assert "SEGREDO_UNSCOPED" not in json.dumps(legacy_preview)

    with pytest.raises(FactRemediationError) as legacy_exc:
        apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=13,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="novo",
            source_conversation_id=1,
        )
    assert legacy_exc.value.code == "legacy_unscoped_requires_review"
    assert _sha256(db_path) == before_hash

    v1_only = tmp_path / "v1_only.db"
    _seed_v1_and_legacy_db(v1_only, include_v2=False)
    with pytest.raises(FactRemediationError) as missing_v2:
        preview_fact_remediation(
            str(v1_only),
            table="user_facts_v2",
            fact_id=20,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
        )
    assert missing_v2.value.code == "fact_table_missing:user_facts_v2"


def test_cli_preview_and_apply_subprocess(tmp_path: Path):
    db_path = tmp_path / "cli_facts.db"
    _seed_v1_and_legacy_db(db_path, include_v2=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)

    preview_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "preview",
            "--db-path", str(db_path),
            "--table", "user_facts_v2",
            "--fact-id", "10",
            "--expected-version", "1",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato revogado",
            "--source-conversation-id", "1",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert preview_proc.returncode == 0
    assert json.loads(preview_proc.stdout)["eligible_for_apply"] is True

    apply_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "apply",
            "--db-path", str(db_path),
            "--table", "user_facts_v2",
            "--fact-id", "10",
            "--expected-version", "1",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato revogado",
            "--source-conversation-id", "1",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert apply_proc.returncode == 0
    apply_json = json.loads(apply_proc.stdout)
    assert apply_json["status"] == "applied"
    assert apply_json["new_version"] == 2

    bad_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "preview",
            "--unknown-secret-flag=SEGREDO_TOKEN",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert bad_proc.returncode == 2
    assert "SEGREDO_TOKEN" not in bad_proc.stderr

    unapproved_att = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "apply",
            "--db-path", str(db_path),
            "--table", "user_facts_v2",
            "--fact-id", str(apply_json["new_fact_id"]),
            "--expected-version", "2",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato encerrado definitivamente",
            "--source-conversation-id", "1",
            "--confidence", "0.0",
            "--paraphrase-attestation", "mantenedor confirma parafrase de revogacao",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert unapproved_att.returncode == 1
    assert json.loads(unapproved_att.stdout)["error"] == "paraphrase_approval_required"

    approve_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "approve-paraphrase",
            "--db-path", str(db_path),
            "--table", "user_facts_v2",
            "--fact-id", str(apply_json["new_fact_id"]),
            "--expected-version", "2",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato encerrado definitivamente",
            "--source-conversation-id", "1",
            "--confidence", "0.0",
            "--approver-id", "maintainer-alice",
            "--paraphrase-attestation", "mantenedor confirma parafrase de revogacao",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert approve_proc.returncode == 0
    approval_json = json.loads(approve_proc.stdout)
    assert approval_json["status"] == "approved"
    assert approval_json["confidence"] == 0.0

    divergent_conf_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "apply",
            "--db-path", str(db_path),
            "--table", "user_facts_v2",
            "--fact-id", str(apply_json["new_fact_id"]),
            "--expected-version", "2",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato encerrado definitivamente",
            "--source-conversation-id", "1",
            "--confidence", "0.5",
            "--paraphrase-attestation", "mantenedor confirma parafrase de revogacao",
            "--paraphrase-approval-id", approval_json["approval_id"],
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert divergent_conf_proc.returncode == 1
    assert json.loads(divergent_conf_proc.stdout)["error"] == "paraphrase_approval_unverified"

    att_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "apply",
            "--db-path", str(db_path),
            "--table", "user_facts_v2",
            "--fact-id", str(apply_json["new_fact_id"]),
            "--expected-version", "2",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato encerrado definitivamente",
            "--source-conversation-id", "1",
            "--confidence", "0.0",
            "--paraphrase-attestation", "mantenedor confirma parafrase de revogacao",
            "--paraphrase-approval-id", approval_json["approval_id"],
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert att_proc.returncode == 0
    att_json = json.loads(att_proc.stdout)
    assert att_json["confidence"] == 0.0
    assert att_json["attestation_preserved"] is True
    assert att_json["source_verification"]["paraphrase_attested"] is True
    assert att_json["source_verification"]["paraphrase_approval_id"] == approval_json["approval_id"]

    conn = sqlite3.connect(str(db_path))
    saved_att = conn.execute(
        "SELECT approval_id, approver_id, paraphrase_attestation FROM fact_remediation_attestations WHERE fact_id = ?",
        (att_json["new_fact_id"],),
    ).fetchone()
    conn.close()
    assert saved_att == (
        approval_json["approval_id"],
        "maintainer-alice",
        "mantenedor confirma parafrase de revogacao",
    )


def test_cli_preserves_trailing_space_db_path_without_touching_sibling(tmp_path: Path):
    sibling = tmp_path / "facts.db"
    _seed_v1_and_legacy_db(sibling, include_v2=True)
    sibling_hash = _sha256(sibling)

    spaced = tmp_path / "facts.db "
    _seed_v1_and_legacy_db(spaced, include_v2=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)

    preview_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "preview",
            "--db-path", str(spaced),
            "--table", "user_facts_v2",
            "--fact-id", "10",
            "--expected-version", "1",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato revogado",
            "--source-conversation-id", "1",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert preview_proc.returncode == 0
    assert json.loads(preview_proc.stdout)["eligible_for_apply"] is True
    assert _sha256(sibling) == sibling_hash

    apply_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "apply",
            "--db-path", str(spaced),
            "--table", "user_facts_v2",
            "--fact-id", "10",
            "--expected-version", "1",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
            "--new-value", "contrato revogado",
            "--source-conversation-id", "1",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert apply_proc.returncode == 0
    assert json.loads(apply_proc.stdout)["status"] == "applied"
    assert _sha256(sibling) == sibling_hash

    missing_spaced = tmp_path / "missing.db "
    missing_proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "maintainer_facts.py"),
            "preview",
            "--db-path", str(missing_spaced),
            "--table", "user_facts_v2",
            "--fact-id", "10",
            "--expected-version", "1",
            "--agent-instance", "inst-a",
            "--relation-id", "rel-a1",
            "--participant-user-id", "user-a",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        env=env,
        timeout=60,
    )
    assert missing_proc.returncode == 1
    assert json.loads(missing_proc.stdout)["error"] == "database_not_found"
    assert not missing_spaced.exists()
