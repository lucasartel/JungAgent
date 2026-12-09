"""Atomic, Relation-scoped readers for M1/M2 circuit operations."""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

from core.db.db_lock import db_lock
from core.db.derived_corrections import blocked_records
from core.db.interiority_store import CONTRACT_VERSION, SCOPE_REQUIRED
from core.db.knowledge_questions import question_read_scope, search_knowledge_questions
from core.db.relations import require_eligible_relation
from engines.interiority_scope import resolve_verified_origin


def _refused(operation: str) -> Dict[str, Any]:
    result = {
        "contract_version": CONTRACT_VERSION, "operation": operation,
        "scope": None, "items": [], "correction_withheld": {"pending": 0, "retracted": 0},
        "out_of_personal_scope": {}, "reason": SCOPE_REQUIRED,
    }
    if operation == "export.export":
        result["counts_by_scope"] = {}
    else:
        result["out_of_personal_scope"] = {}
    return result


def _out_of_scope_counts(db: Any, participant: str, instance: str, relation: str) -> Dict[str, int]:
    from core.db.legacy_exports import count_out_of_personal_scope

    return {
        table: count_out_of_personal_scope(
            db.conn, participant, table=table, relation_id=relation,
            agent_instance=instance, relation_column="origin_relation_id",
        )
        for table in ("knowledge_gaps", "interiority_experiences", "interiority_elaborations")
    }


def query_questions(
    db: Any, *, participant_user_id: str, query: str = "", limit: int = 10,
    relation_id: Optional[str] = None, agent_instance: Optional[str] = None,
    bound_instance: Optional[str] = None,
) -> Dict[str, Any]:
    """Read correction ledger and question rows under one shared DB guard."""
    with db_lock(db):
        try:
            instance, _origin, relation, _participant = resolve_verified_origin(
                db, participant_user_id=participant_user_id, relation_id=relation_id,
                agent_instance=agent_instance, bound_instance=bound_instance,
            )
            if not relation:
                return _refused("question.query")
            require_eligible_relation(db, str(relation))
        except ValueError:
            return _refused("question.query")

        scope = question_read_scope(
            db, participant_user_id, relation_id=relation, agent_instance=instance,
        )
        if scope is None or not scope.get("relation"):
            return _refused("question.query")
        blocked = blocked_records(db, agent_instance=instance, origin_relation_id=str(relation))
        withheld = {"pending": 0, "retracted": 0}
        for (kind, _record_id), state in blocked.items():
            if kind == "question":
                withheld[state] = withheld.get(state, 0) + 1
        rows = search_knowledge_questions(
            db, participant_user_id, query, limit=limit, relation_id=relation,
            agent_instance=instance,
            exclude_ids={record_id for (kind, record_id) in blocked if kind == "question"},
        )
        return {
            "contract_version": CONTRACT_VERSION, "operation": "question.query",
            "scope": {"agent_instance": instance, "relation_id": relation},
            "items": rows, "correction_withheld": withheld,
            "out_of_personal_scope": _out_of_scope_counts(db, participant_user_id, instance, relation),
        }


def _json(value: Any, fallback: Any) -> Any:
    try:
        return json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def export_circuit(
    db: Any, *, participant_user_id: str, relation_id: Optional[str] = None,
    agent_instance: Optional[str] = None, bound_instance: Optional[str] = None,
) -> Dict[str, Any]:
    """Export every M1/M2 row for the verified Relation, without context truncation."""
    with db_lock(db):
        try:
            instance, _origin, relation, participant = resolve_verified_origin(
                db, participant_user_id=participant_user_id, relation_id=relation_id,
                agent_instance=agent_instance, bound_instance=bound_instance,
            )
            if not relation:
                return _refused("export.export")
            require_eligible_relation(db, str(relation))
        except ValueError:
            return _refused("export.export")

        relation = str(relation)
        blocked = blocked_records(db, agent_instance=instance, origin_relation_id=relation)
        withheld = {"pending": 0, "retracted": 0}
        for state in blocked.values():
            withheld[state] = withheld.get(state, 0) + 1
        items = []

        # These readers use exact server-verified tenant keys. No participant
        # or instance-global rows are folded into a Relation export.
        questions = db.conn.execute(
            "SELECT * FROM knowledge_gaps WHERE agent_instance=? AND origin_relation_id=? "
            "AND user_id=? AND question_kind IS NOT NULL ORDER BY id",
            (instance, relation, participant),
        ).fetchall()
        for row in questions:
            item_id = int(row["id"])
            state = blocked.get(("question", item_id))
            items.append({
                "item_kind": "question", "item_id": item_id,
                "question_state": row["question_state"], "question_kind": row["question_kind"],
                "content": None if state else (row["public_question"] or row["the_gap"]),
                "withheld": bool(state), "scope": "relation",
                "scope_label": {"origin_class": row["origin_class"], "origin_relation_id": relation},
            })

        experiences = db.conn.execute(
            "SELECT * FROM interiority_experiences WHERE agent_instance=? "
            "AND origin_relation_id=? AND user_id=? ORDER BY id",
            (instance, relation, participant),
        ).fetchall()
        for row in experiences:
            state = blocked.get(("experience", int(row["id"])))
            items.append({
                "item_kind": "experience", "item_id": int(row["id"]),
                "lifecycle_state": row["lifecycle_state"], "content": None if state else row["content"],
                "pending_review": row["pending_review"], "withheld": bool(state),
                "scope": "relation", "scope_label": {
                    "origin_class": row["origin_class"], "origin_relation_id": relation,
                },
            })

        elaborations = db.conn.execute(
            "SELECT * FROM interiority_elaborations WHERE agent_instance=? "
            "AND origin_relation_id=? AND user_id=? ORDER BY id",
            (instance, relation, participant),
        ).fetchall()
        for row in elaborations:
            item_id = int(row["id"])
            state = blocked.get(("elaboration", item_id))
            voice_rows = db.conn.execute(
                "SELECT * FROM interiority_voices WHERE elaboration_id=? "
                "ORDER BY CASE voice_kind WHEN 'canto' THEN 1 WHEN 'contracanto' THEN 2 ELSE 3 END",
                (item_id,),
            ).fetchall()
            voices = []
            for voice in voice_rows:
                voice_state = blocked.get(("voice", int(voice["id"])))
                voices.append({
                    "voice": voice["voice_kind"], "status": voice["status"],
                    "content": None if state or voice_state else voice["content"],
                    "withheld": bool(state or voice_state),
                })
            items.append({
                "item_kind": "elaboration", "item_id": item_id, "status": row["status"],
                "subject": row["subject"], "warnings": _json(row["warnings_json"], []),
                "voices": voices, "withheld": bool(state), "scope": "relation",
                "scope_label": {"origin_class": row["origin_class"], "origin_relation_id": relation},
            })

        items.sort(key=lambda item: (item["item_kind"], item["item_id"]))
        return {
            "contract_version": CONTRACT_VERSION, "operation": "export.export",
            "scope": {"agent_instance": instance, "relation_id": relation},
            "items": items, "counts_by_scope": {"relation": len(items), "instance_global": 0},
            "correction_withheld": withheld,
            "out_of_personal_scope": _out_of_scope_counts(db, participant, instance, relation),
            "truncated": False, "limit": None, "offset": 0,
        }
