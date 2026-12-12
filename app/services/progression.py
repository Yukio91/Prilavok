"""Apply shop and second-point unlocks in one SQLite transaction."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.demand import FACTORS
from app.domain.progression import (
    POINT_LEVEL,
    POINT_RENT,
    POINT_STORE_NAME,
    POINT_TRAFFIC,
    SHOP_LEVEL,
    SHOP_RENT,
    SHOP_STORE_NAME,
    SHOP_TRAFFIC,
    ProductTemplate,
    plan_progression,
)


class ProgressionError(RuntimeError):
    """Base class for progression failures."""


class ProgressionStateError(ProgressionError):
    """The database is not in a state where progression can run."""


@dataclass(frozen=True)
class ProgressionOpening:
    """One store upgrade or opening recorded by the journal."""

    level: int
    title: str
    detail: str
    store_id: int
    store_name: str
    products: tuple[str, ...]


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


def advance_progression(db_path: str | Path | None = None) -> ProgressionResult:
    """Unlock every store level whose day and cash requirements are met.

    The whole chain runs under ``BEGIN IMMEDIATE`` in a single transaction.
    New products get neutral weights so the model can learn their real demand
    from sales, and their shelves start empty until the player buys stock.
    """
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise ProgressionStateError("game row is missing")

        day = int(game["day"])
        level = int(game["level"])
        cash = int(game["cash"])
        try:
            plan = plan_progression(level=level, day=day, cash=cash)
        except ValueError as exc:
            raise ProgressionStateError(str(exc)) from exc

        if not plan.steps:
            return ProgressionResult(
                day=day,
                level_before=level,
                level_after=level,
                cash_before=cash,
                cash_after=cash,
                openings=(),
            )

        stores = fetch_all(
            conn,
            "SELECT * FROM stores WHERE is_active = 1 ORDER BY id",
        )
        if not stores:
            raise ProgressionStateError("no active stores")
        shop = stores[0]
        shop_id = int(shop["id"])

        openings: list[ProgressionOpening] = []
        current_level = level
        for step in plan.steps:
            if step.level == SHOP_LEVEL:
                _upgrade_shop(conn, shop_id)
                _unlock_products(conn, step.products, day)
                _add_listings(conn, shop_id, step.products)
                opening = ProgressionOpening(
                    level=step.level,
                    title="Магазин открыт",
                    detail=_shop_detail(shop, step.products),
                    store_id=shop_id,
                    store_name=SHOP_STORE_NAME,
                    products=tuple(product.name for product in step.products),
                )
            elif step.level == POINT_LEVEL:
                point_id = _open_point(conn, day)
                _unlock_products(conn, step.products, day)
                _add_listings(conn, shop_id, step.products)
                _add_point_listings(conn, point_id=point_id, shop_id=shop_id)
                point_name = _store_name(conn, point_id)
                opening = ProgressionOpening(
                    level=step.level,
                    title="Вторая точка открыта",
                    detail=_point_detail(point_name, step.products),
                    store_id=point_id,
                    store_name=point_name,
                    products=tuple(product.name for product in step.products),
                )
            else:
                raise ProgressionStateError(
                    f"unsupported progression level {step.level}"
                )

            _insert_event(
                conn,
                day=day,
                kind="progress",
                title=opening.title,
                detail=opening.detail,
                store_id=opening.store_id,
            )
            conn.execute(
                "UPDATE game SET level = ?, updated_at = datetime('now') "
                "WHERE id = 1",
                (step.level,),
            )
            current_level = step.level
            openings.append(opening)

        return ProgressionResult(
            day=day,
            level_before=level,
            level_after=current_level,
            cash_before=cash,
            cash_after=cash,
            openings=tuple(openings),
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

        for factor in FACTORS:
            conn.execute(
                "INSERT OR IGNORE INTO weights "
                "(product_id, factor, value, updated_day) "
                "VALUES (?, ?, 1.0, ?)",
                (product_id, factor, day),
            )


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


def _shop_detail(store: sqlite3.Row, products: tuple[ProductTemplate, ...]) -> str:
    return (
        f"«{store['name']}» вырос до магазина: трафик "
        f"{float(store['traffic']):g} → {SHOP_TRAFFIC:g}, аренда "
        f"{int(store['rent_per_day'])} → {SHOP_RENT} ₽/день. "
        f"Новый ассортимент (+{len(products)}): {_product_names(products)}. "
        f"Закупите новинки перед открытием."
    )


def _point_detail(store_name: str, products: tuple[ProductTemplate, ...]) -> str:
    return (
        f"Открыта «{store_name}»: трафик {POINT_TRAFFIC:g}, "
        f"аренда {POINT_RENT} ₽/день. "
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
) -> None:
    conn.execute(
        "INSERT INTO events (day, store_id, kind, title, detail) "
        "VALUES (?, ?, ?, ?, ?)",
        (day, store_id, kind, title, detail),
    )
