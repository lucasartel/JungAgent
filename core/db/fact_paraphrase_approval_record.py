"""Transactional recording of bound paraphrase approvals."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from core.db.fact_paraphrase_approval_store import (
    compute_change_digest,
    compute_source_digest,
    insert_paraphrase_approval,
)

logger = logging.getLogger(__name__)


def record_paraphrase_approval(
    *,
    connect: Callable[[str], sqlite3.Connection],
    db_path: str,
    table: str,
    fact_id: int,
    expected_version: int,
    clean_instance: str,
    clean_relation: str,
    clean_participant: str,
    new_value: str,
    source_conversation_id: int,
    approver_id: str,
    paraphrase_attestation: str,
    confidence: Optional[float],
    context: Optional[str],
    ttl_seconds: Optional[int],
    inspect_row: Callable[..., Dict[str, Any]],
    error_cls: type[Exception],
    db_adapter_cls: type[Any],
) -> Dict[str, Any]:
    """Validate target fact and source, then record a bound paraphrase approval."""
    if table == "user_facts":
        raise error_cls("v1_table_requires_explicit_v1_migration")
    if table != "user_facts_v2":
        raise error_cls(f"unsupported_fact_table:{table}")
    clean_new_value = str(new_value or "").strip()
    if not clean_new_value:
        raise error_cls("new_value_required")
    if not isinstance(approver_id, str) or len(approver_id.strip()) < 2:
        raise error_cls("invalid_approver_id")
    clean_approver = approver_id.strip()
    if not isinstance(paraphrase_attestation, str) or len(paraphrase_attestation.strip()) < 5:
        raise error_cls("invalid_paraphrase_attestation")
    clean_attestation = paraphrase_attestation.strip()

    expires_at: Optional[str] = None
    if ttl_seconds is not None:
        if isinstance(ttl_seconds, bool) or int(ttl_seconds) < 1:
            raise error_cls("invalid_ttl_seconds")
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=int(ttl_seconds))).isoformat()

    conn = connect(db_path)
    original_isolation = conn.isolation_level
    conn.isolation_level = None
    in_tx = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        in_tx = True
        cursor = conn.cursor()
        db = db_adapter_cls(conn, clean_instance)

        inspection = inspect_row(
            db,
            cursor,
            table=table,
            fact_id=fact_id,
            expected_version=expected_version,
            agent_instance=clean_instance,
            relation_id=clean_relation,
            participant_user_id=clean_participant,
            new_value=clean_new_value,
            source_conversation_id=source_conversation_id,
            confidence=confidence,
            context=context,
        )
        if inspection.get("status") == "needs_review":
            raise error_cls(str(inspection.get("reason") or "legacy_unscoped_requires_review"))

        source_check = inspection["source_verification"]
        source_reason = source_check.get("reason")
        if source_check.get("explicit_refutation") or source_reason not in (None, "source_unconfirmed"):
            raise error_cls(str(source_reason or "source_contradicted"))

        resolved_source_id = source_check.get("source_conversation_id")
        conv = cursor.execute(
            "SELECT user_input, ai_response FROM conversations WHERE id = ?",
            (resolved_source_id,),
        ).fetchone()
        if conv is None or not str(conv["user_input"] or "").strip():
            raise error_cls("source_unconfirmed")

        current = inspection["current_fact"]
        planned = inspection["planned_replacement"]
        assert planned is not None
        effective_confidence = float(planned["confidence"])
        source_digest = compute_source_digest(
            source_conversation_id=int(resolved_source_id),
            agent_instance=clean_instance,
            relation_id=clean_relation,
            participant_user_id=clean_participant,
            user_input=str(conv["user_input"] or ""),
            ai_response=str(conv["ai_response"] or ""),
        )
        change_digest = compute_change_digest(
            table_name=table,
            fact_id=fact_id,
            expected_version=expected_version,
            agent_instance=clean_instance,
            relation_id=clean_relation,
            participant_user_id=clean_participant,
            fact_type=str(current.get("fact_type") or ""),
            fact_attribute=str(current.get("fact_attribute") or ""),
            new_value=clean_new_value,
            confidence=effective_confidence,
            context=planned["context"],
            source_conversation_id=int(resolved_source_id),
            attestation_text=clean_attestation,
        )
        approval = insert_paraphrase_approval(
            cursor,
            table_name=table,
            fact_id=fact_id,
            expected_version=expected_version,
            agent_instance=clean_instance,
            relation_id=clean_relation,
            participant_user_id=clean_participant,
            fact_type=str(current.get("fact_type") or ""),
            fact_attribute=str(current.get("fact_attribute") or ""),
            new_value=clean_new_value,
            confidence=effective_confidence,
            context=planned["context"],
            source_conversation_id=int(resolved_source_id),
            source_digest=source_digest,
            change_digest=change_digest,
            attestation_text=clean_attestation,
            approver_id=clean_approver,
            expires_at=expires_at,
        )
        conn.execute("COMMIT")
        in_tx = False
        return {
            "mode": "approve_paraphrase",
            "table": table,
            "fact_id": fact_id,
            "expected_version": expected_version,
            "source_conversation_id": int(resolved_source_id),
            "scope": inspection["scope"],
            **approval,
        }
    except Exception:
        if in_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error as exc:
                logger.warning("fact_remediation approval rollback failed: %s", type(exc).__name__)
        raise
    finally:
        try:
            conn.isolation_level = original_isolation
        except sqlite3.Error as exc:
            logger.warning("fact_remediation isolation restore failed: %s", type(exc).__name__)
        conn.close()
