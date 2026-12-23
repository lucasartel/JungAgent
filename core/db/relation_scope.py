"""Escopo de Relation para consultas SQL brutas (C12g — PR-B).

Consumidores que montam SQL direto — sem passar pelos mixins de ``core/db`` —
usam este modulo para nunca ler nem produzir conteudo de Relation sem
verificacao de elegibilidade. A politica e a do gate canonico:

- Relation resolvida so proceed quando ``active`` com consentimento ``granted``
  (``relation_not_eligible:...`` caso contrario);
- elegibilidade nao verificavel nunca e tratada como consentimento
  (``consent_gate_unavailable_for_relation_scope``);
- participante sem Relation resolvida nao le nada (escopo vazio) e nao produz
  (``relation_scope_required_for_production``); o admin legado mantem a
  quarentena ``relation_id IS NULL``.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence, Tuple

from core.db.relations import RelationsDatabaseMixin, require_eligible_relation

logger = logging.getLogger(__name__)


class RawConnectionRelationsAPI(RelationsDatabaseMixin):
    """API canonica de Relations sobre uma conexao SQLite crua."""

    def __init__(self, conn: Any, agent_instance: Optional[str] = None) -> None:
        self.conn = conn
        if agent_instance:
            self.agent_instance = str(agent_instance)


def relations_api(db: Any, *, agent_instance: Optional[str] = None) -> Any:
    """O proprio ``db`` quando ja expoe a API canonica; senao um adaptador sobre ``db.conn``."""
    if callable(getattr(db, "resolve_relation_id", None)) and callable(
        getattr(db, "get_agent_relation", None)
    ):
        return db
    return RawConnectionRelationsAPI(
        getattr(db, "conn", db), agent_instance=agent_instance
    )


@dataclass(frozen=True)
class RelationQueryScope:
    """Escopo fail-closed para SQL bruto; ``denied`` carrega a sentinela de recusa."""

    relation_id: Optional[str] = None
    legacy_admin: bool = False
    denied: Optional[str] = None

    @property
    def allowed(self) -> bool:
        return self.denied is None

    def require_production(self) -> "RelationQueryScope":
        """Produtores: participante sem Relation elegivel e recusado."""
        if self.denied:
            raise ValueError(self.denied)
        return self

    def sql(
        self, columns: Sequence[str], *, relation_column: str = "relation_id"
    ) -> Tuple[str, List[Any]]:
        """Fragmento SQL fail-closed para tabelas com coluna de escopo.

        Tabela legada sem a coluna mantem o comportamento atual (somente o
        filtro de usuario que a consulta ja tem) — a dimensao de Relation
        passa a existir nas migracoes de schema.
        """
        if self.denied:
            return " AND 1 = 0", []
        if relation_column not in set(columns):
            return "", []
        if self.relation_id:
            return f" AND {relation_column} = ?", [self.relation_id]
        return f" AND {relation_column} IS NULL", []


def _legacy_admin_allowed(user_id: str, admin_user_id: Optional[str]) -> bool:
    if admin_user_id is None:
        try:
            from instance_config import ADMIN_USER_ID

            admin_user_id = ADMIN_USER_ID
        except ImportError:
            return False
    return str(user_id) == str(admin_user_id)


def resolve_relation_query_scope(
    db: Any,
    user_id: str,
    *,
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    admin_user_id: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> RelationQueryScope:
    """Resolve + verifica a Relation de ``user_id`` para consultas brutas.

    Inelegivel ou nao verificavel recusa a execucao; participante sem
    Relation resolvida recebe escopo vazio (leituras) ou recusa
    (``require_production``); o admin legado cai na quarentena.

    Contrato M2: um ``relation_id`` de cliente so resolve com consistencia de
    cadastro VERIFICADA sob a instancia vinculada (reuso de
    ``engines.interiority_scope.verify_relation_claim``). Claim sem cadastro,
    de outro participante ou de outra instancia recebe a MESMA resposta da
    ausencia de Relation (``relation_scope_required_for_production``) — sem
    oraculo de existencia — e a posse nao verificavel recusa
    (``consent_gate_unavailable_for_relation_scope``). Participante VAZIO
    tambem recusa: sem participante nao ha posse a conferir.

    Instancia: a vinculada NO SERVIDOR (``bound_instance`` do chamador
    server-side, ou o binding do ``db`` / cadeia canonica) nunca e
    substituida pela recebida — ``agent_instance`` e CLAIM, e uma alegacao
    que contradiz o vinculo recusa com ``agent_instance_authentication_mismatch``
    (leitor com envelope fechado ``1 = 0``; produtor recusa em
    ``require_production``), mesmo quando a Relation alegada existe e e
    valida na instancia alegada.
    """
    from core.db.cognitive_provenance import cognitive_agent_instance
    from engines.interiority_scope import (
        INSTANCE_AUTH_MISMATCH,
        authenticated_instance,
        verify_relation_claim,
    )

    bound = str(bound_instance or "").strip() or cognitive_agent_instance(db, None)
    api = relations_api(db, agent_instance=bound)
    # O claim de instancia so e conferido quando ha claim de Relation (o par
    # alegado), como em `engines.will_scope`; sem claim, o valor recebido
    # preserva a semantica de "instancia pedida" do resolvedor canonico.
    if str(relation_id or "").strip():
        try:
            instance = authenticated_instance(
                db, claimed=str(agent_instance or ""), bound=bound
            )
        except ValueError as exc:
            if str(exc) != INSTANCE_AUTH_MISMATCH:
                raise
            return RelationQueryScope(denied=INSTANCE_AUTH_MISMATCH)
        try:
            relation_id = verify_relation_claim(
                api,
                participant_user_id=str(user_id),
                instance=instance,
                relation_id=relation_id,
            )
        except ValueError as exc:
            if str(exc) != "relation_scope_required_for_production":
                raise
            # Mesma resposta da ausencia de Relation: o leitor segue com
            # escopo vazio e o produtor recusa em ``require_production``.
            return RelationQueryScope(
                denied="relation_scope_required_for_production"
            )
    try:
        resolved = api.resolve_relation_id(
            agent_instance=agent_instance,
            participant_user_id=str(user_id),
            relation_id=relation_id,
        )
    except sqlite3.Error as exc:
        if _legacy_admin_allowed(user_id, admin_user_id):
            # O admin legado segue permitido mesmo sem a API de Relations.
            return RelationQueryScope(legacy_admin=True)
        raise ValueError("consent_gate_unavailable_for_relation_scope") from exc
    except ValueError:
        # Corrida entre a verificacao e a resolucao: resposta externa uniforme
        # (nunca oraculo de existencia de Relation alheia).
        return RelationQueryScope(denied="relation_scope_required_for_production")
    if resolved:
        require_eligible_relation(api, str(resolved))
        return RelationQueryScope(relation_id=str(resolved))
    if _legacy_admin_allowed(user_id, admin_user_id):
        return RelationQueryScope(legacy_admin=True)
    reader = getattr(api, "get_agent_relation", None)
    if not callable(reader):
        return RelationQueryScope(denied="consent_gate_unavailable_for_relation_scope")
    return RelationQueryScope(denied="relation_scope_required_for_production")


@dataclass(frozen=True)
class PersonalExportScope:
    """Escopo fail-closed dos exports pessoais (C12c2). ``status`` é
    ``relation`` (Relation elegível verificada) ou ``no_relation`` (ausência
    GENUÍNA de cadastro — única entrada da regra de legado)."""

    relation_id: Optional[str] = None
    status: str = "no_relation"


def resolve_personal_export_scope(
    db: Any,
    user_id: str,
    *,
    agent_instance: Optional[str] = None,
) -> PersonalExportScope:
    """Resolve o escopo pessoal de exports com fail-CLOSED (revisão C12c2/P1).

    Três estados, nunca ambíguos:

    - Relation elegível verificada → escopo ``relation``;
    - ausência GENUÍNA de cadastro (nenhuma Relation registrada para o par
      instância/usuário) → ``no_relation``; só este caso segue a regra de
      legado (linhas sem Relation);
    - Relation revogada/pausada/sem consentimento OU elegibilidade não
      verificável (API de Relations indisponível, erro de leitura, instância
      não resolvível) → RECUSA via ``ValueError`` com a sentinela canônica.

    Nunca degrada para o escopo legado em caso de falha: em produção as
    linhas sem Relation incluem material de origem não classificada
    (work_reading/work), e o diagnóstico/export não pode lê-las quando a
    Relation do usuário não está elegível ou não pôde ser verificada.
    """
    api = relations_api(db, agent_instance=agent_instance)
    reader = getattr(api, "get_agent_relation", None)
    if not callable(reader):
        raise ValueError("consent_gate_unavailable_for_relation_scope")
    try:
        from engines.will_scope import resolve_instance

        instance = resolve_instance(agent_instance)
    except ImportError:
        instance = (agent_instance or "").strip()
    if not instance:
        raise ValueError("consent_gate_unavailable_for_relation_scope")
    try:
        resolved = api.resolve_relation_id(
            agent_instance=instance,
            participant_user_id=str(user_id),
        )
    except sqlite3.Error as exc:
        raise ValueError("consent_gate_unavailable_for_relation_scope") from exc
    if not resolved:
        # Consulta bem-formada e sem nenhum cadastro: ausência genuína.
        return PersonalExportScope(relation_id=None, status="no_relation")
    require_eligible_relation(api, str(resolved))
    return PersonalExportScope(relation_id=str(resolved), status="relation")


def _is_default_instance(instance: str) -> bool:
    if not instance:
        return False
    try:
        import instance_config

        default_instance = str(
            getattr(instance_config, "DEFAULT_AGENT_INSTANCE", "") or ""
        ).strip()
    except ImportError:
        return False
    return bool(default_instance and instance == default_instance)


def _append_instance_clause(
    cols: set[str],
    parts: list[str],
    params: list[Any],
    *,
    agent_instance: Optional[str],
    prefix: str,
) -> None:
    if agent_instance is not None:
        instance = str(agent_instance).strip()
    else:
        try:
            from engines.will_scope import resolve_instance

            instance = resolve_instance(None)
        except ImportError:
            instance = ""
    is_default = _is_default_instance(instance)
    if "agent_instance" in cols:
        if instance:
            if is_default:
                parts.append(f"({prefix}agent_instance = ? OR {prefix}agent_instance IS NULL)")
            else:
                parts.append(f"{prefix}agent_instance = ?")
            params.append(instance)
        else:
            parts.append("1 = 0")
    elif not is_default:
        parts.append("1 = 0")


def legacy_quarantine_clause(
    cursor: Any,
    *,
    table: str = "conversations",
    relation_column: str = "relation_id",
    agent_instance: Optional[str] = None,
    prefix: str = "",
    include_instance: bool = True,
) -> tuple[str, list[Any]]:
    """Admin-legacy quarantine for raw readers (C12c): only relation-less rows
    of the current instance stay visible.

    Content stamped with an origin Relation never enters legacy-global
    streams (identity consolidation, blog feed, dashboards, Will inputs).
    Legacy rows with ``agent_instance IS NULL`` remain visible only to the
    default instance; non-default instances apply a strict equality filter and
    fail closed (``1 = 0``) when the table lacks ``agent_instance``.
    """
    cursor.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cursor.fetchall()}
    parts: list[str] = []
    params: list[Any] = []
    if relation_column in cols:
        parts.append(f"{prefix}{relation_column} IS NULL")
    if include_instance:
        _append_instance_clause(
            cols, parts, params, agent_instance=agent_instance, prefix=prefix
        )
    return (" AND " + " AND ".join(parts)) if parts else "", params


def personal_scope_clause(
    cursor: Any,
    *,
    table: str = "conversations",
    relation_column: str = "relation_id",
    relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None,
    prefix: str = "",
    include_instance: bool = True,
) -> tuple[str, list[Any]]:
    """Visibilidade PESSOAL do usuario (C12c2/P1): sem Relation OU a Relation
    verificada do proprio usuario.

    Uso restrito a consultas do proprietario sobre os proprios dados
    (diagnosticos e exports do research lab, diario/entrega). Cada linha
    retornada DEVE ser rotulada com o escopo real (``relation`` /
    ``no_relation``): ``relation_id IS NULL`` nao comprova origem global —
    pode ser material de origem nao classificada (work_reading/work — o
    origin_class do tenancy Work existe desde o C12c4; NULL segue sem
    classificar). Nunca use em fluxos cross-Relation
    (blog, Will, consolidacao de identidade) — ai vale a quarentena estrita.

    ``relation_id`` deve vir ja verificado (ex. ``resolve_relation_query_scope``);
    sem Relation resolvida o escopo cai para as linhas sem Relation.
    """
    cursor.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cursor.fetchall()}
    parts: list[str] = []
    params: list[Any] = []
    if relation_column in cols:
        if relation_id:
            parts.append(f"({prefix}{relation_column} IS NULL OR {prefix}{relation_column} = ?)")
            params.append(str(relation_id))
        else:
            parts.append(f"{prefix}{relation_column} IS NULL")
    if include_instance:
        _append_instance_clause(
            cols, parts, params, agent_instance=agent_instance, prefix=prefix
        )
    return (" AND " + " AND ".join(parts)) if parts else "", params


def personal_read_clause(
    cursor: Any,
    db: Any,
    user_id: str,
    *,
    table: str = "conversations",
    relation_column: str = "relation_id",
    agent_instance: Optional[str] = None,
    prefix: str = "",
) -> Tuple[str, List[Any]]:
    """Visibilidade pessoal pronta para SQL por usuario (C12f).

    Resolve e verifica a Relation do usuario (fail-closed) e devolve a
    clausula de ``personal_scope_clause`` para a tabela. Recusa de gate ou
    de escopo vira ``AND 1 = 0``: a leitura nunca derruba o chamador nem
    enxerga conteudo de outra Relation (nem o legado sem Relation de um
    participante sem cadastro elegivel).
    """
    try:
        scope = resolve_relation_query_scope(
            db, user_id, agent_instance=agent_instance
        )
    except ValueError as exc:
        logger.warning("personal_read_clause: escopo recusado para %s: %s", user_id, exc)
        return " AND 1 = 0", []
    if not scope.allowed:
        return " AND 1 = 0", []
    return personal_scope_clause(
        cursor,
        table=table,
        relation_column=relation_column,
        relation_id=scope.relation_id,
        agent_instance=agent_instance,
        prefix=prefix,
    )
