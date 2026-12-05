"""M2 — agregado global de vontade auditavel por instancia (`will_global_aggregation`).

O agregado de vontade global (`core/db/will_global_aggregation`) e o campo
relacional agregado do metabolismo de vontade: contribuicoes numericas
LIMITADAS das Relations, sempre sob escopo resolvido e VALIDADO no servidor,
com envelope text-free e sem identificadores (`aggregate_provenance`):

- interface de PARTICIPANTE: EXIGE identidade (a omissao nunca concede
  privilegios); claim de instancia validado contra o vinculo confiavel do
  servidor; recorte da propria Relation com posse verificada; o nivel operador
  (total cross-Relation) so do admin decidido pela identidade administrativa
  CONFiAVEL DO SERVIDOR (`instance_config.ADMIN_USER_ID`) — as superficies nem
  recebem `admin_user_id` de chamada;
- interface INTERNA PRIVILEGIADA: chamada do servidor, sem contexto de
  participante; fontes internas globais so saem nela (a Relation nunca le
  material interno da instancia);
- vazamento negativo: `signal_summary`, `source`, `user_id`, identificadores
  de Relation e o legado nunca aparecem na saida;
- legado sem carimbo de instancia/escopo nunca conta e nunca e exposto
  (`legacy_unscoped` sempre `None`);
- falha (schema legado, consulta, escopo) responde `available: False` com
  motivo estavel — nunca um agregado global por substituicao silenciosa;
- chamador (`will_engine._global_will_aggregate_summary`): o claim de
  instancia nunca escolhe o tenancy e a falha nunca vira media neutra.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import inspect
import json
import logging
import sqlite3
import sys
import threading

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
from core.db import will_global_aggregation as wga  # noqa: E402
from will_engine import WillEngine  # noqa: E402

_INSTANCE_A = "jung_will_a"
_INSTANCE_B = "jung_will_b"
_SCOPE_REQUIRED = "relation_scope_required_for_production"
_INSTANCE_MISMATCH = "agent_instance_authentication_mismatch"
_ADMIN = "admin-will-1"

MARK_ALICE = "SEGREDO-TEXTO-DA-RELACAO-DA-ALICE"
MARK_BOB = "SEGREDO-TEXTO-DA-RELACAO-DO-BOB"
MARK_GLOBAL = "SEGREDO-TEXTO-GLOBAL-DA-INSTANCIA"
MARK_LEGACY = "SEGREDO-TEXTO-LEGADO-SEM-CARIMBO"
USER_ALICE = "user_secreto_da_alice"
USER_BOB = "user_secreto_do_bob"

ALL_MARKERS = (
    MARK_ALICE,
    MARK_BOB,
    MARK_GLOBAL,
    MARK_LEGACY,
    USER_ALICE,
    USER_BOB,
)


def _db(tmp_path, name="will.db", instance=_INSTANCE_A):
    """Banco real com schema completo e instancia fixa (caso de tenancy)."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / name), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = instance
    db._init_sqlite_schema()
    # Fontes de rumina do diagnostico (criadas em runtime por
    # `jung_rumination`): necessarias para o payload de fontes completo.
    db.conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS rumination_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            symbol_content TEXT,
            question_content TEXT,
            full_message TEXT,
            crystallized_at TEXT,
            relation_id TEXT,
            agent_instance TEXT
        );
        CREATE TABLE IF NOT EXISTS rumination_tensions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            tension_type TEXT,
            pole_a_content TEXT,
            pole_b_content TEXT,
            tension_description TEXT,
            intensity REAL,
            maturity_score REAL,
            status TEXT,
            relation_id TEXT,
            agent_instance TEXT
        );
        """
    )
    db.conn.commit()
    return db


def _register(db, participant, *, instance=_INSTANCE_A, **overrides):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status=overrides.get("status", "active"),
        consent_status=overrides.get("consent_status", "granted"),
    )


def _signal(
    conn,
    *,
    user,
    relation=None,
    instance=_INSTANCE_A,
    scope_kind="relation",
    cycle="2026-12-05",
    marker="",
    saber=0.5,
    relacionar=0.3,
    expressar=0.2,
    created_at="2026-12-05T10:00:00+00:00",
):
    """Sinal de conversa carimbado (ou nao) — texto privado so em `marker`."""
    conn.execute(
        """
        INSERT INTO agent_will_message_signals (
            user_id, conversation_id, cycle_id, phase, source,
            saber_delta, relacionar_delta, expressar_delta,
            dominant_signal, signal_summary, created_at,
            agent_instance, relation_id, scope_kind
        ) VALUES (?, 1, ?, 'conversation', ?, ?, ?, ?, 'saber', ?, ?, ?, ?, ?)
        """,
        (
            user,
            cycle,
            f"conversa-{marker}",
            saber,
            relacionar,
            expressar,
            f"resumo privado {marker}",
            created_at,
            instance,
            relation,
            scope_kind,
        ),
    )
    conn.commit()


def _internal_row(conn, table, *, user, instance=_INSTANCE_A, relation=None, scope_kind="global"):
    """Linha de fonte interna do Will (estado/pressao/pulso) carimbada."""
    columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    names = ["user_id", "cycle_id", "agent_instance", "relation_id", "scope_kind"]
    values = [user, "2026-12-05", instance, relation, scope_kind]
    if "phase" in columns:
        names.append("phase")
        values.append("will")
    conn.execute(
        f"INSERT INTO {table} ({', '.join(names)}) "
        f"VALUES ({', '.join('?' for _ in names)})",
        tuple(values),
    )
    conn.commit()


def _no_markers(payload, *extra):
    dump = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    for marker in (*ALL_MARKERS, *extra):
        assert marker not in dump
    return dump


# ---------------------------------------------------------------------------
# Nivel operador: contribuicoes limitadas, text-free e sem identificadores
# ---------------------------------------------------------------------------


def test_operator_aggregate_is_bounded_text_free_and_identifier_free(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    bob = _register(db, "participante_b")
    for _ in range(3):
        _signal(
            db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE,
            saber=0.6, relacionar=0.3, expressar=0.1,
        )
    for _ in range(2):
        _signal(
            db.conn, user=USER_BOB, relation=bob, marker=MARK_BOB,
            saber=0.1, relacionar=0.2, expressar=0.7,
        )

    report = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert report["available"] is True
    assert report["aggregate_key"] == "will_global_aggregation"
    assert report["agent_instance"] == _INSTANCE_A
    assert report["scope"] == "instance"
    assert report["counts"] == {"relation_count": 2, "signal_count": 5}
    assert report["scores"] == pytest.approx(
        {"saber": 0.35, "relacionar": 0.25, "expressar": 0.4}
    )
    assert report["dominant_will"] == "expressar"
    assert report["text_free"] is True
    assert report["legacy_unscoped"] is None
    provenance = report["aggregate_provenance"]
    assert provenance["aggregate_key"] == "will_global_aggregation"
    assert provenance["source_tables"][0] == "agent_will_message_signals"
    assert provenance["recomputed_on_read"] is True
    # Somente contagens, escores e proveniencia: nada de texto, nada de ids.
    assert "source_relation_ids" not in report
    assert "relation_id" not in report
    _no_markers(report, alice, bob)


def test_bounded_contributions_count_only_the_recentest_rows_per_relation(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    for index in range(2):
        _signal(
            db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE,
            saber=1.0, relacionar=0.0, expressar=0.0,
            created_at=f"2026-12-0{index + 1}T00:00:00+00:00",
        )
    for index in range(10):
        _signal(
            db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE,
            saber=0.0, relacionar=0.0, expressar=1.0,
            created_at=f"2026-12-04T0{index}:00:00+00:00",
        )

    report = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert report["available"] is True
    # O limite por Relation e verificavel: 12 linhas gravadas, 10 contam.
    assert report["counts"] == {"relation_count": 1, "signal_count": 10}
    assert report["scores"]["saber"] == 0.0
    assert report["dominant_will"] == "expressar"


def test_private_text_and_identifiers_never_cross_into_the_aggregate(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    bob = _register(db, "participante_b")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)
    _signal(db.conn, user=USER_BOB, relation=bob, marker=MARK_BOB)
    _signal(
        db.conn, user=USER_ALICE, relation=None, scope_kind="global",
        marker=MARK_GLOBAL,
    )
    _signal(
        db.conn, user=USER_ALICE, relation=None, scope_kind="global",
        instance=None, marker=MARK_LEGACY,
    )

    operator = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    _no_markers(operator, alice, bob)
    relation = wga.will_global_aggregate_report(
        db, participant_user_id="participante_a", relation_id=alice
    )
    assert relation["available"] is True
    _no_markers(relation, bob)


# ---------------------------------------------------------------------------
# Nivel Relation: cada Relation so le a si mesma
# ---------------------------------------------------------------------------


def test_relation_scope_reads_only_the_own_contribution(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    bob = _register(db, "participante_b")
    for _ in range(3):
        _signal(
            db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE,
            saber=0.6, relacionar=0.3, expressar=0.1,
        )
    for _ in range(2):
        _signal(
            db.conn, user=USER_BOB, relation=bob, marker=MARK_BOB,
            saber=0.1, relacionar=0.2, expressar=0.7,
        )

    report = wga.will_global_aggregate_report(
        db, participant_user_id="participante_a", relation_id=alice
    )
    assert report["available"] is True
    assert report["scope"] == "relation"
    assert report["relation_id"] == alice
    assert report["counts"] == {"relation_count": 1, "signal_count": 3}
    assert report["scores"] == pytest.approx(
        {"saber": 0.6, "relacionar": 0.3, "expressar": 0.1}
    )
    assert report["legacy_unscoped"] is None
    # Recorte proprio: nada da Relation vizinha, do global ou do legado.
    _no_markers(report, bob)

    # Sem claim explicito, a Relation do proprio participante resolve igual.
    implicit = wga.will_global_aggregate_report(db, participant_user_id="participante_b")
    assert implicit["available"] is True
    assert implicit["scope"] == "relation"
    assert implicit["counts"] == {"relation_count": 1, "signal_count": 2}
    assert implicit["scores"] == pytest.approx(
        {"saber": 0.1, "relacionar": 0.2, "expressar": 0.7}
    )
    _no_markers(implicit, alice)


def test_relation_scope_never_reads_instance_internals(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    bob = _register(db, "participante_b")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)
    _internal_row(db.conn, "agent_will_states", user="operador")
    _internal_row(db.conn, "agent_will_pulse_events", user="operador")
    _internal_row(
        db.conn, "agent_will_states", user=USER_ALICE, relation=alice,
        scope_kind="relation",
    )

    relation = wga.will_global_aggregate_report(
        db, participant_user_id="participante_a", relation_id=alice
    )
    assert relation["available"] is True
    # Material interno da instancia nunca entra no recorte da Relation.
    assert relation["internal_source_counts"] is None

    operator = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert operator["available"] is True
    assert operator["internal_source_counts"] == {
        "agent_will_states": 1,
        "agent_will_pressure_state": 0,
        "agent_will_pulse_events": 1,
    }
    _no_markers(operator, alice, bob)


# ---------------------------------------------------------------------------
# Recusas uniformes: identidade obrigatoria, claim nunca escolhe o tenancy
# ---------------------------------------------------------------------------


def test_omitted_identity_never_grants_the_instance_total(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)

    with pytest.raises(ValueError) as exc:
        wga.resolve_will_aggregate_scope(db, agent_instance=_INSTANCE_A)
    assert str(exc.value) == _SCOPE_REQUIRED

    report = wga.will_global_aggregate_report(db, agent_instance=_INSTANCE_A)
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == _SCOPE_REQUIRED
    assert "counts" not in report
    assert "scores" not in report
    assert "legacy_unscoped" not in report
    _no_markers(report, alice)

    # Nenhuma superficie recebe `admin_user_id` de chamada.
    for surface in (
        wga.will_global_aggregate_report,
        wga.internal_will_global_aggregate_report,
        wga.resolve_will_aggregate_scope,
        wga.resolve_internal_will_aggregate_scope,
    ):
        assert "admin_user_id" not in inspect.signature(surface).parameters
    # A interface interna nao aceita contexto de participante.
    for name in ("participant_user_id", "relation_id"):
        assert name not in inspect.signature(
            wga.internal_will_global_aggregate_report
        ).parameters
        assert name not in inspect.signature(
            wga.resolve_internal_will_aggregate_scope
        ).parameters


def test_falsified_instance_claim_is_refused(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    mallory = _register(db, "participante_b", instance=_INSTANCE_B)
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)
    _signal(
        db.conn, user=USER_BOB, relation=mallory, instance=_INSTANCE_B, marker=MARK_BOB
    )

    with pytest.raises(ValueError) as exc:
        wga.resolve_will_aggregate_scope(
            db, agent_instance=_INSTANCE_B, participant_user_id="participante_a"
        )
    assert str(exc.value) == _INSTANCE_MISMATCH

    report = wga.will_global_aggregate_report(
        db, agent_instance=_INSTANCE_B, participant_user_id="participante_a"
    )
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == _INSTANCE_MISMATCH
    assert "counts" not in report
    _no_markers(report, alice, mallory)


def test_foreign_and_unknown_relation_claims_refuse_uniformly(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    bob = _register(db, "participante_b")
    mallory = _register(db, "participante_c", instance=_INSTANCE_B)
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)

    reasons = []
    for claimed in (bob, "relacao-que-nao-existe", mallory):
        report = wga.will_global_aggregate_report(
            db, participant_user_id="participante_a", relation_id=claimed
        )
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert "counts" not in report
        reasons.append(report["reason"])
    # Mesma resposta para Relation alheia, inexistente e de outra instancia.
    assert reasons == [_SCOPE_REQUIRED] * 3

    # Claim sem participante: sem posse a conferir, mesma recusa.
    with pytest.raises(ValueError) as exc:
        wga.resolve_will_aggregate_scope(db, relation_id=alice)
    assert str(exc.value) == _SCOPE_REQUIRED


def test_participant_without_relation_never_reads_the_instance_total(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)

    report = wga.will_global_aggregate_report(db, participant_user_id="participante_c")
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == _SCOPE_REQUIRED
    assert "counts" not in report
    _no_markers(report, alice)


def test_ineligible_relation_is_refused_with_eligibility_sentinel(tmp_path):
    db = _db(tmp_path)
    dave = _register(db, "participante_d", consent_status="revoked")
    _signal(db.conn, user="user_do_dave", relation=dave)

    report = wga.will_global_aggregate_report(
        db, participant_user_id="participante_d", relation_id=dave
    )
    assert report["available"] is False
    assert report["reason"].startswith("relation_not_eligible")
    assert "counts" not in report


def test_trusted_admin_reads_the_instance_total_even_with_own_relation(
    tmp_path, monkeypatch
):
    """Admin decidido pela identidade administrativa CONFiAVEL do servidor."""
    import instance_config

    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)
    for _ in range(2):
        _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)
    _signal(db.conn, user="user_do_admin", relation=None, scope_kind="global")

    # Sem Relation propria: total cross-Relation da instancia.
    report = wga.will_global_aggregate_report(db, participant_user_id=_ADMIN)
    assert report["available"] is True
    assert report["scope"] == "instance"
    assert report["counts"] == {"relation_count": 1, "signal_count": 2}

    # Com Relation propria ATIVA: o operador continua lendo o total — a
    # Relation do admin nunca rebaixa o operador ao recorte.
    admin_relation = _register(db, _ADMIN)
    _signal(db.conn, user=_ADMIN, relation=admin_relation)
    with_relation = wga.will_global_aggregate_report(db, participant_user_id=_ADMIN)
    assert with_relation["available"] is True
    assert with_relation["scope"] == "instance"
    assert with_relation["counts"] == {"relation_count": 2, "signal_count": 3}

    # Claim EXPLICITO de Relation, sempre verificado, recorta a Relation pedida.
    narrowed = wga.will_global_aggregate_report(
        db, participant_user_id=_ADMIN, relation_id=admin_relation
    )
    assert narrowed["available"] is True
    assert narrowed["scope"] == "relation"
    assert narrowed["counts"] == {"relation_count": 1, "signal_count": 1}


# ---------------------------------------------------------------------------
# Legado conservador e falha como recusa (nunca substituicao silenciosa)
# ---------------------------------------------------------------------------


def test_legacy_unscoped_rows_are_never_counted_and_never_exposed(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    mallory = _register(db, "participante_b", instance=_INSTANCE_B)
    for _ in range(3):
        _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)
    # Global da instancia: nao e contribuicao de Relation — nao conta.
    _signal(
        db.conn, user=USER_ALICE, relation=None, scope_kind="global", marker=MARK_GLOBAL
    )
    # Legado sem carimbo de instancia: nao atribuivel — nunca conta.
    _signal(
        db.conn, user=USER_ALICE, relation=None, scope_kind="global",
        instance=None, marker=MARK_LEGACY,
    )
    # Vizinha de outra instancia em banco compartilhado: nunca conta.
    _signal(
        db.conn, user=USER_BOB, relation=mallory, instance=_INSTANCE_B, marker=MARK_BOB
    )
    _internal_row(db.conn, "agent_will_states", user="operador")
    _internal_row(db.conn, "agent_will_states", user="operador", instance=_INSTANCE_B)
    _internal_row(db.conn, "agent_will_states", user="operador", instance=None)

    report = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert report["available"] is True
    assert report["counts"] == {"relation_count": 1, "signal_count": 3}
    assert report["internal_source_counts"]["agent_will_states"] == 1
    # Contagem global de legado nunca exposta: chave explicitamente vazia.
    assert report["legacy_unscoped"] is None
    _no_markers(report, alice, mallory)


def test_schema_without_scope_columns_fails_closed(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)

    # Schema legado sem carimbo de escopo: o agregado recusa, nunca conta
    # linhas que nao garante isolamento.
    db.conn.execute("DROP TABLE agent_will_message_signals")
    db.conn.execute(
        """
        CREATE TABLE agent_will_message_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            cycle_id TEXT NOT NULL,
            saber_delta REAL,
            relacionar_delta REAL,
            expressar_delta REAL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.conn.commit()

    report = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert report["available"] is False
    assert report["reason"] == "instance_scope_column_missing"
    assert "counts" not in report
    assert "scores" not in report
    _no_markers(report, alice)

    # Tabela de fonte interna sem Relation/escopo tambem recusa o envelope.
    db.conn.execute("DROP TABLE agent_will_pulse_events")
    db.conn.execute(
        "CREATE TABLE agent_will_pulse_events ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, "
        "cycle_id TEXT NOT NULL, agent_instance TEXT, created_at DATETIME)"
    )
    db.conn.commit()
    db.conn.execute("DROP TABLE agent_will_message_signals")
    db.conn.execute(
        """
        CREATE TABLE agent_will_message_signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            cycle_id TEXT NOT NULL,
            saber_delta REAL,
            relacionar_delta REAL,
            expressar_delta REAL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            agent_instance TEXT,
            relation_id TEXT,
            scope_kind TEXT NOT NULL DEFAULT 'global'
        )
        """
    )
    db.conn.commit()

    internal = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert internal["available"] is False
    assert internal["reason"] == "relation_scope_column_missing"
    assert "counts" not in internal
    assert "internal_source_counts" not in internal


def test_query_failure_is_refused_without_substitution(tmp_path, monkeypatch):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)

    def _boom(*args, **kwargs):
        raise RuntimeError("consulta interrompida")

    monkeypatch.setattr(wga, "bounded_relation_contributions", _boom)
    report = wga.internal_will_global_aggregate_report(db, bound_instance=_INSTANCE_A)
    assert report["available"] is False
    assert report["reason"] == "will_global_aggregate_query_failed"
    # Nunca uma media neutra no lugar do erro.
    assert "counts" not in report
    assert "scores" not in report
    _no_markers(report, alice)


# ---------------------------------------------------------------------------
# Chamador: o campo global do Will segue o vinculo e nunca fabrica agregado
# ---------------------------------------------------------------------------


def test_will_context_global_field_has_no_identifiers_and_follows_the_bound_instance(
    tmp_path,
):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    bob = _register(db, "participante_b", instance=_INSTANCE_B)
    for _ in range(3):
        _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)
    _signal(db.conn, user=USER_BOB, relation=bob, instance=_INSTANCE_B, marker=MARK_BOB)

    engine = WillEngine(db)
    payload = engine._build_source_payload(
        user_id="user_secreto_da_alice",
        cycle_id="2026-12-05",
        source_phase="will",
        current_state={},
        world_state={},
        scope_kind="global",
    )
    field = payload["global_relation_signal_summary"]
    assert field["available"] is True
    assert field["relation_count"] == 1
    assert field["signal_count"] == 3
    assert "relacoes" in field["summary"]
    assert "source_relation_ids" not in field
    _no_markers(field, alice, bob)
    assert payload["source_summary"]["global_relation_signal_count"] == 1

    # Claim de instancia falsificado nunca escolhe o tenancy: o campo recusa
    # em vez de agregar a instancia alegada.
    forged = engine._build_source_payload(
        user_id="user_secreto_da_alice",
        cycle_id="2026-12-05",
        source_phase="will",
        current_state={},
        world_state={},
        agent_instance=_INSTANCE_B,
        scope_kind="global",
    )
    forged_field = forged["global_relation_signal_summary"]
    assert forged_field["available"] is False
    assert forged_field["reason"] == _INSTANCE_MISMATCH
    assert forged_field["scores"] is None
    assert forged["source_summary"]["global_relation_signal_count"] is None
    _no_markers(forged_field, alice, bob)

    # Motor vinculado a B agrega a instancia B — mesma regra, sem cruzamento.
    engine_b = WillEngine(db)
    engine_b.agent_instance = _INSTANCE_B
    payload_b = engine_b._build_source_payload(
        user_id="user_secreto_do_bob",
        cycle_id="2026-12-05",
        source_phase="will",
        current_state={},
        world_state={},
        agent_instance=_INSTANCE_B,
        scope_kind="global",
    )
    field_b = payload_b["global_relation_signal_summary"]
    assert field_b["available"] is True
    assert field_b["relation_count"] == 1
    assert field_b["signal_count"] == 1
    _no_markers(field_b, alice, bob)


def test_will_context_global_field_refuses_on_failure_instead_of_substituting(
    tmp_path, monkeypatch
):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    _signal(db.conn, user=USER_ALICE, relation=alice, marker=MARK_ALICE)

    def _boom(*args, **kwargs):
        raise RuntimeError("agregado indisponivel")

    monkeypatch.setattr(wga, "internal_will_global_aggregate_report", _boom)
    engine = WillEngine(db)
    payload = engine._build_source_payload(
        user_id="user_secreto_da_alice",
        cycle_id="2026-12-05",
        source_phase="will",
        current_state={},
        world_state={},
        scope_kind="global",
    )
    field = payload["global_relation_signal_summary"]
    assert field["available"] is False
    assert field["reason"] == "will_global_aggregate_query_failed"
    # Sem media neutra fabricada e sem contagem silenciosa de zero.
    assert field["scores"] is None
    assert field["relation_count"] is None
    assert payload["source_summary"]["global_relation_signal_count"] is None
    _no_markers(field, alice)


# ---------------------------------------------------------------------------
# Reason/log sem texto privado: so motivos estaveis de uma lista permitida
# ---------------------------------------------------------------------------


def _no_markers_in_logs(caplog, *extra):
    text = caplog.text
    for marker in (*ALL_MARKERS, *extra):
        assert marker not in text
    return text


def _raw_textual_signal(conn, *, user, relation, value, instance=_INSTANCE_A):
    """Linha com valor TEXTUAL privado numa coluna numerica (dado invalido).

    A conversao numerica levanta ``ValueError`` cuja mensagem ecoa o valor do
    banco — o texto jamais pode aparecer em ``reason`` nem no log.
    """
    conn.execute(
        """
        INSERT INTO agent_will_message_signals (
            user_id, conversation_id, cycle_id, phase, source,
            saber_delta, relacionar_delta, expressar_delta,
            dominant_signal, signal_summary, created_at,
            agent_instance, relation_id, scope_kind
        ) VALUES (?, 1, '2026-12-05', 'conversation', 'conversa',
                  ?, 0.2, 0.1, 'saber', '', '2026-12-05T10:00:00+00:00',
                  ?, ?, 'relation')
        """,
        (user, value, instance, relation),
    )
    conn.commit()


def test_invalid_db_value_with_private_text_never_reaches_reason_or_logs(
    tmp_path, caplog
):
    from core.db import aggregate_reasons as ar

    db = _db(tmp_path)
    alice = _register(db, "participante_a")
    _raw_textual_signal(db.conn, user=USER_ALICE, relation=alice, value=MARK_ALICE)

    with caplog.at_level(logging.WARNING):
        report = wga.internal_will_global_aggregate_report(
            db, bound_instance=_INSTANCE_A
        )
    assert report["available"] is False
    assert report["reason"] == "will_global_aggregate_query_failed"
    # O motivo e sempre um token da lista permitida — nunca texto da excecao.
    assert report["reason"] in ar.STABLE_REASONS
    assert "counts" not in report
    assert "scores" not in report
    _no_markers(report, alice)
    assert "will_global_aggregate_query_failed" in caplog.text
    _no_markers_in_logs(caplog, alice)

    # O campo global do Will (chamador interno) segue a mesma regra.
    caplog.clear()
    engine = WillEngine(db)
    payload = engine._build_source_payload(
        user_id=USER_ALICE,
        cycle_id="2026-12-05",
        source_phase="will",
        current_state={},
        world_state={},
        scope_kind="global",
    )
    field = payload["global_relation_signal_summary"]
    assert field["available"] is False
    assert field["reason"] == "will_global_aggregate_query_failed"
    _no_markers(field, alice)
    _no_markers_in_logs(caplog, alice)


def test_resolver_errors_with_private_text_never_reach_reason_or_logs(
    tmp_path, monkeypatch, caplog
):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")

    def _boom(*args, **kwargs):
        raise ValueError(f"claim invalido: {MARK_ALICE}")

    monkeypatch.setattr(wga, "resolve_will_aggregate_scope", _boom)
    with caplog.at_level(logging.WARNING):
        report = wga.will_global_aggregate_report(
            db, participant_user_id="participante_a", relation_id=alice
        )
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == "will_global_aggregate_query_failed"
    _no_markers(report, alice)
    _no_markers_in_logs(caplog, alice)

    # Sentinela autorizada suja de texto privado tambem vira motivo de
    # fallback: o texto da excecao nunca atravessa.
    caplog.clear()

    def _poisoned(*args, **kwargs):
        raise ValueError(f"{_SCOPE_REQUIRED}: {MARK_ALICE}")

    monkeypatch.setattr(wga, "resolve_will_aggregate_scope", _poisoned)
    with caplog.at_level(logging.WARNING):
        report = wga.will_global_aggregate_report(
            db, participant_user_id="participante_a", relation_id=alice
        )
    assert report["available"] is False
    assert report["reason"] == "will_global_aggregate_query_failed"
    _no_markers(report, alice)
    _no_markers_in_logs(caplog, alice)


def test_authorized_sentinels_are_preserved_and_db_suffix_stays_out(
    tmp_path, caplog
):
    db = _db(tmp_path)
    dave = _register(db, "participante_d", consent_status="revoked")
    # Valor PRIVADO gravado direto na linha do banco (dado invalido que a
    # API de cadastro nem aceita): o sufixo da sentinela ecoa esse valor.
    db.conn.execute(
        "UPDATE agent_relations SET consent_status = ? WHERE relation_id = ?",
        (f"revoked {MARK_ALICE}", dave),
    )
    db.conn.commit()
    _signal(db.conn, user=USER_ALICE, relation=dave, marker=MARK_ALICE)

    # Sentinela de elegibilidade com valor PRIVADO gravado no banco: a base
    # estavel preserva a sentinela autorizada e o sufixo derivado da linha
    # (status/consentimento) nunca e ecoado.
    with caplog.at_level(logging.WARNING):
        report = wga.will_global_aggregate_report(
            db, participant_user_id="participante_d", relation_id=dave
        )
    assert report["available"] is False
    assert report["reason"] == "relation_not_eligible"
    _no_markers(report, dave)
    _no_markers_in_logs(caplog, dave)


def test_sentinel_reasons_pass_through_exactly(tmp_path, monkeypatch):
    db = _db(tmp_path)
    alice = _register(db, "participante_a")

    for sentinel in (_SCOPE_REQUIRED, _INSTANCE_MISMATCH):
        def _sentinel(*args, _token=sentinel, **kwargs):
            raise ValueError(_token)

        monkeypatch.setattr(wga, "resolve_will_aggregate_scope", _sentinel)
        report = wga.will_global_aggregate_report(
            db, participant_user_id="participante_a", relation_id=alice
        )
        assert report["available"] is False
        assert report["reason"] == sentinel


def test_stable_failure_reason_returns_only_allowlisted_tokens():
    from core.db import aggregate_reasons as ar

    fallback = "will_global_aggregate_query_failed"
    # Token exato da lista permitida passa; nada mais.
    assert ar.stable_failure_reason(ValueError(_SCOPE_REQUIRED), fallback) == _SCOPE_REQUIRED
    assert ar.stable_failure_reason(ValueError(MARK_ALICE), fallback) == fallback
    assert ar.stable_failure_reason(
        ValueError(f"{_SCOPE_REQUIRED}: {MARK_ALICE}"), fallback
    ) == fallback
    assert ar.stable_failure_reason(RuntimeError(MARK_ALICE), fallback) == fallback
    assert ar.stable_failure_reason(ValueError(), fallback) == fallback
    assert ar.stable_failure_reason(ValueError(123), fallback) == fallback
    # Familia de elegibilidade: so a base estavel; o sufixo derivado do
    # banco (status/consentimento) nunca e devolvido.
    assert ar.stable_failure_reason(
        ValueError("relation_not_eligible:status=active,consent=granted"), fallback
    ) == "relation_not_eligible"
    assert ar.stable_failure_reason(
        ValueError(f"relation_not_eligible:consent={MARK_ALICE}"), fallback
    ) == "relation_not_eligible"
    # Nome de familia parecido, sem os dois-pontos, nao e a sentinela.
    assert ar.stable_reason(
        "relation_not_eligible_for_consolidation", fallback
    ) == fallback
    assert ar.stable_reason(None, fallback) == fallback
