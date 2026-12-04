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
from engines.will_scope import scope_context, scope_where_clause  # noqa: E402
from will_engine import WillEngine  # noqa: E402

_INSTANCE_A = "jung_m2_a"
_INSTANCE_B = "jung_m2_b"
_SCOPE_REQUIRED = "relation_scope_required_for_production"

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
    return scope_context(
        db,
        agent_instance=instance,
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
