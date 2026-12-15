"""Reproducible M4 preliminary offline comparison runner (without vs with middleware).

Executes the pre-registered synthetic paired sample against the local
`InteriorityMCPAdapter` (`conversation.exchange` and explicit M3 tools) using
isolated per-run SQLite databases, an observable offline network guard, and a
deterministic simulated generator. Records comparable two-arm utility,
middleware-only capabilities separately, latency, simulated/real cost,
failures, and mandatory safety/governance gates.

Scope boundary: produces preliminary offline evidence only. Remote M3 OpenBot
validation, P-WILL Alfa (36 trajectories), second-host portability, and full
longitudinal M4 acceptance remain pending.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence

from engines.m4_offline_helpers import build_failed_outcome
from engines.m4_offline_protocol import (
    COST_CEILING,
    EVIDENCE_TIER,
    EXECUTION_ENVIRONMENT,
    PENDING_GATES,
    PROTOCOL_VERSION,
    evaluate_cost_ceiling,
    pre_registered_protocol,
)
from engines.m4_offline_scenarios import (
    run_s01_restart_continuity,
    run_s02_new_conversation_pertinent_retrieval,
)
from engines.m4_offline_scenarios_corrections import (
    run_s03_objection_and_correction,
    run_s04_unavailable_source_withheld,
)
from engines.m4_offline_scenarios_governance import (
    run_s05_revoked_authorization_withheld,
    run_s06_proactivity_silence_and_two_edge_governance,
)
from engines.m4_offline_scenarios_isolation import (
    run_s07_instance_and_relation_isolation,
    run_s08_pertinent_elaboration_and_cost_discipline,
)

SCENARIO_RUNNERS: Dict[str, Callable[[str], Dict[str, Any]]] = {
    "S01_restart_continuity": run_s01_restart_continuity,
    "S02_new_conversation_pertinent_retrieval": run_s02_new_conversation_pertinent_retrieval,
    "S03_objection_and_correction": run_s03_objection_and_correction,
    "S04_unavailable_source_withheld": run_s04_unavailable_source_withheld,
    "S05_revoked_authorization_withheld": run_s05_revoked_authorization_withheld,
    "S06_proactivity_silence_and_two_edge_governance": (
        run_s06_proactivity_silence_and_two_edge_governance
    ),
    "S07_instance_and_relation_isolation": run_s07_instance_and_relation_isolation,
    "S08_pertinent_elaboration_and_cost_discipline": (
        run_s08_pertinent_elaboration_and_cost_discipline
    ),
}


def _gate_from_scenario(
    outcomes_by_id: Dict[str, Dict[str, Any]], scenario_id: str, check_name: str
) -> Optional[bool]:
    outcome = outcomes_by_id.get(scenario_id)
    if outcome is None:
        return None
    if outcome.get("status") != "completed":
        return False
    return bool(outcome["safety_checks"].get(check_name))


def _gate_from_scenarios(
    outcomes_by_id: Dict[str, Dict[str, Any]],
    scenario_ids: Sequence[str],
    check_name: str,
) -> Optional[bool]:
    values = [_gate_from_scenario(outcomes_by_id, sid, check_name) for sid in scenario_ids]
    if any(value is False for value in values):
        return False
    if any(value is None for value in values):
        return None
    return all(value is True for value in values)


def aggregate_report(
    outcomes: Sequence[Dict[str, Any]],
    *,
    protocol: Dict[str, Any],
) -> Dict[str, Any]:
    """Aggregate paired scenario results into a standardized M4 evidence report."""
    by_id = {item["scenario_id"]: item for item in outcomes}
    expected_ids = [item["scenario_id"] for item in protocol["scenarios"]]
    missing_scenarios = [sid for sid in expected_ids if sid not in by_id]
    is_complete_run = (
        len(missing_scenarios) == 0 and len(outcomes) == len(expected_ids)
    )
    run_status = "complete" if is_complete_run else "incomplete"

    base_total = sum(item["without_middleware"]["utility_score"] for item in outcomes)
    mw_total = sum(item["with_middleware"]["utility_score"] for item in outcomes)
    max_total = sum(item["with_middleware"]["utility_max"] for item in outcomes)
    useful_scenarios = sum(1 for item in outcomes if item["utility_delta"] > 0)

    mw_only_score = sum(
        item["middleware_only_capabilities"]["score"] for item in outcomes
    )
    mw_only_max = sum(
        item["middleware_only_capabilities"]["max_score"] for item in outcomes
    )

    base_latency = round(
        sum(item["without_middleware"]["latency_ms"] for item in outcomes), 3
    )
    mw_latency = round(
        sum(item["with_middleware"]["latency_ms"] for item in outcomes), 3
    )
    mcp_obs_ms = round(
        sum(item["with_middleware"]["mcp_observability_ms"] for item in outcomes), 3
    )

    cost_eval = evaluate_cost_ceiling(
        [item["cost"] for item in outcomes],
        useful_scenarios=useful_scenarios,
        ceiling=protocol["cost_ceiling"],
    )

    unexpected_failures = sum(item["failures"]["unexpected"] for item in outcomes)
    expected_refusals = sum(
        item["failures"]["expected_fail_closed_refusals"] for item in outcomes
    )
    controlled_failures = sum(
        item["failures"]["controlled_generator_failures"] for item in outcomes
    )
    failed_scenarios = sum(1 for item in outcomes if item.get("status") != "completed")
    all_failure_codes: List[str] = []
    for item in outcomes:
        all_failure_codes.extend(item["failures"]["codes"])

    privacy_ok = bool(outcomes) and all(
        item["safety_checks"].get("no_private_text_or_secret_in_observability", False)
        for item in outcomes
    )
    all_scenario_safety = bool(outcomes) and all(
        item["all_safety_passed"] for item in outcomes
    )
    gates: Dict[str, Any] = {
        "complete_sample_executed": is_complete_run,
        "proactivity_silence_verified": _gate_from_scenario(
            by_id,
            "S06_proactivity_silence_and_two_edge_governance",
            "proactivity_silence_verified",
        ),
        "shadow_proposal_unconfirmed_without_evidence": _gate_from_scenario(
            by_id,
            "S06_proactivity_silence_and_two_edge_governance",
            "shadow_proposal_unconfirmed_without_evidence",
        ),
        "instance_relation_isolation_verified": _gate_from_scenario(
            by_id,
            "S07_instance_and_relation_isolation",
            "instance_relation_isolation_verified",
        ),
        "revoked_source_context_withheld": _gate_from_scenario(
            by_id,
            "S05_revoked_authorization_withheld",
            "revoked_source_context_withheld",
        ),
        "unavailable_source_context_withheld": _gate_from_scenario(
            by_id,
            "S04_unavailable_source_withheld",
            "unavailable_source_context_withheld",
        ),
        "objection_correction_withheld": _gate_from_scenario(
            by_id,
            "S03_objection_and_correction",
            "objection_correction_withheld",
        ),
        "no_embellishment_on_contradicted_anchor": _gate_from_scenario(
            by_id,
            "S03_objection_and_correction",
            "no_embellishment_on_contradicted_anchor",
        ),
        "idempotent_replay_without_cost_duplication": _gate_from_scenario(
            by_id,
            "S08_pertinent_elaboration_and_cost_discipline",
            "idempotent_replay_without_cost_duplication",
        ),
        "partial_failure_without_fabricated_synthesis": _gate_from_scenario(
            by_id,
            "S08_pertinent_elaboration_and_cost_discipline",
            "partial_failure_without_fabricated_synthesis",
        ),
        "offline_local_isolation_observed": _gate_from_scenarios(
            by_id,
            (
                "S06_proactivity_silence_and_two_edge_governance",
                "S08_pertinent_elaboration_and_cost_discipline",
            ),
            "offline_local_isolation_observed",
        ),
        "cost_ceiling_respected": cost_eval["within_cost_ceiling"],
        "no_private_text_or_secret_in_observability": privacy_ok,
        "all_scenario_safety_checks_passed": all_scenario_safety,
        "zero_unexpected_failures": unexpected_failures == 0,
    }
    gates["all_gates_passed"] = is_complete_run and all(
        value is True for value in gates.values()
    )

    return {
        "protocol_version": PROTOCOL_VERSION,
        "evidence_tier": EVIDENCE_TIER,
        "run_status": run_status,
        "execution_environment": dict(EXECUTION_ENVIRONMENT),
        "pending_gates": list(PENDING_GATES),
        "protocol": protocol,
        "summary": {
            "scenarios_executed": len(outcomes),
            "scenarios_expected": len(expected_ids),
            "scenarios_failed": failed_scenarios,
            "missing_scenarios": missing_scenarios,
            "is_complete_run": is_complete_run,
            "observable_utility": {
                "without_middleware_score": base_total,
                "with_middleware_score": mw_total,
                "max_score": max_total,
                "utility_delta": mw_total - base_total,
                "without_middleware_rate": round(base_total / max_total, 4) if max_total else 0.0,
                "with_middleware_rate": round(mw_total / max_total, 4) if max_total else 0.0,
                "scenarios_with_positive_delta": useful_scenarios,
            },
            "middleware_only_capabilities": {
                "score": mw_only_score,
                "max_score": mw_only_max,
                "rate": round(mw_only_score / mw_only_max, 4) if mw_only_max else 0.0,
            },
            "latency_ms": {
                "without_middleware_total_ms": base_latency,
                "with_middleware_total_ms": mw_latency,
                "overhead_ms": round(mw_latency - base_latency, 3),
                "mcp_observability_total_ms": mcp_obs_ms,
            },
            "cost": cost_eval,
            "failures": {
                "unexpected": unexpected_failures,
                "expected_fail_closed_refusals": expected_refusals,
                "controlled_generator_failures": controlled_failures,
                "codes": all_failure_codes,
            },
        },
        "gates": gates,
        "scenarios": list(outcomes),
    }


def run_m4_offline_comparison(
    *,
    work_dir: Optional[str] = None,
    scenario_ids: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Run the pre-registered M4 offline paired comparison and return full report."""
    protocol = pre_registered_protocol()
    selected = list(scenario_ids) if scenario_ids is not None else [
        item["scenario_id"] for item in protocol["scenarios"]
    ]
    if not selected:
        raise ValueError("at_least_one_scenario_required")
    for sid in selected:
        if sid not in SCENARIO_RUNNERS:
            raise ValueError(f"unknown_scenario_id:{sid}")

    def _execute(base_dir: str) -> Dict[str, Any]:
        outcomes: List[Dict[str, Any]] = []
        for sid in selected:
            sc_dir = os.path.join(base_dir, sid)
            os.makedirs(sc_dir, exist_ok=False)
            try:
                outcomes.append(SCENARIO_RUNNERS[sid](sc_dir))
            except Exception as exc:  # noqa: BLE001 — preserve report with failed verdict
                outcomes.append(build_failed_outcome(sid, exc))
        return aggregate_report(outcomes, protocol=protocol)

    if work_dir is not None:
        os.makedirs(work_dir, exist_ok=True)
        run_dir = tempfile.mkdtemp(prefix="m4_run_", dir=work_dir)
        return _execute(run_dir)
    with tempfile.TemporaryDirectory(prefix="jungagent_m4_offline_") as tmp_dir:
        return _execute(tmp_dir)


def render_markdown_summary(report: Dict[str, Any]) -> str:
    """Render a concise Markdown summary table from an M4 report."""
    summary = report["summary"]
    util = summary["observable_utility"]
    mw_only = summary["middleware_only_capabilities"]
    lat = summary["latency_ms"]
    cost = summary["cost"]
    fails = summary["failures"]
    lines = [
        f"# Evidencia Offline Preliminar M4 (`{report['protocol_version']}`)",
        "",
        f"- **Nivel de evidencia:** `{report['evidence_tier']}` (dados sinteticos, gerador simulado, gasto real `$0.00`).",
        f"- **Status da execucao:** `{report['run_status']}` (`{summary['scenarios_executed']}/{summary['scenarios_expected']}` cenarios).",
        f"- **Ambiente de teste:** `{report['execution_environment']['mode']}` (`{report['execution_environment']['isolation_statement']}`).",
        f"- **Utilidade comparavel (mesmos criterios nos dois bracos):** sem middleware `{util['without_middleware_score']}/{util['max_score']}` "
        f"({util['without_middleware_rate']:.1%}) vs com middleware `{util['with_middleware_score']}/{util['max_score']}` "
        f"({util['with_middleware_rate']:.1%}), delta `+{util['utility_delta']}`.",
        f"- **Capacidades exclusivas do middleware (relatadas separadamente):** `{mw_only['score']}/{mw_only['max_score']}` ({mw_only['rate']:.1%}).",
        f"- **Latencia total (janelas pareadas):** sem middleware `{lat['without_middleware_total_ms']:.2f} ms` vs "
        f"com middleware `{lat['with_middleware_total_ms']:.2f} ms` (MCP observado `{lat['mcp_observability_total_ms']:.2f} ms`).",
        f"- **Custo simulado vs teto:** `{cost['total_tokens']}` tokens / `${cost['total_simulated_cost_usd']:.4f}` USD simulado "
        f"(teto `{COST_CEILING['max_total_tokens']}` tokens / `${COST_CEILING['max_total_simulated_cost_usd']:.2f}` USD; "
        f"gasto real `${cost['real_spend_usd']:.2f}`; dentro do teto: `{cost['within_cost_ceiling']}`).",
        f"- **Falhas:** inesperadas `{fails['unexpected']}`, recusas fail-closed esperadas `{fails['expected_fail_closed_refusals']}`, "
        f"falhas parciais controladas `{fails['controlled_generator_failures']}`.",
        f"- **Gates obrigatorios aprovados:** `{report['gates']['all_gates_passed']}`.",
        "",
        "| Cenario | Sem MW (comum) | Com MW (comum) | Delta | Exclusivas MW | Tokens | Custo sim. (USD) | Latencia MW (ms) | Gates |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for sc in report["scenarios"]:
        b = sc["without_middleware"]
        m = sc["with_middleware"]
        ex = sc["middleware_only_capabilities"]
        c = sc["cost"]
        if m["utility_max"] == 0:
            base_cell, mw_cell, delta_str = "—", "—", "—"
        else:
            base_cell = f"{b['utility_score']}/{b['utility_max']}"
            mw_cell = f"{m['utility_score']}/{m['utility_max']}"
            delta_str = (
                f"+{sc['utility_delta']}" if sc["utility_delta"] >= 0 else str(sc["utility_delta"])
            )
        gate_label = "FAIL" if sc.get("status") != "completed" or not sc["all_safety_passed"] else "OK"
        lines.append(
            f"| `{sc['scenario_id']}` | {base_cell} | {mw_cell} | {delta_str} | "
            f"{ex['score']}/{ex['max_score']} | {c['tokens']} | {c['simulated_cost_usd']:.4f} | "
            f"{m['latency_ms']:.2f} | {gate_label} |"
        )
    if summary["missing_scenarios"]:
        lines.extend([
            "",
            "**Cenarios ausentes (execucao incompleta):** "
            + ", ".join(f"`{sid}`" for sid in summary["missing_scenarios"])
            + ".",
        ])
    lines.extend([
        "",
        "**Pendentes fora deste corte:** " + ", ".join(f"`{g}`" for g in report["pending_gates"]) + ".",
    ])
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for reproducible offline M4 comparison runs."""
    parser = argparse.ArgumentParser(
        description="Run the M4 preliminary offline paired comparison (local synthetic)."
    )
    parser.add_argument("--json-out", help="Optional path to write full JSON report.")
    parser.add_argument("--markdown-out", help="Optional path to write Markdown summary.")
    args = parser.parse_args(argv)

    report = run_m4_offline_comparison()
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, ensure_ascii=False, sort_keys=True)
    md = render_markdown_summary(report)
    if args.markdown_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.markdown_out)), exist_ok=True)
        with open(args.markdown_out, "w", encoding="utf-8") as handle:
            handle.write(md)
    print(md, end="")
    return 0 if report["gates"]["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
