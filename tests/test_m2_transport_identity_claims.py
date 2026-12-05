"""M2 — autenticacao de transporte: valor de claim nunca persistido nem logado.

Claims (`agent_instance`, `participant_user_id`, `relation_id`) sao dados
arbitrarios do cliente: podem carregar o PROPRIO segredo da credencial ou
texto privado. A auditoria de recusa (contrato M0, Secao 6.4) registra apenas
a sentinela, o `credential_id` e a PRESENCA de cada claim — nunca o valor.
Este arquivo prova, banco coluna a coluna e log por log, que nenhum valor de
claim (segredo ou texto privado) chega a `transport_access_events` nem a
`transport_credentials`, preservando a trilha util de recusa.

Os demais testes da fronteira ficam em `test_m2_transport_identity.py`; os
helpers e a fixture `scenario` ficam em `m2_transport_identity_support.py`.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import logging

import pytest

# O modulo de suporte registra o stub de `openai` antes de qualquer import do
# projeto; importe-o sempre em primeiro lugar.
from tests.m2_transport_identity_support import (  # noqa: E402,F401
    _denials,
    _issued,
    _snapshot,
    scenario,
)
from engines.transport_identity import (  # noqa: E402
    INSTANCE_AUTH_MISMATCH,
    SCOPE_REQUIRED,
    TRANSPORT_IDENTITY_REQUIRED,
    admit_transport_request,
)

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
