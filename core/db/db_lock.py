"""Guarda de concorrencia do banco: UMA guarda por banco, reentrante por thread.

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

A guarda e do BANCO, nao do objeto `db` (revisao M2): objetos e conexoes
independentes sobre o mesmo arquivo resolvem para a MESMA guarda. Sem isso,
uma leitura numa conexao le a lista de bloqueios, outra conexao confirma uma
correcao e a primeira continua a buscar conteudo com a lista antiga. A
identidade do banco e o arquivo (`PRAGMA database_list`); sem arquivo (banco
so em memoria), a guarda e a do proprio objeto — cada conexao e um banco
diferente mesmo. O primeiro objeto do banco registra o proprio `_lock` como
guarda dele: os usos diretos de `db._lock` continuam excluidos das secoes
aqui protegidas.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from threading import Lock, RLock, local
from typing import Any, Dict, Iterator, List, Optional

_local = local()

# Guarda unica por banco (arquivo), compartilhada por todos os objetos e
# conexoes que apontam para ele.
_registry: Dict[str, Any] = {}
_registry_lock = Lock()


def _database_key(db: Any) -> Optional[str]:
    """Identidade do banco por tras do objeto; None quando nao ha arquivo."""
    conn = getattr(db, "conn", None)
    if conn is None:
        return None
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except Exception:
        return None
    for row in rows:
        try:
            name, file = row[1], row[2]
        except (IndexError, KeyError, TypeError):
            return None
        if str(name) == "main":
            if not file:
                return None
            file = str(file)
            return file if file.startswith("file:") else os.path.realpath(file)
    return None


def _guard_for(db: Any) -> Optional[Any]:
    """Guarda compartilhada do banco; `db._lock` quando nao ha identidade."""
    key = _database_key(db)
    if key is None:
        return getattr(db, "_lock", None)
    with _registry_lock:
        lock = _registry.get(key)
        if lock is None:
            lock = getattr(db, "_lock", None) or RLock()
            _registry[key] = lock
        return lock


@contextmanager
def db_lock(db: Any) -> Iterator[None]:
    """Guarda a secao na guarda do banco; secoes internas da mesma thread participam."""
    lock = _guard_for(db)
    if lock is None:
        yield
        return
    held: List[Any] = getattr(_local, "held", None)
    if held is None:
        held = []
        _local.held = held
    if any(item is lock for item in held):
        # Ja detido nesta thread: a secao interna faz parte da mesma guarda
        # (nunca re-adquire — `_lock` pode ser um Lock simples).
        yield
        return
    with lock:
        held.append(lock)
        try:
            yield
        finally:
            held.pop()
