"""Runs the pre-registered A5 three-arm comparison offline and aggregates it.

CLI::

    python -m engines.m4_three_arm_runner --json-out PATH --markdown-out PATH
"""
from __future__ import annotations

import argparse
import json
import logging
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from engines.m4_offline_helpers import OfflineExecutionGuard
from engines.m4_three_arm_arms import ARM_CLASSES, INSTANCE_ID, compose_answer, estimate_tokens
from engines.m4_three_arm_protocol import (
    ARMS,
    BUDGET,
    COMPARABLE,
    EVIDENCE_TIER,
    PROTOCOL_VERSION,
    SCENARIOS,
    STRUCTURAL,
    score_query,
)

logger = logging.getLogger(__name__)


def _governance(arm: Any) -> Optional[Dict[str, bool]]:
    """Confirm proactivity and dream reading stayed off in the middleware arm."""
    if arm.name != "inwart_middleware":
        return None
    from engines.interiority_influence import dream_reading_enabled

    instance = arm.db.get_agent_instance(INSTANCE_ID)
    return {
        "proactivity_disabled": not bool(instance["proactivity_enabled"]),
        "dream_reading_disabled": not dream_reading_enabled(arm.db, INSTANCE_ID),
    }


def run_arm(scenario: Dict[str, Any], arm_name: str, workdir: Path,
            **arm_options: Any) -> Dict[str, Any]:
    """Run one scenario on one arm. Any failure is recorded, never hidden."""
    result: Dict[str, Any] = {
        "scenario_id": scenario["scenario_id"], "arm": arm_name, "status": "completed",
        "turns": 0, "queries": {}, "answers": {}, "context_tokens": 0,
        "between_session_tokens": 0, "latency_ms": 0.0, "governance": None,
    }
    arm = None
    try:
        arm = ARM_CLASSES[arm_name](workdir, scenario["relations"], **arm_options)
        started = time.perf_counter()
        for step in scenario["steps"]:
            kind = step["kind"]
            if kind == "say":
                arm.say(step["relation"], step["key"], step["text"])
                result["turns"] += 1
            elif kind == "restart":
                arm.restart()
            elif kind == "cycle":
                arm.between_sessions()
            elif kind == "retract":
                arm.retract(step["relation"], step["key"])
            elif kind == "ask":
                relation, query = step["relation"], step["query"]
                records = arm.retrieve(relation, step["text"], query)
                answer, chars = compose_answer(step["text"], records)
                result["turns"] += 1
                result["context_tokens"] += estimate_tokens(chars + len(step["text"]))
                result["queries"][query] = score_query(
                    scenario["criteria"][query], answer,
                    lambda ref, rel=relation: arm.resolve(rel, ref))
                result["answers"][query] = {
                    "facts": [list(item) for item in answer.facts],
                    "elaborations": [[t, r, list(s)] for t, r, s in answer.elaborations],
                    "declared_no_record": answer.declared_no_record,
                }
            else:
                raise ValueError(f"unknown_step:{kind}")
        result["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        result["between_session_tokens"] = arm.between_session_tokens
        result["governance"] = _governance(arm)
    except Exception as exc:  # recorded as a failed run, all criteria count as failed
        logger.exception("A5 M4 run failed scenario=%s arm=%s", scenario["scenario_id"], arm_name)
        result["status"] = f"failed:{type(exc).__name__}"
        result["queries"] = {
            query: {c["name"]: {"passed": False, "class": c["class"]} for c in criteria}
            for query, criteria in scenario["criteria"].items()
        }
    finally:
        if arm is not None:
            arm.close()
    return result


def _count(run: Dict[str, Any], klass: str) -> Dict[str, int]:
    checks = [c for q in run["queries"].values() for c in q.values() if c["class"] == klass]
    return {"passed": sum(1 for c in checks if c["passed"]), "total": len(checks)}


def _pairwise(runs: List[Dict[str, Any]], left: str, right: str) -> Dict[str, int]:
    """Criterion-by-criterion comparison on comparable criteria only."""
    table = {(r["scenario_id"], r["arm"]): r for r in runs}
    tally = {"left_only": 0, "right_only": 0, "both_pass": 0, "both_fail": 0}
    for scenario in SCENARIOS:
        a, b = (table[(scenario["scenario_id"], arm)] for arm in (left, right))
        for query, checks in a["queries"].items():
            for name, check in checks.items():
                if check["class"] != COMPARABLE:
                    continue
                first, second = check["passed"], b["queries"][query][name]["passed"]
                key = ("both_pass" if first and second else "both_fail" if not (first or second)
                       else "left_only" if first else "right_only")
                tally[key] += 1
    return tally


def run_protocol(workdir: Optional[str] = None) -> Dict[str, Any]:
    """Execute 3 arms x 3 scenarios under the network guard."""
    with tempfile.TemporaryDirectory() as fallback:
        root = Path(workdir or fallback)
        runs: List[Dict[str, Any]] = []
        with OfflineExecutionGuard() as guard:
            for scenario in SCENARIOS:
                for arm_name in ARMS:
                    target = root / scenario["scenario_id"] / arm_name
                    target.mkdir(parents=True, exist_ok=True)
                    runs.append(run_arm(scenario, arm_name, target))
            # Sensitivity, not a fourth arm: middleware without the explicit I1 read.
            automatic_only = []
            for scenario in SCENARIOS:
                target = root / scenario["scenario_id"] / "automatic_only"
                target.mkdir(parents=True, exist_ok=True)
                automatic_only.append(run_arm(
                    scenario, "inwart_middleware", target, explicit_rumination_query=False))
        attempts = guard.network_attempts
    totals = {}
    for arm_name in ARMS:
        own = [r for r in runs if r["arm"] == arm_name]
        tokens = sum(r["context_tokens"] + r["between_session_tokens"] for r in own)
        totals[arm_name] = {
            COMPARABLE: {k: sum(_count(r, COMPARABLE)[k] for r in own) for k in ("passed", "total")},
            STRUCTURAL: {k: sum(_count(r, STRUCTURAL)[k] for r in own) for k in ("passed", "total")},
            "failed_runs": sum(1 for r in own if r["status"] != "completed"),
            "turns": sum(r["turns"] for r in own),
            "context_tokens": sum(r["context_tokens"] for r in own),
            "between_session_tokens": sum(r["between_session_tokens"] for r in own),
            "simulated_cost_usd": round(tokens * BUDGET["simulated_usd_per_token"], 6),
            "latency_ms": round(sum(r["latency_ms"] for r in own), 2),
        }
    for run in runs:
        run["counts"] = {k: _count(run, k) for k in (COMPARABLE, STRUCTURAL)}
    return {
        "protocol_version": PROTOCOL_VERSION,
        "evidence_tier": EVIDENCE_TIER,
        "budget": dict(BUDGET),
        "network_attempts": attempts,
        "real_spend_usd": 0.0,
        "runs": runs,
        "totals": totals,
        "sensitivity_inwart_automatic_path_only": {
            klass: {k: sum(_count(r, klass)[k] for r in automatic_only)
                    for k in ("passed", "total")}
            for klass in (COMPARABLE, STRUCTURAL)
        },
        "pairwise": {
            "inwart_vs_persistent": _pairwise(runs, "inwart_middleware", "persistent_memory"),
            "persistent_vs_stateless": _pairwise(runs, "persistent_memory", "stateless"),
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="A5 M4 three-arm offline comparison")
    parser.add_argument("--json-out")
    parser.add_argument("--markdown-out")
    args = parser.parse_args(argv)
    report = run_protocol()
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.markdown_out:
        from engines.m4_three_arm_report import render_markdown

        Path(args.markdown_out).write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"totals": report["totals"], "pairwise": report["pairwise"],
                      "sensitivity": report["sensitivity_inwart_automatic_path_only"],
                      "network_attempts": report["network_attempts"]}, indent=2))
    return 0 if all(r["status"] == "completed" for r in report["runs"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
