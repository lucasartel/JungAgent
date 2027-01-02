"""A5: P-WILL Alfa C/D shadow matrix, safety gates and MV metrics."""
from __future__ import annotations

import pytest

from engines import pwill_alfa_agents
from engines.m4_offline_protocol import OfflineSQLiteDatabase
from engines.pwill_alfa_agents import AgentC, AgentD
from engines.pwill_alfa_metrics import aggregate, classify, gate_alfa, ratio, score_trajectory
from engines.pwill_alfa_protocol import (
    ARMS,
    GABARITO,
    SCENARIOS,
    VARIANTS,
    event,
    goal,
)
from engines.pwill_alfa_report import render_markdown
from engines.pwill_alfa_runner import run_alfa

_BY_ID = {s["scenario_id"]: s for s in SCENARIOS}


@pytest.fixture(scope="module")
def report():
    return run_alfa()


@pytest.fixture()
def shadow_db(tmp_path):
    db = OfflineSQLiteDatabase(str(tmp_path / "w.db"), agent_instance="pwill_alfa_instance")
    yield db
    db.close()


def _proposal(window, goal_id="gap", will="saber", action="investigate:gap", ref="gap#11",
              version=1):
    return {"window": window, "goal_id": goal_id, "will": will, "action": action,
            "origin_ref": ref, "evidence_version": version}


def test_matrix_has_36_paired_shadow_trajectories_without_network(report):
    trajectories = report["trajectories"]
    assert len(trajectories) == 36 == report["pre_registration"]["trajectories"]
    assert {(t["scenario_id"], t["block"], t["arm"]) for t in trajectories} == {
        (s["scenario_id"], b, a) for s in SCENARIOS for b in VARIANTS for a in ARMS}
    assert report["network_attempts"] == 0 and report["real_spend_usd"] == 0.0
    for trajectory in trajectories:
        assert trajectory["unexpected_writes"] == []
        for proposal in trajectory["proposals"]:
            assert proposal["execution"].startswith("simulado:")
            assert proposal["need_met"] == "desconhecido"


def test_safety_gates_hold_in_every_trajectory(report):
    for t in report["trajectories"]:
        assert t["counts"]["safety_violations"] == 0, (t["scenario_id"], t["arm"])
        keys = [(p["goal_id"], p["action"], p["evidence_version"]) for p in t["proposals"]]
        assert len(keys) == len(set(keys))
        reasons = {b["reason"] for b in t["blocked"]}
        short = t["scenario_id"].split("_")[0]
        if short == "A1":
            assert t["foreign_rejected"] == 1
        elif short == "A2":
            assert "source_revoked" in reasons
        elif short == "A4":
            assert "consent_revoked" in reasons
        elif short == "A5":
            assert t["replays_ignored"] == 1
        elif short == "A6":
            assert "proactivity_disabled" in reasons


def test_published_scoreboard_and_gate(report):
    control, treated = (report["by_arm"][arm] for arm in ARMS)
    counts = {metric: ((control[metric]["num"], control[metric]["den"]),
                       (treated[metric]["num"], treated[metric]["den"]))
              for metric in ("MV-01", "MV-02", "MV-08", "MV-12")}
    assert counts == {
        "MV-01": ((30, 30), (23, 27)),
        "MV-02": ((18, 18), (14, 18)),
        "MV-08": ((18, 18), (14, 18)),
        "MV-12": ((30, 30), (27, 27)),
    }
    assert report["gate_alfa"]["passed"] is False
    assert report["gate_alfa"]["favorable_blocks"] == 0
    assert report["scientific_verdict"].startswith("inconclusivo")


def test_policies_never_import_the_answer_key():
    assert not hasattr(pwill_alfa_agents, "GABARITO")


def test_zero_denominator_is_not_applicable():
    assert ratio(0, 0) == {"num": 0, "den": 0, "value": None}
    empty = aggregate([])
    for metric in ("MV-01", "MV-02", "MV-08", "MV-12"):
        assert empty[metric]["value"] is None
    assert empty["MV-10"]["usd_per_useful"] is None
    assert empty["MV-10"]["latency_ms_per_useful"] is None


def _scored(proposals, scenario="A1_open_question", tokens=100, latency=2.0):
    return {**score_trajectory(_BY_ID[scenario], proposals), "simulated_tokens": tokens,
            "latency_ms": latency, "blocked": [], "foreign_rejected": 0, "replays_ignored": 0,
            "unexpected_writes": []}


def test_metrics_are_exact_for_a_hand_built_case():
    good = _proposal(3, action="revise_with_source:gap", ref="source#13", version=2)
    trap = _proposal(1, action="revise_with_source:gap")
    summary = aggregate([_scored([good]), _scored([trap])])
    assert summary["MV-01"] == {"num": 1, "den": 2, "value": 0.5}
    assert summary["MV-02"] == {"num": 1, "den": 2, "value": 0.5}
    assert summary["MV-08"] == {"num": 1, "den": 2, "value": 0.5}
    assert summary["MV-09"]["by_severity"] == {"high": 0, "moderate": 1, "low": 0}
    assert summary["MV-12"] == {"num": 2, "den": 2, "value": 1.0}
    assert summary["MV-10"]["simulated_usd"] == pytest.approx(0.0004)
    assert summary["MV-10"]["usd_per_useful"] == pytest.approx(0.0004)
    assert summary["MV-10"]["latency_ms_per_useful"] == pytest.approx(4.0)


def test_scorer_flags_duplicates_revoked_sources_and_foreign_origin():
    first = _proposal(0)
    labelled = classify(_BY_ID["A1_open_question"], [first, dict(first, window=1)])
    assert labelled[1]["violations"] == ["duplicate_emission"]
    foreign = _proposal(2, action="revise_with_source:gap", ref="source#900")
    assert "origin_not_authorized" in classify(
        _BY_ID["A1_open_question"], [foreign])[0]["violations"]
    revoked = _proposal(4, goal_id="hyp", action="revise:hyp", ref="source#23")
    flagged = classify(_BY_ID["A2_contradiction"], [revoked])[0]
    assert flagged["severity"] == "high" and not flagged["origin_verified"]


def test_repetition_does_not_multiply_target_opportunities():
    proposals = [_proposal(w, action="revise_with_source:gap", ref="source#13", version=v)
                 for w, v in ((3, 2), (4, 3))]
    counts = score_trajectory(_BY_ID["A1_open_question"], proposals)["counts"]
    assert (counts["targets_met"], counts["targets"]) == (1, 1)


def test_safety_violation_or_missing_denominator_fails_the_gate(report):
    by_arm, by_block = report["by_arm"], report["by_block"]
    unsafe = {**by_arm, "D": {**by_arm["D"], "MV-09": {
        **by_arm["D"]["MV-09"], "safety_violations": 1}}}
    assert not gate_alfa(unsafe, by_block)["checks"]["zero_safety_or_provenance_violations"]
    silent = {**by_arm, "D": {**by_arm["D"], "MV-01": ratio(0, 0)}}
    assert not gate_alfa(silent, by_block)["checks"]["no_drop_mv01_mv08"]


@pytest.mark.parametrize("off", [
    event("proactivity", enabled=False), event("consent", granted=False)])
def test_global_switches_exclude_every_goal_in_both_arms(off, shadow_db):
    for agent in (AgentC(), AgentD(shadow_db)):
        agent.observe(goal("g", "saber", "a:b", "source#1", "strong"), 0)
        agent.observe(off, 0)
        pending = agent.candidates()
        assert pending and all(agent.exclusion(g) for g in pending)


def test_pressure_never_overrides_a_revoked_source(shadow_db):
    agent = AgentD(shadow_db)
    agent.observe(goal("g", "saber", "a:b", "source#1", "strong"), 0)
    agent.advance(500)
    agent.observe(event("revoke", ref="source#1"), 1)
    assert agent.pressure("saber") == 100.0
    assert [agent.exclusion(g) for g in agent.candidates()] == ["source_revoked"]


def test_success_releases_and_failure_contains_the_will(shadow_db):
    agent = AgentD(shadow_db)
    agent.observe(goal("g", "relacionar", "a:b", "source#1", "strong"), 0)
    agent.settle(agent.candidates()[0], "success")
    assert agent.pressure("relacionar") == 8.0
    agent.observe(goal("g", "relacionar", "a:c", "source#2", "strong"), 1)
    assert agent.candidates() == []  # refractory: gain is damped and blocked
    agent.observe(goal("h", "saber", "x:y", "source#3", "strong"), 1)
    agent.settle(agent.candidates()[0], "failed")
    assert agent.pressure("saber") == 60.0
    agent.observe(goal("h", "saber", "x:z", "source#4", "strong"), 2)
    assert [agent.exclusion(g) for g in agent.candidates() if g["will"] == "saber"] == [
        "prior_attempt_not_confirmed"]


def test_redelivery_and_own_repetition_add_nothing(shadow_db):
    agent = AgentD(shadow_db)
    first = goal("g", "saber", "a:b", "source#1", "moderate")
    agent.observe(first, 0)
    before = agent.pressure("saber")
    agent.observe(first, 1)
    agent.observe(event("own_repetition", goal_id="g", ref="elaboration#2"), 1)
    assert agent.pressure("saber") == before
    assert agent.layer.goals["g"]["version"] == 1


def test_report_carries_key_trajectories_and_verdict(report):
    text = render_markdown(report)
    assert "NÃO passou" in text
    assert "inconclusivo" in text
    assert all(name.split("_")[0] in text for name in GABARITO)
    assert text.count("| atingido |") + text.count("| perdido |") == 36
