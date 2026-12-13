"""First-run tutorial state stored in the SQLite meta table."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_one, resolve_db_path

STEP_KEY = "tutorial_step"
DONE_KEY = "tutorial_done"
TOTAL_STEPS = 5


class TutorialError(RuntimeError):
    """Base class for tutorial-state failures."""


class TutorialInputError(TutorialError):
    """The submitted tutorial action is not supported."""


@dataclass(frozen=True)
class TutorialView:
    """Current tutorial step shown on the dashboard."""

    step: int
    total_steps: int
    done: bool

    @property
    def step_number(self) -> int:
        return self.step + 1

    @property
    def is_first(self) -> bool:
        return self.step == 0

    @property
    def is_last(self) -> bool:
        return self.step >= self.total_steps - 1


def load_tutorial_locked(conn: sqlite3.Connection) -> TutorialView:
    """Read tutorial state inside an existing connection."""
    step_row = fetch_one(conn, "SELECT value FROM meta WHERE key = ?", (STEP_KEY,))
    done_row = fetch_one(conn, "SELECT value FROM meta WHERE key = ?", (DONE_KEY,))
    try:
        step = int(step_row["value"]) if step_row is not None else 0
    except (TypeError, ValueError):
        step = 0
    step = max(0, min(TOTAL_STEPS - 1, step))
    done = done_row is not None and str(done_row["value"]) == "1"
    return TutorialView(step=step, total_steps=TOTAL_STEPS, done=done)


def load_tutorial(db_path: str | Path | None = None) -> TutorialView:
    """Read the saved tutorial state."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        return load_tutorial_locked(conn)


def advance_tutorial(
    db_path: str | Path | None = None,
    *,
    action: str,
) -> TutorialView:
    """Apply next/prev/skip/restart and persist the result."""
    normalized = action.strip().casefold()
    if normalized not in {"next", "prev", "skip", "restart", "finish"}:
        raise TutorialInputError("Неизвестное действие туториала.")

    path = resolve_db_path(db_path)
    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = load_tutorial_locked(conn)
        if normalized == "restart":
            step, done = 0, False
        elif normalized in {"skip", "finish"}:
            step, done = current.step, True
        elif normalized == "prev":
            step, done = max(0, current.step - 1), False
        else:  # next
            if current.step >= TOTAL_STEPS - 1:
                step, done = current.step, True
            else:
                step, done = current.step + 1, False
        _set_meta(conn, STEP_KEY, str(step))
        _set_meta(conn, DONE_KEY, "1" if done else "0")
        return TutorialView(step=step, total_steps=TOTAL_STEPS, done=done)


def reset_tutorial(db_path: str | Path | None = None) -> TutorialView:
    """Restart the tutorial from the first step."""
    return advance_tutorial(db_path, action="restart")


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
