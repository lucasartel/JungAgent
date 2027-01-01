"""Retratacao e correcao de material derivado do circuito M1 (M2, item 3).

Ledger da operacao `correction.apply` do contrato M0 (Secao 4) sobre o menor
circuito completo do M1: fontes (`interiority_experiences`,
`knowledge_gaps` questao viva) e suas derivacoes deterministicas
(`interiority_elaborations`, `interiority_voices`). Cada pedido carrega
proveniencia propria (`source_refs`, `reason`) e cada impacto registra a
trilha de revisao (papel, fonte imediata, estado, decisao, revisor, quando).

Modelo:

* `correction` — alegacao de correcao sobre o registro alvo: alvo e
  derivacoes entram `pending` e a recuperacao fica BLOQUEADA enquanto a
  reconciliacao nao decide (`blocked_records`); decisao por registro:
  `retained` (mantido apos revisao) ou `retracted` (retirado), sempre
  amarrada a versao do material revisado (`material_version`) — decisao
  sobre versao antiga e recusada e material novo volta a exigir decisao.
* `retraction` — retratacao do material: alvo e derivacoes ficam `retracted`
  de imediato (tombstone auditavel, nunca apagamento silencioso) e a leitura
  os exclui em definitivo.

Garantias: propagacao traceavel fonte<->derivacoes (`role`,
`upstream_kind`/`upstream_id`), isolamento por `agent_instance` +
`origin_relation_id` em toda linha, idempotencia pelo par
(`agent_instance`, `idempotency_key`) e por decisao repetida, falhas
observaveis por codigos (`ValueError`) e transacao unica com rollback. A
gravacao (`create_correction`) e a propaga (`_closure`) vivem em
`core/db/derived_correction_records.py`; a decisao por registro
(`resolve_impacts`) em `core/db/derived_correction_resolve.py` (limite de
500 linhas do AGENTS.md).

Fora do escopo deste modulo (aberto no doc do corte): reescrita de conteudo
da fonte, indices/caches vetoriais, leitores legados do prompt e
autenticacao de transporte.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from core.db.cognitive_provenance import normalize_source_refs
from core.db.phase_source_lineage import phase_sources_may_include_private_dream
from core.db.schema_ready import storage_prepared
from core.db.db_lock import db_lock

logger = logging.getLogger(__name__)

# Acoes do pedido (contrato M0, `correction.apply`).
ACTION_CORRECTION = "correction"
ACTION_RETRACTION = "retraction"
ACTIONS = frozenset({ACTION_CORRECTION, ACTION_RETRACTION})

# Familias do circuito M1. O alvo aceita fonte (experience/question) ou
# material derivado (elaboration); vozes entram como derivacao da elaboracao.
TARGET_KIND_EXPERIENCE = "experience"
TARGET_KIND_QUESTION = "question"
TARGET_KIND_ELABORATION = "elaboration"
TARGET_KIND_CYCLE_PHASE = "cycle_phase"
TARGET_KINDS = frozenset(
    {TARGET_KIND_EXPERIENCE, TARGET_KIND_QUESTION, TARGET_KIND_ELABORATION,
     TARGET_KIND_CYCLE_PHASE}
)
KIND_VOICE = "voice"
RECORD_KINDS = TARGET_KINDS | {KIND_VOICE}

# Papel do registro no impacto: o alvo pedido (fonte) e as derivacoes alcancadas.
ROLE_SOURCE = "source"
ROLE_DERIVATION = "derivation"

# Estados do impacto (trilha de revisao). `pending` bloqueia a recuperacao;
# `retracted`/`retained` sao decisoes finais da reconciliacao.
STATE_PENDING = "pending"
STATE_RETRACTED = "retracted"
STATE_RETAINED = "retained"
IMPACT_STATES = frozenset({STATE_PENDING, STATE_RETRACTED, STATE_RETAINED})
RESOLUTION_DECISIONS = frozenset({STATE_RETRACTED, STATE_RETAINED})
# Estados que bloqueiam recuperacao (contrato M0, Secao 7).
BLOCKING_STATES = frozenset({STATE_PENDING, STATE_RETRACTED})

# Status do pedido: ha impactos pendentes de reconciliacao ou nao.
STATUS_PENDING_RECONCILIATION = "pending_reconciliation"
STATUS_RECONCILED = "reconciled"

MAX_REASON_CHARS = 2000
MAX_SOURCE_REFS = 20

# (kind, id) de um registro afetado.
BlockedRecords = Dict[Tuple[str, int], str]

_CORRECTIONS_STATEMENT = (
    "CREATE TABLE IF NOT EXISTS derived_corrections ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " agent_instance TEXT NOT NULL,"
    " origin_relation_id TEXT,"
    " user_id TEXT NOT NULL,"
    " idempotency_key TEXT NOT NULL,"
    " action TEXT NOT NULL,"
    " target_kind TEXT NOT NULL,"
    " target_id INTEGER NOT NULL,"
    " reason TEXT NOT NULL,"
    " source_refs_json TEXT NOT NULL DEFAULT '[]',"
    " status TEXT NOT NULL,"
    " version INTEGER NOT NULL DEFAULT 1,"
    " created_at DATETIME NOT NULL,"
    " updated_at DATETIME NOT NULL,"
    " UNIQUE(agent_instance, idempotency_key))"
)

_IMPACTS_STATEMENT = (
    # Trilha de revisao por registro afetado: papel (fonte/derivacao), fonte
    # imediata no circuito M1 (voz -> elaboracao -> experiencia/questao) e a
    # decisao final com revisor e carimbo proprio de Relation (expurgo direto
    # por Relation, mesmo padrao de `rumination_fragments`).
    "CREATE TABLE IF NOT EXISTS derived_correction_impacts ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " correction_id INTEGER NOT NULL REFERENCES derived_corrections(id),"
    " agent_instance TEXT NOT NULL,"
    " origin_relation_id TEXT,"
    " record_kind TEXT NOT NULL,"
    " record_id INTEGER NOT NULL,"
    " role TEXT NOT NULL,"
    " upstream_kind TEXT,"
    " upstream_id INTEGER,"
    " state TEXT NOT NULL,"
    # Versao do MATERIAL revisado por decisao: avanca quando a gravacao
    # substitui o que o leitor ve do registro (voz retomada). A decisao e
    # amarrada a versao que o revisor leu — decisao sobre versao antiga e
    # recusada e o conteudo novo nunca fica visivel sem revisao.
    " material_version INTEGER NOT NULL DEFAULT 0,"
    " resolution_reason TEXT,"
    " reviewer_id TEXT,"
    " decided_at DATETIME,"
    " created_at DATETIME NOT NULL,"
    " updated_at DATETIME NOT NULL,"
    " UNIQUE(correction_id, record_kind, record_id))"
)


def ensure_schema(db: Any) -> None:
    """Cria as tabelas do ledger se faltarem. Aditivo; nunca recria banco.

    INTEIRA sob a guarda do banco (revisao M2, ponto 1): da criacao do
    cursor ao `commit()`. Liberar a guarda antes do DDL/commit abria uma
    janela em que outra operacao iniciava a transacao dela na conexao
    compartilhada e via a propria escrita confirmada pelo `commit()` daqui.
    E nunca no meio de transacao alheia: com transacao aberta na conexao,
    nada e criado nem commitado — o schema de quem transaciona ja existe (ou
    a propria transacao o cria) e DDL no meio dela desfaria junto num
    rollback.
    """
    if not hasattr(db, "conn") or storage_prepared(db):
        return
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        cursor = db.conn.cursor()
        cursor.execute(_CORRECTIONS_STATEMENT)
        cursor.execute(_IMPACTS_STATEMENT)
        # Migracao aditiva: bancos criados antes do vinculo decisao<->material
        # ganham a coluna da versao sem recriar tabela (0 = material de quando
        # o impacto entrou na trilha).
        impact_columns = {
            row[1]
            for row in cursor.execute(
                "PRAGMA table_info(derived_correction_impacts)"
            )
        }
        if "material_version" not in impact_columns:
            cursor.execute(
                "ALTER TABLE derived_correction_impacts"
                " ADD COLUMN material_version INTEGER NOT NULL DEFAULT 0"
            )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_derived_corrections_scope ON "
            "derived_corrections(agent_instance, origin_relation_id, status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_derived_correction_impacts_scope ON "
            "derived_correction_impacts(agent_instance, origin_relation_id, state)"
        )
        db.conn.commit()


# ---------------------------------------------------------------------------
# Itens e leituras
# ---------------------------------------------------------------------------


def correction_item(row: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(row)
    item["source_refs"] = normalize_source_refs(
        json.loads(item.pop("source_refs_json") or "[]")
    )
    return item


def impact_item(row: Dict[str, Any]) -> Dict[str, Any]:
    return dict(row)


def correction_by_key(
    db: Any, agent_instance: str, idempotency_key: str
) -> Optional[Dict[str, Any]]:
    ensure_schema(db)
    row = db.conn.execute(
        "SELECT * FROM derived_corrections"
        " WHERE agent_instance = ? AND idempotency_key = ?",
        (agent_instance, str(idempotency_key)),
    ).fetchone()
    return correction_item(dict(row)) if row is not None else None


def correction_by_id(
    db: Any, correction_id: int, *, agent_instance: str, origin_relation_id: str
) -> Dict[str, Any]:
    """Carrega o pedido no escopo; fora do escopo responde sentinela propria.

    Escopo conferido pelas duas carimbos da linha (instancia + Relation):
    pedido de outra instancia/Relation nunca resolve nem vaza existencia
    (`correction_out_of_scope`).
    """
    ensure_schema(db)
    row = db.conn.execute(
        "SELECT * FROM derived_corrections WHERE id = ?", (int(correction_id),)
    ).fetchone()
    if row is None:
        raise ValueError("correction_not_found")
    data = correction_item(dict(row))
    if str(data.get("agent_instance") or "") != str(agent_instance) or str(
        data.get("origin_relation_id") or ""
    ) != str(origin_relation_id or ""):
        logger.warning(
            "derived_corrections: pedido fora do escopo recusado id=%s",
            correction_id,
        )
        raise ValueError("correction_out_of_scope")
    return data


def impacts_for(db: Any, correction_id: int) -> List[Dict[str, Any]]:
    ensure_schema(db)
    rows = db.conn.execute(
        "SELECT * FROM derived_correction_impacts WHERE correction_id = ?"
        " ORDER BY id",
        (int(correction_id),),
    ).fetchall()
    return [impact_item(dict(row)) for row in rows]


def blocked_records(
    db: Any, *, agent_instance: str, origin_relation_id: str, read_only: bool = False
) -> BlockedRecords:
    """Registros do escopo com recuperacao bloqueada (`pending`/`retracted`).

    Regra de uniao: um registro bloqueado por QUALQUER impacto continua
    bloqueado; decisao `retained` de um pedido nunca desbloqueia o bloqueio
    de outro.
    """
    if not read_only:
        ensure_schema(db)
    rows = db.conn.execute(
        "SELECT record_kind, record_id, state FROM derived_correction_impacts"
        " WHERE agent_instance = ? AND origin_relation_id = ?"
        " AND state IN (?, ?)",
        (
            str(agent_instance),
            str(origin_relation_id or ""),
            STATE_PENDING,
            STATE_RETRACTED,
        ),
    ).fetchall()
    blocked: BlockedRecords = {}
    for row in rows:
        key = (str(row["record_kind"]), int(row["record_id"]))
        state = str(row["state"])
        if key not in blocked or state == STATE_RETRACTED:
            blocked[key] = state
    return blocked


def blocked_records_for_instance(db: Any, *, agent_instance: str) -> BlockedRecords:
    """Return blocked records owned by an instance, across its Relations.

    Cycle phase results are instance-owned. A correction submitted through
    one Relation must therefore withhold the result from every other active
    Relation of that same instance.
    """
    ensure_schema(db)
    rows = db.conn.execute(
        "SELECT record_kind, record_id, state FROM derived_correction_impacts"
        " WHERE agent_instance = ? AND state IN (?, ?)",
        (str(agent_instance), STATE_PENDING, STATE_RETRACTED),
    ).fetchall()
    blocked: BlockedRecords = {}
    for row in rows:
        key = (str(row["record_kind"]), int(row["record_id"]))
        state = str(row["state"])
        if key not in blocked or state == STATE_RETRACTED:
            blocked[key] = state
    return blocked


# ---------------------------------------------------------------------------
# Alvo (fonte) no escopo
# ---------------------------------------------------------------------------


def load_target(
    db: Any,
    target_kind: str,
    target_id: int,
    *,
    agent_instance: str,
    origin_relation_id: str,
) -> Dict[str, Any]:
    """Carrega o alvo no escopo com codigos uniformes (sem oraculo proprio).

    Nao encontrado (`correction_target_not_found`) e de outro escopo
    (`correction_target_out_of_scope`) respondem codigos distintos, no mesmo
    padrao dos loaders M1 (`engines/interiority_requests.load_experience`).
    """
    ensure_schema(db)
    if target_kind not in TARGET_KINDS:
        raise ValueError(f"correction_target_kind_unknown:{target_kind}")
    tables = {
        TARGET_KIND_EXPERIENCE: ("interiority_experiences", None),
        TARGET_KIND_QUESTION: ("knowledge_gaps", "question_kind"),
        TARGET_KIND_ELABORATION: ("interiority_elaborations", None),
        TARGET_KIND_CYCLE_PHASE: ("consciousness_loop_phase_results", None),
    }
    table, required_col = tables[target_kind]
    row = db.conn.execute(
        f"SELECT * FROM {table} WHERE id = ?", (int(target_id),)
    ).fetchone()
    if target_kind == TARGET_KIND_CYCLE_PHASE:
        # A phase result can itself be private. Do not distinguish a missing
        # ID from another Relation, a dream, or an unprovable result.
        if row is None:
            raise ValueError("correction_target_not_found")
        data = dict(row)
        try:
            from core.db.relations import require_eligible_relation
            relation = require_eligible_relation(db, str(origin_relation_id))
            refs = json.loads(data.get("source_refs") or "null")
            scoped = (
                relation is not None
                and str(relation.get("agent_instance") or "") == str(agent_instance)
                and str(relation.get("participant_user_id") or "") == str(data.get("source_owner_participant") or "")
                and str(data.get("agent_instance") or "") == str(agent_instance)
                and str(data.get("source_owner_relation") or "") == str(origin_relation_id)
                and data.get("source_refs_complete") == 1
                and "source_privacy_uncertain" in data
                and data.get("source_privacy_uncertain") in (None, 0)
                and data.get("phase") != "dream"
                and isinstance(refs, list) and bool(refs)
                and not phase_sources_may_include_private_dream(
                    db, refs, agent_instance=str(agent_instance),
                    relation_id=str(origin_relation_id),
                    participant_user_id=str(data.get("source_owner_participant") or ""))
                and set(normalize_source_refs(refs)) == set(refs)
            )
            if scoped:
                from core.db.knowledge_question_anchors import verify_anchor_support
                scoped = verify_anchor_support(
                    db, refs, agent_instance=str(agent_instance),
                    relation_id=str(origin_relation_id),
                    participant_user_id=str(data["source_owner_participant"]),
                    read_only=True,
                ).get("supported", False)
        except (AttributeError, TypeError, ValueError, sqlite3.Error) as exc:
            logger.warning("cycle phase correction scope unverifiable: %s", exc)
            scoped = False
        if not scoped:
            raise ValueError("correction_target_not_found")
        return data
    if row is None or (required_col and row[required_col] is None):
        raise ValueError("correction_target_not_found")
    data = dict(row)
    wrong_relation = target_kind != TARGET_KIND_CYCLE_PHASE and str(
        data.get("origin_relation_id") or ""
    ) != str(origin_relation_id or "")
    if str(data.get("agent_instance") or "") != str(agent_instance) or wrong_relation:
        logger.warning(
            "derived_corrections: alvo fora do escopo recusado kind=%s id=%s",
            target_kind,
            target_id,
        )
        raise ValueError("correction_target_out_of_scope")
    return data
