"""Maintainer preview and transactional replacement for scoped V2 facts.

Read-only preview and separate transactional replacement for ``user_facts_v2``
with explicit handling for V1 (``user_facts``) and ``legacy_unscoped`` rows.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Callable, Dict, Optional

from core.db.fact_paraphrase_approvals import (
    consume_and_record_attestation,
    record_paraphrase_approval,
)
from core.db.fact_remediation_inspect import (
    SUPPORTED_FACT_TABLES,
    inspect_fact_row as _inspect_fact_row,
    normalize_scope_inputs as _normalize_scope_inputs,
)
from core.db.fact_remediation_source import (
    MAX_SQLITE_INT,
    FactRemediationError,
    ScopedRelationsDB,
    connect_read_only,
    connect_read_write,
    parse_positive_int,
    verify_fact_source,
)

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_SQLITE_INT",
    "SUPPORTED_FACT_TABLES",
    "FactRemediationError",
    "apply_fact_replacement",
    "approve_fact_paraphrase",
    "connect_read_only",
    "connect_read_write",
    "parse_positive_int",
    "preview_fact_remediation",
    "verify_fact_source",
]


def preview_fact_remediation(
    db_path: str,
    *,
    table: str,
    fact_id: int,
    expected_version: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    new_value: Optional[str] = None,
    source_conversation_id: Optional[int] = None,
    confidence: Optional[float] = None,
    context: Optional[str] = None,
    paraphrase_attestation: Optional[str] = None,
    paraphrase_approval_id: Optional[str] = None,
    connect: Callable[[str], sqlite3.Connection] = connect_read_only,
) -> Dict[str, Any]:
    """Read-only preview of a single fact replacement or V1/legacy review state."""
    clean_instance, clean_relation, clean_participant = _normalize_scope_inputs(
        agent_instance, relation_id, participant_user_id
    )
    conn = connect(db_path)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        cursor = conn.cursor()
        db = ScopedRelationsDB(conn, clean_instance)
        result = _inspect_fact_row(
            db,
            cursor,
            table=table,
            fact_id=fact_id,
            expected_version=expected_version,
            agent_instance=clean_instance,
            relation_id=clean_relation,
            participant_user_id=clean_participant,
            new_value=new_value,
            source_conversation_id=source_conversation_id,
            confidence=confidence,
            context=context,
            paraphrase_attestation=paraphrase_attestation,
            paraphrase_approval_id=paraphrase_approval_id,
        )
        result["mode"] = "preview"
        return result
    finally:
        try:
            if conn.in_transaction:
                conn.rollback()
        except sqlite3.Error as exc:
            logger.warning("fact_remediation preview rollback failed: %s", type(exc).__name__)
        conn.close()


def approve_fact_paraphrase(
    db_path: str,
    *,
    table: str,
    fact_id: int,
    expected_version: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    new_value: str,
    source_conversation_id: int,
    approver_id: str,
    paraphrase_attestation: str,
    confidence: Optional[float] = None,
    context: Optional[str] = None,
    ttl_seconds: Optional[int] = None,
    connect: Callable[[str], sqlite3.Connection] = connect_read_write,
) -> Dict[str, Any]:
    """Record a verifiable paraphrase approval bound to the exact source and replacement."""
    clean_instance, clean_relation, clean_participant = _normalize_scope_inputs(
        agent_instance, relation_id, participant_user_id
    )
    return record_paraphrase_approval(
        connect=connect,
        db_path=db_path,
        table=table,
        fact_id=fact_id,
        expected_version=expected_version,
        clean_instance=clean_instance,
        clean_relation=clean_relation,
        clean_participant=clean_participant,
        new_value=new_value,
        source_conversation_id=source_conversation_id,
        approver_id=approver_id,
        paraphrase_attestation=paraphrase_attestation,
        confidence=confidence,
        context=context,
        ttl_seconds=ttl_seconds,
        inspect_row=_inspect_fact_row,
        error_cls=FactRemediationError,
        db_adapter_cls=ScopedRelationsDB,
    )


def apply_fact_replacement(
    db_path: str,
    *,
    table: str,
    fact_id: int,
    expected_version: int,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    new_value: str,
    source_conversation_id: Optional[int] = None,
    confidence: Optional[float] = None,
    context: Optional[str] = None,
    paraphrase_attestation: Optional[str] = None,
    paraphrase_approval_id: Optional[str] = None,
    connect: Callable[[str], sqlite3.Connection] = connect_read_write,
) -> Dict[str, Any]:
    """Transactionally supersede one V2 fact row with CAS on expected_version."""
    clean_instance, clean_relation, clean_participant = _normalize_scope_inputs(
        agent_instance, relation_id, participant_user_id
    )
    if table == "user_facts":
        raise FactRemediationError("v1_table_requires_explicit_v1_migration")
    if table != "user_facts_v2":
        raise FactRemediationError(f"unsupported_fact_table:{table}")
    clean_new_value = str(new_value or "").strip()
    if not clean_new_value:
        raise FactRemediationError("new_value_required")

    conn = connect(db_path)
    original_isolation = conn.isolation_level
    conn.isolation_level = None
    in_tx = False
    try:
        conn.execute("BEGIN IMMEDIATE")
        in_tx = True
        cursor = conn.cursor()
        db = ScopedRelationsDB(conn, clean_instance)

        inspection = _inspect_fact_row(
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
            paraphrase_attestation=paraphrase_attestation,
            paraphrase_approval_id=paraphrase_approval_id,
        )
        if not inspection.get("eligible_for_apply"):
            raise FactRemediationError(str(inspection.get("reason") or "apply_refused"))

        current = inspection["current_fact"]
        planned = inspection["planned_replacement"]
        source_check = inspection["source_verification"]
        assert planned is not None

        cursor.execute(
            """
            UPDATE user_facts_v2
            SET is_current = 0, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND user_id = ?
              AND agent_instance = ?
              AND relation_id = ?
              AND version = ?
              AND is_current = 1
              AND replaced_by IS NULL
            """,
            (
                fact_id,
                clean_participant,
                clean_instance,
                clean_relation,
                expected_version,
            ),
        )
        if cursor.rowcount != 1:
            raise FactRemediationError("fact_version_conflict")

        cursor.execute(
            """
            INSERT INTO user_facts_v2 (
                user_id, relation_id, agent_instance,
                fact_category, fact_type, fact_attribute, fact_value,
                confidence, extraction_method, context,
                source_conversation_id, version, is_current, replaced_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL)
            """,
            (
                clean_participant,
                clean_relation,
                clean_instance,
                current["fact_category"],
                current["fact_type"],
                current["fact_attribute"],
                planned["fact_value"],
                planned["confidence"],
                planned["extraction_method"],
                planned["context"],
                planned["source_conversation_id"],
                planned["new_version"],
            ),
        )
        new_id = int(cursor.lastrowid)
        cursor.execute(
            "UPDATE user_facts_v2 SET replaced_by = ? WHERE id = ?",
            (new_id, fact_id),
        )
        if cursor.rowcount != 1:
            raise FactRemediationError("fact_replacement_link_failed")

        attestation_preserved = False
        if source_check.get("paraphrase_attested"):
            attestation_preserved = consume_and_record_attestation(
                cursor,
                table_name=table,
                replaced_fact_id=fact_id,
                new_fact_id=new_id,
                agent_instance=clean_instance,
                relation_id=clean_relation,
                participant_user_id=clean_participant,
                source_conversation_id=planned["source_conversation_id"],
                source_check=source_check,
            )
            if not attestation_preserved:
                raise FactRemediationError("paraphrase_approval_unverified")

        conn.execute("COMMIT")
        in_tx = False
        return {
            "mode": "apply",
            "status": "applied",
            "table": table,
            "replaced_fact_id": fact_id,
            "new_fact_id": new_id,
            "old_version": expected_version,
            "new_version": planned["new_version"],
            "fact_value": planned["fact_value"],
            "confidence": planned["confidence"],
            "source_conversation_id": planned["source_conversation_id"],
            "attestation_preserved": attestation_preserved,
            "scope": inspection["scope"],
            "source_verification": source_check,
        }
    except Exception:
        if in_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error as exc:
                logger.warning("fact_remediation rollback failed: %s", type(exc).__name__)
        raise
    finally:
        try:
            conn.isolation_level = original_isolation
        except sqlite3.Error as exc:
            logger.warning("fact_remediation isolation restore failed: %s", type(exc).__name__)
        conn.close()
