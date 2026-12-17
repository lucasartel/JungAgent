"""Regression tests for fact remediation source grounding and SQLite path safety."""
from __future__ import annotations

import hashlib
import sqlite3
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
    connect_read_only,
    connect_read_write,
    preview_fact_remediation,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_source_db(db_path: Path) -> None:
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
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "user-a", "Alice", "O status do contrato foi revogado ontem.", "Entendido.", "rel-a1", "inst-a"),
            (2, "user-a", "Alice", "O status do contrato esta ativo e valido.", "Registrado.", "rel-a1", "inst-a"),
            (3, "user-b", "Bob", "Trabalho como designer em outro escopo.", "Certo.", "rel-a2", "inst-a"),
            (4, "user-a", "Alice", "Conversa de outra instancia.", "Ok.", "rel-b1", "inst-b"),
            (5, "user-a", "Alice", "Conversa legada sem escopo.", "Ok.", None, "inst-a"),
            (6, "user-a", "Alice", "   ", "   ", "rel-a1", "inst-a"),
            (7, "user-a", "Alice", "Oi, tudo bem por ai?", "A cor do foguete e laranja.", "rel-a1", "inst-a"),
            (8, "user-a", "Alice", "   ", "O contrato foi revogado ontem.", "rel-a1", "inst-a"),
            (9, "user-a", "Alice", "Encerrei o vinculo empregaticio ontem.", "Entendido.", "rel-a1", "inst-a"),
            (10, "user-a", "Alice", "Venda: Ana vendeu o apartamento para Bruno.", "Ok.", "rel-a1", "inst-a"),
            (11, "user-a", "Alice", "Venda: Ana vendeu o apartamento para Bruno?", "Ok.", "rel-a1", "inst-a"),
            (12, "user-a", "Alice", "Se Ana vendeu o apartamento para Bruno, fale comigo.", "Ok.", "rel-a1", "inst-a"),
            (13, "user-a", "Alice", "O status do projeto Beta foi aprovado hoje.", "Ok.", "rel-a1", "inst-a"),
            (14, "user-a", "Alice", "O status do projeto Alpha foi aprovado hoje.", "Ok.", "rel-a1", "inst-a"),
            (15, "user-a", "Alice", "O fornecedor da empresa fica em Curitiba.", "Ok.", "rel-a1", "inst-a"),
            (16, "user-a", "Alice", "A sede da empresa fica em Curitiba.", "Ok.", "rel-a1", "inst-a"),
            (17, "user-a", "Alice", "O status do contrato do Bruno foi revogado.", "Ok.", "rel-a1", "inst-a"),
            (18, "user-a", "Alice", "O contrato foi revogado ontem.", "Ok.", "rel-a1", "inst-a"),
            (19, "user-a", "Alice", "A filial da empresa fica em Curitiba.", "Ok.", "rel-a1", "inst-a"),
            (20, "user-a", "Alice", "A empresa tem filial em Curitiba.", "Ok.", "rel-a1", "inst-a"),
            (21, "user-a", "Alice", "A empresa fica em Curitiba.", "Ok.", "rel-a1", "inst-a"),
            (22, "user-a", "Alice", "A empresa em Curitiba abriu uma filial.", "Ok.", "rel-a1", "inst-a"),
            (23, "user-a", "Alice", "A empresa em Curitiba tem sede em Campinas.", "Ok.", "rel-a1", "inst-a"),
            (24, "user-a", "Alice", "A sede da empresa em Curitiba foi inaugurada.", "Ok.", "rel-a1", "inst-a"),
        ],
    )
    conn.executemany(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (10, "user-a", "TRABALHO", "contrato", "status", "contrato ativo", 1.0, 1, 1, 1, "rel-a1", "inst-a"),
            (15, "user-a", "ZERO_CONF", "contrato", "status", "contrato ativo", 0.0, 2, 1, 1, "rel-a1", "inst-a"),
            (16, "user-b", "TRABALHO", "legado", "cargo_user_b", "SEGREDO_LEGACY_USER_B", 1.0, None, 1, 1, None, "inst-a"),
            (17, "user-a", "TRABALHO", "legado", "cargo_inst_b", "SEGREDO_LEGACY_INST_B", 1.0, None, 1, 1, None, "inst-b"),
            (18, "user-a", "TRABALHO", "legado", "cargo_same", "SEGREDO_LEGACY_SAME_OWNER", 1.0, None, 1, 1, None, "inst-a"),
            (19, "user-a", "TRABALHO", "contrato", "whitespace", "contrato ativo", 1.0, 2, 1, 1, "rel-a1", " inst-a "),
            (20, "user-a", "PATRIMONIO", "apartamento", "venda", "imovel disponivel", 1.0, 10, 1, 1, "rel-a1", "inst-a"),
            (21, "user-a", "TRABALHO", "projeto_alpha", "status", "pendente", 1.0, 13, 1, 1, "rel-a1", "inst-a"),
            (22, "user-a", "TRABALHO", "empresa", "sede", "Sao Paulo", 1.0, 15, 1, 1, "rel-a1", "inst-a"),
            (23, "user-a", "TRABALHO", "empresa", "sede", "empresa em Sao Paulo", 1.0, 22, 1, 1, "rel-a1", "inst-a"),
        ],
    )
    conn.commit()
    conn.close()


def test_source_missing_out_of_scope_empty_contradicted_and_inverted_refuse(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_source_db(db_path)

    cases = [
        (10, 999, "contrato revogado", "source_missing"),
        (10, 3, "contrato revogado", "source_out_of_scope"),
        (10, 4, "contrato revogado", "source_out_of_scope"),
        (10, 5, "contrato revogado", "source_unverifiable"),
        (10, 6, "contrato revogado", "source_empty"),
        (10, 1, "contrato ativo", "source_contradicted"),
        (10, 2, "contrato revogado", "source_contradicted"),
        (10, 2, "a cor do foguete e laranja", "source_unconfirmed"),
        (10, 7, "a cor do foguete e laranja", "source_unconfirmed"),
        (10, 8, "contrato revogado", "source_unconfirmed"),
        (10, 10, "Ana vendeu o apartamento para Bruno", "source_unconfirmed"),
        (10, 17, "revogado", "source_unconfirmed"),
        (20, 10, "Bruno vendeu o apartamento para Ana", "source_unconfirmed"),
        (20, 10, "Ana vendeu o apartamento de Bruno", "source_unconfirmed"),
        (20, 11, "Ana vendeu o apartamento para Bruno", "source_unconfirmed"),
        (20, 12, "Ana vendeu o apartamento para Bruno", "source_unconfirmed"),
        (21, 13, "aprovado", "source_unconfirmed"),
        (22, 15, "Curitiba", "source_unconfirmed"),
        (10, 18, "contrato revogado", "source_unconfirmed"),
        (22, 19, "Curitiba", "source_unconfirmed"),
        (22, 20, "Curitiba", "source_unconfirmed"),
        (22, 21, "Curitiba", "source_unconfirmed"),
        (23, 22, "empresa em Curitiba", "source_unconfirmed"),
        (23, 23, "empresa em Curitiba", "source_unconfirmed"),
    ]
    before_hash = _sha256(db_path)
    for target_fact_id, source_id, candidate_value, expected_reason in cases:
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=target_fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value=candidate_value,
            source_conversation_id=source_id,
        )
        assert preview["eligible_for_apply"] is False
        assert preview["reason"] == expected_reason

        with pytest.raises(FactRemediationError) as exc:
            apply_fact_replacement(
                str(db_path),
                table="user_facts_v2",
                fact_id=target_fact_id,
                expected_version=1,
                agent_instance="inst-a",
                relation_id="rel-a1",
                participant_user_id="user-a",
                new_value=candidate_value,
                source_conversation_id=source_id,
            )
        assert exc.value.code == expected_reason
    assert _sha256(db_path) == before_hash

    valid = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=20,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Ana vendeu o apartamento para Bruno",
        source_conversation_id=10,
    )
    assert valid["status"] == "applied"
    assert valid["source_verification"]["match_mode"] == "participant_source_lexical"

    valid_alpha = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=21,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="aprovado",
        source_conversation_id=14,
    )
    assert valid_alpha["status"] == "applied"

    valid_hq = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=22,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=16,
    )
    assert valid_hq["status"] == "applied"

    valid_hq_embedded = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=23,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="empresa em Curitiba",
        source_conversation_id=24,
    )
    assert valid_hq_embedded["status"] == "applied"


def test_uri_encoding_preserves_special_chars_trailing_space_and_missing_paths(tmp_path: Path):
    sibling = tmp_path / "db.sqlite"
    sibling_conn = sqlite3.connect(str(sibling))
    sibling_conn.executescript("CREATE TABLE marker (name TEXT); INSERT INTO marker VALUES ('SIBLING');")
    sibling_conn.close()
    sibling_hash = _sha256(sibling)

    special = tmp_path / "db.sqlite?mode=rw#frag%25.db"
    _seed_source_db(special)
    special_hash = _sha256(special)

    ro_conn = connect_read_only(str(special))
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("CREATE TABLE should_fail (x INT)")
    finally:
        ro_conn.close()

    preview = preview_fact_remediation(
        str(special),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert preview["eligible_for_apply"] is True
    assert _sha256(sibling) == sibling_hash
    assert _sha256(special) == special_hash

    applied = apply_fact_replacement(
        str(special),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert applied["status"] == "applied"
    assert _sha256(sibling) == sibling_hash

    # Exact path with trailing space coexisting with unsuffixed sibling.
    plain_sibling = tmp_path / "facts.db"
    _seed_source_db(plain_sibling)
    plain_hash = _sha256(plain_sibling)

    spaced = tmp_path / "facts.db "
    _seed_source_db(spaced)

    spaced_applied = apply_fact_replacement(
        str(spaced),
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert spaced_applied["status"] == "applied"
    assert _sha256(plain_sibling) == plain_hash

    missing_spaced = tmp_path / "absent.db "
    with pytest.raises(sqlite3.OperationalError):
        connect_read_write(str(missing_spaced))
    assert not missing_spaced.exists()
    with pytest.raises(sqlite3.OperationalError):
        connect_read_only(str(missing_spaced))
    assert not missing_spaced.exists()


def test_symlink_parent_traversal_resolves_real_target_without_touching_home(tmp_path: Path):
    home_dir = tmp_path / "home"
    target_dir = tmp_path / "target"
    child_dir = target_dir / "child"
    home_dir.mkdir()
    child_dir.mkdir(parents=True)
    (home_dir / "linked").symlink_to(child_dir, target_is_directory=True)

    home_db = home_dir / "facts.db"
    _seed_source_db(home_db)
    home_hash = _sha256(home_db)

    target_db = target_dir / "facts.db"
    _seed_source_db(target_db)
    target_hash_before = _sha256(target_db)

    via_symlink = str(home_dir / "linked" / ".." / "facts.db")
    preview = preview_fact_remediation(
        via_symlink,
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert preview["eligible_for_apply"] is True
    assert _sha256(home_db) == home_hash
    assert _sha256(target_db) == target_hash_before

    applied = apply_fact_replacement(
        via_symlink,
        table="user_facts_v2",
        fact_id=10,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert applied["status"] == "applied"
    assert _sha256(home_db) == home_hash
    assert _sha256(target_db) != target_hash_before

    # When target/facts.db is absent, home/linked/../facts.db must fail without creating or opening home/facts.db.
    target_db.unlink()
    for fn in (connect_read_only, connect_read_write):
        with pytest.raises(sqlite3.OperationalError):
            fn(via_symlink)
    assert not target_db.exists()
    assert _sha256(home_db) == home_hash


def test_ownership_distinguishes_missing_incompatible_whitespace_and_same_owner_legacy(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_source_db(db_path)

    with pytest.raises(FactRemediationError) as missing_exc:
        preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=9999,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
        )
    assert missing_exc.value.code == "fact_not_found"

    for foreign_legacy_id in (16, 17):
        with pytest.raises(FactRemediationError) as exc:
            preview_fact_remediation(
                str(db_path),
                table="user_facts_v2",
                fact_id=foreign_legacy_id,
                expected_version=1,
                agent_instance="inst-a",
                relation_id="rel-a1",
                participant_user_id="user-a",
            )
        assert exc.value.code == "fact_out_of_scope"
        assert "SEGREDO_" not in str(exc.value)

    with pytest.raises(FactRemediationError) as ws_exc:
        preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=19,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="contrato ativo",
            source_conversation_id=2,
        )
    assert ws_exc.value.code == "fact_out_of_scope"

    same_owner_legacy = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=18,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
    )
    assert same_owner_legacy["status"] == "needs_review"
    assert same_owner_legacy["reason"] == "legacy_unscoped_requires_review"
    assert same_owner_legacy["eligible_for_apply"] is False
    assert "SEGREDO_LEGACY_SAME_OWNER" not in str(same_owner_legacy)


def test_zero_confidence_is_preserved_in_preview_and_apply(tmp_path: Path):
    db_path = tmp_path / "facts.db"
    _seed_source_db(db_path)

    unchanged = preview_fact_remediation(
        str(db_path),
        table="user_facts_v2",
        fact_id=15,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato ativo",
        source_conversation_id=2,
    )
    assert unchanged["current_fact"]["confidence"] == 0.0
    assert unchanged["planned_replacement"]["confidence"] == 0.0
    assert unchanged["eligible_for_apply"] is False
    assert unchanged["reason"] == "fact_value_unchanged"

    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=15,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="contrato revogado",
        source_conversation_id=1,
    )
    assert applied["confidence"] == 0.0

    conn = sqlite3.connect(str(db_path))
    stored_conf = conn.execute(
        "SELECT confidence FROM user_facts_v2 WHERE id = ?",
        (applied["new_fact_id"],),
    ).fetchone()[0]
    conn.close()
    assert stored_conf == 0.0


def test_refuted_or_false_marked_claim_is_refused_and_preserves_original_fact(tmp_path: Path):
    db_path = tmp_path / "refuted_facts.db"
    _seed_source_db(db_path)

    conn = sqlite3.connect(str(db_path))
    refuted_cases = [
        (30, "E falso que a sede da empresa fica em Curitiba."),
        (31, 'A afirmacao "a sede da empresa fica em Curitiba." e falsa.'),
        (32, "A sede da empresa fica em Curitiba, mas isso e falso."),
        (33, "A sede da empresa fica em Curitiba, mas nao e verdade."),
        (34, "A sede da empresa fica em Curitiba. Isso e falso."),
        (35, "Nego que a sede da empresa fica em Curitiba."),
        (36, "A sede da empresa fica em Curitiba. Recebi essa informacao ontem. Isso e falso."),
        (37, "A sede da empresa nao fica em Curitiba."),
        (38, "A sede da empresa fica em Curitiba. Mas nao fica em Curitiba."),
    ]
    unconfirmed_quote_cases = [
        (39, '"A sede da empresa fica em Curitiba."'),
        (40, "“A sede da empresa fica em Curitiba.”"),
        (41, "'A sede da empresa fica em Curitiba.'"),
        (42, "«A sede da empresa fica em Curitiba.»"),
        (43, "> A sede da empresa fica em Curitiba."),
        (44, 'Disseram: "A sede da empresa fica em Curitiba."'),
        (45, 'A afirmacao "a sede da empresa fica em Curitiba."'),
    ]
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'Alice', ?, 'Ok.', 'rel-a1', 'inst-a')",
        refuted_cases + unconfirmed_quote_cases,
    )
    conn.commit()
    conn.close()

    expected_cases = [
        *((conv_id, "source_contradicted") for conv_id, _ in refuted_cases),
        *((conv_id, "source_unconfirmed") for conv_id, _ in unconfirmed_quote_cases),
    ]
    before_hash = _sha256(db_path)
    for conv_id, expected_reason in expected_cases:
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=22,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert preview["eligible_for_apply"] is False
        assert preview["reason"] == expected_reason

        with pytest.raises(FactRemediationError) as exc:
            apply_fact_replacement(
                str(db_path),
                table="user_facts_v2",
                fact_id=22,
                expected_version=1,
                agent_instance="inst-a",
                relation_id="rel-a1",
                participant_user_id="user-a",
                new_value="Curitiba",
                source_conversation_id=conv_id,
            )
        assert exc.value.code == expected_reason

    assert _sha256(db_path) == before_hash
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    original_row = conn.execute(
        "SELECT id, fact_value, is_current, version FROM user_facts_v2 WHERE id = 22"
    ).fetchone()
    conn.close()
    assert dict(original_row) == {
        "id": 22,
        "fact_value": "Sao Paulo",
        "is_current": 1,
        "version": 1,
    }

    # Positive case confirming the headquarters location directly still succeeds.
    applied = apply_fact_replacement(
        str(db_path),
        table="user_facts_v2",
        fact_id=22,
        expected_version=1,
        agent_instance="inst-a",
        relation_id="rel-a1",
        participant_user_id="user-a",
        new_value="Curitiba",
        source_conversation_id=16,
    )
    assert applied["status"] == "applied"
    assert applied["source_verification"]["match_mode"] == "participant_source_lexical"


def test_negation_precedence_multiline_blockquote_clause_modality_and_linked_refutation(
    tmp_path: Path,
):
    db_path = tmp_path / "grounding_regressions.db"
    _seed_source_db(db_path)

    conn = sqlite3.connect(str(db_path))
    refuted_cases = [
        (50, "A sede da empresa fica em Curitiba, mas a sede da empresa não fica em Curitiba."),
        (51, "A sede da empresa fica em Curitiba, mas não fica em Curitiba."),
        (52, "A sede da empresa não fica em Curitiba, mas a sede da empresa fica em Curitiba."),
        (53, "É falso que a sede da empresa fica em Curitiba, talvez eu tenha entendido mal."),
        (54, "A sede da empresa fica em Curitiba. Isso é falso."),
    ]
    unconfirmed_cases = [
        (55, "> Introdução. A sede da empresa fica em Curitiba."),
        (56, "> Introdução! Outra frase? A sede da empresa fica em Curitiba."),
    ]
    accepted_cases = [
        (57, "> Introdução. A sede da empresa fica em Curitiba.\nA sede da empresa fica em Curitiba."),
        (58, "A sede da empresa fica em Curitiba. O endereço do fornecedor é falso."),
    ]
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'Alice', ?, 'Ok.', 'rel-a1', 'inst-a')",
        refuted_cases + unconfirmed_cases + accepted_cases,
    )
    conn.executemany(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'TRABALHO', 'empresa', 'sede', 'Sao Paulo', 1.0, 15, 1, 1, 'rel-a1', 'inst-a')",
        [(24,), (25,)],
    )
    conn.commit()
    conn.close()

    expected_refusals = [
        *((conv_id, "source_contradicted") for conv_id, _ in refuted_cases),
        *((conv_id, "source_unconfirmed") for conv_id, _ in unconfirmed_cases),
    ]
    before_hash = _sha256(db_path)
    for conv_id, expected_reason in expected_refusals:
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=22,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert preview["eligible_for_apply"] is False
        assert preview["reason"] == expected_reason

        with pytest.raises(FactRemediationError) as exc:
            apply_fact_replacement(
                str(db_path),
                table="user_facts_v2",
                fact_id=22,
                expected_version=1,
                agent_instance="inst-a",
                relation_id="rel-a1",
                participant_user_id="user-a",
                new_value="Curitiba",
                source_conversation_id=conv_id,
            )
        assert exc.value.code == expected_reason

    assert _sha256(db_path) == before_hash
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    preserved = dict(
        conn.execute(
            "SELECT id, fact_value, is_current, version FROM user_facts_v2 WHERE id = 22"
        ).fetchone()
    )
    conn.close()
    assert preserved == {
        "id": 22,
        "fact_value": "Sao Paulo",
        "is_current": 1,
        "version": 1,
    }

    for target_fact_id, conv_id in ((24, 57), (25, 58)):
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=target_fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert preview["eligible_for_apply"] is True
        applied = apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=target_fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert applied["status"] == "applied"
        assert applied["fact_value"] == "Curitiba"
        assert applied["source_verification"]["match_mode"] == "participant_source_lexical"


def test_multiline_quotes_scoped_refutations_and_clause_questions(tmp_path: Path):
    db_path = tmp_path / "multiline_and_scoped_refutations.db"
    _seed_source_db(db_path)

    conn = sqlite3.connect(str(db_path))
    refuted_cases = [
        (60, "A sede da empresa fica em Curitiba. Isso é completamente falso."),
        (61, "É falso que a sede da empresa fica em Curitiba, talvez eu tenha entendido mal?"),
    ]
    unconfirmed_cases = [
        (62, 'A fonte disse: “\nA sede da empresa fica em Curitiba.\n”'),
        (63, 'A fonte disse: "\nA sede da empresa fica em Curitiba.\n"'),
        (64, "É falso que a sede da empresa fica em Curitiba?"),
    ]
    accepted_cases = [
        (65, "A sede da empresa fica em Curitiba, mas o endereço do fornecedor é falso"),
        (66, "A sede da empresa fica em Curitiba. O endereço do fornecedor mudou. Isso é falso."),
        (67, "A sede da empresa fica em Curitiba\n> Isso é falso."),
        (68, 'A fonte disse: “\nA sede da empresa fica em Curitiba.\n”\nA sede da empresa fica em Curitiba.'),
    ]
    conn.executemany(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'Alice', ?, 'Ok.', 'rel-a1', 'inst-a')",
        refuted_cases + unconfirmed_cases + accepted_cases,
    )
    conn.executemany(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (?, 'user-a', 'TRABALHO', 'empresa', 'sede', 'Sao Paulo', 1.0, 15, 1, 1, 'rel-a1', 'inst-a')",
        [(26,), (27,), (28,), (29,)],
    )
    conn.commit()
    conn.close()

    expected_refusals = [
        *((conv_id, "source_contradicted") for conv_id, _ in refuted_cases),
        *((conv_id, "source_unconfirmed") for conv_id, _ in unconfirmed_cases),
    ]
    before_hash = _sha256(db_path)
    for conv_id, expected_reason in expected_refusals:
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=22,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert preview["eligible_for_apply"] is False
        assert preview["reason"] == expected_reason

        with pytest.raises(FactRemediationError) as exc:
            apply_fact_replacement(
                str(db_path),
                table="user_facts_v2",
                fact_id=22,
                expected_version=1,
                agent_instance="inst-a",
                relation_id="rel-a1",
                participant_user_id="user-a",
                new_value="Curitiba",
                source_conversation_id=conv_id,
            )
        assert exc.value.code == expected_reason

    assert _sha256(db_path) == before_hash
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    preserved = dict(
        conn.execute(
            "SELECT id, fact_value, is_current, version FROM user_facts_v2 WHERE id = 22"
        ).fetchone()
    )
    conn.close()
    assert preserved == {
        "id": 22,
        "fact_value": "Sao Paulo",
        "is_current": 1,
        "version": 1,
    }

    for target_fact_id, conv_id in ((26, 65), (27, 66), (28, 67), (29, 68)):
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=target_fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert preview["eligible_for_apply"] is True
        applied = apply_fact_replacement(
            str(db_path),
            table="user_facts_v2",
            fact_id=target_fact_id,
            expected_version=1,
            agent_instance="inst-a",
            relation_id="rel-a1",
            participant_user_id="user-a",
            new_value="Curitiba",
            source_conversation_id=conv_id,
        )
        assert applied["status"] == "applied"
        assert applied["fact_value"] == "Curitiba"
        assert applied["source_verification"]["match_mode"] == "participant_source_lexical"
