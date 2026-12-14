"""Verificacao de escopo do circuito de interioridade (M2).

Corte M2 da Secao 5.1 do documento mestre: isolamento de instancias e
relacoes no circuito M1, com IDs fornecidos pelo cliente tratados como
**atributos, nunca prova de acesso** (contrato M0, principio 2). O que se
confere aqui e a CONSISTENCIA do cadastro sob a instancia vinculada — nunca
a identidade do participante: `participant_user_id` e alegacao do chamador,
e a autenticacao/autorizacao do principal continua sendo responsabilidade do
adaptador do hospedeiro. Cadastro de Relation nao e autenticacao de
identidade. As duas conferencias, ambas server-side:

* **Instancia vinculada** = a instancia do proprio agente em execucao
  (cadeia canonica `cognitive_agent_instance` / `engines.will_scope.resolve_instance`),
  ou a instancia com que o `InteriorityCircuit` foi construido. Um
  `agent_instance` de cliente que contradiz essa instancia e recusado
  (`agent_instance_authentication_mismatch`); um claim nunca amplia o
  tenancy lido nem escrito.
* **Relation conferida** = a linha de cadastro em `agent_relations` que
  liga (participante, instancia, Relation). Um `relation_id` de cliente so
  resolve escopo quando essa linha existe E o resolvedor canonico
  (`resolve_relation_id`) confirma que ela corresponde ao par (participante,
  instancia) ALEGADO sob a instancia vinculada — verificacao de consistencia
  de cadastro, nao autenticacao de identidade. Resposta externa UNIFORME, sem
  oraculo de existencia: ID inexistente, ID de outro participante e ID de
  outra instancia recusam todos com a sentinela canonica
  `relation_scope_required_for_production`; os mismatches internos
  (`relation_participant_mismatch` / `relation_agent_instance_mismatch`) sao
  normalizados para essa sentinela, nunca expostos. Conferencia impossivel
  (leitor ou resolvedor ausente) recusa
  (`consent_gate_unavailable_for_relation_scope`), nunca consentimento.

Participante sem alegacao nao lido nem produz — e a alegacao, sozinha, nao
autentica ninguem. Neste modulo nada e gravado: as operacoes apenas resolvem
e verificam escopo; a persistencia continua em
`core/db/interiority_store.py` e `core/db/interiority_elaborations.py`.

Fora do escopo: politica de seguranca, transporte/autenticacao de rede do
hospedeiro (camada propria do adaptador) e qualquer acao em producao.
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Tuple

# As dependencias de `core.db.*` sao importadas DENTRO das funcoes que as usam:
# `core/__init__` puxa embeddings/provedores e os consumidores leves da
# verificacao (`engines.will_scope`, testes sem stub de `openai`) precisam
# importa-la sem esse custo.
logger = logging.getLogger(__name__)

# Sentinela canonica de recusa de escopo: espelha literalmente
# `core.db.interiority_store.SCOPE_REQUIRED` (mesma pratica de
# `core/db/relation_scope.py`), mantida como literal para a verificacao ser
# importavel sem `core.__init__`.
SCOPE_REQUIRED = "relation_scope_required_for_production"

# Claim de instancia que contradiz a instancia autenticada: recusa seca, sem
# ampliar o tenancy nem revelar dados de outra instancia.
INSTANCE_AUTH_MISMATCH = "agent_instance_authentication_mismatch"

# Mismatches de posse do resolvedor canonico: internos, nunca externos. A
# resposta de fora e sempre a sentinela canonica (sem oraculo de existencia).
_RELATION_MISMATCH_ERRORS = (
    "relation_participant_mismatch",
    "relation_agent_instance_mismatch",
)

__all__ = [
    "INSTANCE_AUTH_MISMATCH",
    "SCOPE_REQUIRED",
    "authenticated_instance",
    "bind_instance",
    "resolve_verified_origin",
    "verify_relation_claim",
]


def bind_instance(db: Any, explicit: Optional[str] = None) -> str:
    """Fixa a instancia autenticada de um componente server-side (M2).

    O argumento e um vinculo de servidor (o adaptador do hospedeiro escolhe a
    instancia da operacao), nunca um claim de cliente: sem ele vale a cadeia
    canonica do proprio agente em execucao.
    """
    from core.db.cognitive_provenance import cognitive_agent_instance

    return str(explicit or "").strip() or cognitive_agent_instance(db, None)


def authenticated_instance(
    db: Any, *, claimed: Optional[str] = None, bound: Optional[str] = None
) -> str:
    """Instancia autenticada do pedido; o claim do cliente nunca a substitui.

    ``bound`` e a instancia com que o chamador server-side (ex.:
    `InteriorityCircuit`) foi construido; sem ela vale a cadeia canonica do
    proprio agente em execucao. Um claim igual e aceito (o cliente pode
    ecoar a instancia); um claim diferente e recusado.

    Com ``bound`` explicito nada de ``core.db.*` e importado: consumidores
    leves (testes sem stub de ``openai``) verificam sem custo de import.
    """
    base = str(bound or "").strip()
    if not base:
        from core.db.cognitive_provenance import cognitive_agent_instance

        base = cognitive_agent_instance(db, None)
    claim = str(claimed or "").strip()
    if claim and claim != base:
        logger.warning(
            "interiority_scope: claim de instancia recusado claim=%s autenticada=%s",
            claim,
            base,
        )
        raise ValueError(INSTANCE_AUTH_MISMATCH)
    return base


def verify_relation_claim(
    db: Any, *, participant_user_id: str, instance: str, relation_id: Optional[str] = None
) -> Optional[str]:
    """Confere que o `relation_id` alegado e **consistente com o cadastro**.

    Verificacao de consistencia (M2): o claim so resolve quando as duas
    ferramentas de verificacao existem — o leitor de cadastro
    (`get_agent_relation`) e o resolvedor canonico (`resolve_relation_id`) —
    e o resolvedor confirma que a linha corresponde ao par (participante,
    instancia) ALEGADO sob a instancia vinculada. Isso e consistencia de
    cadastro, nao autenticacao de identidade: `participant_user_id` e
    alegacao do chamador e a autenticacao/autorizacao do principal continua
    com o adaptador do hospedeiro. Sem as ferramentas a consistencia nao pode
    ser conferida e o claim e recusado
    (`consent_gate_unavailable_for_relation_scope`): nao verificavel nunca e
    tratado como consentimento (contrato M0, principio 5).

    Resposta externa UNIFORME, sem oraculo de existencia: claim sem cadastro,
    claim de outro participante e claim de outra instancia recusam todos com
    a sentinela canonica (`relation_scope_required_for_production`) —
    identica a ausencia de Relation. A disponibilidade das ferramentas e
    conferida ANTES do cadastro, para que a resposta tambem nao dependa do id.
    Participante VAZIO tambem recusa (mesma sentinela): sem participante nao
    ha posse a conferir, e uma Relation existente nunca resolve so por existir.
    """
    claim = str(relation_id or "").strip() or None
    if claim is None:
        return None
    participant = str(participant_user_id or "").strip()
    if not participant:
        # Sem participante nao ha posse a conferir: uma Relation existente
        # nunca resolve so por existir (fail-closed, sentinela canonica).
        logger.warning("interiority_scope: claim sem participante recusado")
        raise ValueError(SCOPE_REQUIRED)
    reader = getattr(db, "get_agent_relation", None)
    resolver = getattr(db, "resolve_relation_id", None)
    if not callable(reader) or not callable(resolver):
        # Sem o resolvedor canonico a posse (participante/instancia) ficaria
        # SEM conferencia — o id existente jamais resolve so por existir.
        raise ValueError("consent_gate_unavailable_for_relation_scope")
    # These two reads must observe one coherent Relation row. HTTP requests
    # can share the same SQLite connection across worker threads; without the
    # database guard, another cursor can interleave between the lookup and
    # canonical ownership check and make a valid claim appear unregistered.
    from core.db.db_lock import db_lock
    with db_lock(db):
        if reader(claim) is None:
            logger.warning(
                "interiority_scope: relation_id sem cadastro recusado user=%s",
                participant,
            )
            raise ValueError(SCOPE_REQUIRED)
        try:
            resolved = resolver(
                agent_instance=instance,
                participant_user_id=participant,
                relation_id=claim,
            )
        except ValueError:
            # Mismatch de posse (participante/instancia): mesma sentinela da
            # ausencia de cadastro — resposta externa uniforme.
            logger.warning(
                "interiority_scope: relation_id sem posse recusado user=%s",
                participant,
            )
            raise ValueError(SCOPE_REQUIRED) from None
    if str(resolved or "").strip() != claim:
        logger.warning(
            "interiority_scope: relation_id nao resolvido recusado user=%s",
            participant,
        )
        raise ValueError(SCOPE_REQUIRED)
    return claim


def resolve_verified_origin(
    db: Any,
    *,
    participant_user_id: str,
    relation_id: Optional[str] = None,
    origin_class: Optional[str] = None,
    agent_instance: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> Tuple[str, str, Optional[str], str]:
    """Resolve (instancia, origem, Relation, participante) com escopo verificado.

    Ordem fail-closed (M2):

    1. alegacao de participante obrigatoria — sem `participant_user_id` nao
       ha escopo (``relation_scope_required_for_production``); a alegacao
       identifica o escopo, nao autentica o principal (isso e do adaptador);
    2. instancia vinculada (claim que contradiz e recusado);
    3. claim de Relation so vale com consistencia VERIFICADA do cadastro
       (linha existente + correspondencia ao par alegado sob a instancia
       vinculada, conferida pelo resolvedor canonico); qualquer falha de
       conferencia responde a sentinela canonica uniforme;
    4. o restante segue `resolve_cognitive_origin` (proveniencia sem tratar
       Relation ausente como consentimento global), com mismatch de posse
       remapeado para a mesma sentinela uniforme.
    """
    participant = str(participant_user_id or "").strip()
    if not participant:
        raise ValueError(SCOPE_REQUIRED)
    from core.db.cognitive_provenance import resolve_cognitive_origin

    instance = authenticated_instance(db, claimed=agent_instance, bound=bound_instance)
    verified_claim = verify_relation_claim(
        db, participant_user_id=participant, instance=instance, relation_id=relation_id
    )
    try:
        return resolve_cognitive_origin(
            db,
            participant_user_id=participant,
            relation_id=verified_claim,
            origin_class=origin_class,
            agent_instance=instance,
        )
    except ValueError as exc:
        # Corrida entre a verificacao e a resolucao: a resposta externa segue
        # uniforme (nunca oraculo de existencia de Relation alheia).
        if str(exc) in _RELATION_MISMATCH_ERRORS:
            raise ValueError(SCOPE_REQUIRED) from None
        raise
