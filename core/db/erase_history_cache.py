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
  arquivo verificado; a remocao captura o nome para um nome unico proprio e
  confere a identidade do arquivo capturado ANTES do ``unlink``. Substituicao
  do arquivo antes dessa conferencia e detectada, recusada e o arquivo trocado
  e restaurado no caminho — o alheio nunca e removido por atribuicao;
- **inatividade COMPROVADA** — SQLite em uso nao e limpo por ausencia do
  arquivo principal: o WAL (``-wal``/``-shm``/``-journal``) guarda linhas
  commitadas e uma conexao aberta continua lendo o inode removido. Antes de
  qualquer remocao e na prova final, a inatividade precisa ser verificavel
  (nenhum arquivo auxiliar presente e nenhum descritor aberto sobre o
  arquivo — ``core/db/erase_history_cache_quiescence.py``); sem essa prova a
  operacao e RECUSADA ou responde estado incerto — nunca limpeza comprovada;
- **contagem NOVA depois** — o mesmo estado do inventario
  (``attributed_cache_state``, leitura pineada) e refeito apos a remocao;
  limpeza comprovada so com ausencia/contagens zeradas verificadas. Falha,
  resultado incerto ou recriacao do arquivo nunca viram limpeza comprovada.

Preflight obrigatorio antes de qualquer remocao: sem origem provada no MESMO
arquivo, nada e removido. Contagens de preflight ilegiveis (schema fora do
esperado) nunca viram zero — vao ``None`` — e a prova de limpeza e sempre a
verificacao nova apos a remocao.

Nomes de destino nunca sao sobrescritos: a captura usa um nome proprio
reservado com ``O_EXCL`` (a reserva e atomica e falha em vez de sobrescrever
quem chegou la) e a restauracao usa link duro (tambem atomico e recusado com
destino ocupado) — um arquivo que surgiu entre verificacao e operacao nunca e
substituido, nem na restauracao.

Limites declarados: quem pode reescrever o CONTEUDO do arquivo pode forjar o
marcador (a prova e de que o arquivo e o mesmo criado pela instancia, nao de
autoria de cada linha); o ``unlink`` final e por nome e a janela residual POSIX
entre a conferencia de identidade e o unlink nao e eliminavel — toda
substituicao antes da conferencia e detectada e recusada; a varredura de
descritores abertos cobre os processos legiveis em ``/proc`` (renomear o
arquivo para outro caminho o tira do casamento por nome); e um writer que
segura o arquivo aberto em outro processo invisivel a varredura nao e
comprovavel — por isso a exigencia e a prova, e sem prova a resposta e recusa
ou estado incerto.

Este modulo nao decide producao: a exclusao em producao exige decisao
registrada do mantenedor (Secao 4 do documento do corte), e o opt-in de runtime
(``MEM0_HISTORY_DB_PER_INSTANCE``) nao e alterado aqui.
"""
from __future__ import annotations

import logging
import os
import stat
from typing import Any, Dict, Optional, Tuple

from core.db import erase_history_cache_quiescence as quiescence  # noqa: E402
from core.db import erase_history_cache_removal as removal  # noqa: E402
from core.db import vector_cache_inventory as vci
from mem0_memory_adapter import (
    history_cache_binding,
    history_cache_path_for,
    legacy_history_cache_path,
    relation_namespace,
)

# Prova de inatividade do SQLite (modulo irmao) reexportada no mesmo nome — os
# testes e os consumidores enxergam o contrato por este modulo.
INACTIVITY_PROVEN = quiescence.INACTIVITY_PROVEN
INACTIVITY_UNPROVEN = quiescence.INACTIVITY_UNPROVEN
INACTIVITY_UNVERIFIABLE = quiescence.INACTIVITY_UNVERIFIABLE
REASON_CACHE_IN_USE = quiescence.REASON_CACHE_IN_USE
REASON_INACTIVITY_UNVERIFIABLE = quiescence.REASON_INACTIVITY_UNVERIFIABLE
REASON_AUXILIARY_UNSAFE = quiescence.REASON_AUXILIARY_UNSAFE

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

# Mecanica de nomes (modulo irmao) reexportada no mesmo nome — os testes e os
# consumidores enxergam o contrato por este modulo.
_REMOVED = removal._REMOVED
_REFUSED = removal._REFUSED
_FAILED = removal._FAILED
_restore = removal._restore
_remove_verified_file = removal._remove_verified_file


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
    inactivity: Optional[str] = None,
    auxiliary: Tuple[str, ...] = (),
) -> Dict[str, Any]:
    """Recusa SEMPRE sem contagens e com ``deleted: False`` — nada foi tocado.

    ``error`` so recebe o TIPO da excecao (redacao do expurgo de vetores):
    mensagem de sistema de arquivos ou do provedor nunca entra no relatorio.
    ``inactivity`` registra o veredito da condicao verificavel de inatividade
    quando ela foi exigida (com os suffixos auxiliares presentes, nunca
    caminhos).
    """
    result: Dict[str, Any] = {
        "state": state,
        "instance": instance,
        "scope": scope,
        "reason": scope,
        "deleted": False,
        "history_rows": None,
        "messages_rows": None,
        "preflight": preflight,
    }
    if error:
        result["error"] = error
    if inactivity is not None:
        result["inactivity"] = inactivity
        result["auxiliary"] = list(auxiliary)
    elif auxiliary:
        result["auxiliary"] = list(auxiliary)
    return result


def _auxiliary_plan(path: str) -> Tuple[bool, Tuple[Tuple[str, os.stat_result], ...]]:
    """Auxiliares presentes CLASSIFICADOS para remocao segura — ou bloqueio.

    Removivel: arquivo comum com um unico nome que NAO pode guardar linhas do
    cache — ``-shm`` (indice do WAL, reconstruivel) e ``-wal``/``-journal``
    VAZIOS (zero bytes: sem linhas commitadas dentro). Auxiliar regular COM
    CONTEUDO guarda linhas fora do arquivo principal e sem proveniencia
    comprovavel neste formato — bloqueia (``cache_auxiliary_unsafe``) e nada e
    apagado por inferencia; symlink, diretorio, dispositivo ou inode
    compartilhado tambem bloqueiam. Devolve a identidade (``lstat``) de cada
    auxiliar removivel, conferida de novo na remocao.
    """
    targets = []
    for suffix in quiescence._auxiliary_names(path):
        aux_path = path + suffix
        try:
            info = os.lstat(aux_path)
        except Exception as exc:
            logger.warning(
                "erase_history_cache: auxiliar do cache indisponivel error_type=%s",
                type(exc).__name__,
            )
            return False, ()
        if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            return False, ()
        if suffix != "-shm" and info.st_size > 0:
            return False, ()
        targets.append((suffix, info))
    return True, tuple(targets)


def erase_instance_history_cache(instance: Any) -> Dict[str, Any]:
    """Apaga APENAS o cache carimbado da instancia e volta a verificar.

    Mesmo formato do expurgo de vetores (``erase_relation_vectors``):

    1. **Gate de vinculo** — override compartilhado, nome sem carimbo e cache
       legado respondem recusa antes de qualquer leitura de arquivo;
    2. **Seguranca ANTES de ler** — uso ativo (descritor aberto) e auxiliar fora
       do formato removivel respondem recusa antes de qualquer leitura do
       banco (a propria leitura cria auxiliares em SQLite/WAL);
    3. **Preflight pineado** — o arquivo e aberto uma vez (``O_NOFOLLOW``) e a
       origem (marcador de criacao da instancia) e as contagens sao lidas do
       MESMO descritor; sem origem provada nada e removido;
    4. **Inatividade comprovada antes de remover** — sem arquivo auxiliar e sem
       descritor aberto sobre o arquivo (``_inactivity_proof``); SQLite em uso
       responderia recusa e nada e removido;
    5. **Remocao por identidade** — reserva ``O_EXCL`` + ``rename`` + conferencia
       de identidade + ``unlink`` (``_remove_verified_file``), do arquivo e dos
       auxiliares removiveis do mesmo cache;
    6. **Contagem NOVA + inatividade comprovada depois** —
       ``attributed_cache_state`` refaz o estado apos a remocao e a inatividade
       e refeita; so ausencia/contagens zeradas verificadas COM inatividade
       comprovada rendem ``history_cache_is_clean`` True.

    Ausencia do arquivo principal so e prova de ausencia com inatividade
    comprovada (``absent`` com zeros): WAL/descritor aberto mantem as linhas
    legiveis e respondem recusa/estado incerto, nunca limpeza. Falha de remocao
    responde ``unavailable`` observavel com o tipo do erro — apagado sem
    verificar nunca e limpo, e remocao falhada nunca e apresentada como
    limpeza.
    """
    name = str(instance or "").strip()
    if not name:
        return _refusal(name, SCOPE_BINDING_UNVERIFIABLE)
    # Override compartilhado: o mesmo arquivo pode ser apontado por varias
    # instancias — remover seria apagar material alheio.
    if os.getenv("MEM0_HISTORY_DB_PATH"):
        return _refusal(name, SCOPE_BINDING_UNVERIFIABLE)
    path = history_cache_path_for(name)
    if path is None:
        return _refusal(name, SCOPE_BINDING_UNVERIFIABLE)
    path = str(path)
    # Guarda explicita do legado: o caminho compartilhado pre-corte nunca e
    # alvo, mesmo que alguma derivacao de caminho venha a alcanca-lo.
    if path == legacy_history_cache_path():
        return _refusal(name, SCOPE_LEGACY_SHARED)
    # Seguranca ANTES de qualquer leitura do banco: a propria leitura cria
    # auxiliares em SQLite/WAL, entao uso ativo e auxiliar fora do formato
    # removivel sao conferidos primeiro — recusa com nada tocado.
    early = {"state": STATE_UNKNOWN, "history_rows": None, "messages_rows": None}
    inactivity, auxiliary = quiescence._inactivity_proof(
        path, count_auxiliary=False
    )
    if inactivity != INACTIVITY_PROVEN:
        return _refusal(
            name,
            quiescence._inactivity_reason(inactivity),
            preflight=early,
            inactivity=inactivity,
            auxiliary=auxiliary,
        )
    aux_safe, _ = _auxiliary_plan(path)
    if not aux_safe:
        return _refusal(
            name,
            REASON_AUXILIARY_UNSAFE,
            preflight=early,
            inactivity=INACTIVITY_UNPROVEN,
            auxiliary=auxiliary,
        )
    binding = history_cache_binding(name)
    if binding.get("state") != "bound":
        return _refusal(name, binding.get("reason", SCOPE_BINDING_UNVERIFIABLE))
    path = str(binding["path"])
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        # Ausencia do arquivo PRINCIPAL so e prova de limpeza com INATIVIDADE
        # comprovada: um SQLite em uso guarda as linhas no WAL/auxiliares e em
        # descritores abertos do inode — o nome ausente nao apaga nada.
        inactivity, auxiliary = quiescence._inactivity_proof(path)
        if inactivity != INACTIVITY_PROVEN or auxiliary:
            return _refusal(
                name,
                quiescence._inactivity_reason(inactivity),
                preflight={
                    "state": STATE_UNKNOWN,
                    "history_rows": None,
                    "messages_rows": None,
                },
                inactivity=inactivity,
                auxiliary=auxiliary,
            )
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
            "inactivity": INACTIVITY_PROVEN,
            "auxiliary": [],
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
        # Inatividade COMPROVADA antes de qualquer remocao: um SQLite em uso
        # continuaria lendo as linhas do inode removido. Sem prova, nada e
        # removido (o descritor proprio do preflight nao conta como uso).
        inactivity, auxiliary = quiescence._inactivity_proof(
            path, skip=(fd,), count_auxiliary=False
        )
        if inactivity != INACTIVITY_PROVEN:
            return _refusal(
                name,
                quiescence._inactivity_reason(inactivity),
                preflight=preflight,
                inactivity=inactivity,
                auxiliary=auxiliary,
            )
        # Auxiliares tratados com seguranca: so os que NAO podem guardar linhas
        # do cache sao removidos junto (com identidade conferida); auxiliar com
        # conteudo ou fora do formato bloqueia a operacao inteira.
        aux_safe, aux_targets = _auxiliary_plan(path)
        if not aux_safe:
            return _refusal(
                name,
                REASON_AUXILIARY_UNSAFE,
                preflight=preflight,
                inactivity=INACTIVITY_UNPROVEN,
                auxiliary=auxiliary,
            )
        outcome, error = _remove_verified_file(path, before)
        if outcome == _REMOVED:
            # Os auxiliares removiveis sao do MESMO cache: removidos com a
            # mesma verificacao de identidade; sobra de algum deles cai na
            # prova final e nunca vira limpeza comprovada.
            for suffix, info in aux_targets:
                _remove_verified_file(path + suffix, info)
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
    # Inatividade COMPROVADA tambem na prova final: auxiliar presente ou
    # descritor aberto sobre o arquivo (ainda lendo o inode removido) impede
    # qualquer limpeza comprovada.
    inactivity, auxiliary = quiescence._inactivity_proof(path)
    result: Dict[str, Any] = {
        "state": post.get("state", STATE_UNKNOWN),
        "instance": name,
        "scope": SCOPE_RESOLVED,
        "deleted": True,
        "history_rows": post.get("history_rows"),
        "messages_rows": post.get("messages_rows"),
        "preflight": preflight,
        "runtime": vci._runtime_mode(name),
        "inactivity": inactivity,
        "auxiliary": list(auxiliary),
    }
    if inactivity != INACTIVITY_PROVEN or auxiliary:
        # Estado INCERTO: a remocao aconteceu, mas o SQLite em uso pode seguir
        # lendo as linhas (ou retira-las do auxiliar) — nunca limpeza
        # comprovada e nunca contagem zero atribuida.
        result["state"] = STATE_UNKNOWN
        result["history_rows"] = None
        result["messages_rows"] = None
        result["reason"] = quiescence._inactivity_reason(inactivity)
    elif post.get("reason"):
        result["reason"] = post["reason"]
    return result


def history_cache_is_clean(result: Any) -> bool:
    """True SOMENTE com inatividade comprovada e ausencia/contagens NOVAS zeradas.

    ``unknown`` e ``unavailable`` nunca contam como limpo: sem evidencia
    verificavel nao ha como afirmar que sobrou nada. A inatividade do SQLite
    precisa ser COMPROVADA (``inactivity == "proven"``): ausencia do arquivo
    principal com WAL/descritor aberto nao e limpeza — as linhas continuam
    legiveis. A contagem precisa ser inteira de verdade (``None``, ``bool`` ou
    valor externo derruba o veredito) e vir da verificacao NOVA apos a remocao
    — nunca do preflight. ``deleted: False`` so rende limpeza com estado
    ``absent`` (ausencia ja provada e inatividade comprovada, sem nada a
    remover); recusa e falha nunca sao limpeza.
    """
    if not isinstance(result, dict):
        return False
    if result.get("inactivity") != INACTIVITY_PROVEN:
        return False
    # Auxiliar presente e linha possivel FORA do arquivo principal: sem
    # ausencia verificada de todos eles nao ha limpeza comprovada.
    if result.get("auxiliary"):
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
