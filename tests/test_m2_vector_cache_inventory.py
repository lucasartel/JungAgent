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
- ORIGEM do arquivo com EVIDENCIA DE CRIACAO, nao so o nome: o carimbo prova
  o caminho e o ``lstat`` prova a identidade do nome, mas NENHUM dos dois
  prova quem escreveu o conteudo — copia byte a byte do cache de outra
  instancia, arquivo renomeado e arquivo sem marcador nunca rendem contagem
  atribuida (``cache_origin_unverifiable``); so o marcador de criacao gravado
  dentro do arquivo pela instancia dona (``history_cache_attest``) prova
  origem, e a gravacao vai pelo PROPRIO descritor que criou o arquivo (a
  substituicao entre a criacao e a gravacao nunca alcanca outro cache e
  recusa a atribuicao); a leitura pineada prova que leitura e prova vao do
  MESMO arquivo (substituicao durante a leitura e recusada);
- cache ATIVO x arquivo HISTORICO nunca se confundem: os campos de topo da
  secao ``cache`` sao o runtime (``runtime``: ``per_instance`` /
  ``shared_default`` / ``shared_override``, sempre o do caminho EFETIVAMENTE
  usado — opt-in ligado sem caminho por instancia e ``shared_default``) e o
  arquivo carimbado que nao e o ativo aparece so em ``historical_file`` com
  ``active: False`` — ausente ou antigo, nunca e apresentado como inventario
  do runtime;
- linhas de cache sem carimbo de escopo NUNCA sao atribuidas a uma Relation
  (recusa ``cache_rows_not_relation_attributable``) — atribuir seria
  inferencia;
- contagens SEM ESCOPO nunca sao expostas: o legado compartilhado (arquivo
  unico pre-corte, que pode conter linhas de OUTRA instancia) e reportado sem
  contagens em interface nenhuma (``legacy_cache_shared_unscoped``), sempre
  ``attributed: None``/``legacy_unscoped: None`` e acao
  ``quarantined_not_erased``: nunca atribuido, nunca apagado;
- o legado tambem nao e ORACULO para participantes: a interface de
  participante responde estado UNIFORME (``not_reported``) e nem consulta o
  arquivo compartilhado — ausente, valido ou invalido, mesma resposta; o
  estado segue so na interface interna;
- zero sem prova nunca e inventario completo: sem Relations registradas o
  estado e o da DISPONIBILIDADE do armazenamento, agora COM prova de acesso
  (leitura real de sondagem: URL configurada + objeto adaptador nao bastam —
  adaptador presente e inacessivel nunca e ``ready``) e o total por instancia
  cobre so as Relations registradas (``coverage``/``complete: False``);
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
import os
import sqlite3
import sys
import threading
from pathlib import Path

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
    """Adaptador de vetores falso: contagem por Relation, falha injetavel.

    ``namespace_state`` implementa a leitura generica usada pela SONDA de
    acesso ao armazenamento (``erase_vectors.storage_probe``): o resultado e
    descartado, so a resposta conta como prova de acesso.
    """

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

    def namespace_state(self, namespace):
        key = str(namespace)
        self.calls.append(key)
        value = self.counts.get(key)
        if isinstance(value, BaseException):
            raise value
        return {"count": int(value or 0), "truncated": False, "limit": 100}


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


def _make_cache(path, history_texts=(), message_texts=(), instance=None):
    """Cache local do mem0 com o schema real (history/messages) e marcadores.

    Com ``instance``, o arquivo e CRIADO pelo caminho do runtime
    (``history_cache_attest``): o marcador de criacao dentro do arquivo e a
    evidencia de origem que o inventario exige para atribuir contagens. Sem
    ``instance`` o arquivo nasce SEM evidencia (copia/remanescente): ele nunca
    rende contagem atribuida.
    """
    if instance is not None:
        from mem0_memory_adapter import history_cache_attest

        attestation = history_cache_attest(path, instance)
        assert attestation["state"] == "attested", attestation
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
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [MARK_MESSAGE], instance=_INSTANCE_A)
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
    _make_cache(
        _stamped(_INSTANCE_A), [MARK_MEMORY, MARK_MEMORY], [MARK_MESSAGE],
        instance=_INSTANCE_A,
    )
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
    # Comportamento de runtime preservado por padrao (opt-in desligado): as
    # linhas novas caem no padrao COMPARTILHADO do mem0, entao o cache ATIVO nao
    # e atribuivel e o arquivo carimbado da instancia aparece SO como historico
    # (``active: False``) — nunca como inventario do runtime.
    cache = report["cache"]
    assert cache["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert cache["state"] == vci.CACHE_UNSCOPED
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ACTIVE_SHARED
    historical = cache["historical_file"]
    assert historical["active"] is False
    assert historical["state"] == vci.CACHE_VERIFIED
    assert historical["history_rows"] == 2
    assert historical["messages_rows"] == 1
    assert historical["attributed"] == "instance"
    # O legado e reportado SEM contagens (arquivo compartilhado, sem escopo),
    # nunca atribuido e nunca apagado; so a interface interna le o estado.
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
    # Com o opt-in LIGADO o arquivo carimbado e o cache ATIVO da instancia e o
    # admin confiavel le as contagens dele (vinculo provado).
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [], instance=_INSTANCE_A)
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
    assert report["cache"]["runtime"] == vci.RUNTIME_PER_INSTANCE
    assert report["cache"]["historical_file"] is None
    assert report["cache"]["history_rows"] == 1
    assert report["cache"]["attributed"] == "instance"
    assert report["legacy_unscoped"] is None
    _no_markers(report)


def test_two_instances_never_cross_counts(tmp_path, monkeypatch):
    """Isolamento por instancia: mesmo banco, caches e contagens separados."""
    legacy_a = _cache_env(monkeypatch, tmp_path)
    # Opt-in ligado: o arquivo carimbado e o cache ATIVO de cada instancia.
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    cache_a = _stamped(_INSTANCE_A)
    _make_cache(cache_a, [MARK_MEMORY], [], instance=_INSTANCE_A)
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
    _make_cache(cache_b, [MARK_MEMORY, MARK_MEMORY], [], instance=_INSTANCE_B)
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
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [], instance=_INSTANCE_A)
    _make_cache(
        _stamped(_INSTANCE_B), [MARK_MEMORY, MARK_MEMORY], [], instance=_INSTANCE_B
    )

    binding = history_cache_binding(_INSTANCE_A)
    assert binding == {
        "state": "bound",
        "path": _stamped(_INSTANCE_A),
        "origin": "verified",
    }
    # O caminho ATIVO do runtime segue a config global (uma instancia por
    # processo); o inventario nunca e atribuido a ela por engano.
    assert history_cache_path() == _stamped(_INSTANCE_B)

    db = _db(tmp_path, instance=_INSTANCE_A)
    _register(db, "alice", instance=_INSTANCE_A)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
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
        # Round-trip: o arquivo decodifica de volta para o DONO exato. Sem
        # arquivo ainda, a prova de origem e a de ausencia (``absent``).
        assert history_cache_instance_of(path) == name
        assert history_cache_binding(name) == {
            "state": "bound",
            "path": path,
            "origin": "absent",
        }
    assert history_cache_path_for("a/b") != history_cache_path_for("a_b")

    # Cada instancia so le as linhas do PROPRIO arquivo, mesmo com os nomes
    # vizinhos que a normalizacao antiga colidia.
    _make_cache(history_cache_path_for("a/b"), [MARK_MEMORY], [], instance="a/b")
    _make_cache(
        history_cache_path_for("a_b"), [MARK_MEMORY, MARK_MEMORY], [], instance="a_b"
    )
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    for name, expected in (("a/b", 1), ("a_b", 2)):
        assert history_cache_binding(name)["origin"] == "verified"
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
    # Opt-in ligado + override: o arquivo ATIVO e o compartilhado do operador.
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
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
        # Cache ATIVO compartilhado: nada e atribuido a uma instancia, e o
        # arquivo carimbado dela (que o override deslocou) so aparece como
        # historico SEM contagens — vinculo quebrado, nada e atribuido.
        assert cache["runtime"] == vci.RUNTIME_SHARED_OVERRIDE
        assert cache["state"] == vci.CACHE_UNSCOPED
        assert cache["history_rows"] is None
        assert cache["messages_rows"] is None
        assert cache["attributed"] is None
        assert cache["reason"] == vci.REASON_CACHE_ACTIVE_SHARED
        historical = cache["historical_file"]
        assert historical["active"] is False
        assert historical["state"] == vci.CACHE_UNKNOWN
        assert historical["history_rows"] is None
        assert historical["messages_rows"] is None
        assert historical["attributed"] is None
        assert historical["reason"] == vci.REASON_CACHE_BINDING_UNVERIFIABLE
        _no_markers(report)


def test_cache_origin_rejects_symlink_to_another_instance_cache(tmp_path, monkeypatch):
    """Link simbolico para o cache de OUTRA instancia nunca rende contagem.

    O nome carimbado prova como o caminho foi construido, nao quem escreveu o
    arquivo: um symlink faria as contagens da outra instancia serem atribuidas
    a esta (revisao do corte — prova de ORIGEM, nao so de nome).
    """
    from mem0_memory_adapter import history_cache_binding, history_cache_origin

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    foreign = Path(_stamped(_INSTANCE_B))
    _make_cache(foreign, [MARK_MEMORY] * 4, [MARK_MESSAGE] * 2, instance=_INSTANCE_B)
    own = Path(_stamped(_INSTANCE_A))
    own.symlink_to(foreign)

    assert history_cache_origin(str(own), _INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    assert history_cache_binding(_INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    # O dono REAL do arquivo continua com as contagens dele.
    assert history_cache_binding(_INSTANCE_B)["origin"] == "verified"

    db = _db(tmp_path)
    _register(db, "alice")
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["state"] == vci.CACHE_UNKNOWN
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
    _no_markers(report)


def test_cache_origin_rejects_file_shared_by_two_names(tmp_path, monkeypatch):
    """Arquivo COMPARTILHADO (mesmo inode sob dois nomes) nao tem dono unico.

    Hardlink do cache de outra instancia sob o nome carimbado desta: as
    contagens sao de ambas as identidades, logo NINGUEM as recebe — fail-closed
    nas duas instancias.
    """
    import os as _os

    from mem0_memory_adapter import history_cache_binding

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    foreign = _stamped(_INSTANCE_B)
    _make_cache(foreign, [MARK_MEMORY] * 4, [MARK_MESSAGE] * 2, instance=_INSTANCE_B)
    _os.link(foreign, _stamped(_INSTANCE_A))

    for instance in (_INSTANCE_A, _INSTANCE_B):
        assert history_cache_binding(instance) == {
            "state": "unknown",
            "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
        }
        db = _db(tmp_path, name=f"share_{instance}.db", instance=instance)
        _register(db, "alice", instance=instance)
        report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
        cache = report["cache"]
        assert cache["state"] == vci.CACHE_UNKNOWN
        assert cache["history_rows"] is None
        assert cache["messages_rows"] is None
        assert cache["attributed"] is None
        assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
        _no_markers(report)


def test_cache_origin_requires_a_plain_file(tmp_path, monkeypatch):
    """Nao-arquivo sob o nome carimbado (diretorio) tambem nao prova origem."""
    from mem0_memory_adapter import history_cache_binding, history_cache_origin

    _cache_env(monkeypatch, tmp_path)
    Path(_stamped(_INSTANCE_A)).mkdir()

    assert history_cache_origin(_stamped(_INSTANCE_A), _INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    assert history_cache_binding(_INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }


# ---------------------------------------------------------------------------
# Origem com EVIDENCIA DE CRIACAO: copia e renomeado nunca atribuem (revisao)
# ---------------------------------------------------------------------------


def test_cache_copy_of_another_instance_is_never_attributed(tmp_path, monkeypatch):
    """Copia byte a byte do cache de B sob o nome de A nunca conta para A.

    O nome prova o caminho e o ``lstat`` prova a identidade do nome — nenhum
    dos dois prova quem escreveu o conteudo. So o marcador de criacao DENTRO do
    arquivo prova a origem: a copia carrega o marcador de B e responde
    ``unknown`` SEM contagens para A (revisao: atribuicao por copia).
    """
    import shutil

    from mem0_memory_adapter import history_cache_binding

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    cache_b = _stamped(_INSTANCE_B)
    _make_cache(cache_b, [MARK_MEMORY] * 4, [MARK_MESSAGE] * 2, instance=_INSTANCE_B)
    cache_a = _stamped(_INSTANCE_A)
    shutil.copyfile(cache_b, cache_a)

    # A copia nao prova origem: nada e atribuido a A.
    assert history_cache_binding(_INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    # O dono REAL do arquivo continua com as contagens dele.
    assert history_cache_binding(_INSTANCE_B) == {
        "state": "bound",
        "path": cache_b,
        "origin": "verified",
    }

    db = _db(tmp_path)
    _register(db, "alice")
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["state"] == vci.CACHE_UNKNOWN
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
    _no_markers(report)


def test_renamed_cache_file_is_never_attributed_to_its_new_name(tmp_path, monkeypatch):
    """Arquivo renomeado para o nome de outra instancia nao herda contagens.

    O marcador de criacao viaja com o CONTEUDO: o arquivo renomeado continua
    declarando a instancia original e o nome novo nao recebe nada — nem as
    contagens dele, nem estado de ``verified`` (revisao: atribuicao por
    renomear).
    """
    import os as _os

    from mem0_memory_adapter import history_cache_binding

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    cache_b = _stamped(_INSTANCE_B)
    _make_cache(cache_b, [MARK_MEMORY] * 4, [MARK_MESSAGE] * 2, instance=_INSTANCE_B)
    cache_a = _stamped(_INSTANCE_A)
    _os.replace(cache_b, cache_a)  # renomeado: cache de B sob o nome de A

    assert history_cache_binding(_INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    # O arquivo de B sumiu do nome dele: ausencia, nunca contagem alheia.
    assert history_cache_binding(_INSTANCE_B) == {
        "state": "bound",
        "path": cache_b,
        "origin": "absent",
    }

    db = _db(tmp_path)
    _register(db, "alice")
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["state"] == vci.CACHE_UNKNOWN
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
    _no_markers(report)


def test_cache_without_creation_evidence_is_never_attributed(tmp_path, monkeypatch):
    """Arquivo SEM marcador de criacao nao tem dono verificavel.

    Um cache pre-existente nunca e ADOTADO pelo runtime (pode ser copia do
    cache de outra instancia): sem a evidencia registrada na criacao, o
    inventario responde ``unknown`` SEM contagens.
    """
    from mem0_memory_adapter import history_cache_attest, history_cache_binding

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE])  # sem marcador

    # O runtime nunca adota arquivo pre-existente sem a declaracao dele.
    assert history_cache_attest(cache_path, _INSTANCE_A) == {
        "state": "skipped",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    assert history_cache_binding(_INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }

    db = _db(tmp_path)
    _register(db, "alice")
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["state"] == vci.CACHE_UNKNOWN
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
    _no_markers(report)


def test_substitution_between_creation_and_marker_refuses_attribution(
    tmp_path, monkeypatch
):
    """Troca do arquivo ENTRE a criacao e a gravacao do marcador nunca atribui.

    Criacao e gravacao do marcador sao o MESMO arquivo (a gravacao vai pelo
    PROPRIO descritor que criou o arquivo, nunca reabrindo o caminho): com o
    arquivo trocado nesse intervalo, o marcador so alcanca o arquivo criado e
    o cache alheio trocado no caminho fica SEM a declaracao desta instancia —
    atribuicao RECUSADA (nunca ``attested``), vinculo ``unknown`` e inventario
    SEM contagens (revisao: o marcador era gravado num caminho reaberto e podia
    cair em cache alheio, atribuindo linhas de outra instancia a esta).
    """
    import os as _os

    from mem0_memory_adapter import (
        history_cache_attest,
        history_cache_binding,
        history_cache_evidence,
    )

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    cache_path = _stamped(_INSTANCE_A)
    # Cache alheio pronto para tomar o lugar do arquivo criado: UMA linha de
    # OUTRA instancia e sem a declaracao desta (o caso reproduzido na revisao).
    replacement = tmp_path / "foreign_cache.db"
    _make_cache(replacement, [MARK_MEMORY], [MARK_MESSAGE])

    real_connect = sqlite3.connect
    swapped = {"done": False}

    def swap_then_connect(*args, **kwargs):
        # Substituicao no INTERVALO entre a criacao e a gravacao do marcador:
        # quando a gravacao abre o banco, o caminho ja e o cache alheio.
        if not swapped["done"]:
            swapped["done"] = True
            _os.replace(str(replacement), cache_path)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", swap_then_connect)

    # Criacao e gravacao nao comprovadas no mesmo arquivo do caminho:
    # atribuicao RECUSADA, nunca ``attested``.
    assert history_cache_attest(cache_path, _INSTANCE_A) == {
        "state": "skipped",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }
    assert swapped["done"] is True
    # O marcador nunca alcanca o cache alheio trocado no caminho.
    conn = sqlite3.connect(str(cache_path))
    try:
        assert history_cache_evidence(conn, _INSTANCE_A) is False
    finally:
        conn.close()
    assert history_cache_binding(_INSTANCE_A) == {
        "state": "unknown",
        "reason": vci.REASON_CACHE_ORIGIN_UNVERIFIABLE,
    }

    db = _db(tmp_path)
    _register(db, "alice")
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["state"] == vci.CACHE_UNKNOWN
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
    _no_markers(report)


def test_substitution_during_read_refuses_attribution(tmp_path, monkeypatch):
    """Substituicao do arquivo durante a leitura nunca passa despercebida.

    Leitura e prova vao do MESMO arquivo (descritor pineado): se o nome troca
    de arquivo entre a abertura e o fim da conferencia, a atribuicao e
    RECUSADA — nada e atribuido ao arquivo novo e nada ao antigo (revisao: a
    conferencia anterior comparava so o estado textual, nao a identidade).
    """
    import os as _os

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)
    replacement = tmp_path / "replacement.db"
    _make_cache(replacement, [MARK_MEMORY] * 9, [])

    real_snapshot = vci._pinned_cache_snapshot

    def swap_then_read(fd, instance):
        # Substituicao DURANTE a leitura: o descritor continua no arquivo
        # antigo, o caminho ja aponta para outro.
        _os.replace(str(replacement), cache_path)
        return real_snapshot(fd, instance)

    monkeypatch.setattr(vci, "_pinned_cache_snapshot", swap_then_read)

    db = _db(tmp_path)
    _register(db, "alice")
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["state"] == vci.CACHE_UNKNOWN
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
    _no_markers(report)


# ---------------------------------------------------------------------------
# Cache ATIVO x arquivo HISTORICO: nunca se confundem (revisao, ponto 2)
# ---------------------------------------------------------------------------


def test_cache_section_separates_active_cache_from_historical_file(
    tmp_path, monkeypatch
):
    """Os dois modos do runtime e a troca entre eles.

    Opt-in DESLIGADO: o cache ATIVO e o compartilhado do mem0 e o arquivo
    carimbado da instancia e HISTORICO — nunca o inventario do runtime. Opt-in
    LIGADO: o arquivo carimbado vira o cache ATIVO. A troca muda o papel do
    MESMO arquivo, e so o papel ativo rende contagem no topo da secao.
    """
    legacy_path = _cache_env(monkeypatch, tmp_path)
    _make_cache(
        _stamped(_INSTANCE_A), [MARK_MEMORY, MARK_MEMORY], [MARK_MESSAGE],
        instance=_INSTANCE_A,
    )
    _make_cache(legacy_path, [MARK_MEMORY], [])
    db = _db(tmp_path)
    _register(db, "alice")
    adapter = FakeAdapter({})

    # Opt-in desligado: cache ativo compartilhado, arquivo carimbado historico.
    report = vci.internal_vector_cache_inventory(db, adapter, configured=True)
    cache = report["cache"]
    assert cache["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert cache["state"] == vci.CACHE_UNSCOPED
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ACTIVE_SHARED
    historical = cache["historical_file"]
    assert historical["active"] is False
    assert historical["state"] == vci.CACHE_VERIFIED
    assert historical["history_rows"] == 2
    assert historical["messages_rows"] == 1
    assert historical["attributed"] == "instance"

    # Troca de modo: com o opt-in o MESMO arquivo vira o cache ATIVO.
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    report = vci.internal_vector_cache_inventory(db, adapter, configured=True)
    cache = report["cache"]
    assert cache["runtime"] == vci.RUNTIME_PER_INSTANCE
    assert cache["historical_file"] is None
    assert cache["state"] == vci.CACHE_VERIFIED
    assert cache["history_rows"] == 2
    assert cache["messages_rows"] == 1
    assert cache["attributed"] == "instance"

    # E volta: o arquivo deixa de ser o runtime e volta a ser historico.
    monkeypatch.delenv("MEM0_HISTORY_DB_PER_INSTANCE")
    report = vci.internal_vector_cache_inventory(db, adapter, configured=True)
    cache = report["cache"]
    assert cache["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert cache["history_rows"] is None
    assert cache["historical_file"]["active"] is False
    assert cache["historical_file"]["history_rows"] == 2
    _no_markers(report)


def test_absent_historical_file_is_never_the_runtime_inventory(tmp_path, monkeypatch):
    """Arquivo carimbado AUSENTE nunca e o inventario do runtime (revisao).

    Com o opt-in desligado as linhas novas caem no compartilhado: reportar o
    arquivo ausente como ``absent``/zero do cache da instancia seria inventario
    falso do runtime. O zero pertence ao arquivo HISTORICO, la marcado.
    """
    _cache_env(monkeypatch, tmp_path)
    db = _db(tmp_path)
    _register(db, "alice")

    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    assert cache["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert cache["state"] == vci.CACHE_UNSCOPED
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ACTIVE_SHARED
    historical = cache["historical_file"]
    assert historical["active"] is False
    assert historical["state"] == vci.CACHE_ABSENT
    assert historical["history_rows"] == 0
    assert historical["messages_rows"] == 0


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


def test_participant_interface_never_consults_the_shared_legacy_file(
    tmp_path, monkeypatch
):
    """Legado sem oraculo para participantes (revisao, ponto 4).

    Presenca e estado do arquivo compartilhado (que pode conter dados de OUTRA
    instancia) nao sao revelados na interface de participante: arquivo ausente,
    valido e invalido respondem o MESMO estado uniforme, e o arquivo nem e
    consultado (spy em ``mem0_cache_state``). O estado segue observavel so na
    interface interna privilegiada, para o plano de exclusao.
    """
    import instance_config

    legacy_path = _cache_env(monkeypatch, tmp_path)
    monkeypatch.setattr(instance_config, "ADMIN_USER_ID", _ADMIN)
    db = _db(tmp_path)
    alice = _register(db, "alice")
    adapter = FakeAdapter({alice: 1})

    def participant_envelopes():
        return (
            vci.vector_cache_inventory(
                db,
                adapter,
                participant_user_id="alice",
                relation_id=alice,
                configured=True,
            ),
            vci.vector_cache_inventory(
                db, adapter, participant_user_id=_ADMIN, configured=True
            ),
        )

    uniform = {
        "state": vci.LEGACY_STATE_NOT_REPORTED,
        "history_rows": None,
        "messages_rows": None,
        "attributed": None,
        "action": "quarantined_not_erased",
        "reason": vci.REASON_LEGACY_SHARED_UNSCOPED,
    }
    seen = []
    # 1) arquivo AUSENTE; 2) arquivo VALIDO com linhas alheias; 3) INVALIDO.
    assert not legacy_path.exists()
    seen.append(participant_envelopes())
    _make_cache(legacy_path, [MARK_MEMORY] * 7, [MARK_MESSAGE] * 3)
    seen.append(participant_envelopes())
    with open(legacy_path, "wb") as handle:
        handle.write(b"nao-sqlite " * 10)
    seen.append(participant_envelopes())

    for relation_report, admin_report in seen:
        assert relation_report["legacy_cache"] == uniform
        assert admin_report["legacy_cache"] == uniform
        _no_markers(relation_report)
        _no_markers(admin_report)
    # Tres estados DISTINTOS do arquivo => mesma resposta: ele nao e consultado.
    assert seen[0][0]["legacy_cache"] == seen[1][0]["legacy_cache"]
    assert seen[1][0]["legacy_cache"] == seen[2][0]["legacy_cache"]

    # Prova direta de nao-consulta: qualquer leitura do arquivo compartilhado
    # pela interface de participante falha o teste.
    real_state = vci.mem0_cache_state

    def spy(path):
        if str(path) == str(legacy_path):
            raise AssertionError("participante nao pode consultar o legado")
        return real_state(path)

    monkeypatch.setattr(vci, "mem0_cache_state", spy)
    relation_report, admin_report = participant_envelopes()
    assert relation_report["legacy_cache"] == uniform
    assert admin_report["legacy_cache"] == uniform

    # A interface INTERNA privilegiada segue observando o estado (quarentena).
    monkeypatch.setattr(vci, "mem0_cache_state", real_state)
    internal = vci.internal_vector_cache_inventory(db, adapter, configured=True)
    assert internal["legacy_cache"]["state"] == vci.CACHE_UNAVAILABLE
    assert internal["legacy_cache"]["history_rows"] is None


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
    prometido; com armazenamento PROVADO (leitura real de sondagem) o zero
    cobre so o recorte registrado, nunca o inventario completo.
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

    # Armazenamento PROVADO por leitura real: zero do recorte REGISTRADO
    # (vazio), com o recorte declarado — nunca inventario completo.
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    assert report["vectors"]["state"] == vci.STATE_VERIFIED
    assert report["vectors"]["count"] == 0
    assert report["vectors"]["relations_inventoried"] == 0
    assert report["vectors"]["coverage"] == vci.COVERAGE_REGISTERED_RELATIONS
    assert report["vectors"]["complete"] is False


def test_storage_ready_requires_a_real_read_not_configuration(tmp_path, monkeypatch):
    """URL configurada + objeto adaptador nao comprovam acesso (revisao, ponto 3).

    Adaptador PRESENTE mas INACESSIVEL nunca e ``ready`` e nunca rende zero
    verificado; adaptador sem leitura implementada e acesso NAO COMPROVADO.
    """
    from core.db.erase_vectors import (
        REASON_CAPABILITY_UNPROVEN,
        NamespaceReadUnsupported,
        storage_phase,
    )

    _cache_env(monkeypatch, tmp_path)
    db = _db(tmp_path)  # nenhuma Relation registrada

    class UnreachableAdapter:
        """Adaptador presente, mas o armazenamento nao responde."""

        def namespace_state(self, namespace):
            raise ConnectionError("qdrant fora do ar")

        def relation_state(self, relation_id):
            raise ConnectionError("qdrant fora do ar")

    class UnreadableAdapter:
        """Adaptador sem a capacidade de leitura instalada."""

        def relation_state(self, relation_id):
            return {"count": 0, "truncated": False, "limit": 100}

    class UnsupportedReadAdapter:
        """Leitura instalada sem capacidade (sem opt-in de expiradas)."""

        def namespace_state(self, namespace):
            raise NamespaceReadUnsupported("sem show_expired")

    # Presente mas INACESSIVEL: indisponivel, com o tipo do erro — nunca
    # ``ready``, nunca zero.
    report = vci.internal_vector_cache_inventory(
        db, UnreachableAdapter(), configured=True
    )
    assert report["vectors"]["state"] == vci.STATE_UNAVAILABLE
    assert report["vectors"]["count"] is None
    assert report["vectors"]["reason"] == vci.REASON_VECTOR_STORE_UNAVAILABLE
    assert report["vectors"]["error"] == "ConnectionError"
    _no_markers(report)

    # Sem leitura implementada: acesso nao comprovado, nunca ``ready``.
    report = vci.internal_vector_cache_inventory(db, UnreadableAdapter(), configured=True)
    assert report["vectors"]["state"] == vci.STATE_UNKNOWN
    assert report["vectors"]["count"] is None
    assert report["vectors"]["reason"] == vci.REASON_STORAGE_ACCESS_UNPROVEN

    # Capacidade de leitura nao comprovada na API instalada: ``unknown``.
    report = vci.internal_vector_cache_inventory(
        db, UnsupportedReadAdapter(), configured=True
    )
    assert report["vectors"]["state"] == vci.STATE_UNKNOWN
    assert report["vectors"]["count"] is None
    assert report["vectors"]["reason"] == REASON_CAPABILITY_UNPROVEN

    # A mesma maquina de estados exposta em ``storage_phase``.
    assert storage_phase(FakeAdapter({}), True) == "ready"
    assert storage_phase(UnreachableAdapter(), True) == vci.STATE_UNAVAILABLE
    assert storage_phase(UnreadableAdapter(), True) == vci.STATE_UNKNOWN
    assert storage_phase(UnsupportedReadAdapter(), True) == vci.STATE_UNKNOWN
    assert storage_phase(None, True) == vci.STATE_UNAVAILABLE
    assert storage_phase(FakeAdapter({}), False) == vci.STATE_UNKNOWN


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

    # No ENVELOPE, arquivo ilegivel nao tem nem a evidencia de criacao
    # legivel: estado ``unknown`` SEM contagens e SEM atribuicao — nunca zero,
    # nunca inventario vazio apresentado como sucesso.
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    report = vci.internal_vector_cache_inventory(
        db, FakeAdapter({}), configured=True
    )
    assert report["available"] is True
    assert report["cache"]["state"] == vci.CACHE_UNKNOWN
    assert report["cache"]["history_rows"] is None
    assert report["cache"]["messages_rows"] is None
    assert report["cache"]["attributed"] is None
    assert report["cache"]["reason"] == vci.REASON_CACHE_ORIGIN_UNVERIFIABLE

    # Com ORIGEM provada (marcador de criacao da instancia) e schema quebrado,
    # a falha de LEITURA continua observavel (``unavailable``) e atribuida ao
    # dono provado — nunca zero.
    import os as _os

    from mem0_memory_adapter import history_cache_attest

    _os.remove(cache_path)
    assert history_cache_attest(cache_path, _INSTANCE_A) == {"state": "attested"}
    report = vci.internal_vector_cache_inventory(
        db, FakeAdapter({}), configured=True
    )
    assert report["cache"]["state"] == vci.CACHE_UNAVAILABLE
    assert report["cache"]["history_rows"] is None
    assert report["cache"]["messages_rows"] is None
    assert report["cache"]["attributed"] == "instance"
    assert report["cache"]["reason"] == vci.REASON_CACHE_SCHEMA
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
    # O runtime registra a CRIACAO do arquivo: a evidencia de origem que o
    # inventario exige para atribuir contagens nasce com o arquivo.
    from mem0_memory_adapter import history_cache_binding

    assert history_cache_binding("jung_cache_x") == {
        "state": "bound",
        "path": expected,
        "origin": "verified",
    }

    # Override operacional so tem efeito com o opt-in ligado.
    monkeypatch.setenv("MEM0_HISTORY_DB_PATH", str(tmp_path / "shared.db"))
    config = _build_mem0_config()
    assert config["history_db_path"] == str(tmp_path / "shared.db")


def test_runtime_mode_reflects_the_effective_shared_fallback(tmp_path, monkeypatch):
    """Opt-in ligado sem caminho por instancia: o modo e o do caminho efetivo.

    Com nome de instancia sem carimbo verificavel o ``_build_mem0_config``
    recorre ao cache COMPARTILHADO padrao do mem0 (sem ``history_db_path``) e o
    inventario nunca pode informar ``per_instance``: o modo reflete o caminho
    efetivamente usado (revisao).
    """
    import instance_config

    from mem0_memory_adapter import _build_mem0_config, history_cache_path

    _cache_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MEM0_HISTORY_DB_PER_INSTANCE", "1")
    monkeypatch.setattr(instance_config, "AGENT_INSTANCE", "x" * 400)
    monkeypatch.setenv("QDRANT_URL", "https://qdrant.test")
    monkeypatch.setenv("QDRANT_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")

    # A configuracao nao tem caminho por instancia e recorre ao padrao do mem0.
    assert history_cache_path() is None
    config = _build_mem0_config()
    assert "history_db_path" not in config

    db = _db(tmp_path, instance="x" * 400)
    _register(db, "alice", instance="x" * 400)
    report = vci.internal_vector_cache_inventory(db, FakeAdapter({}), configured=True)
    cache = report["cache"]
    # O modo reflete o caminho efetivo: shared_default, nunca per_instance.
    assert cache["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert cache["state"] == vci.CACHE_UNSCOPED
    assert cache["history_rows"] is None
    assert cache["messages_rows"] is None
    assert cache["attributed"] is None
    assert cache["reason"] == vci.REASON_CACHE_ACTIVE_SHARED
    historical = cache["historical_file"]
    assert historical["active"] is False
    assert historical["state"] == vci.CACHE_UNKNOWN
    assert historical["history_rows"] is None
    assert historical["messages_rows"] is None
    assert historical["reason"] == vci.REASON_CACHE_BINDING_UNVERIFIABLE
    # Nenhum arquivo de cache nasce para instancia sem carimbo verificavel.
    assert list(tmp_path.glob("mem0_history.*")) == []
    assert vci._runtime_mode("x" * 400) == vci.RUNTIME_SHARED_DEFAULT


def test_legacy_cache_is_reported_never_attributed_and_never_erased(
    tmp_path, monkeypatch
):
    legacy_path = _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [], [], instance=_INSTANCE_A)
    _make_cache(legacy_path, [MARK_MEMORY, MARK_MEMORY], [MARK_MESSAGE])
    db = _db(tmp_path)
    alice = _register(db, "alice")

    report = vci.vector_cache_inventory(
        db, FakeAdapter({alice: 1}),
        participant_user_id="alice", relation_id=alice, configured=True,
    )
    legacy = report["legacy_cache"]
    # Na interface de PARTICIPANTE o estado e uniforme: o arquivo compartilhado
    # nao e oraculo de presenca/estado (revisao do corte).
    assert legacy["state"] == vci.LEGACY_STATE_NOT_REPORTED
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

    # O estado da quarentena segue observavel na interface interna (so estado:
    # conteudo nenhum, em interface nenhuma).
    internal = vci.internal_vector_cache_inventory(
        db, FakeAdapter({alice: 1}), configured=True
    )
    assert internal["legacy_cache"]["state"] == vci.CACHE_VERIFIED
    assert internal["legacy_cache"]["history_rows"] is None

    # Plano de exclusao verificavel: vetores por Relation e o cache local do
    # mem0 POR INSTANCIA tem caminho; a exclusao do cache por Relation continua
    # sem vinculo comprovavel (nunca por inferencia) e o legado segue SEM
    # caminho, com o motivo estavel no proprio envelope.
    erasure = report["erasure"]
    assert erasure["vectors"]["erase_path"] == vci.ERASURE_VECTORS
    assert erasure["cache"] == {
        "erase_path": vci.ERASURE_CACHE,
        "status": "available",
        "scope": "instance",
        "relation_scope": vci.ERASURE_BY_INFERENCE,
    }
    assert erasure["world_cache"] == {
        "erase_path": vci.ERASURE_WORLD_CACHE,
        "redact_path": vci.REDACT_WORLD_CACHE,
        "status": "available",
        "scope": "instance",
        "relation_scope": vci.ERASURE_BY_INFERENCE,
        "legacy_shared": "never_erased_by_inference",
    }
    assert erasure["bm25_legacy"] == {"erase_path": None, "status": "retired"}
    assert erasure["legacy_cache"] == {
        "erase_path": None,
        "status": vci.ERASURE_BY_INFERENCE,
    }
    _no_markers(report)


def test_envelope_never_carries_private_markers(tmp_path, monkeypatch):
    """Text-free: conteudo de memoria/mensagem e identidade de participante
    fora do envelope — so codigos, contagens e carimbos de escopo."""
    legacy_path = _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [MARK_MESSAGE], instance=_INSTANCE_A)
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
