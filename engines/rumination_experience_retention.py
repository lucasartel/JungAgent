"""A2.5: retention of rumination derived from admitted MCP experiences.

A fragment born from ``experience#id`` (``source_kind='experience'``) carries
text derived from that experience. Tensions built on such a fragment and the
insights built on those tensions carry it further. Read-only and scoped by
agent instance; it never decides a correction, it only names the derived rows
that must stay out of later prompts, syntheses and deliveries.

* ``blocked``: the source experience has a ``pending``/``retracted`` correction
  (or is no longer ``admitted``). The derived row is withheld everywhere.
* ``any``: every experience-derived row. Used to keep these insights out of the
  admin Telegram delivery (a new outward-facing channel is a maintainer call).

Known limit: text the identity bridge already copied into identity tables is
not reachable from here; experience-derived rows are never synced to them.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Dict, List, Optional, Set, Tuple

from core.db.phase_source_lineage import INPUT_FRAGMENTS_COLUMN, parse_fragment_ids

logger = logging.getLogger(__name__)

EXPERIENCE_KIND = "experience"
EXPERIENCE_TABLE = "interiority_experiences"
_BLOCKING = ("pending", "retracted")


def _conn(db: Any) -> sqlite3.Connection:
    return getattr(db, "conn", db)


SQLITE_MAX_ID = 2 ** 63 - 1


def safe_record_id(value: Any) -> Optional[int]:
    """Positive id inside SQLite's 64-bit range, or None (never raises).

    Accepts ASCII-digit text or a real int; rejects bool, floats, other-script
    digits (``"\u00b2".isdigit()`` is True but ``int`` fails) and ids that
    would make sqlite3 raise ``OverflowError`` when bound.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif (isinstance(value, str) and len(value) <= len(str(SQLITE_MAX_ID))
          and value.isascii() and value.isdigit()):
        # Length first: ``int`` on thousands of digits raises ValueError
        # (``int_max_str_digits``), which would abort the whole instance read.
        number = int(value)
    else:
        return None
    return number if 1 <= number <= SQLITE_MAX_ID else None


def _has(conn: sqlite3.Connection, table: str, *columns: str) -> bool:
    try:
        found = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error as exc:
        logger.warning("retention schema read failed for %s: %s", table, exc)
        return False
    return bool(found) and set(columns) <= found


def blocked_experience_ids(db: Any, agent_instance: str) -> Set[int]:
    """Experiences under a blocking correction or no longer admitted."""
    conn = _conn(db)
    blocked: Set[int] = set()
    if _has(conn, "derived_correction_impacts", "agent_instance", "record_kind",
            "record_id", "state"):
        marks = ",".join("?" for _ in _BLOCKING)
        for row in conn.execute(
                "SELECT DISTINCT record_id FROM derived_correction_impacts "
                f"WHERE agent_instance=? AND record_kind='experience' AND state IN ({marks})",
                (str(agent_instance), *_BLOCKING)):
            record = safe_record_id(row[0])
            if record is not None:
                blocked.add(record)
    if _has(conn, EXPERIENCE_TABLE, "agent_instance", "lifecycle_state", "pending_review"):
        for row in conn.execute(
                f"SELECT id FROM {EXPERIENCE_TABLE} WHERE agent_instance=? "
                "AND (lifecycle_state!='admitted' OR pending_review!=0)",
                (str(agent_instance),)):
            blocked.add(int(row[0]))
    return blocked


def derived_ids(db: Any, agent_instance: str, *, blocked_only: bool) -> Dict[str, Set[int]]:
    """Fragment, tension and insight ids derived from experiences.

    Ancestry is transitive: a tension is derived when a pole fragment is, or
    when a connected tension is; an insight when its source or connected
    tensions are, or when its recorded inputs name a derived fragment.
    """
    out: Dict[str, Set[int]] = {"fragments": set(), "tensions": set(), "insights": set()}
    conn = _conn(db)
    if not _has(conn, "rumination_fragments", "agent_instance", "source_kind", "source_id"):
        return out
    blocked = blocked_experience_ids(db, agent_instance) if blocked_only else None
    for row in conn.execute(
            "SELECT id, source_id FROM rumination_fragments "
            "WHERE agent_instance=? AND source_kind=?",
            (str(agent_instance), EXPERIENCE_KIND)):
        source = str(row[1] or "")
        source_id = safe_record_id(source)
        if blocked is None or source_id is None or source_id in blocked:
            out["fragments"].add(int(row[0]))
    if not out["fragments"] or not _has(
            conn, "rumination_tensions", "agent_instance", "pole_a_fragment_ids",
            "pole_b_fragment_ids"):
        return out
    has_links = _has(conn, "rumination_tensions", "connected_tension_ids")
    has_inputs = _has(conn, "rumination_tensions", INPUT_FRAGMENTS_COLUMN)
    links = ", connected_tension_ids" if has_links else ", NULL"
    inputs = f", {INPUT_FRAGMENTS_COLUMN}" if has_inputs else ""
    unknown: Set[int] = set()
    edges: Dict[int, Set[int]] = {}
    for row in conn.execute(
            f"SELECT id, pole_a_fragment_ids, pole_b_fragment_ids{links}{inputs} "
            "FROM rumination_tensions WHERE agent_instance=?", (str(agent_instance),)):
        parsed = [parse_fragment_ids(row[1]), parse_fragment_ids(row[2])]
        # Conservative ancestry: every experience fragment the detection call
        # received, even when the model cited only ordinary fragment ids.
        if has_inputs and row[4]:
            parsed.append(parse_fragment_ids(row[4]))
        # An unreadable pole is unknown ancestry: withhold when it could matter.
        if any(p is None for p in parsed) or any(p & out["fragments"] for p in parsed):
            out["tensions"].add(int(row[0]))
        if has_links and row[3]:
            linked = parse_fragment_ids(row[3])
            if linked is None:
                unknown.add(int(row[0]))
            else:
                edges[int(row[0])] = linked
    out["tensions"] |= unknown
    changed = True
    while changed:  # fixpoint over connected tensions
        changed = False
        for tension_id, linked in edges.items():
            if tension_id not in out["tensions"] and linked & out["tensions"]:
                out["tensions"].add(tension_id)
                changed = True
    if out["tensions"] and _has(conn, "rumination_insights", "agent_instance",
                                "source_tension_id", "connected_tension_ids"):
        from core.db.phase_source_lineage import INSIGHT_SOURCES_COLUMN

        sources = (f", {INSIGHT_SOURCES_COLUMN}"
                   if _has(conn, "rumination_insights", INSIGHT_SOURCES_COLUMN) else "")
        derived_fragment_refs = {f"rumination_fragment#{i}" for i in out["fragments"]}
        for row in conn.execute(
                f"SELECT id, source_tension_id, connected_tension_ids{sources} "
                "FROM rumination_insights WHERE agent_instance=?", (str(agent_instance),)):
            linked = parse_fragment_ids(row[2]) if row[2] else set()
            recorded = str(row[3]) if sources and row[3] else ""
            if (row[1] in out["tensions"] or linked is None
                    or (linked or set()) & out["tensions"]
                    or any(ref in recorded for ref in derived_fragment_refs)):
                out["insights"].add(int(row[0]))
    return out


def exclusion(ids: Set[int], column: str = "id") -> Tuple[str, List[Any]]:
    """`` AND <column> NOT IN (...)`` for the engines' SQL readers."""
    if not ids:
        return "", []
    ordered = sorted(ids)
    return f" AND {column} NOT IN ({','.join('?' for _ in ordered)})", ordered


SCOPE_BLOCKED = "blocked"  # extro, will, delivery: only blocked derivatives
SCOPE_ALL = "all"          # intro, identity, Telegram: every experience derivative


def withheld(db: Any, agent_instance: str, kind: str, scope: str = SCOPE_BLOCKED) -> Set[int]:
    """Derivatives of ``kind`` (fragments|tensions|insights) kept out of a reader.

    The one filter every reader uses (rumination phases, Will, identity bridge,
    Telegram delivery), so a retraction, correction or erasure is honoured the
    same way everywhere. ``scope`` picks blocked-only or all experience rows.
    """
    return derived_ids(db, agent_instance, blocked_only=scope != SCOPE_ALL)[kind]


def reader_exclusion(db: Any, agent_instance: str, kind: str, *, column: str = "id",
                     scope: str = SCOPE_BLOCKED) -> Tuple[str, List[Any]]:
    """`` AND <column> NOT IN (...)`` for a reader of ``kind`` rows."""
    return exclusion(withheld(db, agent_instance, kind, scope), column)


def not_deliverable_insights(db: Any, agent_instance: str) -> Set[int]:
    """Insights derived from experiences: never pushed to the admin chat."""
    return derived_ids(db, agent_instance, blocked_only=False)["insights"]


# ---------------------------------------------------------------------------
# Readers that consumed derivatives (Will states, meta readings)
# ---------------------------------------------------------------------------

SUMMARY_REFS_KEY = "rumination_derivative_refs"
_REF_PREFIX = {"insights": "rumination_insight", "tensions": "rumination_tension"}
_REF_KIND = {prefix: kind for kind, prefix in _REF_PREFIX.items()}


def derivative_refs(db: Any, agent_instance: str, kind: str, ids: Any) -> List[str]:
    """``rumination_<kind>#id`` refs, only for ids that derive from experiences.

    Stored outside the model prompt (in the reader row's ``source_summary_json``)
    so a later retraction can withhold the Will state or meta reading that read
    them. Ids only, never text.
    """
    wanted = {i for i in map(safe_record_id, ids) if i is not None}
    if not wanted:
        return []
    derived = derived_ids(db, agent_instance, blocked_only=False)[kind]
    return sorted(f"{_REF_PREFIX[kind]}#{i}" for i in wanted & derived)


def _reader_rows(conn: sqlite3.Connection, instance: str, table: str):
    """(id, source_summary_json) of rows that recorded rumination refs."""
    if not _has(conn, table, "id", "source_summary_json"):
        return []
    # NULL stamp = pre-migration row: readers still serve it, so it is checked too.
    scoped = _has(conn, table, "agent_instance")
    where = "(agent_instance=? OR agent_instance IS NULL) AND " if scoped else ""
    params: List[Any] = [str(instance)] if scoped else []
    return conn.execute(
        f"SELECT id, source_summary_json FROM {table} "
        f"WHERE {where}source_summary_json LIKE ?", (*params, f"%{SUMMARY_REFS_KEY}%")
    ).fetchall()


def _parse_refs(raw: Any) -> Optional[List[Tuple[str, int]]]:
    """``(kind, id)`` of the recorded refs; None = unreadable (fail-closed)."""
    try:
        summary = json.loads(raw)
    except (TypeError, ValueError):
        return None
    refs = summary.get(SUMMARY_REFS_KEY) if isinstance(summary, dict) else None
    if not isinstance(refs, list):
        return None
    out: List[Tuple[str, int]] = []
    for ref in refs:
        prefix, _, tail = ref.partition("#") if isinstance(ref, str) else ("", "", "")
        kind, record = _REF_KIND.get(prefix), safe_record_id(tail)
        if kind is None or record is None:
            return None
        out.append((kind, record))
    return out


def withheld_readers(db: Any, agent_instance: str, table: str) -> Set[int]:
    """Ids of ``table`` rows (will/meta) that read a now-blocked derivative.

    Fail-closed per row: a recorded ref that is invalid (``null``, wrong type,
    unknown kind, malformed or out-of-range id), whose key holds no list, or
    that points to a derivative that no longer exists is unknown ancestry, so
    only that row stays withheld; the read never raises.
    """
    conn = _conn(db)
    rows = _reader_rows(conn, agent_instance, table)
    if not rows:
        return set()
    blocked = derived_ids(db, agent_instance, blocked_only=True)
    existing = derived_ids(db, agent_instance, blocked_only=False)
    held: Set[int] = set()
    for row_id, raw in rows:
        refs = _parse_refs(raw)
        if refs is None or any(
                record in blocked[kind] or record not in existing[kind]
                for kind, record in refs):
            held.add(int(row_id))
    return held


def derived_readers(db: Any, agent_instance: str, table: str) -> Set[int]:
    """Ids of ``table`` rows that read ANY experience derivative (any state).

    Refs are only recorded for experience-derived rows, so a non-empty list (or
    an unreadable one) means the row may carry derived text.
    """
    conn = _conn(db)
    found: Set[int] = set()
    for row_id, raw in _reader_rows(conn, agent_instance, table):
        refs = _parse_refs(raw)
        if refs is None or refs:
            found.add(int(row_id))
    return found
