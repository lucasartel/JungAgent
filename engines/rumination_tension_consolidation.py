"""A3: mature a tension instead of duplicating it, without losing any voice.

A detection that says again what a tension of the same
``(agent_instance, relation_id, user_id)`` already says is consolidated into
it: new fragments, ancestry and objections are added to the existing row and
its original wording is kept.

Three cases never rewrite the existing row:

* an insight already reaches the tension (its recorded inputs must keep
  covering the tension), so new evidence opens a linked successor
  (``reopened_from_tension_id``);
* the new reading negates a pole: it stands beside the old one, linked as
  ``counter_evidence``, and no consensus is manufactured;
* the tension descends from a dream and the new reading does not: waking
  evidence gets its own row.

Dream residue and the agent's own inference never count as new support for a
tension that did not already rest on them. No model call, no deletion.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Set

from core.db.phase_source_lineage import INPUT_FRAGMENTS_COLUMN, parse_fragment_ids
from core.db.source_kinds import DREAM, LOOP_FAILURE, LOOP_MATERIAL

logger = logging.getLogger(__name__)

COLUMNS = (
    ("reopened_from_tension_id", "INTEGER"),
    ("reopen_kind", "TEXT"),
    ("objection_fragment_ids", "TEXT"),
)
NEW_EVIDENCE = "new_evidence"
COUNTER_EVIDENCE = "counter_evidence"
OBJECTION_FRAGMENT_TYPES = frozenset({"contradicao", "duvida"})
SAME_POLES = 0.6
SAME_POLES_SHARED_EVIDENCE = 0.3

_EVIDENCE, _DREAM, _INFERENCE = "evidence", "dream", "inference"
_NEGATORS = frozenset({"nao", "nunca", "jamais", "sem", "nem", "nenhum", "nenhuma"})
_STOPWORDS = frozenset(
    "a o as os um uma de da do das dos em no na nos nas e ou que se por para com "
    "ao aos como mas seu sua seus suas meu minha eu ele ela ser estar".split())


def ensure_columns(cursor: Any) -> None:
    """Additive A3 columns; all are ids or closed labels (audit-safe on erase)."""
    found = {row[1] for row in cursor.execute("PRAGMA table_info(rumination_tensions)")}
    for name, declared in COLUMNS:
        if name not in found:
            cursor.execute(f"ALTER TABLE rumination_tensions ADD COLUMN {name} {declared}")


def _tokens(text: Any) -> tuple:
    plain = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    words = set(re.findall(r"[a-z0-9]+", plain.lower()))
    return frozenset(words - _NEGATORS - _STOPWORDS), bool(words & _NEGATORS)


def _jaccard(left: frozenset, right: frozenset) -> float:
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def _compare_poles_with_orientation(new_a: Any, new_b: Any, old_a: Any, old_b: Any) -> tuple:
    """``(similarity, negated, swapped)`` of two pole pairs in their best orientation."""
    first, second = _tokens(new_a), _tokens(new_b)
    options = []
    for swapped, (one, two) in (
        (False, (_tokens(old_a), _tokens(old_b))),
        (True, (_tokens(old_b), _tokens(old_a))),
    ):
        score = min(_jaccard(first[0], one[0]), _jaccard(second[0], two[0]))
        options.append((score, first[1] != one[1] or second[1] != two[1], swapped))
    return max(options, key=lambda item: (item[0], not item[1], not item[2]))


def compare_poles(new_a: Any, new_b: Any, old_a: Any, old_b: Any) -> tuple:
    """``(similarity, negated)`` of two pole pairs, in their best orientation."""
    score, negated, _swapped = _compare_poles_with_orientation(new_a, new_b, old_a, old_b)
    return score, negated


@dataclass
class Candidate:
    tension_type: str
    pole_a: str
    pole_b: str
    ids_a: List[int]
    ids_b: List[int]
    intensity: float = 0.0
    experience_inputs: List[int] = field(default_factory=list)


@dataclass
class Decision:
    action: str  # "insert" | "merge" | "duplicate"
    target: Optional[Dict] = None
    added: List[int] = field(default_factory=list)
    objections: List[int] = field(default_factory=list)
    reopen_kind: Optional[str] = None
    swapped: bool = False

    @property
    def target_id(self) -> Optional[int]:
        return None if self.target is None else int(self.target["id"])


def _ids(values: Iterable[Any]) -> List[int]:
    found = []
    for value in values or ():
        if isinstance(value, bool):
            continue
        try:
            found.append(int(value))
        except (TypeError, ValueError):
            logger.warning("A3: fragment id ilegivel ignorado na consolidacao")
    return sorted(set(found))


def _ancestry(row: Dict) -> Optional[Set[int]]:
    """Every fragment behind a stored tension; ``None`` when unreadable."""
    ids: Set[int] = set()
    for name in ("pole_a_fragment_ids", "pole_b_fragment_ids", INPUT_FRAGMENTS_COLUMN):
        raw = row.get(name)
        if name == INPUT_FRAGMENTS_COLUMN and not raw:
            continue
        parsed = parse_fragment_ids(raw)
        if parsed is None:
            return None
        ids |= parsed
    return ids


def _fragments(engine: Any, user_id: str, relation_id: Optional[str], ids: Set[int]) -> Dict:
    """``{id: (class, fragment_type)}`` for the ids owned by this scope."""
    if not ids:
        return {}
    _resolved, clause, params = engine._relation_scope("rumination_fragments", user_id, relation_id)
    ordered = sorted(ids)
    marks = ",".join("?" for _ in ordered)
    columns = {row[1] for row in engine.db.conn.execute("PRAGMA table_info(rumination_fragments)")}
    kind_column = "source_kind" if "source_kind" in columns else "NULL"
    found = {}
    for row in engine.db.conn.execute(
            f"SELECT id, {kind_column}, fragment_type FROM rumination_fragments "
            f"WHERE user_id = ?{clause} AND id IN ({marks})", (user_id, *params, *ordered)):
        kind = str(row[1] or "")
        if kind == DREAM:
            label = _DREAM
        elif kind in (LOOP_MATERIAL, LOOP_FAILURE):
            label = _INFERENCE
        else:
            label = _EVIDENCE
        found[int(row[0])] = (label, str(row[2] or ""))
    return found


def _behind_insights(engine: Any, rows: List[Dict]) -> Set[int]:
    """Tensions an insight reaches, directly or through connected tensions."""
    columns = {row[1] for row in engine.db.conn.execute("PRAGMA table_info(rumination_insights)")}
    if "source_tension_id" not in columns:
        return set()
    linked = "connected_tension_ids" if "connected_tension_ids" in columns else "NULL"
    scope, params = "", ()
    if "agent_instance" in columns:
        scope, params = " WHERE agent_instance = ? OR agent_instance IS NULL", (
            engine._agent_instance(),)
    reached: Set[int] = set()
    for row in engine.db.conn.execute(
            f"SELECT source_tension_id, {linked} FROM rumination_insights{scope}", params):
        if row[0] is not None:
            reached.add(int(row[0]))
        reached |= parse_fragment_ids(row[1]) or set()
    edges = {int(r["id"]): parse_fragment_ids(r.get("connected_tension_ids")) or set()
             for r in rows if r.get("connected_tension_ids")}
    pending = list(reached)
    while pending:
        for other in edges.get(pending.pop(), ()):
            if other not in reached:
                reached.add(other)
                pending.append(other)
    return reached


def plan(engine: Any, user_id: str, relation_id: Optional[str], candidate: Candidate,
         batch_ids: Iterable[int]) -> Decision:
    """Decide what a detection is to the tensions already held in this scope.

    ``batch_ids`` are the unprocessed fragments of this call: only they can be
    new evidence. Rows under A2.5 retention are never matched or written.
    """
    _resolved, clause, params = engine._relation_scope("rumination_tensions", user_id, relation_id)
    held_sql, held_params = engine._withheld_exclusion("tensions")
    cursor = engine.db.conn.execute(
        f"SELECT * FROM rumination_tensions WHERE user_id = ?{clause}{held_sql} ORDER BY id DESC",
        (user_id, *params, *held_params))
    names = [item[0] for item in cursor.description]
    rows = [dict(zip(names, tuple(row))) for row in cursor.fetchall()]

    cited = set(_ids(candidate.ids_a)) | set(_ids(candidate.ids_b))
    matches = []
    for row in rows:
        score, negated, swapped = _compare_poles_with_orientation(
            candidate.pole_a, candidate.pole_b, row.get("pole_a_content"), row.get("pole_b_content"))
        same_type = row.get("tension_type") == candidate.tension_type
        if "epistemic_reading" in (row.get("tension_type"), candidate.tension_type) and not same_type:
            continue
        ancestry = _ancestry(row)
        if ancestry is None:
            continue
        if score < SAME_POLES:
            ids_a, ids_b = ((candidate.ids_b, candidate.ids_a) if swapped
                            else (candidate.ids_a, candidate.ids_b))
            shares_both = all(
                set(_ids(side)) & (parse_fragment_ids(row.get(name)) or set())
                for side, name in ((ids_a, "pole_a_fragment_ids"),
                                   (ids_b, "pole_b_fragment_ids")))
            if not (same_type and shares_both and score >= SAME_POLES_SHARED_EVIDENCE):
                continue
        matches.append((row, ancestry, negated, swapped))
    if not matches:
        return Decision("insert")

    known = _fragments(engine, user_id, relation_id,
                       cited.union(*(ancestry for _row, ancestry, _neg, _swapped in matches)))
    dreaming = any(known.get(i, ("",))[0] == _DREAM for i in cited)
    batch = set(_ids(batch_ids))
    immutable = _behind_insights(engine, rows)

    eligible = []
    for row, ancestry, negated, swapped in matches:
        classes = {known[i][0] for i in ancestry if i in known}
        if _DREAM in classes and not dreaming:
            continue  # waking evidence is not buried inside a dream lineage
        eligible.append((row, ancestry, negated, classes, swapped))
    if not eligible:
        return Decision("insert")

    same = [item for item in eligible if not item[2]]
    frozen = lambda row: int(row["id"]) in immutable or row.get("status") == "synthesized"
    if same:
        # Mutable and active first, then mutable archived, then synthesized; newest wins.
        row, ancestry, _negated, classes, swapped = min(
            same, key=lambda item: (frozen(item[0]), item[0].get("status") == "archived",
                                    -int(item[0]["id"])))
    else:
        row, ancestry, _negated, classes, swapped = eligible[0]

    fresh = sorted(i for i in (cited & batch) - ancestry if i in known)
    if same:
        fresh = [i for i in fresh
                 if known[i][0] == _EVIDENCE or known[i][0] in classes or _DREAM in classes]
    if not fresh:
        return Decision("duplicate", row, swapped=swapped)
    objections = [i for i in fresh if known[i][1] in OBJECTION_FRAGMENT_TYPES]
    reopen_kind = COUNTER_EVIDENCE if objections else NEW_EVIDENCE
    if not same:
        return Decision("insert", row, fresh, objections or fresh, COUNTER_EVIDENCE, swapped=swapped)
    if frozen(row):
        return Decision("insert", row, fresh, objections, reopen_kind, swapped=swapped)
    return Decision("merge", row, fresh, objections,
                    reopen_kind if row.get("status") == "archived" else None, swapped=swapped)


def _union(raw: Any, extra: Iterable[int]) -> str:
    return json.dumps(sorted((parse_fragment_ids(raw) or set()) | set(extra)))


def merge(cursor: Any, decision: Decision, candidate: Candidate) -> None:
    """Add the new evidence to the tension; its wording and history stay."""
    row, added = decision.target, set(decision.added)
    ids_a, ids_b = ((candidate.ids_b, candidate.ids_a) if decision.swapped
                    else (candidate.ids_a, candidate.ids_b))
    sets: Dict[str, Any] = {}
    for name, cited in (("pole_a_fragment_ids", ids_a),
                        ("pole_b_fragment_ids", ids_b)):
        sets[name] = _union(row.get(name), added & set(_ids(cited)))
    sets["evidence_count"] = int(row.get("evidence_count") or 0) + len(added)
    sets["last_evidence_at"] = datetime.now().isoformat()
    sets["intensity"] = max(float(row.get("intensity") or 0.0), float(candidate.intensity or 0.0))
    if candidate.experience_inputs and INPUT_FRAGMENTS_COLUMN in row:
        sets[INPUT_FRAGMENTS_COLUMN] = _union(
            row.get(INPUT_FRAGMENTS_COLUMN), candidate.experience_inputs)
    if decision.objections:
        sets["objection_fragment_ids"] = _union(
            row.get("objection_fragment_ids"), decision.objections)
    if decision.reopen_kind:
        sets["status"] = "open"
        sets["reopen_kind"] = decision.reopen_kind
    sets = {name: value for name, value in sets.items() if name in row}
    cursor.execute(
        f"UPDATE rumination_tensions SET {', '.join(f'{name} = ?' for name in sets)} "
        "WHERE id = ?", (*sets.values(), decision.target_id))


def link(cursor: Any, tension_id: int, decision: Decision) -> None:
    """Record on a new row which tension it reopens or answers back to."""
    if decision.target is None:
        return
    cursor.execute(
        "UPDATE rumination_tensions SET reopened_from_tension_id = ?, reopen_kind = ?, "
        "objection_fragment_ids = ? WHERE id = ?",
        (decision.target_id, decision.reopen_kind,
         json.dumps(sorted(decision.objections)) if decision.objections else None, tension_id))
