"""Thin OpenBot delivery adapter over the platform-neutral WILL outbox (F1.2)."""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from core.db.cognitive_ownership import flag_enabled
from core.db.relations import is_relation_eligible
from engines.interiority_scope import verify_relation_claim
from engines.will_delivery_receipt import (
    atomic,
    delivery_confirmation_recipient_matches,
    delivery_connection,
    validate_delivery_confirmation_shape,
)
from engines.will_outbox import (
    OUTBOX_COLUMNS,
    _row_to_item,
    claim_pending,
    ensure_outbox_schema,
    mark_delivered,
    mark_failed,
)

logger = logging.getLogger(__name__)

OPENBOT_TRANSPORT = "openbot"
OPENBOT_ADAPTER_ID = "openbot"
MIN_POLL_LIMIT = 1
MAX_POLL_LIMIT = 50


def _instance_proactivity_enabled(db: Any, agent_instance: str) -> bool:
    """Fail-closed per-instance proactivity check (never defaults ON)."""
    getter = getattr(db, "get_agent_instance", None)
    if getter is None:
        return False
    row = getter(str(agent_instance or "").strip())
    if not row:
        return False
    return flag_enabled(dict(row).get("proactivity_enabled"), absent=False)


def _verified_relation(
    db: Any,
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Verify the instance's active, consented Relation; never falls back globally."""
    clean_instance = str(agent_instance or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    clean_relation = str(relation_id or "").strip()
    if not clean_instance or not clean_participant or not clean_relation:
        return None
    verified_id = verify_relation_claim(
        db,
        participant_user_id=clean_participant,
        instance=clean_instance,
        relation_id=clean_relation,
    )
    if not verified_id:
        return None
    relation = db.get_agent_relation(verified_id)
    if not relation or not is_relation_eligible(relation):
        return None
    if (
        str(relation.get("agent_instance") or "").strip() != clean_instance
        or str(relation.get("participant_user_id") or "").strip() != clean_participant
    ):
        return None
    return dict(relation)


def _load_outbox_and_expression(
    db: Any,
    *,
    outbox_id: int,
    agent_instance: str,
) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    ensure_outbox_schema(db)
    with delivery_connection(db) as conn:
        row = conn.execute(
            f"""SELECT {', '.join(OUTBOX_COLUMNS)}
                FROM will_delivery_outbox
                WHERE id = ? AND agent_instance = ?""",
            (outbox_id, agent_instance),
        ).fetchone()
        if row is None:
            return None, None
        item = _row_to_item(row)
        expr_row = conn.execute(
            "SELECT * FROM will_expressions WHERE id = ?",
            (item["will_expression_id"],),
        ).fetchone()
        expression = dict(expr_row) if expr_row is not None else None
        return item, expression


def _expression_matches_scope(
    expression: Optional[Dict[str, Any]],
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> bool:
    if expression is None:
        return False
    return (
        str(expression.get("agent_instance") or "").strip() == agent_instance
        and str(expression.get("relation_id") or "").strip() == relation_id
        and str(expression.get("user_id") or "").strip() == participant_user_id
    )


class _BoundWillDatabase:
    """Delegate DB access while binding server-side WILL scope to one instance."""

    def __init__(self, db: Any, agent_instance: str):
        self._db = db
        self.agent_instance = agent_instance

    def resolve_will_scope(self, **kwargs: Any) -> Dict[str, Optional[str]]:
        supplied_bound = kwargs.get("bound_instance")
        if supplied_bound and str(supplied_bound).strip() != self.agent_instance:
            raise ValueError("agent_instance_authentication_mismatch")
        kwargs["bound_instance"] = self.agent_instance
        resolver = getattr(self._db, "resolve_will_scope", None)
        if callable(resolver):
            return resolver(**kwargs)
        from engines.will_scope import resolve_will_scope as _resolve_will_scope

        return _resolve_will_scope(self, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


def _release_claim(db: Any, *, outbox_id: int, agent_instance: str, adapter_id: str) -> None:
    """Release an out-of-scope claim so another Relation's item is never leaked or lost."""
    with delivery_connection(db) as conn, atomic(conn):
        conn.execute(
            """UPDATE will_delivery_outbox
               SET status = 'pending', claimed_by = NULL, claimed_at = NULL
               WHERE id = ? AND agent_instance = ? AND status = 'claimed' AND claimed_by = ?""",
            (outbox_id, agent_instance, adapter_id),
        )


def poll_outbox(
    db: Any,
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: Optional[str],
    limit: int = 10,
    adapter_id: str = OPENBOT_ADAPTER_ID,
) -> Dict[str, Any]:
    """Claim pending WILL deliveries scoped strictly to the verified Relation."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < MIN_POLL_LIMIT or limit > MAX_POLL_LIMIT:
        raise ValueError("will_outbox_limit_invalid")
    clean_instance = str(agent_instance or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    if not _instance_proactivity_enabled(db, clean_instance):
        logger.info(
            "OPENBOT WILL POLL skipped agent_instance=%s reason=proactivity_disabled",
            clean_instance,
        )
        return {
            "status": "disabled",
            "reason": "proactivity_disabled",
            "agent_instance": clean_instance,
            "items": [],
            "count": 0,
        }
    relation = _verified_relation(
        db,
        agent_instance=clean_instance,
        participant_user_id=clean_participant,
        relation_id=relation_id,
    )
    if relation is None:
        logger.info(
            "OPENBOT WILL POLL refused agent_instance=%s reason=relation_scope_required_for_production",
            clean_instance,
        )
        return {
            "status": "refused",
            "scope": None,
            "reason": "relation_scope_required_for_production",
            "agent_instance": clean_instance,
            "items": [],
            "count": 0,
        }
    verified_relation_id = str(relation["relation_id"])
    claimed = claim_pending(
        db,
        agent_instance=clean_instance,
        adapter_id=adapter_id,
        limit=limit,
    )
    items: List[Dict[str, Any]] = []
    for item in claimed:
        _, expression = _load_outbox_and_expression(
            db, outbox_id=item["id"], agent_instance=clean_instance
        )
        if expression is None:
            mark_failed(db, outbox_id=item["id"], reason="will_expression_not_found")
            continue
        if not _expression_matches_scope(
            expression,
            agent_instance=clean_instance,
            relation_id=verified_relation_id,
            participant_user_id=clean_participant,
        ):
            _release_claim(
                db, outbox_id=item["id"], agent_instance=clean_instance, adapter_id=adapter_id
            )
            logger.info(
                "OPENBOT WILL POLL released outbox_id=%s agent_instance=%s status=pending",
                item["id"],
                clean_instance,
            )
            continue
        payload = item.get("payload") or {}
        items.append({
            "outbox_id": item["id"],
            "agent_instance": item["agent_instance"],
            "relation_id": verified_relation_id,
            "will_expression_id": item["will_expression_id"],
            "will_name": item["will_name"],
            "cycle_id": item["cycle_id"],
            "status": item["status"],
            "claimed_by": item["claimed_by"],
            "claimed_at": item["claimed_at"],
            "created_at": item["created_at"],
            "delivery_type": payload.get("delivery_type") or "pressure_relational",
            "text": payload.get("text") or "",
            "payload": payload,
        })
    logger.info(
        "OPENBOT WILL POLL ok agent_instance=%s count=%s outbox_ids=%s",
        clean_instance,
        len(items),
        [entry["outbox_id"] for entry in items],
    )
    return {
        "status": "ok",
        "agent_instance": clean_instance,
        "relation_id": verified_relation_id,
        "items": items,
        "count": len(items),
    }


def confirm_delivery(
    db: Any,
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: Optional[str],
    outbox_id: int,
    message_ids: List[Any],
    recipient_id: Optional[str] = None,
    summary: Optional[str] = None,
) -> Dict[str, Any]:
    """Confirm an OpenBot delivery receipt and sync pressure/outbox state."""
    if not isinstance(outbox_id, int) or isinstance(outbox_id, bool) or outbox_id <= 0:
        raise ValueError("will_outbox_id_invalid")
    clean_instance = str(agent_instance or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    relation = _verified_relation(
        db,
        agent_instance=clean_instance,
        participant_user_id=clean_participant,
        relation_id=relation_id,
    )
    if relation is None:
        return {
            "status": "refused",
            "scope": None,
            "reason": "relation_scope_required_for_production",
        }
    verified_relation_id = str(relation["relation_id"])
    item, expression = _load_outbox_and_expression(
        db, outbox_id=outbox_id, agent_instance=clean_instance
    )
    if item is None:
        raise ValueError("will_outbox_item_not_found")
    if item["status"] == "expired":
        raise ValueError("will_outbox_invalid_transition")
    if not _expression_matches_scope(
        expression,
        agent_instance=clean_instance,
        relation_id=verified_relation_id,
        participant_user_id=clean_participant,
    ):
        raise ValueError("will_outbox_scope_mismatch")

    resolved_recipient = (
        str(recipient_id).strip()
        if recipient_id is not None and str(recipient_id).strip()
        else verified_relation_id
    )
    evidence = {
        "transport": OPENBOT_TRANSPORT,
        "chat_id": resolved_recipient,
        "recipient_id": resolved_recipient,
        "message_ids": list(message_ids) if isinstance(message_ids, list) else message_ids,
    }
    if not validate_delivery_confirmation_shape(evidence):
        raise ValueError("will_delivery_confirmation_required")
    payload = json.loads(expression.get("prepared_payload_json") or "{}")
    if not delivery_confirmation_recipient_matches(
        evidence, payload, relation_id=verified_relation_id
    ):
        raise ValueError("will_delivery_recipient_mismatch")

    if (
        expression.get("status") in {"delivering", "delivery_uncertain"}
        and expression.get("delivery_event_id") is not None
    ):
        from will_pressure import WillPressureEngine

        engine = WillPressureEngine(
            _BoundWillDatabase(db, clean_instance), agent_instance=clean_instance
        )
        engine.finalize_pending_delivery(
            expression["delivery_event_id"],
            clean_participant,
            expression["cycle_id"],
            expression["will_name"],
            True,
            summary if summary is not None else str(payload.get("text") or "delivered"),
            relation_id=verified_relation_id,
            agent_instance=clean_instance,
            scope_kind=expression.get("scope_kind") or "relation",
            expression_id=expression["id"],
            delivery_evidence=evidence,
        )
        updated, _ = _load_outbox_and_expression(
            db, outbox_id=outbox_id, agent_instance=clean_instance
        )
    else:
        updated = mark_delivered(db, outbox_id=outbox_id, receipt=evidence)

    logger.info(
        "OPENBOT WILL ACK delivered outbox_id=%s agent_instance=%s expression_id=%s status=%s",
        updated["id"],
        clean_instance,
        updated["will_expression_id"],
        updated["status"],
    )
    return {
        "status": updated["status"],
        "outbox_id": updated["id"],
        "agent_instance": clean_instance,
        "relation_id": verified_relation_id,
        "will_expression_id": updated["will_expression_id"],
        "delivered_at": updated.get("delivered_at"),
    }


def report_failure(
    db: Any,
    *,
    agent_instance: str,
    participant_user_id: str,
    relation_id: Optional[str],
    outbox_id: int,
    reason: str,
) -> Dict[str, Any]:
    """Mark a scoped outbox item failed without logging failure text."""
    if not isinstance(outbox_id, int) or isinstance(outbox_id, bool) or outbox_id <= 0:
        raise ValueError("will_outbox_id_invalid")
    clean_instance = str(agent_instance or "").strip()
    clean_participant = str(participant_user_id or "").strip()
    relation = _verified_relation(
        db,
        agent_instance=clean_instance,
        participant_user_id=clean_participant,
        relation_id=relation_id,
    )
    if relation is None:
        return {
            "status": "refused",
            "scope": None,
            "reason": "relation_scope_required_for_production",
        }
    verified_relation_id = str(relation["relation_id"])
    item, expression = _load_outbox_and_expression(
        db, outbox_id=outbox_id, agent_instance=clean_instance
    )
    if item is None:
        raise ValueError("will_outbox_item_not_found")
    if item["status"] == "expired":
        raise ValueError("will_outbox_invalid_transition")
    if not _expression_matches_scope(
        expression,
        agent_instance=clean_instance,
        relation_id=verified_relation_id,
        participant_user_id=clean_participant,
    ):
        raise ValueError("will_outbox_scope_mismatch")

    updated = mark_failed(db, outbox_id=outbox_id, reason=reason)
    logger.info(
        "OPENBOT WILL ACK failed outbox_id=%s agent_instance=%s expression_id=%s status=%s",
        updated["id"],
        clean_instance,
        updated["will_expression_id"],
        updated["status"],
    )
    return {
        "status": updated["status"],
        "outbox_id": updated["id"],
        "agent_instance": clean_instance,
        "relation_id": verified_relation_id,
        "will_expression_id": updated["will_expression_id"],
    }
