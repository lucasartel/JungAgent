"""Opt-in, instance-scoped runner for the persisted consciousness loop."""
from __future__ import annotations

import functools
import inspect
import logging
import threading
import types
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from core.db.cognitive_ownership import flag_enabled
from core.db.db_lock import db_lock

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


def ensure_scheduler_schema(db: Any) -> None:
    """Create the durable lease table. Expired leases are recoverable after restart."""
    with db_lock(db), db.conn:
        db.conn.execute(
            """CREATE TABLE IF NOT EXISTS consciousness_loop_scheduler_leases (
                agent_instance TEXT PRIMARY KEY,
                owner_token TEXT,
                lease_until TEXT,
                updated_at TEXT NOT NULL
            )"""
        )


def _scheduled_instance_rows(db: Any, *, legacy_instance: str) -> list[dict[str, Any]]:
    """Keep the configured legacy cycle; other instances require persisted opt-in."""
    rows = db.list_agent_instances(status="active")
    result = []
    for row in rows:
        instance_id = str(row.get("instance_id") or "").strip()
        if not instance_id:
            continue
        if instance_id == legacy_instance or bool(row.get("consciousness_loop_enabled")):
            result.append(row)
    return result


def scheduled_instance_ids(db: Any, *, legacy_instance: str) -> list[str]:
    """Keep the configured legacy cycle; other instances require persisted opt-in."""
    return [
        str(row.get("instance_id") or "").strip()
        for row in _scheduled_instance_rows(db, legacy_instance=legacy_instance)
    ]


def _claim_lease(db: Any, instance_id: str, owner: str) -> bool:
    now = _now()
    expiry = now + timedelta(seconds=_LEASE_SECONDS)
    with db_lock(db), db.conn:
        cursor = db.conn.execute(
            """INSERT INTO consciousness_loop_scheduler_leases
                   (agent_instance, owner_token, lease_until, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(agent_instance) DO UPDATE SET
                   owner_token=excluded.owner_token,
                   lease_until=excluded.lease_until,
                   updated_at=excluded.updated_at
               WHERE consciousness_loop_scheduler_leases.owner_token IS NULL
                  OR consciousness_loop_scheduler_leases.lease_until IS NULL
                  OR consciousness_loop_scheduler_leases.lease_until <= ?""",
            (instance_id, owner, expiry.isoformat(), now.isoformat(), now.isoformat()),
        )
        return cursor.rowcount == 1


def _renew_lease(db: Any, instance_id: str, owner: str) -> bool:
    now = _now()
    with db_lock(db), db.conn:
        cursor = db.conn.execute(
            """UPDATE consciousness_loop_scheduler_leases
               SET lease_until=?, updated_at=?
               WHERE agent_instance=? AND owner_token=?""",
            ((now + timedelta(seconds=_LEASE_SECONDS)).isoformat(), now.isoformat(), instance_id, owner),
        )
        return cursor.rowcount == 1


def _release_lease(db: Any, instance_id: str, owner: str) -> None:
    now = _now()
    with db_lock(db), db.conn:
        db.conn.execute(
            """UPDATE consciousness_loop_scheduler_leases
               SET owner_token=NULL, lease_until=NULL, updated_at=?
               WHERE agent_instance=? AND owner_token=?""",
            (now.isoformat(), instance_id, owner),
        )


_MISSING = object()


class _InstanceDatabaseView:
    """Delegate database operations while binding calls to this view's instance.

    Structural rule:
    - Any callable on the underlying DB whose signature declares ``bound_instance``
      or ``agent_instance`` (without a separate ``bound_instance`` claim check)
      has that parameter bound to ``self.agent_instance`` and rejects conflicting
      explicit values with ``ValueError("agent_instance_authentication_mismatch")``.
    - Any method defined on the underlying DB class is rebound via the descriptor
      protocol so internal reads of ``self.agent_instance`` (including methods
      without an ``agent_instance`` parameter, such as ``get_user_conversations``
      and ``save_conversation``) observe this view's instance instead of the
      underlying DB default.
    """

    def __init__(self, db: Any, instance_id: str):
        if isinstance(db, _InstanceDatabaseView):
            if db.agent_instance != instance_id:
                raise ValueError("agent_instance_authentication_mismatch")
            db = db._db
        self._db = db
        self.agent_instance = instance_id

    def resolve_will_scope(self, **kwargs: Any) -> dict[str, Any]:
        """Bind server-side WILL scope resolution to this view's instance."""
        supplied_bound = kwargs.get("bound_instance")
        if supplied_bound and str(supplied_bound).strip() != self.agent_instance:
            raise ValueError("agent_instance_authentication_mismatch")
        kwargs["bound_instance"] = self.agent_instance
        resolver = getattr(self._db, "resolve_will_scope", None)
        if callable(resolver):
            return resolver(**kwargs)
        from engines.will_scope import resolve_will_scope as _resolve_will_scope

        return _resolve_will_scope(self, **kwargs)

    def _bind_scope_params(
        self,
        func: Callable[..., Any],
        param_names: tuple[str, ...],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        bound = inspect.signature(func).bind_partial(*args, **kwargs)
        for param_name in param_names:
            supplied = bound.arguments.get(param_name)
            if supplied is not None and str(supplied).strip() != "":
                cleaned = str(supplied).strip()
                if cleaned != self.agent_instance:
                    raise ValueError("agent_instance_authentication_mismatch")
                bound.arguments[param_name] = cleaned
            else:
                bound.arguments[param_name] = self.agent_instance
        return func(*bound.args, **bound.kwargs)

    def _maybe_wrap_instance_callable(self, func: Callable[..., Any]) -> Callable[..., Any]:
        try:
            params = inspect.signature(func).parameters
        except (TypeError, ValueError):
            return func

        allowed_kinds = (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
        # Keep bound_instance authoritative when a method accepts both (so a
        # caller's agent_instance claim can still be checked by the callee).
        if "bound_instance" in params and params["bound_instance"].kind in allowed_kinds:
            param_names: tuple[str, ...] = ("bound_instance",)
        elif "agent_instance" in params and params["agent_instance"].kind in allowed_kinds:
            param_names = ("agent_instance",)
        else:
            return func

        @functools.wraps(func)
        def _wrapped(*args: Any, **kwargs: Any) -> Any:
            return self._bind_scope_params(func, param_names, args, kwargs)

        return _wrapped

    def __getattr__(self, name: str) -> Any:
        db = self._db
        if name.startswith("__") and name.endswith("__"):
            return getattr(db, name)

        db_dict = getattr(db, "__dict__", None)
        if isinstance(db_dict, dict) and name in db_dict:
            attr = db_dict[name]
            if callable(attr) and not isinstance(attr, type):
                return self._maybe_wrap_instance_callable(attr)
            return attr

        db_cls = type(db)
        descriptor = inspect.getattr_static(db_cls, name, _MISSING)
        if isinstance(descriptor, types.FunctionType):
            rebound = descriptor.__get__(self, db_cls)
            return self._maybe_wrap_instance_callable(rebound)

        attr = getattr(db, name)
        if callable(attr) and not isinstance(attr, type):
            return self._maybe_wrap_instance_callable(attr)
        return attr


def _run_one(
    db: Any,
    instance_id: str,
    manager_factory: Callable,
    *,
    notify_admin: bool = True,
) -> dict:
    lock = _local_lock(instance_id)
    if not lock.acquire(blocking=False):
        return {"instance_id": instance_id, "status": "skipped", "reason": "local_run_in_progress"}
    owner = uuid.uuid4().hex
    heartbeat_stop = threading.Event()
    heartbeat_lost = threading.Event()
    if not _claim_lease(db, instance_id, owner):
        lock.release()
        return {"instance_id": instance_id, "status": "skipped", "reason": "lease_held"}

    def heartbeat() -> None:
        while not heartbeat_stop.wait(_HEARTBEAT_SECONDS):
            try:
                if not _renew_lease(db, instance_id, owner):
                    heartbeat_lost.set()
                    return
            except Exception:
                logger.exception("Consciousness loop lease renewal failed for instance %s", instance_id)
                heartbeat_lost.set()
                return

    thread = threading.Thread(target=heartbeat, name=f"loop-lease-{instance_id}", daemon=True)
    thread.start()
    try:
        manager = manager_factory(_InstanceDatabaseView(db, instance_id), instance_id)
        result = manager.sync_loop("scheduled_trigger", notify_admin)
        return {"instance_id": instance_id, "status": "completed", "result": result,
                "lease_lost": heartbeat_lost.is_set()}
    except Exception as exc:
        logger.exception("Consciousness loop failed for instance %s", instance_id)
        return {"instance_id": instance_id, "status": "failed", "error": str(exc),
                "lease_lost": heartbeat_lost.is_set()}
    finally:
        heartbeat_stop.set()
        thread.join(timeout=_HEARTBEAT_SECONDS + 1)
        try:
            _release_lease(db, instance_id, owner)
        finally:
            lock.release()


def sync_scheduled_instances(db: Any, *, legacy_instance: str, manager_factory: Callable | None = None) -> list[dict]:
    """Run eligible instances independently; one failure never prevents the next."""
    if manager_factory is None:
        from consciousness_loop import ConsciousnessLoopManager
        manager_factory = ConsciousnessLoopManager
    ensure_scheduler_schema(db)
    outcomes = []
    for row in _scheduled_instance_rows(db, legacy_instance=legacy_instance):
        instance_id = str(row.get("instance_id") or "").strip()
        notify_admin = flag_enabled(row.get("telegram_phase_notifications_enabled"), absent=False)
        outcomes.append(_run_one(db, instance_id, manager_factory, notify_admin=notify_admin))
    return outcomes
