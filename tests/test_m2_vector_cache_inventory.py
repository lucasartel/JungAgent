"""M2 — inventario verificavel de derivacoes vetoriais e caches (somente leitura).

O corte entrega a metade de INVENTARIO da incerteza I6 do contrato M0
(``docs/M2_DERIVACOES_VETORIAIS_CACHES.md``): contagens por escopo das
derivacoes vetoriais (namespace ``relation:<id>`` no mem0/Qdrant) e do cache
local do mem0 (``history``/``messages``), com envelope auditavel text-free e
SEPARACAO EXPLICITA inventario x expurgo — este modulo nunca apaga.

Garantias pinadas aqui:

- escopo proprio retorna as contagens; claim alheio/inexistente responde a
  sentinela canonica UNIFORME (sem oraculo de existencia);
- isolamento por instancia e Relation: duas instancias e duas Relations no
  MESMO banco nunca cruzam contagens, e o cache local tambem e um arquivo por
  instancia;
- vinculo arquivo<->instancia VERIFICAVEL ou estado ``unknown``: so o arquivo
  carimbado da instancia validada rende contagens atribuidas; override
  compartilhado, nomes que colidam e caminhos sem carimbo nunca atribuem
  (``cache_path_binding_unverifiable``);
- linhas de cache sem carimbo de escopo NUNCA sao atribuidas a uma Relation
  (recusa ``cache_rows_not_relation_attributable``) — atribuir seria
  inferencia;
- contagens SEM ESCOPO nunca sao expostas: o legado compartilhado (arquivo
  unico pre-corte, que pode conter linhas de OUTRA instancia) e reportado sem
  contagens em interface nenhuma (``legacy_cache_shared_unscoped``), sempre
  ``attributed: None``/``legacy_unscoped: None`` e acao
  ``quarantined_not_erased``: nunca atribuido, nunca apagado;
- zero sem prova nunca e inventario completo: sem Relations registradas o
  estado e o da DISPONIBILIDADE do armazenamento (``unknown``/``unavailable``
  com ``count: None`` fora da fase ``ready``) e o total por instancia cobre so
  as Relations registradas (``coverage``/``complete: False``);
- registro ausente ou inacessivel vira envelope de RECUSA nas duas interfaces
  (``registry_unavailable``), nunca excecao crua;
- falha de adaptador ou de leitura de cache e recusa OBSERVAVEL
  (``unknown``/``unavailable``/``partial``), nunca zero — ausencia de arquivo
  e a unica ausencia que vira zero, porque e prova;
- marcadores privados (texto de memoria/mensagem, ids de participante) nunca
  aparecem no envelope;
- a troca do arquivo ativo de historico do mem0 e MUDANCA DE RUNTIME separada
  e opt-in (``MEM0_HISTORY_DB_PER_INSTANCE``, default OFF preserva o
  comportamento existente) — ver ``test_mem0_history_runtime_switch_*``.

Offline: SQLite temporario, adaptador falso, sem mem0, Qdrant, rede ou
producao. Nenhuma delecao e exercitada porque nenhuma existe neste modulo.
"""
import json
import sqlite3
import sys
import threading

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
from core.db import vector_cache_inventory as vci  # noqa: E402

_INSTANCE_A = "jung_cache_a"
_INSTANCE_B = "jung_cache_b"
_SCOPE_REQUIRED = "relation_scope_required_for_production"
_ADMIN = "admin-cache-1"

MARK_MEMORY = "SEGREDO_DE_MEMORIA_DO_CACHE"
MARK_MESSAGE = "SEGREDO_DE_MENSAGEM_DO_CACHE"


class FakeAdapter:
    """Adaptador de vetores falso: contagem por Relation, falha injetavel."""

    def __init__(self, counts):
        self.counts = dict(counts)
        self.calls = []

    def relation_state(self, relation_id):
        key = str(relation_id)
        self.calls.append(key)
        value = self.counts.get(key)
        if isinstance(value, BaseException):
            raise value
        return {"count": int(value), "truncated": False, "limit": 100}


def _db(tmp_path, name="cache.db", instance=_INSTANCE_A):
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


def _make_cache(path, history_texts=(), message_texts=()):
    """Cache local do mem0 com o schema real (history/messages) e marcadores."""
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE history (id TEXT PRIMARY KEY, memory_id TEXT,"
        " old_memory TEXT, new_memory TEXT, event TEXT, created_at DATETIME,"
        " updated_at DATETIME, is_deleted INTEGER, actor_id TEXT, role TEXT)"
    )
    conn.execute(
        "CREATE TABLE messages (id TEXT PRIMARY KEY, session_scope TEXT,"
        " role TEXT, content TEXT, name TEXT, created_at DATETIME)"
    )
    for index, text in enumerate(history_texts):
        conn.execute(
            "INSERT INTO history (id, memory_id, old_memory, new_memory, event,"
            " created_at, is_deleted) VALUES (?, ?, ?, ?, 'ADD', '2026-12-06', 0)",
            (f"h{index}", f"m{index}", None, text),
        )
    for index, text in enumerate(message_texts):
        conn.execute(
            "INSERT INTO messages (id, session_scope, role, content, created_at)"
            " VALUES (?, 'scope', 'user', ?, '2026-12-06')",
            (f"m{index}", text),
        )
    conn.commit()
    conn.close()


def _cache_env(monkeypatch, tmp_path, *, legacy_dir=None):
    """Fixa os diretorios de cache: arquivo CARIMBADO por instancia + legado.

    SEM override ``MEM0_HISTORY_DB_PATH``: override compartilhado quebra o
    vinculo arquivo<->instancia (coberto em teste proprio). O opt-in de
    runtime por instancia fica desligado por padrao aqui.
    """
    monkeypatch.delenv("MEM0_HISTORY_DB_PATH", raising=False)
    monkeypatch.delenv("MEM0_HISTORY_DB_PER_INSTANCE", raising=False)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    legacy = legacy_dir or (tmp_path / "legacy_mem0")
    legacy.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MEM0_DIR", str(legacy))
    return legacy / "history.db"


def _stamped(instance):
    """Caminho carimbado da instancia (a MESMA derivacao do adaptador)."""
    from mem0_memory_adapter import history_cache_path_for

    path = history_cache_path_for(instance)
    assert path, "instancia deve produzir carimbo verificavel"
    return path


def _no_markers(payload):
    dump = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    for marker in (MARK_MEMORY, MARK_MESSAGE, "alice", "bob", "carol"):
        assert marker not in dump
    return dump


# ---------------------------------------------------------------------------
# Nivel Relation: a propria Relation conta, o cache nunca e atribuido
# ---------------------------------------------------------------------------


def test_relation_inventory_counts_own_vectors_and_never_attributes_the_cache(
    tmp_path, monkeypatch
):
    _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [MARK_MESSAGE])
    db = _db(tmp_path)
    alice = _register(db, "alice")
    bob = _register(db, "bob")
    adapter = FakeAdapter({alice: 3, bob: 5})

    report = vci.vector_cache_inventory(
        db, adapter, participant_user_id="alice", relation_id=alice, configured=True
    )
    assert report["available"] is True
    assert report["scope"] == "relation"
    assert report["relation_id"] == alice
    assert report["vectors"]["state"] == vci.STATE_VERIFIED
    assert report["vectors"]["count"] == 3
    # Linhas do cache local sem carimbo de escopo nunca viram contagem da
    # Relation: atribuir seria inferencia.
    assert report["cache"]["state"] == "unscoped"
    assert report["cache"]["history_rows"] is None
    assert report["cache"]["messages_rows"] is None
    assert report["cache"]["attributed"] is None
    assert report["cache"]["reason"] == vci.REASON_CACHE_NOT_RELATION_ATTRIBUTABLE
    assert report["legacy_unscoped"] is None
    # A Relation do Bob nunca entra — nem no adaptador.
    assert adapter.calls == [alice]
    _no_markers(report)


# ---------------------------------------------------------------------------
# Nivel instancia: total verificavel + cache por instancia
# ---------------------------------------------------------------------------


def test_instance_inventory_totals_vectors_and_counts_the_instance_cache(
    tmp_path, monkeypatch
):
    legacy_path = _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY, MARK_MEMORY], [MARK_MESSAGE])
    _make_cache(legacy_path, [MARK_MEMORY], [])
    db = _db(tmp_path)
    alice = _register(db, "alice")
    bob = _register(db, "bob")
    adapter = FakeAdapter({alice: 3, bob: 5})

    report = vci.internal_vector_cache_inventory(db, adapter, configured=True)
    assert report["available"] is True
    assert report["scope"] == "instance"
    assert report["agent_instance"] == _INSTANCE_A
    assert report["vectors"]["state"] == vci.STATE_VERIFIED
    assert report["vectors"]["count"] == 8
    assert report["vectors"]["relations_inventoried"] == 2
    # O total cobre SOMENTE as Relations registradas: nunca e inventario
    # completo das derivacoes da instancia (namespaces sem registracao estao
    # fora do recorte).
    assert report["vectors"]["coverage"] == vci.COVERAGE_REGISTERED_RELATIONS
    assert report["vectors"]["complete"] is False
    assert {row["relation_id"] for row in report["vectors"]["relations"]} == {
        alice,
        bob,
    }
    assert report["cache"]["state"] == vci.CACHE_VERIFIED
    assert report["cache"]["history_rows"] == 2
    assert report["cache"]["messages_rows"] == 1
    assert report["cache"]["attributed"] == "instance"
    # Comportamento de runtime preservado por padrao: as linhas novas caem no
    # padrao compartilhado do mem0 (reportado so como legado, sem contagens).
    assert report["cache"]["runtime"] == "shared_default"
    # O legado e reportado SEM contagens (arquivo compartilhado, sem escopo),
    # nunca atribuido e nunca apagado.
    assert report["legacy_cache"]["state"] == vci.CACHE_VERIFIED
    assert report["legacy_cache"]["history_rows"] is None
    assert report["legacy_cache"]["messages_rows"] is None
    assert report["legacy_cache"]["reason"] == vci.REASON_LEGACY_SHARED_UNSCOPED
    assert report["legacy_cache"]["attributed"] is None
    assert report["legacy_cache"]["action"] == "quarantined_not_erased"
    assert report["legacy_unscoped"] is None
    _no_markers(report)


def test_trusted_admin_operator_reads_the_instance_inventory(tmp_path, monkeypatch):
    import instance_config

    _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [])
    db = _db(tmp_path)
    alice = _register(db, "alice")
    bob = _register(db, "bob")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)
    adapter = FakeAdapter({alice: 3, bob: 5})

    report = vci.vector_cache_inventory(
        db, adapter, participant_user_id=_ADMIN, configured=True
    )
    assert report["available"] is True
    assert report["scope"] == "instance"
    assert report["vectors"]["count"] == 8
    assert report["cache"]["attributed"] == "instance"
    assert report["legacy_unscoped"] is None
    _no_markers(report)


def test_two_instances_never_cross_counts(tmp_path, monkeypatch):
    """Isolamento por instancia: mesmo banco, caches e contagens separados."""
    legacy_a = _cache_env(monkeypatch, tmp_path)
    cache_a = _stamped(_INSTANCE_A)
    _make_cache(cache_a, [MARK_MEMORY], [])
    db = _db(tmp_path)
    alice = _register(db, "alice", instance=_INSTANCE_A)
    mallory = _register(db, "mallory", instance=_INSTANCE_B)

    adapter = FakeAdapter({alice: 3, mallory: 7})
    report_a = vci.internal_vector_cache_inventory(db, adapter, configured=True)
    assert report_a["agent_instance"] == _INSTANCE_A
    assert report_a["vectors"]["count"] == 3
    assert report_a["vectors"]["relations_inventoried"] == 1
    assert report_a["cache"]["history_rows"] == 1

    cache_b = _stamped(_INSTANCE_B)
    assert cache_a != cache_b
    _make_cache(cache_b, [MARK_MEMORY, MARK_MEMORY], [])
    db_b = _db(tmp_path, name="cache_b.db", instance=_INSTANCE_B)
    mallory_b = _register(db_b, "mallory", instance=_INSTANCE_B)
    adapter_b = FakeAdapter({mallory_b: 7})
    report_b = vci.internal_vector_cache_inventory(db_b, adapter_b, configured=True)
    assert report_b["agent_instance"] == _INSTANCE_B
    assert report_b["vectors"]["count"] == 7
    assert report_b["cache"]["history_rows"] == 2
    # Nenhuma contagem da instancia A aparece na B.
    assert report_a["cache"]["history_rows"] != report_b["cache"]["history_rows"]
    _no_markers(report_a)
    _no_markers(report_b)
    assert legacy_a.name == "history.db"


# ---------------------------------------------------------------------------
# Vinculo arquivo<->instancia: verificavel ou desconhecido (revisao, ponto 2)
# ---------------------------------------------------------------------------


def test_cache_binding_is_scoped_to_the_validated_instance_not_global_config(
    tmp_path, monkeypatch
):
    """O caminho consultado vem da instancia VALIDADA, nunca da config global."""
    import instance_config

    from mem0_memory_adapter import history_cache_binding, history_cache_path

    _cache_env(monkeypatch, tmp_path)
    # Config global do processo aponta para OUTRA instancia.
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", _INSTANCE_B)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [])
    _make_cache(_stamped(_INSTANCE_B), [MARK_MEMORY, MARK_MEMORY], [])

    binding = history_cache_binding(_INSTANCE_A)
    assert binding == {"state": "bound", "path": _stamped(_INSTANCE_A)}
    # O caminho ATIVO do runtime segue a config global (uma instancia por
    # processo); o inventario nunca e atribuido a ela por engano.
    assert history_cache_path() == _stamped(_INSTANCE_B)

    db = _db(tmp_path, instance=_INSTANCE_A)
    _register(db, "alice", instance=_INSTANCE_A)
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    assert report["agent_instance"] == _INSTANCE_A
    assert report["cache"]["history_rows"] == 1
    assert report["cache"]["attributed"] == "instance"
    _no_markers(report)


def test_distinct_instance_names_never_collide_in_cache_paths(tmp_path, monkeypatch):
    """Nomes distintos nunca colidem: a normalizacao lossy nao atribui linhas."""
    from mem0_memory_adapter import (
        history_cache_binding,
        history_cache_instance_of,
        history_cache_path_for,
    )

    _cache_env(monkeypatch, tmp_path)
    for name in ("a/b", "a_b"):
        path = history_cache_path_for(name)
        assert path
        # Round-trip: o arquivo decodifica de volta para o DONO exato.
        assert history_cache_instance_of(path) == name
        assert history_cache_binding(name) == {"state": "bound", "path": path}
    assert history_cache_path_for("a/b") != history_cache_path_for("a_b")

    # Cada instancia so le as linhas do PROPRIO arquivo, mesmo com os nomes
    # vizinhos que a normalizacao antiga colidia.
    _make_cache(history_cache_path_for("a/b"), [MARK_MEMORY], [])
    _make_cache(history_cache_path_for("a_b"), [MARK_MEMORY, MARK_MEMORY], [])
    for name, expected in (("a/b", 1), ("a_b", 2)):
        db = _db(tmp_path, name=f"colide_{expected}.db", instance=name)
        _register(db, "alice", instance=name)
        report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
        assert report["agent_instance"] == name
        assert report["cache"]["history_rows"] == expected
        _no_markers(report)

    # Nomes que nao decodificam nao provam dono.
    assert history_cache_instance_of("history.db") is None
    assert history_cache_instance_of("/x/shared_cache.db") is None


def test_shared_override_never_attributes_cache_counts(tmp_path, monkeypatch):
    """Override compartilhado: varias instancias no mesmo arquivo, sem dono."""
    from mem0_memory_adapter import history_cache_binding

    _cache_env(monkeypatch, tmp_path)
    shared = tmp_path / "shared.db"
    monkeypatch.setenv("MEM0_HISTORY_DB_PATH", str(shared))
    _make_cache(shared, [MARK_MEMORY, MARK_MEMORY], [MARK_MESSAGE])

    for instance in (_INSTANCE_A, _INSTANCE_B):
        assert history_cache_binding(instance) == {
            "state": "unknown",
            "reason": vci.REASON_CACHE_BINDING_UNVERIFIABLE,
        }
        db = _db(tmp_path, name=f"ovr_{instance}.db", instance=instance)
        _register(db, "alice", instance=instance)
        report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
        cache = report["cache"]
        assert cache["state"] == vci.CACHE_UNKNOWN
        assert cache["history_rows"] is None
        assert cache["messages_rows"] is None
        assert cache["attributed"] is None
        assert cache["reason"] == vci.REASON_CACHE_BINDING_UNVERIFIABLE
        _no_markers(report)


# ---------------------------------------------------------------------------
# Contagens sem escopo nunca expostas (revisao, ponto 1)
# ---------------------------------------------------------------------------


def test_legacy_counts_are_never_exposed_on_any_interface(tmp_path, monkeypatch):
    """Dados legados de OUTRA instancia: nenhuma contagem em interface nenhuma.

    O arquivo legado e unico e compartilhado; as contagens dele sao sem escopo
    e ``attributed: None`` sozinho nao as ocultava (revisao do corte).
    """
    import instance_config

    legacy_path = _cache_env(monkeypatch, tmp_path)
    # Linhas legadas "de outra instancia": nunca contadas em interface nenhuma.
    _make_cache(
        legacy_path, [MARK_MEMORY] * 7, [MARK_MESSAGE] * 3,
    )
    db = _db(tmp_path)
    alice = _register(db, "alice")
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)
    adapter = FakeAdapter({alice: 1})

    reports = (
        vci.vector_cache_inventory(
            db, adapter, participant_user_id="alice", relation_id=alice, configured=True
        ),
        vci.vector_cache_inventory(
            db, adapter, participant_user_id=_ADMIN, configured=True
        ),
        vci.internal_vector_cache_inventory(db, adapter, configured=True),
    )
    for report in reports:
        legacy = report["legacy_cache"]
        assert legacy["history_rows"] is None
        assert legacy["messages_rows"] is None
        assert legacy["attributed"] is None
        assert legacy["reason"] == vci.REASON_LEGACY_SHARED_UNSCOPED
        assert report["legacy_unscoped"] is None
        _no_markers(report)


# ---------------------------------------------------------------------------
# Recusas uniformes: nunca oraculo de existencia de Relation alheia
# ---------------------------------------------------------------------------


def test_foreign_and_missing_relation_claims_refuse_uniformly(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    db = _db(tmp_path)
    alice = _register(db, "alice")
    bob = _register(db, "bob")
    adapter = FakeAdapter({alice: 3, bob: 5})

    for claimed in (bob, "relacao-que-nao-existe"):
        # Claim da Relation do Bob pela Alice e claim inexistente respondem a
        # MESMA sentinela (sem oraculo) — a superficie de envelope devolve a
        # recusa, nunca contagem.
        report = vci.vector_cache_inventory(
            db,
            adapter,
            participant_user_id="alice",
            relation_id=claimed,
            configured=True,
        )
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert report["reason"] == _SCOPE_REQUIRED
        assert "vectors" not in report
        assert "cache" not in report
        assert "legacy_unscoped" not in report
        _no_markers(report)

    # Nenhuma contagem alheia foi consultada.
    assert adapter.calls == []


def test_ineligible_relation_is_refused_with_eligibility_sentinel(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    db = _db(tmp_path)
    dave = _register(db, "dave", consent_status="revoked")
    adapter = FakeAdapter({dave: 2})

    report = vci.vector_cache_inventory(
        db, adapter, participant_user_id="dave", relation_id=dave, configured=True
    )
    assert report["available"] is False
    assert report["scope"] == "refused"
    assert report["reason"].startswith("relation_not_eligible")
    assert "vectors" not in report
    assert adapter.calls == []


# ---------------------------------------------------------------------------
# Registro ausente/inacessivel: recusa com motivo estavel nas DUAS interfaces
# (revisao, ponto 3)
# ---------------------------------------------------------------------------


def test_registry_failures_are_refusal_envelopes_on_both_interfaces(
    tmp_path, monkeypatch
):
    import instance_config

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)
    adapter = FakeAdapter({})

    def _assert_refusal(report):
        assert report["available"] is False
        assert report["scope"] == "refused"
        assert report["reason"] == vci.REASON_REGISTRY_UNAVAILABLE
        assert "vectors" not in report
        assert "cache" not in report
        assert "legacy_unscoped" not in report
        assert report["text_free"] is True
        _no_markers(report)

    # Registro AUSENTE: a tabela `agent_relations` nao existe. A falha do
    # registro ocorria fora do tratamento de excecoes e escapava sem o
    # envelope de recusa prometido.
    db = _db(tmp_path)
    _register(db, "alice")
    db.conn.execute("DROP TABLE agent_relations")
    db.conn.commit()
    _assert_refusal(
        vci.vector_cache_inventory(db, adapter, participant_user_id=_ADMIN, configured=True)
    )
    _assert_refusal(
        vci.internal_vector_cache_inventory(db, adapter, configured=True)
    )
    # O claim de Relation tambem responde recusa estavel, nunca excecao crua.
    _assert_refusal(
        vci.vector_cache_inventory(
            db, adapter, participant_user_id="alice", relation_id="rel-x", configured=True
        )
    )

    # Registro INACESSIVEL: conexao fechada — nas duas interfaces.
    db2 = _db(tmp_path, name="fechado.db")
    db2.conn.close()
    _assert_refusal(
        vci.vector_cache_inventory(
            db2, adapter, participant_user_id=_ADMIN, configured=True
        )
    )
    _assert_refusal(vci.internal_vector_cache_inventory(db2, adapter, configured=True))


# ---------------------------------------------------------------------------
# Falha de adaptador e de cache: recusa observavel, nunca zero
# ---------------------------------------------------------------------------


def test_adapter_failures_are_observable_refusals_never_zero(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    db = _db(tmp_path)
    alice = _register(db, "alice")
    bob = _register(db, "bob")

    broken = FakeAdapter({alice: RuntimeError("qdrant com credencial X"), bob: 5})
    report = vci.vector_cache_inventory(
        db, broken, participant_user_id="alice", relation_id=alice, configured=True
    )
    assert report["vectors"]["state"] == vci.STATE_UNAVAILABLE
    assert report["vectors"]["count"] is None
    assert report["vectors"]["error"] == "RuntimeError"
    _no_markers(report)

    # Sem QDRANT configurado: desconhecido, nunca zero (ausencia da variavel
    # nao prova inexistencia de vetores historicos).
    report = vci.vector_cache_inventory(
        db, FakeAdapter({alice: 3}),
        participant_user_id="alice", relation_id=alice, configured=False,
    )
    assert report["vectors"]["state"] == vci.STATE_UNKNOWN
    assert report["vectors"]["count"] is None
    assert report["vectors"]["reason"] == "qdrant_url_absent"

    # Total da instancia nunca vira soma parcial: Relation falhando derruba o
    # total para None e o estado vira partial.
    instance_report = vci.internal_vector_cache_inventory(
        db, FakeAdapter({alice: RuntimeError("falhou"), bob: 5}), configured=True
    )
    assert instance_report["vectors"]["state"] == vci.STATE_PARTIAL
    assert instance_report["vectors"]["count"] is None
    assert instance_report["vectors"]["relations_inventoried"] == 2


def test_zero_relations_never_present_verified_zero_without_storage_proof(
    tmp_path, monkeypatch
):
    """Sem Relations registradas nada foi verificado (revisao, ponto 4).

    A ausencia de Relations e DISTINTA da disponibilidade do armazenamento:
    fora da fase ``ready`` o estado e o do armazenamento e o zero nunca e
    prometido; com armazenamento provado o zero cobre so o recorte registrado,
    nunca o inventario completo.
    """
    _cache_env(monkeypatch, tmp_path)
    db = _db(tmp_path)  # nenhuma Relation registrada

    # Qdrant NAO configurado: desconhecido, nunca zero.
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=False)
    assert report["vectors"]["state"] == vci.STATE_UNKNOWN
    assert report["vectors"]["count"] is None
    assert report["vectors"]["reason"] == "qdrant_url_absent"
    assert report["vectors"]["relations_inventoried"] == 0

    # Adaptador INDISPONIVEL: armazenamento indisponivel — distinto da
    # ausencia de Relations registradas.
    report = vci.internal_vector_cache_inventory(db, None, configured=True)
    assert report["vectors"]["state"] == vci.STATE_UNAVAILABLE
    assert report["vectors"]["count"] is None
    assert report["vectors"]["reason"] == vci.REASON_VECTOR_STORE_UNAVAILABLE
    assert report["vectors"]["relations_inventoried"] == 0

    # Armazenamento provado: zero do recorte REGISTRADO (vazio), com o recorte
    # declarado — nunca inventario completo.
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    assert report["vectors"]["state"] == vci.STATE_VERIFIED
    assert report["vectors"]["count"] == 0
    assert report["vectors"]["relations_inventoried"] == 0
    assert report["vectors"]["coverage"] == vci.COVERAGE_REGISTERED_RELATIONS
    assert report["vectors"]["complete"] is False


def test_cache_failures_are_observable_refusals_never_zero(tmp_path, monkeypatch):
    legacy_path = _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    db = _db(tmp_path)
    _register(db, "alice")

    # Ausencia do arquivo e PROVA: zeros verificados, estado absent.
    state = vci.mem0_cache_state(str(cache_path))
    assert state == {"state": vci.CACHE_ABSENT, "history_rows": 0, "messages_rows": 0}

    # Arquivo sem o schema esperado: nunca zero.
    cache_path = _stamped(_INSTANCE_A)
    with open(cache_path, "wb") as handle:
        handle.write(b"")
    state = vci.mem0_cache_state(str(cache_path))
    assert state["state"] == vci.CACHE_UNAVAILABLE
    assert state["history_rows"] is None
    assert state["messages_rows"] is None
    assert state["reason"] == vci.REASON_CACHE_SCHEMA

    # Arquivo ilegivel (nao e SQLite): nunca zero, so o tipo da excecao.
    with open(cache_path, "wb") as handle:
        handle.write(b"nao-sqlite " * 10)
    state = vci.mem0_cache_state(str(cache_path))
    assert state["state"] == vci.CACHE_UNAVAILABLE
    assert state["history_rows"] is None
    assert state["messages_rows"] is None
    assert state["reason"] == vci.REASON_MEM0_CACHE_FAILED

    # O envelope de instancia herda a recusa observavel, nunca inventario
    # vazio apresentado como sucesso.
    report = vci.internal_vector_cache_inventory(
        db, FakeAdapter({}), configured=True
    )
    assert report["available"] is True
    assert report["cache"]["state"] == vci.CACHE_UNAVAILABLE
    assert report["cache"]["history_rows"] is None
    assert report["cache"]["attributed"] == "instance"
    # O legado segue sem contagens mesmo quando a propria leitura falha.
    assert report["legacy_cache"]["history_rows"] is None
    assert legacy_path.name == "history.db"


# ---------------------------------------------------------------------------
# Caminhos explicitos: carimbo lossless por instancia, legado reportado
# ---------------------------------------------------------------------------


def test_cache_path_stamp_is_lossless_and_scoped_per_instance(tmp_path, monkeypatch):
    import instance_config

    from mem0_memory_adapter import (
        history_cache_filename,
        history_cache_instance_of,
        history_cache_path,
        history_cache_path_for,
        legacy_history_cache_path,
    )

    monkeypatch.delenv("MEM0_HISTORY_DB_PATH", raising=False)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_cache_x")

    path = history_cache_path_for("jung_cache_x")
    assert path == str(tmp_path / "mem0_history.jung_cache_x.db")
    assert history_cache_filename("jung_cache_x") == "mem0_history.jung_cache_x.db"
    # Carimbo lossless: decodifica de volta ao dono exato (round-trip).
    assert history_cache_instance_of(path) == "jung_cache_x"
    # O caminho ATIVO do runtime usa a MESMA derivacao, por instancia.
    assert history_cache_path() == path

    # Legado = caminho padrao do mem0, reportado nunca apagado.
    monkeypatch.setenv("MEM0_DIR", str(tmp_path / "mem0dir"))
    assert legacy_history_cache_path() == str(tmp_path / "mem0dir" / "history.db")

    # Nome sem carimbo verificavel nao rende caminho atribuivel.
    assert history_cache_path_for("") is None
    assert history_cache_path_for("   ") is None
    assert history_cache_path_for("x" * 400) is None


def test_mem0_history_runtime_switch_is_opt_in_and_preserves_existing_behavior(
    tmp_path, monkeypatch
):
    """A troca do arquivo ativo e MUDANCA DE RUNTIME separada (revisao, ponto 5).

    Trocar o arquivo ativo tambem troca o historico de MENSAGENS que o mem0 le
    (tabelas ``history``/``messages``): as linhas anteriores continuam no
    arquivo antigo e nao sao migradas. Por isso o padrao PRESERVA o
    comportamento existente — sem ``history_db_path``, o mem0 segue no proprio
    historico padrao dele — e a troca so liga com o opt-in explicito.
    """
    import instance_config

    from mem0_memory_adapter import (
        _build_mem0_config,
        history_per_instance_enabled,
        legacy_history_cache_path,
    )

    monkeypatch.delenv("MEM0_HISTORY_DB_PATH", raising=False)
    monkeypatch.delenv("MEM0_HISTORY_DB_PER_INSTANCE", raising=False)
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "jung_cache_x")
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.test")
    monkeypatch.setenv("QDRANT_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")

    # Comportamento existente preservado por padrao (compatibilidade).
    assert history_per_instance_enabled() is False
    config = _build_mem0_config()
    assert "history_db_path" not in config

    # Opt-in explicito liga o arquivo por instancia.
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    assert history_per_instance_enabled() is True
    config = _build_mem0_config()
    expected = str(tmp_path / "mem0_history.jung_cache_x.db")
    assert config["history_db_path"] == expected
    # O arquivo ativo NAO e o antigo: e exatamente isso que troca o historico
    # de mensagens lido pelo mem0 (efeito documentado do opt-in).
    monkeypatch.setenv("MEM0_DIR", str(tmp_path / "mem0dir"))
    assert config["history_db_path"] != legacy_history_cache_path()

    # Override operacional so tem efeito com o opt-in ligado.
    monkeypatch.setenv("MEM0_HISTORY_DB_PATH", str(tmp_path / "shared.db"))
    config = _build_mem0_config()
    assert config["history_db_path"] == str(tmp_path / "shared.db")


def test_legacy_cache_is_reported_never_attributed_and_never_erased(
    tmp_path, monkeypatch
):
    legacy_path = _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [], [])
    _make_cache(legacy_path, [MARK_MEMORY, MARK_MEMORY], [MARK_MESSAGE])
    db = _db(tmp_path)
    alice = _register(db, "alice")

    report = vci.vector_cache_inventory(
        db, FakeAdapter({alice: 1}),
        participant_user_id="alice", relation_id=alice, configured=True,
    )
    legacy = report["legacy_cache"]
    assert legacy["state"] == vci.CACHE_VERIFIED
    # SEMPRE sem contagens: o arquivo e compartilhado e as contagens sao sem
    # escopo (podem ser de outra instancia) — nunca reportadas, nunca somadas.
    assert legacy["history_rows"] is None
    assert legacy["messages_rows"] is None
    # Reportado, nunca atribuido a escopo algum, nunca exposto como contagem
    # global e nunca apagado por inferencia.
    assert legacy["attributed"] is None
    assert legacy["action"] == "quarantined_not_erased"
    assert legacy["reason"] == vci.REASON_LEGACY_SHARED_UNSCOPED
    assert report["legacy_unscoped"] is None

    # Plano de exclusao verificavel: so vetores tem caminho; cache e legado
    # continuam SEM caminho, com o motivo estavel no proprio envelope.
    erasure = report["erasure"]
    assert erasure["vectors"]["erase_path"] == vci.ERASURE_VECTORS
    assert erasure["cache"] == {"erase_path": None, "status": vci.ERASURE_PENDING}
    assert erasure["legacy_cache"] == {
        "erase_path": None,
        "status": vci.ERASURE_BY_INFERENCE,
    }
    _no_markers(report)


def test_envelope_never_carries_private_markers(tmp_path, monkeypatch):
    """Text-free: conteudo de memoria/mensagem e identidade de participante
    fora do envelope — so codigos, contagens e carimbos de escopo."""
    legacy_path = _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [MARK_MESSAGE])
    _make_cache(legacy_path, [MARK_MEMORY], [MARK_MESSAGE])
    db = _db(tmp_path)
    alice = _register(db, "alice")
    bob = _register(db, "bob")

    relation_report = vci.vector_cache_inventory(
        db, FakeAdapter({alice: 3, bob: 5}),
        participant_user_id="alice", relation_id=alice, configured=True,
    )
    instance_report = vci.internal_vector_cache_inventory(
        db, FakeAdapter({alice: 3, bob: 5}), configured=True
    )
    assert relation_report["text_free"] is True
    assert instance_report["text_free"] is True
    _no_markers(relation_report)
    _no_markers(instance_report)
