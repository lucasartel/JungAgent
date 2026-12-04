"""Shared scope helpers for WILL, pressure, and their audit events.

The legacy WILL tables were keyed only by ``user_id``. This mixin adds an
explicit cognitive scope without rewriting historical rows: existing data is
the global state of the current agent instance, while new relation-scoped
records retain their participant boundary.
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple


GLOBAL_SCOPE = "global"
RELATION_SCOPE = "relation"
WILL_SCOPE_KINDS = {GLOBAL_SCOPE, RELATION_SCOPE}
WILL_SCOPED_TABLES = (
    "agent_will_states",
    "agent_will_message_signals",
    "agent_will_pressure_state",
    "agent_will_pulse_events",
    "agent_hobby_artifacts",
)


def table_columns(cursor: sqlite3.Cursor, table: str) -> set[str]:
    """Return SQLite columns for a known internal table."""
    try:
        return {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}
    except sqlite3.DatabaseError:
        return set()


def verify_relation_scope_claim(
    db_manager: Any,
    *,
    participant_user_id: Optional[str],
    agent_instance: Optional[str],
    relation_id: Optional[str],
    bound_instance: Optional[str] = None,
) -> Optional[str]:
    """Verificacao M2 do claim de Relation usado por escopos de diagnostico.

    Reusa a verificacao canonica do circuito (`engines.interiority_scope`):
    o claim so resolve quando a linha de cadastro em `agent_relations` e
    consistente com o par ALEGADO (participante, instancia) sob a instancia
    vinculada. Isso e consistencia de cadastro, nao autenticacao de
    identidade. Toda recusa — claim sem cadastro, de outro participante ou de
    outra instancia — responde a MESMA sentinela canonica
    (`relation_scope_required_for_production`), sem oraculo de existencia;
    sem as ferramentas de verificacao o claim e recusado
    (`consent_gate_unavailable_for_relation_scope`). Nada e gravado aqui.

    Duas garantias contratuais (revisao M2/R3a):

    - **participante vazio recusa** — sem participante nao ha posse a
      conferir, e uma Relation existente NUNCA resolve so por existir
      (sentinela canonica uniforme);
    - **a instancia vinculada no servidor nunca e substituida pela
      recebida** — `bound_instance` (ou, sem ele, o binding do `db_manager` /
      cadeia canonica) e o vinculo de servidor; `agent_instance` e claim, e
      uma alegacao que contradiz o vinculo e recusada
      (`agent_instance_authentication_mismatch`), mesmo quando a Relation
      alegada existe e e valida na instancia alegada.
    """
    claim = str(relation_id or "").strip() or None
    if claim is None:
        return None
    from engines.interiority_scope import (
        SCOPE_REQUIRED,
        authenticated_instance,
        verify_relation_claim,
    )

    participant = str(participant_user_id or "").strip()
    if not participant:
        # Fail-closed: sem participante o par (participante, instancia) nao
        # pode ser conferido e o claim nunca resolve so por existir.
        raise ValueError(SCOPE_REQUIRED)
    bound = resolve_instance(
        bound_instance or getattr(db_manager, "agent_instance", None)
    )
    instance = authenticated_instance(
        db_manager, claimed=str(agent_instance or ""), bound=bound
    )
    return verify_relation_claim(
        db_manager,
        participant_user_id=participant,
        instance=instance,
        relation_id=claim,
    )


def scope_context(
    db_manager: Any,
    *,
    agent_instance: Optional[str] = None,
    relation_id: Optional[str] = None,
    scope_kind: Optional[str] = None,
    resolve_participant_user_id: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """Normalize a WILL scope while retaining compatibility with lightweight DBs.

    ``bound_instance`` e o vinculo de SERVIDOR da operacao (o chamador
    server-side escolhe a instancia); ``agent_instance`` e o valor recebido,
    usado como tenancy da operacao e, quando ha claim de Relation, conferido
    como CLAIM contra o vinculo (uma alegacao que contradiz o vinculo e
    recusada com ``agent_instance_authentication_mismatch``).
    """
    resolver = getattr(db_manager, "resolve_will_scope", None)
    if callable(resolver):
        return resolver(
            agent_instance=agent_instance,
            relation_id=relation_id,
            scope_kind=scope_kind,
            resolve_participant_user_id=resolve_participant_user_id,
            bound_instance=bound_instance,
        )

    instance = resolve_instance(
        bound_instance or agent_instance or getattr(db_manager, "agent_instance", None)
    )
    resolved_relation_id = str(relation_id).strip() if relation_id else None
    if resolved_relation_id:
        # Claim do chamador: so resolve com verificacao M2 de cadastro sob a
        # instancia vinculada (fail-closed, sentinela canonica uniforme).
        resolved_relation_id = verify_relation_scope_claim(
            db_manager,
            participant_user_id=resolve_participant_user_id,
            agent_instance=agent_instance,
            bound_instance=bound_instance,
            relation_id=resolved_relation_id,
        )
    elif resolve_participant_user_id:
        relation_resolver = getattr(db_manager, "resolve_relation_id", None)
        if callable(relation_resolver):
            resolved_relation_id = relation_resolver(
                agent_instance=instance,
                participant_user_id=str(resolve_participant_user_id),
            )
    resolved_kind = (scope_kind or (RELATION_SCOPE if resolved_relation_id else GLOBAL_SCOPE)).strip().lower()
    if resolved_kind not in WILL_SCOPE_KINDS:
        raise ValueError(f"invalid_will_scope_kind:{scope_kind}")
    if resolved_kind == RELATION_SCOPE and not resolved_relation_id:
        raise ValueError("relation_id_required_for_relation_scope")
    if resolved_kind == GLOBAL_SCOPE:
        resolved_relation_id = None
    return {
        "agent_instance": instance,
        "relation_id": resolved_relation_id,
        "scope_kind": resolved_kind,
    }


def resolve_instance(agent_instance: Optional[str]) -> str:
    """Canonical agent-instance resolution (same chain as the scope migration).

    ``HybridDatabaseManager`` does not expose an ``agent_instance`` attribute,
    so callers must not rely on attribute access alone — falling through to
    ``AGENT_INSTANCE`` keeps read and migration sides consistent (C12g).
    """
    return (agent_instance or os.getenv("AGENT_INSTANCE") or "jung_v1").strip()


def scope_where_clause(
    cursor: sqlite3.Cursor,
    table: str,
    scope: Dict[str, Optional[str]],
) -> Tuple[str, list[Any]]:
    """Build an additive WHERE fragment only for columns available in this DB."""
    columns = table_columns(cursor, table)
    clauses = []
    params: list[Any] = []
    if "agent_instance" in columns and scope.get("agent_instance"):
        clauses.append("agent_instance = ?")
        params.append(scope["agent_instance"])
    if "scope_kind" in columns and scope.get("scope_kind"):
        clauses.append("scope_kind = ?")
        params.append(scope["scope_kind"])
    if scope.get("scope_kind") == RELATION_SCOPE and "relation_id" in columns:
        clauses.append("relation_id = ?")
        params.append(scope.get("relation_id"))
    return (" AND " + " AND ".join(clauses), params) if clauses else ("", [])


def instance_where_clause(
    cursor: sqlite3.Cursor,
    table: str,
    agent_instance: Optional[str],
) -> Tuple[str, list[Any]]:
    """Instance-tenancy clause only (no scope_kind/relation filters), for
    readers that must not cross ``agent_instance`` boundaries (C12g)."""
    return scope_where_clause(
        cursor,
        table,
        {
            "agent_instance": resolve_instance(agent_instance),
            "relation_id": None,
            "scope_kind": None,
        },
    )


def will_visibility_scope(
    cursor: sqlite3.Cursor,
    table: str,
    *,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    relation_column: str = "relation_id",
    prefix: str = "",
) -> Tuple[str, list[Any]]:
    """Escopo de leitura do Will (C12c8): quarentena legacy quando global
    (somente residuos sem Relation — nunca recai na Relation privada),
    Relation ESTRITA quando o caller ja normalizou o escopo relacional
    (mesma semantica do `_dream_read_scope`), instancia canonica sempre
    (linhas legadas sem carimbo ficam visiveis). PRAGMA-aware: tabelas sem
    as colunas continuam funcionando em bancos pre-migracao.

    Retorno no formato ``" AND ..."`` para composicao em queries existentes.
    """
    columns = table_columns(cursor, table)
    clauses: list[str] = []
    params: list[Any] = []
    if relation_column in columns:
        if relation_id:
            clauses.append(f"{prefix}{relation_column} = ?")
            params.append(str(relation_id))
        else:
            clauses.append(f"{prefix}{relation_column} IS NULL")
    if "agent_instance" in columns:
        clauses.append(
            f"({prefix}agent_instance = ? OR {prefix}agent_instance IS NULL)"
        )
        params.append(resolve_instance(agent_instance))
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def scoped_insert_columns(
    cursor: sqlite3.Cursor,
    table: str,
    base_columns: Sequence[str],
    base_values: Iterable[Any],
    scope: Dict[str, Optional[str]],
) -> Tuple[list[str], list[Any]]:
    """Append scope values when running against a migrated schema."""
    columns = list(base_columns)
    values = list(base_values)
    available = table_columns(cursor, table)
    for column in ("agent_instance", "relation_id", "scope_kind"):
        if column in available:
            columns.append(column)
            values.append(scope.get(column))
    return columns, values


class WillScopeDatabaseMixin:
    """Applies the additive SQLite migration for the WILL scope boundary."""

    def _init_will_scope_schema(self) -> None:
        cursor = self.conn.cursor()
        instance = (getattr(self, "agent_instance", None) or os.getenv("AGENT_INSTANCE") or "jung_v1").strip()

        for table in WILL_SCOPED_TABLES:
            cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
            if not cursor.fetchone():
                continue
            for column_definition in (
                "agent_instance TEXT",
                "relation_id TEXT",
                "scope_kind TEXT NOT NULL DEFAULT 'global'",
            ):
                try:
                    cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column_definition}")
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        raise
            cursor.execute(
                f"UPDATE {table} SET agent_instance = ? WHERE agent_instance IS NULL OR agent_instance = ''",
                (instance,),
            )
            cursor.execute(
                f"UPDATE {table} SET scope_kind = ? WHERE scope_kind IS NULL OR scope_kind = ''",
                (GLOBAL_SCOPE,),
            )
            cursor.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_scope "
                f"ON {table}(agent_instance, scope_kind, relation_id, created_at DESC)"
            )

        self.conn.commit()

    def resolve_will_scope(
        self,
        *,
        agent_instance: Optional[str] = None,
        relation_id: Optional[str] = None,
        scope_kind: Optional[str] = None,
        resolve_participant_user_id: Optional[str] = None,
        bound_instance: Optional[str] = None,
    ) -> Dict[str, Optional[str]]:
        instance = resolve_instance(
            bound_instance or agent_instance or getattr(self, "agent_instance", None)
        )
        resolved_relation_id = str(relation_id).strip() if relation_id else None
        if resolved_relation_id:
            # Claim do chamador (contrato M2): so resolve com consistencia de
            # cadastro VERIFICADA sob a instancia vinculada; claim sem
            # cadastro, de outro participante ou de outra instancia responde a
            # sentinela canonica uniforme (sem oraculo de existencia). A
            # elegibilidade (status/consentimento) continua com o gate canonico
            # dos fluxos que a exigem (`require_eligible_relation`).
            resolved_relation_id = verify_relation_scope_claim(
                self,
                participant_user_id=resolve_participant_user_id,
                agent_instance=agent_instance,
                bound_instance=bound_instance,
                relation_id=resolved_relation_id,
            )
        elif resolve_participant_user_id:
            resolver = getattr(self, "resolve_relation_id", None)
            if callable(resolver):
                resolved_relation_id = resolver(
                    agent_instance=instance,
                    participant_user_id=str(resolve_participant_user_id),
                )

        resolved_kind = (scope_kind or (RELATION_SCOPE if resolved_relation_id else GLOBAL_SCOPE)).strip().lower()
        if resolved_kind not in WILL_SCOPE_KINDS:
            raise ValueError(f"invalid_will_scope_kind:{scope_kind}")
        if resolved_kind == RELATION_SCOPE and not resolved_relation_id:
            raise ValueError("relation_id_required_for_relation_scope")
        if resolved_kind == GLOBAL_SCOPE:
            resolved_relation_id = None

        return {
            "agent_instance": instance,
            "relation_id": resolved_relation_id,
            "scope_kind": resolved_kind,
        }


def dream_scope_clause(
    db_manager: Any,
    *,
    user_id: str,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    allow_relation_resolution: bool = False,
) -> tuple[str, list[Any]]:
    """Leitura de sonho do Will com escopo EXPLICITO (C12c/P1).

    Por padrao e estrito (``allow_relation_resolution=False``), como no Will:
    ``scope_context`` ja normalizou o escopo, entao ``relation_id=None``
    significa fluxo GLOBAL (somente residuos sem Relation de origem) e
    ``relation_id`` definido significa o escopo daquela Relation
    (verificado/revogavel). Revogado ou inelegivel: fail-closed, sem residuo.

    ``allow_relation_resolution=True`` e a visibilidade PESSOAL do usuario
    (diario/entrega da propria Relation), onde a Relation cadastrada pode ser
    resolvida — nunca use em fluxos cross-Relation (blog, dashboards, Will).
    """
    dream_scope = getattr(db_manager, "_dream_read_scope", None)
    if callable(dream_scope):
        try:
            clause, clause_params = dream_scope(
                user_id=user_id,
                relation_id=relation_id,
                agent_instance=agent_instance,
                allow_relation_resolution=allow_relation_resolution,
            )
        except Exception:
            return "1 = 0", []
    else:
        from core.db.relation_scope import legacy_quarantine_clause

        clause, clause_params = legacy_quarantine_clause(
            db_manager.conn.cursor(),
            table="agent_dreams",
            relation_column="origin_relation_id",
            agent_instance=agent_instance,
        )
    clause = clause.strip()
    if clause.upper().startswith("AND "):
        clause = clause[4:].strip()
    return (clause or "1 = 1"), list(clause_params)
