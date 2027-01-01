"""Cadastro de credenciais de transporte (M2, item 4 — autenticacao de transporte).

Persistencia da prova de identidade do transporte: a credencial que vincula o
chamador a (instancia, Relation, participante) (contrato M0, Secao 6). O
segredo e OPACO, gerado server-side e devolvido UMA unica vez na emissao
(`engines/transport_identity.py`); aqui so entra o hash SHA-256 dele — o
segredo bruto nunca e gravado, nem logado, nem devolvido pela consulta.

Neste modulo nao ha verificacao de identidade: so schema, emissao (insert),
consulta por hash, revogacao e a trilha auditavel de acessos negados. A
admissao do pedido — recusa sem prova confiavel e de claims falsificados — e
`engines/transport_identity.py`, a UNICA porta de entrada do transporte.

A trilha de acesso guarda apenas o resultado, o motivo (sentinela) e a
PRESENCA de cada claim do pedido — nunca o valor: o claim e dado arbitrario do
cliente e pode conter o proprio segredo da credencial ou texto privado, mesmo
truncado (mestre, Secao 5.1: nada de texto privado em logs). Ela existe porque
o contrato M0 (Secao 6.4) exige que a tentativa de acesso com IDs alheios seja
negada E auditada.

Fora do escopo: politica de seguranca, transporte/autenticacao de rede do
hospedeiro, emissao em producao e qualquer efeito externo.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.db.schema_ready import storage_prepared
from core.db.db_lock import db_lock, db_write

logger = logging.getLogger(__name__)

CREDENTIALS_TABLE = "transport_credentials"
ACCESS_EVENTS_TABLE = "transport_access_events"

# Claim de cliente e dado nao confiavel: so a PRESENCA entra na trilha, nunca
# o valor (contrato M0, incerteza I8) — nem truncado, pois um claim pode
# carregar o proprio segredo ou texto privado nos primeiros caracteres.

_CREDENTIALS_STATEMENT = (
    "CREATE TABLE IF NOT EXISTS transport_credentials ("
    " credential_id TEXT PRIMARY KEY,"
    " agent_instance TEXT NOT NULL,"
    " participant_user_id TEXT NOT NULL,"
    " relation_id TEXT NOT NULL,"
    " secret_hash TEXT NOT NULL UNIQUE,"
    " issued_by TEXT NOT NULL DEFAULT 'core',"
    " issued_at DATETIME NOT NULL,"
    " expires_at DATETIME,"
    " revoked_at DATETIME)"
)

_ACCESS_EVENTS_STATEMENT = (
    "CREATE TABLE IF NOT EXISTS transport_access_events ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " credential_id TEXT,"
    " outcome TEXT NOT NULL,"
    " reason TEXT NOT NULL,"
    " claimed_instance_present INTEGER NOT NULL DEFAULT 0,"
    " claimed_participant_present INTEGER NOT NULL DEFAULT 0,"
    " claimed_relation_id_present INTEGER NOT NULL DEFAULT 0,"
    " created_at DATETIME NOT NULL)"
)

_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_transport_credentials_scope ON "
    "transport_credentials(agent_instance, participant_user_id, relation_id)",
    "CREATE INDEX IF NOT EXISTS idx_transport_access_events_outcome ON "
    "transport_access_events(outcome, created_at)",
)

__all__ = [
    "ACCESS_EVENTS_TABLE",
    "CREDENTIALS_TABLE",
    "credential_by_id",
    "credential_by_secret",
    "credentials_for_binding",
    "ensure_schema",
    "insert_credential",
    "record_access_event",
    "revoke_credential",
    "secret_fingerprint",
]


def secret_fingerprint(secret: str) -> str:
    """Hash SHA-256 do segredo de credencial: o bruto nunca e persistido.

    O segredo e de alta entropia (`secrets.token_urlsafe`), gerado server-side;
    o hash apenas permite conferir a apresentacao sem guardar o segredo. A
    conferencia em si e feita com `hmac.compare_digest` na admissao
    (`engines/transport_identity.py`).
    """
    return hashlib.sha256(str(secret or "").encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def credential_item(row: Any) -> Optional[Dict[str, Any]]:
    """Linha de credencial como dict (sem segredo: a coluna e o hash)."""
    return dict(row) if row is not None else None


def ensure_schema(db: Any) -> None:
    """Cria as tabelas da fronteira de transporte se faltarem; aditivo.

    Mesmo criterio de `core/db/interiority_store.ensure_schema`: secao
    INTEIRA sob a guarda compartilhada do banco e nunca no meio de transacao
    alheia (com transacao aberta na conexao, nada e criado nem commitado — o
    `commit()` daqui confirmaria a transacao de outra operacao na mesma
    conexao, e DDL no meio dela desfaria junto num rollback).
    """
    if not hasattr(db, "conn") or storage_prepared(db):
        return
    with db_lock(db):
        if getattr(db.conn, "in_transaction", False):
            return
        cursor = db.conn.cursor()
        cursor.execute(_CREDENTIALS_STATEMENT)
        cursor.execute(_ACCESS_EVENTS_STATEMENT)
        for statement in _INDEX_STATEMENTS:
            cursor.execute(statement)
        db.conn.commit()


def insert_credential(
    db: Any,
    *,
    credential_id: str,
    agent_instance: str,
    participant_user_id: str,
    relation_id: str,
    secret_hash: str,
    issued_by: str,
    issued_at: str,
    expires_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Grava a credencial (somente o hash do segredo) e devolve a linha.

    Escrita em secao completa `db_write` (da primeira escrita ao
    `commit`/`rollback` sob a guarda, sem confirmar transacao alheia). Ninguem
    aqui valida o vinculo: quem emite (`engines/transport_identity.py`)
    confere o cadastro ANTES de gerar o segredo.
    """
    ensure_schema(db)
    with db_write(db):
        db.conn.execute(
            "INSERT INTO transport_credentials ("
            " credential_id, agent_instance, participant_user_id, relation_id,"
            " secret_hash, issued_by, issued_at, expires_at, revoked_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (
                credential_id,
                agent_instance,
                participant_user_id,
                relation_id,
                secret_hash,
                issued_by,
                issued_at,
                expires_at,
            ),
        )
    return {
        "credential_id": credential_id,
        "agent_instance": agent_instance,
        "participant_user_id": participant_user_id,
        "relation_id": relation_id,
        "secret_hash": secret_hash,
        "issued_by": issued_by,
        "issued_at": issued_at,
        "expires_at": expires_at,
        "revoked_at": None,
    }


def credential_by_secret(db: Any, secret_hash: str, *, read_only: bool = False) -> Optional[Dict[str, Any]]:
    """Consulta a credencial pelo hash do segredo; ausente = `None`."""
    if not read_only:
        ensure_schema(db)
    with db_lock(db):
        if read_only and not db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (CREDENTIALS_TABLE,),
        ).fetchone():
            return None
        row = db.conn.execute(
            "SELECT * FROM transport_credentials WHERE secret_hash = ? LIMIT 1",
            (str(secret_hash or ""),),
        ).fetchone()
    return credential_item(row)


def credential_by_id(db: Any, credential_id: str) -> Optional[Dict[str, Any]]:
    """Consulta a credencial pelo id; a linha NUNCA traz o segredo bruto."""
    ensure_schema(db)
    with db_lock(db):
        row = db.conn.execute(
            "SELECT * FROM transport_credentials WHERE credential_id = ? LIMIT 1",
            (str(credential_id or "").strip(),),
        ).fetchone()
    return credential_item(row)


def credentials_for_binding(
    db: Any, agent_instance: str, relation_id: str
) -> list[Dict[str, Any]]:
    """Return credential metadata for one binding; never select hashes."""
    ensure_schema(db)
    with db_lock(db):
        rows = db.conn.execute(
            "SELECT credential_id, issued_by, issued_at, expires_at, revoked_at "
            "FROM transport_credentials WHERE agent_instance = ? AND relation_id = ? "
            "ORDER BY issued_at DESC, credential_id",
            (str(agent_instance or ""), str(relation_id or "")),
        ).fetchall()
    return [dict(row) for row in rows]


def revoke_credential(db: Any, credential_id: str, *, revoked_at: Optional[str] = None) -> bool:
    """Revoga a credencial (carimbo persistente); `False` se ja revogada.

    Revogacao e revogada para sempre: o carimbo `revoked_at` nunca e limpo —
    reativar e emissao de credencial NOVA, nunca reuso da antiga.
    """
    ensure_schema(db)
    stamp = str(revoked_at or "").strip() or _now_iso()
    with db_write(db):
        cursor = db.conn.execute(
            "UPDATE transport_credentials SET revoked_at = ?"
            " WHERE credential_id = ? AND revoked_at IS NULL",
            (stamp, str(credential_id or "").strip()),
        )
    return bool(cursor.rowcount)


def record_access_event(
    db: Any,
    *,
    outcome: str,
    reason: str,
    credential_id: Optional[str] = None,
    claimed_instance_present: bool = False,
    claimed_participant_present: bool = False,
    claimed_relation_id_present: bool = False,
) -> None:
    """Trilha auditavel de um acesso negado na fronteira de transporte.

    So o resultado, a sentinela e a PRESENCA de cada claim do pedido — nunca
    os valores: o claim e dado arbitrario do cliente (pode conter o proprio
    segredo ou texto privado) e esta funcao nem os aceita. Gravacao em secao
    completa `db_write`; uma falha aqui nunca transforma a recusa em permissao
    — a excecao propaga para o chamador logar com contexto (AGENTS.md: nada de
    excecao silenciosa), e o pedido continua negado.
    """
    ensure_schema(db)
    with db_write(db):
        db.conn.execute(
            "INSERT INTO transport_access_events ("
            " credential_id, outcome, reason,"
            " claimed_instance_present, claimed_participant_present,"
            " claimed_relation_id_present,"
            " created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                str(credential_id or "").strip() or None,
                str(outcome or "").strip() or "denied",
                str(reason or "").strip(),
                1 if claimed_instance_present else 0,
                1 if claimed_participant_present else 0,
                1 if claimed_relation_id_present else 0,
                _now_iso(),
            ),
        )
