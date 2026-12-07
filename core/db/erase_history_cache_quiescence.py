"""Prova verificavel de INATIVIDADE do SQLite para o expurgo do cache (M2).

Suporte da exclusao verificavel (``core/db/erase_history_cache.py``): um
SQLite em uso NAO e limpo pela ausencia do arquivo principal — o WAL guarda
linhas commitadas e uma conexao aberta continua lendo o inode removido. A
condicao exigida aqui e verificavel:

- **nenhum arquivo auxiliar** (``-journal``/``-wal``/``-shm``) presente junto ao
  banco — presente e evidencia de uso ativo ou de desligamento nao limpo, e as
  linhas podem estar nele;
- **nenhum descritor aberto** sobre o arquivo — varredura de ``/proc/<pid>/fd``
  (mesma familia de ``/proc/self/fd`` ja usada pela leitura pineada do
  inventario), incluindo o inode ja fora do diretorio (alvo ``(deleted)``).

Vereditos: ``proven`` (condicao comprovada), ``unproven`` (evidencia de uso ou
desligamento nao limpo) e ``unverifiable`` (sem como comprovar). Quem chama
exige ``proven`` antes de remover e na prova final; fora disso RECUSA a
operacao ou responde estado incerto — nunca limpeza comprovada.

Limites declarados: processos cujos descritores nao sao legiveis ficam fora da
varredura, renomear o arquivo para OUTRO caminho tira o inode do casamento por
nome, e sem ``/proc`` a varredura e impossivel (fail-closed, mesmo criterio de
``core/db/erase_fs``).
"""
from __future__ import annotations

import os
from typing import Optional, Tuple

# Veredito da condicao verificavel de inatividade e motivos ESTAVEIS de recusa.
INACTIVITY_PROVEN = "proven"
INACTIVITY_UNPROVEN = "unproven"
INACTIVITY_UNVERIFIABLE = "unverifiable"

REASON_CACHE_IN_USE = "cache_in_use"
REASON_INACTIVITY_UNVERIFIABLE = "cache_inactivity_unverifiable"
REASON_AUXILIARY_UNSAFE = "cache_auxiliary_unsafe"

# Arquivos auxiliares do SQLite junto ao banco: com algum deles presente, a
# ausencia do arquivo PRINCIPAL nao comprova limpeza.
_AUX_SUFFIXES = ("-journal", "-wal", "-shm")

_PROC_FD_ROOT = "/proc"


def _auxiliary_names(path: str) -> Tuple[str, ...]:
    """Suffixos dos arquivos auxiliares do SQLite que existem para este cache.

    So SUFFIXOS estaveis entram no relatorio — nunca caminhos. Um auxiliar
    presente e evidencia de uso ativo ou de desligamento nao limpo: as linhas
    podem estar nele e a limpeza nao e comprovavel pela ausencia do arquivo
    principal.
    """
    return tuple(
        suffix for suffix in _AUX_SUFFIXES if os.path.lexists(path + suffix)
    )


def _open_references(path: str, skip: Tuple[int, ...] = ()) -> Optional[bool]:
    """Ha descritores abertos sobre este arquivo? ``None`` quando nao ha prova.

    Descritor cujo alvo e o caminho — ou o caminho com ``(deleted)``, o inode ja
    fora do diretorio e ainda aberto — e a prova de que alguem ainda LE o
    arquivo mesmo depois de removido. So os descritores proprios de ``skip``
    (abertos de proposito por quem chama) nao contam.
    """
    if not os.path.isdir(_PROC_FD_ROOT):
        return None
    exact = os.path.abspath(path)
    ghost = exact + " (deleted)"
    own_pid = str(os.getpid())
    try:
        pids = [name for name in os.listdir(_PROC_FD_ROOT) if name.isdigit()]
    except OSError:
        return None
    for pid in pids:
        fd_dir = f"{_PROC_FD_ROOT}/{pid}/fd"
        try:
            names = os.listdir(fd_dir)
        except OSError:
            continue
        for name in names:
            if pid == own_pid and name.isdigit() and int(name) in skip:
                continue
            try:
                target = os.readlink(f"{fd_dir}/{name}")
            except OSError:
                continue
            if target in (exact, ghost):
                return True
    return False


def _inactivity_proof(
    path: str,
    skip: Tuple[int, ...] = (),
    count_auxiliary: bool = True,
) -> Tuple[str, Tuple[str, ...]]:
    """Condicao VERIFICAVEL de inatividade do SQLite neste caminho.

    Inatividade comprovada so com (a) nenhum arquivo auxiliar presente e
    (b) nenhum descritor aberto sobre o arquivo (varredura com prova). Fora
    disso o veredito e ``unproven`` (evidencia de uso ou desligamento nao
    limpo) ou ``unverifiable`` (sem como comprovar). Devolve tambem os suffixos
    auxiliares presentes, para o relatorio.

    ``count_auxiliary=False`` restringe o veredito ao USO (descritores): e o
    que o caminho de remocao exige antes de tratar ele mesmo os auxiliares
    removiveis — a prova FINAL sempre conta os auxiliares.
    """
    aux = _auxiliary_names(path)
    if aux and count_auxiliary:
        return INACTIVITY_UNPROVEN, aux
    refs = _open_references(path, skip=skip)
    if refs is None:
        return INACTIVITY_UNVERIFIABLE, aux
    if refs:
        return INACTIVITY_UNPROVEN, aux
    return INACTIVITY_PROVEN, aux


def _inactivity_reason(verdict: str) -> str:
    """Motivo ESTAVEL da recusa por inatividade nao comprovada."""
    return (
        REASON_INACTIVITY_UNVERIFIABLE
        if verdict == INACTIVITY_UNVERIFIABLE
        else REASON_CACHE_IN_USE
    )
