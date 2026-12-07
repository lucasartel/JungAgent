"""M2 — exclusao verificavel do cache local do mem0 POR INSTANCIA.

Corte proprio do plano da Secao 4 (item 2) de
``docs/M2_DERIVACOES_VETORIAIS_CACHES.md``: o caminho de exclusao do arquivo
carimbado ``mem0_history.<carimbo>.db``, no mesmo formato do expurgo de vetores
(preflight -> remocao -> contagem nova, ``unknown``/``unavailable`` nunca
limpo). Garantias pinadas aqui:

- o alvo e SEMPRE o arquivo da instancia com propriedade e identidade
  comprovadas (marcador de criacao dentro do arquivo + identidade de inode
  pineada): copia byte a byte do cache alheio, renomeado, arquivo sem marcador,
  symlink e inode compartilhado respondem recusa e nada e removido;
- isolamento entre instancias: apagar o cache de uma instancia nunca toca o da
  outra nem o legado compartilhado;
- caminhos compartilhados (override ``MEM0_HISTORY_DB_PATH``) e o legado
  (``history.db``) sao RECUSADOS explicitamente;
- substituicao do arquivo antes da remocao e detectada: nada alheio e removido
  e o arquivo trocado e restaurado no caminho (nunca atribuido por engano);
- falha de remocao responde ``unavailable`` observavel e restaura o arquivo;
  recriacao apos a remocao entra na contagem NOVA e nunca vira limpeza
  comprovada — ``history_cache_is_clean`` so aceita ausencia/contagens
  verificadas e zeradas;
- contagem de preflight ilegivel nunca e convertida em zero (vai ``None``);
- exclusao POR RELATION nao existe e nunca e inferida
  (``erase_relation_history_cache`` recusa sempre, sem tocar arquivo algum);
- o opt-in de runtime (``MEM0_HISTORY_DB_PER_INSTANCE``) permanece como esta —
  o expurgo nao liga nada — e o envelope e text-free (sem texto de
  memoria/mensagem nem identidade de participante).

Offline: SQLite temporario em diretorio proprio, sem mem0, Qdrant, rede ou
producao. Nenhuma delecao em producao e exercitada: o corte entrega o caminho
verificavel, nao decisao de expurgo.
"""
import json
import os
import shutil
import sqlite3
import sys

# `core/__init__` importa `core.embeddings` (`from openai import OpenAI`);
# o stub do conftest nao traz o atributo. Mesmo padrao dos demais testes.
if "openai" in sys.modules:
    if not hasattr(sys.modules["openai"], "OpenAI"):
        sys.modules["openai"].OpenAI = object
else:
    _oai = type(sys)("openai")
    _oai.OpenAI = object
    sys.modules["openai"] = _oai

from core.db import erase_history_cache as ehc  # noqa: E402
from core.db import vector_cache_inventory as vci  # noqa: E402
from mem0_memory_adapter import (  # noqa: E402
    history_cache_attest,
    history_per_instance_enabled,
)

_INSTANCE_A = "jung_cache_a"
_INSTANCE_B = "jung_cache_b"

MARK_MEMORY = "SEGREDO_DE_MEMORIA_DO_CACHE"
MARK_MESSAGE = "SEGREDO_DE_MENSAGEM_DO_CACHE"


def _make_cache(path, history_texts=(), message_texts=(), instance=None):
    """Cache local do mem0 com o schema real (history/messages) e marcadores.

    Com ``instance``, o arquivo e CRIADO pelo caminho do runtime
    (``history_cache_attest``): o marcador de criacao dentro do arquivo e a
    evidencia de origem exigida para qualquer atribuicao/remocao. Sem
    ``instance`` o arquivo nasce SEM evidencia (copia/remanescente): ele nunca
    rende atribuicao e nunca e alvo de remocao.
    """
    if instance is not None:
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
            " created_at, is_deleted) VALUES (?, ?, ?, ?, 'ADD', '2026-12-07', 0)",
            (f"h{index}", f"m{index}", None, text),
        )
    for index, text in enumerate(message_texts):
        conn.execute(
            "INSERT INTO messages (id, session_scope, role, content, created_at)"
            " VALUES (?, 'scope', 'user', ?, '2026-12-07')",
            (f"m{index}", text),
        )
    conn.commit()
    conn.close()


def _cache_env(monkeypatch, tmp_path, *, legacy_dir=None):
    """Fixa os diretorios de cache: arquivo CARIMBADO por instancia + legado.

    SEM override ``MEM0_HISTORY_DB_PATH`` (o override compartilhado e recusado
    pelo expurgo e tem teste proprio). O opt-in de runtime por instancia fica
    desligado por padrao aqui.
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


def _rows(path, table):
    """Contagem direta de uma tabela do arquivo (conferencia do teste)."""
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Caminho feliz: remocao do arquivo proprio + contagem nova verificada
# ---------------------------------------------------------------------------


def test_erase_removes_only_the_proven_instance_cache_and_rechecks_absence(
    tmp_path, monkeypatch
):
    legacy_path = _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)
    _make_cache(_stamped(_INSTANCE_B), [MARK_MEMORY] * 5, [], instance=_INSTANCE_B)
    _make_cache(legacy_path, [MARK_MEMORY], [MARK_MESSAGE])

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["state"] == "absent"
    assert report["scope"] == ehc.SCOPE_RESOLVED
    assert report["deleted"] is True
    # Contagens NOVAS apos a remocao: o arquivo da instancia nao existe mais.
    assert report["history_rows"] == 0
    assert report["messages_rows"] == 0
    # Preflight reporta o que existia ANTES da remocao — leitura real, nunca
    # inferida.
    assert report["preflight"] == {
        "state": "verified",
        "history_rows": 2,
        "messages_rows": 1,
    }
    assert ehc.history_cache_is_clean(report) is True
    assert not os.path.lexists(cache_path)
    # Alheio intocado: cache da outra instancia e legado seguem com as linhas.
    assert _rows(_stamped(_INSTANCE_B), "history") == 5
    assert _rows(legacy_path, "history") == 1
    assert _rows(legacy_path, "messages") == 1


def test_two_instances_are_erased_independently_without_crossing(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    path_a = _stamped(_INSTANCE_A)
    path_b = _stamped(_INSTANCE_B)
    _make_cache(path_a, [MARK_MEMORY], [MARK_MESSAGE] * 2, instance=_INSTANCE_A)
    _make_cache(path_b, [MARK_MEMORY] * 3, [MARK_MESSAGE] * 4, instance=_INSTANCE_B)

    report_a = ehc.erase_instance_history_cache(_INSTANCE_A)
    assert report_a["deleted"] is True
    assert report_a["history_rows"] == 0
    # O cache de B nao entra no relatorio de A e nao e tocado.
    assert _rows(path_b, "history") == 3
    assert _rows(path_b, "messages") == 4

    report_b = ehc.erase_instance_history_cache(_INSTANCE_B)
    assert report_b["preflight"] == {
        "state": "verified",
        "history_rows": 3,
        "messages_rows": 4,
    }
    assert report_b["deleted"] is True
    assert ehc.history_cache_is_clean(report_b) is True
    assert not os.path.lexists(path_b)
    assert not os.path.lexists(path_a)


# ---------------------------------------------------------------------------
# Recusas: caminhos compartilhados, legado e origem incerta nunca sao alvo
# ---------------------------------------------------------------------------


def test_erase_refuses_shared_override_and_touches_nothing(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)
    monkeypatch.setenv("MEM0_HISTORY_DB_PATH", str(tmp_path / "shared.db"))

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_BINDING_UNVERIFIABLE
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    assert _rows(cache_path, "history") == 2


def test_erase_refuses_the_shared_legacy_cache_guard(tmp_path, monkeypatch):
    """Guarda explicita do legado: o caminho compartilhado nunca e alvo.

    A derivacao normal nunca alcanca o legado (nomes diferentes), mas a guarda
    responde recusa mesmo que um caminho derivado venha a alcanca-lo — o
    comportamento de nunca tocar o legado tambem e coberto pelo caminho feliz.
    """
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE], instance=_INSTANCE_A)
    monkeypatch.setattr(ehc, "legacy_history_cache_path", lambda: cache_path)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_LEGACY_SHARED
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert _rows(cache_path, "history") == 1


def test_erase_refuses_cache_without_creation_evidence(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 4, [MARK_MESSAGE])

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    assert _rows(cache_path, "history") == 4


def test_erase_refuses_foreign_cache_copied_to_the_instance_name(
    tmp_path, monkeypatch
):
    """Copia byte a byte do cache de OUTRA instancia nunca e removida."""
    _cache_env(monkeypatch, tmp_path)
    path_a = _stamped(_INSTANCE_A)
    path_b = _stamped(_INSTANCE_B)
    _make_cache(path_b, [MARK_MEMORY] * 3, [MARK_MESSAGE], instance=_INSTANCE_B)
    shutil.copyfile(path_b, path_a)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    # Nem a copia nem o original sao tocados.
    assert _rows(path_a, "history") == 3
    assert _rows(path_b, "history") == 3


def test_erase_refuses_renamed_foreign_cache_at_the_instance_name(
    tmp_path, monkeypatch
):
    """Arquivo renomeado para o nome da instancia continua sendo de outra."""
    _cache_env(monkeypatch, tmp_path)
    path_a = _stamped(_INSTANCE_A)
    path_b = _stamped(_INSTANCE_B)
    _make_cache(path_b, [MARK_MEMORY] * 3, [MARK_MESSAGE], instance=_INSTANCE_B)
    os.replace(path_b, path_a)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert _rows(path_a, "history") == 3


def test_erase_refuses_symlink_and_shared_inode(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    # Symlink no nome carimbado: nunca e arquivo comum do alvo.
    real = tmp_path / "real_cache.db"
    _make_cache(real, [MARK_MEMORY] * 2, [])
    cache_path = _stamped(_INSTANCE_A)
    os.symlink(str(real), cache_path)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)
    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert os.path.islink(cache_path)
    assert _rows(real, "history") == 2

    # Inode compartilhado por dois nomes (hardlink): sem dono exclusivo.
    os.unlink(cache_path)
    own = _stamped(_INSTANCE_B)
    _make_cache(own, [MARK_MEMORY] * 5, [], instance=_INSTANCE_B)
    alias = tmp_path / "alias.db"
    os.link(own, alias)

    report = ehc.erase_instance_history_cache(_INSTANCE_B)
    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert _rows(own, "history") == 5
    assert _rows(alias, "history") == 5


# ---------------------------------------------------------------------------
# Substituicao de arquivo, falhas e recriacao: nunca limpeza comprovada
# ---------------------------------------------------------------------------


def test_substitution_before_removal_is_refused_and_the_swapped_file_survives(
    tmp_path, monkeypatch
):
    """Troca do arquivo entre o preflight e a remocao nunca apaga o alheio.

    A remocao move o nome para um nome unico e confere a IDENTIDADE do arquivo
    movido antes do unlink: com o caminho ja trocado, a identidade nao bate, a
    remocao e recusada e o arquivo trocado e restaurado no caminho.
    """
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)
    replacement = tmp_path / "foreign_cache.db"
    _make_cache(replacement, [MARK_MEMORY] * 9, [])

    real_snapshot = vci._pinned_cache_snapshot
    swapped = {"done": False}

    def swap_then_snapshot(fd, instance):
        result = real_snapshot(fd, instance)
        if not swapped["done"]:
            swapped["done"] = True
            os.replace(str(replacement), cache_path)
        return result

    monkeypatch.setattr(vci, "_pinned_cache_snapshot", swap_then_snapshot)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert swapped["done"] is True
    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    # O preflight era o do arquivo VERIFICADO (antes da troca) e o arquivo
    # trocado (alheio) foi restaurado no caminho, nunca removido.
    assert report["preflight"] == {
        "state": "verified",
        "history_rows": 2,
        "messages_rows": 1,
    }
    assert _rows(cache_path, "history") == 9


def test_removal_failure_is_unavailable_never_clean_and_restores_the_file(
    tmp_path, monkeypatch
):
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)

    real_unlink = os.unlink
    failed = {"done": False}

    def failing_unlink(target, *args, **kwargs):
        if ".erase-" in str(target) and not failed["done"]:
            failed["done"] = True
            raise OSError("remocao recusada pelo sistema de arquivos")
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", failing_unlink)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert failed["done"] is True
    assert report["state"] == "unavailable"
    assert report["scope"] == ehc.SCOPE_RESOLVED
    assert report["deleted"] is False
    # So o TIPO da excecao vai para o relatorio; a contagem nova nao existe e
    # nunca e zero.
    assert report["error"] == "OSError"
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    # O arquivo foi restaurado no caminho: nada foi perdido.
    assert _rows(cache_path, "history") == 2
    assert _rows(cache_path, "messages") == 1


def test_recreation_after_removal_is_reported_and_never_clean(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)

    real_unlink = os.unlink
    recreated = {"done": False}

    def unlink_then_recreate(target, *args, **kwargs):
        result = real_unlink(target, *args, **kwargs)
        if ".erase-" in str(target) and not recreated["done"]:
            recreated["done"] = True
            _make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE], instance=_INSTANCE_A)
        return result

    monkeypatch.setattr(os, "unlink", unlink_then_recreate)

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert recreated["done"] is True
    assert report["deleted"] is True
    # A remocao aconteceu, mas o arquivo foi recriado: a contagem NOVA e o
    # estado real — resultado incerto nunca e limpeza comprovada.
    assert report["state"] == "verified"
    assert report["history_rows"] == 1
    assert report["messages_rows"] == 1
    assert ehc.history_cache_is_clean(report) is False


def test_marker_only_cache_is_erased_without_inventing_preflight_counts(
    tmp_path, monkeypatch
):
    """Arquivo recem-criado pelo runtime, so com o marcador de origem.

    A contagem do preflight e ilegivel (sem tabelas ``history``/``messages``) e
    vai ``None`` — nunca zero; a origem provada permite a remocao e a limpeza e
    comprovada pela AUSENCIA nova verificada.
    """
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    assert history_cache_attest(cache_path, _INSTANCE_A) == {"state": "attested"}

    report = ehc.erase_instance_history_cache(_INSTANCE_A)

    assert report["preflight"] == {
        "state": "unavailable",
        "history_rows": None,
        "messages_rows": None,
    }
    assert report["deleted"] is True
    assert report["state"] == "absent"
    assert report["history_rows"] == 0
    assert report["messages_rows"] == 0
    assert ehc.history_cache_is_clean(report) is True


def test_unknown_unavailable_and_partial_reports_are_never_clean():
    base = {
        "state": "absent",
        "scope": ehc.SCOPE_RESOLVED,
        "deleted": True,
        "history_rows": 0,
        "messages_rows": 0,
    }
    assert ehc.history_cache_is_clean(base) is True
    assert ehc.history_cache_is_clean(dict(base, state="verified")) is True
    # Ausencia ja provada rende limpeza sem remocao (nada a remover).
    assert ehc.history_cache_is_clean(dict(base, deleted=False)) is True
    for broken in (
        dict(base, state="unknown"),
        dict(base, state="unavailable"),
        dict(base, state="verified", history_rows=1),
        dict(base, state="verified", messages_rows=2),
        dict(base, history_rows=None),
        dict(base, messages_rows=None),
        dict(base, history_rows=True),
        dict(base, messages_rows="0"),
        dict(base, scope=ehc.SCOPE_ORIGIN_UNVERIFIABLE),
        dict(base, deleted=False, state="verified"),
    ):
        assert ehc.history_cache_is_clean(broken) is False, broken
    assert ehc.history_cache_is_clean(None) is False
    assert ehc.history_cache_is_clean({"state": "absent"}) is False


# ---------------------------------------------------------------------------
# Exclusao por Relation: nunca inferida, nunca executada
# ---------------------------------------------------------------------------


def test_relation_scoped_erasure_never_infers_deletion(tmp_path, monkeypatch):
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=_INSTANCE_A)

    report = ehc.erase_relation_history_cache("rel-123")

    assert report["state"] == "unknown"
    assert report["namespace"] == "relation:rel-123"
    assert report["scope"] == ehc.REASON_NOT_RELATION_ATTRIBUTABLE
    assert report["reason"] == ehc.REASON_NOT_RELATION_ATTRIBUTABLE
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    # Nenhum arquivo e tocado — nem o da instancia, nem alheio algum.
    assert _rows(cache_path, "history") == 2
    assert _rows(cache_path, "messages") == 1


# ---------------------------------------------------------------------------
# Opt-in preservado e envelope text-free
# ---------------------------------------------------------------------------


def test_erase_preserves_the_opt_in_default_and_reports_runtime_mode(
    tmp_path, monkeypatch
):
    _cache_env(monkeypatch, tmp_path)
    cache_path = _stamped(_INSTANCE_A)
    _make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE], instance=_INSTANCE_A)

    assert history_per_instance_enabled() is False
    report = ehc.erase_instance_history_cache(_INSTANCE_A)
    # O expurgo nao liga o runtime por instancia e reporta o modo REAL.
    assert history_per_instance_enabled() is False
    assert "MEM0_HISTORY_DB_PER_INSTANCE" not in os.environ
    assert report["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert report["deleted"] is True
    assert ehc.history_cache_is_clean(report) is True


def test_erase_envelope_is_text_free(tmp_path, monkeypatch):
    """Text-free: conteudo de memoria/mensagem e identidade de participante
    fora do envelope — so codigos, contagens e o carimbo de escopo."""
    _cache_env(monkeypatch, tmp_path)
    _make_cache(_stamped(_INSTANCE_A), [MARK_MEMORY], [MARK_MESSAGE], instance=_INSTANCE_A)

    reports = [
        ehc.erase_instance_history_cache(_INSTANCE_A),
        ehc.erase_instance_history_cache(_INSTANCE_B),
        ehc.erase_relation_history_cache("rel-1"),
    ]
    for report in reports:
        dump = json.dumps(report, ensure_ascii=False, sort_keys=True)
        for marker in (MARK_MEMORY, MARK_MESSAGE, "alice", "bob"):
            assert marker not in dump
