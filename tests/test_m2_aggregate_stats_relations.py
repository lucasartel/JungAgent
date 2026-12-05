"""M2, item 5 — autorizacao de agregados globais e isolamento por Relation.

O agregado de estatisticas da fila/indexacao e cross-Relation dentro de uma
instancia: quem pode ve-lo, e o que cada Relation enxerga, e definido aqui
(`core/db/processing_queue.resolve_stats_scope`, interface de PARTICIPANTE, e
`resolve_internal_stats_scope`, interface interna privilegiada):

- interface de participante: EXIGE identidade de participante — a omissao de
  identidade nunca concede privilegios (recusa canonica); alem da Relation,
  so o admin da instancia le o total cross-Relation — MESMO com Relation
  propria ativa (a decisao de escopo escolhe o nivel operador antes do nivel
  Relation; so o claim EXPLICITO de Relation, sempre verificado, recorta) — e
  o admin e decidido
  pela identidade administrativa CONFiAVEL DO SERVIDOR (`instance_config.
  ADMIN_USER_ID`) — as superficies do agregado nem recebem um
  `admin_user_id` de chamada;
- interface interna privilegiada (`internal_stats*` /
  `knowledge_unit_index_internal_stats*`): chamada do servidor, sem
  participante, e a unica que le o total sem contexto de participante — nao
  aceita `participant_user_id`/`relation_id`/`admin_user_id`;
- nivel RELATION: claim de Relation com posse VERIFICADA sob a instancia
  vinculada; o recorte conta apenas as linhas carimbadas com a propria
  Relation — nunca as de outra Relation, nunca as globais da instancia e
  nunca o legado;
- `legacy_unscoped` (contagem global do banco, que pode incluir legado de
  outras instancias em banco compartilhado) NUNCA e exposta: a chave existe
  so como `None`, para todo escopo por instancia, inclusive o interno;
- respostas de recusa UNIFORMES, sem oraculo de existencia de Relation alheia
  (`relation_scope_required_for_production`), e Relation inelegivel recusada
  com a sentinela canonica de elegibilidade.

Offline: SQLite temporario, sem LLM, Qdrant, rede ou producao.
"""
import json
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
from core.db import knowledge_unit_index as kui  # noqa: E402
from core.db import processing_queue as pq  # noqa: E402

_INSTANCE_A = "jung_rel_a"
_INSTANCE_B = "jung_rel_b"
_QUEUE = "q_rel"
_SCOPE_REQUIRED = "relation_scope_required_for_production"
_INSTANCE_MISMATCH = "agent_instance_authentication_mismatch"
_ADMIN = "admin-rel-1"

MARK_ALICE = "SEGREDO_DA_RELACAO_DA_ALICE"
MARK_BOB = "SEGREDO_DA_RELACAO_DO_BOB"
MARK_ADMIN = "SEGREDO_DA_RELACAO_DO_ADMIN"
MARK_GLOBAL = "SEGREDO_GLOBAL_DA_INSTANCIA"
MARK_LEGACY = "SEGREDO_LEGADO_SEM_CARIMBO"
MARK_INDEX = "SEGREDO_DA_PROJECAO_DE_INDEXACAO"


def _db(tmp_path, name="rel.db", instance=_INSTANCE_A):
    """Banco real com schema completo e instancia fixa (caso de tenancy)."""
    db = HybridDatabaseManager.__new__(HybridDatabaseManager)
    db.conn = sqlite3.connect(str(tmp_path / name), check_same_thread=False)
    db.conn.row_factory = sqlite3.Row
    db._lock = threading.Lock()
    db.agent_instance = instance
    db._init_sqlite_schema()
    return db


def _register(db, participant, *, instance=_INSTANCE_A, **overrides):
    return db.register_agent_relation(
        agent_instance=instance,
        participant_user_id=participant,
        status=overrides.get("status", "active"),
        consent_status=overrides.get("consent_status", "granted"),
    )


def _enqueue(db, dedupe_key, *, relation=None, instance=_INSTANCE_A, payload=None):
    return pq.enqueue(
        db,
        queue_kind=_QUEUE,
        dedupe_key=dedupe_key,
        payload=payload or {},
        agent_instance=instance,
        origin_relation_id=relation,
    )


def _legacy_row(conn, dedupe_key, payload_text):
    """Linha legada sem carimbo de instancia (quarentena, nunca conta)."""
    conn.execute(
        """
        INSERT INTO processing_queue (
            queue_kind, dedupe_key, payload_json, status, retry_attempts,
            max_attempts, next_at, last_error, org_id, agent_instance,
            ownership_class, origin_class, origin_relation_id,
            created_at, updated_at
        ) VALUES (?, ?, ?, 'pending', 0, 5, NULL, NULL, NULL, NULL,
                  'instance_global', 'legacy_unscoped', NULL,
                  '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')
        """,
        (_QUEUE, dedupe_key, json.dumps({"note": payload_text})),
    )
    conn.commit()


def _seed_index(db, unit_id, relation, search_marker):
    kui.ensure_schema(db)
    db.conn.execute(
        """
        INSERT INTO knowledge_unit_index (
            id, agent_instance, unit_key, content_version, ownership_class,
            origin_relation_id, search_text, indexed_at
        ) VALUES (?, ?, ?, 1, ?, ?, ?, ?)
        """,
        (unit_id, _INSTANCE_A, f"unit-{unit_id}",
         "relation" if relation else "instance_global", relation,
         search_marker, "2026-12-01T00:00:00+00:00"),
    )
    db.conn.commit()


def _no_sentinels(payload):
    dump = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    for marker in (MARK_ALICE, MARK_BOB, MARK_ADMIN, MARK_GLOBAL, MARK_LEGACY, MARK_INDEX):
        assert marker not in dump
    return dump


def _seed_relations(db):
    """Alice (1 item) e Bob (2 itens) + material global e legado da instancia."""
    alice = _register(db, "alice")
    bob = _register(db, "bob")
    _enqueue(db, "a1", relation=alice, payload={"note": MARK_ALICE})
    _enqueue(db, "b1", relation=bob, payload={"note": MARK_BOB})
    _enqueue(db, "b2", relation=bob, payload={"note": MARK_BOB})
    _enqueue(db, "g1", payload={"note": MARK_GLOBAL})
    _legacy_row(db.conn, "legada-1", MARK_LEGACY)
    return alice, bob


# ---------------------------------------------------------------------------
# Nivel Relation: cada Relation so le a si mesma
# ---------------------------------------------------------------------------


def test_relation_view_counts_only_the_own_relation(tmp_path):
    db = _db(tmp_path)
    alice, bob = _seed_relations(db)

    assert pq.stats(db, _QUEUE, participant_user_id="alice", relation_id=alice) == {
        "pending": 1
    }
    assert pq.stats(db, _QUEUE, participant_user_id="bob", relation_id=bob) == {
        "pending": 2
    }
    # Sem claim de Relation: a Relation do proprio participante resolve.
    assert pq.stats(db, _QUEUE, participant_user_id="alice") == {"pending": 1}
    # Claim de instancia igual ao vinculo e aceito (o cliente pode ecoar).
    assert pq.stats(
        db, _QUEUE, agent_instance=_INSTANCE_A,
        participant_user_id="alice", relation_id=alice,
    ) == {"pending": 1}
    # Inferencia impossivel: a visao da Alice e exatamente a dela — nada do
    # total, do global, do legado ou da Relation do Bob aparece nos numeros.
    assert pq.internal_stats(db, _QUEUE) == {"pending": 4}


def test_relation_report_hides_other_relations_global_and_legacy(tmp_path):
    db = _db(tmp_path)
    alice, bob = _seed_relations(db)

    report = pq.stats_report(db, _QUEUE, participant_user_id="alice", relation_id=alice)
    assert report["available"] is True
    assert report["scope"] == "relation"
    assert report["relation_id"] == alice
    assert report["counts"] == {"pending": 1}
    assert report["counts_total"] == 1
    # Contagem global de legado nunca e exposta: a chave explicitamente
    # vazia para todo escopo por instancia, nunca o numero.
    assert report["legacy_unscoped"] is None
    _no_sentinels(report)

    operator = pq.internal_stats_report(db, _QUEUE)
    assert operator["scope"] == "instance"
    assert operator["counts"] == {"pending": 4}
    assert operator["counts_total"] == 4
    assert operator["legacy_unscoped"] is None
    _no_sentinels(operator)


# ---------------------------------------------------------------------------
# Recusas uniformes: nunca oraculo de existencia de Relation alheia
# ---------------------------------------------------------------------------


def test_foreign_relation_claims_refuse_uniformly(tmp_path):
    db = _db(tmp_path)
    alice, bob = _seed_relations(db)

    # Claim da Relation do Bob pela Alice e claim inexistente respondem a
    # MESMA sentinela (sem oraculo).
    for claimed in (bob, "relacao-que-nao-existe"):
        with pytest.raises(ValueError) as exc:
            pq.stats(db, _QUEUE, participant_user_id="alice", relation_id=claimed)
        assert str(exc.value) == _SCOPE_REQUIRED

        report = pq.stats_report(db, _QUEUE, participant_user_id="alice", relation_id=claimed)
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert report["reason"] == _SCOPE_REQUIRED
        assert "counts" not in report
        assert "legacy_unscoped" not in report
        _no_sentinels(report)

    # Claim sem participante: sem posse a conferir, mesma recusa.
    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, relation_id=bob)
    assert str(exc.value) == _SCOPE_REQUIRED


def test_relation_of_another_instance_never_resolves(tmp_path):
    db = _db(tmp_path)
    alice = _register(db, "alice")
    mallory = _register(db, "mallory", instance=_INSTANCE_B)

    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, participant_user_id="alice", relation_id=mallory)
    assert str(exc.value) == _SCOPE_REQUIRED
    # A participante da outra instancia tambem nao resolve Relation na
    # instancia vinculada.
    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, participant_user_id="mallory")
    assert str(exc.value) == _SCOPE_REQUIRED

    report = pq.stats_report(db, _QUEUE, participant_user_id="alice", relation_id=mallory)
    assert report["available"] is False
    assert report["reason"] == _SCOPE_REQUIRED
    _no_sentinels(report)


def test_participant_without_relation_never_gets_the_global_aggregate(tmp_path):
    db = _db(tmp_path)
    _seed_relations(db)

    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, participant_user_id="carol")
    assert str(exc.value) == _SCOPE_REQUIRED

    report = pq.stats_report(db, _QUEUE, participant_user_id="carol")
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == _SCOPE_REQUIRED
    assert "counts" not in report
    assert "legacy_unscoped" not in report
    _no_sentinels(report)


def test_ineligible_relation_is_refused_with_eligibility_sentinel(tmp_path):
    db = _db(tmp_path)
    dave = _register(db, "dave", consent_status="revoked")

    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, participant_user_id="dave", relation_id=dave)
    assert str(exc.value).startswith("relation_not_eligible")

    report = pq.stats_report(db, _QUEUE, participant_user_id="dave", relation_id=dave)
    assert report["available"] is False
    assert report["reason"].startswith("relation_not_eligible")
    assert "counts" not in report
    _no_sentinels(report)


# ---------------------------------------------------------------------------
# Nivel operador: total cross-Relation, so do operador da instancia
# ---------------------------------------------------------------------------


def test_trusted_admin_without_relation_reads_the_operator_aggregate(
    tmp_path, monkeypatch
):
    """Admin decidido pela identidade administrativa CONFiAVEL do servidor —
    sem Relation propria, o total da instancia nas QUATRO superficies."""
    import instance_config

    db = _db(tmp_path)
    alice, bob = _seed_relations(db)
    for unit_id, relation in ((1, alice), (2, bob), (3, None)):
        _seed_index(db, unit_id, relation, MARK_INDEX)
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)

    stats = pq.stats(db, _QUEUE, participant_user_id=_ADMIN)
    assert stats == {"pending": 4}

    report = pq.stats_report(db, _QUEUE, participant_user_id=_ADMIN)
    assert report["available"] is True
    assert report["scope"] == "instance"
    assert report["counts"] == {"pending": 4}
    # Operador vinculado a UMA instancia nunca le a contagem global de
    # legado: chave explicitamente vazia, nunca o numero.
    assert report["legacy_unscoped"] is None
    _no_sentinels(report)

    assert db.knowledge_unit_index_stats(participant_user_id=_ADMIN) == {
        "projected": 3
    }
    index_report = db.knowledge_unit_index_stats_report(participant_user_id=_ADMIN)
    assert index_report["available"] is True
    assert index_report["scope"] == "instance"
    assert index_report["projected"] == 3
    assert index_report["legacy_unscoped"] is None
    _no_sentinels(index_report)


def test_trusted_admin_with_active_relation_still_reads_the_instance_total(
    tmp_path, monkeypatch
):
    """Correcao da revisao: a decisao de escopo escolhe o nivel operador ANTES
    do nivel Relation. O admin configurado COM Relation propria ativa consulta
    o TOTAL da instancia (a regra documentada) nas quatro superficies — nunca
    apenas o recorte da propria Relation."""
    import instance_config

    db = _db(tmp_path)
    alice, bob = _seed_relations(db)
    admin_rel = _register(db, _ADMIN)
    _enqueue(db, "adm1", relation=admin_rel, payload={"note": MARK_ADMIN})
    for unit_id, relation in ((1, alice), (2, bob), (3, None), (4, admin_rel)):
        _seed_index(db, unit_id, relation, MARK_INDEX)
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)

    # As quatro superficies: fila e projecao do total da instancia
    # (a1 + b1 + b2 + g1 + adm1 = 5 pendentes; projecao 4).
    assert pq.stats(db, _QUEUE, participant_user_id=_ADMIN) == {"pending": 5}

    report = pq.stats_report(db, _QUEUE, participant_user_id=_ADMIN)
    assert report["available"] is True
    assert report["scope"] == "instance"
    assert "relation_id" not in report
    assert report["counts"] == {"pending": 5}
    assert report["legacy_unscoped"] is None
    _no_sentinels(report)

    assert db.knowledge_unit_index_stats(participant_user_id=_ADMIN) == {
        "projected": 4
    }
    index_report = db.knowledge_unit_index_stats_report(participant_user_id=_ADMIN)
    assert index_report["available"] is True
    assert index_report["scope"] == "instance"
    assert "relation_id" not in index_report
    assert index_report["projected"] == 4
    assert index_report["legacy_unscoped"] is None
    _no_sentinels(index_report)

    # O recorte da Relation de terceiros continua intacto: quem nao e o
    # admin confiavel segue so na propria Relation.
    assert pq.stats(db, _QUEUE, participant_user_id="alice", relation_id=alice) == {
        "pending": 1
    }


def test_admin_claims_stay_verified_on_every_surface(tmp_path, monkeypatch):
    """A decisao de escopo NAO enfraquece a validacao de claims: o admin que
    informa um ``relation_id`` explicito continua sob a verificacao de posse —
    Relation alheia recusa com a sentinela canonica (sem oraculo) nas quatro
    superficies, e o claim EXPLICITO da propria Relation estreita para o
    recorte da Relation pedida (nunca e ignorado)."""
    import instance_config

    db = _db(tmp_path)
    alice, _bob = _seed_relations(db)
    admin_rel = _register(db, _ADMIN)
    _enqueue(db, "adm1", relation=admin_rel, payload={"note": MARK_ADMIN})
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)

    # Claim da Relation ALHEIA: recusa canonica nas quatro superficies,
    # identica a ausencia de Relation (sem oraculo de existencia).
    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, participant_user_id=_ADMIN, relation_id=alice)
    assert str(exc.value) == _SCOPE_REQUIRED
    with pytest.raises(ValueError) as exc:
        db.knowledge_unit_index_stats(participant_user_id=_ADMIN, relation_id=alice)
    assert str(exc.value) == _SCOPE_REQUIRED
    for report in (
        pq.stats_report(db, _QUEUE, participant_user_id=_ADMIN, relation_id=alice),
        db.knowledge_unit_index_stats_report(
            participant_user_id=_ADMIN, relation_id=alice
        ),
    ):
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert report["reason"] == _SCOPE_REQUIRED
        assert "counts" not in report
        assert "projected" not in report
        _no_sentinels(report)

    # Claim EXPLICITO e verificado da propria Relation: o admin ESTREITA para
    # o recorte pedido (nunca a Relation implicita decide pelo operador).
    assert pq.stats(db, _QUEUE, participant_user_id=_ADMIN, relation_id=admin_rel) == {
        "pending": 1
    }
    report = pq.stats_report(
        db, _QUEUE, participant_user_id=_ADMIN, relation_id=admin_rel
    )
    assert report["available"] is True
    assert report["scope"] == "relation"
    assert report["relation_id"] == admin_rel
    assert report["counts"] == {"pending": 1}
    _no_sentinels(report)


def test_caller_supplied_admin_claim_never_decides_on_any_surface(tmp_path):
    """Ataque da revisao: participante sem Relation informa o PROPRIO id nos
    dois parametros (``participant_user_id`` e ``admin_user_id``). As quatro
    superficies do agregado nem recebem um claim de admin — a identidade
    administrativa e a do servidor — e o participante sem Relation continua
    sem o agregado de operador em todas elas.
    """
    db = _db(tmp_path)
    _seed_relations(db)

    surfaces = (
        lambda **kw: pq.stats(db, _QUEUE, **kw),
        lambda **kw: pq.stats_report(db, _QUEUE, **kw),
        lambda **kw: db.knowledge_unit_index_stats(**kw),
        lambda **kw: db.knowledge_unit_index_stats_report(**kw),
    )
    for surface in surfaces:
        for claim in ("carol", _ADMIN):
            with pytest.raises(TypeError):
                surface(participant_user_id="carol", admin_user_id=claim)

    # Sem o claim, o mesmo participante segue sem privilegio nas quatro.
    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE, participant_user_id="carol")
    assert str(exc.value) == _SCOPE_REQUIRED
    with pytest.raises(ValueError) as exc:
        db.knowledge_unit_index_stats(participant_user_id="carol")
    assert str(exc.value) == _SCOPE_REQUIRED
    for report in (
        pq.stats_report(db, _QUEUE, participant_user_id="carol"),
        db.knowledge_unit_index_stats_report(participant_user_id="carol"),
    ):
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert report["reason"] == _SCOPE_REQUIRED
        assert "counts" not in report
        assert "legacy_unscoped" not in report
        _no_sentinels(report)


def test_omitting_identity_never_grants_privileges_on_any_surface(tmp_path):
    """Sem identidade nao ha privilegio: a interface de participante recusa
    nas quatro superficies (sem oraculo) e so a interface interna
    privilegiada — que nao aceita contexto de participante — le o total
    cross-Relation da instancia.
    """
    db = _db(tmp_path)
    _seed_relations(db)

    with pytest.raises(ValueError) as exc:
        pq.stats(db, _QUEUE)
    assert str(exc.value) == _SCOPE_REQUIRED
    with pytest.raises(ValueError) as exc:
        db.knowledge_unit_index_stats()
    assert str(exc.value) == _SCOPE_REQUIRED
    for report in (
        pq.stats_report(db, _QUEUE),
        db.knowledge_unit_index_stats_report(),
    ):
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert report["reason"] == _SCOPE_REQUIRED
        assert "counts" not in report
        _no_sentinels(report)

    # A interface interna e outra, privilegiada — e nao recebe contexto de
    # participante (a prova de chamada interna e estrutural).
    assert pq.internal_stats(db, _QUEUE) == {"pending": 4}
    assert pq.internal_stats_report(db, _QUEUE)["counts_total"] == 4
    assert db.knowledge_unit_index_internal_stats() == {"projected": 0}
    with pytest.raises(TypeError):
        pq.internal_stats(db, _QUEUE, participant_user_id="carol")
    with pytest.raises(TypeError):
        db.knowledge_unit_index_internal_stats(participant_user_id="carol")


# ---------------------------------------------------------------------------
# Espelho de indexacao: projecao e fila sob o MESMO escopo validado
# ---------------------------------------------------------------------------


def test_index_mirror_projects_and_counts_under_the_same_scope(tmp_path):
    db = _db(tmp_path)
    alice, bob = _seed_relations(db)
    _seed_index(db, 1, alice, MARK_INDEX)
    _seed_index(db, 2, bob, MARK_INDEX)
    _seed_index(db, 3, None, MARK_INDEX)
    pq.enqueue(
        db, queue_kind=kui.QUEUE_KNOWLEDGE_UNIT_INDEX, dedupe_key="ia1",
        payload={"note": MARK_INDEX}, agent_instance=_INSTANCE_A,
        origin_relation_id=alice,
    )
    pq.enqueue(
        db, queue_kind=kui.QUEUE_KNOWLEDGE_UNIT_INDEX, dedupe_key="ib1",
        payload={"note": MARK_INDEX}, agent_instance=_INSTANCE_A,
        origin_relation_id=bob,
    )
    pq.enqueue(
        db, queue_kind=kui.QUEUE_KNOWLEDGE_UNIT_INDEX, dedupe_key="ib2",
        payload={"note": MARK_INDEX}, agent_instance=_INSTANCE_A,
        origin_relation_id=bob,
    )

    # Projecao e fila recortadas juntas: o mesmo escopo validado nas duas
    # consultas (nunca projecao de uma Relation e fila de outra).
    assert db.knowledge_unit_index_stats(
        participant_user_id="alice", relation_id=alice
    ) == {"projected": 1, "pending": 1}
    assert db.knowledge_unit_index_stats(
        participant_user_id="bob", relation_id=bob
    ) == {"projected": 1, "pending": 2}
    assert db.knowledge_unit_index_internal_stats() == {"projected": 3, "pending": 3}

    report = db.knowledge_unit_index_stats_report(
        participant_user_id="alice", relation_id=alice
    )
    assert report["available"] is True
    assert report["scope"] == "relation"
    assert report["relation_id"] == alice
    assert report["projected"] == 1
    assert report["counts"] == {"pending": 1}
    assert report["legacy_unscoped"] is None
    _no_sentinels(report)


def test_index_mirror_refuses_divergent_instance_claim_before_any_query(tmp_path):
    db = _db(tmp_path)
    alice, bob = _seed_relations(db)

    with pytest.raises(ValueError) as exc:
        db.knowledge_unit_index_stats(
            agent_instance=_INSTANCE_B, participant_user_id="alice", relation_id=alice
        )
    assert str(exc.value) == _INSTANCE_MISMATCH

    report = db.knowledge_unit_index_stats_report(
        agent_instance=_INSTANCE_B, participant_user_id="alice", relation_id=alice
    )
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"] == _INSTANCE_MISMATCH
    assert "counts" not in report
    assert "projected" not in report
    _no_sentinels(report)
