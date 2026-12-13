"""Acceptance checklist derived from the actual SQLite state."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_one, resolve_db_path


@dataclass(frozen=True)
class AcceptanceItem:
    """One specification scenario with its live status."""

    id: str
    title: str
    detail: str
    done: bool
    href: str


@dataclass(frozen=True)
class AcceptanceView:
    """Checklist summary for the dashboard drawer."""

    items: tuple[AcceptanceItem, ...]

    @property
    def done_count(self) -> int:
        return sum(1 for item in self.items if item.done)

    @property
    def total(self) -> int:
        return len(self.items)


def load_acceptance(db_path: str | Path | None = None) -> AcceptanceView:
    """Build the checklist from ledger rows, events, and game state."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        return load_acceptance_locked(conn)


def load_acceptance_locked(conn: sqlite3.Connection) -> AcceptanceView:
    """Build the checklist inside an existing connection."""
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        return AcceptanceView(items=())

    manual_purchases = _count(
        conn,
        "SELECT COUNT(*) AS n FROM purchases WHERE source IN ('manual', 'auto')",
    )
    sold_units = _count(
        conn,
        "SELECT COALESCE(SUM(sold_units), 0) AS n FROM sales",
    )
    live_sold = _count(
        conn,
        "SELECT COUNT(*) AS n FROM live_sales WHERE status = 'sold'",
    )
    live_total = _count(conn, "SELECT COUNT(*) AS n FROM live_sales")
    closed_days = _count(
        conn,
        "SELECT COUNT(*) AS n FROM days WHERE status = 'closed'",
    )
    reconciles = _reconciles(conn) if closed_days else False
    auto_purchases = _count(
        conn,
        "SELECT COUNT(*) AS n FROM purchases WHERE source = 'auto'",
    )
    auto_promos = _count(
        conn,
        """
        SELECT COUNT(*) AS n FROM listings
        WHERE promo_source = 'auto' AND promo_discount > 0
        """,
    ) + _count(
        conn,
        "SELECT COUNT(*) AS n FROM events WHERE title LIKE 'Автопромо%'",
    )
    events_total = _count(conn, "SELECT COUNT(*) AS n FROM events")
    changed_weights = _count(
        conn,
        "SELECT COUNT(*) AS n FROM weights WHERE ABS(value - 1.0) >= 0.0005",
    )
    model_resets = _count(
        conn,
        "SELECT COUNT(*) AS n FROM events WHERE kind = 'weight' "
        "AND title LIKE 'Сброс веса%'",
    )
    resolved_events = _count(
        conn,
        "SELECT COUNT(*) AS n FROM daily_events WHERE status = 'resolved'",
    )
    level = int(game["level"])
    outcome = str(game["outcome"])

    items = (
        AcceptanceItem(
            id="purchase",
            title="Закупка принята",
            detail=f"Строк закупок: {manual_purchases}",
            done=manual_purchases > 0,
            href="/manage",
        ),
        AcceptanceItem(
            id="sale",
            title="Продажа проведена",
            detail=f"Продано единиц по продажам: {sold_units + live_sold}",
            done=(sold_units + live_sold) > 0,
            href="/journal?kind=sale",
        ),
        AcceptanceItem(
            id="live_buyer",
            title="Живой покупатель обслужен",
            detail=f"Живых покупателей: {live_total}",
            done=live_total > 0,
            href="/#live-panel",
        ),
        AcceptanceItem(
            id="reconciled",
            title="Остаток и деньги сверены",
            detail=(
                f"Закрытых дней: {closed_days}; сверка сходится"
                if reconciles
                else "Нужен хотя бы один закрытый день без расхождений"
            ),
            done=reconciles,
            href="/journal",
        ),
        AcceptanceItem(
            id="automation_on",
            title="Автоматизация включена",
            detail=(
                "Включено правил: "
                f"{int(game['auto_order_enabled']) + int(game['auto_promo_enabled'])} из 2"
            ),
            done=bool(int(game["auto_order_enabled"]) or int(game["auto_promo_enabled"])),
            href="/automation",
        ),
        AcceptanceItem(
            id="automation_worked",
            title="Автоматизация сработала",
            detail=f"Автозаказов: {auto_purchases}; автопромо: {auto_promos}",
            done=(auto_purchases + auto_promos) > 0,
            href="/automation",
        ),
        AcceptanceItem(
            id="big_stream",
            title="Большой поток создан",
            detail=f"Событий в журнале: {events_total} (нужно от 100)",
            done=events_total >= 100,
            href="/demo/history",
        ),
        AcceptanceItem(
            id="shop",
            title="Магазин открыт",
            detail=f"Текущий уровень: {level} из 3",
            done=level >= 2,
            href="/",
        ),
        AcceptanceItem(
            id="network",
            title="Сеть построена",
            detail="Вторая точка оплачена и открыта" if level >= 3 else "Нужен уровень 3",
            done=level >= 3,
            href="/",
        ),
        AcceptanceItem(
            id="adaptation",
            title="Адаптация изменила веса",
            detail=f"Весов отличается от 1,000: {changed_weights}",
            done=changed_weights > 0,
            href="/model",
        ),
        AcceptanceItem(
            id="model_reset",
            title="Модель сброшена хотя бы раз",
            detail=f"Событий сброса веса: {model_resets}",
            done=model_resets > 0,
            href="/model",
        ),
        AcceptanceItem(
            id="daily_event",
            title="Утреннее событие выбрано",
            detail=f"Разрешённых событий: {resolved_events}",
            done=resolved_events > 0,
            href="/",
        ),
        AcceptanceItem(
            id="goal",
            title="Цель партии достигнута",
            detail=(
                "Победа зафиксирована"
                if outcome == "won"
                else "Сеть и 100 000 ₽ к вечеру дня 26"
            ),
            done=outcome == "won",
            href="/",
        ),
    )
    return AcceptanceView(items=items)


def _count(conn: sqlite3.Connection, sql: str) -> int:
    row = fetch_one(conn, sql)
    return 0 if row is None else int(row["n"])


def _reconciles(conn: sqlite3.Connection) -> bool:
    """Check every closed day against ledger rows without journal events."""
    rows = conn.execute(
        """
        SELECT d.day, d.start_cash, d.end_cash, d.rent,
               d.purchases_cost, d.revenue,
               COALESCE((SELECT SUM(total_cost) FROM purchases WHERE day = d.day), 0)
                   AS ledger_purchases,
               COALESCE((SELECT SUM(amount) FROM store_investments WHERE day = d.day), 0)
                   AS ledger_investments,
               COALESCE((SELECT SUM(amount) FROM owner_withdrawals WHERE day = d.day), 0)
                   AS ledger_withdrawn,
               COALESCE((SELECT SUM(amount) FROM event_fees WHERE day = d.day), 0)
                   AS ledger_event_fees,
               COALESCE((SELECT SUM(revenue) FROM sales WHERE day = d.day), 0)
                   AS ledger_revenue
        FROM days AS d
        WHERE d.status = 'closed'
        ORDER BY d.day
        """
    ).fetchall()
    for row in rows:
        if int(row["purchases_cost"]) != int(row["ledger_purchases"]):
            return False
        if int(row["revenue"]) != int(row["ledger_revenue"]):
            return False
        difference = (
            int(row["start_cash"])
            - int(row["ledger_purchases"])
            - int(row["ledger_investments"])
            - int(row["ledger_event_fees"])
            - int(row["ledger_withdrawn"])
            + int(row["ledger_revenue"])
            - int(row["rent"])
            - int(row["end_cash"])
        )
        if difference != 0:
            return False
    return True
