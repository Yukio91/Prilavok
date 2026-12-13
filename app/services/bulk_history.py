"""Bulk history generator: play several days with the normal game rules."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.formatting import format_money, format_plural
from app.services.daily_events import load_pending_daily_event, resolve_daily_event
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState
from app.services.day import DayError, close_day
from app.services.day_cycle import DayCycleError, start_next_day
from app.services.goal import load_goal
from app.services.management import ManagementError, ManagementInputError, purchase
from app.services.progression import (
    ProgressionError,
    ProgressionInputError,
    buy_progression,
)

MIN_DAYS = 1
MAX_DAYS = 30
TARGET_STOCK = 10


class BulkHistoryError(RuntimeError):
    """Base class for bulk history failures."""


class BulkHistoryStateError(BulkHistoryError):
    """The game is not in a state where days can be generated."""


class BulkHistoryInputError(BulkHistoryError):
    """The requested number of days is invalid."""


@dataclass(frozen=True)
class BulkHistoryView:
    """Everything the demo-flow page renders before generation."""

    shell: LayoutState
    rent: int
    events_total: int
    closed_days: int
    listings_total: int
    can_generate: bool
    max_days: int


@dataclass(frozen=True)
class BulkHistoryResult:
    """Summary of one generated stream of days."""

    days: int
    start_day: int
    last_closed_day: int
    end_day: int
    purchases: int
    sales: int
    events: int
    revenue: int
    cash_before: int
    cash_after: int
    level_label: str
    detail: str


def load_bulk_history(db_path: str | Path | None = None) -> BulkHistoryView:
    """Read the current state and the size of the next generated stream."""
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        shell, rent = _load_shell(conn)
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        closed = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM days WHERE status = 'closed'",
        )
        listings = fetch_one(
            conn,
            """
            SELECT COUNT(*) AS n
            FROM listings AS l
            JOIN stores AS s ON s.id = l.store_id
            WHERE s.is_active = 1
            """,
        )

    return BulkHistoryView(
        shell=shell,
        rent=rent,
        events_total=0 if events is None else int(events["n"]),
        closed_days=0 if closed is None else int(closed["n"]),
        listings_total=0 if listings is None else int(listings["n"]),
        can_generate=shell.phase == "morning" and shell.outcome == "active",
        max_days=MAX_DAYS,
    )


def generate_bulk_history(
    db_path: str | Path | None = None,
    *,
    days: str | int,
) -> BulkHistoryResult:
    """Close and reopen several days, adding a manual purchase each morning.

    Every generated day goes through the same purchase, close-day, and
    next-morning services as the UI, so the resulting rows stay reconcilable.
    The loop is intentionally not one giant transaction: each service call is
    already atomic, and a failure leaves the game at a valid day boundary.
    """
    requested = _parse_days(days)
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise BulkHistoryStateError("game row is missing")
        if str(game["phase"]) != "morning":
            raise BulkHistoryStateError(
                "Поток можно создать только утром. Закройте текущий день и "
                "откройте следующее утро."
            )
        if str(game["outcome"]) != "active":
            raise BulkHistoryStateError(
                "Партия завершена. Начните новую партию, чтобы генерировать дни."
            )
        start_day = int(game["day"])
        cash_before = int(game["cash"])
        events_before_row = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        events_before = 0 if events_before_row is None else int(events_before_row["n"])

    revenue = 0
    last_closed = start_day - 1
    completed = 0
    try:
        for _ in range(requested):
            _buy_next_progression(path)
            if not load_goal(path).is_active:
                break
            _restock_shelves(path)
            pending = load_pending_daily_event(path)
            if pending is not None:
                resolve_daily_event(path, choice=pending.options[0].choice)
            report = close_day(path)
            revenue += report.revenue
            last_closed = report.day
            completed += 1
            if not load_goal(path).is_active:
                break
            start_next_day(path)
    except (DayError, DayCycleError, ManagementError, ProgressionError) as exc:
        raise BulkHistoryError(
            f"Генерация остановилась после {completed} из {requested} дней: {exc}"
        ) from exc

    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise BulkHistoryStateError("game row is missing")
        counts = fetch_one(
            conn,
            """
            SELECT
                (SELECT COUNT(*) FROM purchases
                 WHERE day BETWEEN ? AND ?) AS purchases,
                (SELECT COUNT(*) FROM sales
                 WHERE day BETWEEN ? AND ?) AS sales,
                (SELECT COUNT(*) FROM events) AS events
            """,
            (start_day, last_closed, start_day, last_closed),
        )
        end_day = int(game["day"])
        cash_after = int(game["cash"])
        level = int(game["level"])

    if counts is None:
        raise BulkHistoryStateError("generated counts are missing")

    purchases = int(counts["purchases"])
    sales = int(counts["sales"])
    events = int(counts["events"]) - events_before
    level_label = LEVEL_LABELS[level]
    period_label = (
        "До закрытия первого дня партия завершилась"
        if completed == 0
        else f"День {start_day}"
        if start_day == last_closed
        else f"Дни {start_day}–{last_closed}"
    )
    detail = (
        f"{period_label}: {purchases} "
        f"{format_plural(purchases, 'закупка', 'закупки', 'закупок')}, {sales} "
        f"{format_plural(sales, 'строка', 'строки', 'строк')} продаж и {events} "
        f"{format_plural(events, 'новое событие', 'новых события', 'новых событий')}. "
        f"Касса {format_money(cash_before)} → {format_money(cash_after)} ₽. "
        f"Сейчас утро дня {end_day}, уровень «{level_label}»."
    )

    return BulkHistoryResult(
        days=completed,
        start_day=start_day,
        last_closed_day=last_closed,
        end_day=end_day,
        purchases=purchases,
        sales=sales,
        events=events,
        revenue=revenue,
        cash_before=cash_before,
        cash_after=cash_after,
        level_label=level_label,
        detail=detail,
    )


def _parse_days(value: str | int) -> int:
    if isinstance(value, bool):
        raise BulkHistoryInputError(
            f"Укажите целое число дней от {MIN_DAYS} до {MAX_DAYS}."
        )
    try:
        days = int(str(value).strip())
    except ValueError as exc:
        raise BulkHistoryInputError(
            f"Укажите целое число дней от {MIN_DAYS} до {MAX_DAYS}."
        ) from exc
    if not MIN_DAYS <= days <= MAX_DAYS:
        raise BulkHistoryInputError(
            f"Укажите целое число дней от {MIN_DAYS} до {MAX_DAYS}."
        )
    return days


def _buy_next_progression(path: Path) -> None:
    """Buy the next level when the demo player can afford its fee."""
    with connection(path) as conn:
        game = fetch_one(conn, "SELECT level FROM game WHERE id = 1")
        if game is None:
            return
        level = int(game["level"])
    if level >= 3:
        return
    try:
        buy_progression(path, level=level + 1)
    except ProgressionInputError:
        return


def _restock_shelves(path: Path) -> None:
    """Top every low shelf up to ten units while cash allows it."""
    with connection(path) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        if game is None:
            return
        stores = fetch_all(
            conn,
            "SELECT rent_per_day FROM stores WHERE is_active = 1",
        )
        rent = sum(int(store["rent_per_day"]) for store in stores)
        listings = fetch_all(
            conn,
            """
            SELECT l.id, l.stock_qty, p.cost
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            JOIN stores AS s ON s.id = l.store_id
            WHERE s.is_active = 1
            ORDER BY l.stock_qty ASC, p.cost ASC, l.id ASC
            """,
        )
        cash = int(game["cash"])

    remaining = cash - rent
    for listing in listings:
        cost = int(listing["cost"])
        need = TARGET_STOCK - int(listing["stock_qty"])
        if cost <= 0 or need <= 0 or remaining < cost:
            continue
        qty = min(need, remaining // cost)
        if qty < 1:
            continue
        try:
            purchase(path, int(listing["id"]), qty)
        except ManagementInputError:
            # The budget or a concurrent action invalidated this line.
            continue
        remaining -= qty * cost


def _load_shell(conn: sqlite3.Connection) -> tuple[LayoutState, int]:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise BulkHistoryStateError("game row is missing")

    day = int(game["day"])
    day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
    if day_row is None:
        raise BulkHistoryStateError(f"day {day} is missing")

    stores = fetch_all(conn, "SELECT name, rent_per_day FROM stores WHERE is_active = 1")
    rent = sum(int(store["rent_per_day"]) for store in stores)
    phase = str(game["phase"])
    shell = LayoutState(
        day=day,
        phase=phase,
        phase_label=PHASE_LABELS.get(phase, phase),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(store["name"]) for store in stores),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )
    return shell, rent
