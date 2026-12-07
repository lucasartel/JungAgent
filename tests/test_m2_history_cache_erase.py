"""M2 — exclusao verificavel do cache local do mem0 POR INSTANCIA: contrato.

Corte proprio do plano da Secao 4 (item 2) de
``docs/M2_DERIVACOES_VETORIAIS_CACHES.md``: o caminho de exclusao do arquivo
carimbado ``mem0_history.<carimbo>.db``, no mesmo formato do expurgo de vetores
(preflight -> remocao -> contagem nova, ``unknown``/``unavailable`` nunca
limpo). Garantias pinadas AQUI (contrato de escopo e relatorio; corridas de
nome em ``tests/test_m2_history_cache_erase_races.py`` e inatividade do SQLite
em ``tests/test_m2_history_cache_erase_quiescence.py``):

- o alvo e SEMPRE o arquivo da instancia com propriedade e identidade
  comprovadas (marcador de criacao dentro do arquivo + identidade de inode
  pineada): copia byte a byte do cache alheio, renomeado, arquivo sem marcador,
  symlink e inode compartilhado respondem recusa e nada e removido;
- isolamento entre instancias: apagar o cache de uma instancia nunca toca o da
  outra nem o legado compartilhado;
- caminhos compartilhados (override ``MEM0_HISTORY_DB_PATH``) e o legado
  (``history.db``) sao RECUSADOS explicitamente;
- contagem de preflight ilegivel nunca e convertida em zero (vai ``None``);
- ``history_cache_is_clean`` exige inatividade do SQLite COMPROVADA
  (``inactivity == "proven"``) alem de ausencia/contagens novas zeradas;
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

from tests.m2_history_cache_erase_support import (  # noqa: E402
    INSTANCE_A,
    INSTANCE_B,
    MARK_MEMORY,
    MARK_MESSAGE,
    cache_env,
    make_cache,
    rows,
    stamped,
)

from core.db import erase_history_cache as ehc  # noqa: E402
from core.db import vector_cache_inventory as vci  # noqa: E402
from mem0_memory_adapter import history_per_instance_enabled  # noqa: E402


# ---------------------------------------------------------------------------
# Caminho feliz: remocao do arquivo proprio + contagem nova verificada
# ---------------------------------------------------------------------------


def test_erase_removes_only_the_proven_instance_cache_and_rechecks_absence(
    tmp_path, monkeypatch
):
    legacy_path = cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    make_cache(stamped(INSTANCE_B), [MARK_MEMORY] * 5, [], instance=INSTANCE_B)
    make_cache(legacy_path, [MARK_MEMORY], [MARK_MESSAGE])

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "absent"
    assert report["scope"] == ehc.SCOPE_RESOLVED
    assert report["deleted"] is True
    # Contagens NOVAS apos a remocao: o arquivo da instancia nao existe mais.
    assert report["history_rows"] == 0
    assert report["messages_rows"] == 0
    # Inatividade COMPROVADA tambem na prova final — sem WAL/descritor aberto.
    assert report["inactivity"] == ehc.INACTIVITY_PROVEN
    assert report["auxiliary"] == []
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
    assert rows(stamped(INSTANCE_B), "history") == 5
    assert rows(legacy_path, "history") == 1
    assert rows(legacy_path, "messages") == 1


def test_two_instances_are_erased_independently_without_crossing(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    path_a = stamped(INSTANCE_A)
    path_b = stamped(INSTANCE_B)
    make_cache(path_a, [MARK_MEMORY], [MARK_MESSAGE] * 2, instance=INSTANCE_A)
    make_cache(path_b, [MARK_MEMORY] * 3, [MARK_MESSAGE] * 4, instance=INSTANCE_B)

    report_a = ehc.erase_instance_history_cache(INSTANCE_A)
    assert report_a["deleted"] is True
    assert report_a["history_rows"] == 0
    # O cache de B nao entra no relatorio de A e nao e tocado.
    assert rows(path_b, "history") == 3
    assert rows(path_b, "messages") == 4

    report_b = ehc.erase_instance_history_cache(INSTANCE_B)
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
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    monkeypatch.setenv("MEM0_HISTORY_DB_PATH", str(tmp_path / "shared.db"))

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_BINDING_UNVERIFIABLE
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    assert rows(cache_path, "history") == 2


def test_erase_refuses_the_shared_legacy_cache_guard(tmp_path, monkeypatch):
    """Guarda explicita do legado: o caminho compartilhado nunca e alvo.

    A derivacao normal nunca alcanca o legado (nomes diferentes), mas a guarda
    responde recusa mesmo que um caminho derivado venha a alcanca-lo — o
    comportamento de nunca tocar o legado tambem e coberto pelo caminho feliz.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE], instance=INSTANCE_A)
    monkeypatch.setattr(ehc, "legacy_history_cache_path", lambda: cache_path)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_LEGACY_SHARED
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert rows(cache_path, "history") == 1


def test_erase_refuses_cache_without_creation_evidence(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 4, [MARK_MESSAGE])

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    assert rows(cache_path, "history") == 4


def test_erase_refuses_foreign_cache_copied_to_the_instance_name(
    tmp_path, monkeypatch
):
    """Copia byte a byte do cache de OUTRA instancia nunca e removida."""
    cache_env(monkeypatch, tmp_path)
    path_a = stamped(INSTANCE_A)
    path_b = stamped(INSTANCE_B)
    make_cache(path_b, [MARK_MEMORY] * 3, [MARK_MESSAGE], instance=INSTANCE_B)
    shutil.copyfile(path_b, path_a)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    # Nem a copia nem o original sao tocados.
    assert rows(path_a, "history") == 3
    assert rows(path_b, "history") == 3


def test_erase_refuses_renamed_foreign_cache_at_the_instance_name(
    tmp_path, monkeypatch
):
    """Arquivo renomeado para o nome da instancia continua sendo de outra."""
    cache_env(monkeypatch, tmp_path)
    path_a = stamped(INSTANCE_A)
    path_b = stamped(INSTANCE_B)
    make_cache(path_b, [MARK_MEMORY] * 3, [MARK_MESSAGE], instance=INSTANCE_B)
    os.replace(path_b, path_a)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert rows(path_a, "history") == 3


def test_erase_refuses_symlink_and_shared_inode(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    # Symlink no nome carimbado: nunca e arquivo comum do alvo.
    real = tmp_path / "real_cache.db"
    make_cache(real, [MARK_MEMORY] * 2, [])
    cache_path = stamped(INSTANCE_A)
    os.symlink(str(real), cache_path)

    report = ehc.erase_instance_history_cache(INSTANCE_A)
    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert os.path.islink(cache_path)
    assert rows(real, "history") == 2

    # Inode compartilhado por dois nomes (hardlink): sem dono exclusivo.
    os.unlink(cache_path)
    own = stamped(INSTANCE_B)
    make_cache(own, [MARK_MEMORY] * 5, [], instance=INSTANCE_B)
    alias = tmp_path / "alias.db"
    os.link(own, alias)

    report = ehc.erase_instance_history_cache(INSTANCE_B)
    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    assert rows(own, "history") == 5
    assert rows(alias, "history") == 5


# ---------------------------------------------------------------------------
# Veredito de limpeza: inatividade comprovada + contagens novas zeradas
# ---------------------------------------------------------------------------


def test_unknown_unavailable_and_partial_reports_are_never_clean():
    base = {
        "state": "absent",
        "scope": ehc.SCOPE_RESOLVED,
        "deleted": True,
        "history_rows": 0,
        "messages_rows": 0,
        "inactivity": ehc.INACTIVITY_PROVEN,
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
        # Inatividade do SQLite nunca e presumida: sem prova nao ha limpeza.
        dict(base, inactivity=ehc.INACTIVITY_UNPROVEN),
        dict(base, inactivity=ehc.INACTIVITY_UNVERIFIABLE),
        dict(base, inactivity=None),
        {key: value for key, value in base.items() if key != "inactivity"},
        # Auxiliar presente e linha possivel fora do arquivo principal.
        dict(base, auxiliary=["-wal"]),
    ):
        assert ehc.history_cache_is_clean(broken) is False, broken
    assert ehc.history_cache_is_clean(None) is False
    assert ehc.history_cache_is_clean({"state": "absent"}) is False


# ---------------------------------------------------------------------------
# Exclusao por Relation: nunca inferida, nunca executada
# ---------------------------------------------------------------------------


def test_relation_scoped_erasure_never_infers_deletion(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)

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
    assert rows(cache_path, "history") == 2
    assert rows(cache_path, "messages") == 1


# ---------------------------------------------------------------------------
# Opt-in preservado e envelope text-free
# ---------------------------------------------------------------------------


def test_erase_preserves_the_opt_in_default_and_reports_runtime_mode(
    tmp_path, monkeypatch
):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE], instance=INSTANCE_A)

    assert history_per_instance_enabled() is False
    report = ehc.erase_instance_history_cache(INSTANCE_A)
    # O expurgo nao liga o runtime por instancia e reporta o modo REAL.
    assert history_per_instance_enabled() is False
    assert "MEM0_HISTORY_DB_PER_INSTANCE" not in os.environ
    assert report["runtime"] == vci.RUNTIME_SHARED_DEFAULT
    assert report["deleted"] is True
    assert ehc.history_cache_is_clean(report) is True


def test_erase_envelope_is_text_free(tmp_path, monkeypatch):
    """Text-free: conteudo de memoria/mensagem e identidade de participante
    fora do envelope — so codigos, contagens e o carimbo de escopo."""
    cache_env(monkeypatch, tmp_path)
    make_cache(stamped(INSTANCE_A), [MARK_MEMORY], [MARK_MESSAGE], instance=INSTANCE_A)

    reports = [
        ehc.erase_instance_history_cache(INSTANCE_A),
        ehc.erase_instance_history_cache(INSTANCE_B),
        ehc.erase_relation_history_cache("rel-1"),
    ]
    for report in reports:
        dump = json.dumps(report, ensure_ascii=False, sort_keys=True)
        for marker in (MARK_MEMORY, MARK_MESSAGE, "alice", "bob"):
            assert marker not in dump
