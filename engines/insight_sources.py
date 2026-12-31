"""Record and read every input a rumination insight was synthesized from.

The synthesis reads the source tension (and its fragments), the recent
conversations of the Relation and, sometimes, living knowledge questions. The
insight row keeps all of it in ``synthesis_refs_json`` so that a later reader
never has to guess: an insight is traceable only when this record is present,
complete and every listed input reaches a verified origin. Old insights (no
record) and insights that consumed an input without an anchor stay incomplete.

Only ids and names are stored, never content, and the judgment prompt is not
touched.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Optional

from core.db.cognitive_provenance import SOURCE_REF_RE

VERSION = 1
COLUMN = "synthesis_refs_json"
MAX_REFS = 500
UNTRACKED_QUESTIONS = "knowledge_questions"
UNTRACKED_CONVERSATIONS = "recent_conversations"
UNTRACKED_FRAGMENTS = "tension_fragments"


def build_record(*, tension_id: Any, fragment_ids: Optional[Iterable[int]],
                 conversation_ids: Iterable[Any], living_questions_used: bool) -> str:
    """Serialize the inputs actually shown to the synthesis model."""
    untracked: list[str] = []
    refs: list[str] = []
    if fragment_ids is None:
        untracked.append(UNTRACKED_FRAGMENTS)
    else:
        refs.extend(f"rumination_fragment#{int(value)}" for value in sorted(set(fragment_ids)))
    for raw in conversation_ids:
        if isinstance(raw, bool) or not str(raw).isdigit():
            if UNTRACKED_CONVERSATIONS not in untracked:
                untracked.append(UNTRACKED_CONVERSATIONS)
            continue
        ref = f"conversation#{int(raw)}"
        if ref not in refs:
            refs.append(ref)
    if living_questions_used:
        untracked.append(UNTRACKED_QUESTIONS)
    record = {
        "version": VERSION,
        "tension_id": int(tension_id) if str(tension_id).isdigit() else None,
        "refs": refs,
        "untracked": sorted(untracked),
        "complete": not untracked and bool(refs),
    }
    return json.dumps(record, ensure_ascii=False, sort_keys=True)


def parse_record(raw: Any) -> Optional[dict]:
    """The record when it is well formed and complete, else ``None`` (fail closed)."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    refs = data.get("refs")
    if (data.get("complete") is not True or data.get("untracked") != []
            or not isinstance(refs, list) or not refs or len(refs) > MAX_REFS
            or not isinstance(data.get("tension_id"), int)
            or isinstance(data.get("tension_id"), bool)):
        return None
    for ref in refs:
        if (not isinstance(ref, str) or not SOURCE_REF_RE.fullmatch(ref)
                or ref.partition("#")[0] not in ("conversation", "rumination_fragment")):
            return None
    return data


def loose_refs(raw: Any) -> list[str]:
    """Best-effort refs of a record that may be old or incomplete.

    Completeness decides whether an insight is *proven*; it never decides what is
    *private*. A reader walks these refs too, so that a dream, foreign or
    uncertain ancestor is still found behind an incomplete record. Anything not
    well formed is ignored here (the record is incomplete anyway).
    """
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    refs = data.get("refs") if isinstance(data, dict) else None
    if not isinstance(refs, list):
        return []
    return [ref for ref in refs[:MAX_REFS] if isinstance(ref, str) and SOURCE_REF_RE.fullmatch(ref)
            and ref.partition("#")[0] in ("conversation", "rumination_fragment")]
