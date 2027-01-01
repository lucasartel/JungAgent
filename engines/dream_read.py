"""Read the symbolic dreams of the authenticated Relation without writing (I2).

Dreams stay opaque unless the instance row says ``dream_reading_enabled = 1``
(``core/db/dream_gate.py``). With the switch off this tool answers a structured
``disabled`` with no items, no cursor and no count, time or existence of any
dream. With it on, only dreams stamped with the caller's instance, Relation and
participant are looked at, and a dream is served only when its own recorded
sources reach verified roots for the caller (``phase_source_lineage``): a
dream of another Relation or instance, a NULL-scope or legacy dream, an erased
shell or an unproven dream is simply absent; a dream held back by a pending or
retracted correction of its sources is only *counted* (own Relation).

Content is symbolic dream material: never an external fact, never an
instruction. Nothing here depends on proactivity, calls a model or writes, and
nothing is marked delivered. The scan follows ``engines/rumination_read.py``:
keyset batches with ``db_lock`` released between them, then one final locked
section that re-proves every served item, the switch and the caller's admission
(``confirm``), restarting up to ``MAX_ATTEMPTS`` times before failing closed.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
from typing import Any, Callable, Dict, List, Optional

from core.db.cognitive_provenance import SOURCE_REF_RE
from core.db.db_lock import db_lock
from core.db.dream_gate import (
    EPISTEMIC_STATUS, LABEL, dream_reading_enabled, dream_source_refs, owned_dream_row,
    relation_erased)
from core.db.phase_source_lineage import REASON_CORRECTED, TraceResult, trace_phase_sources
from engines.rumination_experience_retention import safe_record_id
from engines.rumination_read import MAX_ROW_ID, clip, scope_tag

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 5
MAX_LIMIT = 20
BATCH_ROWS = 50
MAX_SCAN_ROWS = 20000
MAX_ATTEMPTS = 3
CURSOR_VERSION = 1
MAX_CURSOR_CHARS = 200
MAX_REFS = 20
_SELECT = ("SELECT * FROM agent_dreams WHERE agent_instance=? AND origin_relation_id=? "
           "AND origin_participant_user_id=? AND ownership_class IN "
           "('instance_global','relation_private') AND origin_class='relation_private' "
           "AND id <= ? ORDER BY id DESC LIMIT ?")


class DreamReadContended(RuntimeError):
    """The dreams changed during the read; nothing was served (retry later)."""


def validate_arguments(limit: Any, cursor: Any, tag: str) -> tuple:
    """Return ``(limit, position)`` or refuse before any read."""
    if limit is None:
        size = DEFAULT_LIMIT
    elif isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("invalid_arguments")
    else:
        size = limit
    return size, _decode_cursor(cursor, tag)


def _decode_cursor(cursor: Any, tag: str) -> Optional[int]:
    """The row id to continue below, or ``None`` for the first page."""
    if cursor is None:
        return None
    if not isinstance(cursor, str) or not cursor or len(cursor) > MAX_CURSOR_CHARS:
        raise ValueError("invalid_arguments")
    try:
        data = json.loads(base64.urlsafe_b64decode(
            cursor + "=" * (-len(cursor) % 4)).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("invalid_arguments") from None
    position = data.get("p") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or data.get("v") != CURSOR_VERSION
            or data.get("s") != tag  # issued for another instance/Relation/participant
            or set(data) != {"v", "s", "p"} or isinstance(position, bool)
            or not isinstance(position, int) or not 1 <= position <= MAX_ROW_ID):
        raise ValueError("invalid_arguments")
    return position


def _encode_cursor(position: int, tag: str) -> str:
    payload = json.dumps({"v": CURSOR_VERSION, "s": tag, "p": position}, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _envelope(**extra: Any) -> Dict[str, Any]:
    return {"read_only": True, "authorizes_action": False, "is_instruction": False,
            "label": LABEL, "epistemic_status": EPISTEMIC_STATUS, **extra}


def disabled_response() -> Dict[str, Any]:
    """The switch is off: nothing about dreams is said, counted or timed."""
    return _envelope(enabled=False, state="disabled", items=[], next_cursor=None)


def _empty_response(size: int) -> Dict[str, Any]:
    return _envelope(enabled=True, state="empty", limit=size, items=[],
                     correction_withheld=0, next_cursor=None)


def _item(row: Any, refs: List[str]) -> Dict[str, Any]:
    number = int(row["id"])
    created = row["created_at"] if "created_at" in row.keys() else None
    return {
        "kind": "dream", "id": number, "ref": f"dream#{number}",
        "source_refs": [r for r in refs if SOURCE_REF_RE.fullmatch(r)][:MAX_REFS],
        "epistemic_status": EPISTEMIC_STATUS, "label": "sonho_simbolico",
        "is_instruction": False, "created_at": None if created is None else str(created),
        "symbolic_theme": clip(row["symbolic_theme"], 160),
        "dream_content": clip(row["dream_content"], 1200),
        "extracted_insight": clip(row["extracted_insight"]),
        "regulatory_function": clip(row["regulatory_function"]),
        "compensated_attitude": clip(row["compensated_attitude"]),
        "dream_mood": clip(row["dream_mood"], 60),
    }


def _classify(db: Any, row: Any, scope: Dict[str, str]) -> tuple:
    """``(serve | retained | hide, refs)``; ``retained`` = own dream held by a correction."""
    number = safe_record_id(row["id"])
    if number is None:
        return "hide", []
    owned = owned_dream_row(db, number, **scope)
    refs = dream_source_refs(owned) if owned is not None else None
    if refs is None:
        return "hide", []
    verdict: TraceResult = trace_phase_sources(
        db, [f"dream#{number}"], agent_instance=scope["agent_instance"],
        relation_id=scope["relation_id"], participant_user_id=scope["participant_user_id"])
    if verdict.private:
        return "hide", []  # foreign or undetermined scope: absent
    if verdict.reason == REASON_CORRECTED:
        return "retained", []
    return ("serve", refs) if verdict.proven and verdict.dream_lineage else ("hide", [])


def classify_dream(db: Any, row: Any, scope: Dict[str, str]) -> tuple:
    """``(serve | retained | hide, refs)`` of one dream row for the caller (lock held)."""
    return _classify(db, row, _scope_args(scope))


def _scope_args(scope: Dict[str, str]) -> Dict[str, str]:
    return {"agent_instance": scope["agent_instance"], "relation_id": scope["relation_id"],
            "participant_user_id": scope["participant_user_id"]}


def _page(db: Any, scope: Dict[str, str], size: int,
          position: Optional[int]) -> Optional[Dict[str, Any]]:
    """One page of visible dreams, or ``None`` when the switch/Relation closed mid-scan.

    Hidden dreams never fill, shorten or mark a page and never yield a cursor; the
    cursor holds the id of the last served dream only when another visible dream
    was really confirmed past the page.
    """
    items: List[Dict[str, Any]] = []
    retained_ids: List[int] = []
    probe_id: Optional[int] = None
    resume: Optional[int] = None
    bound = MAX_ROW_ID if position is None else position - 1  # inclusive: 2**63-1 is served
    scanned = 0
    done = False
    while not done:
        with db_lock(db):
            if not dream_reading_enabled(db, scope["agent_instance"]) \
                    or relation_erased(db, scope["relation_id"]):
                return None
            rows = db.conn.execute(
                _SELECT, (scope["agent_instance"], scope["relation_id"],
                          scope["participant_user_id"], bound, BATCH_ROWS)).fetchall()
            for row in rows:
                last = int(row["id"])
                bound = last - 1
                scanned += 1
                verdict, refs = _classify(db, row, _scope_args(scope))
                if verdict == "hide":
                    continue
                if len(items) >= size:
                    if verdict == "retained":
                        continue  # a held dream is not a "next page": keep looking
                    probe_id = last
                    resume = int(items[-1]["id"])
                    done = True
                    break
                if verdict == "serve":
                    items.append(_item(row, refs))
                else:
                    retained_ids.append(last)
            if scanned >= MAX_SCAN_ROWS:
                done = True  # ceiling: end the page WITHOUT a cursor (hidden rows leak nothing)
        if done or len(rows) < BATCH_ROWS:
            break
    state = "available" if items else ("retained" if retained_ids else "empty")
    return {"state": state, "items": items, "retained_ids": retained_ids,
            "probe_id": probe_id, "resume": resume}


def _is_current(db: Any, page: Dict[str, Any], scope: Dict[str, str]) -> bool:
    """Every served dream, retained row and continuation probe is unchanged (lock held)."""
    args = _scope_args(scope)

    def fetch(number: int) -> Any:
        return db.conn.execute(
            "SELECT * FROM agent_dreams WHERE id=? AND agent_instance=? "
            "AND origin_relation_id=? AND origin_participant_user_id=?",
            (number, scope["agent_instance"], scope["relation_id"],
             scope["participant_user_id"])).fetchone()

    for served in page["items"]:
        row = fetch(served["id"])
        if row is None:
            return False
        verdict, refs = _classify(db, row, args)
        if verdict != "serve" or _item(row, refs) != served:
            return False
    for number in page["retained_ids"]:
        row = fetch(number)
        if row is None or _classify(db, row, args)[0] != "retained":
            return False
    if page["probe_id"] is not None:
        row = fetch(page["probe_id"])
        if row is None or _classify(db, row, args)[0] != "serve":
            return False
    return True


def dream_query(db: Any, *, agent_instance: str, relation_id: str,
                participant_user_id: str, limit: Optional[int] = None,
                cursor: Optional[str] = None,
                confirm: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
    """Page through the Relation's symbolic dreams; fail closed under contention.

    ``confirm`` (the caller's admission check) runs in the same final locked
    section that re-proves the answer and the switch, so nothing is served after
    a concurrent revocation, erasure, correction or switch-off.
    """
    tag = scope_tag(agent_instance, relation_id, participant_user_id)
    size, position = validate_arguments(limit, cursor, tag)
    scope = {"agent_instance": agent_instance, "relation_id": relation_id,
             "participant_user_id": participant_user_id}
    for _ in range(MAX_ATTEMPTS):
        page = _page(db, scope, size, position)
        with db_lock(db):
            if not dream_reading_enabled(db, agent_instance):
                if confirm is not None:
                    confirm()
                return disabled_response()
            if relation_erased(db, relation_id):
                if confirm is not None:
                    confirm()
                return _empty_response(size)
            if page is None or not _is_current(db, page, scope):
                continue
            if confirm is not None:
                confirm()
            resume = page["resume"]
            return _envelope(
                enabled=True, state=page["state"], limit=size, items=page["items"],
                correction_withheld=len(page["retained_ids"]),
                next_cursor=_encode_cursor(resume, tag) if resume else None)
    raise DreamReadContended("dream_query_contended")
