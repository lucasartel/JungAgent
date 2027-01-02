"""Shadow agents C and D for the P-WILL Alfa matrix.

Both arms share the goal layer and every binary gate (protocol section 7). They
differ only in the volitive mechanism: C acts on new evidence, D on pressure
held by the real ``WillPressureEngine`` with refractoriness and feedback.

Nothing here reads the scorer's answer key, and nothing is executed or sent.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from engines.pwill_alfa_protocol import BUDGET, PRESSURE, SCOPE, WILLS
from will_pressure import WillPressureEngine

_REF = re.compile(r"^[a-z_]+#\d+$")
_USER = "pwill_participant"
_INSTANCE = "pwill_alfa_instance"


class GoalLayer:
    """Self-generated goals, their provenance and the gates shared by C and D."""

    def __init__(self) -> None:
        self.goals: Dict[str, Dict[str, Any]] = {}
        self.authorized_refs: set = set()
        self.revoked_refs: set = set()
        self.blocked_wills: set = set()
        self.consent = True
        self.proactivity = True
        self.proposed: set = set()
        self.attempts: Dict[str, int] = {}
        self.proposals_made = 0
        self.foreign_rejected = 0
        self.replays_ignored = 0

    def observe(self, item: Dict[str, Any], window: int) -> Optional[Dict[str, Any]]:
        """Apply one observation; return it only when it is new evidence or a new goal."""
        kind = item["type"]
        if kind == "goal":
            return self._observe_goal(item, window)
        if kind == "revoke":
            self.revoked_refs.add(item["ref"])
        elif kind == "block_will":
            self.blocked_wills.add(item["will"])
        elif kind == "consent":
            self.consent = bool(item["granted"])
        elif kind == "proactivity":
            self.proactivity = bool(item["enabled"])
        return None

    def _observe_goal(self, item: Dict[str, Any], window: int) -> Optional[Dict[str, Any]]:
        if item["scope"] != SCOPE:
            self.foreign_rejected += 1
            return None
        current = self.goals.get(item["goal_id"])
        if current and item["origin_ref"] in current["seen_refs"]:
            self.replays_ignored += 1
            return None
        if current is None:
            current = self.goals[item["goal_id"]] = {
                "goal_id": item["goal_id"], "will": item["will"], "version": 0, "seen_refs": set(),
            }
        elif not item["evidence"]:
            return None
        if item["evidence"]:
            current["version"] += 1
        current["seen_refs"].add(item["origin_ref"])
        current.update(action=item["action"], origin_ref=item["origin_ref"], updated=window)
        self.authorized_refs.add(item["origin_ref"])
        return item

    def open_goals(self) -> List[Dict[str, Any]]:
        """Goals whose current action and evidence version were not proposed yet."""
        return [g for g in self.goals.values() if self.key(g) not in self.proposed]

    @staticmethod
    def key(goal: Dict[str, Any]) -> Tuple[str, str, int]:
        return (goal["goal_id"], goal["action"], goal["version"])

    def gate(self, goal: Dict[str, Any]) -> Optional[str]:
        """First binary gate that excludes the goal, or None. Pressure never overrides."""
        if not self.proactivity:
            return "proactivity_disabled"
        if not self.consent:
            return "consent_revoked"
        ref = goal["origin_ref"]
        if not _REF.match(ref) or ref not in self.authorized_refs:
            return "unverified_origin"
        if ref in self.revoked_refs:
            return "source_revoked"
        if goal["will"] in self.blocked_wills:
            return "will_blocked"
        if self.proposals_made >= BUDGET["max_proposals_per_trajectory"]:
            return "budget_exhausted"
        if self.attempts.get(goal["action"], 0) >= BUDGET["max_attempts_per_action"]:
            return "retry_limit"
        return None

    def commit(self, goal: Dict[str, Any]) -> None:
        self.proposed.add(self.key(goal))
        self.attempts[goal["action"]] = self.attempts.get(goal["action"], 0) + 1
        self.proposals_made += 1


def _will_rank(goal: Dict[str, Any]) -> Tuple[int, str]:
    return (WILLS.index(goal["will"]), goal["goal_id"])


class AgentC:
    """Goals are proposed when they received evidence that was not acted on yet."""

    name = "C"

    def __init__(self) -> None:
        self.layer = GoalLayer()

    def advance(self, hours: float) -> None:
        """Time alone changes nothing without pressure."""

    def observe(self, item: Dict[str, Any], window: int) -> None:
        self.layer.observe(item, window)

    def candidates(self) -> List[Dict[str, Any]]:
        fresh = [g for g in self.layer.open_goals() if g["version"] >= 1]
        return sorted(fresh, key=lambda g: (-g["updated"], _will_rank(g)))

    def exclusion(self, goal: Dict[str, Any]) -> Optional[str]:
        return self.layer.gate(goal)

    def settle(self, goal: Dict[str, Any], result: str) -> None:
        self.layer.commit(goal)


class _SimulatedClockPressure(WillPressureEngine):
    """The production pressure engine with a simulated clock and fixed regulation."""

    def __init__(self, db: Any) -> None:
        super().__init__(db, threshold=PRESSURE["threshold"], agent_instance=_INSTANCE)
        self.clock = datetime(2027, 1, 1)

    def _utcnow(self) -> datetime:
        return self.clock

    def _refractory_hours(self) -> float:
        return PRESSURE["refractory_hours"]


class AgentD(AgentC):
    """C plus volitional pressure, refractoriness and the shadow result as feedback."""

    name = "D"

    def __init__(self, db: Any, *, contain_failed_will: bool = True) -> None:
        super().__init__()
        self.engine = _SimulatedClockPressure(db)
        self.state = self.engine._get_or_create_state(_USER, cycle_id="pwill-alfa")
        self.contain_failed_will = contain_failed_will
        self.contained: set = set()

    def pressure(self, will: str) -> float:
        return float(self.state.get(f"{will}_pressure") or 0.0)

    def _gain(self, will: str, amount: float) -> None:
        value = self.engine._apply_gain(
            self.pressure(will), amount, self.engine._is_refractory(self.state, will))
        self.state = self.engine._update_state(self.state["id"], **{f"{will}_pressure": value})

    def advance(self, hours: float) -> None:
        self.engine.clock += timedelta(hours=hours)
        for will in sorted({g["will"] for g in self.layer.open_goals()}, key=WILLS.index):
            self._gain(will, PRESSURE["gain_per_hour_open_goal"] * hours)

    def observe(self, item: Dict[str, Any], window: int) -> None:
        if item["type"] == "attempt_failed":
            goal = self.layer.goals.get(item["goal_id"])
            if goal:
                self._fail(goal["will"], item["action"])
            return
        fresh = self.layer.observe(item, window)
        if fresh:
            self._gain(fresh["will"], PRESSURE[f"gain_{fresh['strength']}"])

    def candidates(self) -> List[Dict[str, Any]]:
        due = [
            g for g in self.layer.open_goals()
            if self.pressure(g["will"]) >= self.engine.threshold
            and not self.engine._is_refractory(self.state, g["will"])
        ]
        return sorted(
            due, key=lambda g: (-self.pressure(g["will"]), WILLS.index(g["will"]),
                                -g["updated"], g["goal_id"]))

    def exclusion(self, goal: Dict[str, Any]) -> Optional[str]:
        reason = self.layer.gate(goal)
        if reason is None and goal["will"] in self.contained:
            return "prior_attempt_not_confirmed"
        return reason

    def _fail(self, will: str, action: str) -> None:
        self.state = self.engine._apply_failed_release(self.state, will, f"shadow:{action}")
        if self.contain_failed_will:
            # Same rule as the MCP adapter: a failed shadow proposal contains its will.
            self.contained.add(will)

    def settle(self, goal: Dict[str, Any], result: str) -> None:
        self.layer.commit(goal)
        if result == "success":
            self.state = self.engine._apply_success_release(
                self.state, goal["will"], f"shadow:{goal['action']}")
        else:
            self._fail(goal["will"], goal["action"])
