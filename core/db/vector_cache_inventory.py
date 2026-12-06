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
  em interface nenhuma (``legacy_cache_shared_unscoped``). Nunca atribuido a
  escopo algum e nunca apagado por inferencia.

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

Regras de verificabilidade (revisao do corte):

- **vinculo arquivo<->instancia provado ou estado desconhecido** — as
  contagens do cache por instancia so sao atribuidas quando o arquivo ativo
  e o PROPRIO arquivo carimbado da instancia validada (``history_cache_binding``
  em ``mem0_memory_adapter``: carimbo lossless, round-trip verificado, nomes
  distintos nunca colidem). Override compartilhado ou nome sem carimbo
  verificavel respondem ``unknown`` com ``cache_path_binding_unverifiable``;
- **contagens sem escopo nunca expostas** — legado compartilhado nunca rende
  contagem em interface de participante ou instancia;
- **zero sem prova nunca e inventario completo** — sem Relations registradas a
  disponibilidade do armazenamento e apurada a parte (``storage_phase`` de
  ``erase_vectors``) e, sem fase ``ready``, o estado e o do armazenamento com
  ``count: None``; o total por instancia cobre SOMENTE as Relations
  registradas (``coverage: registered_relations``, ``complete: False``);
- **falha de registro vira recusa, nunca excecao crua** — registro ausente ou
  inacessivel responde o envelope de recusa com ``registry_unavailable`` nas
  duas interfaces.
"""
from __future__ import annotations

import logging
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.db.aggregate_reasons import stable_failure_reason
from core.db.erase_vectors import (
    REASON_QDRANT_URL_ABSENT,
    STATE_UNKNOWN,
    STATE_UNAVAILABLE,
    STATE_VERIFIED,
    inventory_relation_vectors,
    storage_phase,
)
from mem0_memory_adapter import (
    history_cache_binding,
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

# Motivos estaveis proprios (nunca texto de excecao).
REASON_INVENTORY_FAILED = "vector_cache_inventory_query_failed"
REASON_MEM0_CACHE_FAILED = "mem0_cache_query_failed"
REASON_CACHE_SCHEMA = "cache_schema_unexpected"
REASON_REGISTRY_UNAVAILABLE = "registry_unavailable"
REASON_CACHE_NOT_RELATION_ATTRIBUTABLE = "cache_rows_not_relation_attributable"
REASON_CACHE_BINDING_UNVERIFIABLE = "cache_path_binding_unverifiable"
REASON_LEGACY_SHARED_UNSCOPED = "legacy_cache_shared_unscoped"
REASON_VECTOR_STORE_UNAVAILABLE = "vector_store_unavailable"

# Cobertura do total de vetores por instancia: SOMENTE as Relations
# registradas em ``agent_relations``. Namespaces sem Relation registrada estao
# fora deste inventario, entao o total nunca e apresentado como inventario
# completo das derivacoes da instancia (``complete: False`` sempre).
COVERAGE_REGISTERED_RELATIONS = "registered_relations"

# Estado agregado das contagens de vetores quando alguma Relation nao foi
# verificada: a soma parcial NUNCA e apresentada como total.
STATE_PARTIAL = "partial"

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


def _legacy_cache_section() -> Dict[str, Any]:
    """Cache pre-corte: reportado SEM contagens, nunca atribuido, nunca apagado.

    O arquivo legado e UNICO e compartilhado por todas as instancias: as
    contagens dele sao SEM ESCOPO (podem incluir linhas de outra instancia) e
    NUNCA sao expostas — nem na interface de participante (inclusive de uma
    Relation), nem na interna privilegiada. ``attributed: None`` sozinho nao
    ocultava as contagens (revisao do corte). O ESTADO (presenca do arquivo em
    quarentena) segue reportado, para o plano de exclusao; o conteudo jamais.
    """
    probe = mem0_cache_state(legacy_history_cache_path())
    section: Dict[str, Any] = {
        "state": probe.get("state"),
        "history_rows": None,
        "messages_rows": None,
        "attributed": None,
        "action": "quarantined_not_erased",
    }
    if probe.get("state") == CACHE_UNAVAILABLE and probe.get("reason"):
        section["reason"] = probe["reason"]
    else:
        section["reason"] = REASON_LEGACY_SHARED_UNSCOPED
    return section


def _cache_section(relation_id: Optional[str], instance: str) -> Dict[str, Any]:
    """Cache local por escopo. A Relation NUNCA herda contagem por inferencia.

    No nivel instancia as contagens so aparecem com vinculo VERIFICAVEL
    arquivo<->instancia (``history_cache_binding``): o arquivo ativo e o
    PROPRIO arquivo carimbado da instancia validada — nunca o caminho da
    configuracao global de outro processo, nunca um override compartilhado,
    nunca um nome que colida com o de outra instancia. Sem vinculo provado o
    estado e ``unknown`` e as contagens sao ``None``: sem prova, nada e
    atribuido.

    ``runtime`` diz onde as linhas NOVAS da instancia caem HOJE
    (``per_instance`` com o opt-in ligado; ``shared_default`` enquanto o
    comportamento existente esta preservado — o padrao do mem0, compartilhado
    e reportado so como legado).
    """
    if relation_id:
        return {
            "state": "unscoped",
            "history_rows": None,
            "messages_rows": None,
            "attributed": None,
            "reason": REASON_CACHE_NOT_RELATION_ATTRIBUTABLE,
        }
    binding = history_cache_binding(instance)
    if binding.get("state") != "bound":
        return {
            "state": CACHE_UNKNOWN,
            "history_rows": None,
            "messages_rows": None,
            "attributed": None,
            "reason": REASON_CACHE_BINDING_UNVERIFIABLE,
        }
    section = mem0_cache_state(str(binding["path"]))
    section["attributed"] = "instance"
    section["runtime"] = (
        "per_instance" if history_per_instance_enabled() else "shared_default"
    )
    return section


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
        # disponibilidade do armazenamento e apurada a parte (mesma maquina de
        # estados fail-closed) e, sem fase ``ready``, nenhum zero e
        # prometido — o estado e o do armazenamento, com ``count: None``.
        phase = storage_phase(adapter, configured)
        if phase == "ready":
            state: str = STATE_VERIFIED
            count: Optional[int] = 0
            reason: Optional[str] = None
        elif phase == STATE_UNKNOWN:
            state, count, reason = STATE_UNKNOWN, None, REASON_QDRANT_URL_ABSENT
        else:
            state, count, reason = (
                STATE_UNAVAILABLE,
                None,
                REASON_VECTOR_STORE_UNAVAILABLE,
            )
        section: Dict[str, Any] = {
            "state": state,
            "count": count,
            "relations_inventoried": 0,
            "relations": [],
            "coverage": COVERAGE_REGISTERED_RELATIONS,
            "complete": False,
        }
        if reason:
            section["reason"] = reason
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
) -> Dict[str, Any]:
    """Envelope do inventario sob o escopo JA VALIDADO (mesmo contrato dos
    agregados: ``AggregateStatsScope``). Nenhuma escrita em nenhum caminho."""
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
    envelope["legacy_cache"] = _legacy_cache_section()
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
    db: Any, adapter: Any, scope: Any, *, configured: Optional[bool]
) -> Dict[str, Any]:
    """Envelope do inventario ou a recusa PROMETIDA — nunca excecao crua.

    Falha do registro (``registry_unavailable``) e qualquer erro na construcao
    do inventario respondem ``available: False`` com motivo estavel, nas duas
    interfaces: nenhuma excecao escapa sem o envelope de recusa (revisao do
    corte) e nenhum inventario pela metade e apresentado como sucesso.
    """
    try:
        return inventory_for_scope(db, adapter, scope, configured=configured)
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
    return _inventory_or_refusal(db, adapter, scope, configured=configured)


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
    return _inventory_or_refusal(db, adapter, scope, configured=configured)
