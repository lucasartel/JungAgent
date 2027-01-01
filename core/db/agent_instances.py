"""Official registry for agent instances in a shared JungAgent deployment."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.db.cognitive_ownership import flag_enabled
from core.db.db_lock import db_lock

logger = logging.getLogger(__name__)

INSTANCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
INSTANCE_STATUSES = {"active", "paused", "archived"}
INSTANCE_HOST_KINDS = {
    "native", "openbot", "claude_code", "codex", "mcp_client", "other"
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _instance_id(value: Any) -> str:
    value = str(value or "").strip()
    if not INSTANCE_ID_RE.fullmatch(value):
        raise ValueError("agent_instance_id_invalid")
    return value


def _status(value: Any) -> str:
    value = str(value or "").strip().lower()
    if value not in INSTANCE_STATUSES:
        raise ValueError("agent_instance_status_invalid")
    return value


def telegram_phase_notifications_enabled(db: Any, instance_id: Optional[str]) -> bool:
    """Return True only when the instance explicitly enables Telegram phase alerts (opt-in = 1)."""
    raw_id = str(instance_id or "").strip()
    if not raw_id or not INSTANCE_ID_RE.fullmatch(raw_id):
        return False
    getter = getattr(db, "get_agent_instance", None)
    if getter is None:
        return False
    row = getter(raw_id)
    if not row:
        return False
    return flag_enabled(dict(row).get("telegram_phase_notifications_enabled"), absent=False)


class AgentInstancesDatabaseMixin:
    """Aditive SQLite registry. Relation remains a separate, orthogonal axis."""

    def _init_agent_instances_schema(self) -> None:
        from instance_config import AGENT_INSTANCE, INSTANCE_NAME

        name = str(INSTANCE_NAME or "").strip()
        now = _now()
        with db_lock(self), self.conn:
            cursor = self.conn.cursor()
            cursor.execute(
                """CREATE TABLE IF NOT EXISTS agent_instances (
                    instance_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    org_id TEXT,
                    host_kind TEXT NOT NULL DEFAULT 'native',
                    description TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    is_default INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                )"""
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_instances_status "
                "ON agent_instances(status, instance_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_instances_org "
                "ON agent_instances(org_id, status)"
            )
            cursor.execute(
                """CREATE TABLE IF NOT EXISTS agent_instance_schema_migrations (
                    migration_id TEXT PRIMARY KEY,
                    applied_at DATETIME NOT NULL
                )"""
            )
            columns = {row[1] for row in cursor.execute("PRAGMA table_info(agent_instances)")}
            if "proactivity_enabled" not in columns:
                cursor.execute(
                    "ALTER TABLE agent_instances ADD COLUMN proactivity_enabled "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            if "consciousness_loop_enabled" not in columns:
                cursor.execute(
                    "ALTER TABLE agent_instances ADD COLUMN consciousness_loop_enabled "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            if "dream_reading_enabled" not in columns:
                cursor.execute(
                    "ALTER TABLE agent_instances ADD COLUMN dream_reading_enabled "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            had_telegram_col = "telegram_phase_notifications_enabled" in columns
            if not had_telegram_col:
                cursor.execute(
                    "ALTER TABLE agent_instances ADD COLUMN telegram_phase_notifications_enabled "
                    "INTEGER NOT NULL DEFAULT 0"
                )
            migration_id = "telegram_phase_notifications_opt_in_v1"
            migration_done = (
                cursor.execute(
                    "SELECT 1 FROM agent_instance_schema_migrations WHERE migration_id = ?",
                    (migration_id,),
                ).fetchone()
                is not None
            )
            if not migration_done:
                if had_telegram_col:
                    reset_cursor = cursor.execute(
                        "UPDATE agent_instances "
                        "SET telegram_phase_notifications_enabled = 0, updated_at = ? "
                        "WHERE telegram_phase_notifications_enabled != 0",
                        (now,),
                    )
                    if reset_cursor.rowcount:
                        logger.info(
                            "agent_instances: reset telegram_phase_notifications_enabled=0 on %d "
                            "existing instance(s) for opt-in migration",
                            reset_cursor.rowcount,
                        )
                cursor.execute(
                    "INSERT INTO agent_instance_schema_migrations (migration_id, applied_at) "
                    "VALUES (?, ?)",
                    (migration_id, now),
                )
            if not name:
                logger.warning(
                    "agent_instances: default seed skipped because display name is empty"
                )
                return
            try:
                instance_id = _instance_id(AGENT_INSTANCE)
            except ValueError:
                logger.warning(
                    "agent_instances: default seed skipped because configured instance id is invalid"
                )
                return
            cursor.execute(
                """INSERT OR IGNORE INTO agent_instances
                    (instance_id, display_name, org_id, host_kind, description,
                     status, is_default, metadata_json, created_at, updated_at,
                     proactivity_enabled, consciousness_loop_enabled,
                     telegram_phase_notifications_enabled, dream_reading_enabled)
                    VALUES (?, ?, NULL, 'native', NULL, 'active', 1, '{}', ?, ?, 0, 0, 0, 0)""",
                (instance_id, name, now, now),
            )
            cursor.execute(
                "UPDATE agent_instances SET is_default=0, updated_at=? "
                "WHERE is_default=1 AND instance_id != ?",
                (now, instance_id),
            )
            cursor.execute(
                "UPDATE agent_instances SET is_default=1, updated_at=? "
                "WHERE instance_id=? AND is_default != 1",
                (now, instance_id),
            )

    def register_agent_instance(
        self,
        *,
        instance_id: str,
        display_name: str,
        org_id: Optional[str] = None,
        host_kind: str = "native",
        description: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create an instance once; repeated registration never overwrites it."""
        instance_id = _instance_id(instance_id)
        display_name = str(display_name or "").strip()
        if not display_name:
            raise ValueError("agent_instance_display_name_required")
        host_kind = str(host_kind or "").strip().lower()
        if host_kind not in INSTANCE_HOST_KINDS:
            raise ValueError("agent_instance_host_kind_invalid")
        org_id = str(org_id or "").strip() or None
        description = str(description or "").strip() or None
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("agent_instance_metadata_invalid")
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False, sort_keys=True)
        now = _now()
        with db_lock(self), self.conn:
            if org_id:
                exists = self.conn.execute(
                    "SELECT 1 FROM organizations WHERE org_id = ?", (org_id,)
                ).fetchone()
                if not exists:
                    raise ValueError("agent_instance_org_not_found")
            self.conn.execute(
                """INSERT OR IGNORE INTO agent_instances
                    (instance_id, display_name, org_id, host_kind, description,
                     status, is_default, metadata_json, created_at, updated_at,
                     proactivity_enabled, consciousness_loop_enabled,
                     telegram_phase_notifications_enabled, dream_reading_enabled)
                    VALUES (?, ?, ?, ?, ?, 'active', 0, ?, ?, ?, 0, 0, 0, 0)""",
                (instance_id, display_name, org_id, host_kind, description,
                 metadata_json, now, now),
            )
            row = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id = ?", (instance_id,)
            ).fetchone()
            return dict(row)

    def get_agent_instance(self, instance_id: str) -> Optional[Dict[str, Any]]:
        instance_id = _instance_id(instance_id)
        with db_lock(self):
            row = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id = ?", (instance_id,)
            ).fetchone()
            return dict(row) if row else None

    def list_agent_instances(self, *, status: Optional[str] = None) -> list[Dict[str, Any]]:
        if status is not None:
            status = _status(status)
        with db_lock(self):
            has_relations = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_relations'"
            ).fetchone() is not None
            has_credentials = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transport_credentials'"
            ).fetchone() is not None
            relation_count = (
                "(SELECT COUNT(*) FROM agent_relations r WHERE r.agent_instance=i.instance_id)"
                if has_relations else "0"
            )
            credential_count = (
                "(SELECT COUNT(*) FROM transport_credentials c "
                "WHERE c.agent_instance=i.instance_id AND c.revoked_at IS NULL "
                "AND (c.expires_at IS NULL OR julianday(c.expires_at)>julianday('now')))"
                if has_credentials else "0"
            )
            query = (
                "SELECT i.instance_id, i.display_name, i.org_id, i.host_kind, "
                "i.status, i.is_default, i.proactivity_enabled, "
                "i.consciousness_loop_enabled, "
                "i.telegram_phase_notifications_enabled, i.dream_reading_enabled, "
                "i.created_at, i.updated_at, "
                f"{relation_count} AS relation_count, "
                f"{credential_count} AS active_transport_credentials "
                "FROM agent_instances i"
            )
            params: tuple = ()
            if status is not None:
                query += " WHERE i.status = ?"
                params = (status,)
            query += " ORDER BY i.is_default DESC, i.instance_id"
            rows = self.conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]

    def update_agent_instance_status(self, instance_id: str, status: str) -> Dict[str, Any]:
        instance_id = _instance_id(instance_id)
        status = _status(status)
        with db_lock(self), self.conn:
            row = self.conn.execute(
                "SELECT is_default FROM agent_instances WHERE instance_id = ?", (instance_id,)
            ).fetchone()
            if row is None:
                raise ValueError("agent_instance_not_found")
            if row["is_default"] and status == "archived":
                raise ValueError("agent_instance_default_cannot_be_archived")
            self.conn.execute(
                "UPDATE agent_instances SET status = ?, updated_at = ? WHERE instance_id = ?",
                (status, _now(), instance_id),
            )
            updated = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id = ?", (instance_id,)
            ).fetchone()
            return dict(updated)

    def update_agent_instance_proactivity(self, instance_id: str, enabled: bool) -> Dict[str, Any]:
        """Set the opt-in proactivity flag for one registered instance."""
        instance_id = _instance_id(instance_id)
        if not isinstance(enabled, bool):
            raise ValueError("agent_instance_proactivity_invalid")
        with db_lock(self), self.conn:
            cursor = self.conn.execute(
                "UPDATE agent_instances SET proactivity_enabled=?, updated_at=? WHERE instance_id=?",
                (int(enabled), _now(), instance_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("agent_instance_not_found")
            row = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id=?", (instance_id,)
            ).fetchone()
            return dict(row)

    def update_agent_instance_consciousness_loop(self, instance_id: str, enabled: bool) -> Dict[str, Any]:
        """Persist the per-instance loop opt-in without changing legacy defaults."""
        instance_id = _instance_id(instance_id)
        if not isinstance(enabled, bool):
            raise ValueError("agent_instance_consciousness_loop_invalid")
        with db_lock(self), self.conn:
            cursor = self.conn.execute(
                "UPDATE agent_instances SET consciousness_loop_enabled=?, updated_at=? WHERE instance_id=?",
                (int(enabled), _now(), instance_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("agent_instance_not_found")
            row = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id=?", (instance_id,)
            ).fetchone()
            return dict(row)

    def update_agent_instance_dream_reading(self, instance_id: str, enabled: bool) -> Dict[str, Any]:
        """Persist the per-instance opt-in for symbolic dream reading (default off)."""
        instance_id = _instance_id(instance_id)
        if not isinstance(enabled, bool):
            raise ValueError("agent_instance_dream_reading_invalid")
        with db_lock(self), self.conn:
            cursor = self.conn.execute(
                "UPDATE agent_instances SET dream_reading_enabled=?, updated_at=? WHERE instance_id=?",
                (int(enabled), _now(), instance_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("agent_instance_not_found")
            row = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id=?", (instance_id,)
            ).fetchone()
            return dict(row)

    def update_agent_instance_telegram_phase_notifications(
        self, instance_id: str, enabled: bool
    ) -> Dict[str, Any]:
        """Persist the per-instance Telegram phase notification flag."""
        instance_id = _instance_id(instance_id)
        if not isinstance(enabled, bool):
            raise ValueError("agent_instance_telegram_phase_notifications_invalid")
        with db_lock(self), self.conn:
            cursor = self.conn.execute(
                "UPDATE agent_instances SET telegram_phase_notifications_enabled=?, updated_at=? WHERE instance_id=?",
                (int(enabled), _now(), instance_id),
            )
            if cursor.rowcount == 0:
                raise ValueError("agent_instance_not_found")
            row = self.conn.execute(
                "SELECT * FROM agent_instances WHERE instance_id=?", (instance_id,)
            ).fetchone()
            return dict(row)
