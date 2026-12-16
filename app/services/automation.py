"""Apply the morning auto-order and auto-promo rules transactionally."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.automation import (
    ORDER_MIN_LEVEL,
    AutomationListing,
    AutomationScope,
    OrderPlan,
    PromoPlan,
    plan_automation,
    plan_orders,
    plan_promos,
)
from app.domain.demand import FACTORS
from app.services.ledger import event_fees_for_day, investments_for_day
from app.services.owner import withdrawn_for_day


class AutomationError(RuntimeError):
    """Base class for morning automation failures."""


class AutomationStateError(AutomationError):
    """The database is not in a state where automation can run."""


@dataclass(frozen=True)
class AutomationOrder:
    """One purchase actually created by the auto-order rule."""

    store_id: int
    product_id: int
    name: str
    unit: str
    forecast_units: int
    target_units: int
    stock_before: int
    qty: int
    unit_cost: int
    total_cost: int
    budget_limited: bool


@dataclass(frozen=True)
class SkippedOrder:
    """A needed purchase that the budget could not fully cover."""

    store_id: int
    product_id: int
    name: str
    unit: str
    forecast_units: int
    target_units: int
    stock_before: int
    needed_qty: int
    reason: str


@dataclass(frozen=True)
class SkippedPromo:
    """A promo the unscoped rule would have applied outside its scope."""

    store_id: int
    product_id: int
    name: str
    unit: str
    stock_qty: int
    reason: str


@dataclass(frozen=True)
class AutomationPromo:
    """One automatic discount actually applied this morning."""

    store_id: int
    product_id: int
    name: str
    unit: str
    stock_qty: int
    forecast_units: int
    stock_days: float
    old_discount: int
    new_discount: int
    old_price: int
    new_price: int


@dataclass(frozen=True)
class AutomationResult:
    """Everything the UI needs to explain one automation pass."""

    day: int
    order_enabled: bool
    promo_enabled: bool
    cash_before: int
    cash_after: int
    rent: int
    budget: int
    orders_total: int
    orders: tuple[AutomationOrder, ...]
    skipped_orders: tuple[SkippedOrder, ...]
    promos: tuple[AutomationPromo, ...]
    cash_reserve: int = 0
    skipped_promos: tuple[SkippedPromo, ...] = ()


def run_automation(db_path: str | Path | None = None) -> AutomationResult:
    """Run enabled morning rules in one SQLite transaction.

    Orders are limited by cash minus the rent reserve, then promos are applied
    to listings that still have more stock than the configured trigger. A
    repeated run in the same morning is idempotent: filled shelves need no new
    order, and an already discounted listing is left alone.
    """
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return run_automation_locked(conn)


def run_automation_locked(conn: sqlite3.Connection) -> AutomationResult:
    """Run enabled morning rules inside an existing immediate transaction."""
    game, day_row, stores = _load_morning(conn)
    day = int(day_row["day"])
    cash_before = int(game["cash"])
    rent = sum(int(store["rent_per_day"]) for store in stores)
    order_enabled = (
        int(game["auto_order_enabled"]) == 1
        and int(game["level"]) >= ORDER_MIN_LEVEL
    )
    promo_enabled = int(game["auto_promo_enabled"]) == 1
    cash_reserve = _game_int(game, "auto_cash_reserve")
    budget = max(0, cash_before - rent - cash_reserve)

    if not order_enabled and not promo_enabled:
        return AutomationResult(
            day=day,
            order_enabled=False,
            promo_enabled=False,
            cash_before=cash_before,
            cash_after=cash_before,
            rent=rent,
            budget=budget,
            orders_total=0,
            orders=(),
            skipped_orders=(),
            promos=(),
            cash_reserve=cash_reserve,
            skipped_promos=(),
        )

    listings = _load_listings(conn)
    purchases_cost = _purchases_cost(conn, day)
    withdrawn = withdrawn_for_day(conn, day)
    investments = investments_for_day(conn, day)
    event_fees = event_fees_for_day(conn, day)
    expected_cash = (
        int(day_row["start_cash"])
        - purchases_cost
        - investments
        - event_fees
        - withdrawn
    )
    if cash_before != expected_cash:
        raise AutomationStateError(
            f"cash mismatch before day {day}: game has {cash_before}, "
            f"start cash minus purchases and withdrawals is {expected_cash}"
        )

    order_scope = _scope_from_game(game, prefix="auto_order")
    promo_scope = _scope_from_game(game, prefix="auto_promo")
    plan = plan_automation(
        listings,
        season_factor=float(day_row["season_factor"]),
        order_enabled=order_enabled,
        target_days=float(game["auto_order_target_days"]),
        budget=budget,
        promo_enabled=promo_enabled,
        promo_discount=int(game["auto_promo_discount"]),
        promo_trigger_days=float(game["auto_promo_trigger_days"]),
        order_scope=order_scope,
        promo_scope=promo_scope,
    )
    if plan.total_cost > budget:
        raise AutomationStateError("automation plan exceeds the available budget")

    store_names = {int(store["id"]): str(store["name"]) for store in stores}
    season_factor = float(day_row["season_factor"])
    scope_skipped_orders: tuple[SkippedOrder, ...] = ()
    if order_enabled and not order_scope.is_unrestricted:
        scope_skipped_orders = _scope_skipped_orders(
            listings,
            season_factor=season_factor,
            target_days=float(game["auto_order_target_days"]),
            scope=order_scope,
        )
    scope_skipped_promos: tuple[SkippedPromo, ...] = ()
    if promo_enabled and not promo_scope.is_unrestricted:
        scope_skipped_promos = _scope_skipped_promos(
            listings,
            plan_orders_list=plan.orders,
            season_factor=season_factor,
            trigger_days=float(game["auto_promo_trigger_days"]),
            discount=int(game["auto_promo_discount"]),
            scope=promo_scope,
        )

    order_results, skipped = _apply_orders(
        conn,
        day=day,
        plan_orders=plan.orders,
        target_days=float(game["auto_order_target_days"]),
        store_names=store_names,
    )
    if order_results:
        _write_order_money(conn, day, plan.total_cost)

    promo_results = _apply_promos(
        conn,
        day=day,
        plan_promos=plan.promos,
        trigger_days=float(game["auto_promo_trigger_days"]),
        store_names=store_names,
    )
    _write_scope_skip_events(
        conn,
        day=day,
        skipped_orders=scope_skipped_orders,
        skipped_promos=scope_skipped_promos,
        order_scope=order_scope,
        promo_scope=promo_scope,
        store_names=store_names,
        listings=listings,
    )
    skipped = [*skipped, *scope_skipped_orders]
    if order_results or promo_results:
        conn.execute(
            "UPDATE game SET updated_at = datetime('now') WHERE id = 1"
        )

    return AutomationResult(
        day=day,
        order_enabled=order_enabled,
        promo_enabled=promo_enabled,
        cash_before=cash_before,
        cash_after=cash_before - plan.total_cost,
        rent=rent,
        budget=budget,
        orders_total=plan.total_cost,
        orders=tuple(order_results),
        skipped_orders=tuple(skipped),
        promos=tuple(promo_results),
        cash_reserve=cash_reserve,
        skipped_promos=scope_skipped_promos,
    )


def _game_int(game: sqlite3.Row, name: str) -> int:
    """Read an integer game column tolerating pre-migration rows."""
    if name not in game.keys() or game[name] is None:
        return 0
    return int(game[name])


def _scope_from_game(game: sqlite3.Row, *, prefix: str) -> AutomationScope:
    """Build a rule scope from ``<prefix>_store_id``/``<prefix>_product_id``."""
    keys = set(game.keys())

    def optional(name: str) -> int | None:
        if name not in keys or game[name] is None:
            return None
        return int(game[name])

    return AutomationScope(
        store_id=optional(f"{prefix}_store_id"),
        product_id=optional(f"{prefix}_product_id"),
    )


def _scope_skipped_orders(
    listings: list[AutomationListing],
    *,
    season_factor: float,
    target_days: float,
    scope: AutomationScope,
) -> tuple[SkippedOrder, ...]:
    """Orders an unrestricted rule would need but this scope excludes."""
    wanted = plan_orders(
        listings,
        season_factor=season_factor,
        target_days=target_days,
        budget=10**15,
    )
    reason = "вне области автозаказа"
    return tuple(
        SkippedOrder(
            store_id=plan.listing.store_id,
            product_id=plan.listing.product_id,
            name=plan.listing.name,
            unit=plan.listing.unit,
            forecast_units=plan.forecast_units,
            target_units=plan.target_units,
            stock_before=plan.stock_before,
            needed_qty=plan.target_units - plan.stock_before,
            reason=reason,
        )
        for plan in wanted
        if not scope.matches(plan.listing)
    )


def _scope_skipped_promos(
    listings: list[AutomationListing],
    *,
    plan_orders_list: tuple[OrderPlan, ...],
    season_factor: float,
    trigger_days: float,
    discount: int,
    scope: AutomationScope,
) -> tuple[SkippedPromo, ...]:
    """Promos an unrestricted rule would apply but this scope excludes."""
    ordered_qty = {
        (order.listing.store_id, order.listing.product_id): order.qty
        for order in plan_orders_list
    }
    updated = [
        replace(
            item,
            stock_qty=item.stock_qty
            + ordered_qty.get((item.store_id, item.product_id), 0),
        )
        for item in listings
    ]
    wanted = plan_promos(
        updated,
        season_factor=season_factor,
        trigger_days=trigger_days,
        discount=discount,
    )
    return tuple(
        SkippedPromo(
            store_id=promo.listing.store_id,
            product_id=promo.listing.product_id,
            name=promo.listing.name,
            unit=promo.listing.unit,
            stock_qty=promo.stock_qty,
            reason="вне области автопромо",
        )
        for promo in wanted
        if not scope.matches(promo.listing)
    )


def _scope_text(
    scope: AutomationScope,
    *,
    store_names: dict[int, str],
    listings: list[AutomationListing],
) -> str:
    parts: list[str] = []
    if scope.store_id is not None:
        parts.append(store_names.get(scope.store_id, f"точка {scope.store_id}"))
    if scope.product_id is not None:
        product_name = next(
            (
                item.name
                for item in listings
                if item.product_id == scope.product_id
            ),
            f"товар {scope.product_id}",
        )
        parts.append(product_name)
    return " · ".join(parts) if parts else "все полки"


def _write_scope_skip_events(
    conn: sqlite3.Connection,
    *,
    day: int,
    skipped_orders: tuple[SkippedOrder, ...],
    skipped_promos: tuple[SkippedPromo, ...],
    order_scope: AutomationScope,
    promo_scope: AutomationScope,
    store_names: dict[int, str],
    listings: list[AutomationListing],
) -> None:
    """Write one idempotent journal summary per scoped rule for the day."""
    if skipped_orders:
        existing = fetch_one(
            conn,
            "SELECT id FROM events WHERE day = ? AND kind = 'system' "
            "AND title = 'Автозаказ пропущен вне области'",
            (day,),
        )
        if existing is None:
            names = ", ".join(
                f"{item.name} — нужно {item.needed_qty} {item.unit}"
                for item in skipped_orders
            )
            _insert_event(
                conn,
                day=day,
                kind="system",
                title="Автозаказ пропущен вне области",
                detail=(
                    "Область автозаказа: "
                    f"{_scope_text(order_scope, store_names=store_names, listings=listings)}. "
                    f"Пропущено: {names}. Такие полки автоматика не докупает."
                ),
            )
    if skipped_promos:
        existing = fetch_one(
            conn,
            "SELECT id FROM events WHERE day = ? AND kind = 'system' "
            "AND title = 'Автопромо пропущено вне области'",
            (day,),
        )
        if existing is None:
            names = ", ".join(item.name for item in skipped_promos)
            _insert_event(
                conn,
                day=day,
                kind="system",
                title="Автопромо пропущено вне области",
                detail=(
                    "Область автопромо: "
                    f"{_scope_text(promo_scope, store_names=store_names, listings=listings)}. "
                    f"Скидка не поставлена: {names}."
                ),
            )


def _load_morning(
    conn: sqlite3.Connection,
) -> tuple[sqlite3.Row, sqlite3.Row, list[sqlite3.Row]]:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise AutomationStateError("game row is missing")
    if str(game["phase"]) != "morning":
        raise AutomationStateError("day is already closed")

    day_row = fetch_one(conn, "SELECT * FROM days WHERE status = 'open'")
    if day_row is None:
        raise AutomationStateError("no open day")

    day = int(day_row["day"])
    if int(game["day"]) != day:
        raise AutomationStateError("open day does not match game day")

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
        raise AutomationStateError("day history has gaps")

    stores = fetch_all(
        conn,
        "SELECT * FROM stores WHERE is_active = 1 ORDER BY id",
    )
    if not stores:
        raise AutomationStateError("no active stores")

    return game, day_row, stores


def _load_listings(conn: sqlite3.Connection) -> list[AutomationListing]:
    rows = fetch_all(
        conn,
        """
        SELECT
            l.store_id,
            l.product_id,
            l.price,
            l.promo_discount,
            l.promo_source,
            l.stock_qty,
            p.sku,
            p.name,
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
        raise AutomationStateError("no active listings")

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
            raise AutomationStateError(
                f"product {product_id} is missing weights: {sorted(missing)}"
            )

    return [
        AutomationListing(
            store_id=int(row["store_id"]),
            product_id=int(row["product_id"]),
            sku=str(row["sku"]),
            name=str(row["name"]),
            unit=str(row["unit"]),
            price=int(row["price"]),
            promo_discount=int(row["promo_discount"]),
            promo_source=(
                str(row["promo_source"]) if row["promo_source"] is not None else None
            ),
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


def _apply_orders(
    conn: sqlite3.Connection,
    *,
    day: int,
    plan_orders: tuple[OrderPlan, ...],
    target_days: float,
    store_names: dict[int, str],
) -> tuple[list[AutomationOrder], list[SkippedOrder]]:
    orders: list[AutomationOrder] = []
    skipped: list[SkippedOrder] = []

    for order in plan_orders:
        listing = order.listing
        needed = order.target_units - order.stock_before

        if order.qty == 0:
            skipped.append(
                SkippedOrder(
                    store_id=listing.store_id,
                    product_id=listing.product_id,
                    name=listing.name,
                    unit=listing.unit,
                    forecast_units=order.forecast_units,
                    target_units=order.target_units,
                    stock_before=order.stock_before,
                    needed_qty=needed,
                    reason="не хватило бюджета",
                )
            )
            continue

        cursor = conn.execute(
            "UPDATE listings SET stock_qty = stock_qty + ? "
            "WHERE store_id = ? AND product_id = ?",
            (order.qty, listing.store_id, listing.product_id),
        )
        if cursor.rowcount != 1:
            raise AutomationStateError(
                f"listing {listing.store_id}:{listing.product_id} disappeared"
            )

        conn.execute(
            """
            INSERT INTO purchases
                (day, store_id, product_id, qty, unit_cost, total_cost, source)
            VALUES (?, ?, ?, ?, ?, ?, 'auto')
            """,
            (
                day,
                listing.store_id,
                listing.product_id,
                order.qty,
                order.unit_cost,
                order.total_cost,
            ),
        )

        detail = (
            f"{store_names.get(listing.store_id, 'Точка')}: прогноз "
            f"{order.forecast_units} {listing.unit}/день, цель "
            f"{target_days:g} дн. → {order.target_units} {listing.unit}. "
            f"Остаток {order.stock_before} → "
            f"{order.stock_before + order.qty}, заказано {order.qty} по "
            f"{order.unit_cost} ₽ = {order.total_cost} ₽."
        )
        if order.budget_limited:
            detail += " Бюджет ограничил заказ."

        _insert_event(
            conn,
            day=day,
            store_id=listing.store_id,
            product_id=listing.product_id,
            kind="purchase",
            title=f"Автозаказ: {listing.name}",
            detail=detail,
            amount=-order.total_cost,
        )
        orders.append(
            AutomationOrder(
                store_id=listing.store_id,
                product_id=listing.product_id,
                name=listing.name,
                unit=listing.unit,
                forecast_units=order.forecast_units,
                target_units=order.target_units,
                stock_before=order.stock_before,
                qty=order.qty,
                unit_cost=order.unit_cost,
                total_cost=order.total_cost,
                budget_limited=order.budget_limited,
            )
        )

        if order.budget_limited:
            skipped.append(
                SkippedOrder(
                    store_id=listing.store_id,
                    product_id=listing.product_id,
                    name=listing.name,
                    unit=listing.unit,
                    forecast_units=order.forecast_units,
                    target_units=order.target_units,
                    stock_before=order.stock_before,
                    needed_qty=needed - order.qty,
                    reason="бюджет покрыл заказ частично",
                )
            )

    limited = [item for item in skipped if item.needed_qty > 0]
    if limited:
        existing = fetch_one(
            conn,
            "SELECT id FROM events WHERE day = ? AND kind = 'system' "
            "AND title = 'Автозаказ ограничен бюджетом'",
            (day,),
        )
        if existing is not None:
            return orders, skipped

        parts = ", ".join(
            f"{item.name} — нужно ещё {item.needed_qty} {item.unit}"
            for item in limited
        )
        _insert_event(
            conn,
            day=day,
            kind="system",
            title="Автозаказ ограничен бюджетом",
            detail=(
                f"Свободные деньги после аренды и резерва кассы закончились: {parts}. "
                f"Увеличьте бюджет или уменьшите цель по дням."
            ),
        )

    return orders, skipped


def _write_order_money(conn: sqlite3.Connection, day: int, total: int) -> None:
    purchased = _purchases_cost(conn, day)
    cursor = conn.execute(
        "UPDATE days SET purchases_cost = ? WHERE day = ? AND status = 'open'",
        (purchased, day),
    )
    if cursor.rowcount != 1:
        raise AutomationStateError(f"day {day} is no longer open")

    cursor = conn.execute(
        "UPDATE game SET cash = cash - ?, updated_at = datetime('now') "
        "WHERE id = 1",
        (total,),
    )
    if cursor.rowcount != 1:
        raise AutomationStateError("game row is missing")


def _apply_promos(
    conn: sqlite3.Connection,
    *,
    day: int,
    plan_promos: tuple[PromoPlan, ...],
    trigger_days: float,
    store_names: dict[int, str],
) -> list[AutomationPromo]:
    results: list[AutomationPromo] = []

    for promo in plan_promos:
        listing = promo.listing
        cursor = conn.execute(
            "UPDATE listings SET promo_discount = ?, promo_source = 'auto' "
            "WHERE store_id = ? AND product_id = ? AND promo_discount = 0",
            (promo.new_discount, listing.store_id, listing.product_id),
        )
        if cursor.rowcount != 1:
            raise AutomationStateError(
                f"listing {listing.store_id}:{listing.product_id} already has a promo"
            )

        _insert_event(
            conn,
            day=day,
            store_id=listing.store_id,
            product_id=listing.product_id,
            kind="promo",
            title=f"Автопромо {promo.new_discount}%: {listing.name}",
            detail=(
                f"{store_names.get(listing.store_id, 'Точка')}: запас "
                f"{promo.stock_qty} {listing.unit} при прогнозе "
                f"{promo.forecast_units} {listing.unit}/день — "
                f"{promo.stock_days:.1f} дн. Порог {trigger_days:g} дн. "
                f"Цена {promo.old_price} → {promo.new_price} ₽, "
                f"скидка {promo.new_discount}% на день."
            ),
            old_value=float(promo.old_discount),
            new_value=float(promo.new_discount),
        )
        results.append(
            AutomationPromo(
                store_id=listing.store_id,
                product_id=listing.product_id,
                name=listing.name,
                unit=listing.unit,
                stock_qty=promo.stock_qty,
                forecast_units=promo.forecast_units,
                stock_days=promo.stock_days,
                old_discount=promo.old_discount,
                new_discount=promo.new_discount,
                old_price=promo.old_price,
                new_price=promo.new_price,
            )
        )

    return results


def _insert_event(
    conn: sqlite3.Connection,
    *,
    day: int,
    kind: str,
    title: str,
    detail: str,
    store_id: int | None = None,
    product_id: int | None = None,
    old_value: float | None = None,
    new_value: float | None = None,
    amount: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO events
            (day, store_id, kind, title, detail, product_id, old_value,
             new_value, amount)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            day,
            store_id,
            kind,
            title,
            detail,
            product_id,
            old_value,
            new_value,
            amount,
        ),
    )
