"""Regression tests for participant grounding, quotes, and scoped refutations."""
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
    preview_fact_remediation,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_grounding_db(db_path: Path) -> None:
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
    conn.execute(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (15, 'user-a', 'Alice', 'O fornecedor da empresa fica em Curitiba.', 'Ok.', 'rel-a1', 'inst-a')"
    )
    conn.execute(
        "INSERT INTO conversations (id, user_id, user_name, user_input, ai_response, relation_id, agent_instance) "
        "VALUES (16, 'user-a', 'Alice', 'A sede da empresa fica em Curitiba.', 'Ok.', 'rel-a1', 'inst-a')"
    )
    conn.execute(
        "INSERT INTO user_facts_v2 (id, user_id, fact_category, fact_type, fact_attribute, fact_value, "
        "confidence, source_conversation_id, version, is_current, relation_id, agent_instance) "
        "VALUES (22, 'user-a', 'TRABALHO', 'empresa', 'sede', 'Sao Paulo', 1.0, 15, 1, 1, 'rel-a1', 'inst-a')"
    )
    conn.commit()
    conn.close()


def _assert_refused_cases_preserve_fact(
    db_path: Path,
    *,
    fact_id: int,
    expected_cases: list[tuple[int, str]],
) -> None:
    before_hash = _sha256(db_path)
    for conv_id, expected_reason in expected_cases:
        preview = preview_fact_remediation(
            str(db_path),
            table="user_facts_v2",
            fact_id=fact_id,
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
                fact_id=fact_id,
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
    original_row = dict(
        conn.execute(
            "SELECT id, fact_value, is_current, version FROM user_facts_v2 WHERE id = ?",
            (fact_id,),
        ).fetchone()
    )
    conn.close()
    assert original_row == {
        "id": fact_id,
        "fact_value": "Sao Paulo",
        "is_current": 1,
        "version": 1,
    }


def _assert_accepted_cases_apply(
    db_path: Path,
    cases: list[tuple[int, int]],
) -> None:
    for target_fact_id, conv_id in cases:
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


def test_refuted_or_false_marked_claim_is_refused_and_preserves_original_fact(tmp_path: Path):
    db_path = tmp_path / "refuted_facts.db"
    _seed_grounding_db(db_path)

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

    _assert_refused_cases_preserve_fact(
        db_path,
        fact_id=22,
        expected_cases=[
            *((conv_id, "source_contradicted") for conv_id, _ in refuted_cases),
            *((conv_id, "source_unconfirmed") for conv_id, _ in unconfirmed_quote_cases),
        ],
    )
    _assert_accepted_cases_apply(db_path, [(22, 16)])


def test_negation_precedence_multiline_blockquote_clause_modality_and_linked_refutation(
    tmp_path: Path,
):
    db_path = tmp_path / "grounding_regressions.db"
    _seed_grounding_db(db_path)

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

    _assert_refused_cases_preserve_fact(
        db_path,
        fact_id=22,
        expected_cases=[
            *((conv_id, "source_contradicted") for conv_id, _ in refuted_cases),
            *((conv_id, "source_unconfirmed") for conv_id, _ in unconfirmed_cases),
        ],
    )
    _assert_accepted_cases_apply(db_path, [(24, 57), (25, 58)])


def test_multiline_quotes_scoped_refutations_and_clause_questions(tmp_path: Path):
    db_path = tmp_path / "multiline_and_scoped_refutations.db"
    _seed_grounding_db(db_path)

    conn = sqlite3.connect(str(db_path))
    refuted_cases = [
        (60, "A sede da empresa fica em Curitiba. Isso é completamente falso."),
        (61, "É falso que a sede da empresa fica em Curitiba, talvez eu tenha entendido mal?"),
        (62, "A sede da empresa fica em Curitiba. Pensando melhor, isso é falso."),
        (63, "A sede da empresa fica em Curitiba. Pensando melhor. Isso é falso."),
        (64, "A sede da empresa fica em Curitiba, pensando melhor, isso é falso."),
        (65, "A sede da empresa fica em Curitiba. Isso é falso, entendeu?"),
        (66, "A sede da empresa fica em Curitiba. Pensando melhor, isso é falso, entendeu?"),
        (77, "A sede da empresa fica em Curitiba. Ou melhor isso é falso."),
        (78, "A sede da empresa fica em Curitiba, ou melhor isso é falso."),
    ]
    unconfirmed_cases = [
        (67, 'A fonte disse: “\nA sede da empresa fica em Curitiba.\n”'),
        (68, 'A fonte disse: "\nA sede da empresa fica em Curitiba.\n"'),
        (69, "É falso que a sede da empresa fica em Curitiba?"),
        (79, "A sede da empresa fica em Curitiba. Talvez isso seja falso."),
        (83, "A sede da empresa fica em Curitiba, talvez isso seja falso."),
        (86, "Talvez, a sede da empresa fica em Curitiba."),
        (87, "Possivelmente, a sede da empresa fica em Curitiba."),
        (88, "Talvez, pensando melhor, a sede da empresa fica em Curitiba."),
        (89, "Talvez, a sede da empresa não fica em Curitiba."),
        (90, "A sede da empresa fica em Curitiba. Talvez a sede da empresa não fique em Curitiba."),
        (91, "Talvez, se não me engano, a sede da empresa fica em Curitiba."),
        (92, "Talvez, pelo que lembro, a sede da empresa fica em Curitiba."),
        (93, "A sede da empresa fica em Curitiba. Talvez, pelo que lembro, a sede da empresa não fique em Curitiba."),
        (94, "Pelo que lembro, a sede da empresa fica em Curitiba."),
        (95, "Se não me engano, a sede da empresa fica em Curitiba."),
        (96, "Talvez, pelo que eu ainda lembro, a sede da empresa fica em Curitiba."),
        (97, "A sede da empresa fica em Curitiba. Pelo que lembro, a sede da empresa não fica em Curitiba."),
    ]
    accepted_cases = [
        (70, "A sede da empresa fica em Curitiba, mas o endereço do fornecedor é falso"),
        (71, "A sede da empresa fica em Curitiba. O endereço do fornecedor mudou. Isso é falso."),
        (72, "A sede da empresa fica em Curitiba\n> Isso é falso."),
        (73, 'A fonte disse: “\nA sede da empresa fica em Curitiba.\n”\nA sede da empresa fica em Curitiba.'),
        (74, "A sede da empresa fica em Curitiba. Pensando melhor, o endereço do fornecedor é falso."),
        (75, "A sede da empresa fica em Curitiba. O endereço do fornecedor mudou. Pensando melhor, isso é falso."),
        (76, "A sede da empresa fica em Curitiba. O endereço do fornecedor é falso, entendeu?"),
        (80, "A sede da empresa fica em Curitiba. Isso é falso, ou é verdade?"),
        (81, "A sede da empresa fica em Curitiba. Talvez chova, o fornecedor já enviou a documentação completa."),
        (82, "A sede da empresa fica em Curitiba. Ou melhor o endereço do fornecedor é falso."),
        (84, "A sede da empresa fica em Curitiba, talvez chova amanhã."),
        (85, "Talvez chova amanhã, a sede da empresa fica em Curitiba."),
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
        [(26,), (27,), (28,), (29,), (30,), (31,), (32,), (33,), (34,), (35,), (36,), (37,)],
    )
    conn.commit()
    conn.close()

    _assert_refused_cases_preserve_fact(
        db_path,
        fact_id=22,
        expected_cases=[
            *((conv_id, "source_contradicted") for conv_id, _ in refuted_cases),
            *((conv_id, "source_unconfirmed") for conv_id, _ in unconfirmed_cases),
        ],
    )
    _assert_accepted_cases_apply(
        db_path,
        [(26, 70), (27, 71), (28, 72), (29, 73), (30, 74), (31, 75), (32, 76), (33, 80), (34, 81), (35, 82), (36, 84), (37, 85)],
    )
