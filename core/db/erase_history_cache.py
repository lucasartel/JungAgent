"""Exclusao verificavel do cache local do mem0 POR INSTANCIA (M2).

Corte proprio previsto em ``docs/M2_DERIVACOES_VETORIAIS_CACHES.md`` (Secao 4,
item 2): apagar SOMENTE o arquivo de cache carimbado da instancia
(``mem0_history.<carimbo>.db``) com propriedade e identidade COMPROVADAS, no
mesmo formato do expurgo de vetores — preflight -> remocao -> contagem nova —
e com ``unknown``/``unavailable`` nunca contando como limpo
(``history_cache_is_clean``).

Nada e apagado por inferencia:

- **alvo unico** — o arquivo CARIMBADO da instancia (round-trip do carimbo em
  ``history_cache_binding``). O override compartilhado
  (``MEM0_HISTORY_DB_PATH``), o cache legado compartilhado (``history.db``) e
  qualquer nome sem vinculo verificavel sao RECUSADOS; a exclusao POR
  RELATION nao existe (``erase_relation_history_cache`` recusa sempre:
  as linhas do cache so tem ``memory_id`` e nao sao atributiveis a uma
  Relation sem inferencia);
- **propriedade comprovada** — o marcador de criacao DENTRO do arquivo declara
  exatamente esta instancia, lido no descritor pineado (``_pinned_cache_snapshot``
  do inventario): copia byte a byte do cache alheio, renomeado, arquivo sem
  marcador, symlink e inode compartilhado respondem recusa e nada e removido;
- **identidade comprovada** — o nome precisa continuar nomeando o MESMO
  arquivo verificado; a remocao move o nome para um nome unico proprio e
  confere a identidade do arquivo movido ANTES do ``unlink``. Substituicao do
  arquivo antes dessa conferencia e detectada, recusada e o arquivo trocado e
  restaurado no caminho — o alheio nunca e removido por atribuicao;
- **contagem NOVA depois** — o mesmo estado do inventario
  (``attributed_cache_state``, leitura pineada) e refeito apos a remocao;
  limpeza comprovada so com ausencia/contagens zeradas verificadas. Falha,
  resultado incerto ou recriacao do arquivo nunca viram limpeza comprovada.

Preflight obrigatorio antes de qualquer remocao: sem origem provada no MESMO
arquivo, nada e removido. Contagens de preflight ilegiveis (schema fora do
esperado) nunca viram zero — vao ``None`` — e a prova de limpeza e sempre a
verificacao nova apos a remocao.

Limites declarados: quem pode reescrever o CONTEUDO do arquivo pode forjar o
marcador (a prova e de que o arquivo e o mesmo criado pela instancia, nao de
autoria de cada linha); o ``unlink`` e por nome e a janela residual POSIX entre
a conferencia de identidade e o unlink nao e eliminavel — toda substituicao
antes da conferencia e detectada e recusada; e um writer que segura o arquivo
aberto (runtime ativo) continua escrevendo no inode removido ate fechar.

Este modulo nao decide producao: a exclusao em producao exige decisao
registrada do mantenedor (Secao 4 do documento do corte), e o opt-in de runtime
(``MEM0_HISTORY_DB_PER_INSTANCE``) nao e alterado aqui.
"""
from __future__ import annotations

import logging
import os
import secrets
import stat
from typing import Any, Dict, Optional, Tuple

from core.db import vector_cache_inventory as vci
from mem0_memory_adapter import (
    history_cache_binding,
    legacy_history_cache_path,
    relation_namespace,
)

logger = logging.getLogger(__name__)

STATE_UNKNOWN = "unknown"
STATE_UNAVAILABLE = "unavailable"
STATE_VERIFIED = "verified"
STATE_ABSENT = "absent"

# Escopo resolvido — mesmo literal de ``core/db/erase_files``.
SCOPE_RESOLVED = "resolved"

# Codigos de recusa ESTAVEIS (mesmos literais do inventario de caches).
SCOPE_BINDING_UNVERIFIABLE = vci.REASON_CACHE_BINDING_UNVERIFIABLE
SCOPE_ORIGIN_UNVERIFIABLE = vci.REASON_CACHE_ORIGIN_UNVERIFIABLE
SCOPE_LEGACY_SHARED = vci.REASON_LEGACY_SHARED_UNSCOPED
REASON_NOT_RELATION_ATTRIBUTABLE = vci.REASON_CACHE_NOT_RELATION_ATTRIBUTABLE

# Desfechos da remocao do arquivo verificado.
_REMOVED = "removed"
_REFUSED = "refused"
_FAILED = "failed"


def _preflight_section(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Secao de preflight do relatorio: estado e contagens ANTES da remocao.

    Nunca converte leitura falha em zero: ``None`` e o valor honesto quando a
    contagem nao foi comprovada.
    """
    return {
        "state": snapshot.get("state"),
        "history_rows": snapshot.get("history_rows"),
        "messages_rows": snapshot.get("messages_rows"),
    }


def _refusal(
    instance: Any,
    scope: str,
    *,
    state: str = STATE_UNKNOWN,
    preflight: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Recusa SEMPRE sem contagens e com ``deleted: False`` — nada foi tocado.

    ``error`` so recebe o TIPO da excecao (redacao do expurgo de vetores):
    mensagem de sistema de arquivos ou do provedor nunca entra no relatorio.
    """
    result: Dict[str, Any] = {
        "state": state,
        "instance": instance,
        "scope": scope,
        "deleted": False,
        "history_rows": None,
        "messages_rows": None,
        "preflight": preflight,
    }
    if error:
        result["error"] = error
    return result


def _restore(staged: str, path: str) -> None:
    """Devolve o arquivo ao caminho quando a remocao nao aconteceu.

    So restaura se o caminho esta livre (nunca cobra arquivo de terceiro la);
    a falha de restauracao e logada com o tipo da excecao — sem
    ``except Exception: pass``.
    """
    try:
        if os.path.lexists(staged) and not os.path.lexists(path):
            os.rename(staged, path)
    except Exception as exc:
        logger.warning(
            "erase_history_cache: falha ao restaurar arquivo error_type=%s",
            type(exc).__name__,
        )


def _remove_verified_file(path: str, expected: os.stat_result) -> Tuple[str, Optional[str]]:
    """Remove EXATAMENTE o arquivo verificado — ou recusa, sem tocar em alheio.

    O nome e movido (``rename``, atomico) para um nome UNICO proprio e o
    arquivo movido e conferido contra a identidade verificada no preflight
    ANTES do ``unlink``: se o caminho ja nao nomeava ESSE arquivo no momento da
    remocao (substituicao), nada e removido e o arquivo trocado e restaurado no
    caminho. Desfechos: ``removed``, ``refused`` (identidade nao confere) ou
    ``failed`` com o tipo da excecao. Limite declarado: o ``unlink`` e por nome
    e a janela residual POSIX entre a conferencia de identidade e o unlink nao
    e eliminavel — toda substituicao ANTES da conferencia e detectada aqui.
    """
    staged = f"{path}.erase-{secrets.token_hex(8)}"
    while os.path.lexists(staged):
        staged = f"{path}.erase-{secrets.token_hex(8)}"
    try:
        os.rename(path, staged)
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
        _restore(staged, path)
        return _FAILED, type(exc).__name__
    return _REMOVED, None


def erase_instance_history_cache(instance: Any) -> Dict[str, Any]:
    """Apaga APENAS o cache carimbado da instancia e volta a verificar.

    Mesmo formato do expurgo de vetores (``erase_relation_vectors``):

    1. **Gate de vinculo** — override compartilhado, nome sem carimbo e cache
       legado respondem recusa antes de qualquer leitura de arquivo;
    2. **Preflight pineado** — o arquivo e aberto uma vez (``O_NOFOLLOW``) e a
       origem (marcador de criacao da instancia) e as contagens sao lidas do
       MESMO descritor; sem origem provada nada e removido;
    3. **Remocao por identidade** — ``rename`` para nome unico + conferencia de
       identidade + ``unlink`` (``_remove_verified_file``);
    4. **Contagem NOVA** — ``attributed_cache_state`` refaz o estado apos a
       remocao; so ausencia/contagens zeradas verificadas rendem
       ``history_cache_is_clean`` True.

    Ausencia de arquivo ja e a prova de ausencia (``absent`` com zeros, sem
    remocao). Falha de remocao responde ``unavailable`` observavel com o tipo
    do erro — apagado sem verificar nunca e limpo, e remocao falhada nunca e
    apresentada como limpeza.
    """
    name = str(instance or "").strip()
    if not name:
        return _refusal(name, SCOPE_BINDING_UNVERIFIABLE)
    # Override compartilhado: o mesmo arquivo pode ser apontado por varias
    # instancias — remover seria apagar material alheio.
    if os.getenv("MEM0_HISTORY_DB_PATH"):
        return _refusal(name, SCOPE_BINDING_UNVERIFIABLE)
    binding = history_cache_binding(name)
    if binding.get("state") != "bound":
        return _refusal(name, binding.get("reason", SCOPE_BINDING_UNVERIFIABLE))
    path = str(binding["path"])
    # Guarda explicita do legado: o caminho compartilhado pre-corte nunca e
    # alvo, mesmo que alguma derivacao de caminho venha a alcanca-lo.
    if path == legacy_history_cache_path():
        return _refusal(name, SCOPE_LEGACY_SHARED)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        # Ausencia e PROVA (mesmo criterio do inventario): nada a remover e a
        # limpeza ja e verificavel.
        return {
            "state": STATE_ABSENT,
            "instance": name,
            "scope": SCOPE_RESOLVED,
            "deleted": False,
            "history_rows": 0,
            "messages_rows": 0,
            "preflight": {
                "state": STATE_ABSENT,
                "history_rows": 0,
                "messages_rows": 0,
            },
            "runtime": vci._runtime_mode(name),
        }
    except Exception as exc:
        logger.warning(
            "erase_history_cache: cache inacessivel error_type=%s",
            type(exc).__name__,
        )
        return _refusal(
            name,
            SCOPE_ORIGIN_UNVERIFIABLE,
            state=STATE_UNAVAILABLE,
            error=type(exc).__name__,
        )
    try:
        before = os.fstat(fd)
        if not (stat.S_ISREG(before.st_mode) and before.st_nlink == 1):
            return _refusal(name, SCOPE_ORIGIN_UNVERIFIABLE)
        try:
            current = os.lstat(path)
        except Exception as exc:
            logger.warning(
                "erase_history_cache: identidade do cache indisponivel error_type=%s",
                type(exc).__name__,
            )
            return _refusal(name, SCOPE_ORIGIN_UNVERIFIABLE)
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
            return _refusal(name, SCOPE_ORIGIN_UNVERIFIABLE)
        # Preflight pineado do MESMO arquivo: origem primeiro, contagens
        # depois; contagem ilegivel vira ``None``, nunca zero.
        snapshot = vci._pinned_cache_snapshot(fd, name)
        preflight = _preflight_section(snapshot)
        if snapshot.get("attributed") != "instance":
            # Sem a evidencia de criacao da instancia nada e atribuido — e
            # nada e removido.
            state = snapshot.get("state")
            if state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                state = STATE_UNKNOWN
            return _refusal(
                name,
                snapshot.get("reason", SCOPE_ORIGIN_UNVERIFIABLE),
                state=state,
                preflight=preflight,
            )
        outcome, error = _remove_verified_file(path, before)
    finally:
        os.close(fd)
    if outcome == _REFUSED:
        # O nome ja nao nomeava o arquivo verificado no momento da remocao.
        return _refusal(name, SCOPE_ORIGIN_UNVERIFIABLE, preflight=preflight)
    if outcome == _FAILED:
        return {
            "state": STATE_UNAVAILABLE,
            "instance": name,
            "scope": SCOPE_RESOLVED,
            "deleted": False,
            "history_rows": None,
            "messages_rows": None,
            "preflight": preflight,
            "runtime": vci._runtime_mode(name),
            "error": error,
        }
    # Contagem NOVA, apos a remocao, com a mesma leitura do inventario.
    post = vci.attributed_cache_state(path, name)
    result: Dict[str, Any] = {
        "state": post.get("state", STATE_UNKNOWN),
        "instance": name,
        "scope": SCOPE_RESOLVED,
        "deleted": True,
        "history_rows": post.get("history_rows"),
        "messages_rows": post.get("messages_rows"),
        "preflight": preflight,
        "runtime": vci._runtime_mode(name),
    }
    if post.get("reason"):
        result["reason"] = post["reason"]
    return result


def history_cache_is_clean(result: Any) -> bool:
    """True SOMENTE com escopo resolvido e ausencia/contagens NOVAS zeradas.

    ``unknown`` e ``unavailable`` nunca contam como limpo: sem evidencia
    verificavel nao ha como afirmar que sobrou nada. A contagem precisa ser
    inteira de verdade (``None``, ``bool`` ou valor externo derruba o
    veredito) e vir da verificacao NOVA apos a remocao — nunca do preflight.
    ``deleted: False`` so rende limpeza com estado ``absent`` (ausencia ja
    provada, sem nada a remover); recusa e falha nunca sao limpeza.
    """
    if not isinstance(result, dict):
        return False
    if result.get("scope", SCOPE_RESOLVED) != SCOPE_RESOLVED:
        return False
    state = result.get("state")
    if state not in (STATE_ABSENT, STATE_VERIFIED):
        return False
    if result.get("deleted") is not True and state != STATE_ABSENT:
        return False
    for key in ("history_rows", "messages_rows"):
        count = result.get(key)
        if isinstance(count, bool) or not isinstance(count, int) or count != 0:
            return False
    return True


def erase_relation_history_cache(relation_id: Any) -> Dict[str, Any]:
    """Exclusao de cache POR RELATION: RECUSADA, sempre — nunca por inferencia.

    O schema do mem0 nao carimba Relation/instancia em ``history`` (so
    ``memory_id``) e os ``memory_id``s deixam de ser atributiveis quando os
    pontos do Qdrant sao apagados: nao ha vinculo comprovavel entre as linhas
    do cache e uma Relation, entao este caminho NUNCA remove arquivo algum e
    responde o motivo estavel do inventario. Atribuicao exige registrar
    ``memory_id -> namespace`` no nascimento da memoria (corte proprio).
    """
    return {
        "state": STATE_UNKNOWN,
        "namespace": relation_namespace(relation_id),
        "scope": REASON_NOT_RELATION_ATTRIBUTABLE,
        "reason": REASON_NOT_RELATION_ATTRIBUTABLE,
        "deleted": False,
        "history_rows": None,
        "messages_rows": None,
    }
