"""M2 — autenticacao de transporte: fronteira fail-closed de identidade (item 4).

Garantia do contrato M0 (principio 2 e Secao 6) e da Secao 5.1 do mestre:
IDs fornecidos pelo cliente sao atributos, nunca prova de acesso. Este
arquivo prova a fronteira de `engines/transport_identity.py`:

* **Ausencia de identidade**: pedido sem prova e recusado
  (`transport_identity_required`) e nada chega ao circuito;
* **Prova nao confiavel**: segredo desconhecido, revogado, expirado ou fora
  dos limites responde TODOS a mesma sentinela (`transport_identity_unproven`)
  — sem oraculo de existencia de credencial alheia;
* **Falsificacao**: claims de `agent_instance`/`participant_user_id`/
  `relation_id` que contradizem o vinculo da credencial sao recusados
  (`agent_instance_authentication_mismatch` /
  `relation_scope_required_for_production`) mesmo com credencial valida;
* **Isolamento entre instancias e relacoes**: a credencial so admite o proprio
  vinculo (instancia, Relation, participante) — nunca o de outra instancia,
  de outra Relation ou de outro participante;
* **Vinculo vivo**: a credencial caduca junto com o cadastro (Relation
  removida recusa mesmo com credencial valida);
* **Auditoria**: toda recusa vira linha em `transport_access_events` (sentinela
  e a PRESENCA dos claims, nunca valores, sem segredo), exigida pela Secao 6.4
  do contrato M0;
* **Segredo opaco**: gerado server-side, devolvido uma unica vez e nunca
  persistido (so o hash SHA-256).

A prova aqui e de CREDENCIAL: ela nao comprova a identidade humana por tras da
conexao — capacidade do hospedeiro nao comprovada, integracao fechada
(`docs/M2_AUTENTICACAO_TRANSPORTE.md`).

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import hashlib
import logging
import sqlite3
import sys
import threading
import uuid

import pytest

# `core/__init__` importa `core.embeddings` (`from openai import OpenAI`);
# o stub do conftest nao traz o atributo. Mesmo padrao dos demais testes.
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.database import HybridDatabaseManager  # noqa: E402
from core.db.transport_credentials import (  # noqa: E402
    credential_by_id,
    ensure_schema,
    secret_fingerprint,
)
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402
from engines.transport_identity import (  # noqa: E402
    INSTANCE_AUTH_MISMATCH,
    MAX_SECRET_CHARS,
    MIN_SECRET_CHARS,
    SCOPE_REQUIRED,
    TRANSPORT_IDENTITY_REQUIRED,
    TRANSPORT_IDENTITY_UNPROVEN,
    admit_transport_request,
    issue_transport_credential,
    revoke_transport_credential,
)

_INSTANCE_A = "jung_m2_a"
_INSTANCE_B = "jung_m2_b"

_CONTENT_TABLES = (
    "interiority_experiences",
    "interiority_elaborations",
    "interiority_voices",
    "knowledge_gaps",
)


def _db(tmp_path):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / "transport.db"), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    return db


def _register(db, participant, *, instance):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status="active",
        consent_status="granted",
    )


def _conversation(db, rel, *, instance, user):
    db.conn.execute(
        "INSERT INTO conversations"
        " (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (user, user, "pergunta", "resposta", rel, instance),
    )
    db.conn.commit()
    return int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _generator(voice, payload):
    return f"voz {voice} gerada no escopo admitido"


def _snapshot(db):
    return {
        table: int(db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in _CONTENT_TABLES
    }


def _denials(db):
    rows = db.conn.execute(
        "SELECT * FROM transport_access_events WHERE outcome = 'denied'"
        " ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def _issued(db, participant, relation, *, instance=_INSTANCE_A, **kwargs):
    return issue_transport_credential(
        db,
        agent_instance=instance,
        participant_user_id=participant,
        relation_id=relation,
        **kwargs,
    )


@pytest.fixture()
def scenario(tmp_path):
    """Duas instancias no MESMO banco: alice nas duas, carol so na A."""
    db = _db(tmp_path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)
    conv_a = _conversation(db, rel_a, instance=_INSTANCE_A, user="alice")
    circuit_a = InteriorityCircuit(db, _generator, agent_instance=_INSTANCE_A)
    return {
        "db": db,
        "rel_a": rel_a,
        "rel_b": rel_b,
        "rel_carol": rel_carol,
        "conv_a": conv_a,
        "circuit_a": circuit_a,
    }


# ---------------------------------------------------------------------------
# Ausencia de identidade
# ---------------------------------------------------------------------------


def test_access_without_proof_is_refused_and_nothing_written(scenario):
    db = scenario["db"]
    before = _snapshot(db)
    for credential in (None, "", "   "):
        with pytest.raises(ValueError) as exc:
            admit_transport_request(db, credential=credential)
        assert str(exc.value) == TRANSPORT_IDENTITY_REQUIRED
    assert _snapshot(db) == before
    denials = _denials(db)
    assert len(denials) == 3
    assert {row["reason"] for row in denials} == {TRANSPORT_IDENTITY_REQUIRED}


# ---------------------------------------------------------------------------
# Prova nao confiavel — sentinela UNIFORME (sem oraculo)
# ---------------------------------------------------------------------------


def test_unreliable_proof_refuses_with_one_uniform_sentinel(scenario):
    db = scenario["db"]
    before = _snapshot(db)
    issued = _issued(db, "alice", scenario["rel_a"])
    revoked = _issued(db, "alice", scenario["rel_a"])
    assert revoke_transport_credential(db, revoked["credential_id"]) is True
    expired = _issued(db, "alice", scenario["rel_a"], ttl_seconds=60)
    db.conn.execute(
        "UPDATE transport_credentials SET expires_at = ? WHERE credential_id = ?",
        ("2000-01-01T00:00:00+00:00", expired["credential_id"]),
    )
    db.conn.commit()

    sentinels = set()
    for credential in (
        "z" * (MIN_SECRET_CHARS + 2),  # segredo desconhecido
        revoked["secret"],  # revogado
        expired["secret"],  # expirado
        "curta",  # abaixo do limite de tamanho
        "a" * (MAX_SECRET_CHARS + 1),  # acima do limite de tamanho
    ):
        with pytest.raises(ValueError) as exc:
            admit_transport_request(db, credential=credential)
        sentinels.add(str(exc.value))
    # TODAS as provas nao confiaveis respondem a MESMA sentinela.
    assert sentinels == {TRANSPORT_IDENTITY_UNPROVEN}
    assert _snapshot(db) == before
    # A credencial valida do cenario nao foi tocada pelas recusas.
    assert admit_transport_request(db, credential=issued["secret"])


# ---------------------------------------------------------------------------
# Falsificacao de IDs com credencial valida
# ---------------------------------------------------------------------------


def test_falsified_instance_claim_refused(scenario):
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    before = _snapshot(db)
    with pytest.raises(ValueError) as exc:
        admit_transport_request(
            db,
            credential=issued["secret"],
            claimed_instance=_INSTANCE_B,
            claimed_participant="alice",
            claimed_relation_id=scenario["rel_a"],
        )
    assert str(exc.value) == INSTANCE_AUTH_MISMATCH
    assert _snapshot(db) == before
    assert _denials(db)[-1]["reason"] == INSTANCE_AUTH_MISMATCH


def test_falsified_participant_and_relation_claims_refused(scenario):
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    before = _snapshot(db)
    with pytest.raises(ValueError) as participant_exc:
        admit_transport_request(
            db,
            credential=issued["secret"],
            claimed_participant="carol",
        )
    with pytest.raises(ValueError) as relation_exc:
        admit_transport_request(
            db,
            credential=issued["secret"],
            claimed_relation_id=scenario["rel_carol"],
        )
    # Mesma sentinela canonica de escopo, sem oraculo de existencia.
    assert str(participant_exc.value) == SCOPE_REQUIRED
    assert str(relation_exc.value) == SCOPE_REQUIRED
    assert _snapshot(db) == before
    reasons = [row["reason"] for row in _denials(db)]
    assert reasons[-2:] == [SCOPE_REQUIRED, SCOPE_REQUIRED]


# ---------------------------------------------------------------------------
# Isolamento entre instancias e relacoes
# ---------------------------------------------------------------------------


def test_credential_only_admits_its_own_binding(scenario):
    db = scenario["db"]
    issued_a = _issued(db, "alice", scenario["rel_a"])
    identity = admit_transport_request(
        db,
        credential=issued_a["secret"],
        claimed_instance=_INSTANCE_A,
        claimed_participant="alice",
        claimed_relation_id=scenario["rel_a"],
    )
    assert identity.agent_instance == _INSTANCE_A
    assert identity.participant_user_id == "alice"
    assert identity.relation_id == scenario["rel_a"]
    assert identity.credential_id == issued_a["credential_id"]
    assert identity.claims() == {
        "agent_instance": _INSTANCE_A,
        "participant_user_id": "alice",
        "relation_id": scenario["rel_a"],
    }


def test_instances_and_relations_never_cross(scenario):
    db = scenario["db"]
    alice_a = _issued(db, "alice", scenario["rel_a"])
    alice_b = _issued(db, "alice", scenario["rel_b"], instance=_INSTANCE_B)
    carol_a = _issued(db, "carol", scenario["rel_carol"])

    # Credencial da instancia B nunca admite a instancia A (e vice-versa).
    with pytest.raises(ValueError) as exc_b:
        admit_transport_request(
            db, credential=alice_b["secret"], claimed_instance=_INSTANCE_A
        )
    assert str(exc_b.value) == INSTANCE_AUTH_MISMATCH
    # Mesmo participante, Relation de outra instancia: recusa canonica.
    with pytest.raises(ValueError) as exc_rel:
        admit_transport_request(
            db,
            credential=alice_a["secret"],
            claimed_relation_id=scenario["rel_b"],
        )
    assert str(exc_rel.value) == SCOPE_REQUIRED
    # Credencial de carol nunca admite o participante alice.
    with pytest.raises(ValueError) as exc_part:
        admit_transport_request(
            db, credential=carol_a["secret"], claimed_participant="alice"
        )
    assert str(exc_part.value) == SCOPE_REQUIRED

    # O vinculo devolvido e sempre o da credencial — nunca o do claim.
    identity_b = admit_transport_request(db, credential=alice_b["secret"])
    assert identity_b.agent_instance == _INSTANCE_B
    assert identity_b.relation_id == scenario["rel_b"]
    identity_carol = admit_transport_request(db, credential=carol_a["secret"])
    assert identity_carol.participant_user_id == "carol"
    assert identity_carol.relation_id == scenario["rel_carol"]


def test_credential_caducates_with_the_registration(scenario):
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    db.conn.execute(
        "DELETE FROM agent_relations WHERE relation_id = ?",
        (scenario["rel_a"],),
    )
    db.conn.commit()
    before = _snapshot(db)
    with pytest.raises(ValueError) as exc:
        admit_transport_request(db, credential=issued["secret"])
    assert str(exc.value) == SCOPE_REQUIRED
    assert _snapshot(db) == before


# ---------------------------------------------------------------------------
# Caminho feliz: identidade admitida e a UNICA usada pelo circuito
# ---------------------------------------------------------------------------


def test_admitted_identity_drives_the_circuit(scenario):
    db = scenario["db"]
    circuit_a = scenario["circuit_a"]
    issued = _issued(db, "alice", scenario["rel_a"])
    identity = admit_transport_request(
        db,
        credential=issued["secret"],
        claimed_instance=_INSTANCE_A,
        claimed_participant="alice",
        claimed_relation_id=scenario["rel_a"],
    )
    claims = identity.claims()
    circuit_a.intake_experience(
        participant_user_id=claims["participant_user_id"],
        content="experiencia admitida pela fronteira de transporte",
        source_refs=[f"conversation#{scenario['conv_a']}"],
        idempotency_key="exp-transport",
        relation_id=claims["relation_id"],
    )
    row = db.conn.execute(
        "SELECT * FROM interiority_experiences WHERE idempotency_key = 'exp-transport'"
    ).fetchone()
    assert row is not None
    assert row["agent_instance"] == _INSTANCE_A
    assert row["user_id"] == "alice"
    assert row["origin_relation_id"] == scenario["rel_a"]

    # Mesmo admitido, o claim falsificado nao passa da camada de dominio.
    before = _snapshot(db)
    with pytest.raises(ValueError) as exc:
        circuit_a.intake_experience(
            participant_user_id="carol",
            content="tentativa de escrever como carol",
            source_refs=[f"conversation#{scenario['conv_a']}"],
            idempotency_key="exp-forged",
            relation_id=scenario["rel_a"],
        )
    assert str(exc.value) == SCOPE_REQUIRED
    assert _snapshot(db) == before


# ---------------------------------------------------------------------------
# Emissao server-side, sob vinculo verificado
# ---------------------------------------------------------------------------


def test_issuance_requires_verified_registration_binding(scenario):
    db = scenario["db"]
    before = _snapshot(db)
    with pytest.raises(ValueError) as missing:
        _issued(db, "mallory", str(uuid.uuid4()))
    with pytest.raises(ValueError) as mixed:
        _issued(db, "carol", scenario["rel_a"])
    with pytest.raises(ValueError) as other_instance:
        _issued(db, "alice", scenario["rel_b"])
    with pytest.raises(ValueError) as incomplete:
        issue_transport_credential(
            db,
            agent_instance=_INSTANCE_A,
            participant_user_id="alice",
            relation_id="",
        )
    for exc in (missing, mixed, other_instance, incomplete):
        assert str(exc.value) == SCOPE_REQUIRED
    assert _snapshot(db) == before
    # Nenhum segredo chega a existir: o cadastro de credenciais segue vazio.
    ensure_schema(db)
    count = int(
        db.conn.execute("SELECT COUNT(*) FROM transport_credentials").fetchone()[0]
    )
    assert count == 0


def test_invalid_ttl_is_refused(scenario):
    db = scenario["db"]
    for ttl in (0, -5):
        with pytest.raises(ValueError) as exc:
            _issued(db, "alice", scenario["rel_a"], ttl_seconds=ttl)
        assert str(exc.value) == "invalid_ttl_seconds"


def test_secret_is_never_persisted_and_returned_once(scenario):
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    secret = issued["secret"]
    assert MIN_SECRET_CHARS <= len(secret) <= MAX_SECRET_CHARS

    row = credential_by_id(db, issued["credential_id"])
    assert row is not None
    assert "secret" not in row
    assert row["secret_hash"] != secret
    assert row["secret_hash"] == hashlib.sha256(secret.encode("utf-8")).hexdigest()
    assert row["secret_hash"] == secret_fingerprint(secret)

    # Nenhuma coluna de nenhuma linha guarda o segredo bruto.
    for stored in db.conn.execute("SELECT * FROM transport_credentials").fetchall():
        assert all(secret != str(value) for value in dict(stored).values())


def test_revocation_closes_access_persistently(scenario):
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    assert admit_transport_request(db, credential=issued["secret"])
    assert revoke_transport_credential(db, issued["credential_id"]) is True
    before = _snapshot(db)
    with pytest.raises(ValueError) as exc:
        admit_transport_request(db, credential=issued["secret"])
    assert str(exc.value) == TRANSPORT_IDENTITY_UNPROVEN
    assert _snapshot(db) == before
    # Revogar de novo nao reativa nada.
    assert revoke_transport_credential(db, issued["credential_id"]) is False


def test_relation_erasure_closes_credential_access(scenario):
    """Expurgo por Relation alcance a credencial: acesso fecha e nada volta."""
    from core.db.erase import erase_relation, verify_relation_erase

    db = scenario["db"]
    issued_a = _issued(db, "alice", scenario["rel_a"])
    issued_carol = _issued(db, "carol", scenario["rel_carol"])
    assert admit_transport_request(db, credential=issued_a["secret"])

    counts = erase_relation(db.conn, scenario["rel_a"])

    # A credencial da Relation alvo morre com ela; a vizinha fica intacta.
    assert counts.get("transport_credentials", 0) == 1
    before = _snapshot(db)
    with pytest.raises(ValueError) as exc:
        admit_transport_request(db, credential=issued_a["secret"])
    assert str(exc.value) == TRANSPORT_IDENTITY_UNPROVEN
    assert _snapshot(db) == before
    assert verify_relation_erase(db.conn, scenario["rel_a"]) == {}
    identity = admit_transport_request(db, credential=issued_carol["secret"])
    assert identity.relation_id == scenario["rel_carol"]


# ---------------------------------------------------------------------------
# Auditoria das recusas (contrato M0, Secao 6.4)
# ---------------------------------------------------------------------------


def test_denied_attempts_are_audited_without_secrets(scenario):
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    fabricated = "q" * (MIN_SECRET_CHARS + 4)
    with pytest.raises(ValueError):
        admit_transport_request(
            db,
            credential=fabricated,
            claimed_instance=_INSTANCE_B,
            claimed_participant="carol",
            claimed_relation_id=scenario["rel_carol"],
        )
    with pytest.raises(ValueError):
        admit_transport_request(
            db, credential=issued["secret"], claimed_participant="carol"
        )

    denials = _denials(db)
    assert len(denials) == 2
    unknown, forged = denials
    assert unknown["reason"] == TRANSPORT_IDENTITY_UNPROVEN
    assert unknown["claimed_instance_present"] == 1
    assert unknown["claimed_participant_present"] == 1
    assert unknown["claimed_relation_id_present"] == 1
    assert forged["reason"] == SCOPE_REQUIRED
    assert forged["credential_id"] == issued["credential_id"]
    assert forged["claimed_instance_present"] == 0
    assert forged["claimed_participant_present"] == 1
    assert forged["claimed_relation_id_present"] == 0
    # Nenhum segredo na trilha: nem o valido nem o fabricado.
    for row in denials:
        values = [str(value) for value in row.values() if value is not None]
        assert all(fabricated != value for value in values)
        assert all(issued["secret"] != value for value in values)


# ---------------------------------------------------------------------------
# Claim e dado arbitrario do cliente: valor nunca persistido nem logado
# ---------------------------------------------------------------------------

_PRIVATE_NOTE = "nota privada do cliente: diario intimo, cpf 123.456.789-00"

_TRAIL_TABLES = ("transport_access_events", "transport_credentials")
_CLAIM_NAMES = ("claimed_instance", "claimed_participant", "claimed_relation_id")


def _all_stored_values(db, tables):
    values = []
    for table in tables:
        for row in db.conn.execute(f"SELECT * FROM {table}").fetchall():
            values.extend(
                str(value) for value in dict(row).values() if value is not None
            )
    return values


def _assert_no_leak(db, caplog, payload, secret):
    """Nenhum valor de claim no banco (coluna a coluna) nem nos logs."""
    for stored in _all_stored_values(db, _TRAIL_TABLES):
        assert payload not in stored
        assert secret not in stored
        assert _PRIVATE_NOTE not in stored
    assert payload not in caplog.text
    assert secret not in caplog.text
    assert _PRIVATE_NOTE not in caplog.text


@pytest.mark.parametrize(
    "claim_name, sentinel",
    [
        ("claimed_instance", INSTANCE_AUTH_MISMATCH),
        ("claimed_participant", SCOPE_REQUIRED),
        ("claimed_relation_id", SCOPE_REQUIRED),
    ],
)
def test_claim_values_are_never_persisted_or_logged(
    scenario, caplog, claim_name, sentinel
):
    """O claim carrega o PROPRIO segredo e texto privado: trilha so a presenca."""
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    payload = f"{issued['secret']} {_PRIVATE_NOTE}"
    caplog.set_level(logging.DEBUG)
    before = _snapshot(db)
    with pytest.raises(ValueError) as exc:
        admit_transport_request(
            db, credential=issued["secret"], **{claim_name: payload}
        )
    assert str(exc.value) == sentinel
    assert _snapshot(db) == before
    _assert_no_leak(db, caplog, payload, issued["secret"])

    # Trilha de recusa preservada: sentinela, credential_id e presenca por
    # claim (o ausente fica 0 — nunca valor).
    denial = _denials(db)[-1]
    assert denial["reason"] == sentinel
    assert denial["credential_id"] == issued["credential_id"]
    for name in _CLAIM_NAMES:
        assert denial[f"{name}_present"] == (1 if name == claim_name else 0)


def test_claim_payloads_without_proof_stay_out_of_trail_and_logs(scenario, caplog):
    """Sem prova, claims com credencial/texto privado tambem nao vazam."""
    db = scenario["db"]
    issued = _issued(db, "alice", scenario["rel_a"])
    payload = f"{issued['secret']} {_PRIVATE_NOTE}"
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ValueError) as exc:
        admit_transport_request(
            db,
            credential=None,
            claimed_instance=payload,
            claimed_participant=payload,
            claimed_relation_id=payload,
        )
    assert str(exc.value) == TRANSPORT_IDENTITY_REQUIRED
    _assert_no_leak(db, caplog, payload, issued["secret"])
    denial = _denials(db)[-1]
    assert denial["reason"] == TRANSPORT_IDENTITY_REQUIRED
    assert (
        denial["claimed_instance_present"],
        denial["claimed_participant_present"],
        denial["claimed_relation_id_present"],
    ) == (1, 1, 1)
