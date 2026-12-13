"""Read and update the morning management screen."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.demand import FACTORS, apply_discount, forecast_units
from app.formatting import format_money
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState
from app.services.ledger import (
    event_fees_for_day,
    investments_for_day,
    live_demand_snapshot,
)
from app.services.owner import withdrawn_for_day

PROMO_DISCOUNTS = (0, 5, 10, 15)
PROMO_SOURCE_LABELS = {"manual": "ручное", "auto": "авто"}
EVENT_KIND_LABELS = {
    "day": "Итог дня",
    "progress": "Развитие",
    "promo": "Промо",
    "purchase": "Закупка",
    "price": "Цена",
    "system": "Система",
    "weight": "Модель",
    "owner": "Владелец",
    "automation": "Автоматизация",
    "event": "Событие",
    "goal": "Итог партии",
    "catalog": "Каталог",
    "sale": "Продажа",
}


class ManagementError(RuntimeError):
    """Base class for management action failures."""


class ManagementStateError(ManagementError):
    """The database is not in a state where shelves can be managed."""


class ManagementInputError(ManagementError):
    """A submitted purchase, price, or promo value is invalid."""


@dataclass(frozen=True)
class ActionResult:
    """One successful manual action and its journal record."""

    event_id: int
    listing_id: int
    kind: str
    title: str
    detail: str
    amount: int | None
    cash_after: int


@dataclass(frozen=True)
class ManageRow:
    """One editable listing on the management screen."""

    listing_id: int
    store_id: int
    store_name: str
    product_id: int
    sku: str
    name: str
    category: str
    unit: str
    cost: int
    price: int
    effective_price: int
    promo_discount: int
    promo_source: str | None
    promo_label: str
    stock_qty: int
    forecast_units: int
    expected_units: int
    expected_revenue: int
    unit_margin: int
    margin_percent: int
    stock_days: float | None
    shortfall_units: int
    recommended_qty: int
    status: str
    status_label: str
    status_note: str


@dataclass(frozen=True)
class ManagementTotals:
    """Money and shelf totals for the management header."""

    sku_count: int
    stock_units: int
    stock_cost: int
    forecast_units: int
    expected_revenue: int
    expected_gross: int
    promo_count: int
    low_stock_count: int
    cash: int
    rent: int
    budget: int
    margin_percent: int


@dataclass(frozen=True)
class ManagementEvent:
    """One recent journal entry shown beside the shelves."""

    id: int
    day: int
    kind: str
    kind_label: str
    title: str
    detail: str
    amount: int | None


@dataclass(frozen=True)
class ManageOption:
    """One select option for the management filters."""

    value: str
    label: str


@dataclass(frozen=True)
class ManagementView:
    """Everything the management template renders."""

    shell: LayoutState
    rows: tuple[ManageRow, ...]
    totals: ManagementTotals
    events: tuple[ManagementEvent, ...]
    season_label: str
    season_factor: float
    can_edit: bool
    closed_note: str
    query: str = ""
    store_id: int | None = None
    status: str | None = None
    store_options: tuple[ManageOption, ...] = ()


@dataclass(frozen=True)
class _Listing:
    listing_id: int
    store_id: int
    store_name: str
    product_id: int
    name: str
    unit: str
    cost: int
    price: int
    promo_discount: int
    promo_source: str | None
    stock_qty: int


def load_management(
    db_path: str | Path | None = None,
    *,
    event_limit: int = 8,
    query: str = "",
    store_id: int | None = None,
    status: str | None = None,
) -> ManagementView:
    """Build the management projection without changing any state."""
    if isinstance(event_limit, bool) or not isinstance(event_limit, int) or event_limit < 0:
        raise ValueError("event_limit must be a non-negative integer")
    normalized_query = query.strip()
    normalized_store_id = (
        store_id
        if isinstance(store_id, int) and not isinstance(store_id, bool) and store_id >= 1
        else None
    )
    normalized_status = status if status in {"ok", "low", "out"} else None

    path = resolve_db_path(db_path)

    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise ManagementStateError("game row is missing")
        day_row = _load_day(conn, game)
        stores = fetch_all(
            conn,
            "SELECT * FROM stores WHERE is_active = 1 ORDER BY id",
        )
        if not stores:
            raise ManagementStateError("no active stores")

        rows = _load_rows(conn)
        events = _load_events(conn, limit=event_limit)
        weights = _load_weights(conn)

        manage_rows = tuple(
            _build_row(
                row,
                weights.get(int(row["product_id"]), {}),
                float(day_row["season_factor"]),
            )
            for row in rows
        )
        if normalized_query or normalized_store_id is not None or normalized_status:
            needle = normalized_query.casefold()

            def _matches(row: ManageRow) -> bool:
                if normalized_store_id is not None and row.store_id != normalized_store_id:
                    return False
                if normalized_status is not None and row.status != normalized_status:
                    return False
                if needle:
                    haystack = (
                        f"{row.name} {row.sku} {row.category} {row.store_name}"
                    ).casefold()
                    return needle in haystack
                return True

            manage_rows = tuple(row for row in manage_rows if _matches(row))
        rent = sum(int(store["rent_per_day"]) for store in stores)
        cash = int(game["cash"])
        forecast_revenue = sum(row.expected_revenue for row in manage_rows)
        expected_gross = sum(
            row.expected_units * (row.effective_price - row.cost) for row in manage_rows
        )
        margin_percent = (
            round(expected_gross * 100 / forecast_revenue) if forecast_revenue > 0 else 0
        )
        totals = ManagementTotals(
            sku_count=len({row.product_id for row in manage_rows}),
            stock_units=sum(row.stock_qty for row in manage_rows),
            stock_cost=sum(row.stock_qty * row.cost for row in manage_rows),
            forecast_units=sum(row.forecast_units for row in manage_rows),
            expected_revenue=forecast_revenue,
            expected_gross=expected_gross,
            promo_count=sum(1 for row in manage_rows if row.promo_discount > 0),
            low_stock_count=sum(1 for row in manage_rows if row.status != "ok"),
            cash=cash,
            rent=rent,
            budget=max(0, cash - rent),
            margin_percent=margin_percent,
        )

    can_edit = str(game["phase"]) == "morning" and str(game["outcome"]) == "active"
    shell = LayoutState(
        day=int(game["day"]),
        phase=str(game["phase"]),
        phase_label=PHASE_LABELS.get(str(game["phase"]), str(game["phase"])),
        cash=cash,
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(store["name"]) for store in stores),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )
    return ManagementView(
        shell=shell,
        rows=manage_rows,
        totals=totals,
        events=events,
        season_label=str(day_row["season_label"]),
        season_factor=float(day_row["season_factor"]),
        can_edit=can_edit,
        closed_note=(
            ""
            if can_edit
            else (
                "Партия завершена. Полки доступны только для просмотра; "
                "начните новую партию на дашборде."
                if str(game["outcome"]) != "active"
                else "День закрыт. Закупка, цены и промо откроются с новым утром."
            )
        ),
        query=normalized_query,
        store_id=normalized_store_id,
        status=normalized_status,
        store_options=tuple(
            ManageOption(value=str(store["id"]), label=str(store["name"]))
            for store in stores
        ),
    )


def purchase(
    db_path: str | Path | None,
    listing_id: int,
    qty: int,
) -> ActionResult:
    """Buy stock for one listing and record the spend."""
    path = resolve_db_path(db_path)
    quantity = _positive_int(qty)
    shelf_id = _positive_int(listing_id)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game, day_row, stores = _load_morning(conn)
        listing = _load_listing(conn, shelf_id)
        day = int(day_row["day"])
        cash = int(game["cash"])
        rent = sum(int(store["rent_per_day"]) for store in stores)
        purchases_cost = _purchases_cost(conn, day)
        withdrawn = withdrawn_for_day(conn, day)
        investments = investments_for_day(conn, day)
        event_fees = event_fees_for_day(conn, day)
        _check_cash(
            day, day_row, cash, purchases_cost, withdrawn, investments, event_fees
        )

        unit_cost = _positive_cost(listing.cost)
        total = unit_cost * quantity
        budget = max(0, cash - rent)
        if total > budget:
            raise ManagementInputError(
                f"Не хватает денег: закупка стоит {format_money(total)} ₽, "
                f"доступно {format_money(budget)} ₽ после резерва аренды "
                f"{format_money(rent)} ₽."
            )

        stock_before = int(listing.stock_qty)
        conn.execute(
            "UPDATE listings SET stock_qty = stock_qty + ? WHERE id = ?",
            (quantity, shelf_id),
        )
        conn.execute(
            """
            INSERT INTO purchases
                (day, store_id, product_id, qty, unit_cost, total_cost, source)
            VALUES (?, ?, ?, ?, ?, ?, 'manual')
            """,
            (day, listing.store_id, listing.product_id, quantity, unit_cost, total),
        )
        purchases_cost += total
        cursor = conn.execute(
            "UPDATE days SET purchases_cost = ? WHERE day = ? AND status = 'open'",
            (purchases_cost, day),
        )
        if cursor.rowcount != 1:
            raise ManagementStateError(f"day {day} is no longer open")

        cash_after = cash - total
        cursor = conn.execute(
            "UPDATE game SET cash = ?, updated_at = datetime('now') WHERE id = 1",
            (cash_after,),
        )
        if cursor.rowcount != 1:
            raise ManagementStateError("game row is missing")

        detail = (
            f"{listing.store_name}: остаток {stock_before} → "
            f"{stock_before + quantity}, куплено {quantity} {listing.unit} "
            f"по {format_money(unit_cost)} ₽ = {format_money(total)} ₽. "
            f"Касса после закупки {format_money(cash_after)} ₽, "
            f"из них на аренду {format_money(rent)} ₽."
        )
        event_id = _insert_event(
            conn,
            day=day,
            store_id=listing.store_id,
            product_id=listing.product_id,
            kind="purchase",
            title=f"Закупка: {listing.name}",
            detail=detail,
            amount=-total,
        )
        return ActionResult(
            event_id=event_id,
            listing_id=shelf_id,
            kind="purchase",
            title=f"Закупка: {listing.name}",
            detail=detail,
            amount=-total,
            cash_after=cash_after,
        )


def set_price(
    db_path: str | Path | None,
    listing_id: int,
    price: int,
) -> ActionResult:
    """Change the shelf price and record the new margin."""
    path = resolve_db_path(db_path)
    new_price = _positive_int(price)
    shelf_id = _positive_int(listing_id)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game, day_row, _ = _load_morning(conn)
        if live_demand_snapshot(conn, int(day_row["day"])):
            raise ManagementInputError(
                "День уже открыт для покупателей: цены зафиксированы до вечера."
            )
        listing = _load_listing(conn, shelf_id)
        if new_price == listing.price:
            raise ManagementInputError(f"Цена уже {format_money(new_price)} ₽.")

        effective = apply_discount(new_price, listing.promo_discount)
        unit_margin = effective - listing.cost
        margin_percent = round(unit_margin * 100 / effective) if effective > 0 else 0
        conn.execute(
            "UPDATE listings SET price = ? WHERE id = ?",
            (new_price, shelf_id),
        )
        conn.execute("UPDATE game SET updated_at = datetime('now') WHERE id = 1")

        promo_note = ""
        if listing.promo_discount > 0:
            promo_note = (
                f" Скидка {listing.promo_discount}% сохраняется, "
                f"эффективная цена {format_money(effective)} ₽."
            )
        else:
            promo_note = (
                f" Промо нет, эффективная цена {format_money(effective)} ₽."
            )
        margin_note = (
            f" Маржа {format_money(unit_margin)} ₽ с единицы ({margin_percent}%)."
            if unit_margin >= 0
            else f" Цена ниже закупки на {format_money(abs(unit_margin))} ₽ "
            f"({margin_percent}%)."
        )
        detail = (
            f"{listing.store_name}: цена {format_money(listing.price)} → "
            f"{format_money(new_price)} ₽.{promo_note}{margin_note}"
        )
        event_id = _insert_event(
            conn,
            day=int(day_row["day"]),
            store_id=listing.store_id,
            product_id=listing.product_id,
            kind="price",
            title=f"Цена: {listing.name}",
            detail=detail,
            old_value=float(listing.price),
            new_value=float(new_price),
        )
        return ActionResult(
            event_id=event_id,
            listing_id=shelf_id,
            kind="price",
            title=f"Цена: {listing.name}",
            detail=detail,
            amount=None,
            cash_after=int(game["cash"]),
        )


def set_promo(
    db_path: str | Path | None,
    listing_id: int,
    discount: int,
) -> ActionResult:
    """Apply or clear a manual promo on one listing."""
    path = resolve_db_path(db_path)
    shelf_id = _positive_int(listing_id)
    if isinstance(discount, bool) or discount not in PROMO_DISCOUNTS:
        raise ManagementInputError("Скидка должна быть 0, 5, 10 или 15%.")

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game, day_row, _ = _load_morning(conn)
        if live_demand_snapshot(conn, int(day_row["day"])):
            raise ManagementInputError(
                "День уже открыт для покупателей: промо зафиксированы до вечера."
            )
        listing = _load_listing(conn, shelf_id)
        if discount == listing.promo_discount and (
            discount == 0 or listing.promo_source == "manual"
        ):
            raise ManagementInputError("Такая скидка уже стоит.")

        old_effective = apply_discount(listing.price, listing.promo_discount)
        new_effective = apply_discount(listing.price, discount)
        source = "manual" if discount > 0 else None
        conn.execute(
            "UPDATE listings SET promo_discount = ?, promo_source = ? WHERE id = ?",
            (discount, source, shelf_id),
        )
        conn.execute("UPDATE game SET updated_at = datetime('now') WHERE id = 1")

        old_label = _promo_text(listing.promo_discount, listing.promo_source)
        new_label = _promo_text(discount, source)
        title = (
            f"Промо снято: {listing.name}"
            if discount == 0
            else f"Промо {discount}%: {listing.name}"
        )
        detail = (
            f"{listing.store_name}: {old_label} → {new_label}. "
            f"Цена {format_money(old_effective)} → {format_money(new_effective)} ₽ "
            f"при базовой {format_money(listing.price)} ₽. "
            f"Остаток {listing.stock_qty} {listing.unit}."
        )
        event_id = _insert_event(
            conn,
            day=int(day_row["day"]),
            store_id=listing.store_id,
            product_id=listing.product_id,
            kind="promo",
            title=title,
            detail=detail,
            old_value=float(listing.promo_discount),
            new_value=float(discount),
        )
        return ActionResult(
            event_id=event_id,
            listing_id=shelf_id,
            kind="promo",
            title=title,
            detail=detail,
            amount=None,
            cash_after=int(game["cash"]),
        )


def _load_day(conn: sqlite3.Connection, game: sqlite3.Row) -> sqlite3.Row:
    if str(game["phase"]) == "morning":
        day_row = fetch_one(conn, "SELECT * FROM days WHERE status = 'open'")
        if day_row is None:
            raise ManagementStateError("no open day")
    else:
        day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (game["day"],))
        if day_row is None:
            raise ManagementStateError("current day is missing")
    if int(day_row["day"]) != int(game["day"]):
        raise ManagementStateError("open day does not match game day")
    return day_row


def _load_morning(
    conn: sqlite3.Connection,
) -> tuple[sqlite3.Row, sqlite3.Row, list[sqlite3.Row]]:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise ManagementStateError("game row is missing")
    if str(game["phase"]) != "morning":
        raise ManagementStateError("day is already closed")
    if str(game["outcome"]) != "active":
        raise ManagementStateError(
            "Партия завершена. Начните новую партию, чтобы менять полки."
        )
    day_row = fetch_one(conn, "SELECT * FROM days WHERE status = 'open'")
    if day_row is None:
        raise ManagementStateError("no open day")
    if int(day_row["day"]) != int(game["day"]):
        raise ManagementStateError("open day does not match game day")
    stores = fetch_all(conn, "SELECT * FROM stores WHERE is_active = 1 ORDER BY id")
    if not stores:
        raise ManagementStateError("no active stores")
    return game, day_row, stores


def _load_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = fetch_all(
        conn,
        """
        SELECT
            l.id AS listing_id,
            l.store_id,
            l.product_id,
            l.price,
            l.promo_discount,
            l.promo_source,
            l.stock_qty,
            p.sku,
            p.name,
            p.category,
            p.unit,
            p.cost,
            p.ref_price,
            p.base_demand,
            p.elasticity,
            s.name AS store_name,
            s.traffic
        FROM listings AS l
        JOIN products AS p ON p.id = l.product_id
        JOIN stores AS s ON s.id = l.store_id
        WHERE s.is_active = 1 AND p.is_active = 1
        ORDER BY s.id, p.id
        """,
    )
    if not rows:
        raise ManagementStateError("no active listings")
    return rows


def _load_listing(conn: sqlite3.Connection, listing_id: int) -> _Listing:
    row = fetch_one(
        conn,
        """
        SELECT
            l.id AS listing_id,
            l.store_id,
            l.product_id,
            l.price,
            l.promo_discount,
            l.promo_source,
            l.stock_qty,
            p.name,
            p.unit,
            p.cost,
            s.name AS store_name,
            s.is_active AS store_active,
            p.is_active AS product_active
        FROM listings AS l
        JOIN products AS p ON p.id = l.product_id
        JOIN stores AS s ON s.id = l.store_id
        WHERE l.id = ?
        """,
        (listing_id,),
    )
    if row is None:
        raise ManagementInputError(f"Полка {listing_id} не найдена.")
    if int(row["store_active"]) != 1 or int(row["product_active"]) != 1:
        raise ManagementStateError("listing belongs to an inactive store or product.")
    return _Listing(
        listing_id=int(row["listing_id"]),
        store_id=int(row["store_id"]),
        store_name=str(row["store_name"]),
        product_id=int(row["product_id"]),
        name=str(row["name"]),
        unit=str(row["unit"]),
        cost=int(row["cost"]),
        price=int(row["price"]),
        promo_discount=int(row["promo_discount"]),
        promo_source=(
            str(row["promo_source"]) if row["promo_source"] is not None else None
        ),
        stock_qty=int(row["stock_qty"]),
    )


def _load_weights(conn: sqlite3.Connection) -> dict[int, dict[str, float]]:
    rows = fetch_all(conn, "SELECT product_id, factor, value FROM weights")
    weights: dict[int, dict[str, float]] = {}
    for row in rows:
        product_id = int(row["product_id"])
        weights.setdefault(product_id, {})[str(row["factor"])] = float(row["value"])
    return weights


def _build_row(
    row: sqlite3.Row,
    weights: dict[str, float],
    season_factor: float,
) -> ManageRow:
    product_id = int(row["product_id"])
    missing = set(FACTORS) - set(weights)
    if missing:
        raise ManagementStateError(
            f"product {product_id} is missing weights: {sorted(missing)}"
        )

    stock_qty = int(row["stock_qty"])
    price = int(row["price"])
    cost = int(row["cost"])
    effective = apply_discount(price, int(row["promo_discount"]))
    forecast = forecast_units(
        base_demand=float(row["base_demand"]),
        traffic=float(row["traffic"]),
        effective_price=effective,
        ref_price=int(row["ref_price"]),
        elasticity=float(row["elasticity"]),
        season_factor=season_factor,
        promo_discount=int(row["promo_discount"]),
        stock_qty=stock_qty,
        weights=weights,
    )
    expected = min(stock_qty, forecast)
    shortfall = max(0, forecast - stock_qty)
    unit_margin = effective - cost
    margin_percent = round(unit_margin * 100 / effective) if effective > 0 else 0
    status, status_label, status_note = _status(stock_qty, forecast, str(row["unit"]))
    return ManageRow(
        listing_id=int(row["listing_id"]),
        store_id=int(row["store_id"]),
        store_name=str(row["store_name"]),
        product_id=product_id,
        sku=str(row["sku"]),
        name=str(row["name"]),
        category=str(row["category"]),
        unit=str(row["unit"]),
        cost=cost,
        price=price,
        effective_price=effective,
        promo_discount=int(row["promo_discount"]),
        promo_source=(
            str(row["promo_source"]) if row["promo_source"] is not None else None
        ),
        promo_label=_promo_text(
            int(row["promo_discount"]),
            str(row["promo_source"]) if row["promo_source"] is not None else None,
        ),
        stock_qty=stock_qty,
        forecast_units=forecast,
        expected_units=expected,
        expected_revenue=expected * effective,
        unit_margin=unit_margin,
        margin_percent=margin_percent,
        stock_days=(stock_qty / forecast) if forecast > 0 else None,
        shortfall_units=shortfall,
        recommended_qty=shortfall,
        status=status,
        status_label=status_label,
        status_note=status_note,
    )


def _status(stock_qty: int, forecast: int, unit: str) -> tuple[str, str, str]:
    if stock_qty == 0:
        return "out", "нет в наличии", "закупите"
    if stock_qty < forecast:
        return "low", "риск дефицита", f"не хватит {forecast - stock_qty} {unit}"
    return "ok", "запас", ""


def _load_events(conn: sqlite3.Connection, *, limit: int) -> tuple[ManagementEvent, ...]:
    rows = fetch_all(
        conn,
        "SELECT id, day, kind, title, detail, amount FROM events "
        "ORDER BY day DESC, id DESC LIMIT ?",
        (limit,),
    )
    return tuple(
        ManagementEvent(
            id=int(row["id"]),
            day=int(row["day"]),
            kind=str(row["kind"]),
            kind_label=EVENT_KIND_LABELS.get(str(row["kind"]), str(row["kind"])),
            title=str(row["title"]),
            detail=str(row["detail"]),
            amount=int(row["amount"]) if row["amount"] is not None else None,
        )
        for row in rows
    )


def _purchases_cost(conn: sqlite3.Connection, day: int) -> int:
    row = fetch_one(
        conn,
        "SELECT COALESCE(SUM(total_cost), 0) AS total FROM purchases WHERE day = ?",
        (day,),
    )
    return 0 if row is None else int(row["total"])


def _check_cash(
    day: int,
    day_row: sqlite3.Row,
    cash: int,
    purchases_cost: int,
    withdrawn: int,
    investments: int = 0,
    event_fees: int = 0,
) -> None:
    expected = (
        int(day_row["start_cash"])
        - purchases_cost
        - investments
        - event_fees
        - withdrawn
    )
    if cash != expected:
        raise ManagementStateError(
            f"Сверка кассы не сошлась перед днём {day}: в кассе {cash} ₽, "
            f"по журналу {expected} ₽ "
            f"(старт {int(day_row['start_cash'])} ₽ − закупки "
            f"{purchases_cost} ₽ − инвестиции {investments} ₽ "
            f"− события {event_fees} ₽ "
            f"− владельцу {withdrawn} ₽)."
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
    old_value: float | None = None,
    new_value: float | None = None,
    amount: int | None = None,
) -> int:
    cursor = conn.execute(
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
    return int(cursor.lastrowid)


def _promo_text(discount: int, source: str | None) -> str:
    if discount == 0:
        return "без промо"
    source_label = PROMO_SOURCE_LABELS.get(source or "", "ручное")
    return f"скидка {discount}% ({source_label})"


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ManagementInputError("Значение должно быть положительным целым числом.")
    return value


def _positive_cost(value: int) -> int:
    if value < 0:
        raise ManagementStateError("product cost is negative")
    return value
