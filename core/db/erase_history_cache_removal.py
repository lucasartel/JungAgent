"""Captura e remocao VERIFICADA de nomes de arquivo, sem sobrescrita (M2).

Mecanica de nomes do expurgo do cache local do mem0
(``core/db/erase_history_cache.py``): remover EXATAMENTE o arquivo verificado,
ou recusa — nunca tocar em alheio, nunca sobrescrever destino.

- **reserva atomica do nome proprio** — ``O_CREAT|O_EXCL``: um destino que
  exista (ou surja no instante da reserva) nunca e sobrescrito; a reserva falha
  e outro nome e tentado, e o placeholder fica aberto para conferir que so a
  propria reserva foi substituida pelo ``rename``;
- **captura do nome** — ``rename`` sobre o placeholder reservado + conferencia
  da IDENTIDADE do arquivo capturado contra o ``lstat`` verificado no preflight,
  ANTES do ``unlink``: substituicao do caminho responde ``refused``;
- **restauracao sem sobrescrita** — link duro (atomico, recusado com destino
  ocupado) + remocao do nome proprio: o arquivo que surgiu no caminho entre
  verificacao e operacao permanece intacto e o capturado fica no nome proprio
  (nada e perdido nem substituido, inclusive na restauracao);
- **falhas observaveis** — desfechos ``removed``/``refused``/``failed`` com o
  TIPO da excecao; nada e silenciado (``except Exception: pass`` proibido).

Limites declarados: o ``unlink`` final e por nome e a janela residual POSIX
entre a conferencia de identidade e o unlink nao e eliminavel — toda
substituicao ANTES da conferencia e detectada e recusada; e a troca do proprio
placeholder reservado por um adversario ATIVO no intervalo e detectada depois
do ``rename`` (placeholder ainda com nomes), nao antes.
"""
from __future__ import annotations

import logging
import os
import secrets
import stat
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Desfechos da remocao do arquivo verificado.
_REMOVED = "removed"
_REFUSED = "refused"
_FAILED = "failed"


def _reserve_staged(path: str) -> Tuple[str, int]:
    """Reserva um nome proprio para capturar o arquivo, SEM sobrescrever destino.

    ``O_CREAT|O_EXCL`` e atomico: um destino que exista — ou surja no instante
    da reserva — nunca e sobrescrito (a reserva falha e outro nome e tentado).
    O descritor do placeholder fica aberto: so a reserva FEITA AQUI pode ter
    sido substituida pelo arquivo capturado (conferido depois do ``rename``).
    """
    for _ in range(16):
        staged = f"{path}.erase-{secrets.token_hex(8)}"
        try:
            fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        return staged, fd
    raise OSError("staged name unavailable")


def _restore(staged: str, path: str) -> None:
    """Devolve o arquivo ao caminho quando a remocao nao aconteceu.

    A devolucao e link duro + remocao do nome proprio: a criacao do link e
    atomica e RECUSA destino ocupado (``FileExistsError``) — um arquivo que
    surgiu no caminho entre verificacao e operacao nunca e sobrescrito; nesse
    caso o arquivo capturado permanece no nome proprio e nada e perdido. A
    falha e logada com o tipo da excecao — sem ``except Exception: pass``.
    """
    try:
        os.link(staged, path)
    except Exception as exc:
        logger.warning(
            "erase_history_cache: falha ao restaurar arquivo error_type=%s",
            type(exc).__name__,
        )
        return
    try:
        os.unlink(staged)
    except Exception as exc:
        logger.warning(
            "erase_history_cache: falha ao remover nome proprio error_type=%s",
            type(exc).__name__,
        )


def _remove_verified_file(path: str, expected: os.stat_result) -> Tuple[str, Optional[str]]:
    """Remove EXATAMENTE o arquivo verificado — ou recusa, sem tocar em alheio.

    O nome e capturado por ``rename`` sobre um nome proprio RESERVADO com
    ``O_EXCL`` — a reserva nunca sobrescreve destino, e o ``rename`` so
    substitui o proprio placeholder reservado. O arquivo capturado e conferido
    contra a identidade verificada no preflight ANTES do ``unlink``: identidade
    diferente (substituicao do caminho) responde ``refused`` e o arquivo
    capturado e devolvido ao caminho sem sobrescrever quem chegou la. A reserva
    precisa ter sido consumida pelo proprio ``rename`` (placeholder sem nomes):
    nome tomado por terceiro no intervalo responde ``refused``. Desfechos:
    ``removed``, ``refused`` (identidade/reserva nao conferem) ou ``failed`` com
    o tipo da excecao.
    """
    try:
        staged, reserved = _reserve_staged(path)
    except Exception as exc:
        logger.warning(
            "erase_history_cache: falha ao reservar nome proprio error_type=%s",
            type(exc).__name__,
        )
        return _FAILED, type(exc).__name__
    captured = False
    try:
        os.rename(path, staged)
        captured = True
        if os.fstat(reserved).st_nlink != 0:
            # O nome reservado nao foi o substituido: terceiro tomou o nome e
            # nada aqui e comprovadamente o arquivo verificado.
            _restore(staged, path)
            return _REFUSED, None
        info = os.lstat(staged)
        if not (
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and (info.st_dev, info.st_ino) == (expected.st_dev, expected.st_ino)
        ):
            _restore(staged, path)
            return _REFUSED, None
        os.unlink(staged)
    except Exception as exc:
        logger.warning(
            "erase_history_cache: falha ao remover cache error_type=%s",
            type(exc).__name__,
        )
        if captured:
            _restore(staged, path)
        return _FAILED, type(exc).__name__
    finally:
        os.close(reserved)
    return _REMOVED, None
