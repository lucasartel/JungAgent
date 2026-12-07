"""M2 — exclusao do cache local do mem0: corridas de nome, falhas e recriacao.

Complementa ``tests/test_m2_history_cache_erase.py`` (contrato de escopo e
relatorio) e ``tests/test_m2_history_cache_erase_quiescence.py`` (inatividade
do SQLite). Garantias pinadas AQUI:

- substituicao do arquivo entre o preflight e a remocao e detectada: nada
  alheio e removido e o arquivo trocado e restaurado no caminho;
- nomes de destino nunca sao sobrescritos: a captura usa nome proprio
  reservado com ``O_EXCL`` (reserva atomica) e a restauracao usa link duro
  (atomico e recusado com destino ocupado) — um arquivo que surgiu entre
  verificacao e operacao permanece intacto, inclusive na restauracao;
- nome proprio tomado por terceiro no intervalo responde recusa e o arquivo da
  instancia volta ao caminho;
- falha de reserva/remocao responde ``unavailable`` observavel e restaura o
  arquivo; recriacao apos a remocao entra na contagem NOVA e nunca vira
  limpeza comprovada;
- contagem de preflight ilegivel nunca e convertida em zero (vai ``None``).

Offline: SQLite temporario em diretorio proprio, sem mem0, Qdrant, rede ou
producao.
"""
import os
import secrets

from tests.m2_history_cache_erase_support import (  # noqa: E402
    INSTANCE_A,
    MARK_MEMORY,
    MARK_MESSAGE,
    cache_env,
    make_cache,
    rows,
    stamped,
)

from core.db import erase_history_cache as ehc  # noqa: E402
from core.db import vector_cache_inventory as vci  # noqa: E402
from mem0_memory_adapter import history_cache_attest  # noqa: E402


# ---------------------------------------------------------------------------
# Substituicao de arquivo, falhas e recriacao: nunca limpeza comprovada
# ---------------------------------------------------------------------------


def test_substitution_before_removal_is_refused_and_the_swapped_file_survives(
    tmp_path, monkeypatch
):
    """Troca do arquivo entre o preflight e a remocao nunca apaga o alheio.

    A remocao captura o nome para um nome proprio e confere a IDENTIDADE do
    arquivo capturado antes do unlink: com o caminho ja trocado, a identidade
    nao bate, a remocao e recusada e o arquivo trocado e restaurado no caminho.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    replacement = tmp_path / "foreign_cache.db"
    make_cache(replacement, [MARK_MEMORY] * 9, [])

    real_snapshot = vci._pinned_cache_snapshot
    swapped = {"done": False}

    def swap_then_snapshot(fd, instance):
        result = real_snapshot(fd, instance)
        if not swapped["done"]:
            swapped["done"] = True
            os.replace(str(replacement), cache_path)
        return result

    monkeypatch.setattr(vci, "_pinned_cache_snapshot", swap_then_snapshot)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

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
    assert rows(cache_path, "history") == 9


def test_removal_failure_is_unavailable_never_clean_and_restores_the_file(
    tmp_path, monkeypatch
):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)

    real_unlink = os.unlink
    failed = {"done": False}

    def failing_unlink(target, *args, **kwargs):
        if ".erase-" in str(target) and not failed["done"]:
            failed["done"] = True
            raise OSError("remocao recusada pelo sistema de arquivos")
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", failing_unlink)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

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
    assert rows(cache_path, "history") == 2
    assert rows(cache_path, "messages") == 1


def test_recreation_after_removal_is_reported_and_never_clean(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)

    real_unlink = os.unlink
    recreated = {"done": False}

    def unlink_then_recreate(target, *args, **kwargs):
        result = real_unlink(target, *args, **kwargs)
        if ".erase-" in str(target) and not recreated["done"]:
            recreated["done"] = True
            make_cache(cache_path, [MARK_MEMORY], [MARK_MESSAGE], instance=INSTANCE_A)
        return result

    monkeypatch.setattr(os, "unlink", unlink_then_recreate)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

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
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    assert history_cache_attest(cache_path, INSTANCE_A) == {"state": "attested"}

    report = ehc.erase_instance_history_cache(INSTANCE_A)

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


# ---------------------------------------------------------------------------
# Nomes de destino nunca sobrescritos: reserva O_EXCL e restauracao por link
# ---------------------------------------------------------------------------


def test_staged_name_already_taken_is_never_overwritten(tmp_path, monkeypatch):
    """Nome proprio ocupado (antes ou no instante da reserva) nao e sobrescrito.

    A reserva e atomica (``O_CREAT|O_EXCL``): com o nome sorteado ocupado, a
    reserva falha e outro nome e usado — o arquivo alheio segue la, byte a
    byte, e a remocao do arquivo proprio acontece do mesmo jeito.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    taken = f"{cache_path}.erase-{'a' * 16}"
    with open(taken, "w") as handle:
        handle.write("ALHEIO_NO_NOME_PROPRIO")
    real_token = secrets.token_hex
    pending = ["a" * 16]

    def fake_token(nbytes):
        return pending.pop(0) if pending else real_token(nbytes)

    monkeypatch.setattr(secrets, "token_hex", fake_token)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["deleted"] is True
    assert ehc.history_cache_is_clean(report) is True
    assert not os.path.lexists(cache_path)
    with open(taken) as handle:
        assert handle.read() == "ALHEIO_NO_NOME_PROPRIO"


def test_restore_never_overwrites_a_destination_that_appears_in_the_window(
    tmp_path, monkeypatch
):
    """Restauracao: destino que surge na janela nunca e sobrescrito.

    A devolucao e link duro (atomico, recusado com destino ocupado): o alheio
    que chega ao caminho permanece intacto e o arquivo capturado fica no nome
    proprio — nada e perdido nem substituido.
    """
    path = tmp_path / "cache.db"
    staged = tmp_path / "cache.db.erase-bbbb"
    with open(staged, "w") as handle:
        handle.write("ARQUIVO_CAPTURADO")
    real_link = os.link
    appeared = {"done": False}

    def racing_link(src, dst, *args, **kwargs):
        if not appeared["done"]:
            appeared["done"] = True
            with open(dst, "w") as handle:
                handle.write("ALHEIO_CHEGOU_DEPOIS")
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", racing_link)

    ehc._restore(str(staged), str(path))

    assert appeared["done"] is True
    with open(path) as handle:
        assert handle.read() == "ALHEIO_CHEGOU_DEPOIS"
    with open(staged) as handle:
        assert handle.read() == "ARQUIVO_CAPTURADO"


def test_restore_keeps_the_captured_file_when_the_destination_is_occupied(
    tmp_path
):
    path = tmp_path / "cache.db"
    staged = tmp_path / "cache.db.erase-cccc"
    with open(path, "w") as handle:
        handle.write("ALHEIO_JA_ESTAVA_LA")
    with open(staged, "w") as handle:
        handle.write("ARQUIVO_CAPTURADO")

    ehc._restore(str(staged), str(path))

    with open(path) as handle:
        assert handle.read() == "ALHEIO_JA_ESTAVA_LA"
    with open(staged) as handle:
        assert handle.read() == "ARQUIVO_CAPTURADO"


def test_reservation_failure_is_unavailable_and_never_clean(tmp_path, monkeypatch):
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    real_open = os.open

    def failing_open(target, *args, **kwargs):
        if ".erase-" in str(target):
            raise OSError("nome proprio indisponivel")
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(os, "open", failing_open)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert report["state"] == "unavailable"
    assert report["deleted"] is False
    assert report["error"] == "OSError"
    assert report["history_rows"] is None
    assert report["messages_rows"] is None
    assert ehc.history_cache_is_clean(report) is False
    # Nada foi tocado: o arquivo da instancia segue com as linhas.
    assert rows(cache_path, "history") == 2


def test_staged_name_taken_over_is_refused_and_the_cache_is_restored(
    tmp_path, monkeypatch
):
    """Nome proprio tomado por terceiro no intervalo: recusa e nada e perdido.

    A reserva precisa ter sido consumida pelo proprio ``rename`` (placeholder
    sem nomes). Tomada por terceiro, o que foi capturado nao e comprovadamente
    o arquivo verificado: a remocao e recusada e o arquivo da instancia volta
    ao caminho.
    """
    cache_env(monkeypatch, tmp_path)
    cache_path = stamped(INSTANCE_A)
    make_cache(cache_path, [MARK_MEMORY] * 2, [MARK_MESSAGE], instance=INSTANCE_A)
    real_rename = os.rename
    taken_over = {"done": False}

    def interfering_rename(src, dst, *args, **kwargs):
        if not taken_over["done"]:
            taken_over["done"] = True
            # Terceiro toma o nome reservado: placeholder sai, alheio entra.
            real_rename(dst, f"{dst}.aside")
            with open(dst, "w") as handle:
                handle.write("ALHEIO_TOMOU_O_NOME")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", interfering_rename)

    report = ehc.erase_instance_history_cache(INSTANCE_A)

    assert taken_over["done"] is True
    assert report["state"] == "unknown"
    assert report["scope"] == ehc.SCOPE_ORIGIN_UNVERIFIABLE
    assert report["deleted"] is False
    assert ehc.history_cache_is_clean(report) is False
    # O arquivo da instancia foi restaurado no caminho: nada foi perdido.
    assert rows(cache_path, "history") == 2
    assert rows(cache_path, "messages") == 1
