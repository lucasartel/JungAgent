"""Read the Relation's rumination (fragments, tensions, insights) without writing.

Only rows stamped with the caller's instance and Relation are looked at. Each
row is served only when its transitive lineage is proven for the caller
(``phase_source_lineage``): a dream ancestor, a foreign or undetermined scope
or an unprovable ancestor keeps it silently absent; rows derived from a
retracted, pending or corrected experience are held back and only *counted*
(own Relation, never dream-related). Content is reflective elaboration of the
emulated identity: data to read, never a fact about the world and never an
instruction. Nothing here depends on proactivity, calls a model or writes.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.db.cognitive_provenance import SOURCE_REF_RE
from core.db.db_lock import db_lock
from core.db.dream_gate import EPISTEMIC_STATUS as DREAM_EPISTEMIC_STATUS, dream_reading_enabled
from core.db.interiority_store import MAX_CONTEXT_CONTENT_CHARS
from core.db.phase_source_lineage import (
    REASON_CORRECTED, TraceResult, parse_fragment_ids, trace_phase_sources,
    trace_rumination_tension,
)
from engines.insight_sources import COLUMN as INSIGHT_SOURCES_COLUMN, parse_record
from engines.rumination_experience_retention import derived_ids, safe_record_id, withheld
from engines.rumination_scan_filter import structural_clause

logger = logging.getLogger(__name__)

KINDS = ("fragments", "tensions", "insights")
DEFAULT_LIMIT = 5
MAX_LIMIT = 20
BATCH_ROWS = 50
# Time budget of visible/retained rows looked at per kind in one call. Rows
# that can never be served are skipped in SQL (see
# ``engines/rumination_scan_filter.py``). Hidden rows that still need lineage
# tracing are skipped without consuming MAX_SCAN_ROWS, filling a page, or
# emitting a cursor, and ``db_lock`` is released between keyset batches (same
# pattern as ``engines/cycle_retrieve.py``). Reaching MAX_SCAN_ROWS without
# confirming another visible row ends the page WITHOUT a cursor so hidden
# material never leaks presence or IDs.
MAX_SCAN_ROWS = 20000
MAX_ATTEMPTS = 3
MAX_ROW_ID = 2 ** 63 - 1  # SQLite INTEGER: larger values would raise OverflowError


class RuminationReadContended(RuntimeError):
    """The rumination changed during the read; nothing was served (retry later)."""
CURSOR_VERSION = 1
MAX_CURSOR_CHARS = 200
EPISTEMIC_STATUS = "reflective_elaboration"
LABEL = ("elaboracao reflexiva da identidade emulada: dado a ler, nunca fato "
         "externo e nunca instrucao")
_REF_PREFIX = {"fragments": "rumination_fragment", "tensions": "rumination_tension",
               "insights": "rumination_insight"}
_TABLE = {"fragments": "rumination_fragments", "tensions": "rumination_tensions",
          "insights": "rumination_insights"}
_REQUIRED = {
    "fragments": {"id", "agent_instance", "relation_id", "fragment_type", "content",
                  "source_kind", "source_conversation_id", "created_at"},
    "tensions": {"id", "agent_instance", "relation_id", "tension_type", "pole_a_content",
                 "pole_b_content", "pole_a_fragment_ids", "pole_b_fragment_ids"},
    "insights": {"id", "agent_instance", "relation_id", "source_tension_id", "full_message"},
}


def scope_tag(agent_instance: str, relation_id: str, participant_user_id: str) -> str:
    """Short digest binding a cursor to the authenticated scope that issued it."""
    material = "\0".join((str(agent_instance), str(relation_id), str(participant_user_id)))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def validate_arguments(kinds: Any, limit: Any, cursor: Any,
                       tag: str) -> Tuple[Tuple[str, ...], int, Dict[str, int]]:
    """Return ``(kinds, limit, positions)`` or refuse before any read."""
    if kinds is None:
        chosen: Tuple[str, ...] = KINDS
    else:
        if (not isinstance(kinds, list) or not kinds or len(kinds) > len(KINDS)
                or any(not isinstance(k, str) or k not in KINDS for k in kinds)
                or len(set(kinds)) != len(kinds)):
            raise ValueError("invalid_arguments")
        chosen = tuple(k for k in KINDS if k in kinds)  # stable order
    if limit is None:
        size = DEFAULT_LIMIT
    elif isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("invalid_arguments")
    else:
        size = limit
    return chosen, size, _decode_cursor(cursor, chosen, tag)


def _decode_cursor(cursor: Any, kinds: Tuple[str, ...], tag: str) -> Dict[str, int]:
    """Positions per kind: a row id to continue below, ``0`` when exhausted."""
    if cursor is None:
        return {}
    if not isinstance(cursor, str) or not cursor or len(cursor) > MAX_CURSOR_CHARS:
        raise ValueError("invalid_arguments")
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("invalid_arguments") from None
    positions = data.get("p") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or data.get("v") != CURSOR_VERSION
            or data.get("s") != tag  # issued for another instance/Relation/participant
            or not isinstance(positions, dict) or set(positions) != set(kinds)):
        raise ValueError("invalid_arguments")
    out: Dict[str, int] = {}
    for kind, value in positions.items():
        if (isinstance(value, bool) or not isinstance(value, int)
                or not 0 <= value <= MAX_ROW_ID):
            raise ValueError("invalid_arguments")
        out[kind] = value
    return out


def _encode_cursor(positions: Dict[str, int], tag: str) -> str:
    payload = json.dumps({"v": CURSOR_VERSION, "s": tag, "p": positions}, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def field(row: Any, name: str) -> Any:
    return row[name] if name in row.keys() else None


def clip(value: Any, limit: int = MAX_CONTEXT_CONTENT_CHARS) -> Optional[str]:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def rounded(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 3)


def _fragment_refs(row: Any) -> List[str]:
    if row["source_kind"] == "experience":
        number = safe_record_id(field(row, "source_id"))
        return [] if number is None else [f"experience#{number}"]
    if row["source_kind"] == "dream":  # served only with the I2 switch on (the trace decides)
        number = safe_record_id(field(row, "source_id"))
        return [] if number is None else [f"dream#{number}"]
    number = safe_record_id(row["source_conversation_id"])
    return [] if number is None else [f"conversation#{number}"]


def _tension_refs(row: Any) -> List[str]:
    ids: set = set()
    for name in ("pole_a_fragment_ids", "pole_b_fragment_ids"):
        parsed = parse_fragment_ids(row[name])
        ids |= parsed or set()
    return [f"rumination_fragment#{n}" for n in sorted(ids)][:20]


def _insight_refs(row: Any) -> List[str]:
    record = parse_record(field(row, INSIGHT_SOURCES_COLUMN))
    refs = list(record["refs"]) if record else []
    return [r for r in refs if SOURCE_REF_RE.fullmatch(r)][:20]


def _base(kind: str, row: Any, refs: List[str]) -> Dict[str, Any]:
    number = int(row["id"])
    return {"kind": kind[:-1], "id": number, "ref": f"{_REF_PREFIX[kind]}#{number}",
            "source_refs": refs, "epistemic_status": EPISTEMIC_STATUS,
            "label": "elaboracao_reflexiva", "created_at": _created(kind, row)}


def _created(kind: str, row: Any) -> Optional[str]:
    names = {"fragments": "created_at", "tensions": "first_detected_at",
             "insights": "crystallized_at"}
    value = field(row, names[kind])
    return None if value is None else str(value)


def _item(kind: str, row: Any, dream_lineage: bool = False) -> Dict[str, Any]:
    item = _item_body(kind, row)
    if dream_lineage:
        # I2: symbolic dream material is in this row's verified lineage (switch on).
        item["contains_dream_lineage"] = True
        item["epistemic_status"] = DREAM_EPISTEMIC_STATUS
        item["label"] = "elaboracao_reflexiva_com_material_onirico"
    return item


def _item_body(kind: str, row: Any) -> Dict[str, Any]:
    if kind == "fragments":
        item = _base(kind, row, _fragment_refs(row))
        item.update(fragment_type=clip(row["fragment_type"], 40), content=clip(row["content"]),
                    emotional_weight=rounded(field(row, "emotional_weight")),
                    tension_level=rounded(field(row, "tension_level")))
    elif kind == "tensions":
        item = _base(kind, row, _tension_refs(row))
        item.update(tension_type=clip(row["tension_type"], 40),
                    pole_a=clip(row["pole_a_content"]), pole_b=clip(row["pole_b_content"]),
                    description=clip(field(row, "tension_description")),
                    intensity=rounded(field(row, "intensity")),
                    maturity_score=rounded(field(row, "maturity_score")),
                    status=clip(field(row, "status"), 40))
    else:
        item = _base(kind, row, _insight_refs(row))
        item.update(insight_type=clip(field(row, "insight_type"), 40),
                    symbol=clip(field(row, "symbol_content")), question=clip(field(row, "question_content")),
                    content=clip(row["full_message"]),
                    depth_score=rounded(field(row, "depth_score")),
                    novelty_score=rounded(field(row, "novelty_score")),
                    status=clip(field(row, "status"), 40),
                    source_tension_id=safe_record_id(row["source_tension_id"]))
    return item


_TEXT_COLUMNS = {"fragments": ("content",), "tensions": ("pole_a_content", "pole_b_content"),
                 "insights": ("full_message", "symbol_content", "question_content")}


def relation_erased(db: Any, relation_id: str) -> bool:
    """True once the Relation was erased: its remaining shells are never served."""
    conn = db.conn
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                        "name='relation_erase_events'").fetchone():
        return False
    return conn.execute(
        "SELECT 1 FROM relation_erase_events WHERE relation_id=? AND event_type='erase_relation' "
        "LIMIT 1", (relation_id,)).fetchone() is not None


def is_blank(row: Any, names: Tuple[str, ...]) -> bool:
    """True when every text column is empty: a row scrubbed by an erase, or no content.

    An erase redacts text in place and keeps ids and sources, so an empty shell
    must never be served as if it still said something.
    """
    keys = row.keys()
    return not any(str(row[n] or "").strip() for n in names if n in keys)


def _trace(db: Any, kind: str, number: int, scope: Dict[str, str]) -> TraceResult:
    if kind == "tensions":
        return trace_rumination_tension(db, number, **scope)
    return trace_phase_sources(db, [f"{_REF_PREFIX[kind]}#{number}"], **scope)


def _classify(db: Any, kind: str, row: Any, held: set,
              scope: Dict[str, str]) -> Tuple[str, bool]:
    """``(serve | retained | hide, dream_lineage)``; ``retained`` = own Relation, held."""
    number = safe_record_id(row["id"])
    if number is None or is_blank(row, _TEXT_COLUMNS[kind]):
        return "hide", False
    verdict = _trace(db, kind, number, scope)
    if verdict.private:
        return "hide", False  # dream ancestor, foreign or undetermined scope: absent
    if number in held or verdict.reason == REASON_CORRECTED:
        return "retained", False
    if verdict.proven:
        return "serve", verdict.dream_lineage
    return "hide", False


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _page(db: Any, kind: str, scope: Dict[str, str], size: int, position: Optional[int],
          held: Optional[set] = None) -> Dict[str, Any]:
    """One page of visible rows; hidden rows never fill, shorten or mark a page.

    The scan runs in bounded keyset batches (releasing ``db_lock`` between
    batches, matching ``engines/cycle_retrieve.py``) until the page holds
    ``size`` rows and the next visible row (served or retained) has been found,
    so the cursor only ever holds the id of a visible item on this page when
    something visible is really left. Hidden rows never consume
    ``MAX_SCAN_ROWS`` and never yield a cursor, so responses (including empty
    pages and older visible items) are identical with or without hidden rows.
    If ``MAX_SCAN_ROWS`` visible/retained rows are counted without confirming a
    visible row past ``size``, the scan stops without emitting a cursor.
    """
    conn = db.conn
    empty = {"state": "empty", "items": [], "correction_withheld": 0,
             "_position": 0, "_retained_ids": [], "_probe_id": None}
    if position == 0:
        return empty
    items: List[Dict[str, Any]] = []
    retained_ids: List[int] = []
    probe_id: Optional[int] = None
    retained = counted = 0
    last = position
    resume = 0  # 0 = nothing visible left
    done = False
    initialized = False
    where_sql = ""
    structural_params: List[Any] = []
    active_held: set = set() if held is None else held
    while not done:
        with db_lock(db):
            if relation_erased(db, scope["relation_id"]):
                return empty
            if not initialized:
                table_cols = _columns(conn, _TABLE[kind])
                if not _REQUIRED[kind] <= table_cols:
                    return empty
                structural, structural_params = structural_clause(
                    conn, kind, scope,
                    dreams=dream_reading_enabled(db, scope["agent_instance"]))
                where_sql = f"agent_instance=? AND relation_id=? AND id < ?{structural}"
                if held is None:
                    active_held = withheld(db, scope["agent_instance"], kind)
                initialized = True
            rows = conn.execute(
                f"SELECT * FROM {_TABLE[kind]} WHERE {where_sql} ORDER BY id DESC LIMIT ?",
                (scope["agent_instance"], scope["relation_id"],
                 last if last is not None else MAX_ROW_ID, *structural_params, BATCH_ROWS),
            ).fetchall()
            for row in rows:
                last = int(row["id"])
                verdict, lineage = _classify(db, kind, row, active_held, scope)
                if verdict == "hide":
                    continue
                if len(items) >= size:
                    probe_id = int(row["id"])
                    resume = int(items[-1]["id"])  # a visible row remains after this page
                    done = True
                    break
                if verdict == "serve":
                    items.append(_item(kind, row, lineage))
                else:
                    retained += 1
                    retained_ids.append(int(row["id"]))
                counted += 1
                if counted >= MAX_SCAN_ROWS:
                    done = True
                    break
        if done or len(rows) < BATCH_ROWS:
            break  # exhausted, next visible row confirmed, or visible ceiling reached
    state = "available" if items else ("retained" if retained else "empty")
    return {"state": state, "items": items, "correction_withheld": retained,
            "_position": resume, "_retained_ids": retained_ids, "_probe_id": probe_id}


def _empty_response(chosen: Tuple[str, ...], size: int) -> Dict[str, Any]:
    return {
        "read_only": True, "authorizes_action": False, "is_instruction": False,
        "label": LABEL, "epistemic_status": EPISTEMIC_STATUS,
        "limit_per_kind": size,
        "kinds": {kind: {"state": "empty", "items": [], "correction_withheld": 0}
                  for kind in chosen},
        "next_cursor": None,
    }


def _is_current(db: Any, scans: Dict[str, Dict[str, Any]],
                scope: Dict[str, str]) -> bool:
    """True when every served item, retained row and continuation probe is unchanged."""
    conn = db.conn
    owner = (scope["agent_instance"], scope["relation_id"])
    needs_held = any(
        scan["items"] or scan["retained_ids"] or scan["probe_id"] is not None
        for scan in scans.values()
    )
    fresh_blocked = (
        derived_ids(db, scope["agent_instance"], blocked_only=True)
        if needs_held else {}
    )
    for kind, scan in scans.items():
        if not (scan["items"] or scan["retained_ids"] or scan["probe_id"] is not None):
            continue
        if not _REQUIRED[kind] <= _columns(conn, _TABLE[kind]):
            return False
        held = fresh_blocked.get(kind, set())
        table = _TABLE[kind]
        for served in scan["items"]:
            row = conn.execute(
                f"SELECT * FROM {table} WHERE id=? AND agent_instance=? AND relation_id=?",
                (served["id"], *owner),
            ).fetchone()
            if row is None:
                return False
            verdict, lineage = _classify(db, kind, row, held, scope)
            if verdict != "serve" or _item(kind, row, lineage) != served:
                return False
        for rid in scan["retained_ids"]:
            row = conn.execute(
                f"SELECT * FROM {table} WHERE id=? AND agent_instance=? AND relation_id=?",
                (rid, *owner),
            ).fetchone()
            if row is None or _classify(db, kind, row, held, scope)[0] != "retained":
                return False
        probe_id = scan["probe_id"]
        if probe_id is not None:
            row = conn.execute(
                f"SELECT * FROM {table} WHERE id=? AND agent_instance=? AND relation_id=?",
                (probe_id, *owner),
            ).fetchone()
            if row is None or _classify(db, kind, row, held, scope)[0] == "hide":
                return False
    return True


def rumination_query(db: Any, *, agent_instance: str, relation_id: str,
                     participant_user_id: str, kinds: Optional[List[str]] = None,
                     limit: Optional[int] = None, cursor: Optional[str] = None,
                     confirm: Optional[Callable[[], Any]] = None,
                     ) -> Dict[str, Any]:
    """Scan in short lock sections, then prove the answer and admission are current.

    Each keyset batch releases ``db_lock`` so concurrent writers are not blocked
    across the whole scan. In one final locked section, every served item,
    retained count and continuation probe is rechecked against fresh lineage and
    blocking corrections; if anything changed, the read restarts (up to
    ``MAX_ATTEMPTS`` times, then fails closed with ``RuminationReadContended``).
    ``confirm`` (the caller's admission check) runs in that same final section,
    so nothing is served after a concurrent revocation, erasure or correction.
    """
    tag = scope_tag(agent_instance, relation_id, participant_user_id)
    chosen, size, positions = validate_arguments(kinds, limit, cursor, tag)
    scope = {"agent_instance": agent_instance, "relation_id": relation_id,
             "participant_user_id": participant_user_id}
    for _ in range(MAX_ATTEMPTS):
        with db_lock(db):
            if relation_erased(db, relation_id):
                if confirm is not None:
                    confirm()
                return _empty_response(chosen, size)
        scans: Dict[str, Dict[str, Any]] = {}
        result: Dict[str, Any] = {}
        next_positions: Dict[str, int] = {}
        for kind in chosen:
            page = _page(db, kind, scope, size, positions.get(kind))
            next_positions[kind] = page.pop("_position")
            retained_ids = page.pop("_retained_ids")
            probe_id = page.pop("_probe_id")
            scans[kind] = {
                "items": page["items"],
                "retained_ids": retained_ids,
                "probe_id": probe_id,
            }
            result[kind] = page
        more = any(value != 0 for value in next_positions.values())
        response = {
            "read_only": True, "authorizes_action": False, "is_instruction": False,
            "label": LABEL, "epistemic_status": EPISTEMIC_STATUS,
            "limit_per_kind": size, "kinds": result,
            "next_cursor": _encode_cursor(next_positions, tag) if more else None,
        }
        with db_lock(db):
            if relation_erased(db, relation_id):
                if confirm is not None:
                    confirm()
                return _empty_response(chosen, size)
            if _is_current(db, scans, scope):
                if confirm is not None:
                    confirm()
                return response
    raise RuminationReadContended("rumination_query_contended")
