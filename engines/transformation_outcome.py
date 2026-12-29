"""Mechanical, factual labels for change between cycles.

These labels describe what differs in observable, authorized records. They are
not a retrospective reading: no motive, cause or consensus is inferred, and an
absent or single point is always ``indeterminate``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

OUTCOMES = ("stability", "objection", "regression", "reversal", "indeterminate")
WILLS = ("saber", "relacionar", "expressar")
SCORE_BAND = 0.05
BASIS = "mechanical_factual_classification"


def _label(label: str, reason: Optional[str] = None) -> Dict[str, Any]:
    return {"label": label, "reason": reason, "basis": BASIS}


def classify_observability(series: List[int]) -> Dict[str, Any]:
    """Label a phase from oldest to newest, 1 = visible result, 0 = not visible."""
    if len(series) < 2:
        return _label("indeterminate", "insufficient_cycles")
    older, newer = series[-2], series[-1]
    if older == newer == 0:
        return _label("indeterminate", "not_observed_in_both")
    if older == newer:
        return _label("stability")
    flipped = len(series) >= 3 and series[-3] == newer
    if older == 1:
        return _label("reversal" if flipped else "regression")
    return _label("reversal") if flipped else _label(
        "indeterminate", "became_observable_without_prior_pattern")


def overall_label(labels: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One label only when every observed phase agrees; otherwise indeterminate."""
    names = {item["label"] for item in labels}
    if not labels:
        return _label("indeterminate", "nothing_observed")
    if len(names) == 1:
        only = next(iter(names))
        reason = labels[0]["reason"] if only == "indeterminate" else None
        return _label(only, reason)
    return _label("indeterminate", "mixed_phase_outcomes")


def _valid_score(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= value <= 1.0


def valid_will_scores(scores: Any) -> bool:
    return isinstance(scores, dict) and all(_valid_score(scores.get(name)) for name in WILLS)


def will_deltas(newer: Dict[str, Any], older: Dict[str, Any]) -> Dict[str, float]:
    return {name: round(float(newer["scores"][name]) - float(older["scores"][name]), 4)
            for name in WILLS}


def classify_wills(series: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Label the newest step of a contiguous run of snapshots, oldest first."""
    if len(series) < 2:
        return _label("indeterminate", "insufficient_cycles")
    older, newer = series[-2], series[-1]
    deltas = will_deltas(newer, older)
    same_dominant = older.get("dominant_will") == newer.get("dominant_will")
    same_constrained = older.get("constrained_will") == newer.get("constrained_will")
    if same_dominant and same_constrained and all(abs(d) < SCORE_BAND for d in deltas.values()):
        return _label("stability")
    previous_dominant = older.get("dominant_will")
    if previous_dominant and newer.get("constrained_will") == previous_dominant:
        return _label("objection")
    if (len(series) >= 3 and newer.get("dominant_will")
            and not same_dominant
            and series[-3].get("dominant_will") == newer.get("dominant_will")):
        return _label("reversal")
    dominant = newer.get("dominant_will")
    if same_dominant and dominant in deltas and deltas[dominant] <= -SCORE_BAND:
        return _label("regression")
    return _label("indeterminate", "change_without_pattern")
