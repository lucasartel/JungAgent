"""Prove that phase sources reach a verified root and carry no private lineage.

Dream existence and content are gated by M5: opaque by default. I2 opens them
only for an instance with ``dream_reading_enabled = 1`` and only for a dream
that strictly belongs to the caller's Relation (``core/db/dream_gate.py``);
such a lineage is proven but flagged ``dream_lineage``. The only valid roots are
``conversation#`` and ``mcp_host#`` anchors that ``verify_anchor_support``
confirms for the caller's instance, Relation and participant. Rumination
fragments, tensions, insights and MCP experiences are derived: every hop is
scoped (instance and Relation of the row), every leaf is verified, and a node
counts only when a path from it actually reaches a verified root.

- A node already on the active recursion stack is neutral, never proof: a cycle
  with no way out to a verified root is not proven (fail closed).
- A fragment is only as good as its real origin conversation, not its
  ``source_kind`` label; an insight only as good as the inputs it recorded.
- A dream ancestor, a foreign scope or an undetermined scope (NULL instance or
  Relation) marks the result ``private``: readers treat such a phase exactly
  like an absent one.
- Anything unknown, unreadable, unscoped or past a bound is not proven.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Iterable, Optional

from core.db.cognitive_provenance import SOURCE_REF_RE
from core.db.dream_gate import dream_reading_enabled, dream_source_refs, owned_dream_row
from engines.insight_sources import COLUMN as INSIGHT_SOURCES_COLUMN, loose_refs, parse_record

logger = logging.getLogger(__name__)

_DIRECT_TYPES = frozenset({"conversation", "mcp_host"})
_MAX_LINEAGE_IDS = 500
# A2.5: experience fragments a detection call received (ids only, additive column).
INPUT_FRAGMENTS_COLUMN = "experience_input_fragment_ids"


def tension_fragment_ids(row: Any, columns: Iterable[str]) -> Optional[set]:
    """Every fragment a tension stands on: both poles plus the recorded inputs.

    ``None`` when any recorded list is unreadable (unknown ancestry, fail closed).
    """
    first = _fragment_ids(row["pole_a_fragment_ids"])
    second = _fragment_ids(row["pole_b_fragment_ids"])
    if first is None or second is None:
        return None
    ids = first | second
    if INPUT_FRAGMENTS_COLUMN in columns and row[INPUT_FRAGMENTS_COLUMN]:
        inputs = _fragment_ids(row[INPUT_FRAGMENTS_COLUMN])
        if inputs is None:
            return None
        ids |= inputs
    return ids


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
        if len(str(value)) > 19 or not 1 <= int(value) <= 2 ** 63 - 1:
            return None  # outside SQLite's int64: unreadable, never an OverflowError
        ids.add(int(value))
    return ids


REASON_DREAM = "dream_ancestor"
REASON_SCOPE = "out_of_scope"
REASON_SCOPE_UNDETERMINED = "scope_undetermined"
REASON_UNKNOWN = "unknown_origin"
REASON_UNPROVEN = "unproven_origin"
REASON_DEPTH = "depth_exceeded"
REASON_INVALID = "invalid_ref"
REASON_UNREADABLE = "lineage_unreadable"
REASON_INSIGHT = "insight_sources_incomplete"
REASON_ROOTLESS = "rootless_cycle"
REASON_CORRECTED = "anchor_unsupported"
_MAX_RECORD_ID = 2 ** 63 - 1
_MAX_ID_DIGITS = len(str(_MAX_RECORD_ID))
MAX_TRACE_DEPTH = 8
MAX_TRACE_NODES = 500


class TraceResult:
    """Verdict of a transitive trace. ``private`` means: act as if it were absent."""

    __slots__ = ("proven", "dream", "private", "reason", "dream_lineage", "dream_ids")

    def __init__(self, proven: bool, dream: bool = False, reason: str | None = None,
                 private: bool = False, dream_lineage: bool = False,
                 dream_ids: Iterable[int] = ()):
        self.proven = proven
        self.dream = dream
        self.private = bool(private or dream)
        self.reason = reason
        # I2: a verified dream of the caller's own Relation is in the lineage.
        self.dream_lineage = bool(dream_lineage and proven)
        # Ids of the verified dreams of the caller's Relation behind the lineage
        # (only meaningful, and only filled, when the whole lineage is proven).
        self.dream_ids = tuple(sorted(set(dream_ids))) if self.dream_lineage else ()

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return (f"TraceResult(proven={self.proven}, dream={self.dream}, "
                f"private={self.private}, reason={self.reason})")


class _Trace:
    def __init__(self, db: Any, agent_instance: str | None, relation_id: str | None,
                 participant_user_id: str | None, max_depth: int, max_nodes: int):
        self.db = db
        self.cursor = db.conn.cursor()
        self.agent_instance = agent_instance
        self.relation_id = relation_id
        self.participant = participant_user_id
        self.scoped = bool(agent_instance and relation_id and participant_user_id)
        self.max_depth = max_depth
        self.max_nodes = max_nodes
        self.stack: set[str] = set()
        self.memo: dict[str, bool] = {}
        self.expanded = 0
        self.dream = False
        self.dream_lineage = False
        self.dream_ids: set[int] = set()
        self.private = False
        self.reason: str | None = None
        # Fail closed: the switch is read from the instance row, never trusted from a caller.
        self.dreams = self.scoped and dream_reading_enabled(db, agent_instance)
        self._columns: dict[str, set[str]] = {}

    # -- bookkeeping -----------------------------------------------------
    def fail(self, reason: str) -> bool:
        if reason in (REASON_DREAM, REASON_SCOPE, REASON_SCOPE_UNDETERMINED):
            self.private = True
        if self.reason is None or reason == REASON_DREAM:
            self.reason = reason
        return False

    def columns(self, table: str) -> set[str]:
        if table not in self._columns:
            self._columns[table] = {
                row[1] for row in self.cursor.execute(f"PRAGMA table_info({table})")
            }
        return self._columns[table]

    def in_scope(self, row: Any, instance_col: str, relation_col: str) -> bool:
        """Row-level scope: exact instance and Relation.

        A mismatch is foreign and a NULL is an undetermined owner: both are
        private (the caller must answer as if the result did not exist).
        """
        if not self.scoped:
            return True  # unscoped traces only look for dream ancestry
        if row[instance_col] is None or row[relation_col] is None:
            return self.fail(REASON_SCOPE_UNDETERMINED)
        if (str(row[instance_col]) != str(self.agent_instance)
                or str(row[relation_col]) != str(self.relation_id)):
            return self.fail(REASON_SCOPE)
        return True

    # -- graph walk ------------------------------------------------------
    def node(self, ref: Any, depth: int) -> Optional[bool]:
        """True: reaches a verified root. False: broken. None: only a back-edge."""
        if not isinstance(ref, str) or not SOURCE_REF_RE.fullmatch(ref):
            return self.fail(REASON_INVALID)
        if ref in self.stack:
            return None
        if ref in self.memo:
            return self.memo[ref]
        if depth > self.max_depth or self.expanded >= self.max_nodes:
            return self.fail(REASON_DEPTH)
        self.expanded += 1
        self.stack.add(ref)
        try:
            result = self._expand(ref, depth)
        finally:
            self.stack.discard(ref)
        if result is not None:
            self.memo[ref] = result
        return result

    def _expand(self, ref: str, depth: int) -> Optional[bool]:
        kind, _, raw_id = ref.partition("#")
        if kind == "dream" and not self.dreams:
            self.dream = True
            return self.fail(REASON_DREAM)
        if not (raw_id.isascii() and raw_id.isdigit() and len(raw_id) <= _MAX_ID_DIGITS):
            return self.fail(REASON_INVALID)
        number = int(raw_id)
        if not 1 <= number <= _MAX_RECORD_ID:  # sqlite3 raises OverflowError beyond int64
            return self.fail(REASON_INVALID)
        if kind == "dream":
            return self.dream_node(number, depth)
        if kind in _DIRECT_TYPES:
            return self.root(kind, number)
        if kind == "rumination_fragment":
            return self.fragment(number, depth)
        if kind == "rumination_insight":
            return self.insight(number, depth)
        if kind == "experience":
            return self.experience(number, depth)
        if kind == "meta":
            self.meta_dream_hint(number)
        return self.fail(REASON_UNPROVEN)

    def combine(self, results: list) -> Optional[bool]:
        if any(item is False for item in results):
            return False
        if any(item is True for item in results):
            return True
        return None

    # -- leaves ----------------------------------------------------------
    def root(self, kind: str, number: int) -> bool:
        from core.db.knowledge_question_anchors import (
            MISSING, UNAUTHORIZED, VERIFIED, verify_anchor_support)

        if not self.scoped:
            return self.fail(REASON_UNPROVEN)
        ref = f"{kind}#{number}"
        verdict = verify_anchor_support(
            self.db, [ref], agent_instance=self.agent_instance,
            relation_id=self.relation_id, participant_user_id=self.participant,
            read_only=True)["refs"].get(ref)
        if verdict == UNAUTHORIZED:
            return self.fail(REASON_SCOPE)
        if verdict == MISSING:
            return self.fail(REASON_UNKNOWN)
        if verdict != VERIFIED:
            return self.fail(REASON_UNPROVEN)
        if kind == "conversation" and "user_id" in self.columns("conversations"):
            owner = self.cursor.execute(
                "SELECT user_id FROM conversations WHERE id=?", (number,)).fetchone()
            if owner is not None and owner["user_id"] is not None \
                    and str(owner["user_id"]) != str(self.participant):
                return self.fail(REASON_SCOPE)
        return True

    def dream_node(self, number: int, depth: int) -> Optional[bool]:
        """I2: a dream of the caller's own Relation, proven through its own sources.

        Anything not strictly owned (other Relation or instance, NULL scope,
        legacy class, erased shell) stays a dream ancestor: opaque as before.
        Its recorded sources must themselves reach verified roots, so a dream
        built on a corrected or retracted experience is held like any derivative.
        """
        row = owned_dream_row(
            self.db, number, agent_instance=self.agent_instance,
            relation_id=self.relation_id, participant_user_id=self.participant)
        refs = dream_source_refs(row) if row is not None else None
        if refs is None:
            self.dream = True
            return self.fail(REASON_DREAM)
        result = self.combine([self.node(ref, depth + 1) for ref in refs])
        if result is True:
            self.dream_lineage = True
            self.dream_ids.add(number)
        return result

    def fragment(self, fragment_id: int, depth: int = 0) -> Optional[bool]:
        columns = self.columns("rumination_fragments")
        needed = {"agent_instance", "relation_id", "source_kind", "source_conversation_id"}
        if not needed <= columns:
            return self.fail(REASON_UNREADABLE)
        origin_cols = "".join(
            f", {name}" if name in columns else f", NULL AS {name}"
            for name in ("source_table", "source_id"))
        row = self.cursor.execute(
            "SELECT agent_instance, relation_id, source_kind, source_conversation_id"
            f"{origin_cols} FROM rumination_fragments WHERE id=?",
            (fragment_id,)).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        kind = str(row["source_kind"] or "")
        if kind == "dream" and not self.dreams:
            self.dream = True
            return self.fail(REASON_DREAM)
        if not self.in_scope(row, "agent_instance", "relation_id"):
            return False
        if kind == "dream":
            # I2: the residue of a dream is only as good as the dream row itself.
            dream_id = row["source_id"]
            if row["source_table"] != "agent_dreams" or isinstance(dream_id, bool) \
                    or not str(dream_id or "").isdigit():
                self.dream = True
                return self.fail(REASON_DREAM)
            return self.node(f"dream#{int(dream_id)}", depth + 1)
        if kind == "experience":
            # A2.5: the fragment came from an admitted MCP experience. The
            # label alone proves nothing: the real ``experience#id`` must
            # verify (scope, admission, correction, root) at the next hop.
            exp_id = row["source_id"]
            if row["source_table"] != "interiority_experiences" or isinstance(exp_id, bool) \
                    or not str(exp_id or "").isdigit():
                return self.fail(REASON_UNPROVEN)
            return self.node(f"experience#{int(exp_id)}", depth + 1)
        origin = row["source_conversation_id"]
        if kind != "conversation" or isinstance(origin, bool) or not str(origin or "").isdigit():
            return self.fail(REASON_UNPROVEN)
        # Never the label alone: the real origin conversation must verify here.
        return self.node(f"conversation#{int(origin)}", depth + 1)

    def insight(self, insight_id: int, depth: int) -> Optional[bool]:
        columns = self.columns("rumination_insights")
        if not {"agent_instance", "relation_id", "source_tension_id"} <= columns:
            return self.fail(REASON_UNREADABLE)
        extra = [name for name in ("connected_tension_ids", INSIGHT_SOURCES_COLUMN) if name in columns]
        row = self.cursor.execute(
            "SELECT agent_instance, relation_id, source_tension_id"
            + "".join(f", {name}" for name in extra)
            + " FROM rumination_insights WHERE id=?", (insight_id,)).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        if not self.in_scope(row, "agent_instance", "relation_id"):
            return False
        # Completeness and privacy are separate questions: an old or incomplete
        # insight is never proven, but it is still walked so that a dream, foreign
        # or uncertain ancestor behind it keeps it opaque (``private``).
        raw = row[INSIGHT_SOURCES_COLUMN] if INSIGHT_SOURCES_COLUMN in extra else None
        record = parse_record(raw)
        source = row["source_tension_id"]
        complete = record is not None and source is not None and record["tension_id"] == source
        tension_ids = [] if source is None else [source]
        if "connected_tension_ids" in extra and row["connected_tension_ids"]:
            linked = _fragment_ids(row["connected_tension_ids"])
            if linked is None:
                complete = False
                self.fail(REASON_UNREADABLE)
            else:
                tension_ids.extend(sorted(linked))
        results = [self.tension(t, depth + 1) for t in tension_ids]
        recorded = record["refs"] if record is not None else loose_refs(raw)
        results.extend(self.node(ref, depth + 1) for ref in recorded)
        if complete and not self.recorded_covers_tension(source, set(record["refs"])):
            complete = False
        if source is None:
            self.fail(REASON_UNPROVEN)
            complete = False
        if not complete:
            # Old insight or an input without a verifiable anchor: retained.
            results.append(self.fail(REASON_INSIGHT))
        return self.combine(results)

    def recorded_covers_tension(self, tension_id: int, recorded: set) -> bool:
        """Every fragment of the source tension must be among the recorded inputs."""
        if "pole_a_fragment_ids" not in self.columns("rumination_tensions"):
            return False
        columns = self.columns("rumination_tensions")
        extra = f", {INPUT_FRAGMENTS_COLUMN}" if INPUT_FRAGMENTS_COLUMN in columns else ""
        row = self.cursor.execute(
            f"SELECT pole_a_fragment_ids, pole_b_fragment_ids{extra} FROM rumination_tensions "
            "WHERE id=?", (tension_id,)).fetchone()
        if row is None:
            return False
        fragments = tension_fragment_ids(row, columns)
        if fragments is None:
            return False
        return {f"rumination_fragment#{value}" for value in fragments} <= recorded

    def tension(self, tension_id: Any, depth: int) -> Optional[bool]:
        key = f"tension#{tension_id}"
        if key in self.stack:
            return None
        if key in self.memo:
            return self.memo[key]
        if depth > self.max_depth or self.expanded >= self.max_nodes:
            return self.fail(REASON_DEPTH)
        self.expanded += 1
        self.stack.add(key)
        try:
            result = self._tension(tension_id, depth)
        finally:
            self.stack.discard(key)
        if result is not None:
            self.memo[key] = result
        return result

    def _tension(self, tension_id: Any, depth: int) -> Optional[bool]:
        columns = self.columns("rumination_tensions")
        if not {"agent_instance", "relation_id", "pole_a_fragment_ids",
                "pole_b_fragment_ids"} <= columns:
            return self.fail(REASON_UNREADABLE)
        select = "agent_instance, relation_id, pole_a_fragment_ids, pole_b_fragment_ids" + (
            ", connected_tension_ids" if "connected_tension_ids" in columns else "") + (
            f", {INPUT_FRAGMENTS_COLUMN}" if INPUT_FRAGMENTS_COLUMN in columns else "")
        row = self.cursor.execute(
            f"SELECT {select} FROM rumination_tensions WHERE id=?", (tension_id,)).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        if not self.in_scope(row, "agent_instance", "relation_id"):
            return False
        fragments = tension_fragment_ids(row, columns)
        if fragments is None:
            return self.fail(REASON_UNREADABLE)
        if not fragments:
            return self.fail(REASON_UNKNOWN)
        results = [self.node(f"rumination_fragment#{value}", depth + 1) for value in sorted(fragments)]
        if "connected_tension_ids" in row.keys() and row["connected_tension_ids"]:
            linked = _fragment_ids(row["connected_tension_ids"])
            if linked is None:
                return self.fail(REASON_UNREADABLE)
            results.extend(self.tension(other, depth + 1) for other in sorted(linked))
        return self.combine(results)

    def experience(self, experience_id: int, depth: int) -> Optional[bool]:
        columns = self.columns("interiority_experiences")
        if not {"agent_instance", "origin_relation_id", "source_refs_json"} <= columns:
            return self.fail(REASON_UNREADABLE)
        row = self.cursor.execute(
            "SELECT agent_instance, origin_relation_id, source_refs_json "
            "FROM interiority_experiences WHERE id=?", (experience_id,)).fetchone()
        if row is None:
            return self.fail(REASON_UNKNOWN)
        if not self.in_scope(row, "agent_instance", "origin_relation_id"):
            return False
        try:
            refs = json.loads(row["source_refs_json"] or "[]")
        except (TypeError, ValueError):
            return self.fail(REASON_UNREADABLE)
        if not isinstance(refs, list) or not refs or len(refs) > _MAX_LINEAGE_IDS:
            return self.fail(REASON_UNPROVEN)
        if self.scoped and not self.experience_admitted(experience_id):
            return False
        return self.combine([self.node(ref, depth + 1) for ref in refs])

    def experience_admitted(self, experience_id: int) -> bool:
        """Admitted, not quarantined and not under correction (same gate as anchors)."""
        from core.db.knowledge_question_anchors import VERIFIED, verify_anchor_support

        ref = f"experience#{experience_id}"
        verdict = verify_anchor_support(
            self.db, [ref], agent_instance=self.agent_instance,
            relation_id=self.relation_id, participant_user_id=self.participant,
            read_only=True)["refs"].get(ref)
        return True if verdict == VERIFIED else self.fail(REASON_CORRECTED)

    def meta_dream_hint(self, meta_id: int) -> None:
        """A meta note is never a root, but one built on a dream is private."""
        if "source_summary_json" not in self.columns("agent_meta_consciousness"):
            return
        row = self.cursor.execute(
            "SELECT source_summary_json FROM agent_meta_consciousness WHERE id=?",
            (meta_id,)).fetchone()
        if row is None:
            return
        try:
            summary = json.loads(row["source_summary_json"] or "{}")
        except (TypeError, ValueError):
            return
        refs = summary.get("source_refs") if isinstance(summary, dict) else None
        flag = summary.get("has_dream") if isinstance(summary, dict) else None
        if (isinstance(refs, list) and any(isinstance(r, str) and r.startswith("dream#") for r in refs)) \
                or (flag not in (None, 0, False)):
            self.dream = True
            self.fail(REASON_DREAM)


def trace_phase_sources(
    db: Any,
    source_refs: Iterable[Any],
    *,
    agent_instance: str | None = None,
    relation_id: str | None = None,
    participant_user_id: str | None = None,
    max_depth: int = MAX_TRACE_DEPTH,
    max_nodes: int = MAX_TRACE_NODES,
) -> TraceResult:
    """Follow every source to a verified root: a real conversation or host anchor.

    Walks insights, tensions, fragments and MCP experiences with scope checked at
    every hop and every root verified for the Relation and participant. Cycles
    never prove themselves. Without a full scope nothing is ever proven; the
    trace then only reports dream ancestry.
    """
    refs = list(source_refs)
    if not refs:
        return TraceResult(False, False, REASON_UNKNOWN)
    try:
        if agent_instance and relation_id and not participant_user_id:
            participant_user_id = _participant_of(db, agent_instance, relation_id)
        trace = _Trace(db, agent_instance, relation_id, participant_user_id,
                       max_depth, max_nodes)
        results = [trace.node(ref, 0) for ref in refs]
        proven = trace.scoped and all(item is True for item in results)
        reason = None
        if not proven:
            reason = trace.reason or (REASON_ROOTLESS if trace.scoped else REASON_UNPROVEN)
        return TraceResult(proven and not trace.dream, trace.dream, reason, trace.private,
                           trace.dream_lineage, trace.dream_ids)
    except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        logger.warning("phase source lineage unverifiable: %s", exc)
        return TraceResult(False, False, REASON_UNREADABLE)


def trace_rumination_tension(
    db: Any,
    tension_id: Any,
    *,
    agent_instance: str,
    relation_id: str,
    participant_user_id: str,
) -> TraceResult:
    """Same verdict as :func:`trace_phase_sources`, for one tension row.

    Tensions have no public ``type#id`` ref in the canonical grammar, so readers
    that serve tensions (``rumination.query``) trace them through this handle.
    """
    if (isinstance(tension_id, bool) or not isinstance(tension_id, int)
            or not 1 <= tension_id <= _MAX_RECORD_ID):
        return TraceResult(False, False, REASON_INVALID)
    try:
        trace = _Trace(db, agent_instance, relation_id, participant_user_id,
                       MAX_TRACE_DEPTH, MAX_TRACE_NODES)
        verdict = trace.tension(tension_id, 0)
        proven = trace.scoped and verdict is True
        reason = None
        if not proven:
            reason = trace.reason or (REASON_ROOTLESS if trace.scoped else REASON_UNPROVEN)
        return TraceResult(proven and not trace.dream, trace.dream, reason, trace.private,
                           trace.dream_lineage, trace.dream_ids)
    except (sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        logger.warning("tension lineage unverifiable: %s", exc)
        return TraceResult(False, False, REASON_UNREADABLE)


def _participant_of(db: Any, agent_instance: str, relation_id: str) -> str | None:
    row = db.conn.execute(
        "SELECT participant_user_id FROM agent_relations WHERE relation_id=? AND agent_instance=?",
        (relation_id, agent_instance)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def phase_sources_may_include_private_dream(
    db: Any,
    source_refs: Iterable[Any],
    *,
    agent_instance: str | None = None,
    relation_id: str | None = None,
    participant_user_id: str | None = None,
) -> bool:
    """True unless every source is proven to reach verified roots for this scope."""
    refs = list(source_refs)
    if not refs:
        return False
    return not trace_phase_sources(
        db, refs, agent_instance=agent_instance, relation_id=relation_id,
        participant_user_id=participant_user_id).proven


def phase_sources_include_dream(db: Any, source_refs: Iterable[Any]) -> bool:
    """True only when a source is a dream or provably derived from one (unscoped)."""
    refs = [ref for ref in source_refs if isinstance(ref, str) and SOURCE_REF_RE.fullmatch(ref)]
    if not refs:
        return False
    return trace_phase_sources(db, refs).dream


# Public handle for producers that must cite the fragments behind a tension.
parse_fragment_ids = _fragment_ids
