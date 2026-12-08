"""M2 — exclusao do cache local do mem0: inatividade COMPROVADA do SQLite.

Complementa ``tests/test_m2_history_cache_erase.py`` (contrato de escopo e
relatorio) e ``tests/test_m2_history_cache_erase_races.py`` (corridas de nome).
Garantias pinadas AQUI — a ausencia do arquivo PRINCIPAL nunca comprova limpeza
de um SQLite em uso (o WAL guarda linhas commitadas e a conexao aberta segue
lendo o inode removido):

- conexao ativa bloqueia a remocao: nada e removido e as linhas seguem
  legiveis;
- WAL com conexao aberta e arquivo principal ausente responde estado incerto
  (``unknown``, sem contagens), nunca ``absent``/limpeza comprovada;
- arquivo auxiliar (``-wal``/``-shm``/``-journal``) presente impede a limpeza
  comprovada e entra no relatorio por suffixo (nunca por caminho): auxiliar
  COM CONTEUDO ou fora do formato removivel bloqueia a operacao e nada e
  apagado por inferencia; so o que nao pode guardar linhas (``-shm`` e
  ``-wal``/``-journal`` vazios) e removido junto, com identidade conferida;
- auxiliar que aparece DEPOIS da remocao derruba a prova final: resultado
  incerto, nunca limpeza comprovada;
- inatividade sem prova possivel (varredura de descritores indisponivel)
  responde recusa fail-closed, nunca limpeza;
- WAL em repouso (fechamento limpo, sem auxiliares) e limpo normalmente — o
  exigido e a PROVA de inatividade, nao a recusa de todo SQLite em WAL.

Offline: SQLite temporario em diretorio proprio, sem mem0, Qdrant, rede ou
producao.
"""
import os
import sqlite3

from tests.m2_history_cache_erase_support import (  # noqa: E402
    INSTANCE_A,
    MARK_MEMORY,
    MARK_MESSAGE,
    cache_env,
    make_cache,
    make_cache_wal,
    rows,
    stamped,
)

from core.db import erase_history_cache as ehc  # noqa: E402


# ---------------------------------------------------------------------------
# Conexao ativa e WAL: ausencia do nome principal nunca e limpeza
# ---------------------------------------------------------------------------


def test_active_connection_blocks_erasure_and_rows_remain_readable(
    tmp_path, monkeypatch
):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    conn = sqlite3.connect(str(cache_path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 2

        report = ehc.erase_instance_history_cache(INSTANCE_A)

        assert report["state"] == "unknown"
        assert report["deleted"] is False
        assert report["history_rows"] is None
        assert report["messages_rows"] is None
        assert report["inactivity"] == ehc.INACTIVITY_UNPROVEN
        assert report["auxiliary"] == []
        assert report["reason"] == ehc.REASON_CACHE_IN_USE
        assert ehc.history_cache_is_clean(report) is False
        # Nada foi removido: a conexao aberta segue lendo as mesmas linhas.
        assert conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 2
    finally:
        conn.close()
    assert rows(cache_path, "history") == 2


def test_wal_connection_keeps_rows_readable_after_the_main_file_is_gone(
    tmp_path, monkeypatch
):
    """Reproducao da revisao: WAL + conexao aberta + arquivo principal ausente.

    A funcao jamais pode responder ``absent``/limpeza comprovada enquanto o
    ``-wal`` permanece e a conexao ainda le as linhas — a resposta honesta e
    estado incerto, sem contagens atribuidas.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    conn = make_cache_wal(
        cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A
    )
    os.unlink(str(cache_path))
    assert os.path.lexists(f"{cache_path}-wal")

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert report["inactivity"] == ehc.INACTIVITY_UNPROVEN
    assert report["auxiliary"] == ["-wal", "-shm"]
    assert report["reason"] == ehc.REASON_CACHE_IN_USE
    assert ehc.history_cache_is_clean(report) is False
    # As linhas seguem legiveis pela conexao aberta: nada foi limpo.
    try:
        assert conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 2
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Arquivos auxiliares: presentes impedem, ausentes provam
# ---------------------------------------------------------------------------


def test_stale_auxiliary_file_refuses_and_keeps_cache_and_sidecar(
    tmp_path, monkeypatch
):
    """Auxiliar parado (sem conexao) tambem impede: pode guardar linhas.

    Sem como comprovar inatividade, a operacao e recusada e NADA e removido —
    nem o cache, nem o auxiliar.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    sidecar = f"{cache_path}-wal"
    with open(sidecar, "w") as handle:
        handle.write("WAL_STALE")

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert report["inactivity"] == ehc.INACTIVITY_UNPROVEN
    assert report["auxiliary"] == ["-wal"]
    # Auxiliar COM CONTEUDO guarda linhas fora do arquivo principal e sem
    # proveniencia comprovavel: bloqueia com motivo proprio, nunca e apagado
    # por inferencia.
    assert report["reason"] == ehc.REASON_AUXILIARY_UNSAFE
    assert ehc.history_cache_is_clean(report) is False
    # O auxiliar segue intacto ANTES de qualquer leitura de conferencia: o
    # proprio fechamento do SQLite (``rows`` abaixo) leva um ``-wal`` parado
    # junto, entao a ordem das conferencias importa.
    with open(sidecar) as handle:
        assert handle.read() == "WAL_STALE"
    assert rows(cache_path, "history") == 2


def test_auxiliary_out_of_format_is_refused_and_nothing_is_touched(
    tmp_path, monkeypatch
):
    """Auxiliar fora do formato removivel bloqueia — nunca e tocado.

    Symlink (nunca seguido), diretorio ou inode compartilhado no nome do
    auxiliar tornam o tratamento inseguro: a operacao inteira e recusada e nem
    o cache nem o auxiliar — nem o alvo do link — sao tocados.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    with open(cache_path, "rb") as handle:
        cache_bytes = handle.read()
    foreign = tmp_path / "foreign_target.bin"
    with open(foreign, "w") as handle:
        handle.write("ALHEIO_NAO_SEGUIDO")
    os.symlink(str(foreign), f"{cache_path}-wal")

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["scope"] == ehc.REASON_AUXILIARY_UNSAFE
    assert report["reason"] == ehc.REASON_AUXILIARY_UNSAFE
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert report["auxiliary"] == ["-wal"]
    assert ehc.history_cache_is_clean(report) is False
    # Nada tocado: o cache segue byte a byte, o link nao foi seguido nem
    # removido e o alvo do link esta intacto.
    with open(cache_path, "rb") as handle:
        assert handle.read() == cache_bytes
    assert os.path.islink(f"{cache_path}-wal")
    with open(foreign) as handle:
        assert handle.read() == "ALHEIO_NAO_SEGUIDO"


def test_absent_main_file_with_stale_auxiliary_is_uncertain_never_clean(
    tmp_path, monkeypatch
):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    os.unlink(str(cache_path))
    with open(f"{cache_path}-wal", "w") as handle:
        handle.write("WAL_STALE")

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["deleted"] is False
    # Contagem NUNCA atribuida: as linhas podem estar no auxiliar.
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert report["preflight"] == {
        "state": "unknown",
        "history_rows": None,
        "messages_rows": None,
    }
    assert report["inactivity"] == ehc.INACTIVITY_UNPROVEN
    assert report["auxiliary"] == ["-wal"]
    assert ehc.history_cache_is_clean(report) is False


def test_auxiliary_appearing_after_removal_is_uncertain_never_clean(
    tmp_path, monkeypatch
):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)

    real_unlink = os.unlink
    dropped = {"done": False}

    def unlink_then_leave_wal(target, *args, **kwargs):
        result = real_unlink(target, *args, **kwargs)
        if ".erase-" in str(target) and not dropped["done"]:
            dropped["done"] = True
            with open(f"{cache_path}-wal", "w") as handle:
                handle.write("WAL_APARECEU")
        return result

    monkeypatch.setattr(os, "unlink", unlink_then_leave_wal)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert dropped["done"] is True
    assert report["deleted"] is True
    # A remocao aconteceu, mas o auxiliar surgiu junto: resultado INCERTO —
    # nunca limpeza comprovada e nunca contagem zero atribuida.
    assert report["state"] == "unknown"
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert report["inactivity"] == ehc.INACTIVITY_UNPROVEN
    assert report["auxiliary"] == ["-wal"]
    assert report["reason"] == ehc.REASON_CACHE_IN_USE
    assert ehc.history_cache_is_clean(report) is False


def test_quiescent_wal_cache_is_erased_and_proven_clean(tmp_path, monkeypatch):
    """WAL em repouso e alvo normal: o exigido e a PROVA, nao a recusa.

    Fechamento limpo da ultima conexao leva ``-wal``/``-shm`` junto; sem
    auxiliares e sem descritores abertos a inatividade fica comprovada e a
    limpeza e verificada pela ausencia nova.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    conn = make_cache_wal(
        cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A
    )
    conn.close()
    assert not os.path.lexists(f"{cache_path}-wal")
    assert not os.path.lexists(f"{cache_path}-shm")

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["deleted"] is True
    assert report["state"] == "absent"
    assert report["history_rows"] == 0
    assert report["messages_rows"] == 0
    assert report["inactivity"] == ehc.INACTIVITY_PROVEN
    assert report["auxiliary"] == []
    assert ehc.history_cache_is_clean(report) is True


# ---------------------------------------------------------------------------
# Sem prova possivel: recusa fail-closed, nunca limpeza presumida
# ---------------------------------------------------------------------------


def test_unverifiable_inactivity_is_refused_never_clean(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    monkeypatch.setattr(ehc.quiescence, "_open_references", lambda *args, **kwargs: None)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unknown"
    assert report["deleted"] is False
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert report["inactivity"] == ehc.INACTIVITY_UNVERIFIABLE
    assert report["reason"] == ehc.REASON_INACTIVITY_UNVERIFIABLE
    assert ehc.history_cache_is_clean(report) is False
    assert rows(cache_path, "history") == 2
