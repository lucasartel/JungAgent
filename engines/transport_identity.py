"""Fronteira de autenticacao do transporte do circuito de interioridade (M2, item 4).

O QUE esta fronteira prova: que o chamador apresentou uma CREDENCIAL valida,
emitida server-side sob um vinculo VERIFICADO de cadastro — (instancia,
Relation, participante). A credencial e a unica prova aceita. Os IDs do
payload (`agent_instance`, `participant_user_id`, `relation_id`) sao CLAIMS:
conferidos contra o vinculo da credencial, nunca autenticam por si (contrato
M0, principio 2 e Secao 6; mestre, Secao 5.1: "IDs fornecidos pelo cliente
nao bastam para provar acesso").

O QUE ela NAO prova: a identidade real do participante humano/agente por tras
da conexao. Isso exige que o hospedeiro apresente a credencial DO participante
em cada pedido, e essa capacidade NAO esta comprovada no OpenBot — ver
`docs/M2_AUTENTICACAO_TRANSPORTE.md`. Enquanto nao estiver, a integracao
permanece FECHADA e a autenticacao efetiva NAO e declarada demonstrada: o que
existe aqui e a fronteira fail-closed que recusa todo pedido sem prova
confiavel.

Ordem fail-closed de `admit_transport_request` (a unica porta de entrada):

1. nenhuma prova apresentada -> `transport_identity_required`;
2. prova apresentada mas nao confiavel (segredo desconhecido, revogado,
   expirado, fora dos limites de tamanho) -> `transport_identity_unproven`:
   TODAS respondem a MESMA sentinela, sem revelar qual falhou;
3. claims que contradizem o vinculo da credencial -> instancia
   `agent_instance_authentication_mismatch` (mesma sentinela de
   `engines/interiority_scope`); participante ou Relation
   `relation_scope_required_for_production` (sentinela canonica de escopo,
   uniforme, sem oraculo de existencia);
4. o vinculo segue conferido no cadastro (mesma porta de
   `engines/interiority_scope.verify_relation_claim`): a credencial caduca
   junto com o cadastro — Relation removida ou remanejada recusa mesmo com
   credencial valida;
5. so entao o `TransportIdentity` verificado e devolvido — e so com ele o
   chamador chama o circuito (`identity.claims()`).

Toda recusa vira linha auditavel (`core/db/transport_credentials.record_access_event`),
com a PRESENCA dos claims e sem segredo (contrato M0, Secao 6.4): o valor do
claim e dado arbitrario do cliente — pode carregar o proprio segredo ou texto
privado — e nunca e persistido nem logado. Nada mais e
gravado por este modulo; o conteudo continua no circuito
(`engines/interiority_circuit.py`).

Fora do escopo: politica de seguranca, autorizacao de conteudo (continua
fail-closed no circuito: `require_eligible_relation`), adaptador do hospedeiro
(M3), emissao em producao e qualquer efeito externo.
"""
from __future__ import annotations

import hmac
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Nenhuma prova apresentada.
TRANSPORT_IDENTITY_REQUIRED = "transport_identity_required"

# Prova apresentada mas nao confiavel: sentinela UNIFORME para segredo
# desconhecido, revogado, expirado ou fora dos limites — nunca revela qual
# falhou (sem oraculo de existencia de credencial alheia).
TRANSPORT_IDENTITY_UNPROVEN = "transport_identity_unproven"

# Espelham os literais de `engines/interiority_scope` (mesma pratica de
# `core/db/relation_scope.py`): sentinela de claim de instancia e sentinela
# canonica de escopo, mantidas como literais para a fronteira ser importavel
# sem `core.__init__`.
SCOPE_REQUIRED = "relation_scope_required_for_production"
INSTANCE_AUTH_MISMATCH = "agent_instance_authentication_mismatch"

# Limites do segredo apresentado (contrato M0, incerteza I8): payload curto e
# limitado; o segredo legitimo e `secrets.token_urlsafe(32)` (43 chars).
MIN_SECRET_CHARS = 16
MAX_SECRET_CHARS = 256

# TTL so e aceito positivo: expiracao e recusa, nunca extensao retroativa.
MIN_TTL_SECONDS = 1

__all__ = [
    "INSTANCE_AUTH_MISMATCH",
    "MIN_SECRET_CHARS",
    "MAX_SECRET_CHARS",
    "SCOPE_REQUIRED",
    "TRANSPORT_IDENTITY_REQUIRED",
    "TRANSPORT_IDENTITY_UNPROVEN",
    "TransportIdentity",
    "admit_transport_request",
    "issue_transport_credential",
    "revoke_transport_credential",
]


@dataclass(frozen=True)
class TransportIdentity:
    """Vinculo VERIFICADO de um pedido admitido — a unica identidade usavel.

    Os campos vem SEMPRE da credencial (cadastro server-side), nunca do
    payload do cliente. `claims()` devolve os atributos para as operacoes do
    contrato (M0, Secao 4); nada aqui prova a identidade humana por tras da
    conexao (ver docstring do modulo).
    """

    agent_instance: str
    participant_user_id: str
    relation_id: str
    credential_id: str

    def claims(self) -> Dict[str, str]:
        return {
            "agent_instance": self.agent_instance,
            "participant_user_id": self.participant_user_id,
            "relation_id": self.relation_id,
        }


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _parse_time(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        # Data ilegivel nunca e "sem expiracao": tratada como ja expirada,
        # para o comparador recusar (fail-closed).
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _verify_binding(db: Any, *, instance: str, participant: str, relation: str) -> None:
    """O vinculo (instancia, Relation, participante) segue conferido no cadastro.

    Reuso direto da porta canonica de `engines/interiority_scope`: mesmas
    sentinelas, mesma resposta uniforme, mesma regra de fail-closed quando as
    ferramentas de cadastro faltam. Chamada na emissao E em toda admissao —
    a credencial caduca junto com o cadastro.
    """
    from core.db.db_lock import db_lock
    from engines.interiority_scope import verify_relation_claim

    with db_lock(db):
        verify_relation_claim(
            db, participant_user_id=participant, instance=instance, relation_id=relation
        )


def issue_transport_credential(
    db: Any,
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: str,
    issued_by: str = "core",
    ttl_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """Emite a credencial de transporte sob um vinculo VERIFICADO (server-side).

    Quem emite e o nucleo ou o adaptador do hospedeiro (contrato M0, Secao 6.1)
    — nunca o cliente: o segredo e gerado aqui, opaco e devolvido **UMA unica
    vez** (`secret`); no banco so ha o hash. Vinculo incompleto ou sem
    consistencia de cadastro e recusado ANTES de qualquer segredo existir
    (mesma sentinela canonica de escopo): nada de credencial para trio
    inexistente ou misturado.

    `ttl_seconds` e opcional e so aceito positivo; sem ele, a credencial vale
    ate ser revogada. A revogacao (`revoke_transport_credential`) e a unica
    forma de encerrar.
    """
    from core.db.transport_credentials import insert_credential, secret_fingerprint

    instance = str(agent_instance or "").strip()
    participant = str(participant_user_id or "").strip()
    relation = str(relation_id or "").strip()
    if not instance or not participant or not relation:
        # Vinculo incompleto nunca vira prova: a credencial so existe para o
        # trio (instancia, Relation, participante) conferido no cadastro.
        logger.warning("transport_identity: emissao sem vinculo completo recusada")
        raise ValueError(SCOPE_REQUIRED)
    if ttl_seconds is not None and int(ttl_seconds) < MIN_TTL_SECONDS:
        raise ValueError("invalid_ttl_seconds")
    _verify_binding(db, instance=instance, participant=participant, relation=relation)

    secret = secrets.token_urlsafe(32)
    credential_id = "tc_" + uuid.uuid4().hex
    issued_at = _now_iso()
    expires_at = None
    if ttl_seconds is not None:
        expires_at = (_now() + timedelta(seconds=int(ttl_seconds))).isoformat()
    row = insert_credential(
        db,
        credential_id=credential_id,
        agent_instance=instance,
        participant_user_id=participant,
        relation_id=relation,
        secret_hash=secret_fingerprint(secret),
        issued_by=str(issued_by or "core").strip() or "core",
        issued_at=issued_at,
        expires_at=expires_at,
    )
    logger.info(
        "transport_identity: credencial emitida credential_id=%s instance=%s relation=%s",
        credential_id,
        instance,
        relation,
    )
    # O segredo bruto so existe NESTA resposta (nunca gravado nem logado).
    return {**row, "secret": secret}


def revoke_transport_credential(db: Any, credential_id: str) -> bool:
    """Revoga a credencial; a admissao dela passa a recusar na hora.

    `False` quando ja estava revogada (revogacao nunca reativa nada).
    """
    from core.db.transport_credentials import revoke_credential

    revoked = revoke_credential(db, str(credential_id or "").strip())
    logger.info(
        "transport_identity: revogacao de credencial credential_id=%s resultado=%s",
        str(credential_id or "").strip(),
        revoked,
    )
    return revoked


def _record_denied(
    db: Any,
    reason: str,
    *,
    credential_id: Optional[str] = None,
    claimed_instance: Optional[str] = None,
    claimed_participant: Optional[str] = None,
    claimed_relation_id: Optional[str] = None,
) -> None:
    """Audita a recusa (contrato M0, Secao 6.4); falha aqui nunca desbloqueia.

    So a PRESENCA de cada claim desce para a trilha: o valor e dado arbitrario
    do cliente (pode carregar o proprio segredo ou texto privado) e nunca e
    persistido nem logado.
    """
    from core.db.transport_credentials import record_access_event

    try:
        record_access_event(
            db,
            outcome="denied",
            reason=reason,
            credential_id=credential_id,
            claimed_instance_present=bool(claimed_instance),
            claimed_participant_present=bool(claimed_participant),
            claimed_relation_id_present=bool(claimed_relation_id),
        )
    except Exception:
        # A recusa continua recusa; a falha da trilha e logada com contexto
        # (AGENTS.md: excecao nunca silenciosa, nunca transformada em permissao).
        logger.exception(
            "transport_identity: falha ao auditar recusa reason=%s", reason
        )


def admit_transport_request(
    db: Any,
    *,
    credential: Any,
    claimed_instance: Optional[str] = None,
    claimed_participant: Optional[str] = None,
    claimed_relation_id: Optional[str] = None,
    read_only: bool = False,
) -> TransportIdentity:
    """Unica porta de entrada do transporte; fail-closed em toda duvida.

    Sem prova confiavel nao ha identidade e nada e chamado no circuito. Com
    prova, o vinculo devolvido vem da credencial — claims do cliente que o
    contradizem sao recusados e auditados. Ver ordem fail-closed na docstring
    do modulo.
    """
    from core.db.transport_credentials import credential_by_secret, secret_fingerprint

    secret = str(credential or "").strip()
    claim_instance = str(claimed_instance or "").strip()
    claim_participant = str(claimed_participant or "").strip()
    claim_relation = str(claimed_relation_id or "").strip()
    if not secret:
        logger.warning("transport_identity: pedido sem prova de identidade recusado")
        _record_denied(
            db,
            TRANSPORT_IDENTITY_REQUIRED,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(TRANSPORT_IDENTITY_REQUIRED)
    if not (MIN_SECRET_CHARS <= len(secret) <= MAX_SECRET_CHARS):
        logger.warning("transport_identity: prova fora dos limites recusada")
        _record_denied(
            db,
            TRANSPORT_IDENTITY_UNPROVEN,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(TRANSPORT_IDENTITY_UNPROVEN)

    fingerprint = secret_fingerprint(secret)
    row = (credential_by_secret(db, fingerprint, read_only=True) if read_only
           else credential_by_secret(db, fingerprint))
    if row is None or not hmac.compare_digest(
        str(row.get("secret_hash") or ""), fingerprint
    ):
        logger.warning("transport_identity: prova desconhecida recusada")
        _record_denied(
            db,
            TRANSPORT_IDENTITY_UNPROVEN,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(TRANSPORT_IDENTITY_UNPROVEN)
    if row.get("revoked_at"):
        logger.warning(
            "transport_identity: prova revogada recusada credential_id=%s",
            row.get("credential_id"),
        )
        _record_denied(
            db,
            TRANSPORT_IDENTITY_UNPROVEN,
            credential_id=str(row.get("credential_id") or ""),
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(TRANSPORT_IDENTITY_UNPROVEN)
    expires = _parse_time(row.get("expires_at"))
    if expires is not None and _now() >= expires:
        logger.warning(
            "transport_identity: prova expirada recusada credential_id=%s",
            row.get("credential_id"),
        )
        _record_denied(
            db,
            TRANSPORT_IDENTITY_UNPROVEN,
            credential_id=str(row.get("credential_id") or ""),
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(TRANSPORT_IDENTITY_UNPROVEN)

    identity = TransportIdentity(
        agent_instance=str(row.get("agent_instance") or ""),
        participant_user_id=str(row.get("participant_user_id") or ""),
        relation_id=str(row.get("relation_id") or ""),
        credential_id=str(row.get("credential_id") or ""),
    )

    # Claims do cliente contra o vinculo da credencial: IDs falsificados nunca
    # ampliam escopo, e a resposta e a sentinela canonica correspondente.
    if claim_instance and claim_instance != identity.agent_instance:
        # O valor do claim nunca entra no log (pode conter o proprio segredo
        # ou texto privado): a trilha e credential_id + sentinela.
        logger.warning(
            "transport_identity: claim de instancia recusado credential_id=%s",
            identity.credential_id,
        )
        _record_denied(
            db,
            INSTANCE_AUTH_MISMATCH,
            credential_id=identity.credential_id,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(INSTANCE_AUTH_MISMATCH)
    if claim_participant and claim_participant != identity.participant_user_id:
        logger.warning(
            "transport_identity: claim de participante recusado credential_id=%s",
            identity.credential_id,
        )
        _record_denied(
            db,
            SCOPE_REQUIRED,
            credential_id=identity.credential_id,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(SCOPE_REQUIRED)
    if claim_relation and claim_relation != identity.relation_id:
        logger.warning(
            "transport_identity: claim de Relation recusado credential_id=%s",
            identity.credential_id,
        )
        _record_denied(
            db,
            SCOPE_REQUIRED,
            credential_id=identity.credential_id,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise ValueError(SCOPE_REQUIRED)

    # O vinculo segue conferido no cadastro: credencial caduca junto com ele.
    try:
        _verify_binding(
            db,
            instance=identity.agent_instance,
            participant=identity.participant_user_id,
            relation=identity.relation_id,
        )
    except ValueError as exc:
        reason = str(exc)
        logger.warning(
            "transport_identity: vinculo sem cadastro recusado credential_id=%s",
            identity.credential_id,
        )
        _record_denied(
            db,
            reason,
            credential_id=identity.credential_id,
            claimed_instance=claim_instance,
            claimed_participant=claim_participant,
            claimed_relation_id=claim_relation,
        )
        raise
    if read_only:
        from core.db.relations import require_eligible_relation
        try:
            require_eligible_relation(db, identity.relation_id)
        except ValueError:
            _record_denied(
                db, "relation_not_eligible", credential_id=identity.credential_id,
                claimed_instance=claim_instance,
                claimed_participant=claim_participant,
                claimed_relation_id=claim_relation,
            )
            raise ValueError("relation_not_eligible") from None
    logger.info(
        "transport_identity: pedido admitido credential_id=%s instance=%s relation=%s",
        identity.credential_id,
        identity.agent_instance,
        identity.relation_id,
    )
    return identity
