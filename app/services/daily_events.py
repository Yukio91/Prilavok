"""Morning events with a two-choice decision for the current day."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from app.db import connection, fetch_one, resolve_db_path
from app.formatting import format_money


@dataclass(frozen=True)
class DailyEventOption:
    """One choice offered by a morning event."""

    choice: str
    title: str
    detail: str
    fee: int = 0
    affordable: bool = True


@dataclass(frozen=True)
class DailyEventView:
    """Pending or resolved event for one game day."""

    day: int
    code: str
    title: str
    detail: str
    status: str
    choice: str | None
    options: tuple[DailyEventOption, ...]


@dataclass(frozen=True)
class DailyEventAction:
    """Result of resolving the current morning event."""

    day: int
    code: str
    choice: str
    title: str
    detail: str
    event_id: int
    fee: int = 0
    cash_after: int | None = None


class DailyEventError(RuntimeError):
    """Base class for daily-event failures."""


class DailyEventStateError(DailyEventError):
    """The current day has no resolvable pending event."""


class DailyEventInputError(DailyEventError):
    """The submitted event choice is not one of the offered options."""


@dataclass(frozen=True)
class _EventSpec:
    code: str
    title: str
    detail: str
    options: tuple[DailyEventOption, ...]


EVENT_SPECS: dict[str, _EventSpec] = {
    "supplier_delay": _EventSpec(
        code="supplier_delay",
        title="Поставка задержана",
        detail=(
            "Утренняя машина задерживается. Соседний ларёк готов отдать "
            "небольшую партию сейчас, а при ожидании полка с самым низким "
            "остатком ещё больше опустеет."
        ),
        options=(
            DailyEventOption(
                choice="neighbor",
                title="Взять партию у соседа",
                detail="+4 единицы на самую пустую полку · плата 400 ₽ с кассы",
                fee=400,
            ),
            DailyEventOption(
                choice="wait",
                title="Дождаться обычной поставки",
                detail="−2 единицы на самой пустой полке",
            ),
        ),
    ),
    "street_fair": _EventSpec(
        code="street_fair",
        title="Уличная ярмарка",
        detail=(
            "Сегодня рядом ярмарка выходного дня. Стенд у входа притянет "
            "прохожих, но скидку придётся дать на полки без действующего промо."
        ),
        options=(
            DailyEventOption(
                choice="stand",
                title="Поставить стенд у входа",
                detail="автопромо 5% на полки без промо на сегодня · плата 500 ₽ с кассы",
                fee=500,
            ),
            DailyEventOption(
                choice="skip",
                title="Работать без стенда",
                detail="обычный день без изменений",
            ),
        ),
    ),
    "heat": _EventSpec(
        code="heat",
        title="Жара",
        detail=(
            "Продукты и напитки у входа страдают от жары. Тень сохранит "
            "запас, а солнечное место даст скидку, но часть товара испортится."
        ),
        options=(
            DailyEventOption(
                choice="shade",
                title="Переложить товар в тень",
                detail="+2 единицы на самую пустую скоропортящуюся полку · плата 300 ₽ с кассы",
                fee=300,
            ),
            DailyEventOption(
                choice="sun",
                title="Оставить у входа со скидкой",
                detail="автопромо 5% на скоропортящееся и −10% запаса",
            ),
        ),
    ),
}
EVENT_CODES = tuple(EVENT_SPECS)
FIRST_EVENT_DAY = 5
PERISHABLE_CATEGORIES = ("Продукты", "Напитки", "Снеки")


def event_code_for_day(day: int) -> str | None:
    """Return the deterministic morning-event code for a day."""
    if day < FIRST_EVENT_DAY:
        return None
    return EVENT_CODES[(day + day // 3) % len(EVENT_CODES)]


def create_pending_locked(conn: sqlite3.Connection, day: int) -> DailyEventView | None:
    """Insert today's pending event inside the next-day transaction."""
    code = event_code_for_day(day)
    if code is None:
        return None
    spec = EVENT_SPECS[code]
    conn.execute(
        """
        INSERT OR IGNORE INTO daily_events (day, code, detail)
        VALUES (?, ?, ?)
        """,
        (day, code, spec.detail),
    )
    return load_daily_event_locked(conn, day)


def load_pending_daily_event(
    db_path: str | Path | None = None,
) -> DailyEventView | None:
    """Return the pending event for the current game day, if any."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        game = fetch_one(conn, "SELECT day FROM game WHERE id = 1")
        if game is None:
            raise DailyEventStateError("game row is missing")
        return load_daily_event_locked(conn, int(game["day"]), pending_only=True)


def load_daily_event_locked(
    conn: sqlite3.Connection,
    day: int,
    *,
    pending_only: bool = False,
) -> DailyEventView | None:
    """Read one daily event inside an existing connection."""
    if pending_only:
        row = fetch_one(
            conn,
            """
            SELECT * FROM daily_events
            WHERE day = ? AND status = 'pending'
            """,
            (day,),
        )
    else:
        row = fetch_one(conn, "SELECT * FROM daily_events WHERE day = ?", (day,))
    if row is None:
        return None
    spec = EVENT_SPECS.get(str(row["code"]))
    if spec is None:
        raise DailyEventStateError("daily event code is unsupported")
    game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
    cash = int(game["cash"]) if game is not None else 0
    options = tuple(
        replace(option, affordable=cash >= option.fee) for option in spec.options
    )
    return DailyEventView(
        day=int(row["day"]),
        code=spec.code,
        title=spec.title,
        detail=str(row["detail"]),
        status=str(row["status"]),
        choice=None if row["choice"] is None else str(row["choice"]),
        options=options,
    )


def resolve_daily_event(
    db_path: str | Path | None = None,
    *,
    choice: str,
) -> DailyEventAction:
    """Apply the chosen morning-event consequence in one transaction."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise DailyEventStateError("game row is missing")
        if str(game["outcome"]) != "active":
            raise DailyEventStateError(
                "Партия завершена. Утренние события больше недоступны."
            )
        if str(game["phase"]) != "morning":
            raise DailyEventStateError(
                "Событие можно выбрать только утром, до закрытия дня."
            )

        day = int(game["day"])
        event = load_daily_event_locked(conn, day, pending_only=True)
        if event is None:
            raise DailyEventStateError("На сегодня нет активного события.")
        option = next((item for item in event.options if item.choice == choice), None)
        if option is None:
            raise DailyEventInputError("Выберите один из двух предложенных вариантов.")

        cash_before = int(game["cash"])
        if option.fee > cash_before:
            raise DailyEventInputError(
                f"Не хватает денег: вариант «{option.title}» стоит "
                f"{format_money(option.fee)} ₽, а в кассе "
                f"{format_money(cash_before)} ₽. Выберите бесплатный вариант."
            )

        consequence, product_id = _apply_choice(conn, event.code, choice)
        cash_after = cash_before
        if option.fee:
            cash_after = cash_before - option.fee
            conn.execute(
                """
                INSERT INTO event_fees (day, code, choice, amount)
                VALUES (?, ?, ?, ?)
                """,
                (day, event.code, choice, option.fee),
            )
            conn.execute(
                "UPDATE game SET cash = ?, updated_at = datetime('now') "
                "WHERE id = 1",
                (cash_after,),
            )
            consequence += (
                f" Оплачено с кассы {format_money(option.fee)} ₽, "
                f"осталось {format_money(cash_after)} ₽."
            )
        detail = (
            f"{event.detail} Выбрано: {option.title}. "
            f"Последствие: {consequence}"
        )
        conn.execute(
            """
            UPDATE daily_events
            SET status = 'resolved', choice = ?, detail = ?,
                updated_at = datetime('now')
            WHERE day = ?
            """,
            (choice, detail, day),
        )
        cursor = conn.execute(
            """
            INSERT INTO events (day, kind, title, detail, product_id, amount)
            VALUES (?, 'event', ?, ?, ?, ?)
            """,
            (
                day,
                f"Событие дня: {event.title}",
                detail,
                product_id,
                -option.fee if option.fee else None,
            ),
        )
        return DailyEventAction(
            day=day,
            code=event.code,
            choice=choice,
            title=event.title,
            detail=detail,
            event_id=int(cursor.lastrowid),
            fee=option.fee,
            cash_after=cash_after,
        )


def _apply_choice(
    conn: sqlite3.Connection,
    code: str,
    choice: str,
) -> tuple[str, int | None]:
    if code == "supplier_delay":
        listing = _lowest_listing(conn)
        if listing is None:
            return "активных полок нет, запасы не изменились", None
        delta = 4 if choice == "neighbor" else -2
        new_stock = max(0, int(listing["stock_qty"]) + delta)
        actual_delta = new_stock - int(listing["stock_qty"])
        conn.execute(
            "UPDATE listings SET stock_qty = ? WHERE id = ?",
            (new_stock, int(listing["id"])),
        )
        return (
            f"«{listing['name']}»: остаток {int(listing['stock_qty'])} → "
            f"{new_stock} ({actual_delta:+} ед.)",
            int(listing["product_id"]),
        )

    if code == "street_fair":
        if choice != "stand":
            return "полки и промо не изменились", None
        cursor = conn.execute(
            """
            UPDATE listings
            SET promo_discount = 5, promo_source = 'auto'
            WHERE promo_discount = 0
              AND store_id IN (SELECT id FROM stores WHERE is_active = 1)
            """
        )
        return (
            f"автопромо 5% поставлено на {cursor.rowcount} полок без промо",
            None,
        )

    if code == "heat":
        if choice == "shade":
            listing = _lowest_listing(conn, perishable_only=True)
            if listing is None:
                return "скоропортящихся полок нет, запасы не изменились", None
            new_stock = int(listing["stock_qty"]) + 2
            conn.execute(
                "UPDATE listings SET stock_qty = ? WHERE id = ?",
                (new_stock, int(listing["id"])),
            )
            return (
                f"«{listing['name']}»: остаток {int(listing['stock_qty'])} → "
                f"{new_stock} (+2 ед.)",
                int(listing["product_id"]),
            )
        placeholders = ", ".join("?" for _ in PERISHABLE_CATEGORIES)
        rows = conn.execute(
            f"""
            SELECT l.id, l.stock_qty, p.name, p.id AS product_id
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            JOIN stores AS s ON s.id = l.store_id
            WHERE s.is_active = 1 AND p.is_active = 1
              AND p.category IN ({placeholders})
            """,
            PERISHABLE_CATEGORIES,
        ).fetchall()
        lost = 0
        for row in rows:
            stock = int(row["stock_qty"])
            loss = max(1, stock * 10 // 100) if stock > 0 else 0
            lost += loss
            conn.execute(
                """
                UPDATE listings
                SET stock_qty = stock_qty - ?,
                    promo_discount = CASE
                        WHEN promo_discount = 0 THEN 5 ELSE promo_discount END,
                    promo_source = CASE
                        WHEN promo_discount = 0 THEN 'auto' ELSE promo_source END
                WHERE id = ?
                """,
                (loss, int(row["id"])),
            )
        return (
            f"скоропортящийся запас уменьшен на {lost} ед., на полки без "
            "промо поставлено автопромо 5%",
            None,
        )

    raise DailyEventStateError("daily event code is unsupported")


def _lowest_listing(
    conn: sqlite3.Connection,
    *,
    perishable_only: bool = False,
) -> sqlite3.Row | None:
    category_filter = ""
    params: tuple[object, ...] = ()
    if perishable_only:
        placeholders = ", ".join("?" for _ in PERISHABLE_CATEGORIES)
        category_filter = f"AND p.category IN ({placeholders})"
        params = PERISHABLE_CATEGORIES
    return fetch_one(
        conn,
        f"""
        SELECT l.id, l.stock_qty, p.id AS product_id, p.name
        FROM listings AS l
        JOIN products AS p ON p.id = l.product_id
        JOIN stores AS s ON s.id = l.store_id
        WHERE s.is_active = 1 AND p.is_active = 1
        {category_filter}
        ORDER BY l.stock_qty ASC, p.cost ASC, l.id ASC
        LIMIT 1
        """,
        params,
    )
