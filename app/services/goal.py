"""Party goal state: latched win/loss, action guards, and restart."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db import connection, fetch_one, resolve_db_path
from app.domain.goal import GoalProgress, goal_is_met, goal_progress
from app.formatting import format_money


class GoalError(RuntimeError):
    """Base class for party-goal failures."""


class GoalStateError(GoalError):
    """The saved game cannot be evaluated against the party goal."""


def progress_from_row(row: sqlite3.Row) -> GoalProgress:
    """Build goal progress from a game row."""
    return goal_progress(
        day=int(row["day"]),
        cash=int(row["cash"]),
        level=int(row["level"]),
        outcome=str(row["outcome"]),
        outcome_day=row["outcome_day"],
        goal_day=int(row["goal_day"]),
        goal_cash=int(row["goal_cash"]),
    )


def load_goal(db_path: str | Path | None = None) -> GoalProgress:
    """Read the current latched party outcome."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise GoalStateError("game row is missing")
        return progress_from_row(game)


def evaluate_goal_locked(
    conn: sqlite3.Connection,
    *,
    at_close: bool = False,
) -> GoalProgress:
    """Latch a win or deadline loss inside the caller's transaction."""
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise GoalStateError("game row is missing")

    progress = progress_from_row(game)
    if not progress.is_active:
        return progress

    outcome: str | None = None
    if goal_is_met(
        cash=progress.cash,
        level=progress.level,
        goal_cash=progress.goal_cash,
    ):
        outcome = "won"
    elif at_close and progress.day >= progress.goal_day:
        outcome = "lost"
    if outcome is None:
        return progress

    conn.execute(
        """
        UPDATE game
        SET outcome = ?, outcome_day = ?, updated_at = datetime('now')
        WHERE id = 1
        """,
        (outcome, progress.day),
    )
    if outcome == "won":
        title = "Цель партии достигнута"
        detail = (
            f"Сеть из двух точек построена, а касса достигла "
            f"{format_money(progress.cash)} ₽ при цели "
            f"{format_money(progress.goal_cash)} ₽ к вечеру дня "
            f"{progress.goal_day}. Партия завершена победой."
        )
    else:
        title = "Цель партии не достигнута"
        detail = (
            f"К вечеру дня {progress.goal_day} касса составила "
            f"{format_money(progress.cash)} ₽ при цели "
            f"{format_money(progress.goal_cash)} ₽, уровень развития — "
            f"{progress.level}. Партия завершена поражением."
        )
    conn.execute(
        """
        INSERT INTO events (day, kind, title, detail)
        VALUES (?, 'goal', ?, ?)
        """,
        (progress.day, title, detail),
    )
    return goal_progress(
        day=progress.day,
        cash=progress.cash,
        level=progress.level,
        outcome=outcome,
        outcome_day=progress.day,
        goal_day=progress.goal_day,
        goal_cash=progress.goal_cash,
    )


def restart_game(db_path: str | Path | None = None) -> GoalProgress:
    """Discard the current SQLite party and rebuild a fresh day-one game."""
    from app.seed_demo import ensure_game_seed

    path = resolve_db_path(db_path)
    with connection(path) as conn:
        conn.execute(
            "DELETE FROM meta WHERE key IN "
            "('demo_seed', 'demo_seed_version', 'game_seed', 'game_seed_version')"
        )
    ensure_game_seed(path)
    return load_goal(path)
