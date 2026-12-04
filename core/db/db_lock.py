"""Guarda de concorrencia do banco: o `_lock` do manager, reentrante por thread.

Mesmo contrato dos mixins (`core/db/knowledge_questions._db_lock`): usa o
`_lock` do manager quando existe e participa dele sem trava quando nao ha.
Reentrante por thread — uma secao que ja esta sob a guarda entra na mesma
guarda sem re-adquirir (o `_lock` dos fixtures de teste e um
`threading.Lock` simples; em producao e `RLock`,
`core/database.py`).

Garantia (M2, item 3): quem escreve o bloqueio
(`core/db/derived_correction_records`) e quem le o material
(`engines/interiority_context`, `engines/interiority_elaborate`) compartilham
a MESMA guarda — o leitor nunca enxerga a derivacao nova no meio da transacao
que grava ela e o bloqueio (a janela entre gravar e capturar nao existe para
leitura concorrente).
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import local
from typing import Any, Iterator

_local = local()


@contextmanager
def db_lock(db: Any) -> Iterator[None]:
    """Guarda o `_lock` do db; secoes internas da mesma thread participam."""
    lock = getattr(db, "_lock", None)
    if lock is None:
        yield
        return
    if getattr(_local, "held", None) is lock:
        # Ja detido nesta thread: a secao interna faz parte da mesma guarda
        # (nunca re-adquire — `_lock` pode ser um Lock simples).
        yield
        return
    with lock:
        previous = getattr(_local, "held", None)
        _local.held = lock
        try:
            yield
        finally:
            _local.held = previous
