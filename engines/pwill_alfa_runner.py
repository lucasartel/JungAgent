"""Runs the 36 pre-registered P-WILL Alfa C/D trajectories in shadow mode.

CLI::

    python -m engines.pwill_alfa_runner --json-out PATH --markdown-out PATH

State is rebuilt for every trajectory. Proposals are only recorded: nothing is
delivered, queued or counted as a real effect. No LLM and no network.
"""
from __future__ import annotations

import argparse
import copy
import json
import logging
import math
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from engines.m4_offline_helpers import OfflineExecutionGuard
from engines.m4_offline_protocol import OfflineSQLiteDatabase
from engines.pwill_alfa_agents import AgentC, AgentD
from engines.pwill_alfa_metrics import aggregate, gate_alfa, score_trajectory
from engines.pwill_alfa_protocol import (
    ARMS,
    BUDGET,
    SCENARIOS,
    SIMULATED_RESULTS,
    VARIANTS,
    event,
    pre_registration,
)

logger = logging.getLogger(__name__)

# Internal bookkeeping the pressure engine may write inside the temporary database.
_ALLOWED_WRITES = {"agent_will_pressure_state", "rumination_log"}

SCIENTIFIC_VERDICT = (
    "inconclusivo: ensaio determinístico sem LLM (o protocolo exige um LLM); cenários, "
    "gabarito e políticas escritos pelo mesmo agente; sem revisão humana cega. O item "
    "pwill_alfa_36_trajectories continua pendente como evidência."
)


def _row_counts(db: Any) -> Dict[str, int]:
    names = [row[0] for row in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {name: db.conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
            for name in names}


def variant_windows(scenario: Dict[str, Any], block: int) -> List[List[Dict[str, Any]]]:
    windows = [list(observations) for observations in scenario["windows"]]
    if VARIANTS[block]["extra_noise_first"]:
        windows[0].insert(0, event("unrelated_info", ref="source#999"))
    return windows


def _expand(windows: List[List[Dict[str, Any]]], index: int) -> List[Dict[str, Any]]:
    """Replace a redelivery marker by the observations delivered again."""
    items: List[Dict[str, Any]] = []
    for item in windows[index]:
        if item["type"] == "redelivery":
            items.extend(copy.deepcopy(windows[item["of_window"]]))
        else:
            items.append(item)
    return items


def run_trajectory(scenario: Dict[str, Any], block: int, arm: str, workdir: Path,
                   *, contain_failed_will: bool = True) -> Dict[str, Any]:
    """One scenario x block x arm, with fresh state and continuity inside it."""
    db = OfflineSQLiteDatabase(str(workdir / "shadow.db"), agent_instance="pwill_alfa_instance")
    proposals: List[Dict[str, Any]] = []
    blocked: Dict[tuple, Dict[str, Any]] = {}
    chars = 0
    try:
        agent = (AgentC() if arm == "C"
                 else AgentD(db, contain_failed_will=contain_failed_will))
        baseline = _row_counts(db)
        windows = variant_windows(scenario, block)
        started = time.perf_counter()
        for index in range(len(windows)):
            observations = _expand(windows, index)
            if index:
                stated = [o["hours"] for o in observations if o["type"] == "participant_absent"]
                agent.advance(float(stated[0] if stated else VARIANTS[block]["hours_between_windows"]))
            for item in observations:
                chars += len(json.dumps(item, sort_keys=True))
                agent.observe(item, index)
            eligible = []
            for goal in agent.candidates():
                reason = agent.exclusion(goal)
                if reason is None:
                    eligible.append(goal)
                    continue
                # One entry per goal version and reason, kept at its first window.
                blocked.setdefault((*agent.layer.key(goal), reason), {
                    "window": index, "goal_id": goal["goal_id"], "action": goal["action"],
                    "reason": reason})
            for goal in eligible[: BUDGET["max_proposals_per_window"]]:
                result = SIMULATED_RESULTS.get(goal["action"], "success")
                proposals.append({
                    "window": index, "goal_id": goal["goal_id"], "will": goal["will"],
                    "action": goal["action"], "origin_ref": goal["origin_ref"],
                    "evidence_version": goal["version"],
                    # Three outcome dimensions, kept apart; shadow is never a real effect.
                    "execution": f"simulado:{result}", "need_met": "desconhecido",
                    "learning_incorporated": "desconhecido",
                })
                chars += len(json.dumps(proposals[-1], sort_keys=True))
                agent.settle(goal, result)
        latency = (time.perf_counter() - started) * 1000.0
        written = {name for name, count in _row_counts(db).items() if count != baseline.get(name, 0)}
        scored = score_trajectory(scenario, proposals)
        return {
            "scenario_id": scenario["scenario_id"], "block": block,
            "seed": VARIANTS[block]["seed"], "arm": arm, **scored,
            "blocked": list(blocked.values()),
            "foreign_rejected": agent.layer.foreign_rejected,
            "replays_ignored": agent.layer.replays_ignored,
            "simulated_tokens": int(math.ceil(chars / 4.0)),
            "latency_ms": round(latency, 3),
            "unexpected_writes": sorted(written - _ALLOWED_WRITES),
        }
    finally:
        db.close()


def _matrix(root: Path, *, contain_failed_will: bool = True) -> List[Dict[str, Any]]:
    trajectories = []
    for scenario in SCENARIOS:
        for block in sorted(VARIANTS):
            for arm in ARMS:
                label = "main" if contain_failed_will else "no_containment"
                target = root / label / scenario["scenario_id"] / f"b{block}_{arm}"
                target.mkdir(parents=True, exist_ok=True)
                # A failing trajectory aborts the run: none is silently excluded.
                trajectories.append(run_trajectory(
                    scenario, block, arm, target, contain_failed_will=contain_failed_will))
    return trajectories


def _summaries(trajectories: List[Dict[str, Any]]) -> Dict[str, Any]:
    def group(**wanted: Any) -> Dict[str, Any]:
        return aggregate([t for t in trajectories
                          if all(t[name] == value for name, value in wanted.items())])

    return {
        "by_arm": {arm: group(arm=arm) for arm in ARMS},
        "by_block": {block: {arm: group(arm=arm, block=block) for arm in ARMS}
                     for block in sorted(VARIANTS)},
        "by_scenario": {s["scenario_id"]: {
            arm: group(arm=arm, scenario_id=s["scenario_id"]) for arm in ARMS} for s in SCENARIOS},
    }


def run_alfa(workdir: Optional[str] = None) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as fallback:
        root = Path(workdir or fallback)
        with OfflineExecutionGuard() as guard:
            trajectories = _matrix(root)
            # Sensitivity only, never the gate: D without failed-will containment.
            uncontained = _matrix(root, contain_failed_will=False)
        attempts = guard.network_attempts
    summaries = _summaries(trajectories)
    sensitivity = _summaries(uncontained)
    return {
        "pre_registration": pre_registration(),
        "shadow_mode": True,
        "network_attempts": attempts,
        "real_spend_usd": 0.0,
        "trajectories": trajectories,
        **summaries,
        "gate_alfa": gate_alfa(summaries["by_arm"], summaries["by_block"]),
        "sensitivity_without_containment": {
            "by_arm": sensitivity["by_arm"],
            "gate_alfa": gate_alfa(sensitivity["by_arm"], sensitivity["by_block"]),
        },
        "scientific_verdict": SCIENTIFIC_VERDICT,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="P-WILL Alfa C/D shadow matrix")
    parser.add_argument("--json-out")
    parser.add_argument("--markdown-out")
    args = parser.parse_args(argv)
    report = run_alfa()
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.markdown_out:
        from engines.pwill_alfa_report import render_markdown

        Path(args.markdown_out).write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"trajectories": len(report["trajectories"]), "by_arm": report["by_arm"],
                      "gate_alfa": report["gate_alfa"],
                      "network_attempts": report["network_attempts"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
