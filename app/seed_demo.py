"""Generate the three-day demo prologue and current morning state."""

from __future__ import annotations

import math
import sqlite3
import zlib
from pathlib import Path

from app.db import (
    connection,
    execute_script,
    fetch_all,
    fetch_one,
    init_db,
    resolve_db_path,
)

SEED_SQL_PATH = Path(__file__).resolve().parent / "seed.sql"
DEMO_SEED_VERSION = "2"

DAY_PLAN = [
    (1, 0.90, "Понедельник, тихий старт"),
    (2, 0.95, "Вторник, промо на шоколад"),
    (3, 1.00, "Среда, середина недели"),
    (4, 1.05, "Четверг, вечерние покупки"),
]

FACTORS = ("price", "season", "promo", "availability")
FACTOR_LABELS = {
    "price": "Цена",
    "season": "Сезонность",
    "promo": "Промо",
    "availability": "Наличие",
}
WEIGHT_PROFILES = {
    "Продукты": {"price": 1.02, "season": 0.99, "promo": 1.00, "availability": 1.00},
    "Напитки": {"price": 1.04, "season": 1.02, "promo": 1.03, "availability": 0.98},
    "Снеки": {"price": 1.01, "season": 1.03, "promo": 1.04, "availability": 1.01},
    "Бытовое": {"price": 0.98, "season": 0.97, "promo": 1.00, "availability": 0.99},
}

START_CASH = 17_000
COFFEE_STARTER_QTY = 4


def ensure_demo_seed(db_path: str | Path | None = None) -> bool:
    """Seed the demo once and return True when this call created the state."""
    path = resolve_db_path(db_path)
    init_db(path)

    with connection(path) as conn:
        if _is_demo_complete(conn):
            return False

        _clear_demo(conn)
        seed_sql = SEED_SQL_PATH.read_text(encoding="utf-8")
        execute_script(conn, seed_sql)
        _build_prologue(conn)
        _set_meta(conn, "demo_seed", "1")
        _set_meta(conn, "demo_seed_version", DEMO_SEED_VERSION)

    return True


def _is_demo_complete(conn: sqlite3.Connection) -> bool:
    """Check the seed flag, version, and structural invariants.

    A played game keeps the flag and the current version, so startup never
    wipes user progress. Missing structural data marks the demo as broken and
    triggers a rebuild.
    """
    flag = fetch_one(conn, "SELECT value FROM meta WHERE key = 'demo_seed'")
    version = fetch_one(conn, "SELECT value FROM meta WHERE key = 'demo_seed_version'")
    if flag is None or flag["value"] != "1":
        return False
    if version is None or version["value"] != DEMO_SEED_VERSION:
        return False

    game = fetch_one(conn, "SELECT id FROM game WHERE id = 1")
    if game is None:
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

    return (
        stores >= 1
        and products >= 8
        and listings >= products
        and weights == products * len(FACTORS)
        and days >= 4
        and last_day == days
        and open_days <= 1
        and closed_days >= 3
        and sales > 0
        and purchases > 0
        and events > 0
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
        "sales",
        "purchases",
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
        "('stores', 'products', 'listings', 'purchases', 'sales', 'events')"
    )
    conn.execute("DELETE FROM meta WHERE key IN ('demo_seed', 'demo_seed_version')")


def _listing_rows(conn: sqlite3.Connection, store_id: int) -> list[sqlite3.Row]:
    return fetch_all(
        conn,
        """
        SELECT
            l.id AS listing_id,
            l.price,
            l.stock_qty,
            p.id AS product_id,
            p.sku,
            p.name,
            p.category,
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


def _daily_noise(sku: str, day: int) -> float:
    """Deterministic noise from a stable SKU, independent of surrogate IDs."""
    checksum = zlib.crc32(f"{sku}:{day}".encode())
    return 0.92 + 0.03 * (checksum % 5)


def _build_prologue(conn: sqlite3.Connection) -> None:
    store = fetch_one(conn, "SELECT * FROM stores ORDER BY id LIMIT 1")
    if store is None:
        raise RuntimeError("seed.sql must create a store")

    store_id = int(store["id"])
    products = fetch_all(conn, "SELECT * FROM products ORDER BY id")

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

    cash = START_CASH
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
        (START_CASH, starter_cost),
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
            promo = 10 if day == 2 and row["sku"] == "CHOC" else 0
            effective_price = round(int(row["price"]) * (1 - promo / 100))
            price_factor = (effective_price / int(row["ref_price"])) ** (
                -float(row["elasticity"])
            )
            noise = _daily_noise(str(row["sku"]), day)
            demand = max(
                0,
                round(
                    float(row["base_demand"])
                    * float(store["traffic"])
                    * season_factor
                    * price_factor
                    * noise
                ),
            )
            stock = int(row["stock_qty"])
            sold = min(stock, demand)
            lost = max(0, demand - sold)
            forecast = max(0, round(demand * 0.92))

            row_revenue = sold * effective_price
            row_cogs = sold * int(row["cost"])
            gross_profit = row_revenue - row_cogs

            conn.execute(
                "UPDATE listings SET stock_qty = stock_qty - ? "
                "WHERE store_id = ? AND product_id = ?",
                (sold, store_id, row["product_id"]),
            )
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
                    row["product_id"],
                    effective_price,
                    forecast,
                    demand,
                    sold,
                    lost,
                    row_revenue,
                    row_cogs,
                    gross_profit,
                ),
            )

            revenue += row_revenue
            cogs += row_cogs
            forecast_units += forecast
            demand_units += demand
            sold_units += sold
            lost_units += lost
            lost_revenue += lost * effective_price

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
                f"упущено {lost_units} шт."
            ),
            amount=net_profit,
        )

        lost_rows = fetch_all(
            conn,
            """
            SELECT p.name, s.lost_units
            FROM sales AS s
            JOIN products AS p ON p.id = s.product_id
            WHERE s.day = ? AND s.lost_units > 0
            ORDER BY p.id
            """,
            (day,),
        )
        if lost_rows:
            lost_parts = ", ".join(
                f"{row['name']} — {row['lost_units']} шт." for row in lost_rows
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

    _apply_demo_weights(conn, products)

    _insert_event(
        conn,
        day=len(DAY_PLAN),
        store_id=store_id,
        kind="system",
        title="День 4 открыт",
        detail="Утро. Проверьте полки, цены и запустите день.",
    )


def _apply_demo_weights(
    conn: sqlite3.Connection,
    products: list[sqlite3.Row],
) -> None:
    for product in products:
        profile = WEIGHT_PROFILES.get(
            str(product["category"]),
            {"price": 1.0, "season": 1.0, "promo": 1.0, "availability": 1.0},
        )

        for factor in FACTORS:
            new_value = float(profile[factor])
            conn.execute(
                "UPDATE weights SET value = ?, updated_day = 3 "
                "WHERE product_id = ? AND factor = ?",
                (new_value, product["id"], factor),
            )

            if abs(new_value - 1.0) < 0.001:
                continue

            label = FACTOR_LABELS[factor]
            _insert_event(
                conn,
                day=3,
                product_id=int(product["id"]),
                factor=factor,
                old_value=1.0,
                new_value=new_value,
                kind="weight",
                title=f"Вес «{label}»: 1.00 → {new_value:.2f}",
                detail=(
                    f"{product['name']}. Стартовая калибровка категории "
                    f"«{product['category']}»: фактор «{label.lower()}» "
                    f"получает вес {new_value:.2f}."
                ),
            )


def cli() -> None:
    """Allow manual seeding for local development."""
    seeded = ensure_demo_seed()
    print("Demo seed created." if seeded else "Demo seed already present.")


if __name__ == "__main__":
    cli()
