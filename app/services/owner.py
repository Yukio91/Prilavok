"""Owner withdrawals and the separation of business cash from owner money."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_one, resolve_db_path
from app.formatting import format_money


class OwnerError(RuntimeError):
    """Base class for owner-money failures."""


class OwnerStateError(OwnerError):
    """The game is not in a state where money can be withdrawn."""


class OwnerInputError(OwnerError):
    """The requested withdrawal amount is invalid."""


@dataclass(frozen=True)
class OwnerView:
    """Owner money shown beside the business cash."""

    total_withdrawn: int
    withdrawn_today: int
    available: int
    rent: int
    can_withdraw: bool


@dataclass(frozen=True)
class OwnerAction:
    """One successful withdrawal and its journal record."""

    event_id: int
    day: int
    amount: int
    cash_before: int
    cash_after: int
    available_before: int
    available_after: int
    total_withdrawn: int


def load_owner_view(
    conn: sqlite3.Connection,
    *,
    day: int,
    cash: int,
    rent: int,
    phase: str,
) -> OwnerView:
    """Read owner totals and the amount available above the rent reserve."""
    available = max(0, cash - rent)
    return OwnerView(
        total_withdrawn=total_withdrawn(conn),
        withdrawn_today=withdrawn_for_day(conn, day),
        available=available,
        rent=rent,
        can_withdraw=phase == "morning" and available > 0,
    )


def withdrawn_for_day(conn: sqlite3.Connection, day: int) -> int:
    """Return the total withdrawn by the owner during one game day."""
    row = fetch_one(
        conn,
        "SELECT COALESCE(SUM(amount), 0) AS total "
        "FROM owner_withdrawals WHERE day = ?",
        (day,),
    )
    return 0 if row is None else int(row["total"])


def total_withdrawn(
    conn: sqlite3.Connection,
    *,
    until_day: int | None = None,
) -> int:
    """Return owner withdrawals, optionally only through a given day."""
    if until_day is None:
        row = fetch_one(
            conn,
            "SELECT COALESCE(SUM(amount), 0) AS total FROM owner_withdrawals",
        )
    else:
        row = fetch_one(
            conn,
            "SELECT COALESCE(SUM(amount), 0) AS total "
            "FROM owner_withdrawals WHERE day <= ?",
            (until_day,),
        )
    return 0 if row is None else int(row["total"])


def withdraw(
    amount: int,
    db_path: str | Path | None = None,
) -> OwnerAction:
    """Move cash from the business to the owner in one transaction.

    Only free morning cash above the current rent reserve can be taken. The
    withdrawal is stored separately from the business ledger, so reports can
    reconcile the cash while keeping owner money out of the day's profit.
    """
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
        raise OwnerInputError("Сумма забора должна быть целым числом больше нуля.")

    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise OwnerStateError("Состояние игры не найдено. Обновите страницу.")

        day = int(game["day"])
        if str(game["phase"]) != "morning":
            raise OwnerStateError(
                "Забрать деньги можно только утром, до закрытия дня."
            )
        if str(game["outcome"]) != "active":
            raise OwnerStateError(
                "Партия завершена. Начните новую партию, чтобы продолжать игру."
            )

        day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
        if day_row is None or str(day_row["status"]) != "open":
            raise OwnerStateError(
                "Открытый день не найден. Вернитесь на дашборд и обновите страницу."
            )

        stores = conn.execute(
            "SELECT rent_per_day FROM stores WHERE is_active = 1"
        ).fetchall()
        rent = sum(int(store["rent_per_day"]) for store in stores)
        cash_before = int(game["cash"])
        available_before = max(0, cash_before - rent)
        if amount > available_before:
            raise OwnerInputError(
                f"Можно забрать не больше {format_money(available_before)} ₽: "
                f"{format_money(rent)} ₽ нужно оставить на аренду."
            )

        cash_after = cash_before - amount
        available_after = max(0, cash_after - rent)
        cursor = conn.execute(
            "INSERT INTO owner_withdrawals (day, amount, cash_before, cash_after) "
            "VALUES (?, ?, ?, ?)",
            (day, amount, cash_before, cash_after),
        )
        if cursor.rowcount != 1:
            raise OwnerStateError(
                "Не удалось сохранить забор денег. Обновите страницу."
            )
        conn.execute(
            "UPDATE game SET cash = ?, updated_at = datetime('now') WHERE id = 1",
            (cash_after,),
        )
        total = total_withdrawn(conn)
        event = conn.execute(
            "INSERT INTO events (day, kind, title, detail, amount) "
            "VALUES (?, 'owner', ?, ?, ?)",
            (
                day,
                f"Владелец забрал {format_money(amount)} ₽",
                _withdrawal_detail(
                    amount=amount,
                    cash_before=cash_before,
                    cash_after=cash_after,
                    available_after=available_after,
                    rent=rent,
                    total=total,
                ),
                -amount,
            ),
        )
        event_id = int(event.lastrowid)

    return OwnerAction(
        event_id=event_id,
        day=day,
        amount=amount,
        cash_before=cash_before,
        cash_after=cash_after,
        available_before=available_before,
        available_after=available_after,
        total_withdrawn=total,
    )


def _withdrawal_detail(
    *,
    amount: int,
    cash_before: int,
    cash_after: int,
    available_after: int,
    rent: int,
    total: int,
) -> str:
    return (
        f"Забрано {format_money(amount)} ₽. Касса бизнеса "
        f"{format_money(cash_before)} → {format_money(cash_after)} ₽. "
        f"На аренду {format_money(rent)} ₽/день, свободно ещё "
        f"{format_money(available_after)} ₽. Всего владельцу: "
        f"{format_money(total)} ₽."
    )
