"""Guarda de concorrencia do banco: UMA guarda por banco, reentrante por thread
e EXCLUSIVA ENTRE PROCESSOS via transacao SQLite.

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
diferente mesmo.

Exclusao UNICA para todos os caminhos (revisao M2, ponto 2): a guarda
registrada vira o proprio `db._lock` de cada objeto do banco. Operacoes
existentes que usam `self._lock` diretamente (`core/database.py`,
`relations`, `users`, ...) e secoes `db_lock` passam a disputar o MESMO
`RLock` — sem isso, no segundo objeto a guarda registrada era diferente do
seu `_lock` e um `commit()` sob `self._lock` confirmava, no meio da janela,
a transacao protegida pela guarda registrada. A guarda e sempre `RLock`:
aquisicoes mistas (`_lock` direto aninhado em `db_lock`, ou o inverso) na
mesma thread nao se travam.

Exclusao TAMBEM ENTRE PROCESSOS (revisao M2, ponto 3): um `RLock` em memoria
so existe dentro de um processo — com dois processos sobre o mesmo SQLite,
uma leitura podia obter a lista de bloqueios, outro processo confirmar uma
correcao e a primeira buscar conteudo com a lista antiga (o mesmo entre a
verificacao da fonte e a gravacao da elaboracao). A secao `db_lock` segura
`BEGIN IMMEDIATE` aberto numa conexao dedicada a um banco de guarda SQLite ao
lado do arquivo real (`<arquivo>.guard`) ate o fim da secao: o lock de escrita
do SQLite e por arquivo, vale entre processos e o proprio kernel o libera se o
processo morrer (nunca trava morto). O banco real nao e tocado pela guarda:
nenhuma transacao dele nasce nem morre por causa dela. Sem arquivo
identificado (banco so em memoria, URI `file:`), nao ha o que compartilhar
entre processos e a guarda in-process basta.

Falha da guarda e observavel: esgotada a espera, a excecao do SQLite propaga
— a secao nunca roda sem exclusao.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from threading import Lock, RLock, local
from itertools import count
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

_local = local()

# Guarda unica por banco (arquivo), compartilhada por todos os objetos e
# conexoes que apontam para ele.
_registry: Dict[str, Any] = {}
_registry_lock = Lock()

# Mutex entre processos por banco: um banco de guarda SQLite ao lado do
# arquivo real; a secao segura `BEGIN IMMEDIATE` nele (mesma espera/busy do
# banco real em producao, `core/database.py`).
_GUARD_SUFFIX = ".guard"
_GUARD_TIMEOUT_S = 30.0
_GUARD_RETRY_SLEEP_S = 0.02
_process_registry: Dict[str, "_ProcessGuard"] = {}
_savepoint_ids = count(1)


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


def guard_for(db: Any) -> Optional[Any]:
    """Guarda compartilhada do banco; unifica `db._lock` com ela.

    Por banco: um `RLock` registrado para o arquivo e atribuido como
    `_lock` de cada objeto que aponta para ele (a exclusao dos caminhos
    `self._lock` diretos e a mesma das secoes `db_lock`). Sem identidade de
    banco (sem `conn` ou banco so em memoria), a guarda e a do proprio
    objeto.
    """
    key = _database_key(db)
    if key is None:
        return getattr(db, "_lock", None)
    with _registry_lock:
        lock = _registry.get(key)
        if lock is None:
            lock = RLock()
            _registry[key] = lock
    if getattr(db, "_lock", None) is not lock:
        try:
            db._lock = lock
        except Exception:
            pass
    return lock


class _ProcessGuard:
    """Mutex entre processos por banco, baseado em transacao SQLite.

    A secao inteira roda segurando `BEGIN IMMEDIATE` numa conexao DEDICADA ao
    banco de guarda: a exclusao vem do lock de escrita do proprio SQLite, vale
    entre processos e threads e e liberada pelo `COMMIT` do fim da secao (ou
    pelo kernel, se o processo morrer). O banco real nao participa — nenhuma
    transacao dele e iniciada, confirmada ou desfeita pela guarda.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: Optional[sqlite3.Connection] = None
        self._pid: Optional[int] = None

    def _connection(self) -> sqlite3.Connection:
        # Conexao por processo: apos `fork` a herdada nao serve (locks do
        # POSIX nao atravessam fork) — o pid trocado recria a conexao.
        pid = os.getpid()
        if self._conn is not None and self._pid == pid:
            return self._conn
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                logger.exception(
                    "db_lock: falha ao fechar guarda herdada de %s", self.path
                )
            self._conn = None
        conn = sqlite3.connect(
            self.path, timeout=_GUARD_TIMEOUT_S, check_same_thread=False
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS guard (id INTEGER PRIMARY KEY, holder TEXT)"
        )
        conn.execute("INSERT OR IGNORE INTO guard (id, holder) VALUES (1, '')")
        conn.commit()
        self._conn = conn
        self._pid = pid
        return conn

    def acquire(self) -> None:
        """Reserva a guarda do banco para o processo ate `release()`.

        `BEGIN IMMEDIATE` e o mutex: com outro processo na secao, o SQLite
        responde `database is locked` e a retentativa espera a janela fechar.
        Esgotada a espera, a excecao propaga — a secao nunca roda sem exclusao.
        """
        conn = self._connection()
        deadline = time.monotonic() + _GUARD_TIMEOUT_S
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError:
                if conn.in_transaction or time.monotonic() >= deadline:
                    raise
                time.sleep(_GUARD_RETRY_SLEEP_S)

    def release(self) -> None:
        """Libera a guarda; falha de `COMMIT` nao deixa transacao pendurada."""
        conn = self._conn
        if conn is None:
            return
        try:
            conn.execute("COMMIT")
        except sqlite3.Error:
            logger.exception("db_lock: falha ao liberar a guarda de %s", self.path)
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                logger.exception(
                    "db_lock: falha ao desfazer a guarda de %s", self.path
                )


def _process_guard(db: Any) -> Optional[_ProcessGuard]:
    """Mutex entre processos do banco; None quando nao ha arquivo compartilhavel.

    Identidade igual a `guard_for` (`PRAGMA database_list`): URI `file:` e
    banco so em memoria nao tem arquivo comum a dois processos — cada processo
    e um banco diferente e a guarda in-process basta.
    """
    key = _database_key(db)
    if key is None or key.startswith("file:"):
        return None
    with _registry_lock:
        guard = _process_registry.get(key)
        if guard is None:
            guard = _ProcessGuard(key + _GUARD_SUFFIX)
            _process_registry[key] = guard
    return guard


@contextmanager
def db_lock(db: Any) -> Iterator[None]:
    """Guarda a secao na guarda do banco; secoes internas da mesma thread participam.

    Alem da exclusao por thread (o `RLock` do banco), a secao segura a guarda
    ENTRE PROCESSOS (`_ProcessGuard`): com dois processos sobre o mesmo
    arquivo, a confirmacao de uma correcao em outro processo nao cai entre a
    lista de bloqueios e a busca de conteudo (`engines/interiority_context`),
    nem entre a verificacao da fonte e a gravacao da elaboracao
    (`engines/interiority_elaborate`) — a secao inteira descreve um unico
    estado do banco para todos os processos.
    """
    lock = guard_for(db)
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
    process = _process_guard(db)
    with lock:
        if process is not None:
            process.acquire()
        held.append(lock)
        try:
            yield
        finally:
            held.pop()
            if process is not None:
                process.release()


def _in_transaction(db: Any) -> bool:
    """`True` quando a conexao do banco ja esta em transacao (ou nao diz)."""
    return bool(getattr(db.conn, "in_transaction", False))


@contextmanager
def db_write(db: Any) -> Iterator[bool]:
    """Seccao de ESCRITA completa sob a guarda, sem confirmar transacao alheia.

    Da primeira escrita ao termino (`commit`/`rollback`) sob `db_lock` — o
    mesmo criterio do fechamento da elaboracao
    (`core/db/interiority_elaborations.finalize_elaboration`). O `commit` de
    uma operacao nunca cai no meio da transacao de outra operacao na MESMA
    conexao: ele ESPERA a guarda. E o que fecha o risco do dreno da fila e do
    indice (`core/db/processing_queue`, `core/db/knowledge_unit_index`), que o
    agendador roda em OUTRA thread sobre `bot_state.db`: sem a guarda, o
    `commit` do dreno confirmava um fechamento de elaboracao pela metade.

    `yield` entrega `owned`: `True` quando a conexao entrou SEM transacao
    aberta — a transacao que a escrita abrir e DESTA operacao, e so ela e
    confirmada (ou desfeita em excecao) no fim da secao. Com transacao ja
    aberta na conexao (chamador que transaciona), a escrita entra na transacao
    de quem transaciona e NADA e confirmado aqui: um `commit()` daqui
    confirmaria a transacao de quem transaciona — o mesmo criterio do
    `ensure_schema` do ledger (`core/db/derived_corrections`).
    Se ja existe transacao do chamador, cada escrita fica isolada em um
    SAVEPOINT. Assim uma falha desfaz apenas o trabalho local e o sucesso
    libera as alteracoes para a transacao externa sem confirma-la.
    """
    with db_lock(db):
        owned = not _in_transaction(db)
        savepoint = None
        if owned:
            # Establish ownership before yielding. Otherwise a nested db_write
            # entered before the first INSERT also sees an idle connection and
            # may commit the outer operation's first write prematurely.
            db.conn.execute("BEGIN IMMEDIATE")
        else:
            savepoint = f"db_write_{next(_savepoint_ids)}"
            db.conn.execute(f"SAVEPOINT {savepoint}")
        try:
            yield owned
        except BaseException:
            if savepoint is not None:
                db.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                db.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            elif owned and _in_transaction(db):
                db.conn.rollback()
            raise
        if savepoint is not None:
            db.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        elif owned and _in_transaction(db):
            db.conn.commit()
