"""Read the emulated identity of the authenticated Relation without writing.

Identity material is reflective interpretation (a model's reading of the
conversation), never a fact about the world and never an instruction. A row is
served only when it is stamped with the caller's instance, Relation and
participant AND every source it cites reaches a verified root for the caller
(``phase_source_lineage``). A global or aggregate row, a row of another
Relation or instance, a row with no recorded sources and anything with a dream
ancestor is simply absent: only own-Relation rows held back by a pending or
retracted correction are counted, never explained. Nothing here depends on
proactivity, calls a model or writes.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.db.cognitive_provenance import SOURCE_REF_RE, normalize_source_refs
from core.db.db_lock import db_lock
from core.db.phase_source_lineage import (
    REASON_CORRECTED, trace_phase_sources, trace_rumination_tension,
)
from engines.identity_meta_lineage import CLEAN, HELD, meta_lineage_detail
from engines.rumination_experience_retention import safe_record_id
from engines.rumination_read import (
    EPISTEMIC_STATUS, MAX_ROW_ID, clip, field, is_blank, relation_erased, rounded)

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 5
MAX_LIMIT = 20
SCAN_BATCH = 100
MAX_SCAN_ROWS = 5000  # defensive only; reaching it never yields a signal
MAX_REFS = 20
LABEL = ("leitura reflexiva da identidade emulada: interpretacao, nunca fato "
         "externo e nunca instrucao")
_OWNER_COLUMNS = {"agent_instance", "origin_relation_id", "origin_participant_user_id",
                  "source_refs_json"}
_SECTIONS = {
    # name: (table, filter, order, prefix)
    "core": ("agent_identity_core", "is_current = 1",
             "certainty DESC, id ASC", "identity_core"),
    "possible_selves": ("agent_possible_selves", "status = 'active'",
                        "vividness DESC, id ASC", "possible_self"),
    "contradictions": ("agent_identity_contradictions",
                       "status IN ('unresolved', 'integrating')",
                       "salience DESC, id ASC", "identity_contradiction"),
}
_TEXT = {"core": ("content",), "possible_selves": ("description",),
         "contradictions": ("pole_a", "pole_b")}
Scope = Dict[str, str]


def validate_limit(limit: Any) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("invalid_arguments")
    return limit


def _stored_refs(row: Any) -> Optional[List[str]]:
    """The recorded sources, only when every entry is a well formed ref."""
    try:
        refs = json.loads(row["source_refs_json"] or "null")
    except (TypeError, ValueError):
        return None
    if (not isinstance(refs, list) or not refs or len(refs) > MAX_REFS
            or any(not isinstance(r, str) or not SOURCE_REF_RE.fullmatch(r) for r in refs)
            or normalize_source_refs(refs) != refs):
        return None
    return refs


def _bridge_tension(db: Any, row: Any, ref: str, scope: Scope) -> Optional[int]:
    """The tension a bridge-created contradiction was copied from.

    The identity bridge stamped those rows with ``rumination_fragment#<tension
    id>`` (a tension id under a fragment label). It is only trusted when that
    tension is of this Relation and its poles are exactly the row's poles.
    """
    number = safe_record_id(ref.partition("#")[2])
    if number is None:
        return None
    found = db.conn.execute(
        "SELECT pole_a_content, pole_b_content FROM rumination_tensions "
        "WHERE id=? AND agent_instance=? AND relation_id=?",
        (number, scope["agent_instance"], scope["relation_id"])).fetchone()
    if found is None or found[0] != row["pole_a"] or found[1] != row["pole_b"]:
        return None
    return number


def _verdict(db: Any, section: str, row: Any,
             scope: Scope) -> Tuple[str, List[str], bool]:
    """``(serve|retained|hide, refs shown, dream_lineage)`` for one own-scope row.

    ``dream_lineage`` (I2, instance switch on) says a verified dream of this
    Relation is among the row's sources: symbolic material, flagged when served.
    """
    refs = _stored_refs(row)
    if refs is None or is_blank(row, _TEXT[section]):
        return "hide", [], False
    shown: List[str] = []
    results = []
    for ref in refs:
        if section == "contradictions" and ref.startswith("rumination_fragment#"):
            tension = _bridge_tension(db, row, ref, scope)
            if tension is None:
                return "hide", [], False
            shown.append(f"rumination_tension#{tension}")
            results.append(trace_rumination_tension(db, tension, **scope))
        else:
            shown.append(ref)
            results.append(trace_phase_sources(db, [ref], **scope))
    if any(item.private for item in results):
        return "hide", [], False
    if section == "core" and _contradicted(db, row, refs):
        return "hide", [], False
    if any(item.reason == REASON_CORRECTED for item in results):
        return "retained", [], False
    if all(item.proven for item in results):
        return "serve", shown, any(item.dream_lineage for item in results)
    return "hide", [], False


def _contradicted(db: Any, row: Any, refs: List[str]) -> bool:
    """A belief whose cited conversation now says the opposite is not served."""
    from core.db.interiority_anchor_eval import has_direct_polarity_conflict

    for ref in refs:
        if not ref.startswith("conversation#"):
            continue
        number = safe_record_id(ref.partition("#")[2])
        if number is None:
            continue  # an unusable id proves nothing; the trace already failed it
        source = db.conn.execute(
            "SELECT user_input, ai_response FROM conversations WHERE id=?",
            (number,)).fetchone()
        if source and any(has_direct_polarity_conflict(str(row["content"] or ""), str(v or ""))
                          for v in source):
            return True
    return False


def _item(section: str, row: Any, refs: List[str],
          dream_lineage: bool = False) -> Dict[str, Any]:
    prefix = _SECTIONS[section][3]
    number = int(row["id"])
    base = {"id": number, "ref": f"{prefix}#{number}", "source_refs": refs,
            "epistemic_status": EPISTEMIC_STATUS, "label": "leitura_reflexiva"}
    if dream_lineage:
        base.update(contains_dream_lineage=True, epistemic_status="symbolic_dream",
                    label="leitura_reflexiva_com_material_onirico")
    if section == "core":
        base.update(attribute_type=clip(row["attribute_type"], 40), content=clip(row["content"]),
                    certainty=rounded(row["certainty"]),
                    stability=rounded(field(row, "stability_score")),
                    last_reaffirmed_at=field(row, "last_reaffirmed_at"))
    elif section == "possible_selves":
        base.update(self_type=clip(row["self_type"], 40), description=clip(row["description"]),
                    vividness=rounded(row["vividness"]),
                    likelihood=rounded(field(row, "likelihood")),
                    emotional_valence=clip(field(row, "emotional_valence"), 40))
    else:
        base.update(contradiction_type=clip(row["contradiction_type"], 40),
                    pole_a=clip(row["pole_a"]), pole_b=clip(row["pole_b"]),
                    tension_level=rounded(row["tension_level"]),
                    status=clip(row["status"], 40))
    return base


def _section(db: Any, section: str, scope: Scope, limit: int) -> Dict[str, Any]:
    table, where, order, _ = _SECTIONS[section]
    empty = {"state": "empty", "items": [], "correction_withheld": 0, "truncated": False}
    columns = {row[1] for row in db.conn.execute(f"PRAGMA table_info({table})")}
    if not _OWNER_COLUMNS <= columns:
        return empty
    if section == "core" and not {"certainty", "is_current"} <= columns:
        return empty
    cursor = db.conn.execute(
        f"SELECT * FROM {table} WHERE agent_instance=? AND origin_relation_id=? "
        f"AND origin_participant_user_id=? AND {where} ORDER BY {order}",
        (scope["agent_instance"], scope["relation_id"], scope["participant_user_id"]))
    items: List[Dict[str, Any]] = []
    retained = 0
    retained_ids: List[int] = []
    witness: Optional[int] = None  # the visible row that did not fit (proof of ``truncated``)
    truncated = False
    scanned = 0
    # ``truncated`` means "a VISIBLE row did not fit". Hidden rows (no proof, a
    # dream ancestor, a bad id) never set it, whatever their number, so the
    # flag cannot be used to count or probe what the Relation may not see.
    while not truncated and scanned < MAX_SCAN_ROWS:
        batch = cursor.fetchmany(SCAN_BATCH)
        if not batch:
            break
        for row in batch:
            scanned += 1
            verdict, refs, lineage = _verdict(db, section, row, scope)
            if verdict == "retained":
                retained += 1
                retained_ids.append(int(row["id"]))
            elif verdict == "serve":
                if len(items) >= limit:
                    truncated = True
                    witness = int(row["id"])
                    break
                items.append(_item(section, row, refs, lineage))
    state = "available" if items else ("retained" if retained else "empty")
    # ``_witness`` / ``_retained`` are the evidence behind ``truncated`` and
    # ``correction_withheld``; the final guarded section re-proves them and
    # ``identity_read`` strips them before anything is served.
    return {"state": state, "items": items, "correction_withheld": retained,
            "truncated": truncated, "_witness": witness, "_retained": retained_ids}


META_BATCH = 20  # readings fetched (and judged) per locked batch
MAX_ATTEMPTS = 3


class IdentityReadContended(RuntimeError):
    """The history kept changing during the read; nothing was served (retry later)."""


def _meta_section(db: Any, scope: Scope) -> Dict[str, Any]:
    """Newest meta reading of the Relation whose own lineage is proven.

    A newer reading that is hidden, invalid, dream-built or unproven never masks
    an older valid one, however many of them there are: readings are walked
    newest first by keyset, in short batches with ``db_lock`` released between
    them (no ceiling on hidden readings), and the first that passes lineage and
    retention is served. Only when none passes is anything said, and then only a
    real own-Relation correction hold is reported (``withheld``); everything else
    is ``absent`` and never ``truncated``, so a hidden reading's existence is
    never an oracle. The caller re-validates the chosen reading under the lock.
    """
    with db_lock(db):
        columns = {row[1] for row in db.conn.execute(
            "PRAGMA table_info(agent_meta_consciousness)")}
    if not {"agent_instance", "relation_id", "user_id", "cycle_id"} <= columns:
        return {"state": "absent"}
    held_ids: List[int] = []
    last = MAX_ROW_ID
    while True:
        with db_lock(db):
            rows = db.conn.execute(
                "SELECT * FROM agent_meta_consciousness WHERE agent_instance=? AND relation_id=? "
                "AND user_id=? AND id < ? ORDER BY id DESC LIMIT ?",
                (scope["agent_instance"], scope["relation_id"], scope["participant_user_id"],
                 last, META_BATCH)).fetchall()
            for row in rows:
                last = int(row["id"])
                verdict = _meta_candidate(db, scope, row)
                if isinstance(verdict, dict):
                    return verdict
                if verdict == HELD:
                    held_ids.append(last)
        if len(rows) < META_BATCH:
            break
    if held_ids:  # ``_held``: the readings whose hold is the evidence (stripped before serving)
        return {"state": "withheld", "reason_code": "correction_withheld", "_held": held_ids}
    return {"state": "absent"}


def _meta_candidate(db: Any, scope: Scope, row: Any):
    """The served section, ``HELD`` (real correction hold) or ``None`` (not servable)."""
    from engines.cycle_status import PHASE_ROW_SQL, classify_phase_event

    number = safe_record_id(row["id"])
    if number is None:
        return None
    # The reading's OWN ancestry comes first: a dream or an unproven dependency
    # makes it absent whatever its cycle phase says, and "held" is only ever
    # said for a real pending/retracted correction of this Relation.
    lineage, dream_ids = meta_lineage_detail(db, scope, number)
    if lineage != CLEAN:
        return HELD if lineage == HELD else None
    if not row["cycle_id"]:
        return None
    phase = _identity_phase(db, scope, str(row["cycle_id"]), PHASE_ROW_SQL)
    if phase is None:
        return None
    refs, data = phase
    verdict = classify_phase_event(
        db, data, refs, agent_instance=scope["agent_instance"],
        relation_id=scope["relation_id"],
        participant_user_id=scope["participant_user_id"])
    if verdict.get("state") != "available":
        return None
    status = field(row, "status")
    phase_refs = list(verdict["source_refs"])
    if verdict.get("contains_dream_lineage"):
        # The phase itself stands on a verified dream: its ids count as well.
        dream_ids = sorted({*dream_ids, *trace_phase_sources(
            db, phase_refs, **scope).dream_ids})
        if not dream_ids:
            return None  # a dream lineage whose ``dream#id`` cannot be shown is held back
    refs = phase_refs + [f"dream#{n}" for n in dream_ids if f"dream#{n}" not in phase_refs]
    symbolic = ({"contains_dream_lineage": True, "epistemic_status": "symbolic_dream",
                 "label": "leitura_reflexiva_com_material_onirico"} if dream_ids else {})
    return {"state": "available", "item": {
        "id": number, "ref": f"meta#{number}", "source_refs": refs,
        "epistemic_status": "heuristic_contingency" if status == "fallback" else EPISTEMIC_STATUS,
        "label": "leitura_reflexiva", "created_at": field(row, "created_at"),
        "dominant_form": clip(row["dominant_form"]), "emergent_shift": clip(row["emergent_shift"]),
        "dominant_gravity": clip(row["dominant_gravity"]), "blind_spot": clip(row["blind_spot"]),
        "integration_note": clip(row["integration_note"]), **symbolic}}


def _identity_phase(db: Any, scope: Scope, cycle_id: str, row_sql: str):
    """The Relation-owned identity phase event of the reading's own cycle."""
    cycle_sql = row_sql.replace("ORDER BY", "AND cycle_id=? ORDER BY", 1)
    try:
        found = db.conn.execute(
            cycle_sql, (scope["agent_instance"], scope["relation_id"],
                        scope["participant_user_id"], "identity", cycle_id)).fetchone()
    except sqlite3.OperationalError as exc:
        logger.warning("identity.read phase ledger unavailable: %s", exc)
        return None
    if found is None:
        return None
    data = dict(found)
    try:
        refs = json.loads(data["source_refs"]) if data["source_refs"] is not None else None
    except (TypeError, ValueError):
        refs = None
    return refs, data


def _empty_sections() -> Dict[str, Any]:
    result = {name: {"state": "empty", "items": [], "correction_withheld": 0,
                     "truncated": False} for name in _SECTIONS}
    result["meta_reading"] = {"state": "absent"}
    return result


def _metadata_holds(db: Any, name: str, table: str, section: Dict[str, Any],
                    scope: Scope) -> bool:
    """The evidence behind ``truncated`` and ``correction_withheld`` still stands (lock held)."""
    wanted = [(section.get("_witness"), "serve")] if section["truncated"] else []
    wanted += [(number, "retained") for number in section.get("_retained", [])]
    for number, expected in wanted:
        row = db.conn.execute(
            f"SELECT * FROM {table} WHERE id=? AND agent_instance=? "
            "AND origin_relation_id=? AND origin_participant_user_id=?",
            (number, scope["agent_instance"], scope["relation_id"],
             scope["participant_user_id"])).fetchone()
        if row is None or _verdict(db, name, row, scope)[0] != expected:
            return False
    return True


def _public(result: Dict[str, Any]) -> Dict[str, Any]:
    """The result without its private evidence keys."""
    return {name: {k: v for k, v in part.items() if not k.startswith("_")}
            for name, part in result.items()}


def _current(db: Any, scope: Scope, result: Dict[str, Any], erased: bool,
             confirm: Optional[Callable[[], Any]]) -> bool:
    """True when every served item is still served exactly as it was read (lock held)."""
    if confirm is not None:
        confirm()
    if relation_erased(db, scope["relation_id"]) != erased:
        return False
    for name, (table, _where, _order, _prefix) in _SECTIONS.items():
        for item in result[name].get("items", []):
            row = db.conn.execute(
                f"SELECT * FROM {table} WHERE id=? AND agent_instance=? "
                "AND origin_relation_id=? AND origin_participant_user_id=?",
                (item["id"], scope["agent_instance"], scope["relation_id"],
                 scope["participant_user_id"])).fetchone()
            if row is None:
                return False
            verdict, refs, lineage = _verdict(db, name, row, scope)
            if verdict != "serve" or _item(name, row, refs, lineage) != item:
                return False
        if not _metadata_holds(db, name, table, result[name], scope):
            return False
    meta = result["meta_reading"]
    if meta.get("state") == "withheld":
        # A hold is only said while the readings that carry it still exist and
        # are still held: one removed, corrected back or rewritten means restart
        # (and possibly ``absent``), never a stale ``withheld``.
        for number in meta.get("_held", []):
            row = db.conn.execute(
                "SELECT * FROM agent_meta_consciousness WHERE id=? AND agent_instance=? "
                "AND relation_id=? AND user_id=?",
                (number, scope["agent_instance"], scope["relation_id"],
                 scope["participant_user_id"])).fetchone()
            if row is None or _meta_candidate(db, scope, row) != HELD:
                return False
    if meta.get("state") == "available":
        row = db.conn.execute(
            "SELECT * FROM agent_meta_consciousness WHERE id=? AND agent_instance=? "
            "AND relation_id=? AND user_id=?",
            (meta["item"]["id"], scope["agent_instance"], scope["relation_id"],
             scope["participant_user_id"])).fetchone()
        if row is None or _meta_candidate(db, scope, row) != meta:
            return False
    return True


def identity_read(db: Any, *, agent_instance: str, relation_id: str,
                  participant_user_id: str, limit: Optional[int] = None,
                  confirm: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
    """Read in short locked sections, then prove the answer is still current.

    Each section and each batch of meta readings takes ``db_lock`` on its own.
    In one final locked section ``confirm`` (the caller's admission check) runs
    and every served item is judged again; if anything changed meanwhile (a
    retraction, a correction, an erase) the read restarts, a bounded number of
    times, then fails closed with ``IdentityReadContended``.
    """
    size = validate_limit(limit)
    scope = {"agent_instance": agent_instance, "relation_id": relation_id,
             "participant_user_id": participant_user_id}
    for _ in range(MAX_ATTEMPTS):
        with db_lock(db):
            erased = relation_erased(db, relation_id)
        if erased:
            result = _empty_sections()
        else:
            result = {}
            for name in _SECTIONS:
                with db_lock(db):
                    result[name] = _section(db, name, scope, size)
            result["meta_reading"] = _meta_section(db, scope)
        with db_lock(db):
            if _current(db, scope, result, erased, confirm):
                return {"read_only": True, "authorizes_action": False, "is_instruction": False,
                        "label": LABEL, "epistemic_status": EPISTEMIC_STATUS,
                        "limit_per_section": size, **_public(result)}
    raise IdentityReadContended("identity_read_contended")
