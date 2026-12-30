"""Record which inputs a will state actually consumed, and prove them or not.

The will producer reads many sources. Only conversations and rumination
(insights and the fragments behind active tensions) carry a stored lineage the
reader can verify. Every other consumed input (dream, instance-wide
meta-consciousness, pressure, relational state, message signals, the current
state or message, and a world state only when a caller passes one explicitly)
is listed as untracked, and a state
that consumed any of them is never marked complete. Nothing is inferred
retroactively: rows written before this record existed carry none.

Since A0 (30/12/2026) the Core cycle no longer feeds the world cache or hobby
artifacts into the will payload; both stay reserved for future Will expressions.
"""
from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Iterable, List

from core.db.phase_source_lineage import parse_fragment_ids

logger = logging.getLogger(__name__)

LINEAGE_VERSION = 1
MAX_LINEAGE_REFS = 64


def _ids(items: Iterable[Any]) -> List[int]:
    return [int(item["id"]) for item in items
            if isinstance(item, dict) and str(item.get("id") or "").isdigit()]


def build_source_lineage(db: Any, *, conversation_refs: Iterable[str],
                         rumination: List[Dict[str, Any]],
                         active_tensions: List[Dict[str, Any]],
                         untracked: Dict[str, bool]) -> Dict[str, Any]:
    """Lineage block stored inside the will state summary (never prose)."""
    missing = {name for name, used in untracked.items() if used}
    refs: List[str] = list(conversation_refs)
    insight_ids = _ids(rumination)
    if len(insight_ids) != len(rumination):
        missing.add("rumination_insight")
    refs.extend(f"rumination_insight#{value}" for value in insight_ids)
    tension_ids = _ids(active_tensions)
    if len(tension_ids) != len(active_tensions):
        missing.add("rumination_tension")
    if tension_ids:
        try:
            marks = ",".join("?" for _ in tension_ids)
            rows = db.conn.execute(
                "SELECT id, pole_a_fragment_ids, pole_b_fragment_ids "
                f"FROM rumination_tensions WHERE id IN ({marks})", tuple(tension_ids),
            ).fetchall()
            found = set()
            for row in rows:
                first = parse_fragment_ids(row["pole_a_fragment_ids"])
                second = parse_fragment_ids(row["pole_b_fragment_ids"])
                if first is None or second is None or not (first | second):
                    missing.add("rumination_tension")
                    continue
                found.add(int(row["id"]))
                refs.extend(f"rumination_fragment#{value}" for value in sorted(first | second))
            if found != set(tension_ids):
                missing.add("rumination_tension")
        except (sqlite3.Error, TypeError, ValueError, IndexError) as exc:
            logger.warning("will lineage: tension fragments unavailable: %s", exc)
            missing.add("rumination_tension")
    refs = list(dict.fromkeys(refs))
    if len(refs) > MAX_LINEAGE_REFS:
        refs = refs[:MAX_LINEAGE_REFS]
        missing.add("lineage_truncated")
    return {
        "version": LINEAGE_VERSION, "source_refs": refs,
        "source_refs_complete": 1 if refs and not missing else 0,
        "untracked_inputs": sorted(missing),
    }


EXPERIENCE_INPUT = "interiority_experiences"


def with_experience_refs(lineage: Dict[str, Any], experience_refs: Iterable[str]) -> Dict[str, Any]:
    """Return the lineage with MCP experiences recorded as ``experience#id`` refs.

    Call only when every fed experience is proven (included in the prompt,
    processed, owned and dream-free). The ``interiority_experiences`` input then
    stops being untracked; any other untracked input keeps the state incomplete.
    The lineage never reaches the model prompt: it is stored beside the state.
    """
    refs = list(dict.fromkeys(list(experience_refs) + list(lineage.get("source_refs") or [])))
    missing = {name for name in lineage.get("untracked_inputs") or []
               if name != EXPERIENCE_INPUT}
    if len(refs) > MAX_LINEAGE_REFS:
        refs = refs[:MAX_LINEAGE_REFS]
        missing.add("lineage_truncated")
    return {
        "version": LINEAGE_VERSION, "source_refs": refs,
        "source_refs_complete": 1 if refs and not missing else 0,
        "untracked_inputs": sorted(missing),
    }
