"""Live buyers: one real customer at a time against the day snapshot."""

from __future__ import annotations

import math
import random
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.automation import ORDER_MIN_LEVEL
from app.domain.demand import apply_discount
from app.domain.simulation import ListingInput, simulate_day
from app.domain.truth import true_strengths
from app.formatting import format_money
from app.services.daily_events import load_daily_event_locked
from app.services.day import DayStateError, _load_listings
from app.services.ledger import live_demand_snapshot, live_served


class LiveDayError(RuntimeError):
    """Base class for live-buyer failures."""


class LiveDayStateError(LiveDayError):
    """The game is not in a state where a live buyer can arrive."""


class LiveDayInputError(LiveDayError):
    """The live buyer request cannot be applied right now."""


@dataclass(frozen=True)
class LiveLastSale:
    """Most recent live buyer shown in the live panel."""

    status: str
    store_name: str
    product_name: str
    sku: str
    unit: str
    price: int
    revenue: int
    lost_revenue: int
    auto_order_qty: int


@dataclass(frozen=True)
class LiveDayView:
    """Counters for the live-buyer panel."""

    day: int
    has_snapshot: bool
    forecast_total: int
    demand_total: int
    served_total: int
    sold_total: int
    lost_total: int
    revenue_total: int
    remaining_total: int
    last: LiveLastSale | None


@dataclass(frozen=True)
class LiveBuyerResult:
    """One resolved live buyer and its real money/stock effect."""

    day: int
    status: str
    store_name: str
    product_name: str
    sku: str
    unit: str
    price: int
    revenue: int
    lost_revenue: int
    stock_after: int
    cash_after: int
    auto_order_qty: int
    served_total: int
    sold_total: int
    lost_total: int
    remaining_total: int
    detail: str


def load_live_day(db_path: str | Path | None = None) -> LiveDayView:
    """Read today's live-buyer counters."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        game = fetch_one(conn, "SELECT day FROM game WHERE id = 1")
        if game is None:
            raise LiveDayStateError("game row is missing")
        return load_live_day_locked(conn, int(game["day"]))


def load_live_day_locked(conn: sqlite3.Connection, day: int) -> LiveDayView:
    """Read live counters inside an existing connection."""
    snapshot = live_demand_snapshot(conn, day)
    served_map = live_served(conn, day)
    sold_total = sum(values[0] for values in served_map.values())
    lost_total = sum(values[1] for values in served_map.values())
    revenue_total = sum(values[2] for values in served_map.values())
    served_total = sold_total + lost_total
    demand_total = sum(values[1] for values in snapshot.values())
    last_row = fetch_one(
        conn,
        """
        SELECT ls.status, ls.price, ls.revenue, ls.lost_revenue,
               ls.auto_order_qty, s.name AS store_name, p.name AS product_name,
               p.sku, p.unit
        FROM live_sales AS ls
        JOIN stores AS s ON s.id = ls.store_id
        JOIN products AS p ON p.id = ls.product_id
        WHERE ls.day = ?
        ORDER BY ls.id DESC
        LIMIT 1
        """,
        (day,),
    )
    last = None
    if last_row is not None:
        last = LiveLastSale(
            status=str(last_row["status"]),
            store_name=str(last_row["store_name"]),
            product_name=str(last_row["product_name"]),
            sku=str(last_row["sku"]),
            unit=str(last_row["unit"]),
            price=int(last_row["price"]),
            revenue=int(last_row["revenue"]),
            lost_revenue=int(last_row["lost_revenue"]),
            auto_order_qty=int(last_row["auto_order_qty"]),
        )
    return LiveDayView(
        day=day,
        has_snapshot=bool(snapshot),
        forecast_total=sum(values[0] for values in snapshot.values()),
        demand_total=demand_total,
        served_total=served_total,
        sold_total=sold_total,
        lost_total=lost_total,
        revenue_total=revenue_total,
        remaining_total=max(0, demand_total - served_total) if snapshot else 0,
        last=last,
    )


def arrive_buyer(db_path: str | Path | None = None) -> LiveBuyerResult:
    """Serve one buyer from today's demand snapshot in one transaction."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise LiveDayStateError("game row is missing")
        if str(game["outcome"]) != "active":
            raise LiveDayStateError(
                "Партия завершена. Начните новую партию, чтобы принимать покупателей."
            )
        if str(game["phase"]) != "morning":
            raise LiveDayStateError(
                "Покупатели приходят только утром, до закрытия дня."
            )
        day = int(game["day"])
        day_row = fetch_one(
            conn,
            "SELECT * FROM days WHERE day = ? AND status = 'open'",
            (day,),
        )
        if day_row is None:
            raise LiveDayStateError("Открытый день не найден. Обновите страницу.")
        if load_daily_event_locked(conn, day, pending_only=True) is not None:
            raise LiveDayInputError(
                "Сначала выберите вариант утреннего события на дашборде."
            )

        try:
            listings = _load_listings(conn)
        except DayStateError as exc:
            raise LiveDayStateError(
                "Состояние дня изменилось. Обновите страницу и попробуйте снова."
            ) from exc

        snapshot = live_demand_snapshot(conn, day)
        if not snapshot:
            hidden = {
                listing.category: true_strengths(listing.category)
                for listing in listings
            }
            simulation = simulate_day(
                listings,
                day=day,
                season_factor=float(day_row["season_factor"]),
                hidden_strengths=hidden,
            )
            for line in simulation.lines:
                conn.execute(
                    """
                    INSERT INTO live_demand
                        (day, store_id, product_id, forecast_units, demand_units)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        day,
                        line.listing.store_id,
                        line.listing.product_id,
                        line.forecast_units,
                        line.demand_units,
                    ),
                )
            snapshot = live_demand_snapshot(conn, day)

        served_map = live_served(conn, day)
        served_total = sum(values[0] + values[1] for values in served_map.values())
        remaining_by_key: dict[tuple[int, int], int] = {}
        for listing in listings:
            key = (listing.store_id, listing.product_id)
            demand = snapshot.get(key, (0, 0))[1]
            served = served_map.get(key, (0, 0, 0))
            remaining = demand - served[0] - served[1]
            if remaining > 0:
                remaining_by_key[key] = remaining

        cash = int(game["cash"])
        if not remaining_by_key:
            return LiveBuyerResult(
                day=day,
                status="exhausted",
                store_name="",
                product_name="",
                sku="",
                unit="",
                price=0,
                revenue=0,
                lost_revenue=0,
                stock_after=0,
                cash_after=cash,
                auto_order_qty=0,
                served_total=served_total,
                sold_total=sum(values[0] for values in served_map.values()),
                lost_total=sum(values[1] for values in served_map.values()),
                remaining_total=0,
                detail="Покупатели дня закончились. Закройте день, чтобы подвести итог.",
            )

        rng = random.Random(day * 1_000_003 + served_total + 1)
        candidates = [
            listing
            for listing in listings
            if (listing.store_id, listing.product_id) in remaining_by_key
        ]
        weights = [
            remaining_by_key[(listing.store_id, listing.product_id)]
            for listing in candidates
        ]
        chosen: ListingInput = rng.choices(candidates, weights=weights, k=1)[0]
        store_name = _store_name(conn, chosen.store_id)
        effective_price = apply_discount(chosen.price, chosen.promo_discount)
        stock = int(chosen.stock_qty)
        rent = _active_rent(conn)
        auto_qty = 0
        auto_cost = 0

        if (
            stock <= 0
            and int(game["auto_order_enabled"]) == 1
            and int(game["level"]) >= ORDER_MIN_LEVEL
            and chosen.cost > 0
            and _live_order_scope_matches(game, chosen)
        ):
            forecast_units = snapshot[(chosen.store_id, chosen.product_id)][0]
            desired = math.ceil(
                forecast_units * float(game["auto_order_target_days"])
            )
            reserve = (
                int(game["auto_cash_reserve"])
                if "auto_cash_reserve" in game.keys()
                and game["auto_cash_reserve"] is not None
                else 0
            )
            budget = max(0, cash - rent - reserve)
            auto_qty = min(max(0, desired - stock), budget // int(chosen.cost))
            if auto_qty > 0:
                auto_cost = auto_qty * int(chosen.cost)
                stock += auto_qty
                cash -= auto_cost
                conn.execute(
                    "UPDATE listings SET stock_qty = ? WHERE store_id = ? AND product_id = ?",
                    (stock, chosen.store_id, chosen.product_id),
                )
                conn.execute(
                    """
                    INSERT INTO purchases
                        (day, store_id, product_id, qty, unit_cost, total_cost, source)
                    VALUES (?, ?, ?, ?, ?, ?, 'auto')
                    """,
                    (
                        day,
                        chosen.store_id,
                        chosen.product_id,
                        auto_qty,
                        int(chosen.cost),
                        auto_cost,
                    ),
                )
                conn.execute(
                    "UPDATE days SET purchases_cost = purchases_cost + ? WHERE day = ?",
                    (auto_cost, day),
                )
                conn.execute(
                    "UPDATE game SET cash = ?, updated_at = datetime('now') WHERE id = 1",
                    (cash,),
                )
                conn.execute(
                    """
                    INSERT INTO events
                        (day, store_id, kind, title, detail, product_id, amount)
                    VALUES (?, ?, 'purchase', ?, ?, ?, ?)
                    """,
                    (
                        day,
                        chosen.store_id,
                        f"Автозаказ: {chosen.name}",
                        (
                            f"{store_name}: живой покупатель нашёл пустую полку. "
                            f"Автоматизация докупила {auto_qty} {chosen.unit} "
                            f"по {format_money(int(chosen.cost))} ₽ = "
                            f"{format_money(auto_cost)} ₽."
                        ),
                        chosen.product_id,
                        -auto_cost,
                    ),
                )

        if stock > 0:
            stock -= 1
            cash += effective_price
            conn.execute(
                "UPDATE listings SET stock_qty = ? WHERE store_id = ? AND product_id = ?",
                (stock, chosen.store_id, chosen.product_id),
            )
            conn.execute(
                "UPDATE game SET cash = ?, updated_at = datetime('now') WHERE id = 1",
                (cash,),
            )
            conn.execute(
                """
                INSERT INTO live_sales
                    (day, store_id, product_id, status, price, revenue,
                     lost_revenue, auto_order_qty)
                VALUES (?, ?, ?, 'sold', ?, ?, 0, ?)
                """,
                (
                    day,
                    chosen.store_id,
                    chosen.product_id,
                    effective_price,
                    effective_price,
                    auto_qty,
                ),
            )
            auto_note = (
                f" Сначала автоматизация докупила {auto_qty} {chosen.unit}."
                if auto_qty
                else ""
            )
            detail = (
                f"{store_name}: куплено 1 {chosen.unit} за "
                f"{format_money(effective_price)} ₽. Остаток: {stock}. "
                f"Касса: {format_money(cash)} ₽.{auto_note}"
            )
            conn.execute(
                """
                INSERT INTO events
                    (day, store_id, kind, title, detail, product_id, amount)
                VALUES (?, ?, 'sale', ?, ?, ?, ?)
                """,
                (
                    day,
                    chosen.store_id,
                    f"Продажа: {chosen.name}",
                    detail,
                    chosen.product_id,
                    effective_price,
                ),
            )
            status = "sold"
            revenue = effective_price
            lost_revenue = 0
        else:
            conn.execute(
                """
                INSERT INTO live_sales
                    (day, store_id, product_id, status, price, revenue,
                     lost_revenue, auto_order_qty)
                VALUES (?, ?, ?, 'lost', ?, 0, ?, ?)
                """,
                (
                    day,
                    chosen.store_id,
                    chosen.product_id,
                    effective_price,
                    effective_price,
                    auto_qty,
                ),
            )
            detail = (
                f"{store_name}: покупатель ушёл без покупки. Остаток: 0, "
                f"цена {format_money(effective_price)} ₽, упущено "
                f"{format_money(effective_price)} ₽."
            )
            conn.execute(
                """
                INSERT INTO events
                    (day, store_id, kind, title, detail, product_id, amount)
                VALUES (?, ?, 'sale', ?, ?, ?, NULL)
                """,
                (
                    day,
                    chosen.store_id,
                    f"Нет в наличии: {chosen.name}",
                    detail,
                    chosen.product_id,
                ),
            )
            status = "lost"
            revenue = 0
            lost_revenue = effective_price

        updated = load_live_day_locked(conn, day)
        return LiveBuyerResult(
            day=day,
            status=status,
            store_name=store_name,
            product_name=chosen.name,
            sku=chosen.sku,
            unit=chosen.unit,
            price=effective_price,
            revenue=revenue,
            lost_revenue=lost_revenue,
            stock_after=stock,
            cash_after=cash,
            auto_order_qty=auto_qty,
            served_total=updated.served_total,
            sold_total=updated.sold_total,
            lost_total=updated.lost_total,
            remaining_total=updated.remaining_total,
            detail=detail,
        )


def _live_order_scope_matches(game: sqlite3.Row, chosen: ListingInput) -> bool:
    """Check the live auto-supply against the configured order scope."""
    keys = set(game.keys())

    def optional(name: str) -> int | None:
        if name not in keys or game[name] is None:
            return None
        return int(game[name])

    store_id = optional("auto_order_store_id")
    product_id = optional("auto_order_product_id")
    if store_id is not None and chosen.store_id != store_id:
        return False
    return product_id is None or chosen.product_id == product_id


def _store_name(conn: sqlite3.Connection, store_id: int) -> str:
    row = fetch_one(conn, "SELECT name FROM stores WHERE id = ?", (store_id,))
    return str(row["name"]) if row is not None else f"Точка {store_id}"


def _active_rent(conn: sqlite3.Connection) -> int:
    rows = fetch_all(
        conn,
        "SELECT rent_per_day FROM stores WHERE is_active = 1",
    )
    return sum(int(row["rent_per_day"]) for row in rows)
