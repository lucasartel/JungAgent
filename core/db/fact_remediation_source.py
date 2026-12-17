"""Scope, V1 summary, and source-confirmation helpers for fact remediation."""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from core.db.fact_paraphrase_approvals import (
    compute_source_digest,
    verify_paraphrase_approval,
)
from core.db.fact_remediation_grounding import (
    _classify_participant_grounding,
    _has_positive_participant_grounding,
)
from core.db.interiority_anchor_eval import has_direct_polarity_conflict
from core.db.knowledge_question_anchors import VERIFIED, verify_anchor_support
from core.db.relations import RelationsDatabaseMixin, require_eligible_relation
from engines.interiority_scope import verify_relation_claim

MAX_SQLITE_INT = 2**63 - 1


class FactRemediationError(ValueError):
    """Fail-closed domain error with a stable machine-readable code."""

    def __init__(self, code: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(code)
        self.code = code
        self.details = details or {}


class ScopedRelationsDB(RelationsDatabaseMixin):
    """Lightweight Relations adapter over an already-opened SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, agent_instance: str) -> None:
        self.conn = conn
        self.agent_instance = agent_instance
        self._lock = threading.RLock()


def _sqlite_file_uri(db_path: str, *, mode: str) -> str:
    if isinstance(db_path, os.PathLike):
        raw = os.fspath(db_path)
    elif isinstance(db_path, str):
        raw = db_path
    else:
        raw = ""
    if not isinstance(raw, str) or not raw:
        raise sqlite3.OperationalError("unable to open database file")
    try:
        resolved = Path(raw).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise sqlite3.OperationalError("unable to open database file") from None
    if not resolved.is_file():
        raise sqlite3.OperationalError("unable to open database file")
    return f"{resolved.as_uri()}?mode={mode}"


def connect_read_only(db_path: str) -> sqlite3.Connection:
    uri = _sqlite_file_uri(db_path, mode="ro")
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def connect_read_write(db_path: str) -> sqlite3.Connection:
    uri = _sqlite_file_uri(db_path, mode="rw")
    conn = sqlite3.connect(uri, uri=True, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def parse_positive_int(value: Any) -> Optional[int]:
    """Parse a strict positive ASCII integer within SQLite's 64-bit bound."""
    if isinstance(value, bool):
        return None
    raw = str(value).strip() if value is not None else ""
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits = raw.lstrip("0")
    if not digits or len(digits) > len(str(MAX_SQLITE_INT)):
        return None
    parsed = int(digits)
    return parsed if 1 <= parsed <= MAX_SQLITE_INT else None


def table_exists(cursor: sqlite3.Cursor, table: str) -> bool:
    row = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def table_columns(cursor: sqlite3.Cursor, table: str) -> set[str]:
    if not table_exists(cursor, table):
        return set()
    return {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}


def verify_eligible_scope(
    db: ScopedRelationsDB,
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> Dict[str, Any]:
    if not table_exists(cursor, "agent_relations"):
        raise FactRemediationError("consent_gate_unavailable_for_relation_scope")
    try:
        verified_relation = verify_relation_claim(
            db,
            participant_user_id=participant_user_id,
            instance=agent_instance,
            relation_id=relation_id,
        )
    except ValueError as exc:
        raise FactRemediationError(str(exc)) from None
    if not verified_relation:
        raise FactRemediationError("relation_scope_required_for_production")
    try:
        return require_eligible_relation(db, verified_relation)
    except ValueError as exc:
        raise FactRemediationError(str(exc)) from None


def v1_summary(
    cursor: sqlite3.Cursor,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> Dict[str, Any]:
    """Text-free summary of legacy V1 ``user_facts`` rows."""
    if not table_exists(cursor, "user_facts"):
        return {
            "table_present": False,
            "scoped_current_count": 0,
            "legacy_unscoped_current_count": 0,
            "total_current_count": 0,
        }
    cols = table_columns(cursor, "user_facts")
    total_current = int(
        cursor.execute("SELECT COUNT(*) FROM user_facts WHERE is_current = 1").fetchone()[0]
    )
    if "agent_instance" in cols and "relation_id" in cols:
        scoped_current = int(
            cursor.execute(
                "SELECT COUNT(*) FROM user_facts"
                " WHERE is_current = 1 AND agent_instance = ? AND relation_id = ? AND user_id = ?",
                (agent_instance, relation_id, participant_user_id),
            ).fetchone()[0]
        )
        unscoped_current = int(
            cursor.execute(
                "SELECT COUNT(*) FROM user_facts"
                " WHERE is_current = 1 AND (agent_instance IS NULL OR agent_instance = ''"
                " OR relation_id IS NULL OR relation_id = '')"
            ).fetchone()[0]
        )
    else:
        scoped_current = 0
        unscoped_current = total_current
    return {
        "table_present": True,
        "scoped_current_count": scoped_current,
        "legacy_unscoped_current_count": unscoped_current,
        "total_current_count": total_current,
    }


def verify_fact_source(
    db: ScopedRelationsDB,
    cursor: sqlite3.Cursor,
    *,
    source_conversation_id: Any,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
    fact_type: str,
    fact_attribute: str,
    fact_value: str,
    confidence: Optional[float] = None,
    context: Optional[str] = None,
    paraphrase_attestation: Optional[str] = None,
    paraphrase_approval_id: Optional[str] = None,
    fact_id: Optional[int] = None,
    expected_version: Optional[int] = None,
    table_name: str = "user_facts_v2",
) -> Dict[str, Any]:
    """Confirm that the source conversation exists, is in scope, positively supports, and does not contradict."""
    clean_attestation: Optional[str] = None
    if paraphrase_attestation is not None:
        if not isinstance(paraphrase_attestation, str) or len(paraphrase_attestation.strip()) < 5:
            raise FactRemediationError("invalid_paraphrase_attestation")
        clean_attestation = paraphrase_attestation.strip()

    clean_approval_id: Optional[str] = None
    if paraphrase_approval_id is not None:
        if not isinstance(paraphrase_approval_id, str) or not paraphrase_approval_id.strip():
            raise FactRemediationError("invalid_paraphrase_approval_id")
        clean_approval_id = paraphrase_approval_id.strip()
        if clean_attestation is None:
            raise FactRemediationError("paraphrase_attestation_required")

    source_id = parse_positive_int(source_conversation_id)
    if source_id is None:
        return {"confirmed": False, "reason": "source_missing", "source_conversation_id": None}
    if not table_exists(cursor, "conversations"):
        return {"confirmed": False, "reason": "source_missing", "source_conversation_id": source_id}

    conv_cols = table_columns(cursor, "conversations")
    row = cursor.execute("SELECT * FROM conversations WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        return {"confirmed": False, "reason": "source_missing", "source_conversation_id": source_id}
    conv = dict(row)

    if "agent_instance" not in conv_cols or "relation_id" not in conv_cols:
        return {"confirmed": False, "reason": "source_unverifiable", "source_conversation_id": source_id}
    conv_inst = str(conv.get("agent_instance") or "")
    conv_rel = str(conv.get("relation_id") or "")
    conv_user = str(conv.get("user_id") or "")
    if not conv_inst.strip() or not conv_rel.strip():
        return {"confirmed": False, "reason": "source_unverifiable", "source_conversation_id": source_id}
    if conv_inst != agent_instance or conv_rel != relation_id or conv_user != participant_user_id:
        return {"confirmed": False, "reason": "source_out_of_scope", "source_conversation_id": source_id}
    if "origin_quarantined" in conv_cols and int(conv.get("origin_quarantined") or 0):
        return {"confirmed": False, "reason": "source_out_of_scope", "source_conversation_id": source_id}

    source_ref = f"conversation#{source_id}"
    support = verify_anchor_support(
        db,
        [source_ref],
        agent_instance=agent_instance,
        relation_id=relation_id,
        participant_user_id=participant_user_id,
    )
    if (support.get("refs") or {}).get(source_ref) != VERIFIED:
        return {
            "confirmed": False,
            "reason": "source_unverifiable",
            "source_conversation_id": source_id,
            "anchor_support": support,
        }

    user_input = str(conv.get("user_input") or "")
    ai_response = str(conv.get("ai_response") or "")
    sources = [user_input, ai_response]
    if not any(text.strip() for text in sources):
        return {"confirmed": False, "reason": "source_empty", "source_conversation_id": source_id}
    if not user_input.strip():
        return {
            "confirmed": False,
            "reason": "source_unconfirmed",
            "match_mode": None,
            "paraphrase_attested": False,
            "source_conversation_id": source_id,
            "source_ref": source_ref,
        }

    candidate_texts = [
        str(fact_value or ""),
        f"{fact_type} {fact_value}".strip(),
        f"{fact_type} {fact_attribute} {fact_value}".strip(),
        f"{fact_attribute} {fact_value}".strip(),
        f"{fact_attribute} {fact_type} {fact_value}".strip(),
    ]
    if context:
        candidate_texts.append(str(context))
    for candidate in candidate_texts:
        if candidate and any(
            has_direct_polarity_conflict(candidate, source_text) for source_text in sources
        ):
            return {
                "confirmed": False,
                "reason": "source_contradicted",
                "source_conversation_id": source_id,
                "source_ref": source_ref,
            }

    grounding = _classify_participant_grounding(
        fact_type, fact_attribute, fact_value, user_input
    )
    if grounding == "contradicted":
        return {
            "confirmed": False,
            "reason": "source_contradicted",
            "explicit_refutation": True,
            "source_conversation_id": source_id,
            "source_ref": source_ref,
        }

    if grounding == "confirmed":
        source_digest = compute_source_digest(
            source_conversation_id=source_id,
            agent_instance=agent_instance,
            relation_id=relation_id,
            participant_user_id=participant_user_id,
            user_input=user_input,
            ai_response=ai_response,
        )
        return {
            "confirmed": True,
            "reason": None,
            "match_mode": "participant_source_lexical",
            "paraphrase_attested": False,
            "source_conversation_id": source_id,
            "source_ref": source_ref,
            "source_digest": source_digest,
        }

    if clean_attestation is not None:
        approval_check = verify_paraphrase_approval(
            cursor,
            approval_id=clean_approval_id,
            attestation_text=clean_attestation,
            table_name=table_name,
            fact_id=fact_id,
            expected_version=expected_version,
            agent_instance=agent_instance,
            relation_id=relation_id,
            participant_user_id=participant_user_id,
            fact_type=fact_type,
            fact_attribute=fact_attribute,
            new_value=fact_value,
            confidence=confidence,
            context=context,
            source_conversation_id=source_id,
            user_input=user_input,
            ai_response=ai_response,
        )
        if not approval_check["verified"]:
            return {
                "confirmed": False,
                "reason": approval_check["reason"],
                "match_mode": None,
                "paraphrase_attested": False,
                "source_conversation_id": source_id,
                "source_ref": source_ref,
            }
        return {
            "confirmed": True,
            "reason": None,
            "match_mode": "paraphrase_attested",
            "paraphrase_attested": True,
            "paraphrase_approval_id": approval_check["approval_id"],
            "approver_id": approval_check["approver_id"],
            "paraphrase_attestation": clean_attestation,
            "source_digest": approval_check["source_digest"],
            "change_digest": approval_check["change_digest"],
            "source_conversation_id": source_id,
            "source_ref": source_ref,
        }

    return {
        "confirmed": False,
        "reason": "source_unconfirmed",
        "match_mode": None,
        "paraphrase_attested": False,
        "source_conversation_id": source_id,
        "source_ref": source_ref,
    }


__all__ = [
    "MAX_SQLITE_INT",
    "FactRemediationError",
    "ScopedRelationsDB",
    "_classify_participant_grounding",
    "_has_positive_participant_grounding",
    "connect_read_only",
    "connect_read_write",
    "parse_positive_int",
    "table_columns",
    "table_exists",
    "v1_summary",
    "verify_eligible_scope",
    "verify_fact_source",
]
