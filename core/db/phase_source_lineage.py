"""Prove that phase sources carry no dream lineage before a phase is disclosed.

Dream existence and content are gated by M5. Conversation and registered host
anchors are direct inputs. Rumination fragments, tensions, insights and MCP
experiences are derived: ``trace_phase_sources`` follows them across several
hops (cycle guard, bounded depth) and they only count when every path reaches a
conversation or host anchor. A dream ancestor, an unknown origin, a missing row
or anything of another type is not proven: fail closed.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Iterable

from core.db.cognitive_provenance import SOURCE_REF_RE

logger = logging.getLogger(__name__)

_DIRECT_TYPES = frozenset({"conversation", "mcp_host"})
_MAX_LINEAGE_IDS = 500


def _fragment_ids(raw: Any) -> set[int] | None:
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(values, list) or len(values) > _MAX_LINEAGE_IDS:
        return None
    ids: set[int] = set()
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit():
            return None
        ids.add(int(value))
    return ids


REASON_DREAM = "dream_ancestor"
REASON_UNKNOWN = "unknown_origin"
REASON_UNPROVEN = "unproven_origin"
REASON_DEPTH = "depth_exceeded"
REASON_INVALID = "invalid_ref"
REASON_UNREADABLE = "lineage_unreadable"
MAX_TRACE_DEPTH = 8
MAX_TRACE_NODES = 500


class TraceResult:
    """Verdict of a transitive source trace: ``proven`` only if nothing is open."""

    __slots__ = ("proven", "dream", "reason")

    def __init__(self, proven: bool, dream: bool = False, reason: str | None = None):
        self.proven = proven
        self.dream = dream
        self.reason = reason

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"TraceResult(proven={self.proven}, dream={self.dream}, reason={self.reason})"


class _Trace:
    def __init__(self, db: Any, agent_instance: str | None,
                 relation_id: str | None, max_depth: int, max_nodes: int):
        self.db = db
        self.cursor = db.conn.cursor()
        self.agent_instance = agent_instance
        self.relation_id = relation_id
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.visited: set[str] = set()
        self.dream = False
        self.reason: str | None = None
        self._columns: dict[str, set[str]] = {}

    def fail(self, reason: str) -> bool:
        if self.reason is None or reason == REASON_DREAM:
            self.reason = reason
        return False

    def columns(self, table: str) -> set[str]:
        if table not in self._columns:
            self._columns[table] = {
                row[1] for row in self.cursor.execute(f"PRAGMA table_info({table})")
            }
        return self._columns[table]

    def node(self, ref: Any, depth: int) -> bool:
        if not isinstance(ref, str) or not SOURCE_REF_RE.fullmatch(ref):
            return self.fail(REASON_INVALID)
        if ref in self.visited:
            return True  # cycle guard: the node is already being proven
        if depth > self.max_depth:
            return self.fail(REASON_DEPTH)
        if len(self.visited) >= self.max_nodes:
            return self.fail(REASON_DEPTH)
        self.visited.add(ref)
        kind, _, raw_id = ref.partition("#")
        if kind in _DIRECT_TYPES:
            return True
        if kind == "dream":
            self.dream = True
            return self.fail(REASON_DREAM)
        if not raw_id.isdigit():
            return self.fail(REASON_INVALID)
        number = int(raw_id)
        if kind == "rumination_fragment":
            return self.fragments({number})
        if kind == "rumination_insight":
            return self.insight(number, depth)
        if kind == "experience":
            return self.experience(number, depth)
        return self.fail(REASON_UNPROVEN)

    def fragments(self, ids: set[int]) -> bool:
        if not ids:
            return self.fail(REASON_UNKNOWN)
        marks = ",".join("?" for _ in ids)
        rows = self.cursor.execute(
            f"SELECT id, source_kind FROM rumination_fragments WHERE id IN ({marks})",
            tuple(sorted(ids)),
        ).fetchall()
        if len(rows) != len(ids):
            return self.fail(REASON_UNKNOWN)
        proven = True
        for row in rows:
            kind = str(row["source_kind"] or "")
            if kind == "dream":
                self.dream = True
                proven = self.fail(REASON_DREAM)
            elif kind != "conversation":
                proven = self.fail(REASON_UNPROVEN)
        return proven

    def insight(self, insight_id: int, depth: int) -> bool:
        columns = self.columns("rumination_insights")
        if "source_tension_id" not in columns:
            return self.fail(REASON_UNREADABLE)
        select = "source_tension_id" + (
            ", connected_tension_ids" if "connected_tension_ids" in columns else "")
        row = self.cursor.execute(
            f"SELECT {select} FROM rumination_insights WHERE id=?", (insight_id,)
        ).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        if row["source_tension_id"] is None:
            return self.fail(REASON_UNPROVEN)
        tension_ids = [row["source_tension_id"]]
        if "connected_tension_ids" in row.keys() and row["connected_tension_ids"]:
            extra = _fragment_ids(row["connected_tension_ids"])
            if extra is None:
                return self.fail(REASON_UNREADABLE)
            tension_ids.extend(sorted(extra))
        return all([self.tension(t, depth + 1) for t in tension_ids])

    def tension(self, tension_id: Any, depth: int) -> bool:
        key = f"tension#{tension_id}"
        if key in self.visited:
            return True
        if depth > self.max_depth or len(self.visited) >= self.max_nodes:
            return self.fail(REASON_DEPTH)
        self.visited.add(key)
        columns = self.columns("rumination_tensions")
        if not {"pole_a_fragment_ids", "pole_b_fragment_ids"} <= columns:
            return self.fail(REASON_UNREADABLE)
        select = "pole_a_fragment_ids, pole_b_fragment_ids" + (
            ", connected_tension_ids" if "connected_tension_ids" in columns else "")
        row = self.cursor.execute(
            f"SELECT {select} FROM rumination_tensions WHERE id=?", (tension_id,)
        ).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        first = _fragment_ids(row["pole_a_fragment_ids"])
        second = _fragment_ids(row["pole_b_fragment_ids"])
        if first is None or second is None:
            return self.fail(REASON_UNREADABLE)
        proven = self.fragments(first | second)
        if "connected_tension_ids" in row.keys() and row["connected_tension_ids"]:
            linked = _fragment_ids(row["connected_tension_ids"])
            if linked is None:
                return self.fail(REASON_UNREADABLE)
            for other in sorted(linked):
                proven = self.tension(other, depth + 1) and proven
        return proven

    def experience(self, experience_id: int, depth: int) -> bool:
        columns = self.columns("interiority_experiences")
        if not {"agent_instance", "origin_relation_id", "source_refs_json"} <= columns:
            return self.fail(REASON_UNREADABLE)
        row = self.cursor.execute(
            "SELECT agent_instance, user_id, origin_relation_id, source_refs_json "
            "FROM interiority_experiences WHERE id=?", (experience_id,)
        ).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        if self.agent_instance is not None and row["agent_instance"] != self.agent_instance:
            return self.fail(REASON_UNPROVEN)
        if self.relation_id is not None and row["origin_relation_id"] != self.relation_id:
            return self.fail(REASON_UNPROVEN)
        try:
            refs = json.loads(row["source_refs_json"] or "[]")
        except (TypeError, ValueError):
            return self.fail(REASON_UNREADABLE)
        if not isinstance(refs, list) or not refs or len(refs) > _MAX_LINEAGE_IDS:
            return self.fail(REASON_UNPROVEN)
        if self.agent_instance is not None and self.relation_id is not None:
            # Scoped: the roots the experience cites must belong to this Relation
            # too (defence in depth over the admission-time check).
            direct = [r for r in refs if isinstance(r, str)
                      and r.partition("#")[0] in _DIRECT_TYPES]
            if direct:
                from core.db.knowledge_question_anchors import verify_anchor_support
                support = verify_anchor_support(
                    self.db, direct, agent_instance=self.agent_instance,
                    relation_id=self.relation_id, participant_user_id=row["user_id"],
                    read_only=True)
                if not support.get("supported"):
                    return self.fail(REASON_UNPROVEN)
        return all([self.node(ref, depth + 1) for ref in refs])


def trace_phase_sources(
    db: Any,
    source_refs: Iterable[Any],
    *,
    agent_instance: str | None = None,
    relation_id: str | None = None,
    max_depth: int = MAX_TRACE_DEPTH,
    max_nodes: int = MAX_TRACE_NODES,
) -> TraceResult:
    """Follow every source to a verifiable origin: conversations or host anchors.

    Walks insights, tensions, fragments and MCP experiences across several hops
    with a visited set (cycles terminate) and bounded depth and size. A dream
    ancestor, an unknown or unclassified origin, a missing row or an exhausted
    bound is never proven. With a scope, experiences must belong to it.
    """
    refs = list(source_refs)
    if not refs:
        return TraceResult(False, False, REASON_UNKNOWN)
    try:
        trace = _Trace(db, agent_instance, relation_id, max_depth, max_nodes)
        proven = all([trace.node(ref, 0) for ref in refs])
        return TraceResult(proven and not trace.dream, trace.dream, None if proven else trace.reason)
    except sqlite3.Error as exc:
        logger.warning("phase source lineage unverifiable: %s", exc)
        return TraceResult(False, False, REASON_UNREADABLE)


def phase_sources_may_include_private_dream(
    db: Any,
    source_refs: Iterable[Any],
    *,
    agent_instance: str | None = None,
    relation_id: str | None = None,
) -> bool:
    """True unless every source is proven to descend only from verifiable origins.

    MCP experiences count only with a full scope (instance and Relation): an
    unscoped experience is not ownership proof, so it fails closed.
    """
    refs = list(source_refs)
    if not refs:
        return False
    scoped = agent_instance is not None and relation_id is not None
    if not scoped and any(isinstance(r, str) and r.startswith("experience#") for r in refs):
        return True
    return not trace_phase_sources(
        db, refs, agent_instance=agent_instance, relation_id=relation_id).proven


def phase_sources_include_dream(db: Any, source_refs: Iterable[Any]) -> bool:
    """True only when a source is a dream or provably derived from one.

    Unproven lineage is not a dream: it is withheld, not hidden.
    """
    refs = [ref for ref in source_refs if isinstance(ref, str) and SOURCE_REF_RE.fullmatch(ref)]
    if not refs:
        return False
    try:
        return trace_phase_sources(db, refs).dream
    except sqlite3.Error:  # pragma: no cover - trace_phase_sources already catches
        return False


# Public handle for producers that must cite the fragments behind a tension.
parse_fragment_ids = _fragment_ids
