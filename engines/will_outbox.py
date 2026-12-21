"""Platform-neutral persistent outbox for triggered WILL deliveries."""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from engines.will_delivery_receipt import atomic, delivery_connection

logger = logging.getLogger(__name__)

VALID_WILL_NAMES = {"saber", "relacionar", "expressar"}
TERMINAL_STATUSES = {"delivered", "failed", "expired"}
DEFAULT_PENDING_TTL_HOURS = 24
EXPIRED_REASON = "pending_ttl_expired"
CLAIMED_EXPIRED_REASON = "claimed_ttl_expired"
OUTBOX_COLUMNS = (
    "id",
    "agent_instance",
    "will_expression_id",
    "will_name",
    "cycle_id",
    "payload_json",
    "status",
    "claimed_by",
    "claimed_at",
    "delivered_at",
    "created_at",
    "receipt_json",
    "failure_reason",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_utc(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def resolve_pending_ttl_hours(db: Any, *, ttl_hours: Optional[float] = None) -> float:
    """Resolve the configurable TTL for stale pending or claimed outbox deliveries."""
    if ttl_hours is not None:
        if isinstance(ttl_hours, bool) or not isinstance(ttl_hours, (int, float)):
            raise ValueError("will_outbox_ttl_invalid")
        resolved = float(ttl_hours)
        if not math.isfinite(resolved) or resolved <= 0:
            raise ValueError("will_outbox_ttl_invalid")
        return resolved
    try:
        from instance_settings import get_setting_value

        configured = get_setting_value("will_outbox_pending_ttl_hours", db)
        if configured is not None and not isinstance(configured, bool):
            resolved = float(configured)
            if math.isfinite(resolved) and resolved > 0:
                return resolved
    except Exception:
        pass
    return float(DEFAULT_PENDING_TTL_HOURS)


def _expire_stale_on_conn(
    conn: Any,
    *,
    agent_instance: Optional[str],
    cutoff: datetime,
) -> List[tuple[int, str]]:
    if agent_instance is not None:
        rows = conn.execute(
            """SELECT id, agent_instance, status, created_at, claimed_at
               FROM will_delivery_outbox
               WHERE agent_instance = ? AND status IN ('pending', 'claimed')
               ORDER BY id ASC""",
            (agent_instance,),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT id, agent_instance, status, created_at, claimed_at
               FROM will_delivery_outbox
               WHERE status IN ('pending', 'claimed')
               ORDER BY id ASC"""
        ).fetchall()
    expired: List[tuple[int, str]] = []
    for row in rows:
        outbox_id, row_instance, row_status, raw_created_at, raw_claimed_at = row
        if row_status == "pending":
            reference_ts = _parse_utc(raw_created_at)
            reason = EXPIRED_REASON
        elif row_status == "claimed":
            reference_ts = _parse_utc(raw_claimed_at)
            reason = CLAIMED_EXPIRED_REASON
        else:
            continue
        if reference_ts is None or reference_ts > cutoff:
            continue
        cursor = conn.execute(
            """UPDATE will_delivery_outbox
               SET status = 'expired', failure_reason = ?
               WHERE id = ? AND status = ?""",
            (reason, outbox_id, row_status),
        )
        if cursor.rowcount == 1:
            expired.append((outbox_id, str(row_instance)))
    return expired


def expire_stale_pending(
    db: Any,
    *,
    agent_instance: Optional[str] = None,
    ttl_hours: Optional[float] = None,
    now: Optional[datetime] = None,
) -> int:
    """Mark stale pending and claimed rows as expired without deleting rows or payloads."""
    clean_instance = (
        _clean_text(agent_instance, "agent_instance")
        if agent_instance is not None
        else None
    )
    resolved_ttl = resolve_pending_ttl_hours(db, ttl_hours=ttl_hours)
    reference = _parse_utc(now.isoformat()) if isinstance(now, datetime) else datetime.now(timezone.utc)
    if reference is None:
        reference = datetime.now(timezone.utc)
    cutoff = reference - timedelta(hours=resolved_ttl)

    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)
        expired = _expire_stale_on_conn(conn, agent_instance=clean_instance, cutoff=cutoff)
    if expired:
        logger.info(
            "WILL OUTBOX expired count=%s agent_instance=%s outbox_ids=%s ttl_hours=%s status=expired",
            len(expired),
            clean_instance or "*",
            [item[0] for item in expired],
            resolved_ttl,
        )
    return len(expired)


def _clean_text(value: Any, name: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError(f"will_outbox_{name}_required")
    return cleaned


def _row_to_item(row: Any) -> Dict[str, Any]:
    if hasattr(row, "keys"):
        data = {key: row[key] for key in row.keys()}
    else:
        data = dict(zip(OUTBOX_COLUMNS, row))
    raw_payload = data.get("payload_json") or "{}"
    try:
        parsed_payload = json.loads(raw_payload)
    except (TypeError, ValueError):
        parsed_payload = {}
    data["payload"] = parsed_payload if isinstance(parsed_payload, dict) else {}
    return data


def _select_by_id(conn: Any, outbox_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        f"SELECT {', '.join(OUTBOX_COLUMNS)} FROM will_delivery_outbox WHERE id = ?",
        (outbox_id,),
    ).fetchone()
    return _row_to_item(row) if row is not None else None


def _ensure_schema_on_conn(conn: Any) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS will_delivery_outbox (
            id INTEGER PRIMARY KEY,
            agent_instance TEXT NOT NULL,
            will_expression_id INTEGER NOT NULL,
            will_name TEXT NOT NULL,
            cycle_id TEXT,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            claimed_by TEXT,
            claimed_at DATETIME,
            delivered_at DATETIME,
            created_at DATETIME NOT NULL,
            receipt_json TEXT,
            failure_reason TEXT
        )"""
    )
    columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(will_delivery_outbox)").fetchall()
    }
    if "receipt_json" not in columns:
        conn.execute("ALTER TABLE will_delivery_outbox ADD COLUMN receipt_json TEXT")
    if "failure_reason" not in columns:
        conn.execute("ALTER TABLE will_delivery_outbox ADD COLUMN failure_reason TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_will_delivery_outbox_expression "
        "ON will_delivery_outbox(agent_instance, will_expression_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_will_delivery_outbox_pending "
        "ON will_delivery_outbox(agent_instance, status, id)"
    )


def ensure_outbox_schema(db: Any) -> None:
    """Create the outbox table and indexes idempotently."""
    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)


def enqueue_pending(
    db: Any,
    *,
    agent_instance: str,
    will_expression_id: int,
    will_name: str,
    payload: Dict[str, Any],
    cycle_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Insert one pending delivery once per (agent_instance, will_expression_id)."""
    clean_instance = _clean_text(agent_instance, "agent_instance")
    clean_will = _clean_text(will_name, "will_name")
    if clean_will not in VALID_WILL_NAMES:
        raise ValueError("will_outbox_invalid_will")
    if not isinstance(will_expression_id, int) or isinstance(will_expression_id, bool) or will_expression_id <= 0:
        raise ValueError("will_outbox_expression_id_invalid")
    if not isinstance(payload, dict):
        raise ValueError("will_outbox_payload_invalid")
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    clean_cycle = str(cycle_id).strip() if cycle_id is not None and str(cycle_id).strip() else None

    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)
        cursor = conn.execute(
            """INSERT OR IGNORE INTO will_delivery_outbox (
                agent_instance, will_expression_id, will_name, cycle_id,
                payload_json, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (clean_instance, will_expression_id, clean_will, clean_cycle, payload_json, _now()),
        )
        inserted = cursor.rowcount == 1
        row = conn.execute(
            f"""SELECT {', '.join(OUTBOX_COLUMNS)}
                FROM will_delivery_outbox
                WHERE agent_instance = ? AND will_expression_id = ?""",
            (clean_instance, will_expression_id),
        ).fetchone()
        item = _row_to_item(row)
    if inserted:
        logger.info(
            "WILL OUTBOX enqueued outbox_id=%s agent_instance=%s expression_id=%s will=%s status=%s",
            item["id"],
            clean_instance,
            will_expression_id,
            clean_will,
            item["status"],
        )
    return item


def claim_pending(
    db: Any,
    *,
    agent_instance: str,
    adapter_id: str,
    limit: int = 10,
    ttl_hours: Optional[float] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Atomically claim non-expired pending deliveries for one instance in FIFO order."""
    clean_instance = _clean_text(agent_instance, "agent_instance")
    clean_adapter = _clean_text(adapter_id, "adapter_id")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("will_outbox_limit_invalid")
    resolved_ttl = resolve_pending_ttl_hours(db, ttl_hours=ttl_hours)
    reference = _parse_utc(now.isoformat()) if isinstance(now, datetime) else datetime.now(timezone.utc)
    if reference is None:
        reference = datetime.now(timezone.utc)
    cutoff = reference - timedelta(hours=resolved_ttl)
    now_iso = reference.isoformat(timespec="seconds")
    claimed: List[Dict[str, Any]] = []
    expired: List[tuple[int, str]] = []

    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)
        expired = _expire_stale_on_conn(conn, agent_instance=clean_instance, cutoff=cutoff)
        candidates = conn.execute(
            """SELECT id FROM will_delivery_outbox
               WHERE agent_instance = ? AND status = 'pending'
               ORDER BY id ASC
               LIMIT ?""",
            (clean_instance, limit),
        ).fetchall()
        for candidate in candidates:
            outbox_id = candidate[0]
            cursor = conn.execute(
                """UPDATE will_delivery_outbox
                   SET status = 'claimed', claimed_by = ?, claimed_at = ?
                   WHERE id = ? AND agent_instance = ? AND status = 'pending'""",
                (clean_adapter, now_iso, outbox_id, clean_instance),
            )
            if cursor.rowcount == 1:
                item = _select_by_id(conn, outbox_id)
                if item is not None:
                    claimed.append(item)
    if expired:
        logger.info(
            "WILL OUTBOX expired count=%s agent_instance=%s outbox_ids=%s ttl_hours=%s status=expired",
            len(expired),
            clean_instance,
            [item[0] for item in expired],
            resolved_ttl,
        )
    if claimed:
        logger.info(
            "WILL OUTBOX claimed count=%s agent_instance=%s adapter_id=%s outbox_ids=%s",
            len(claimed),
            clean_instance,
            clean_adapter,
            [item["id"] for item in claimed],
        )
    return claimed


def mark_delivered(
    db: Any,
    *,
    outbox_id: int,
    receipt: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Mark a pending or claimed outbox item delivered (idempotent on delivered)."""
    if not isinstance(outbox_id, int) or isinstance(outbox_id, bool) or outbox_id <= 0:
        raise ValueError("will_outbox_id_invalid")
    receipt_json = json.dumps(dict(receipt or {}), ensure_ascii=False, sort_keys=True, default=str)

    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)
        current = _select_by_id(conn, outbox_id)
        if current is None:
            raise ValueError("will_outbox_item_not_found")
        if current["status"] == "delivered":
            return current
        if current["status"] in {"failed", "expired"}:
            raise ValueError("will_outbox_invalid_transition")
        conn.execute(
            """UPDATE will_delivery_outbox
               SET status = 'delivered', delivered_at = ?, receipt_json = ?
               WHERE id = ?""",
            (_now(), receipt_json, outbox_id),
        )
        updated = _select_by_id(conn, outbox_id)
    logger.info(
        "WILL OUTBOX delivered outbox_id=%s agent_instance=%s expression_id=%s status=%s",
        updated["id"],
        updated["agent_instance"],
        updated["will_expression_id"],
        updated["status"],
    )
    return updated


def mark_failed(
    db: Any,
    *,
    outbox_id: int,
    reason: str,
) -> Dict[str, Any]:
    """Mark a pending or claimed outbox item failed (idempotent on failed)."""
    if not isinstance(outbox_id, int) or isinstance(outbox_id, bool) or outbox_id <= 0:
        raise ValueError("will_outbox_id_invalid")
    clean_reason = str(reason or "").strip()[:500]

    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)
        current = _select_by_id(conn, outbox_id)
        if current is None:
            raise ValueError("will_outbox_item_not_found")
        if current["status"] == "failed":
            return current
        if current["status"] in {"delivered", "expired"}:
            raise ValueError("will_outbox_invalid_transition")
        conn.execute(
            """UPDATE will_delivery_outbox
               SET status = 'failed', failure_reason = ?
               WHERE id = ?""",
            (clean_reason, outbox_id),
        )
        updated = _select_by_id(conn, outbox_id)
    logger.info(
        "WILL OUTBOX failed outbox_id=%s agent_instance=%s expression_id=%s status=%s",
        updated["id"],
        updated["agent_instance"],
        updated["will_expression_id"],
        updated["status"],
    )
    return updated


def sync_expression_outcome(
    db: Any,
    *,
    agent_instance: str,
    will_expression_id: int,
    success: bool,
    receipt: Optional[Dict[str, Any]] = None,
    reason: Optional[str] = None,
    delivery_uncertain: bool = False,
) -> Optional[Dict[str, Any]]:
    """Sync an existing outbox item with a finalized receipt; never creates new rows."""
    clean_instance = _clean_text(agent_instance, "agent_instance")
    if delivery_uncertain:
        return None
    receipt_json = json.dumps(dict(receipt or {}), ensure_ascii=False, sort_keys=True, default=str)
    clean_reason = str(reason or "delivery_failed").strip()[:500]
    with delivery_connection(db) as conn, atomic(conn):
        _ensure_schema_on_conn(conn)
        row = conn.execute(
            f"""SELECT {', '.join(OUTBOX_COLUMNS)}
                FROM will_delivery_outbox
                WHERE agent_instance = ? AND will_expression_id = ?""",
            (clean_instance, will_expression_id),
        ).fetchone()
        if row is None:
            return None
        current = _row_to_item(row)
        if current["status"] in TERMINAL_STATUSES:
            return current
        outbox_id = current["id"]
        if success:
            conn.execute(
                """UPDATE will_delivery_outbox
                   SET status = 'delivered', delivered_at = ?, receipt_json = ?
                   WHERE id = ?""",
                (_now(), receipt_json, outbox_id),
            )
        else:
            conn.execute(
                """UPDATE will_delivery_outbox
                   SET status = 'failed', failure_reason = ?
                   WHERE id = ?""",
                (clean_reason, outbox_id),
            )
        updated = _select_by_id(conn, outbox_id)
    logger.info(
        "WILL OUTBOX synced outbox_id=%s agent_instance=%s expression_id=%s status=%s",
        updated["id"],
        updated["agent_instance"],
        updated["will_expression_id"],
        updated["status"],
    )
    return updated
