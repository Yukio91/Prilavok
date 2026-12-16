"""Open the next game morning in one atomic SQLite transaction."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_one, resolve_db_path
from app.domain.automation import ORDER_MIN_LEVEL
from app.domain.calendar import Season, season_for_day
from app.formatting import format_money
from app.services.automation import (
    AutomationError,
    AutomationResult,
    run_automation_locked,
)
from app.services.daily_events import create_pending_locked


class DayCycleError(RuntimeError):
    """Base class for next-day failures."""


class DayCycleStateError(DayCycleError):
    """The database is not in a state where a new day can start."""


@dataclass(frozen=True)
class NextDayResult:
    """Everything that happened while the next morning opened."""

    previous_day: int
    day: int
    season: Season
    start_cash: int
    reset_promos: int
    kept_manual_promos: int
    automation: AutomationResult
    cash_after: int


def start_next_day(db_path: str | Path | None = None) -> NextDayResult:
    """Close the evening and open the next morning atomically.

    The new day, automatic promo reset, progression, and enabled automation
    rules all share one ``BEGIN IMMEDIATE`` transaction. A failure therefore
    leaves the game in the previous evening instead of a half-opened morning.
    """
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise DayCycleStateError("game row is missing")

        previous_day = int(game["day"])
        if str(game["phase"]) != "evening":
            raise DayCycleStateError("day is still open")
        if str(game["outcome"]) != "active":
            raise DayCycleStateError(
                "Партия завершена. Начните новую партию вместо следующего дня."
            )

        current = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (previous_day,))
        if current is None:
            raise DayCycleStateError("current day is missing")
        if str(current["status"]) != "closed":
            raise DayCycleStateError("current day is not closed")
        if int(current["end_cash"]) != int(game["cash"]):
            raise DayCycleStateError("closing cash does not match the game cash")

        open_day = fetch_one(conn, "SELECT day FROM days WHERE status = 'open'")
        if open_day is not None:
            raise DayCycleStateError("an open day already exists")

        history = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, MIN(day) AS first_day, MAX(day) AS last_day "
            "FROM days",
        )
        if (
            history is None
            or int(history["n"]) != previous_day
            or int(history["first_day"]) != 1
            or int(history["last_day"]) != previous_day
        ):
            raise DayCycleStateError("day history has gaps")

        next_day = previous_day + 1
        season = season_for_day(next_day)
        start_cash = int(game["cash"])
        reset_promos = _reset_auto_promos(conn)
        kept_manual_promos = _count_promos(conn, source="manual")
        _insert_open_day(
            conn,
            day=next_day,
            season=season,
            start_cash=start_cash,
        )
        conn.execute(
            "UPDATE game SET day = ?, phase = 'morning', "
            "updated_at = datetime('now') WHERE id = 1",
            (next_day,),
        )
        _insert_event(
            conn,
            day=next_day,
            kind="system",
            title=f"День {next_day} открыт",
            detail=_opening_detail(
                season=season,
                previous_day=previous_day,
                start_cash=start_cash,
                reset_promos=reset_promos,
                kept_manual_promos=kept_manual_promos,
                order_enabled=(
                    int(game["auto_order_enabled"]) == 1
                    and int(game["level"]) >= ORDER_MIN_LEVEL
                ),
                promo_enabled=int(game["auto_promo_enabled"]) == 1,
            ),
        )

        try:
            automation = run_automation_locked(conn)
        except AutomationError as exc:
            raise DayCycleStateError(f"automation failed: {exc}") from exc
        if (
            automation.orders_total
            or automation.promos
            or automation.skipped_orders
            or automation.skipped_promos
        ):
            _insert_event(
                conn,
                day=next_day,
                kind="system",
                title=f"Автоматизация дня {next_day}",
                detail=_automation_detail(
                    day=next_day,
                    automation=automation,
                ),
                amount=-automation.orders_total if automation.orders_total else None,
            )
        create_pending_locked(conn, next_day)
        final_cash = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        if final_cash is None:
            raise DayCycleStateError("game row disappeared")

    return NextDayResult(
        previous_day=previous_day,
        day=next_day,
        season=season,
        start_cash=start_cash,
        reset_promos=reset_promos,
        kept_manual_promos=kept_manual_promos,
        automation=automation,
        cash_after=int(final_cash["cash"]),
    )


def _reset_auto_promos(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        "UPDATE listings SET promo_discount = 0, promo_source = NULL "
        "WHERE promo_source = 'auto'"
    )
    return cursor.rowcount


def _count_promos(conn: sqlite3.Connection, *, source: str) -> int:
    row = fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM listings WHERE promo_source = ?",
        (source,),
    )
    return 0 if row is None else int(row["n"])


def _insert_open_day(
    conn: sqlite3.Connection,
    *,
    day: int,
    season: Season,
    start_cash: int,
) -> None:
    conn.execute(
        "INSERT INTO days "
        "(day, season_factor, season_label, status, start_cash) "
        "VALUES (?, ?, ?, 'open', ?)",
        (day, season.factor, season.label, start_cash),
    )


def _opening_detail(
    *,
    season: Season,
    previous_day: int,
    start_cash: int,
    reset_promos: int,
    kept_manual_promos: int,
    order_enabled: bool,
    promo_enabled: bool,
) -> str:
    parts = [
        f"{season.label}. Касса {format_money(start_cash)} ₽ перенесена "
        f"из дня {previous_day}.",
    ]
    if reset_promos:
        parts.append(f"Автоматические промо сняты: {reset_promos}.")
    if kept_manual_promos:
        parts.append(f"Ручные промо сохранены: {kept_manual_promos}.")
    if order_enabled or promo_enabled:
        parts.append(
            "Включённые правила автоматизации проверены при открытии утра; "
            "закупки и скидки появятся отдельными записями, если потребуются."
        )
    else:
        parts.append(
            "Автозаказ и автопромо выключены — полки ждут ручных решений."
        )
    return " ".join(parts)


def _automation_detail(
    *,
    day: int,
    automation: AutomationResult,
) -> str:
    parts: list[str] = []
    if automation.orders:
        parts.append(
            f"Автозаказ: {len(automation.orders)} позиций на "
            f"{format_money(automation.orders_total)} ₽."
        )
    else:
        parts.append("Автозаказ: закупок не потребовалось.")
    if automation.promos:
        parts.append(f"Автопромо: {len(automation.promos)}.")
    else:
        parts.append("Автопромо: скидок не потребовалось.")
    if automation.skipped_orders:
        reasons = ", ".join(
            sorted({item.reason for item in automation.skipped_orders})
        )
        parts.append(
            f"Пропущено закупок: {len(automation.skipped_orders)} ({reasons})."
        )
    if automation.skipped_promos:
        parts.append(
            f"Пропущено автопромо вне области: {len(automation.skipped_promos)}."
        )
    if automation.cash_reserve:
        parts.append(
            f"Резерв кассы {format_money(automation.cash_reserve)} ₽ сохранён."
        )
    parts.append(
        f"Утро дня {day}: касса {format_money(automation.cash_before)} → "
        f"{format_money(automation.cash_after)} ₽."
    )
    return " ".join(parts)


def _insert_event(
    conn: sqlite3.Connection,
    *,
    day: int,
    kind: str,
    title: str,
    detail: str,
    amount: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (day, kind, title, detail, amount) "
        "VALUES (?, ?, ?, ?, ?)",
        (day, kind, title, detail, amount),
    )
