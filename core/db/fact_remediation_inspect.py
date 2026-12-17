"""Inspection helpers for scoped V1/V2 fact remediation preview and apply."""
from __future__ import annotations

import math
import sqlite3
from typing import Any, Dict, Optional

from core.db.fact_remediation_source import (
    FactRemediationError,
    ScopedRelationsDB,
    table_columns,
    table_exists,
    v1_summary,
    verify_eligible_scope,
    verify_fact_source,
)

SUPPORTED_FACT_TABLES = ("user_facts_v2", "user_facts")


def normalize_scope_inputs(
    agent_instance: str, relation_id: str, participant_user_id: str
) -> tuple[str, str, str]:
    """Validate and trim required scope identifiers."""
    clean_instance = str(agent_instance or "").strip()
    clean_relation = str(relation_id or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    if not clean_instance or not clean_relation or not clean_participant:
        raise FactRemediationError("missing_scope_field")
    return clean_instance, clean_relation, clean_participant


def _row_confidence(row: Dict[str, Any]) -> float:
    raw = row.get("confidence")
    return 1.0 if raw is None else float(raw)


def inspect_fact_row(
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
    paraphrase_approval_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect ownership, version, source verification, and planned replacement."""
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
    next_confidence = 0.0 + (parsed_conf if parsed_conf is not None else current_confidence)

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
        confidence=next_confidence,
        context=candidate_context,
        paraphrase_attestation=paraphrase_attestation,
        paraphrase_approval_id=paraphrase_approval_id,
        fact_id=fact_id,
        expected_version=expected_version,
        table_name=table,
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
