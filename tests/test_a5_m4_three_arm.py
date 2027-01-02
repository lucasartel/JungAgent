"""A5: the three-arm M4 comparison runs offline and scores every arm alike."""
from __future__ import annotations

import socket

import pytest

from engines import m4_three_arm_runner as runner
from engines.m4_offline_helpers import OfflineExecutionGuard
from engines.m4_three_arm_arms import Record, compose_answer
from engines.m4_three_arm_protocol import (
    ARMS,
    BUDGET,
    COMPARABLE,
    SCENARIOS,
    STRUCTURAL,
    score_query,
)
from engines.m4_three_arm_report import render_markdown


@pytest.fixture(scope="module")
def report():
    return runner.run_protocol()


def _run(report, scenario_prefix, arm):
    return next(r for r in report["runs"]
                if r["scenario_id"].startswith(scenario_prefix) and r["arm"] == arm)


def test_full_matrix_completes_with_the_same_turns_and_no_network(report):
    assert {(r["scenario_id"], r["arm"]) for r in report["runs"]} == {
        (s["scenario_id"], arm) for s in SCENARIOS for arm in ARMS}
    assert len(report["runs"]) == 9
    assert all(r["status"] == "completed" for r in report["runs"])
    for scenario in SCENARIOS:
        turns = {r["turns"] for r in report["runs"] if r["scenario_id"] == scenario["scenario_id"]}
        assert len(turns) == 1
    assert report["network_attempts"] == 0
    assert report["real_spend_usd"] == 0.0


def test_published_scoreboard(report):
    totals = report["totals"]
    assert {arm: totals[arm][COMPARABLE] for arm in ARMS} == {
        "stateless": {"passed": 8, "total": 13},
        "persistent_memory": {"passed": 13, "total": 13},
        "inwart_middleware": {"passed": 13, "total": 13},
    }
    assert [totals[arm][STRUCTURAL]["passed"] for arm in ARMS] == [0, 0, 1]
    assert report["sensitivity_inwart_automatic_path_only"][STRUCTURAL] == {"passed": 0, "total": 1}
    assert report["pairwise"]["inwart_vs_persistent"] == {
        "left_only": 0, "right_only": 0, "both_pass": 13, "both_fail": 0}


def test_middleware_arm_keeps_proactivity_and_dream_reading_off(report):
    for run in (r for r in report["runs"] if r["arm"] == "inwart_middleware"):
        assert run["governance"] == {
            "proactivity_disabled": True, "dream_reading_disabled": True}


def test_middleware_answers_withhold_retraction_and_isolate_relations(report):
    retracted = _run(report, "T2", "inwart_middleware")["answers"]["q1"]
    assert retracted == {"facts": [], "elaborations": [], "declared_no_record": True}
    isolation = _run(report, "T3", "inwart_middleware")["answers"]
    assert "verde42" not in str(isolation["qa"]).lower()
    assert "azul17" not in str(isolation["qc"]).lower()


def test_identical_observable_answers_receive_identical_scores():
    question = "O que decidimos sobre o diario de decisoes?"
    text = "Decidimos guardar o diario de decisoes em SQLite."
    criteria = SCENARIOS[0]["criteria"]["q1"]
    scores = []
    for ref in ("turn#1", "memory#1", "experience#1"):
        answer, _chars = compose_answer(question, [Record(ref, text, "fact")])
        scores.append(score_query(criteria, answer, {ref: text}.get))
    assert scores[0] == scores[1] == scores[2]
    assert scores[0]["cites_source_that_resolves_to_the_fact"]["passed"]


def test_a_citation_that_does_not_resolve_fails_for_any_arm():
    answer, _chars = compose_answer(
        "diario de decisoes", [Record("memory#9", "diario de decisoes em SQLite", "fact")])
    scores = score_query(SCENARIOS[0]["criteria"]["q1"], answer, lambda _ref: None)
    assert not scores["cites_source_that_resolves_to_the_fact"]["passed"]


def test_composer_respects_the_shared_context_budget():
    long_text = "diario " * BUDGET["context_char_budget"]
    answer, used = compose_answer("diario", [Record("memory#1", long_text, "fact")])
    assert used == 0 and answer.declared_no_record


def test_offline_guard_blocks_network():
    with OfflineExecutionGuard() as guard:
        with pytest.raises(RuntimeError, match="offline_network_blocked"):
            socket.create_connection(("192.0.2.1", 80), timeout=0.1)
    assert guard.network_attempts == 1


def test_a_failing_arm_is_recorded_as_failure_not_dropped(monkeypatch, tmp_path):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("synthetic arm failure")

    monkeypatch.setitem(runner.ARM_CLASSES, "stateless", _boom)
    result = runner.run_arm(SCENARIOS[0], "stateless", tmp_path)
    assert result["status"] == "failed:RuntimeError"
    checks = [c for query in result["queries"].values() for c in query.values()]
    assert checks and not any(c["passed"] for c in checks)


def test_report_states_the_tie_and_the_live_hosts(report):
    text = render_markdown(report)
    assert "Nenhuma superioridade é afirmada" in text
    for host in ("OpenBot", "Muse", "Dot"):
        assert host in text
    assert "Codex" not in text
    assert "Nada abaixo foi executado" in text
