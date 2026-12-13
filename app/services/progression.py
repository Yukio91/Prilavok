"""Apply shop and second-point unlocks in one SQLite transaction."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.progression import (
    LEVEL_RULES,
    POINT_LEVEL,
    POINT_RENT,
    POINT_STORE_NAME,
    POINT_TRAFFIC,
    SHOP_LEVEL,
    SHOP_RENT,
    SHOP_STORE_NAME,
    SHOP_TRAFFIC,
    ProductTemplate,
)
from app.formatting import format_money, format_ru_number
from app.services.goal import evaluate_goal_locked
from app.services.ledger import trading_totals
from app.services.weights_init import insert_initial_weights


class ProgressionError(RuntimeError):
    """Base class for progression failures."""


class ProgressionStateError(ProgressionError):
    """The database is not in a state where progression can run."""


class ProgressionInputError(ProgressionError):
    """The requested paid level is not available yet."""


@dataclass(frozen=True)
class ProgressionOpening:
    """One store upgrade or opening recorded by the journal."""

    level: int
    title: str
    detail: str
    store_id: int
    store_name: str
    products: tuple[str, ...]
    fee: int = 0
    cash_after: int = 0


@dataclass(frozen=True)
class ProgressionResult:
    """Outcome of one progression pass."""

    day: int
    level_before: int
    level_after: int
    cash_before: int
    cash_after: int
    openings: tuple[ProgressionOpening, ...]

    @property
    def changed(self) -> bool:
        """Whether this pass unlocked at least one level."""
        return bool(self.openings)

    @property
    def products_added(self) -> tuple[str, ...]:
        """Names of every product added across all openings."""
        return tuple(
            name for opening in self.openings for name in opening.products
        )


def buy_progression(
    db_path: str | Path | None = None,
    *,
    level: int,
) -> ProgressionResult:
    """Buy the next store level with a cash investment in one transaction.

    The player must explicitly choose the upgrade or opening. The fee is
    stored in ``store_investments`` and deducted from business cash before
    the new traffic and rent apply.
    """
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return buy_progression_locked(conn, level=level)


def buy_progression_locked(
    conn: sqlite3.Connection,
    *,
    level: int,
) -> ProgressionResult:
    """Buy one level inside an existing immediate transaction."""
    if isinstance(level, bool) or level not in (SHOP_LEVEL, POINT_LEVEL):
        raise ProgressionInputError("Можно открыть только магазин или вторую точку.")

    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise ProgressionStateError("game row is missing")
    if str(game["outcome"]) != "active":
        raise ProgressionStateError(
            "Партия завершена. Начните новую партию, чтобы развивать бизнес."
        )
    if str(game["phase"]) != "morning":
        raise ProgressionStateError(
            "Развитие бизнеса доступно только утром, до расчёта дня."
        )

    day = int(game["day"])
    current_level = int(game["level"])
    cash = int(game["cash"])
    if level != current_level + 1:
        raise ProgressionInputError(
            "Сначала откройте предыдущий уровень развития."
            if level > current_level + 1
            else "Этот уровень уже открыт."
        )

    rule = LEVEL_RULES[current_level]
    fee = int(rule.fee)
    revenue_total, sold_total, net_profit_total = trading_totals(conn)
    unmet: list[str] = []
    if day < rule.min_day:
        unmet.append(f"день не раньше {rule.min_day}")
    if cash < rule.min_cash:
        unmet.append(f"касса не меньше {format_money(rule.min_cash)} ₽")
    if revenue_total < rule.min_revenue:
        unmet.append(f"выручка не меньше {format_money(rule.min_revenue)} ₽")
    if sold_total < rule.min_sold:
        unmet.append(f"продано единиц не меньше {rule.min_sold}")
    if net_profit_total < rule.min_net_profit:
        unmet.append(
            f"чистая прибыль не меньше {format_money(rule.min_net_profit)} ₽"
        )
    if unmet or cash - fee < 0:
        raise ProgressionInputError(
            f"Для уровня {level} не хватает условий: {'; '.join(unmet)}. "
            f"Взнос развития — {format_money(fee)} ₽."
            if unmet
            else f"Для уровня {level} не хватает денег на взнос {format_money(fee)} ₽."
        )

    stores = fetch_all(
        conn,
        "SELECT * FROM stores WHERE is_active = 1 ORDER BY id",
    )
    if not stores:
        raise ProgressionStateError("no active stores")
    shop = stores[0]
    shop_id = int(shop["id"])
    step_products = rule.products

    if level == SHOP_LEVEL:
        _upgrade_shop(conn, shop_id)
        _unlock_products(conn, step_products, day)
        _add_listings(conn, shop_id, step_products)
        investment_store_id = shop_id
        opening = ProgressionOpening(
            level=level,
            title="Магазин открыт",
            detail=_shop_detail(shop, step_products, fee),
            store_id=shop_id,
            store_name=SHOP_STORE_NAME,
            products=tuple(product.name for product in step_products),
            fee=fee,
            cash_after=cash - fee,
        )
    else:
        point_id = _open_point(conn, day)
        _unlock_products(conn, step_products, day)
        _add_listings(conn, shop_id, step_products)
        _add_point_listings(conn, point_id=point_id, shop_id=shop_id)
        point_name = _store_name(conn, point_id)
        investment_store_id = point_id
        opening = ProgressionOpening(
            level=level,
            title="Вторая точка открыта",
            detail=_point_detail(point_name, step_products, fee),
            store_id=point_id,
            store_name=point_name,
            products=tuple(product.name for product in step_products),
            fee=fee,
            cash_after=cash - fee,
        )

    conn.execute(
        """
        INSERT INTO store_investments (day, store_id, level, amount)
        VALUES (?, ?, ?, ?)
        """,
        (day, investment_store_id, level, fee),
    )
    _insert_event(
        conn,
        day=day,
        kind="progress",
        title=opening.title,
        detail=opening.detail,
        store_id=opening.store_id,
        amount=-fee,
    )
    conn.execute(
        """
        UPDATE game
        SET level = ?, cash = ?, updated_at = datetime('now')
        WHERE id = 1
        """,
        (level, cash - fee),
    )
    evaluate_goal_locked(conn)

    return ProgressionResult(
        day=day,
        level_before=current_level,
        level_after=level,
        cash_before=cash,
        cash_after=cash - fee,
        openings=(opening,),
    )


def _upgrade_shop(conn: sqlite3.Connection, shop_id: int) -> None:
    cursor = conn.execute(
        "UPDATE stores SET name = ?, kind = 'shop', traffic = ?, rent_per_day = ? "
        "WHERE id = ?",
        (SHOP_STORE_NAME, SHOP_TRAFFIC, SHOP_RENT, shop_id),
    )
    if cursor.rowcount != 1:
        raise ProgressionStateError(f"store {shop_id} is missing")


def _open_point(conn: sqlite3.Connection, day: int) -> int:
    existing = fetch_one(
        conn,
        "SELECT id FROM stores WHERE kind = 'point' ORDER BY id LIMIT 1",
    )
    if existing is not None:
        point_id = int(existing["id"])
        conn.execute(
            "UPDATE stores SET is_active = 1 WHERE id = ?",
            (point_id,),
        )
        return point_id

    cursor = conn.execute(
        """
        INSERT INTO stores
            (name, kind, traffic, rent_per_day, opened_day, is_active)
        VALUES (?, 'point', ?, ?, ?, 1)
        """,
        (POINT_STORE_NAME, POINT_TRAFFIC, POINT_RENT, day),
    )
    if cursor.lastrowid is None:
        raise ProgressionStateError("second point was not created")
    return int(cursor.lastrowid)


def _store_name(conn: sqlite3.Connection, store_id: int) -> str:
    row = fetch_one(conn, "SELECT name FROM stores WHERE id = ?", (store_id,))
    if row is None:
        raise ProgressionStateError(f"store {store_id} is missing")
    return str(row["name"])


def _unlock_products(
    conn: sqlite3.Connection,
    products: tuple[ProductTemplate, ...],
    day: int,
) -> None:
    for product in products:
        conn.execute(
            """
            INSERT INTO products
                (sku, name, category, unit, cost, ref_price, base_demand,
                 elasticity, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(sku) DO UPDATE SET is_active = 1
            """,
            (
                product.sku,
                product.name,
                product.category,
                product.unit,
                product.cost,
                product.ref_price,
                product.base_demand,
                product.elasticity,
            ),
        )
        row = fetch_one(
            conn,
            "SELECT id FROM products WHERE sku = ?",
            (product.sku,),
        )
        if row is None:
            raise ProgressionStateError(f"product {product.sku} was not created")
        product_id = int(row["id"])

        insert_initial_weights(conn, product_id, product.category, day)


def _add_listings(
    conn: sqlite3.Connection,
    store_id: int,
    products: tuple[ProductTemplate, ...],
) -> None:
    for product in products:
        row = fetch_one(
            conn,
            "SELECT id FROM products WHERE sku = ?",
            (product.sku,),
        )
        if row is None:
            raise ProgressionStateError(f"product {product.sku} is missing")
        conn.execute(
            """
            INSERT OR IGNORE INTO listings
                (store_id, product_id, price, promo_discount, promo_source,
                 stock_qty)
            VALUES (?, ?, ?, 0, NULL, 0)
            """,
            (store_id, int(row["id"]), product.price),
        )


def _add_point_listings(
    conn: sqlite3.Connection,
    *,
    point_id: int,
    shop_id: int,
) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO listings
            (store_id, product_id, price, promo_discount, promo_source,
             stock_qty)
        SELECT
            ?,
            p.id,
            COALESCE(
                (
                    SELECT l.price
                    FROM listings AS l
                    WHERE l.store_id = ? AND l.product_id = p.id
                ),
                p.ref_price
            ),
            0,
            NULL,
            0
        FROM products AS p
        WHERE p.is_active = 1
        """,
        (point_id, shop_id),
    )


def _product_names(products: tuple[ProductTemplate, ...]) -> str:
    return ", ".join(product.name for product in products)


def _shop_detail(
    store: sqlite3.Row,
    products: tuple[ProductTemplate, ...],
    fee: int,
) -> str:
    return (
        f"«{store['name']}» вырос до магазина: трафик "
        f"{format_ru_number(float(store['traffic']))} → "
        f"{format_ru_number(SHOP_TRAFFIC)}, аренда "
        f"{int(store['rent_per_day'])} → {SHOP_RENT} ₽/день. "
        f"Взнос на развитие {format_money(fee)} ₽ списан с кассы. "
        f"Новый ассортимент (+{len(products)}): {_product_names(products)}. "
        f"Закупите новинки перед открытием."
    )


def _point_detail(
    store_name: str,
    products: tuple[ProductTemplate, ...],
    fee: int,
) -> str:
    return (
        f"Открыта «{store_name}»: трафик {format_ru_number(POINT_TRAFFIC)}, "
        f"аренда {POINT_RENT} ₽/день. "
        f"Взнос на развитие {format_money(fee)} ₽ списан с кассы. "
        f"Новый ассортимент (+{len(products)}): {_product_names(products)}. "
        f"Закупите новинки перед открытием."
    )


def _insert_event(
    conn: sqlite3.Connection,
    *,
    day: int,
    kind: str,
    title: str,
    detail: str,
    store_id: int | None = None,
    amount: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO events (day, store_id, kind, title, detail, amount) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (day, store_id, kind, title, detail, amount),
    )
