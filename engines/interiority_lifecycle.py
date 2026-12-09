"""Verified revocation and deletion operations for the M2 local circuit."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from core.db.erase import erase_is_clean, erase_relation, verify_relation_erase
from core.db.erase_files import (
    erase_relation_files, files_are_clean, verify_relation_files_erased,
)
from core.db.db_lock import db_lock, db_write
from core.db.interiority_store import CONTRACT_VERSION
from engines.interiority_scope import resolve_verified_origin


class InteriorityLifecycleMixin:
    """Circuit facade methods kept here to keep the main circuit below 500 lines."""

    def revoke_relation(
        self, *, participant_user_id: str, relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None,
    ) -> Dict[str, Any]:
        return revoke_relation(
            self.db, participant_user_id=participant_user_id, relation_id=relation_id,
            agent_instance=agent_instance, bound_instance=self._instance,
        )

    def delete_relation(
        self, *, participant_user_id: str, relation_id: Optional[str] = None,
        agent_instance: Optional[str] = None, users_root: Any = None,
        vector_adapter: Any = None, vectors_configured: Optional[bool] = None,
    ) -> Dict[str, Any]:
        return delete_relation(
            self.db, participant_user_id=participant_user_id, relation_id=relation_id,
            agent_instance=agent_instance, bound_instance=self._instance,
            users_root=users_root, vector_adapter=vector_adapter,
            vectors_configured=vectors_configured,
        )


def _verified_scope(
    db: Any, *, participant_user_id: str, relation_id: Optional[str],
    agent_instance: Optional[str], bound_instance: Optional[str],
) -> tuple[str, str, str]:
    instance, _origin, relation, participant = resolve_verified_origin(
        db, participant_user_id=participant_user_id, relation_id=relation_id,
        agent_instance=agent_instance, bound_instance=bound_instance,
    )
    if not relation:
        raise ValueError("relation_scope_required_for_production")
    return str(instance), str(participant), str(relation)


def revoke_relation(
    db: Any, *, participant_user_id: str, relation_id: Optional[str],
    agent_instance: Optional[str], bound_instance: Optional[str],
) -> Dict[str, Any]:
    """Revoke consent and access without removing the minimum audit anchor."""
    instance, participant, relation = _verified_scope(
        db, participant_user_id=participant_user_id, relation_id=relation_id,
        agent_instance=agent_instance, bound_instance=bound_instance,
    )
    stamp = datetime.now(timezone.utc).isoformat()
    with db_write(db):
        cursor = db.conn.execute(
            "UPDATE agent_relations SET status = 'revoked', consent_status = 'revoked', "
            "revoked_at = COALESCE(revoked_at, ?), updated_at = ? "
            "WHERE relation_id = ? AND agent_instance = ? AND participant_user_id = ?",
            (stamp, stamp, relation, instance, participant),
        )
        if cursor.rowcount != 1:
            raise ValueError("relation_scope_required_for_production")
        persisted = db.conn.execute(
            "SELECT revoked_at FROM agent_relations WHERE relation_id = ? "
            "AND agent_instance = ? AND participant_user_id = ?",
            (relation, instance, participant),
        ).fetchone()
        revoked_at = persisted[0]
    return {
        "contract_version": CONTRACT_VERSION,
        "operation": "revocation.revoke",
        "relation_id": relation,
        "status": "revoked",
        "revoked_at": revoked_at,
    }


def delete_relation(
    db: Any, *, participant_user_id: str, relation_id: Optional[str],
    agent_instance: Optional[str], bound_instance: Optional[str],
    users_root: Optional[Path] = None, vector_adapter: Any = None,
    vectors_configured: Optional[bool] = None,
) -> Dict[str, Any]:
    """Purge the verified Relation and report each independently checked store."""
    instance, participant, relation = _verified_scope(
        db, participant_user_id=participant_user_id, relation_id=relation_id,
        agent_instance=agent_instance, bound_instance=bound_instance,
    )
    with db_lock(db):
        revoke_relation(
            db, participant_user_id=participant, relation_id=relation,
            agent_instance=instance, bound_instance=instance,
        )
        sqlite_counts = erase_relation(db.conn, relation)
        sqlite_remaining = verify_relation_erase(db.conn, relation)
        sqlite_clean = erase_is_clean(sqlite_remaining)

        file_report = erase_relation_files(db.conn, relation, users_root=users_root)
        files_remaining = verify_relation_files_erased(
            db.conn, relation, users_root=users_root,
        )
        files_clean = (
            files_are_clean(files_remaining)
            and int(file_report.get("removal_failures", 0) or 0) == 0
        )
        vector_report: Optional[Dict[str, Any]] = None
        vectors_clean: Optional[bool] = None
        vector_configured = (
            vectors_configured is True
            or (vectors_configured is None and bool(os.getenv("QDRANT_URL")))
        )
        if vector_adapter is not None or vector_configured:
            from core.db.erase_vectors import erase_relation_vectors, vectors_are_clean

            vector_report = erase_relation_vectors(
                relation, vector_adapter, conn=db.conn, configured=vectors_configured,
            )
            vectors_clean = vectors_are_clean(vector_report)

        checks = {"sqlite": sqlite_clean, "files": files_clean}
        if vector_adapter is not None or vector_configured:
            checks["vectors"] = bool(vectors_clean)
    complete = all(checks.values())
    return {
        "contract_version": CONTRACT_VERSION,
        "operation": "deletion.delete",
        "relation_id": relation,
        "completed": complete,
        "verification": checks,
        "sqlite": {"counts": sqlite_counts, "remaining": sqlite_remaining},
        "files": {"erased": file_report, "remaining": files_remaining},
        "vectors": vector_report,
    }
