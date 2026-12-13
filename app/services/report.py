"""Read-only report projection for closed game days."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.calendar import Season, season_for_day
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState
from app.services.day import DayReport, get_day_report
from app.services.owner import total_withdrawn


class ReportError(RuntimeError):
    """Base class for report projection failures."""


class ReportStateError(ReportError):
    """The database is not in a state where a report can be shown."""


@dataclass(frozen=True)
class ReportLineView:
    """One sale line with the store name added for display."""

    store_name: str
    sku: str
    name: str
    unit: str
    price: int
    forecast_units: int
    demand_units: int
    sold_units: int
    lost_units: int
    revenue: int
    cogs: int
    gross_profit: int


@dataclass(frozen=True)
class ReportView:
    """Everything the report template renders."""

    shell: LayoutState
    report: DayReport | None
    lines: tuple[ReportLineView, ...]
    owner_total: int
    can_start_next: bool
    next_day: int | None
    next_season: Season | None
    is_current: bool
    latest_closed_day: int | None
    is_latest: bool


def load_report(
    db_path: str | Path | None = None,
    *,
    day: int | None = None,
) -> ReportView:
    """Load the requested, current, or latest closed day report."""
    if day is not None and (
        isinstance(day, bool) or not isinstance(day, int) or day < 1
    ):
        raise ValueError("day must be a positive integer")

    path = resolve_db_path(db_path)

    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise ReportStateError("game row is missing")

        phase = str(game["phase"])
        game_day = int(game["day"])
        current_row = _load_day(conn, day=game_day, status=None)
        stores = fetch_all(conn, "SELECT id, name FROM stores ORDER BY id")
        store_names = {int(row["id"]): str(row["name"]) for row in stores}
        latest_row = fetch_one(
            conn,
            "SELECT MAX(day) AS day FROM days WHERE status = 'closed'",
        )
        latest_closed_day = (
            None
            if latest_row is None or latest_row["day"] is None
            else int(latest_row["day"])
        )

    target = _resolve_target(
        phase=phase,
        game_day=game_day,
        requested_day=day,
        current_row=current_row,
    )

    report = get_day_report(target, path) if target is not None else None
    if day is not None and report is None:
        raise ReportStateError(f"day {day} was not found")
    if report is not None and report.status != "closed":
        raise ReportStateError(f"day {report.day} is not closed")

    owner_total = 0
    if report is not None:
        with connection(path) as conn:
            owner_total = total_withdrawn(conn, until_day=report.day)

    lines = tuple(
        ReportLineView(
            store_name=store_names.get(line.store_id, f"Точка {line.store_id}"),
            sku=line.sku,
            name=line.name,
            unit=line.unit,
            price=line.price,
            forecast_units=line.forecast_units,
            demand_units=line.demand_units,
            sold_units=line.sold_units,
            lost_units=line.lost_units,
            revenue=line.revenue,
            cogs=line.cogs,
            gross_profit=line.gross_profit,
        )
        for line in (report.lines if report is not None else ())
    )

    shell_day = (
        current_row["season_label"]
        if current_row is not None
        else report.season_label
        if report is not None
        else "—"
    )
    shell = LayoutState(
        day=game_day,
        phase=phase,
        phase_label=PHASE_LABELS.get(phase, phase),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(row["name"]) for row in stores if row["name"]),
        season_label=str(shell_day),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )

    can_start_next = (
        phase == "evening"
        and str(game["outcome"]) == "active"
        and report is not None
        and report.day == game_day
        and report.status == "closed"
        and current_row is not None
        and str(current_row["status"]) == "closed"
    )
    next_season = season_for_day(report.day + 1) if can_start_next and report else None
    return ReportView(
        shell=shell,
        report=report,
        lines=lines,
        owner_total=owner_total,
        can_start_next=can_start_next,
        next_day=report.day + 1 if can_start_next and report else None,
        next_season=next_season,
        is_current=report is not None and report.day == game_day,
        latest_closed_day=latest_closed_day,
        is_latest=report is not None and report.day == latest_closed_day,
    )


def _load_day(
    conn: sqlite3.Connection,
    *,
    day: int,
    status: str | None,
) -> sqlite3.Row | None:
    if status is None:
        return fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
    return fetch_one(
        conn,
        "SELECT * FROM days WHERE day = ? AND status = ?",
        (day, status),
    )


def _resolve_target(
    *,
    phase: str,
    game_day: int,
    requested_day: int | None,
    current_row: sqlite3.Row | None,
) -> int | None:
    if requested_day is not None:
        return requested_day

    if phase == "evening":
        if current_row is None:
            raise ReportStateError("current day is missing")
        if str(current_row["status"]) != "closed":
            raise ReportStateError("current day is not closed")
        return game_day

    if current_row is not None and str(current_row["status"]) != "open":
        raise ReportStateError("current day is not open")
    return _latest_closed_day(current_row)


def _latest_closed_day(current_row: sqlite3.Row | None) -> int | None:
    if current_row is None:
        return None
    return int(current_row["day"]) - 1 if int(current_row["day"]) > 1 else None
