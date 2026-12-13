"""Generate the three-day demo prologue and current morning state."""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path

from app.db import (
    connection,
    execute_script,
    fetch_all,
    fetch_one,
    init_db,
    resolve_db_path,
)
from app.domain.adaptation import adapt_weights, format_reason, format_title
from app.domain.calendar import season_for_day
from app.domain.demand import FACTORS
from app.domain.simulation import ListingInput, simulate_line
from app.domain.truth import true_strengths

SEED_SQL_PATH = Path(__file__).resolve().parent / "seed.sql"
DEMO_SEED_VERSION = "4"
GAME_SEED_VERSION = "1"

DAY_PLAN = [
    (1, 0.90, "Понедельник, тихий старт"),
    (2, 0.95, "Вторник, промо на шоколад"),
    (3, 1.00, "Среда, середина недели"),
    (4, 1.05, "Четверг, вечерние покупки"),
]

START_CASH = 20_000
PROLOGUE_START_CASH = 17_000
COFFEE_STARTER_QTY = 4


def ensure_game_seed(
    db_path: str | Path | None = None,
    *,
    prologue: bool = False,
) -> bool:
    """Seed a fresh day-one party, or the legacy three-day demo prologue."""
    path = resolve_db_path(db_path)
    init_db(path)

    with connection(path) as conn:
        if _is_seed_complete(conn, prologue=prologue):
            return False

        _clear_demo(conn)
        seed_sql = SEED_SQL_PATH.read_text(encoding="utf-8")
        execute_script(conn, seed_sql)
        if prologue:
            _build_prologue(conn)
            _set_meta(conn, "demo_seed", "1")
            _set_meta(conn, "demo_seed_version", DEMO_SEED_VERSION)
        else:
            _build_fresh_start(conn)
            _set_meta(conn, "game_seed", "1")
            _set_meta(conn, "game_seed_version", GAME_SEED_VERSION)

    return True


def ensure_demo_seed(db_path: str | Path | None = None) -> bool:
    """Seed the legacy filled demo used by focused fixtures and screenshots."""
    return ensure_game_seed(db_path, prologue=True)


def _is_seed_complete(conn: sqlite3.Connection, *, prologue: bool) -> bool:
    """Check seed flags and structural invariants without wiping progress."""
    if prologue:
        return _has_seed_flag(
            conn, "demo_seed", "demo_seed_version", DEMO_SEED_VERSION
        ) and _structural_ok(conn, prologue=True)
    if _has_seed_flag(conn, "game_seed", "game_seed_version", GAME_SEED_VERSION):
        return _structural_ok(conn, prologue=False)
    # A database created by the legacy demo remains playable on startup.
    return _has_seed_flag(
        conn, "demo_seed", "demo_seed_version", DEMO_SEED_VERSION
    ) and _structural_ok(conn, prologue=True)


def _has_seed_flag(
    conn: sqlite3.Connection,
    flag_key: str,
    version_key: str,
    version: str,
) -> bool:
    flag = fetch_one(conn, "SELECT value FROM meta WHERE key = ?", (flag_key,))
    version_row = fetch_one(
        conn,
        "SELECT value FROM meta WHERE key = ?",
        (version_key,),
    )
    return (
        flag is not None
        and flag["value"] == "1"
        and version_row is not None
        and version_row["value"] == version
    )


def _structural_ok(conn: sqlite3.Connection, *, prologue: bool) -> bool:
    if fetch_one(conn, "SELECT id FROM game WHERE id = 1") is None:
        return False
    stores = _count(conn, "SELECT COUNT(*) AS n FROM stores")
    products = _count(conn, "SELECT COUNT(*) AS n FROM products")
    listings = _count(conn, "SELECT COUNT(*) AS n FROM listings")
    weights = _count(conn, "SELECT COUNT(*) AS n FROM weights")
    days = _count(conn, "SELECT COUNT(*) AS n FROM days")
    last_day = _count(conn, "SELECT COALESCE(MAX(day), 0) AS n FROM days")
    open_days = _count(conn, "SELECT COUNT(*) AS n FROM days WHERE status = 'open'")
    closed_days = _count(conn, "SELECT COUNT(*) AS n FROM days WHERE status = 'closed'")
    sales = _count(conn, "SELECT COUNT(*) AS n FROM sales")
    purchases = _count(conn, "SELECT COUNT(*) AS n FROM purchases")
    events = _count(conn, "SELECT COUNT(*) AS n FROM events")
    common = (
        stores >= 1
        and products >= 8
        and listings >= products
        and weights == products * len(FACTORS)
        and days >= 1
        and last_day == days
        and open_days <= 1
        and events > 0
    )
    if not prologue:
        return common
    return (
        common
        and days >= 4
        and closed_days >= 3
        and sales > 0
        and purchases > 0
    )


def _count(conn: sqlite3.Connection, sql: str) -> int:
    row = fetch_one(conn, sql)
    return 0 if row is None else int(row["n"])


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _clear_demo(conn: sqlite3.Connection) -> None:
    """Remove a broken or outdated demo state and reset surrogate IDs."""
    for table in (
        "events",
        "daily_events",
        "live_sales",
        "live_demand",
        "sales",
        "store_investments",
        "event_fees",
        "purchases",
        "owner_withdrawals",
        "weights",
        "listings",
        "days",
        "products",
        "stores",
        "game",
    ):
        conn.execute(f"DELETE FROM {table}")

    conn.execute(
        "DELETE FROM sqlite_sequence WHERE name IN "
        "('stores', 'products', 'listings', 'purchases', 'sales', 'events', "
        "'owner_withdrawals', 'store_investments', 'event_fees', 'live_sales')"
    )
    conn.execute(
        "DELETE FROM meta WHERE key IN "
        "('demo_seed', 'demo_seed_version', 'game_seed', 'game_seed_version')"
    )


def _listing_rows(conn: sqlite3.Connection, store_id: int) -> list[sqlite3.Row]:
    return fetch_all(
        conn,
        """
        SELECT
            l.id AS listing_id,
            l.price,
            l.promo_discount,
            l.stock_qty,
            p.id AS product_id,
            p.sku,
            p.name,
            p.category,
            p.unit,
            p.cost,
            p.ref_price,
            p.base_demand,
            p.elasticity
        FROM listings AS l
        JOIN products AS p ON p.id = l.product_id
        WHERE l.store_id = ?
        ORDER BY p.id
        """,
        (store_id,),
    )


def _add_stock(
    conn: sqlite3.Connection,
    *,
    day: int,
    store_id: int,
    product_id: int,
    qty: int,
    cost: int,
    source: str,
) -> int:
    total = qty * cost
    conn.execute(
        "UPDATE listings SET stock_qty = stock_qty + ? "
        "WHERE store_id = ? AND product_id = ?",
        (qty, store_id, product_id),
    )
    conn.execute(
        """
        INSERT INTO purchases
            (day, store_id, product_id, qty, unit_cost, total_cost, source)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (day, store_id, product_id, qty, cost, total, source),
    )
    return total


def _insert_event(
    conn: sqlite3.Connection,
    *,
    day: int,
    kind: str,
    title: str,
    detail: str = "",
    store_id: int | None = None,
    product_id: int | None = None,
    factor: str | None = None,
    old_value: float | None = None,
    new_value: float | None = None,
    amount: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO events
            (day, store_id, kind, title, detail, product_id, factor,
             old_value, new_value, amount)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            day,
            store_id,
            kind,
            title,
            detail,
            product_id,
            factor,
            old_value,
            new_value,
            amount,
        ),
    )


def _build_fresh_start(conn: sqlite3.Connection) -> None:
    """Open day 1 with starting capital and empty shelves."""
    store = fetch_one(conn, "SELECT * FROM stores ORDER BY id LIMIT 1")
    if store is None:
        raise RuntimeError("seed.sql must create a store")
    store_id = int(store["id"])
    season = season_for_day(1)
    conn.execute(
        """
        INSERT INTO days (day, season_factor, season_label, status, start_cash)
        VALUES (?, ?, ?, 'open', ?)
        """,
        (1, season.factor, season.label, START_CASH),
    )
    _insert_event(
        conn,
        day=1,
        store_id=store_id,
        kind="progress",
        title="Ларёк открыт",
        detail=(
            f"Стартовый капитал {START_CASH} ₽ на кассе, полки пока пустые. "
            "Первый день начните с закупок в «Управлении»."
        ),
    )
    _insert_event(
        conn,
        day=1,
        store_id=store_id,
        kind="system",
        title="День 1 открыт",
        detail=(
            "Подготовительное утро: закупите товар, при желании настройте "
            "цены и промо, затем закройте день."
        ),
    )


def _build_prologue(conn: sqlite3.Connection) -> None:
    store = fetch_one(conn, "SELECT * FROM stores ORDER BY id LIMIT 1")
    if store is None:
        raise RuntimeError("seed.sql must create a store")

    store_id = int(store["id"])
    products = fetch_all(conn, "SELECT * FROM products ORDER BY id")
    weights_by_product: dict[int, dict[str, float]] = {}
    for row in fetch_all(
        conn, "SELECT product_id, factor, value FROM weights"
    ):
        weights_by_product.setdefault(int(row["product_id"]), {})[
            str(row["factor"])
        ] = float(row["value"])

    for day, season_factor, label in DAY_PLAN:
        status = "open" if day == len(DAY_PLAN) else "closed"
        conn.execute(
            "INSERT INTO days (day, season_factor, season_label, status) "
            "VALUES (?, ?, ?, ?)",
            (day, season_factor, label, status),
        )

    _insert_event(
        conn,
        day=1,
        store_id=store_id,
        kind="progress",
        title="Ларёк открыт",
        detail="Восемь SKU на полке. Первый день начался.",
    )

    cash = PROLOGUE_START_CASH
    starter_cost = 0
    starter_parts: list[str] = []

    for product in products:
        if product["sku"] == "COFFEE":
            qty = COFFEE_STARTER_QTY
        else:
            qty = math.ceil(float(product["base_demand"]) * 2.0)

        starter_cost += _add_stock(
            conn,
            day=1,
            store_id=store_id,
            product_id=int(product["id"]),
            qty=qty,
            cost=int(product["cost"]),
            source="starter",
        )
        starter_parts.append(f"{product['name']} {qty}")

    if cash - starter_cost < 0:
        raise RuntimeError("starter stock exceeds starting cash")

    conn.execute(
        "UPDATE days SET start_cash = ?, purchases_cost = ? WHERE day = 1",
        (PROLOGUE_START_CASH, starter_cost),
    )
    _insert_event(
        conn,
        day=1,
        store_id=store_id,
        kind="purchase",
        title="Стартовый запас",
        detail=", ".join(starter_parts),
        amount=-starter_cost,
    )

    for day, season_factor, _label in DAY_PLAN[:3]:
        day_start_cash = cash
        purchases_cost = starter_cost if day == 1 else 0

        if day > 1:
            bought_parts: list[str] = []
            for row in _listing_rows(conn, store_id):
                if row["sku"] == "COFFEE":
                    if day == 2:
                        _insert_event(
                            conn,
                            day=day,
                            store_id=store_id,
                            product_id=int(row["product_id"]),
                            kind="system",
                            title="Кофе не привезли",
                            detail=(
                                "Поставщик пропустил утреннюю доставку. "
                                "Запас почти закончился, спрос уходит "
                                "в упущенные продажи."
                            ),
                        )
                    continue

                target = math.ceil(float(row["base_demand"]) * season_factor * 2.0)
                qty = max(0, target - int(row["stock_qty"]))
                if qty == 0:
                    continue

                purchases_cost += _add_stock(
                    conn,
                    day=day,
                    store_id=store_id,
                    product_id=int(row["product_id"]),
                    qty=qty,
                    cost=int(row["cost"]),
                    source="manual",
                )
                bought_parts.append(f"{row['name']} {qty}")

            cash -= purchases_cost
            if bought_parts:
                _insert_event(
                    conn,
                    day=day,
                    store_id=store_id,
                    kind="purchase",
                    title=f"Утренняя закупка · день {day}",
                    detail=", ".join(bought_parts),
                    amount=-purchases_cost,
                )

        if day == 2:
            _insert_event(
                conn,
                day=2,
                store_id=store_id,
                kind="promo",
                title="Промо 10% на шоколад",
                detail="Скидка на день. Спрос вырос, маржа осталась положительной.",
            )

        rows = _listing_rows(conn, store_id)
        revenue = 0
        cogs = 0
        forecast_units = 0
        demand_units = 0
        sold_units = 0
        lost_units = 0
        lost_revenue = 0

        for row in rows:
            promo = 10 if day == 2 and row["sku"] == "CHOC" else int(
                row["promo_discount"]
            )
            product_id = int(row["product_id"])
            line = simulate_line(
                ListingInput(
                    store_id=store_id,
                    product_id=product_id,
                    sku=str(row["sku"]),
                    name=str(row["name"]),
                    category=str(row["category"]),
                    unit=str(row["unit"]),
                    price=int(row["price"]),
                    promo_discount=promo,
                    stock_qty=int(row["stock_qty"]),
                    cost=int(row["cost"]),
                    ref_price=int(row["ref_price"]),
                    base_demand=float(row["base_demand"]),
                    elasticity=float(row["elasticity"]),
                    traffic=float(store["traffic"]),
                    weights=weights_by_product.get(product_id, {}),
                ),
                day=day,
                season_factor=season_factor,
                hidden_strengths=true_strengths(str(row["category"])),
            )

            cursor = conn.execute(
                "UPDATE listings SET stock_qty = stock_qty - ? "
                "WHERE store_id = ? AND product_id = ? AND stock_qty >= ?",
                (line.sold_units, store_id, product_id, line.sold_units),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("demo listing changed during the prologue")

            conn.execute(
                """
                INSERT INTO sales
                    (day, store_id, product_id, price, forecast_units,
                     demand_units, sold_units, lost_units, revenue, cogs,
                     gross_profit)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    day,
                    store_id,
                    product_id,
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

            revenue += line.revenue
            cogs += line.cogs
            forecast_units += line.forecast_units
            demand_units += line.demand_units
            sold_units += line.sold_units
            lost_units += line.lost_units
            lost_revenue += line.lost_units * line.effective_price

            updates = adapt_weights(
                factors=line.factors,
                weights=weights_by_product.get(product_id, {}),
                actual_units=line.demand_units,
                forecast_units=line.forecast_units,
            )
            for update in updates:
                weights_by_product[product_id][update.factor] = update.new_value
                conn.execute(
                    """
                    UPDATE weights SET value = ?, updated_day = ?
                    WHERE product_id = ? AND factor = ?
                    """,
                    (update.new_value, day, product_id, update.factor),
                )
                _insert_event(
                    conn,
                    day=day,
                    store_id=store_id,
                    product_id=product_id,
                    kind="weight",
                    title=format_title(update),
                    detail=format_reason(
                        update,
                        day=day,
                        product_name=str(row["name"]),
                        unit=str(row["unit"]),
                        actual_units=line.demand_units,
                        forecast_units=line.forecast_units,
                    ),
                    factor=update.factor,
                    old_value=update.old_value,
                    new_value=update.new_value,
                )

        rent = int(store["rent_per_day"])
        gross_profit = revenue - cogs
        net_profit = gross_profit - rent
        cash = day_start_cash - purchases_cost + revenue - rent
        if cash < 0:
            raise RuntimeError("demo prologue produced negative cash")

        conn.execute(
            """
            UPDATE days SET
                status = 'closed',
                start_cash = ?,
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
            WHERE day = ?
            """,
            (
                day_start_cash,
                purchases_cost,
                revenue,
                cogs,
                rent,
                gross_profit,
                net_profit,
                forecast_units,
                demand_units,
                sold_units,
                lost_units,
                lost_revenue,
                cash,
                day,
            ),
        )
        _insert_event(
            conn,
            day=day,
            store_id=store_id,
            kind="day",
            title=f"День {day} закрыт",
            detail=(
                f"Выручка {revenue} ₽ · валовая маржа {gross_profit} ₽ · "
                f"упущено {lost_units} ед."
            ),
            amount=net_profit,
        )

        lost_rows = fetch_all(
            conn,
            """
            SELECT p.name, p.unit, s.lost_units
            FROM sales AS s
            JOIN products AS p ON p.id = s.product_id
            WHERE s.day = ? AND s.lost_units > 0
            ORDER BY p.id
            """,
            (day,),
        )
        if lost_rows:
            lost_parts = ", ".join(
                f"{row['name']} — {row['lost_units']} {row['unit']}"
                for row in lost_rows
            )
            _insert_event(
                conn,
                day=day,
                store_id=store_id,
                kind="system",
                title="Упущенные продажи",
                detail=(
                    f"Спрос превысил остаток: {lost_parts}. "
                    f"Потерянная выручка: {lost_revenue} ₽."
                ),
                amount=-lost_revenue,
            )

    conn.execute(
        "UPDATE days SET start_cash = ? WHERE day = ?",
        (cash, len(DAY_PLAN)),
    )
    conn.execute(
        "UPDATE game SET day = ?, phase = 'morning', cash = ?, "
        "updated_at = datetime('now') WHERE id = 1",
        (len(DAY_PLAN), cash),
    )

    choc = fetch_one(conn, "SELECT id FROM products WHERE sku = 'CHOC'")
    if choc is not None:
        conn.execute(
            "UPDATE listings SET promo_discount = 10, promo_source = 'manual' "
            "WHERE store_id = ? AND product_id = ?",
            (store_id, choc["id"]),
        )
        _insert_event(
            conn,
            day=len(DAY_PLAN),
            store_id=store_id,
            product_id=int(choc["id"]),
            kind="promo",
            title="Промо 10% на шоколад",
            detail="Действует сегодня. Модель учтёт скидку в прогнозе спроса.",
        )

    _insert_event(
        conn,
        day=len(DAY_PLAN),
        store_id=store_id,
        kind="system",
        title="День 4 открыт",
        detail="Утро. Проверьте полки, цены и запустите день.",
    )


def cli() -> None:
    """Allow manual seeding for local development."""
    seeded = ensure_game_seed()
    print("New game created." if seeded else "Game seed already present.")


if __name__ == "__main__":
    cli()
