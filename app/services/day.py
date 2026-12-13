"""Close the current game day in one SQLite transaction."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.adaptation import format_reason, format_title
from app.domain.demand import FACTORS
from app.domain.simulation import DaySimulation, ListingInput, simulate_day
from app.domain.truth import true_strengths
from app.services.daily_events import load_daily_event_locked
from app.services.goal import evaluate_goal_locked
from app.services.ledger import (
    event_fees_for_day,
    investments_for_day,
    live_demand_snapshot,
    live_served,
)
from app.services.owner import withdrawn_for_day


class DayError(RuntimeError):
    """Base class for day-transaction failures."""


class DayStateError(DayError):
    """The database is not in a state where the day can be closed."""


class DayBalanceError(DayError):
    """The simulated day would end with negative cash."""


@dataclass(frozen=True)
class DayLine:
    """One persisted sale line for the evening report."""

    store_id: int
    product_id: int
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
class DayReport:
    """Evening report for one closed day."""

    day: int
    season_factor: float
    season_label: str
    status: str
    start_cash: int
    purchases_cost: int
    withdrawn: int
    revenue: int
    cogs: int
    rent: int
    gross_profit: int
    net_profit: int
    forecast_units: int
    demand_units: int
    sold_units: int
    lost_units: int
    lost_revenue: int
    end_cash: int
    lines: tuple[DayLine, ...]
    investments: int = 0
    event_fees: int = 0


def close_day(db_path: str | Path | None = None) -> DayReport:
    """Simulate and close the open day, returning its report.

    The whole operation runs under ``BEGIN IMMEDIATE`` so two requests cannot
    sell the same stock twice. Any error rolls back sales, stock, cash, and
    weight changes together.
    """
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game, day_row, stores = _load_open_day(conn)
        listings = _load_listings(conn)
        day = int(day_row["day"])
        season_factor = float(day_row["season_factor"])

        live_snapshot = live_demand_snapshot(conn, day)
        served = live_served(conn, day)
        hidden = {
            listing.category: true_strengths(listing.category)
            for listing in listings
        }
        simulation = simulate_day(
            listings,
            day=day,
            season_factor=season_factor,
            hidden_strengths=hidden,
            demand_snapshot=live_snapshot or None,
            already_served=served or None,
        )

        purchases_cost = _purchases_cost(conn, day)
        withdrawn = withdrawn_for_day(conn, day)
        investments = investments_for_day(conn, day)
        event_fees = event_fees_for_day(conn, day)
        live_revenue = sum(values[2] for values in served.values())
        if str(game["outcome"]) != "active":
            raise DayStateError(
                "Партия завершена. Начните новую партию, чтобы играть дальше."
            )
        if load_daily_event_locked(conn, day, pending_only=True) is not None:
            raise DayStateError(
                "Сначала выберите вариант утреннего события на дашборде."
            )
        rent = sum(int(store["rent_per_day"]) for store in stores)
        start_cash = int(day_row["start_cash"])
        game_cash = int(game["cash"])
        expected_cash = (
            start_cash
            - purchases_cost
            - investments
            - event_fees
            - withdrawn
            + live_revenue
        )
        if game_cash != expected_cash:
            raise DayStateError(
                f"cash mismatch before day {day}: game has {game_cash}, "
                f"start cash minus purchases and withdrawals is {expected_cash}"
            )

        end_cash = game_cash + (simulation.totals.revenue - live_revenue) - rent
        if end_cash < 0:
            raise DayBalanceError(
                f"day {day} would end with negative cash: {end_cash}"
            )

        _write_sales(conn, day, simulation, served=served)
        _write_weights(conn, day, simulation)
        _write_day(conn, day, simulation, purchases_cost, rent, end_cash)
        _write_game(conn, end_cash)
        _write_events(conn, day, simulation, rent, served=served)
        evaluate_goal_locked(conn, at_close=True)

        return _build_report(
            day_row,
            simulation,
            purchases_cost=purchases_cost,
            withdrawn=withdrawn,
            investments=investments,
            event_fees=event_fees,
            rent=rent,
            end_cash=end_cash,
        )


def get_day_report(
    day: int,
    db_path: str | Path | None = None,
) -> DayReport | None:
    """Load a persisted day report, or return ``None`` when it is missing."""
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
        if day_row is None:
            return None

        rows = fetch_all(
            conn,
            """
            SELECT
                s.store_id,
                s.product_id,
                p.sku,
                p.name,
                p.unit,
                s.price,
                s.forecast_units,
                s.demand_units,
                s.sold_units,
                s.lost_units,
                s.revenue,
                s.cogs,
                s.gross_profit
            FROM sales AS s
            JOIN products AS p ON p.id = s.product_id
            WHERE s.day = ?
            ORDER BY s.store_id, s.product_id
            """,
            (day,),
        )
        lines = tuple(
            DayLine(
                store_id=int(row["store_id"]),
                product_id=int(row["product_id"]),
                sku=str(row["sku"]),
                name=str(row["name"]),
                unit=str(row["unit"]),
                price=int(row["price"]),
                forecast_units=int(row["forecast_units"]),
                demand_units=int(row["demand_units"]),
                sold_units=int(row["sold_units"]),
                lost_units=int(row["lost_units"]),
                revenue=int(row["revenue"]),
                cogs=int(row["cogs"]),
                gross_profit=int(row["gross_profit"]),
            )
            for row in rows
        )

        return DayReport(
            day=int(day_row["day"]),
            season_factor=float(day_row["season_factor"]),
            season_label=str(day_row["season_label"]),
            status=str(day_row["status"]),
            start_cash=int(day_row["start_cash"]),
            purchases_cost=int(day_row["purchases_cost"]),
            withdrawn=withdrawn_for_day(conn, day),
            revenue=int(day_row["revenue"]),
            cogs=int(day_row["cogs"]),
            rent=int(day_row["rent"]),
            gross_profit=int(day_row["gross_profit"]),
            net_profit=int(day_row["net_profit"]),
            forecast_units=int(day_row["forecast_units"]),
            demand_units=int(day_row["demand_units"]),
            sold_units=int(day_row["sold_units"]),
            lost_units=int(day_row["lost_units"]),
            lost_revenue=int(day_row["lost_revenue"]),
            end_cash=int(day_row["end_cash"]),
            lines=lines,
            investments=investments_for_day(conn, day),
            event_fees=event_fees_for_day(conn, day),
        )


def _load_open_day(
    conn: sqlite3.Connection,
) -> tuple[sqlite3.Row, sqlite3.Row, list[sqlite3.Row]]:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise DayStateError("game row is missing")
    if str(game["phase"]) != "morning":
        raise DayStateError("day is already closed")

    day_row = fetch_one(conn, "SELECT * FROM days WHERE status = 'open'")
    if day_row is None:
        raise DayStateError("no open day")

    day = int(day_row["day"])
    if int(game["day"]) != day:
        raise DayStateError("open day does not match game day")

    history = fetch_one(
        conn,
        "SELECT COUNT(*) AS n, MIN(day) AS first_day, MAX(day) AS last_day FROM days",
    )
    if (
        history is None
        or int(history["n"]) != day
        or int(history["first_day"]) != 1
        or int(history["last_day"]) != day
    ):
        raise DayStateError("day history has gaps")

    stores = fetch_all(
        conn,
        "SELECT * FROM stores WHERE is_active = 1 ORDER BY id",
    )
    if not stores:
        raise DayStateError("no active stores")

    return game, day_row, stores


def _load_listings(conn: sqlite3.Connection) -> list[ListingInput]:
    rows = fetch_all(
        conn,
        """
        SELECT
            l.store_id,
            l.product_id,
            l.price,
            l.promo_discount,
            l.stock_qty,
            p.sku,
            p.name,
            p.category,
            p.unit,
            p.cost,
            p.ref_price,
            p.base_demand,
            p.elasticity,
            s.traffic
        FROM listings AS l
        JOIN products AS p ON p.id = l.product_id
        JOIN stores AS s ON s.id = l.store_id
        WHERE s.is_active = 1 AND p.is_active = 1
        ORDER BY l.store_id, p.id
        """,
    )
    if not rows:
        raise DayStateError("no active listings")

    product_ids = sorted({int(row["product_id"]) for row in rows})
    placeholders = ", ".join("?" for _ in product_ids)
    weight_rows = fetch_all(
        conn,
        f"SELECT product_id, factor, value FROM weights "
        f"WHERE product_id IN ({placeholders})",
        product_ids,
    )
    weights: dict[int, dict[str, float]] = {product_id: {} for product_id in product_ids}
    for row in weight_rows:
        product_id = int(row["product_id"])
        weights[product_id][str(row["factor"])] = float(row["value"])

    for product_id, values in weights.items():
        missing = set(FACTORS) - set(values)
        if missing:
            raise DayStateError(
                f"product {product_id} is missing weights: {sorted(missing)}"
            )

    return [
        ListingInput(
            store_id=int(row["store_id"]),
            product_id=int(row["product_id"]),
            sku=str(row["sku"]),
            name=str(row["name"]),
            category=str(row["category"]),
            unit=str(row["unit"]),
            price=int(row["price"]),
            promo_discount=int(row["promo_discount"]),
            stock_qty=int(row["stock_qty"]),
            cost=int(row["cost"]),
            ref_price=int(row["ref_price"]),
            base_demand=float(row["base_demand"]),
            elasticity=float(row["elasticity"]),
            traffic=float(row["traffic"]),
            weights=weights[int(row["product_id"])],
        )
        for row in rows
    ]


def _purchases_cost(conn: sqlite3.Connection, day: int) -> int:
    row = fetch_one(
        conn,
        "SELECT COALESCE(SUM(total_cost), 0) AS total FROM purchases WHERE day = ?",
        (day,),
    )
    return 0 if row is None else int(row["total"])


def _write_sales(
    conn: sqlite3.Connection,
    day: int,
    simulation: DaySimulation,
    *,
    served: dict[tuple[int, int], tuple[int, int, int]] | None = None,
) -> None:
    served = served or {}
    for line in simulation.lines:
        served_sold = served.get(
            (line.listing.store_id, line.listing.product_id),
            (0, 0, 0),
        )[0]
        remaining_sold = line.sold_units - served_sold
        cursor = conn.execute(
            """
            UPDATE listings SET stock_qty = stock_qty - ?
            WHERE store_id = ? AND product_id = ? AND stock_qty >= ?
            """,
            (
                remaining_sold,
                line.listing.store_id,
                line.listing.product_id,
                remaining_sold,
            ),
        )
        if cursor.rowcount != 1:
            raise DayStateError(
                f"listing {line.listing.store_id}:{line.listing.product_id} changed"
            )

        conn.execute(
            """
            INSERT INTO sales
                (day, store_id, product_id, price, forecast_units, demand_units,
                 sold_units, lost_units, revenue, cogs, gross_profit)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                day,
                line.listing.store_id,
                line.listing.product_id,
                line.effective_price,
                line.forecast_units,
                line.demand_units,
                line.sold_units,
                line.lost_units,
                line.revenue,
                line.cogs,
                line.gross_profit,
            ),
        )


def _write_weights(conn: sqlite3.Connection, day: int, simulation: DaySimulation) -> None:
    for product in simulation.products:
        for update in product.updates:
            cursor = conn.execute(
                "UPDATE weights SET value = ?, updated_day = ? "
                "WHERE product_id = ? AND factor = ?",
                (update.new_value, day, product.product_id, update.factor),
            )
            if cursor.rowcount != 1:
                raise DayStateError(
                    f"weight {product.product_id}:{update.factor} is missing"
                )

            conn.execute(
                """
                INSERT INTO events
                    (day, kind, title, detail, product_id, factor,
                     old_value, new_value)
                VALUES (?, 'weight', ?, ?, ?, ?, ?, ?)
                """,
                (
                    day,
                    format_title(update),
                    format_reason(
                        update,
                        day=day,
                        product_name=product.name,
                        unit=product.unit,
                        actual_units=product.demand_units,
                        forecast_units=product.forecast_units,
                    ),
                    product.product_id,
                    update.factor,
                    update.old_value,
                    update.new_value,
                ),
            )


def _write_day(
    conn: sqlite3.Connection,
    day: int,
    simulation: DaySimulation,
    purchases_cost: int,
    rent: int,
    end_cash: int,
) -> None:
    totals = simulation.totals
    net_profit = totals.gross_profit - rent
    cursor = conn.execute(
        """
        UPDATE days SET
            status = 'closed',
            purchases_cost = ?,
            revenue = ?,
            cogs = ?,
            rent = ?,
            gross_profit = ?,
            net_profit = ?,
            forecast_units = ?,
            demand_units = ?,
            sold_units = ?,
            lost_units = ?,
            lost_revenue = ?,
            end_cash = ?,
            closed_at = datetime('now')
        WHERE day = ? AND status = 'open'
        """,
        (
            purchases_cost,
            totals.revenue,
            totals.cogs,
            rent,
            totals.gross_profit,
            net_profit,
            totals.forecast_units,
            totals.demand_units,
            totals.sold_units,
            totals.lost_units,
            totals.lost_revenue,
            end_cash,
            day,
        ),
    )
    if cursor.rowcount != 1:
        raise DayStateError(f"day {day} is no longer open")


def _write_game(conn: sqlite3.Connection, end_cash: int) -> None:
    conn.execute(
        "UPDATE game SET phase = 'evening', cash = ?, "
        "updated_at = datetime('now') WHERE id = 1",
        (end_cash,),
    )


def _write_events(
    conn: sqlite3.Connection,
    day: int,
    simulation: DaySimulation,
    rent: int,
    *,
    served: dict[tuple[int, int], tuple[int, int, int]] | None = None,
) -> None:
    totals = simulation.totals
    net_profit = totals.gross_profit - rent
    served = served or {}
    for line in simulation.lines:
        served_sold, served_lost, served_revenue = served.get(
            (line.listing.store_id, line.listing.product_id),
            (0, 0, 0),
        )
        remaining_demand = line.demand_units - served_sold - served_lost
        if remaining_demand <= 0:
            continue
        remaining_sold = line.sold_units - served_sold
        remaining_lost = remaining_demand - remaining_sold
        remaining_revenue = line.revenue - served_revenue
        _insert_event(
            conn,
            day=day,
            kind="sale",
            title=f"Продажа: {line.listing.name}",
            detail=(
                f"Продано {remaining_sold} из спроса {remaining_demand} · "
                f"упущено {remaining_lost} · цена {line.effective_price} ₽ · "
                f"сумма {remaining_revenue} ₽"
            ),
            store_id=line.listing.store_id,
            product_id=line.listing.product_id,
            amount=remaining_revenue,
        )
    _insert_event(
        conn,
        day=day,
        kind="day",
        title=f"День {day} закрыт",
        detail=(
            f"Выручка {totals.revenue} ₽ · валовая маржа "
            f"{totals.gross_profit} ₽ · упущено {totals.lost_units} ед."
        ),
        amount=net_profit,
    )

    lost_lines = [line for line in simulation.lines if line.lost_units > 0]
    if lost_lines:
        lost_parts = ", ".join(
            f"{line.listing.name} — {line.lost_units} {line.listing.unit}"
            for line in lost_lines
        )
        _insert_event(
            conn,
            day=day,
            kind="system",
            title="Упущенные продажи",
            detail=(
                f"Спрос превысил остаток: {lost_parts}. "
                f"Потерянная выручка: {totals.lost_revenue} ₽."
            ),
            amount=-totals.lost_revenue,
        )


def _insert_event(
    conn: sqlite3.Connection,
    *,
    day: int,
    kind: str,
    title: str,
    detail: str,
    store_id: int | None = None,
    product_id: int | None = None,
    amount: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO events (day, store_id, kind, title, detail, product_id, amount)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (day, store_id, kind, title, detail, product_id, amount),
    )


def _build_report(
    day_row: sqlite3.Row,
    simulation: DaySimulation,
    *,
    purchases_cost: int,
    withdrawn: int,
    investments: int,
    event_fees: int = 0,
    rent: int = 0,
    end_cash: int,
) -> DayReport:
    totals = simulation.totals
    return DayReport(
        day=int(day_row["day"]),
        season_factor=float(day_row["season_factor"]),
        season_label=str(day_row["season_label"]),
        status="closed",
        start_cash=int(day_row["start_cash"]),
        purchases_cost=purchases_cost,
        withdrawn=withdrawn,
        revenue=totals.revenue,
        cogs=totals.cogs,
        rent=rent,
        gross_profit=totals.gross_profit,
        net_profit=totals.gross_profit - rent,
        forecast_units=totals.forecast_units,
        demand_units=totals.demand_units,
        sold_units=totals.sold_units,
        lost_units=totals.lost_units,
        lost_revenue=totals.lost_revenue,
        end_cash=end_cash,
        lines=tuple(
            DayLine(
                store_id=line.listing.store_id,
                product_id=line.listing.product_id,
                sku=line.listing.sku,
                name=line.listing.name,
                unit=line.listing.unit,
                price=line.effective_price,
                forecast_units=line.forecast_units,
                demand_units=line.demand_units,
                sold_units=line.sold_units,
                lost_units=line.lost_units,
                revenue=line.revenue,
                cogs=line.cogs,
                gross_profit=line.gross_profit,
            )
            for line in simulation.lines
        ),
        investments=investments,
        event_fees=event_fees,
    )
