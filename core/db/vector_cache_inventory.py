"""Inventario verificavel, SOMENTE LEITURA, de derivacoes vetoriais e caches (M2).

Corte "inventario e plano verificavel de revogacao e exclusao de derivacoes
vetoriais e caches" (item 5 do M2; incerteza I6 do contrato M0). Este modulo
responde O QUE EXISTE hoje por escopo nas familias de derivacao vetorial e de
cache do mem0, com envelope auditavel text-free — e NAO apaga nada.

Familias inventariadas (produtores/indices/caches/leitores/caminhos de
exclusao mapeados em ``docs/M2_DERIVACOES_VETORIAIS_CACHES.md``):

- **vetores** — namespace ``relation:<relation_id>`` no Qdrant. Contagem
  autoritativa pelo adaptador INJETADO, com a MESMA maquina de estados e a
  MESMA validacao de ``core/db/erase_vectors`` (``unknown``/``unavailable``/
  ``verified``; falha nunca vira zero; ``NamespaceReadUnsupported`` vira
  ``unknown``);
- **cache local do mem0** — tabelas ``history`` e ``messages`` do SQLite
  local que o mem0 escreve a cada ADD/UPDATE/DELETE de memoria e a cada
  lote de mensagens (texto privado derivado, inclusive o texto APAGADO no
  evento DELETE). As linhas NAO carimbam escopo (o schema do mem0 nao tem
  coluna de Relation/instancia em ``history``), por isso nunca sao
  atribuidas a uma Relation: no nivel Relation a contagem e recusada com
  ``cache_rows_not_relation_attributable`` — atribuir seria inferencia;
- **cache legado** — o caminho padrao do mem0 (``~/.mem0/history.db``),
  anterior ao corte que fixou um arquivo por instancia. Arquivo UNICO e
  compartilhado por todas as instancias: reportado SEMPRE ``attributed:
  None`` / ``legacy_unscoped: None`` e SEM contagens — as contagens dele sao
  sem escopo (podem incluir linhas de outra instancia) e nunca sao expostas
  em interface nenhuma (``legacy_cache_shared_unscoped``). Alem das contagens,
  a interface de PARTICIPANTE tambem nao revela presenca nem estado do
  arquivo (o estado e uniforme ``not_reported`` e o arquivo nem e consultado):
  so a interface interna privilegiada le o estado, para o plano de exclusao.
  Nunca atribuido a escopo algum e nunca apagado por inferencia.

Separacao inventario x expurgo: este modulo nao chama ``delete``,
``delete_all`` nem qualquer escrita — o expurgo continua em
``core/db/erase_vectors`` (vetores) e NAO EXISTE para os caches (familia
``cache`` reporta ``erase_path: None`` / ``pending_own_cut``). Nenhuma delecao
em producao e executada ou autorizada por aqui.

Escopo: a mesma cadeia validada dos agregados (M2, item 5) —
``processing_queue.resolve_stats_scope`` para a superficie de PARTICIPANTE
(identidade obrigatoria; recusa canonica sem participante; claim de Relation
sempre verificado; o total da instancia so para o admin decidido pela
identidade administrativa confiavel do servidor) e
``resolve_internal_stats_scope`` para a interface INTERNA PRIVILEGIADA do
servidor. Duas instancias e duas Relations nunca cruzam contagens.

Envelope: somente codigos estaveis, contagens e carimbos de escopo — nunca
texto de memoria, mensagem, participante, chave de namespace crua ou
mensagem de excecao. Recusa de escopo responde ``available: False`` com
``scope: "refused"`` e a sentinela canonica, sem nenhuma contagem e sem
oraculo de existencia de Relation alheia.

Regras de verificabilidade (revisoes do corte):

- **vinculo arquivo<->instancia provado ou estado desconhecido** — as
  contagens do cache por instancia so sao atribuidas quando o arquivo e o
  PROPRIO arquivo carimbado da instancia validada (``history_cache_binding``
  em ``mem0_memory_adapter``: carimbo lossless, round-trip verificado, nomes
  distintos nunca colidem). Override compartilhado ou nome sem carimbo
  verificavel respondem ``unknown`` com ``cache_path_binding_unverifiable``;
- **origem do arquivo provada, nao so o nome** — o carimbo prova como o
  caminho foi construido, nao quem escreveu o arquivo: um link simbolico para
  o cache de OUTRA instancia (ou um inode compartilhado por dois nomes)
  jamais rende contagem atribuida. ``history_cache_origin`` exige arquivo
  comum sem alias (``lstat``: nao link, ``st_nlink == 1``) e a prova e
  reconferida na leitura; sem ela, ``unknown``/``cache_origin_unverifiable``
  sem contagens;
- **cache ATIVO x arquivo HISTORICO nunca se confundem** — os campos de topo
  da secao ``cache`` descrevem o runtime (onde caem as linhas NOVAS:
  ``runtime`` = ``per_instance``/``shared_default``/``shared_override``); o
  arquivo carimbado que nao e o ativo aparece so em ``historical_file`` com
  ``active: False``. Ausente ou antigo, ele continua sendo o arquivo
  historico e nunca e apresentado como inventario do runtime;
- **contagens sem escopo nunca expostas** — legado compartilhado nunca rende
  contagem em interface de participante ou instancia, e o cache ativo
  compartilhado (``shared_default``/``shared_override``) responde
  ``unscoped``/``cache_active_shared_unscoped`` sem contagens;
- **legado sem oraculo na interface de participante** — presenca e estado do
  arquivo compartilhado nao sao revelados la (estado uniforme
  ``not_reported``, arquivo nem consultado); o estado segue so na interface
  interna privilegiada;
- **zero sem prova nunca e inventario completo** — sem Relations registradas a
  disponibilidade do armazenamento e apurada a parte, COM prova de acesso
  (``storage_probe``/``storage_phase`` de ``erase_vectors``: URL configurada e
  objeto adaptador nao comprovam que o Qdrant responde — so a leitura real) e,
  sem fase ``ready``, o estado e o do armazenamento com ``count: None``; o
  total por instancia cobre SOMENTE as Relations registradas (``coverage:
  registered_relations``, ``complete: False``);
- **falha de registro vira recusa, nunca excecao crua** — registro ausente ou
  inacessivel responde o envelope de recusa com ``registry_unavailable`` nas
  duas interfaces.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.db.aggregate_reasons import stable_failure_reason
from core.db.erase_vectors import (
    REASON_QDRANT_URL_ABSENT,
    REASON_STORAGE_ACCESS_UNPROVEN,
    REASON_VECTOR_STORE_UNAVAILABLE,
    STATE_UNKNOWN,
    STATE_UNAVAILABLE,
    STATE_VERIFIED,
    inventory_relation_vectors,
    storage_probe,
    storage_phase,
)
from mem0_memory_adapter import (
    history_cache_binding,
    history_cache_origin,
    history_per_instance_enabled,
    legacy_history_cache_path,
)

logger = logging.getLogger(__name__)

VECTOR_CACHE_AGGREGATE_KEY = "vector_cache_inventory"

# Estados do cache local (mesmo vocabulario de verificabilidade dos vetores).
CACHE_ABSENT = "absent"
CACHE_VERIFIED = "verified"
CACHE_UNAVAILABLE = "unavailable"
# Sem vinculo arquivo<->instancia provado: contagem NUNCA e atribuida.
CACHE_UNKNOWN = "unknown"
# Linhas sem carimbo de escopo (cache da Relation ou cache ativo compartilhado):
# nunca atribuidas a dono algum.
CACHE_UNSCOPED = "unscoped"

# Onde caem as linhas NOVAS do cache de historico HOJE (config do processo):
# ``per_instance`` (opt-in ligado, arquivo carimbado e o ATIVO da instancia),
# ``shared_default`` (opt-in desligado: padrao do mem0, compartilhado) e
# ``shared_override`` (opt-in ligado com ``MEM0_HISTORY_DB_PATH``: arquivo
# compartilhado escolhido pelo operador). So ``per_instance`` tem cache ativo
# atribuivel; nos demais o arquivo carimbado da instancia e HISTORICO.
RUNTIME_PER_INSTANCE = "per_instance"
RUNTIME_SHARED_DEFAULT = "shared_default"
RUNTIME_SHARED_OVERRIDE = "shared_override"

# Motivos estaveis proprios (nunca texto de excecao).
REASON_INVENTORY_FAILED = "vector_cache_inventory_query_failed"
REASON_MEM0_CACHE_FAILED = "mem0_cache_query_failed"
REASON_CACHE_SCHEMA = "cache_schema_unexpected"
REASON_REGISTRY_UNAVAILABLE = "registry_unavailable"
REASON_CACHE_NOT_RELATION_ATTRIBUTABLE = "cache_rows_not_relation_attributable"
REASON_CACHE_BINDING_UNVERIFIABLE = "cache_path_binding_unverifiable"
REASON_CACHE_ORIGIN_UNVERIFIABLE = "cache_origin_unverifiable"
REASON_CACHE_ACTIVE_SHARED = "cache_active_shared_unscoped"
REASON_LEGACY_SHARED_UNSCOPED = "legacy_cache_shared_unscoped"

# Cobertura do total de vetores por instancia: SOMENTE as Relations
# registradas em ``agent_relations``. Namespaces sem Relation registrada estao
# fora deste inventario, entao o total nunca e apresentado como inventario
# completo das derivacoes da instancia (``complete: False`` sempre).
COVERAGE_REGISTERED_RELATIONS = "registered_relations"

# Estado agregado das contagens de vetores quando alguma Relation nao foi
# verificada: a soma parcial NUNCA e apresentada como total.
STATE_PARTIAL = "partial"

# Estado do cache legado na interface de PARTICIPANTE: UNIFORME e sem consultar
# o arquivo compartilhado — presenca/estado dele revela que existe derivacao de
# OUTRA instancia e vira oraculo. So a interface interna privilegiada le o
# estado (para o plano de exclusao); conteudo nenhum, em interface nenhuma.
LEGACY_STATE_NOT_REPORTED = "not_reported"

# Plano de exclusao por familia, no proprio envelope (verificavel por teste).
# ``erase_path`` ausente = familia SEM caminho de expurgo: nao e promessa de
# limpeza, e a pendencia visivel.
ERASURE_VECTORS = "core.db.erase_vectors.erase_relation_vectors"
ERASURE_PENDING = "pending_own_cut"
ERASURE_BY_INFERENCE = "not_erased_by_inference"


def erasure_map() -> Dict[str, Dict[str, Optional[str]]]:
    """Plano verificavel de exclusao por familia — codigos fixos, sem texto."""
    return {
        "vectors": {"erase_path": ERASURE_VECTORS, "status": "available"},
        "cache": {"erase_path": None, "status": ERASURE_PENDING},
        "legacy_cache": {"erase_path": None, "status": ERASURE_BY_INFERENCE},
    }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _count_rows(cursor: sqlite3.Cursor, table: str) -> int:
    cursor.execute(f"SELECT COUNT(*) FROM {table}")
    row = cursor.fetchone()
    if row is None:
        raise ValueError(REASON_CACHE_SCHEMA)
    count = row[0]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(REASON_CACHE_SCHEMA)
    return count


def mem0_cache_state(path: str) -> Dict[str, Any]:
    """Estado SOMENTE LEITURA do cache local do mem0 em ``path``.

    Contagens por tabela (``history``/``messages``), nunca conteudo. A
    ABSENCIA do arquivo e prova (``absent`` com zeros); qualquer duvida —
    arquivo ilegivel, schema diferente do esperado, erro de consulta — vira
    ``unavailable`` com contagens ``None``: falha nunca e lida como zero.
    """
    target = Path(path)
    if not target.exists():
        return {"state": CACHE_ABSENT, "history_rows": 0, "messages_rows": 0}
    try:
        # Somente leitura real (``mode=ro``): o inventario nunca abre o cache
        # do mem0 para escrita, nem cria arquivo novo. O caminho vai ESCAPADO
        # no URI: o carimbo lossless da instancia pode conter ``%`` (ex.:
        # ``a%2Fb``) e o URI do SQLite decodificaria outro arquivo.
        uri = "file:" + urllib.parse.quote(str(target), safe="/") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            cursor = conn.cursor()
            for table in ("history", "messages"):
                cursor.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                    (table,),
                )
                if cursor.fetchone() is None:
                    raise ValueError(REASON_CACHE_SCHEMA)
            history_rows = _count_rows(cursor, "history")
            messages_rows = _count_rows(cursor, "messages")
        finally:
            conn.close()
    except Exception as exc:
        # Redacao: so o tipo da excecao no log; o motivo e token estavel.
        logger.warning(
            "vector_cache_inventory: falha ao ler cache error_type=%s",
            type(exc).__name__,
        )
        return {
            "state": CACHE_UNAVAILABLE,
            "history_rows": None,
            "messages_rows": None,
            "reason": stable_failure_reason(exc, REASON_MEM0_CACHE_FAILED),
        }
    return {
        "state": CACHE_VERIFIED,
        "history_rows": history_rows,
        "messages_rows": messages_rows,
    }


def _legacy_cache_section(*, probe: bool) -> Dict[str, Any]:
    """Cache pre-corte: reportado SEM contagens, nunca atribuido, nunca apagado.

    O arquivo legado e UNICO e compartilhado por todas as instancias: as
    contagens dele sao SEM ESCOPO (podem incluir linhas de outra instancia) e
    NUNCA sao expostas — nem na interface de participante (inclusive de uma
    Relation), nem na interna privilegiada. ``attributed: None`` sozinho nao
    ocultava as contagens (revisao anterior).

    Alem das contagens, a interface de PARTICIPANTE tambem nao revela presenca
    nem estado do arquivo (seria oraculo de derivacao alheia): la o estado e
    UNIFORME — ``not_reported`` — e o arquivo nem e consultado, exista ou nao,
    esteja valido ou nao. O ESTADO (presenca do arquivo em quarentena) segue
    reportado so na interface interna privilegiada, para o plano de exclusao;
    o conteudo jamais.
    """
    section: Dict[str, Any] = {
        "history_rows": None,
        "messages_rows": None,
        "attributed": None,
        "action": "quarantined_not_erased",
        "reason": REASON_LEGACY_SHARED_UNSCOPED,
    }
    if not probe:
        section["state"] = LEGACY_STATE_NOT_REPORTED
        return section
    state = mem0_cache_state(legacy_history_cache_path())
    section["state"] = state.get("state")
    if state.get("state") == CACHE_UNAVAILABLE and state.get("reason"):
        section["reason"] = state["reason"]
    return section


def _runtime_mode() -> str:
    """Onde caem as linhas NOVAS do cache de historico HOJE (config do processo).

    - ``per_instance``: opt-in ligado e SEM override — o arquivo carimbado da
      instancia e o cache ATIVO dela;
    - ``shared_override``: opt-in ligado com ``MEM0_HISTORY_DB_PATH`` — o
      operador apontou um arquivo compartilhado por varias instancias;
    - ``shared_default``: opt-in desligado (default: o padrao do mem0,
      compartilhado — e o override esta INERTE, porque o config do mem0 so o
      usa com o opt-in ligado).
    """
    if not history_per_instance_enabled():
        return RUNTIME_SHARED_DEFAULT
    if os.getenv("MEM0_HISTORY_DB_PATH"):
        return RUNTIME_SHARED_OVERRIDE
    return RUNTIME_PER_INSTANCE


def _attributed_cache(binding: Dict[str, Any]) -> Dict[str, Any]:
    """Contagens do arquivo COM vinculo provado — origem reconferida na leitura.

    O nome prova o caminho e a prova de ORIGEM (``history_cache_origin``: sem
    link simbolico, sem inode compartilhado) prova o conteudo. A prova e
    reconferida DEPOIS da leitura: se o nome trocou de arquivo entre as duas
    conferencias, nada e atribuido (``cache_origin_unverifiable``).
    """
    path = str(binding["path"])
    section = mem0_cache_state(path)
    if history_cache_origin(path).get("state") != binding.get("origin"):
        return {
            "state": CACHE_UNKNOWN,
            "history_rows": None,
            "messages_rows": None,
            "attributed": None,
            "reason": REASON_CACHE_ORIGIN_UNVERIFIABLE,
        }
    section["attributed"] = "instance"
    return section


def _historical_cache_file(binding: Dict[str, Any]) -> Dict[str, Any]:
    """Arquivo HISTORICO da instancia: proprio dela, mas NAO e o cache do runtime.

    Com o opt-in desligado (ou com override) o arquivo carimbado da instancia
    NAO recebe as linhas novas: ele e reportado AQUI, sempre marcado
    ``active: False``, e nunca substitui o inventario do runtime — que descreve
    onde as linhas novas caem. Ausente ou antigo, continua sendo so o arquivo
    historico; sem vinculo provado, responde ``unknown`` sem contagens.
    """
    if binding.get("state") != "bound":
        return {
            "active": False,
            "state": CACHE_UNKNOWN,
            "history_rows": None,
            "messages_rows": None,
            "attributed": None,
            "reason": binding.get("reason", REASON_CACHE_BINDING_UNVERIFIABLE),
        }
    section = _attributed_cache(binding)
    section["active"] = False
    return section


def _cache_section(relation_id: Optional[str], instance: str) -> Dict[str, Any]:
    """Cache local por escopo. A Relation NUNCA herda contagem por inferencia.

    No nivel instancia os campos de topo descrevem o cache ATIVO (onde caem as
    linhas NOVAS da instancia, ``runtime``) e o arquivo carimbado que NAO e o
    ativo aparece a parte, em ``historical_file`` com ``active: False`` — os
    dois nunca se confundem (revisao do corte):

    - ``per_instance``: o cache ativo e o PROPRIO arquivo carimbado da
      instancia validada e as contagens so aparecem com vinculo VERIFICAVEL
      arquivo<->instancia (``history_cache_binding``: carimbo lossless com
      round-trip + prova de origem sem alias de filesystem);
    - ``shared_default``/``shared_override``: o cache ativo e COMPARTILHADO —
      nada e atribuido a uma instancia (``cache_active_shared_unscoped``) e o
      arquivo carimbado dela so aparece como historico.

    Sem vinculo provado o estado e ``unknown`` e as contagens sao ``None``:
    sem prova, nada e atribuido.
    """
    if relation_id:
        return {
            "state": CACHE_UNSCOPED,
            "history_rows": None,
            "messages_rows": None,
            "attributed": None,
            "reason": REASON_CACHE_NOT_RELATION_ATTRIBUTABLE,
        }
    runtime = _runtime_mode()
    binding = history_cache_binding(instance)
    if runtime == RUNTIME_PER_INSTANCE:
        if binding.get("state") != "bound":
            return {
                "state": CACHE_UNKNOWN,
                "history_rows": None,
                "messages_rows": None,
                "attributed": None,
                "runtime": runtime,
                "reason": binding.get("reason", REASON_CACHE_BINDING_UNVERIFIABLE),
                "historical_file": None,
            }
        section = _attributed_cache(binding)
        section["runtime"] = runtime
        section["historical_file"] = None
        return section
    return {
        "state": CACHE_UNSCOPED,
        "history_rows": None,
        "messages_rows": None,
        "attributed": None,
        "runtime": runtime,
        "reason": REASON_CACHE_ACTIVE_SHARED,
        "historical_file": _historical_cache_file(binding),
    }


def _vector_section(
    db: Any,
    relation_id: Optional[str],
    adapter: Any,
    *,
    instance: str,
    configured: Optional[bool],
) -> Dict[str, Any]:
    """Contagens de vetores: uma Relation ou o total verificavel da instancia.

    No nivel instancia o total cobre as Relations REGISTRADAS em
    ``agent_relations`` (resolucao servidor-side); namespaces sem Relation
    registrada estao fora deste inventario — o legado conhecido vai na secao
    propria, nunca somado. Soma parcial nunca vira total: Relation nao
    verificada derruba o ``count`` para ``None`` e o estado vira ``partial``.

    Sem Relations registradas nada foi verificado: o estado e o da
    DISPONIBILIDADE do armazenamento (``unknown``/``unavailable`` com
    ``count: None`` fora da fase ``ready``) e nunca um zero prometido como
    inventario completo — ``coverage``/``complete`` marcam o recorte em todos
    os totais por instancia.
    """
    if relation_id:
        report = inventory_relation_vectors(relation_id, adapter, configured=configured)
        section: Dict[str, Any] = {
            "state": report.get("state"),
            "count": report.get("count"),
            "truncated": report.get("truncated"),
            "limit": report.get("limit"),
        }
        if report.get("reason"):
            section["reason"] = report["reason"]
        if report.get("error"):
            section["error"] = report["error"]
        return section

    rows: List[Dict[str, Any]] = []
    total = 0
    all_verified = True
    relation_ids = _instance_relation_ids(db, instance)
    if not relation_ids:
        # Ausencia de Relations REGISTRADAS nao e prova de armazenamento vazio
        # e nao rende inventario completo: nada foi verificado. A
        # disponibilidade do armazenamento e apurada a parte, COM PROVA DE
        # ACESSO (``storage_probe`` de ``erase_vectors``: URL configurada e
        # objeto adaptador nao comprovam que o Qdrant responde — so a leitura
        # real prova) e, sem fase ``ready``, nenhum zero e prometido: o estado
        # e o do armazenamento, com ``count: None``.
        probe = storage_probe(adapter, configured)
        ready = probe.get("state") == "ready"
        section: Dict[str, Any] = {
            "state": STATE_VERIFIED if ready else probe.get("state"),
            "count": 0 if ready else None,
            "relations_inventoried": 0,
            "relations": [],
            "coverage": COVERAGE_REGISTERED_RELATIONS,
            "complete": False,
        }
        if probe.get("reason"):
            section["reason"] = probe["reason"]
        if probe.get("error"):
            section["error"] = probe["error"]
        return section
    for rid in relation_ids:
        report = inventory_relation_vectors(rid, adapter, configured=configured)
        entry: Dict[str, Any] = {
            "relation_id": rid,
            "state": report.get("state"),
            "count": report.get("count"),
        }
        if report.get("reason"):
            entry["reason"] = report["reason"]
        rows.append(entry)
        count = report.get("count")
        if (
            report.get("state") == STATE_VERIFIED
            and isinstance(count, int)
            and not isinstance(count, bool)
        ):
            total += count
        else:
            all_verified = False
    return {
        "state": STATE_VERIFIED if all_verified else STATE_PARTIAL,
        "count": total if all_verified else None,
        "relations_inventoried": len(rows),
        "relations": rows,
        "coverage": COVERAGE_REGISTERED_RELATIONS,
        "complete": False,
    }


def _instance_relation_ids(db: Any, instance: str) -> List[str]:
    """Relation carimbadas da instancia — resolucao servidor-side, sem texto.

    Registro ausente ou INACESSIVEL (tabela ``agent_relations`` faltando,
    conexao fechada, objeto sem ``conn``) nunca escapa como excecao crua:
    qualquer falha vira ``ValueError`` com o motivo estavel
    ``registry_unavailable`` e as interfaces publicas respondem o envelope de
    recusa prometido (``available: False``), nunca um inventario pela metade.
    """
    try:
        cursor = db.conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='agent_relations'"
        )
        if cursor.fetchone() is None:
            raise ValueError(REASON_REGISTRY_UNAVAILABLE)
        cursor.execute(
            "SELECT relation_id FROM agent_relations WHERE agent_instance = ? "
            "ORDER BY relation_id",
            (str(instance),),
        )
        return [str(row[0]) for row in cursor.fetchall()]
    except Exception as exc:
        logger.warning(
            "vector_cache_inventory: falha ao listar Relations error_type=%s",
            type(exc).__name__,
        )
        raise ValueError(REASON_REGISTRY_UNAVAILABLE) from exc


def inventory_for_scope(
    db: Any,
    adapter: Any,
    scope: Any,
    *,
    configured: Optional[bool] = None,
    legacy_probe: bool = True,
) -> Dict[str, Any]:
    """Envelope do inventario sob o escopo JA VALIDADO (mesmo contrato dos
    agregados: ``AggregateStatsScope``). Nenhuma escrita em nenhum caminho.

    ``legacy_probe=False`` na interface de PARTICIPANTE: a secao do cache
    legado e uniforme e o arquivo compartilhado nem e consultado (presenca e
    estado dele sao oraculo de derivacao alheia).
    """
    instance = str(scope.agent_instance)
    relation_id = str(scope.relation_id) if scope.relation_id else None
    envelope: Dict[str, Any] = {
        "aggregate_key": VECTOR_CACHE_AGGREGATE_KEY,
        "agent_instance": instance,
        "scope": "relation" if relation_id else "instance",
        "available": True,
    }
    if relation_id:
        envelope["relation_id"] = relation_id
    envelope["vectors"] = _vector_section(
        db, relation_id, adapter, instance=instance, configured=configured
    )
    envelope["cache"] = _cache_section(relation_id, instance)
    envelope["legacy_cache"] = _legacy_cache_section(probe=legacy_probe)
    envelope["erasure"] = erasure_map()
    # Contagem global de legado NUNCA exposta por escopo por instancia (pode
    # incluir legado de outra instancia em banco/arquivo compartilhado).
    envelope["legacy_unscoped"] = None
    envelope["text_free"] = True
    envelope["captured_at"] = _now_iso()
    return envelope


def _refusal(reason: str) -> Dict[str, Any]:
    return {
        "aggregate_key": VECTOR_CACHE_AGGREGATE_KEY,
        "agent_instance": None,
        "scope": "refused",
        "available": False,
        "reason": reason,
        "text_free": True,
    }


def _inventory_or_refusal(
    db: Any, adapter: Any, scope: Any, *, configured: Optional[bool], legacy_probe: bool
) -> Dict[str, Any]:
    """Envelope do inventario ou a recusa PROMETIDA — nunca excecao crua.

    Falha do registro (``registry_unavailable``) e qualquer erro na construcao
    do inventario respondem ``available: False`` com motivo estavel, nas duas
    interfaces: nenhuma excecao escapa sem o envelope de recusa (revisao do
    corte) e nenhum inventario pela metade e apresentado como sucesso.
    """
    try:
        return inventory_for_scope(
            db, adapter, scope, configured=configured, legacy_probe=legacy_probe
        )
    except Exception as exc:
        reason = stable_failure_reason(exc, REASON_INVENTORY_FAILED)
        logger.warning(
            "vector_cache_inventory: inventario recusado reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return _refusal(reason)


def vector_cache_inventory(
    db: Any,
    adapter: Any,
    *,
    agent_instance: Optional[str] = None,
    participant_user_id: Optional[str] = None,
    relation_id: Optional[str] = None,
    configured: Optional[bool] = None,
) -> Dict[str, Any]:
    """Inventario sob escopo de PARTICIPANTE (M2, item 5).

    Mesma autorizacao dos agregados (``resolve_stats_scope``): identidade de
    participante obrigatoria, claim de instancia validado contra o vinculo do
    servidor, claim de Relation sempre verificado, total da instancia so para
    o admin decidido pela identidade administrativa confiavel do servidor.
    Recusa responde ``available: False``/``scope: "refused"`` com a sentinela
    canonica — sem contagens e sem oraculo de existencia de Relation alheia.
    """
    from core.db.processing_queue import resolve_stats_scope

    try:
        scope = resolve_stats_scope(
            db,
            agent_instance=agent_instance,
            participant_user_id=participant_user_id,
            relation_id=relation_id,
        )
    except Exception as exc:
        # Registro inacessivel tambem aqui: o claim de Relation consulta o
        # registro (`agent_relations`) e uma falha de SQLite sobre ele e
        # `registry_unavailable` — nunca texto de excecao, nunca outro rotulo.
        reason = (
            REASON_REGISTRY_UNAVAILABLE
            if isinstance(exc, sqlite3.Error)
            else stable_failure_reason(exc, REASON_INVENTORY_FAILED)
        )
        logger.warning(
            "vector_cache_inventory: escopo recusado reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return _refusal(reason)
    # Interface de PARTICIPANTE: o arquivo legado compartilhado nem e consultado
    # (estado uniforme — ver ``_legacy_cache_section``).
    return _inventory_or_refusal(
        db, adapter, scope, configured=configured, legacy_probe=False
    )


def internal_vector_cache_inventory(
    db: Any,
    adapter: Any,
    *,
    bound_instance: Optional[str] = None,
    configured: Optional[bool] = None,
) -> Dict[str, Any]:
    """Inventario da interface INTERNA PRIVILEGIADA (chamada do servidor).

    Nao aceita ``participant_user_id``/``relation_id``/``admin_user_id``: so
    codigo do servidor alcanca o recorte de instancia sem contexto de
    participante (``resolve_internal_stats_scope``). Recusa/falha segue
    observavel (``available: False`` + motivo estavel), nunca inventario vazio
    apresentado como sucesso.
    """
    from core.db.processing_queue import resolve_internal_stats_scope

    try:
        scope = resolve_internal_stats_scope(db, bound_instance=bound_instance)
    except Exception as exc:
        reason = stable_failure_reason(exc, REASON_INVENTORY_FAILED)
        logger.warning(
            "vector_cache_inventory: escopo interno recusado reason=%s error=%s",
            reason,
            type(exc).__name__,
        )
        return _refusal(reason)
    # Interface INTERNA privilegiada: o estado do legado em quarentena segue
    # observavel para o plano de exclusao (conteudo nunca, em interface nenhuma).
    return _inventory_or_refusal(
        db, adapter, scope, configured=configured, legacy_probe=True
    )
