"""Opt-in, instance-scoped WILL pulse scheduler targeting the platform-neutral outbox."""
from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.db.cognitive_ownership import flag_enabled
from core.db.db_lock import db_lock
from core.db.relations import is_relation_eligible
from engines.instance_consciousness_scheduler import _InstanceDatabaseView
from security_config import proactive_messages_enabled

logger = logging.getLogger(__name__)
_LEASE_SECONDS = 180
_HEARTBEAT_SECONDS = 30
_local_locks: dict[str, threading.Lock] = {}
_local_locks_guard = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _local_lock(instance_id: str) -> threading.Lock:
    with _local_locks_guard:
        return _local_locks.setdefault(instance_id, threading.Lock())


def ensure_will_pulse_scheduler_schema(db: Any) -> None:
    """Create the durable lease table for instance-scoped WILL pulses."""
    with db_lock(db), db.conn:
        db.conn.execute(
            """CREATE TABLE IF NOT EXISTS will_pulse_scheduler_leases (
                agent_instance TEXT PRIMARY KEY,
                owner_token TEXT,
                lease_until TEXT,
                updated_at TEXT NOT NULL
            )"""
        )


def _scheduled_instance_rows(db: Any) -> List[Dict[str, Any]]:
    """Select only active instances with persisted proactivity_enabled=1."""
    rows = db.list_agent_instances(status="active")
    result: List[Dict[str, Any]] = []
    for row in rows:
        instance_id = str(row.get("instance_id") or "").strip()
        if not instance_id:
            continue
        if flag_enabled(row.get("proactivity_enabled"), absent=False):
            result.append(dict(row))
    return result


def scheduled_instance_ids(db: Any) -> List[str]:
    """Return active instance IDs opted in to proactive WILL pulses."""
    return [
        str(row.get("instance_id") or "").strip()
        for row in _scheduled_instance_rows(db)
    ]


def resolve_primary_relation(
    db: Any, instance_id: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Resolve the single eligible primary/admin Relation for one instance.

    Never falls back to a global ADMIN_USER_ID or an arbitrary participant.
    Priority matches scripts/bootstrap_admin_relation.py (role='admin'), then
    relation_type='owner', then relation_type='operator'.
    """
    clean_instance = str(instance_id or "").strip()
    lister = getattr(db, "list_agent_relations", None)
    if not clean_instance or not callable(lister):
        return None, "relations_unavailable"

    rows = lister(agent_instance=clean_instance, status="active")
    eligible: List[Dict[str, Any]] = []
    for row in rows:
        data = dict(row)
        if not is_relation_eligible(data):
            continue
        if str(data.get("agent_instance") or "").strip() != clean_instance:
            continue
        if not str(data.get("participant_user_id") or "").strip():
            continue
        if not str(data.get("relation_id") or "").strip():
            continue
        eligible.append(data)

    tiers = (
        lambda rel: str(rel.get("role") or "").strip().lower() == "admin",
        lambda rel: str(rel.get("relation_type") or "").strip().lower() == "owner",
        lambda rel: str(rel.get("relation_type") or "").strip().lower() == "operator",
    )
    for matcher in tiers:
        matches = [rel for rel in eligible if matcher(rel)]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, "primary_relation_ambiguous"
    return None, "primary_relation_missing"


def _claim_lease(db: Any, instance_id: str, owner: str) -> bool:
    now = _now()
    expiry = now + timedelta(seconds=_LEASE_SECONDS)
    with db_lock(db), db.conn:
        cursor = db.conn.execute(
            """INSERT INTO will_pulse_scheduler_leases
                   (agent_instance, owner_token, lease_until, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(agent_instance) DO UPDATE SET
                   owner_token=excluded.owner_token,
                   lease_until=excluded.lease_until,
                   updated_at=excluded.updated_at
               WHERE will_pulse_scheduler_leases.owner_token IS NULL
                  OR will_pulse_scheduler_leases.lease_until IS NULL
                  OR will_pulse_scheduler_leases.lease_until <= ?""",
            (instance_id, owner, expiry.isoformat(), now.isoformat(), now.isoformat()),
        )
        return cursor.rowcount == 1


def _renew_lease(db: Any, instance_id: str, owner: str) -> bool:
    now = _now()
    with db_lock(db), db.conn:
        cursor = db.conn.execute(
            """UPDATE will_pulse_scheduler_leases
               SET lease_until=?, updated_at=?
               WHERE agent_instance=? AND owner_token=?""",
            ((now + timedelta(seconds=_LEASE_SECONDS)).isoformat(), now.isoformat(), instance_id, owner),
        )
        return cursor.rowcount == 1


def _release_lease(db: Any, instance_id: str, owner: str) -> None:
    now = _now()
    with db_lock(db), db.conn:
        db.conn.execute(
            """UPDATE will_pulse_scheduler_leases
               SET owner_token=NULL, lease_until=NULL, updated_at=?
               WHERE agent_instance=? AND owner_token=?""",
            (now.isoformat(), instance_id, owner),
        )


def _run_one(
    db: Any,
    instance_id: str,
    engine_factory: Callable[..., Any],
    *,
    proactive_system_factory: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    relation, reason = resolve_primary_relation(db, instance_id)
    if relation is None:
        logger.info(
            "WILL PULSE skipped instance=%s reason=%s",
            instance_id,
            reason,
        )
        return {
            "instance_id": instance_id,
            "status": "skipped",
            "reason": reason,
        }

    admin_user_id = str(relation["participant_user_id"]).strip()
    relation_id = str(relation["relation_id"]).strip()

    lock = _local_lock(instance_id)
    if not lock.acquire(blocking=False):
        return {
            "instance_id": instance_id,
            "status": "skipped",
            "reason": "local_run_in_progress",
        }

    owner = uuid.uuid4().hex
    heartbeat_stop = threading.Event()
    heartbeat_lost = threading.Event()
    if not _claim_lease(db, instance_id, owner):
        lock.release()
        return {
            "instance_id": instance_id,
            "status": "skipped",
            "reason": "lease_held",
        }

    def heartbeat() -> None:
        while not heartbeat_stop.wait(_HEARTBEAT_SECONDS):
            try:
                if not _renew_lease(db, instance_id, owner):
                    heartbeat_lost.set()
                    return
            except Exception as exc:
                logger.error(
                    "Will pulse lease renewal failed instance=%s error_type=%s",
                    instance_id,
                    type(exc).__name__,
                )
                heartbeat_lost.set()
                return

    thread = threading.Thread(
        target=heartbeat, name=f"will-pulse-lease-{instance_id}", daemon=True
    )
    thread.start()
    try:
        from engines.will_outbox import expire_stale_pending

        scoped_db = _InstanceDatabaseView(db, instance_id)
        expired_outbox = expire_stale_pending(scoped_db, agent_instance=instance_id)
        engine = engine_factory(scoped_db, instance_id)
        recovery = engine.reconcile_pending_deliveries(
            admin_user_id,
            relation_id=relation_id,
            agent_instance=instance_id,
            scope_kind="relation",
        )
        if any(recovery.values()):
            logger.info(
                "WILL RECOVERY instance=%s quarantined=%s recovered=%s deferred=%s",
                instance_id,
                recovery.get("quarantined", 0),
                recovery.get("recovered", 0),
                recovery.get("deferred", 0),
            )
        proactive_executor = (
            proactive_system_factory(scoped_db, instance_id)
            if proactive_system_factory is not None
            else None
        )
        pulse = engine.run_pulse(
            admin_user_id,
            "will_pulse_scheduler",
            proactive_executor,
            relation_id=relation_id,
            agent_instance=instance_id,
            scope_kind="relation",
        )
        outcome = {
            "instance_id": instance_id,
            "relation_id": relation_id,
            "status": pulse.get("status"),
            "winner": pulse.get("winner"),
            "event_id": pulse.get("event_id"),
            "outbox_id": pulse.get("outbox_id"),
            "expired_outbox": expired_outbox,
            "reason": pulse.get("reason"),
            "recovery": recovery,
            "lease_lost": heartbeat_lost.is_set(),
        }
        logger.info(
            "WILL PULSE instance=%s status=%s winner=%s event_id=%s outbox_id=%s expired=%s reason=%s",
            outcome["instance_id"],
            outcome["status"],
            outcome["winner"],
            outcome["event_id"],
            outcome["outbox_id"],
            outcome["expired_outbox"],
            outcome["reason"],
        )
        return outcome
    except Exception as exc:
        logger.error(
            "Will pulse failed instance=%s error_type=%s",
            instance_id,
            type(exc).__name__,
        )
        return {
            "instance_id": instance_id,
            "status": "failed",
            "error_type": type(exc).__name__,
            "lease_lost": heartbeat_lost.is_set(),
        }
    finally:
        heartbeat_stop.set()
        thread.join(timeout=_HEARTBEAT_SECONDS + 1)
        try:
            _release_lease(db, instance_id, owner)
        finally:
            lock.release()


def sync_scheduled_will_pulses(
    db: Any,
    *,
    engine_factory: Optional[Callable[..., Any]] = None,
    proactive_system_factory: Optional[Callable[..., Any]] = None,
    master_enabled_fn: Optional[Callable[[], bool]] = None,
) -> List[Dict[str, Any]]:
    """Run opted-in instance WILL pulses independently; never delivers directly."""
    enabled = (
        bool(master_enabled_fn())
        if master_enabled_fn is not None
        else bool(proactive_messages_enabled())
    )
    if not enabled:
        logger.info("WILL PULSE skipped reason=proactive_master_disabled")
        return []

    if engine_factory is None:
        from will_pressure import WillPressureEngine

        engine_factory = lambda scoped_db, instance_id: WillPressureEngine(
            scoped_db, agent_instance=instance_id
        )

    ensure_will_pulse_scheduler_schema(db)
    outcomes: List[Dict[str, Any]] = []
    for row in _scheduled_instance_rows(db):
        instance_id = str(row.get("instance_id") or "").strip()
        outcomes.append(
            _run_one(
                db,
                instance_id,
                engine_factory,
                proactive_system_factory=proactive_system_factory,
            )
        )
    return outcomes
