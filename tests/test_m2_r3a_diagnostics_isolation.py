"""M2/R3a adaptado — diagnosticos de fallback e proatividade sob o contrato M2.

Corte da Secao 5.1 do documento mestre (item "R3a adaptado ao novo contrato"
do `docs/M2_CORTE_ISOLAMENTO.md`): os diagnosticos de fallback
(`agent_will_states`/`agent_meta_consciousness`) e de proatividade
(`proactive_approaches`, cooldown relacional) passam a resolver escopo com a
mesma verificacao M2 do circuito de interioridade:

- isolamento por instancia e Relation sobre o MESMO banco (caso mais duro);
- claim de Relation so resolve com consistencia de cadastro VERIFICADA sob a
  instancia vinculada — sem cadastro, de outro participante ou de outra
  instancia respondem a MESMA sentinela canonica
  (`relation_scope_required_for_production`), sem oraculo de existencia;
- participante VAZIO nunca confere posse: o claim nao resolve so por existir,
  e os fluxos relacionais (pressao, entrega, leituras) propagam o
  `user_id` do pedido como participante alegado;
- a instancia vinculada NO SERVIDOR nunca e substituida pela recebida: uma
  alegacao de outra instancia e recusada
  (`agent_instance_authentication_mismatch`), mesmo com uma Relation valida
  nela;
- ausencia de vazamento: nenhuma linha, marcador ou decisao de cooldown de
  outro escopo entra no diagnostico;
- trilha de revisao preservada: `knowledge_gap_revisions` (revisao de
  questoes) e a trilha `r3b_diagnostics` persistida nao sao reescritas pelos
  diagnosticos, e cada escopo le so a propria trilha;
- falhas observaveis e fechadas: recusa com sentinela/codigo estavel, nada
  gravado e nenhuma degradacao para escopo mais amplo.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import json
import sqlite3
import sys
import threading
import types
from datetime import datetime

import pytest

# `core/__init__` importa `core.embeddings` (`from openai import OpenAI`);
# o stub do conftest nao traz o atributo. Mesmo padrao dos demais testes M2.
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

import jung_proactive_advanced as proactive  # noqa: E402
from core.database import HybridDatabaseManager  # noqa: E402
from core.db.relation_scope import resolve_relation_query_scope  # noqa: E402
from engines.fallback_diagnostics import compute_table_fallback_telemetry  # noqa: E402
from engines.interiority_circuit import InteriorityCircuit  # noqa: E402
from engines.will_scope import (
    scope_context,
    scope_where_clause,
    verify_relation_scope_claim,
)  # noqa: E402
from will_engine import WillEngine  # noqa: E402

_INSTANCE_A = "jung_m2_a"
_INSTANCE_B = "jung_m2_b"
_SCOPE_REQUIRED = "relation_scope_required_for_production"
_INSTANCE_MISMATCH = "agent_instance_authentication_mismatch"

MARK_A = "SEGREDO_DA_INSTANCIA_A_NAO_PODE_VAZAR"
MARK_B = "SEGREDO_DA_INSTANCIA_B_NAO_PODE_VAZAR"
MARK_CAROL = "SEGREDO_DA_RELACAO_DA_CAROL_NAO_PODE_VAZAR"


def _db():
    """Um banco, duas instancias: tenancy so pelas colunas de escopo."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(":memory:", check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    db._init_will_scope_schema()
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


def _register(db, participant, *, instance):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status="active",
        consent_status="granted",
    )


def _seed_will_state(db, *, user, instance, relation, marker, status, ts):
    """Uma linha de diagnostico de fallback com marcador unico por escopo."""
    summary = json.dumps(
        {
            "r3b_diagnostics": {
                "component": "will_engine:will",
                "fallback_reason": "invalid_json" if status == "fallback" else None,
                "policy_version": "r3b_retry_v1",
                "attempts": [{"attempt": 1, "outcome": "failed", "reason": "invalid_json"}],
                "marker": marker,
            }
        }
    )
    db.conn.execute(
        "INSERT INTO agent_will_states"
        " (user_id, cycle_id, phase, status, source_summary_json, agent_instance,"
        "  relation_id, scope_kind, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (user, f"ciclo-{marker}", "will", status, summary, instance, relation, "relation", ts),
    )
    db.conn.commit()


def _seed_meta(db, *, user, instance, marker, ts):
    db.conn.execute(
        "INSERT INTO agent_meta_consciousness"
        " (user_id, agent_instance, cycle_id, phase, status, dominant_form, created_at)"
        " VALUES (?, ?, ?, 'identity', 'generated', ?, ?)",
        (user, instance, f"ciclo-{marker}", marker, ts),
    )
    db.conn.commit()


def _seed_tension(db, *, user, instance, marker):
    """Uma tensao ruminativa com marcador unico por instancia."""
    db.conn.execute(
        "INSERT INTO rumination_tensions"
        " (user_id, tension_type, pole_a_content, pole_b_content,"
        "  tension_description, intensity, maturity_score, status,"
        "  agent_instance)"
        " VALUES (?, 'contradiction', ?, ?, ?, 0.8, 0.7, 'open', ?)",
        (user, marker, marker, marker, instance),
    )
    db.conn.commit()


def _seed_proactive(db, *, user, instance, relation, ts):
    db.conn.execute(
        "INSERT INTO proactive_approaches"
        " (user_id, agent_instance, relation_id, timestamp) VALUES (?, ?, ?, ?)",
        (user, instance, relation, ts),
    )
    db.conn.commit()


def _proactive_table(db):
    db.conn.execute(
        "CREATE TABLE IF NOT EXISTS proactive_approaches ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, agent_instance TEXT,"
        " relation_id TEXT, timestamp TEXT)"
    )
    db.conn.commit()


def _telemetry(db, scope, user="alice"):
    cursor = db.conn.cursor()
    clause, params = scope_where_clause(cursor, "agent_will_states", scope)
    rows = db.conn.execute(
        "SELECT source_summary_json FROM agent_will_states WHERE user_id = ?"
        + clause
        + " ORDER BY created_at DESC, id DESC",
        (user, *params),
    ).fetchall()
    return compute_table_fallback_telemetry(
        cursor,
        table="agent_will_states",
        user_id=user,
        where_clause=clause,
        where_params=params,
    ), [json.loads(row["source_summary_json"]) for row in rows]


def _scope(db, *, instance, relation, user="alice"):
    """Escopo com a instancia do servidor explicita (vinculo, nao claim)."""
    return scope_context(
        db,
        bound_instance=instance,
        relation_id=relation,
        scope_kind="relation",
        resolve_participant_user_id=user,
    )


@pytest.fixture()
def scenario():
    """Duas instancias no mesmo banco: alice participa das duas, carol so da A."""
    db = _db()
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    rel_carol = _register(db, "carol", instance=_INSTANCE_A)

    for user, instance, relation, marker, status, ts in (
        ("alice", _INSTANCE_A, rel_a, MARK_A, "fallback", "2026-12-01 10:00:00"),
        ("alice", _INSTANCE_A, rel_a, MARK_A + "-ok", "generated", "2026-12-01 09:00:00"),
        ("alice", _INSTANCE_B, rel_b, MARK_B, "fallback", "2026-12-01 11:00:00"),
        ("alice", _INSTANCE_B, rel_b, MARK_B + "-ok", "generated", "2026-12-01 08:00:00"),
        ("carol", _INSTANCE_A, rel_carol, MARK_CAROL, "fallback", "2026-12-01 12:00:00"),
    ):
        _seed_will_state(
            db,
            user=user,
            instance=instance,
            relation=relation,
            marker=marker,
            status=status,
            ts=ts,
        )

    _seed_meta(db, user="alice", instance=_INSTANCE_A, marker=MARK_A, ts="2026-12-01 10:00:00")
    _seed_meta(db, user="alice", instance=_INSTANCE_B, marker=MARK_B, ts="2026-12-01 11:00:00")
    _seed_tension(db, user="alice", instance=_INSTANCE_A, marker=MARK_A)
    _seed_tension(db, user="alice", instance=_INSTANCE_B, marker=MARK_B)

    _proactive_table(db)
    _seed_proactive(
        db, user="alice", instance=_INSTANCE_A, relation=rel_a, ts="2026-12-01 10:00:00"
    )
    _seed_proactive(
        db, user="alice", instance=_INSTANCE_B, relation=rel_b, ts="2026-12-01 12:00:00"
    )
    _seed_proactive(db, user="alice", instance=None, relation=None, ts="2026-12-01 11:00:00")

    try:
        yield {
            "db": db,
            "rel_a": rel_a,
            "rel_b": rel_b,
            "rel_carol": rel_carol,
        }
    finally:
        db.conn.close()


# ---------------------------------------------------------------------------
# isolamento por instancia e Relation
# ---------------------------------------------------------------------------


def test_fallback_telemetry_is_isolated_per_instance_and_relation(scenario):
    """Cada escopo diagnostica so as proprias linhas; nada cruza."""
    db = scenario["db"]

    for instance, relation, marker in (
        (_INSTANCE_A, scenario["rel_a"], MARK_A),
        (_INSTANCE_B, scenario["rel_b"], MARK_B),
    ):
        scope = _scope(db, instance=instance, relation=relation)
        telemetry, summaries = _telemetry(db, scope)

        assert telemetry["fallback_count_recent"] == 1
        assert telemetry["total_evaluations_recent"] == 2
        assert telemetry["epistemic_status"] == "heuristic_contingency"
        assert telemetry["last_valid_evaluation"]["status"] == "generated"
        # Trilha de revisao do proprio escopo preservada e legivel.
        trail = [s["r3b_diagnostics"] for s in summaries]
        assert [t["policy_version"] for t in trail] == ["r3b_retry_v1"] * 2
        assert any(t["marker"].startswith(marker) for t in trail)
        dump = json.dumps(summaries, ensure_ascii=False)
        for other in (MARK_A, MARK_B, MARK_CAROL):
            if not marker.startswith(other):
                assert other not in dump

    scope_carol = _scope(db, instance=_INSTANCE_A, relation=scenario["rel_carol"], user="carol")
    _, summaries = _telemetry(db, scope_carol, user="carol")
    assert [s["r3b_diagnostics"]["marker"] for s in summaries] == [MARK_CAROL]


def test_meta_diagnostics_never_cross_instances(scenario):
    """A leitura metaconsciente que alimenta o diagnostico do Will e por instancia."""
    db = scenario["db"]
    fake_a = types.SimpleNamespace(db=db, agent_instance=_INSTANCE_A)
    fake_b = types.SimpleNamespace(db=db, agent_instance=_INSTANCE_B)

    assert WillEngine._latest_meta_consciousness(fake_a, "alice")["dominant_form"] == MARK_A
    assert WillEngine._latest_meta_consciousness(fake_b, "alice")["dominant_form"] == MARK_B


def test_proactive_cooldown_diagnostics_never_cross_scopes(scenario):
    """O diagnostico de cooldown decide so com o historico do proprio escopo."""
    db = scenario["db"]
    system = object.__new__(proactive.ProactiveAdvancedSystem)
    system.db = db

    scoped_a = system._relational_cooldown_until(
        "alice", 6.0, agent_instance=_INSTANCE_A, relation_id=scenario["rel_a"]
    )
    scoped_b = system._relational_cooldown_until(
        "alice", 6.0, agent_instance=_INSTANCE_B, relation_id=scenario["rel_b"]
    )
    # Cada escopo ve apenas a propria linha: prazos distintos e corretos.
    assert scoped_a == datetime(2026, 12, 1, 16, 0)
    assert scoped_b == datetime(2026, 12, 1, 18, 0)

    # Caminho legado (sem claim): continua permissivo no texto, mas nunca
    # decide com o historico da OUTRA instancia (a linha de B, 12:00, fica de
    # fora; valem a linha da instancia A e a legada sem carimbo, 11:00).
    legacy = system._relational_cooldown_until("alice", 6.0)
    assert legacy == datetime(2026, 12, 1, 17, 0)


# ---------------------------------------------------------------------------
# claims falsificados: resposta uniforme, sem oraculo de existencia
# ---------------------------------------------------------------------------


def test_falsified_relation_claims_answer_one_uniform_sentinel(scenario):
    """Inexistente, alheio e de outra instancia respondem IGUAL (sem oraculo)."""
    db = scenario["db"]
    claims = {
        "inexistente": "relation-que-nao-existe",
        "de_outro_participante": scenario["rel_carol"],
        "de_outra_instancia": scenario["rel_b"],
    }
    before_states = int(
        db.conn.execute("SELECT COUNT(*) FROM agent_will_states").fetchone()[0]
    )
    before_approaches = int(
        db.conn.execute("SELECT COUNT(*) FROM proactive_approaches").fetchone()[0]
    )

    refusals = {}
    for label, claim in claims.items():
        messages = []
        with pytest.raises(ValueError) as excinfo:
            _scope(db, instance=_INSTANCE_A, relation=claim)
        messages.append(str(excinfo.value))

        # Resolvedor de consultas brutas (proatividade): mesma sentinela, e o
        # leitor segue com envelope fechado (1 = 0) sem oraculo.
        query_scope = resolve_relation_query_scope(
            db, "alice", relation_id=claim, agent_instance=_INSTANCE_A
        )
        assert query_scope.denied == _SCOPE_REQUIRED
        assert query_scope.sql(("id", "relation_id"))[0] == " AND 1 = 0"
        with pytest.raises(ValueError) as production_exc:
            query_scope.require_production()
        messages.append(str(production_exc.value))
        refusals[label] = messages

    assert all(msgs == [_SCOPE_REQUIRED] * 2 for msgs in refusals.values())
    assert len({tuple(msgs) for msgs in refusals.values()}) == 1

    # Falha fechada e observavel: nada lido de outro escopo nem gravado.
    assert int(db.conn.execute("SELECT COUNT(*) FROM agent_will_states").fetchone()[0]) == before_states
    assert (
        int(db.conn.execute("SELECT COUNT(*) FROM proactive_approaches").fetchone()[0])
        == before_approaches
    )


def test_proactive_diagnostics_refusal_is_observable_and_closed(scenario, monkeypatch):
    """O pulso proativo diagnostica a recusa com codigo estavel e nao gera nada."""
    db = scenario["db"]
    system = object.__new__(proactive.ProactiveAdvancedSystem)
    system.db = db
    system.cooldown_hours = 6
    system._refresh_runtime_settings = lambda: None

    def _must_not_generate(**_kwargs):
        raise AssertionError("o gerador nao pode ser alcancado com claim recusado")

    monkeypatch.setattr(proactive, "send_to_xai", _must_not_generate)
    before = int(
        db.conn.execute("SELECT COUNT(*) FROM proactive_approaches").fetchone()[0]
    )

    for claim in ("relation-que-nao-existe", scenario["rel_carol"], scenario["rel_b"]):
        payload, reason = system.generate_pressure_based_message_with_diagnostics(
            "alice",
            "Alice",
            {},
            scope={"agent_instance": _INSTANCE_A, "relation_id": claim},
        )
        assert (payload, reason) == (None, "scope_denied")

    assert (
        int(db.conn.execute("SELECT COUNT(*) FROM proactive_approaches").fetchone()[0])
        == before
    )


# ---------------------------------------------------------------------------
# trilha de revisao preservada
# ---------------------------------------------------------------------------


def test_review_trail_is_preserved_through_diagnostics(scenario):
    """Diagnosticos nunca reescrevem a trilha de revisao de questoes."""
    db = scenario["db"]
    rel_a = scenario["rel_a"]
    circuit = InteriorityCircuit(db, lambda voice, payload: f"voz {voice}", agent_instance=_INSTANCE_A)
    db.conn.execute(
        "INSERT INTO conversations (user_id, user_name, user_input, ai_response, relation_id, agent_instance)"
        " VALUES ('alice', 'alice', 'pergunta', 'resposta', ?, ?)",
        (rel_a, _INSTANCE_A),
    )
    db.conn.commit()
    conv_id = int(db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])

    result = circuit.propose_question(
        participant_user_id="alice",
        topic="memoria",
        the_gap="questao viva para a trilha de revisao",
        question_kind="sense_question",
        source_kind="conversation",
        relevance_justification="teste de preservacao da trilha",
        source_refs=[f"conversation#{conv_id}"],
        relation_id=rel_a,
    )
    assert result["accepted"] is True
    gap_id = int(
        db.conn.execute("SELECT id FROM knowledge_gaps ORDER BY id DESC LIMIT 1").fetchone()[0]
    )
    circuit.revise_question(
        gap_id=gap_id,
        new_state="investigating",
        participant_user_id="alice",
        relation_id=rel_a,
        reason="trilha de revisao do teste",
    )

    def _trail():
        return [
            tuple(row)
            for row in db.conn.execute(
                "SELECT gap_id, question_state, change_kind, reason, created_at"
                " FROM knowledge_gap_revisions ORDER BY id"
            ).fetchall()
        ]

    def _diagnostic_trail():
        return [
            row["source_summary_json"]
            for row in db.conn.execute(
                "SELECT source_summary_json FROM agent_will_states ORDER BY id"
            ).fetchall()
        ]

    trail_before = _trail()
    diagnostics_before = _diagnostic_trail()
    assert trail_before, "a revisao precisa existir antes do diagnostico"

    # Ciclo de diagnosticos: leituras de todos os escopos + claims recusados.
    for instance, relation in (
        (_INSTANCE_A, rel_a),
        (_INSTANCE_B, scenario["rel_b"]),
        (_INSTANCE_A, scenario["rel_carol"]),
    ):
        try:
            scope = _scope(db, instance=instance, relation=relation)
        except ValueError:
            continue
        _telemetry(db, scope)
    for claim in ("relation-que-nao-existe", scenario["rel_carol"], scenario["rel_b"]):
        with pytest.raises(ValueError):
            _scope(db, instance=_INSTANCE_A, relation=claim)

    assert _trail() == trail_before
    assert _diagnostic_trail() == diagnostics_before


# ---------------------------------------------------------------------------
# participante obrigatorio (revisao M2/R3a)
# ---------------------------------------------------------------------------


def test_relation_claims_refuse_empty_participant(scenario):
    """Sem participante nao ha posse: a Relation nunca resolve so por existir."""
    db = scenario["db"]
    rel_a = scenario["rel_a"]

    for empty in ("", "   ", None):
        with pytest.raises(ValueError) as excinfo:
            verify_relation_scope_claim(
                db,
                participant_user_id=empty,
                agent_instance=_INSTANCE_A,
                relation_id=rel_a,
            )
        assert str(excinfo.value) == _SCOPE_REQUIRED

    # Chamadas diretas aos resolvedores de escopo tambem recusam.
    with pytest.raises(ValueError) as excinfo:
        scope_context(db, relation_id=rel_a, scope_kind="relation")
    assert str(excinfo.value) == _SCOPE_REQUIRED
    with pytest.raises(ValueError) as excinfo:
        db.resolve_will_scope(relation_id=rel_a)
    assert str(excinfo.value) == _SCOPE_REQUIRED

    # Com o participante, a MESMA Relation resolve normalmente.
    assert (
        verify_relation_scope_claim(
            db,
            participant_user_id="alice",
            agent_instance=_INSTANCE_A,
            relation_id=rel_a,
        )
        == rel_a
    )


def test_pressure_and_will_flows_propagate_the_participant(scenario):
    """Fluxos de pressao/leitura conferem posse pelo participante do pedido."""
    db = scenario["db"]
    rel_carol = scenario["rel_carol"]

    from will_engine import load_latest_will_state
    from will_pressure import load_latest_pressure_state

    # Claim da Relation de OUTRO participante: recusado pelo fluxo. Sem a
    # propagacao do user_id, o resolvedor aceitaria a Relation existente.
    for reader in (load_latest_will_state, load_latest_pressure_state):
        with pytest.raises(ValueError) as excinfo:
            reader(db, "alice", relation_id=rel_carol, scope_kind="relation")
        assert str(excinfo.value) == _SCOPE_REQUIRED

    # O dono da Relation le o proprio estado (escopo resolvido, sem recusa).
    state = load_latest_will_state(
        db,
        "carol",
        relation_id=rel_carol,
        scope_kind="relation",
    )
    assert state and MARK_CAROL in json.dumps(state, ensure_ascii=False)
    assert MARK_A not in json.dumps(state, ensure_ascii=False)
    assert (
        load_latest_pressure_state(db, "carol", relation_id=rel_carol, scope_kind="relation")
        is None
    )


def test_delivery_record_propagates_the_participant(scenario, monkeypatch):
    """O registro de entrega confere posse pelo participante do pedido."""
    import engines.will_proactive_record as proactive_record

    db = scenario["db"]
    recorded = []
    monkeypatch.setattr(
        proactive_record,
        "record_delivery",
        lambda _db, _expression_id, expected: recorded.append(expected) or None,
    )
    monkeypatch.setattr(proactive_record, "run_pending_effects", lambda *a, **k: None)
    system = object.__new__(proactive.ProactiveAdvancedSystem)
    system.db = db

    payload = {
        "will_expression_id": 1,
        "will_scope": {
            "agent_instance": _INSTANCE_A,
            "scope_kind": "relation",
            "relation_id": scenario["rel_carol"],
        },
    }
    with pytest.raises(ValueError) as excinfo:
        system.record_pressure_based_message("alice", "Alice", payload)
    assert str(excinfo.value) == _SCOPE_REQUIRED
    assert recorded == []

    # Participante dono da Relation: o escopo resolve e a entrega e registrada.
    payload["will_scope"]["relation_id"] = scenario["rel_a"]
    system.record_pressure_based_message("alice", "Alice", payload)
    assert recorded and recorded[0]["user_id"] == "alice"
    assert recorded[0]["relation_id"] == scenario["rel_a"]


def test_delivery_record_refuses_a_substituted_bound_instance(scenario, monkeypatch):
    """`bound_instance` recebido nunca e o vinculo do servidor: a substituicao e recusada."""
    import engines.will_proactive_record as proactive_record

    db = scenario["db"]
    recorded = []
    effects = []
    monkeypatch.setattr(
        proactive_record,
        "record_delivery",
        lambda _db, _expression_id, expected: recorded.append(expected) or 7,
    )
    monkeypatch.setattr(
        proactive_record,
        "run_pending_effects",
        lambda *args, **kwargs: effects.append(args) or None,
    )
    system = object.__new__(proactive.ProactiveAdvancedSystem)
    system.db = db

    legit = {
        "agent_instance": _INSTANCE_A,
        "scope_kind": "relation",
        "relation_id": scenario["rel_a"],
    }

    # Tentativa de SUBSTITUIR o vinculo de servidor pelo da instancia alheia
    # (com o resto do escopo consistente): recusa seca antes de gravar ou
    # executar qualquer efeito.
    payload = {
        "will_expression_id": 1,
        "will_scope": {**legit, "bound_instance": _INSTANCE_B},
    }
    with pytest.raises(ValueError) as excinfo:
        system.record_pressure_based_message("alice", "Alice", payload)
    assert str(excinfo.value) == _INSTANCE_MISMATCH
    assert recorded == [] and effects == []

    # Substituicao junto do claim da instancia alheia (Relation VALIDA nela):
    # mesma recusa uniforme, nada gravado nem executado.
    payload = {
        "will_expression_id": 1,
        "will_scope": {
            "agent_instance": _INSTANCE_B,
            "scope_kind": "relation",
            "relation_id": scenario["rel_b"],
            "bound_instance": _INSTANCE_B,
        },
    }
    with pytest.raises(ValueError) as excinfo:
        system.record_pressure_based_message("alice", "Alice", payload)
    assert str(excinfo.value) == _INSTANCE_MISMATCH
    assert recorded == [] and effects == []

    # Eco do vinculo do servidor (um chamador pode ecoar o vinculo legitimo):
    # resolve e grava normalmente.
    payload = {
        "will_expression_id": 1,
        "will_scope": {**legit, "bound_instance": _INSTANCE_A},
    }
    system.record_pressure_based_message("alice", "Alice", payload)
    assert [entry["relation_id"] for entry in recorded] == [scenario["rel_a"]]
    assert recorded[0]["user_id"] == "alice"
    assert effects


# ---------------------------------------------------------------------------
# instancia vinculada no servidor x alegada pelo cliente (revisao M2/R3a)
# ---------------------------------------------------------------------------


def test_instance_claims_cannot_substitute_the_bound_instance(scenario):
    """A instancia recebida nunca substitui a vinculada no servidor."""
    db = scenario["db"]
    rel_b = scenario["rel_b"]

    # Alegacao de OUTRA instancia, com uma Relation valida NELA: recusa seca.
    with pytest.raises(ValueError) as excinfo:
        verify_relation_scope_claim(
            db,
            participant_user_id="alice",
            agent_instance=_INSTANCE_B,
            relation_id=rel_b,
        )
    assert str(excinfo.value) == _INSTANCE_MISMATCH
    with pytest.raises(ValueError) as excinfo:
        scope_context(
            db,
            agent_instance=_INSTANCE_B,
            relation_id=rel_b,
            scope_kind="relation",
            resolve_participant_user_id="alice",
        )
    assert str(excinfo.value) == _INSTANCE_MISMATCH

    query_scope = resolve_relation_query_scope(
        db, "alice", relation_id=rel_b, agent_instance=_INSTANCE_B
    )
    assert query_scope.denied == _INSTANCE_MISMATCH
    assert query_scope.sql(("id", "relation_id"))[0] == " AND 1 = 0"
    with pytest.raises(ValueError) as production_exc:
        query_scope.require_production()
    assert str(production_exc.value) == _INSTANCE_MISMATCH

    # Alegacao IGUAL ao vinculo (ou ausente) resolve a Relation valida.
    assert (
        verify_relation_scope_claim(
            db,
            participant_user_id="alice",
            agent_instance=_INSTANCE_B,
            bound_instance=_INSTANCE_B,
            relation_id=rel_b,
        )
        == rel_b
    )
    assert (
        verify_relation_scope_claim(
            db,
            participant_user_id="alice",
            agent_instance=None,
            bound_instance=_INSTANCE_B,
            relation_id=rel_b,
        )
        == rel_b
    )


def test_source_payload_diagnostics_follow_the_authorized_scope(scenario):
    """O diagnostico do Will nunca incorpora dado de outra instancia."""
    db = scenario["db"]
    engine = WillEngine(db)  # vinculo do motor: _INSTANCE_A (binding do banco)

    payload = engine._build_source_payload(
        user_id="alice",
        cycle_id="ciclo-escopo-b",
        source_phase="will",
        current_state={},
        world_state={"atmosfera": "teste offline"},
        agent_instance=_INSTANCE_B,
        scope_kind="global",
    )
    dump = json.dumps(payload, ensure_ascii=False)
    assert payload["will_scope"]["agent_instance"] == _INSTANCE_B
    assert payload["meta_consciousness"]["dominant_form"] == MARK_B
    assert any(
        MARK_B in (t.get("description") or "") for t in payload["active_rumination_tensions"]
    )
    assert MARK_B in dump
    assert MARK_A not in dump and MARK_CAROL not in dump

    # Inverso (mesma pessoa, mesmo banco): motor vinculado a B, pedido na
    # instancia A — espelhado, sem marcadores cruzados.
    engine_b = WillEngine(db)
    engine_b.agent_instance = _INSTANCE_B
    payload_a = engine_b._build_source_payload(
        user_id="alice",
        cycle_id="ciclo-escopo-a",
        source_phase="will",
        current_state={},
        world_state={"atmosfera": "teste offline"},
        agent_instance=_INSTANCE_A,
        scope_kind="global",
    )
    dump_a = json.dumps(payload_a, ensure_ascii=False)
    assert payload_a["will_scope"]["agent_instance"] == _INSTANCE_A
    assert payload_a["meta_consciousness"]["dominant_form"] == MARK_A
    assert MARK_A in dump_a
    assert MARK_B not in dump_a and MARK_CAROL not in dump_a

    # E o inverso do inverso: sem pedido explicito, o motor em B diagnostica
    # a propria instancia — nunca a A.
    payload_default = engine_b._build_source_payload(
        user_id="alice",
        cycle_id="ciclo-escopo-b-padrao",
        source_phase="will",
        current_state={},
        world_state={"atmosfera": "teste offline"},
        scope_kind="global",
    )
    dump_default = json.dumps(payload_default, ensure_ascii=False)
    assert payload_default["will_scope"]["agent_instance"] == _INSTANCE_B
    assert MARK_B in dump_default
    assert MARK_A not in dump_default and MARK_CAROL not in dump_default


# ---------------------------------------------------------------------------
# leitores SQLite com verificacao real (revisao M2/R3a)
# ---------------------------------------------------------------------------


def _seed_pressure(db, *, user, instance, relation, cycle, ts):
    db.conn.execute(
        "INSERT INTO agent_will_pressure_state"
        " (user_id, cycle_id, saber_pressure, relacionar_pressure,"
        "  expressar_pressure, dominant_pressure, agent_instance, relation_id,"
        "  scope_kind, updated_at, created_at)"
        " VALUES (?, ?, 10, 20, 30, 'relacionar', ?, ?, 'relation', ?, ?)",
        (user, cycle, instance, relation, ts, ts),
    )
    db.conn.commit()


def _file_db(path):
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(path))
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = _INSTANCE_A
    db._init_sqlite_schema()
    db._init_will_scope_schema()
    return db


def test_sqlite_readers_verify_relation_scope_with_a_relations_api(tmp_path, monkeypatch):
    """Os leitores SQLite verificam o claim com API de Relations + participante."""
    import instance_config
    from will_engine import load_latest_will_state_from_sqlite
    from will_pressure import load_latest_pressure_state_from_sqlite

    # O servidor deste banco roda na instancia A: e o vinculo obtido do
    # servidor, nunca o valor do pedido.
    monkeypatch.setenv("AGENT_INSTANCE", _INSTANCE_A)
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", _INSTANCE_A)

    path = tmp_path / "will_scope.db"
    db = _file_db(path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    _seed_will_state(
        db,
        user="alice",
        instance=_INSTANCE_A,
        relation=rel_a,
        marker=MARK_A,
        status="fallback",
        ts="2026-12-01 10:00:00",
    )
    _seed_pressure(
        db,
        user="alice",
        instance=_INSTANCE_A,
        relation=rel_a,
        cycle=f"pressao-{MARK_A}",
        ts="2026-12-01 10:00:00",
    )
    db.conn.commit()
    db.conn.close()

    state = load_latest_will_state_from_sqlite(
        "alice",
        cycle_id=f"ciclo-{MARK_A}",
        db_path=str(path),
        relation_id=rel_a,
        agent_instance=_INSTANCE_A,
        scope_kind="relation",
    )
    assert state and state["cycle_id"] == f"ciclo-{MARK_A}"

    pressure = load_latest_pressure_state_from_sqlite(
        "alice",
        cycle_id=f"pressao-{MARK_A}",
        db_path=str(path),
        relation_id=rel_a,
        agent_instance=_INSTANCE_A,
        scope_kind="relation",
    )
    assert pressure and pressure["dominant_pressure"] == "relacionar"

    # Participante alheio: a verificacao recusa e a leitura fica fechada.
    assert (
        load_latest_will_state_from_sqlite(
            "bob",
            db_path=str(path),
            relation_id=rel_a,
            agent_instance=_INSTANCE_A,
            scope_kind="relation",
        )
        is None
    )
    assert (
        load_latest_pressure_state_from_sqlite(
            "bob",
            db_path=str(path),
            relation_id=rel_a,
            agent_instance=_INSTANCE_A,
            scope_kind="relation",
        )
        is None
    )


def test_sqlite_readers_bind_to_the_server_instance_not_the_claim(tmp_path, monkeypatch):
    """O vinculo dos leitores SQLite vem do servidor; o claim nao valida a si mesmo.

    Uma Relation VALIDA na instancia alheia (mesmo participante, cadastro
    ativo) nao faz a alegacao de outra instancia resolver: os DOIS leitores
    ficam fechados, com o mesmo ``None`` da ausencia (sem oraculo).
    """
    import instance_config
    from will_engine import load_latest_will_state_from_sqlite
    from will_pressure import load_latest_pressure_state_from_sqlite

    # O servidor roda na instancia A; o pedido vai alegar a instancia B.
    monkeypatch.setenv("AGENT_INSTANCE", _INSTANCE_A)
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", _INSTANCE_A)

    path = tmp_path / "will_scope_vinculo.db"
    db = _file_db(path)
    rel_a = _register(db, "alice", instance=_INSTANCE_A)
    rel_b = _register(db, "alice", instance=_INSTANCE_B)
    for instance, relation, marker, ts in (
        (_INSTANCE_A, rel_a, MARK_A, "2026-12-01 10:00:00"),
        (_INSTANCE_B, rel_b, MARK_B, "2026-12-01 11:00:00"),
    ):
        _seed_will_state(
            db,
            user="alice",
            instance=instance,
            relation=relation,
            marker=marker,
            status="fallback",
            ts=ts,
        )
        _seed_pressure(
            db,
            user="alice",
            instance=instance,
            relation=relation,
            cycle=f"pressao-{marker}",
            ts=ts,
        )
    db.conn.commit()
    db.conn.close()

    # Claim da instancia alheia com uma Relation VALIDA nela: recusado nos
    # dois leitores, antes de qualquer consulta de estado.
    for reader in (
        load_latest_will_state_from_sqlite,
        load_latest_pressure_state_from_sqlite,
    ):
        assert (
            reader(
                "alice",
                db_path=str(path),
                relation_id=rel_b,
                agent_instance=_INSTANCE_B,
                scope_kind="relation",
            )
            is None
        )

    # A recusa e do claim de vinculo alheio, nao uma quebra dos leitores: o
    # escopo do servidor continua legivel e sem marcador da outra instancia.
    state = load_latest_will_state_from_sqlite(
        "alice",
        db_path=str(path),
        relation_id=rel_a,
        agent_instance=_INSTANCE_A,
        scope_kind="relation",
    )
    assert state and MARK_A in json.dumps(state, ensure_ascii=False)
    pressure = load_latest_pressure_state_from_sqlite(
        "alice",
        db_path=str(path),
        relation_id=rel_a,
        agent_instance=_INSTANCE_A,
        scope_kind="relation",
    )
    assert pressure and pressure["dominant_pressure"] == "relacionar"
    dump = json.dumps([state, pressure], ensure_ascii=False)
    assert MARK_B not in dump
