"""Maintainer preview and transactional replacement for scoped V2 facts.

Read-only preview and separate transactional replacement for ``user_facts_v2``
with explicit handling for V1 (``user_facts``) and ``legacy_unscoped`` rows.
"""
from __future__ import annotations

import logging
import math
import sqlite3
from typing import Any, Callable, Dict, Optional

from core.db.fact_remediation_source import (
    MAX_SQLITE_INT,
    FactRemediationError,
    ScopedRelationsDB,
    connect_read_only,
    connect_read_write,
    parse_positive_int,
    table_columns,
    table_exists,
    v1_summary,
    verify_eligible_scope,
    verify_fact_source,
)

logger = logging.getLogger(__name__)

SUPPORTED_FACT_TABLES = ("user_facts_v2", "user_facts")

__all__ = [
    "MAX_SQLITE_INT",
    "SUPPORTED_FACT_TABLES",
    "FactRemediationError",
    "apply_fact_replacement",
    "connect_read_only",
    "connect_read_write",
    "parse_positive_int",
    "preview_fact_remediation",
    "verify_fact_source",
]


def _normalize_scope_inputs(
    agent_instance: str, relation_id: str, participant_user_id: str
) -> tuple[str, str, str]:
    clean_instance = str(agent_instance or "").strip()
    clean_relation = str(relation_id or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    if not clean_instance or not clean_relation or not clean_participant:
        raise FactRemediationError("missing_scope_field")
    return clean_instance, clean_relation, clean_participant


def _row_confidence(row: Dict[str, Any]) -> float:
    raw = row.get("confidence")
    return 1.0 if raw is None else float(raw)


def _inspect_fact_row(
    db: ScopedRelationsDB,
    cursor: sqlite3.Cursor,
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
) -> Dict[str, Any]:
    if table not in SUPPORTED_FACT_TABLES:
        raise FactRemediationError(f"unsupported_fact_table:{table}")

    relation = verify_eligible_scope(
        db,
        cursor,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
    )
    if not table_exists(cursor, table):
        raise FactRemediationError(f"fact_table_missing:{table}")

    cols = table_columns(cursor, table)
    row_obj = cursor.execute(
        f"SELECT * FROM {table} WHERE id = ?",
        (fact_id,),
    ).fetchone()
    if row_obj is None:
        raise FactRemediationError("fact_not_found")
    row = dict(row_obj)

    v1_info = v1_summary(
        cursor,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
    )

    # Check every known (non-empty) ownership component BEFORE returning
    # legacy_unscoped_requires_review, using exact equality matching SQL UPDATE.
    present_inst = row.get("agent_instance") if "agent_instance" in cols else None
    present_rel = row.get("relation_id") if "relation_id" in cols else None
    present_user = row.get("user_id") if "user_id" in cols else None

    if present_inst is not None and str(present_inst).strip():
        if str(present_inst) != agent_instance:
            raise FactRemediationError("fact_out_of_scope")
    if present_rel is not None and str(present_rel).strip():
        if str(present_rel) != relation_id:
            raise FactRemediationError("fact_out_of_scope")
    if present_user is not None and str(present_user).strip():
        if str(present_user) != participant_user_id:
            raise FactRemediationError("fact_out_of_scope")

    missing_scope = []
    if present_inst is None or not str(present_inst).strip():
        missing_scope.append("agent_instance")
    if present_rel is None or not str(present_rel).strip():
        missing_scope.append("relation_id")
    if present_user is None or not str(present_user).strip():
        missing_scope.append("user_id")
    if missing_scope:
        # Legacy unscoped rows remain in review without inferring Relation or
        # exposing unattributed content across scopes.
        return {
            "status": "needs_review",
            "eligible_for_apply": False,
            "reason": "legacy_unscoped_requires_review",
            "relation_inferred": False,
            "table": table,
            "table_schema": "v1" if table == "user_facts" else "v2",
            "fact_id": fact_id,
            "missing_scope_fields": missing_scope,
            "scope": {
                "agent_instance": agent_instance,
                "relation_id": relation_id,
                "participant_user_id": participant_user_id,
                "relation_status": relation.get("status"),
                "consent_status": relation.get("consent_status"),
            },
            "v1_summary": v1_info,
        }

    if not bool(row.get("is_current")) or (
        table == "user_facts_v2" and row.get("replaced_by") is not None
    ):
        raise FactRemediationError("fact_not_current")

    current_version = int(row.get("version") or 0)
    if current_version != expected_version:
        raise FactRemediationError(
            "fact_version_conflict",
            {"expected_version": expected_version, "actual_version": current_version},
        )

    effective_source_id = (
        source_conversation_id
        if source_conversation_id is not None
        else row.get("source_conversation_id")
    )
    if table == "user_facts":
        fact_type = str(row.get("fact_category") or "")
        fact_attribute = str(row.get("fact_key") or "")
    else:
        fact_type = str(row.get("fact_type") or "")
        fact_attribute = str(row.get("fact_attribute") or "")

    candidate_value = new_value if new_value is not None else str(row.get("fact_value") or "")
    candidate_context = context if context is not None else row.get("context")
    source_check = verify_fact_source(
        db,
        cursor,
        source_conversation_id=effective_source_id,
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
        fact_type=fact_type,
        fact_attribute=fact_attribute,
        fact_value=candidate_value,
        context=candidate_context,
        paraphrase_attestation=paraphrase_attestation,
    )

    if table == "user_facts":
        return {
            "status": "v1_explicit_review",
            "eligible_for_apply": False,
            "reason": "v1_table_requires_explicit_v1_migration",
            "relation_inferred": False,
            "table": table,
            "table_schema": "v1",
            "fact_id": fact_id,
            "expected_version": expected_version,
            "current_fact": {
                "fact_category": row.get("fact_category"),
                "fact_key": row.get("fact_key"),
                "fact_value": row.get("fact_value"),
                "version": current_version,
                "is_current": bool(row.get("is_current")),
                "source_conversation_id": row.get("source_conversation_id"),
            },
            "scope": {
                "agent_instance": agent_instance,
                "relation_id": relation_id,
                "participant_user_id": participant_user_id,
                "relation_status": relation.get("status"),
                "consent_status": relation.get("consent_status"),
            },
            "source_verification": source_check,
            "v1_summary": v1_info,
        }

    if confidence is not None:
        if isinstance(confidence, bool):
            raise FactRemediationError("invalid_confidence")
        try:
            parsed_conf = float(confidence)
        except (TypeError, ValueError):
            raise FactRemediationError("invalid_confidence") from None
        if not math.isfinite(parsed_conf) or not (0.0 <= parsed_conf <= 1.0):
            raise FactRemediationError("invalid_confidence")
    else:
        parsed_conf = None

    current_confidence = _row_confidence(row)
    next_confidence = parsed_conf if parsed_conf is not None else current_confidence
    changed = True
    reason = None
    if new_value is not None:
        if not str(new_value).strip():
            raise FactRemediationError("new_value_required")
        unchanged_value = str(new_value).strip() == str(row.get("fact_value") or "")
        unchanged_source = source_check.get("source_conversation_id") == row.get("source_conversation_id")
        unchanged_context = candidate_context == row.get("context")
        unchanged_conf = next_confidence == current_confidence
        if unchanged_value and unchanged_source and unchanged_context and unchanged_conf:
            changed = False
            reason = "fact_value_unchanged"

    eligible = bool(source_check.get("confirmed")) and changed
    if not source_check.get("confirmed"):
        reason = str(source_check.get("reason") or "source_unverifiable")

    return {
        "status": "ready" if eligible else "blocked",
        "eligible_for_apply": eligible,
        "reason": reason,
        "relation_inferred": False,
        "table": table,
        "table_schema": "v2",
        "fact_id": fact_id,
        "expected_version": expected_version,
        "current_fact": {
            "fact_category": row.get("fact_category"),
            "fact_type": row.get("fact_type"),
            "fact_attribute": row.get("fact_attribute"),
            "fact_value": row.get("fact_value"),
            "confidence": current_confidence,
            "extraction_method": row.get("extraction_method"),
            "context": row.get("context"),
            "source_conversation_id": row.get("source_conversation_id"),
            "version": current_version,
            "is_current": bool(row.get("is_current")),
        },
        "planned_replacement": (
            {
                "new_version": current_version + 1,
                "fact_value": str(new_value).strip(),
                "confidence": next_confidence,
                "extraction_method": "manual",
                "context": candidate_context,
                "source_conversation_id": source_check.get("source_conversation_id"),
            }
            if new_value is not None
            else None
        ),
        "scope": {
            "agent_instance": agent_instance,
            "relation_id": relation_id,
            "participant_user_id": participant_user_id,
            "relation_status": relation.get("status"),
            "consent_status": relation.get("consent_status"),
        },
        "source_verification": source_check,
        "v1_summary": v1_info,
    }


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
        )
        if not inspection.get("eligible_for_apply"):
            raise FactRemediationError(str(inspection.get("reason") or "apply_refused"))

        current = inspection["current_fact"]
        planned = inspection["planned_replacement"]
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
            "scope": inspection["scope"],
            "source_verification": inspection["source_verification"],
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
