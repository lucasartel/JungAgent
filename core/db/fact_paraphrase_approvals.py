"""Verifiable paraphrase approvals and persisted attestation audit helpers."""
from __future__ import annotations

import hmac
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.db.fact_paraphrase_approval_record import record_paraphrase_approval
from core.db.fact_paraphrase_approval_store import (
    FACT_ATTESTATIONS_TABLE,
    PARAPHRASE_APPROVALS_TABLE,
    _parse_iso_utc,
    _table_exists,
    compute_change_digest,
    compute_source_digest,
    ensure_remediation_audit_tables,
    insert_paraphrase_approval,
)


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
