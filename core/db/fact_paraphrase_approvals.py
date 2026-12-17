"""Verifiable paraphrase approvals and persisted attestation audit helpers."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

PARAPHRASE_APPROVALS_TABLE = "fact_paraphrase_approvals"
FACT_ATTESTATIONS_TABLE = "fact_remediation_attestations"


def _table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    row = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def compute_source_digest(
    *,
    source_conversation_id: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    user_input: str,
    ai_response: str,
) -> str:
    """Compute a deterministic digest binding the source conversation and scope."""
    payload = {
        "agent_instance": agent_instance,
        "ai_response": ai_response,
        "participant_user_id": participant_user_id,
        "relation_id": relation_id,
        "source_conversation_id": int(source_conversation_id),
        "user_input": user_input,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_change_digest(
    *,
    table_name: str,
    fact_id: int,
    expected_version: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    fact_type: str,
    fact_attribute: str,
    new_value: str,
    confidence: float,
    context: Optional[str],
    source_conversation_id: int,
    attestation_text: str,
) -> str:
    """Compute a deterministic digest binding the exact replacement and attestation."""
    normalized_confidence = 0.0 + float(confidence)
    payload = {
        "agent_instance": agent_instance,
        "attestation_text": attestation_text,
        "confidence": normalized_confidence,
        "context": context,
        "expected_version": int(expected_version),
        "fact_attribute": fact_attribute,
        "fact_id": int(fact_id),
        "fact_type": fact_type,
        "new_value": str(new_value).strip(),
        "participant_user_id": participant_user_id,
        "relation_id": relation_id,
        "source_conversation_id": int(source_conversation_id),
        "table_name": table_name,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def ensure_remediation_audit_tables(cursor: sqlite3.Cursor) -> None:
    """Create approval and attestation audit tables when explicitly writing."""
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {PARAPHRASE_APPROVALS_TABLE} (
            approval_id TEXT PRIMARY KEY,
            table_name TEXT NOT NULL,
            fact_id INTEGER NOT NULL,
            expected_version INTEGER NOT NULL,
            agent_instance TEXT NOT NULL,
            relation_id TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            fact_type TEXT NOT NULL,
            fact_attribute TEXT NOT NULL,
            new_value TEXT NOT NULL,
            confidence REAL DEFAULT 1.0,
            context TEXT,
            source_conversation_id INTEGER NOT NULL,
            source_digest TEXT NOT NULL,
            change_digest TEXT NOT NULL,
            attestation_text TEXT NOT NULL,
            approver_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'approved',
            approved_at DATETIME NOT NULL,
            expires_at DATETIME,
            revoked_at DATETIME,
            consumed_by_fact_id INTEGER,
            consumed_at DATETIME
        )
        """
    )
    approval_cols = {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({PARAPHRASE_APPROVALS_TABLE})")}
    if "confidence" not in approval_cols:
        cursor.execute(f"ALTER TABLE {PARAPHRASE_APPROVALS_TABLE} ADD COLUMN confidence REAL DEFAULT 1.0")
    cursor.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {FACT_ATTESTATIONS_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fact_id INTEGER NOT NULL,
            replaced_fact_id INTEGER NOT NULL,
            table_name TEXT NOT NULL,
            agent_instance TEXT NOT NULL,
            relation_id TEXT NOT NULL,
            participant_user_id TEXT NOT NULL,
            source_conversation_id INTEGER NOT NULL,
            match_mode TEXT NOT NULL,
            approval_id TEXT,
            approver_id TEXT,
            paraphrase_attestation TEXT,
            source_digest TEXT,
            change_digest TEXT,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def insert_paraphrase_approval(
    cursor: sqlite3.Cursor,
    *,
    table_name: str,
    fact_id: int,
    expected_version: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    fact_type: str,
    fact_attribute: str,
    new_value: str,
    confidence: float,
    context: Optional[str],
    source_conversation_id: int,
    source_digest: str,
    change_digest: str,
    attestation_text: str,
    approver_id: str,
    expires_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist one verifiable paraphrase approval record."""
    ensure_remediation_audit_tables(cursor)
    approval_id = "fpa_" + uuid.uuid4().hex
    approved_at = datetime.now(timezone.utc).isoformat()
    normalized_confidence = 0.0 + float(confidence)
    cursor.execute(
        f"""
        INSERT INTO {PARAPHRASE_APPROVALS_TABLE} (
            approval_id, table_name, fact_id, expected_version,
            agent_instance, relation_id, participant_user_id,
            fact_type, fact_attribute, new_value, confidence, context,
            source_conversation_id, source_digest, change_digest,
            attestation_text, approver_id, status, approved_at, expires_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'approved', ?, ?)
        """,
        (
            approval_id,
            table_name,
            int(fact_id),
            int(expected_version),
            agent_instance,
            relation_id,
            participant_user_id,
            fact_type,
            fact_attribute,
            str(new_value).strip(),
            normalized_confidence,
            context,
            int(source_conversation_id),
            source_digest,
            change_digest,
            attestation_text,
            approver_id,
            approved_at,
            expires_at,
        ),
    )
    return {
        "approval_id": approval_id,
        "approver_id": approver_id,
        "status": "approved",
        "confidence": normalized_confidence,
        "approved_at": approved_at,
        "expires_at": expires_at,
        "source_digest": source_digest,
        "change_digest": change_digest,
    }


def verify_paraphrase_approval(
    cursor: sqlite3.Cursor,
    *,
    approval_id: Optional[str],
    attestation_text: Optional[str],
    table_name: str,
    fact_id: Optional[int],
    expected_version: Optional[int],
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    fact_type: str,
    fact_attribute: str,
    new_value: str,
    confidence: Optional[float] = None,
    context: Optional[str],
    source_conversation_id: int,
    user_input: str,
    ai_response: str,
) -> Dict[str, Any]:
    """Verify an active, unconsumed approval bound to both source and change."""
    if not approval_id:
        return {"verified": False, "reason": "paraphrase_approval_required"}
    if fact_id is None or expected_version is None or attestation_text is None or confidence is None:
        return {"verified": False, "reason": "paraphrase_approval_unverified"}
    if not _table_exists(cursor, PARAPHRASE_APPROVALS_TABLE):
        return {"verified": False, "reason": "paraphrase_approval_unverified"}

    row = cursor.execute(
        f"SELECT * FROM {PARAPHRASE_APPROVALS_TABLE} WHERE approval_id = ? LIMIT 1",
        (approval_id,),
    ).fetchone()
    if row is None:
        return {"verified": False, "reason": "paraphrase_approval_unverified"}

    approval = dict(row)
    if (
        approval.get("status") != "approved"
        or approval.get("revoked_at")
        or approval.get("consumed_by_fact_id") is not None
    ):
        return {"verified": False, "reason": "paraphrase_approval_unverified"}
    expires = _parse_iso_utc(approval.get("expires_at"))
    if expires is not None and datetime.now(timezone.utc) >= expires:
        return {"verified": False, "reason": "paraphrase_approval_unverified"}

    expected_source_digest = compute_source_digest(
        source_conversation_id=source_conversation_id,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        user_input=user_input,
        ai_response=ai_response,
    )
    expected_change_digest = compute_change_digest(
        table_name=table_name,
        fact_id=fact_id,
        expected_version=expected_version,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        fact_type=fact_type,
        fact_attribute=fact_attribute,
        new_value=new_value,
        confidence=confidence,
        context=context,
        source_conversation_id=source_conversation_id,
        attestation_text=attestation_text,
    )
    if not hmac.compare_digest(str(approval.get("source_digest") or ""), expected_source_digest):
        return {"verified": False, "reason": "paraphrase_approval_unverified"}
    if not hmac.compare_digest(str(approval.get("change_digest") or ""), expected_change_digest):
        return {"verified": False, "reason": "paraphrase_approval_unverified"}

    return {
        "verified": True,
        "reason": None,
        "approval_id": approval_id,
        "approver_id": str(approval.get("approver_id") or ""),
        "source_digest": expected_source_digest,
        "change_digest": expected_change_digest,
    }


def consume_and_record_attestation(
    cursor: sqlite3.Cursor,
    *,
    table_name: str,
    replaced_fact_id: int,
    new_fact_id: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    source_conversation_id: int,
    source_check: Dict[str, Any],
) -> bool:
    """Consume the approval and persist the attestation record in the same transaction."""
    if not source_check.get("paraphrase_attested"):
        return False
    ensure_remediation_audit_tables(cursor)
    approval_id = str(source_check.get("paraphrase_approval_id") or "")
    cursor.execute(
        f"""
        UPDATE {PARAPHRASE_APPROVALS_TABLE}
        SET consumed_by_fact_id = ?, consumed_at = CURRENT_TIMESTAMP
        WHERE approval_id = ?
          AND consumed_by_fact_id IS NULL
          AND revoked_at IS NULL
          AND status = 'approved'
        """,
        (new_fact_id, approval_id),
    )
    if cursor.rowcount != 1:
        return False
    cursor.execute(
        f"""
        INSERT INTO {FACT_ATTESTATIONS_TABLE} (
            fact_id, replaced_fact_id, table_name,
            agent_instance, relation_id, participant_user_id,
            source_conversation_id, match_mode, approval_id,
            approver_id, paraphrase_attestation, source_digest, change_digest
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            new_fact_id,
            replaced_fact_id,
            table_name,
            agent_instance,
            relation_id,
            participant_user_id,
            source_conversation_id,
            source_check["match_mode"],
            approval_id,
            source_check.get("approver_id"),
            source_check.get("paraphrase_attestation"),
            source_check.get("source_digest"),
            source_check.get("change_digest"),
        ),
    )
    return True


from core.db.fact_paraphrase_approval_record import record_paraphrase_approval  # noqa: E402

__all__ = [
    "FACT_ATTESTATIONS_TABLE",
    "PARAPHRASE_APPROVALS_TABLE",
    "compute_change_digest",
    "compute_source_digest",
    "consume_and_record_attestation",
    "ensure_remediation_audit_tables",
    "insert_paraphrase_approval",
    "record_paraphrase_approval",
    "verify_paraphrase_approval",
]
