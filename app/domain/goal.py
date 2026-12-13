"""Pure party-goal rules: build the network and bank the target cash."""

from __future__ import annotations

from dataclasses import dataclass

GOAL_DAY = 26
GOAL_CASH = 100_000
GOAL_LEVEL = 3


@dataclass(frozen=True)
class GoalProgress:
    """Current party outcome and distance to the deadline."""

    status: str
    day: int
    cash: int
    level: int
    goal_day: int
    goal_cash: int
    outcome_day: int | None
    days_left: int
    cash_left: int
    level_met: bool
    cash_met: bool

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    @property
    def is_won(self) -> bool:
        return self.status == "won"

    @property
    def is_lost(self) -> bool:
        return self.status == "lost"


def goal_progress(
    *,
    day: int,
    cash: int,
    level: int,
    outcome: str,
    outcome_day: int | None,
    goal_day: int = GOAL_DAY,
    goal_cash: int = GOAL_CASH,
) -> GoalProgress:
    """Build the goal view without touching the database."""
    status = outcome if outcome in {"active", "won", "lost"} else "active"
    return GoalProgress(
        status=status,
        day=int(day),
        cash=int(cash),
        level=int(level),
        goal_day=int(goal_day),
        goal_cash=int(goal_cash),
        outcome_day=None if outcome_day is None else int(outcome_day),
        days_left=max(0, int(goal_day) - int(day)),
        cash_left=max(0, int(goal_cash) - int(cash)),
        level_met=int(level) >= GOAL_LEVEL,
        cash_met=int(cash) >= int(goal_cash),
    )


def goal_is_met(*, cash: int, level: int, goal_cash: int = GOAL_CASH) -> bool:
    """Return whether both winning conditions currently hold."""
    return int(level) >= GOAL_LEVEL and int(cash) >= int(goal_cash)
