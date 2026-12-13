"""Read-only projections for the morning dashboard."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.demand import FACTORS, apply_discount, forecast_units
from app.domain.goal import GoalProgress, goal_progress
from app.domain.progression import (
    LEVEL_RULES,
    MAX_LEVEL,
    POINT_RENT,
    POINT_TRAFFIC,
    SHOP_RENT,
    SHOP_TRAFFIC,
)
from app.formatting import format_money, format_ru_number
from app.services.acceptance import AcceptanceView, load_acceptance_locked
from app.services.daily_events import DailyEventView, load_daily_event_locked
from app.services.ledger import trading_totals
from app.services.live_day import LiveDayView, load_live_day_locked
from app.services.owner import OwnerView, load_owner_view
from app.services.tutorial import TutorialView, load_tutorial_locked

PHASE_LABELS = {"morning": "Утро", "evening": "Вечер"}
LEVEL_LABELS = {1: "Ларёк", 2: "Магазин", 3: "Сеть"}
STORE_KIND_LABELS = {"stall": "Ларёк", "shop": "Магазин", "point": "Точка"}
NEXT_LEVEL_TITLES = {1: "Магазин", 2: "Вторая точка"}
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


class DashboardError(RuntimeError):
    """Base class for dashboard projection failures."""


class DashboardStateError(DashboardError):
    """The database is not in a state where the dashboard can be shown."""


@dataclass(frozen=True)
class LayoutState:
    """Values repeated in the global header on every screen."""

    day: int
    phase: str
    phase_label: str
    cash: int
    level: int
    level_label: str
    store_names: tuple[str, ...]
    season_label: str
    outcome: str = "active"
    outcome_day: int | None = None
    goal_day: int = 26
    goal_cash: int = 100_000


@dataclass(frozen=True)
class StoreView:
    """One active store as shown on the dashboard."""

    id: int
    name: str
    kind: str
    kind_label: str
    traffic: float
    rent: int
    sku_count: int
    stock_units: int
    stock_cost: int
    promo_count: int
    expected_revenue: int
    forecast_units: int = 0
    yesterday_sold_units: int = 0
    yesterday_lost_units: int = 0
    shoppers_expected: int = 0
    shoppers_bought: int = 0
    shoppers_lost: int = 0


@dataclass(frozen=True)
class ProductView:
    """Aggregated product row across active stores."""

    product_id: int
    sku: str
    name: str
    category: str
    unit: str
    price_min: int
    price_max: int
    effective_price_min: int
    effective_price_max: int
    has_promo: bool
    promo_discount: int
    promo_label: str
    promo_source_label: str
    stock_qty: int
    forecast_units: int
    expected_units: int
    expected_revenue: int
    expected_gross: int
    stock_cost: int
    retail_value: int
    shortfall_units: int
    risk_revenue: int
    store_count: int
    stock_status: str
    status_label: str
    status_note: str


@dataclass(frozen=True)
class DashboardTotals:
    """Totals for the shelf, money, and risk cards."""

    sku_count: int
    stock_units: int
    stock_cost: int
    retail_value: int
    forecast_units: int
    expected_units: int
    expected_revenue: int
    expected_gross: int
    promo_count: int
    low_stock_count: int
    out_of_stock_count: int
    risk_units: int
    risk_revenue: int
    rent: int
    expected_net: int
    cash_after_day: int
    margin_percent: int


@dataclass(frozen=True)
class LevelStep:
    """One level in the progression track."""

    level: int
    label: str
    state: str


@dataclass(frozen=True)
class ProgressCriterion:
    """One progression requirement with its current progress."""

    key: str
    label: str
    current: int
    target: int
    kind: str
    met: bool
    percent: int


@dataclass(frozen=True)
class ProgressView:
    """Current level and requirements for the next one."""

    level: int
    level_label: str
    is_max: bool
    levels: tuple[LevelStep, ...]
    target_title: str
    min_day: int
    min_cash: int
    day_met: bool
    cash_met: bool
    days_left: int
    cash_left: int
    day_percent: int
    cash_percent: int
    perk: str
    fee: int = 0
    can_buy: bool = False
    criteria: tuple[ProgressCriterion, ...] = ()


@dataclass(frozen=True)
class EventView:
    """One journal entry shown on the dashboard."""

    id: int
    day: int
    kind: str
    kind_label: str
    title: str
    detail: str
    amount: int | None


@dataclass(frozen=True)
class YesterdayView:
    """Compact result of the previous closed day."""

    day: int
    season_label: str
    revenue: int
    net_profit: int
    sold_units: int
    lost_units: int
    lost_revenue: int


@dataclass(frozen=True)
class DashboardView:
    """Everything the dashboard template renders."""

    shell: LayoutState
    stores: tuple[StoreView, ...]
    products: tuple[ProductView, ...]
    totals: DashboardTotals
    progress: ProgressView
    owner: OwnerView
    events: tuple[EventView, ...]
    yesterday: YesterdayView | None
    yesterday_title: str
    season_label: str
    season_factor: float
    open_day: bool
    goal: GoalProgress | None = None
    pending_event: DailyEventView | None = None
    tutorial: TutorialView | None = None
    live: LiveDayView | None = None
    acceptance: AcceptanceView | None = None
    toast_event: EventView | None = None

    @property
    def headline(self) -> str:
        """A store name for a single point, or a network summary."""
        if len(self.stores) == 1:
            return self.stores[0].name
        return f"Сеть из {len(self.stores)} точек"


@dataclass(frozen=True)
class _ComputedListing:
    """A listing enriched with the morning demand forecast."""

    store_id: int
    product_id: int
    sku: str
    name: str
    category: str
    unit: str
    price: int
    promo_discount: int
    promo_source: str | None
    stock_qty: int
    cost: int
    effective_price: int
    forecast_units: int
    expected_units: int
    expected_revenue: int
    expected_gross: int
    stock_cost: int
    retail_value: int


def load_dashboard(
    db_path: str | Path | None = None,
    *,
    event_limit: int = 6,
) -> DashboardView:
    """Build the dashboard projection from SQLite without changing state."""
    if isinstance(event_limit, bool) or not isinstance(event_limit, int) or event_limit < 0:
        raise ValueError("event_limit must be a non-negative integer")

    path = resolve_db_path(db_path)

    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise DashboardStateError("game row is missing")

        day_row = _load_day(conn, game)
        stores = fetch_all(
            conn,
            "SELECT * FROM stores WHERE is_active = 1 ORDER BY id",
        )
        if not stores:
            raise DashboardStateError("no active stores")

        listings = _load_listings(conn)
        product_ids = sorted({int(item["product_id"]) for item in listings})
        weights = _load_weights(conn, product_ids)
        season_factor = float(day_row["season_factor"])
        computed = _compute_listings(
            listings,
            weights=weights,
            season_factor=season_factor,
        )
        products = _build_products(computed)
        totals = _build_totals(
            computed,
            products,
            stores=stores,
            cash=int(game["cash"]),
        )
        events = _load_events(conn, limit=event_limit)
        yesterday, yesterday_title, yesterday_by_store = _load_yesterday(
            conn,
            day=int(game["day"]),
            phase=str(game["phase"]),
        )
        store_views = _build_stores(
            stores,
            computed,
            yesterday_by_store=yesterday_by_store,
        )
        pending_event = load_daily_event_locked(
            conn,
            int(game["day"]),
            pending_only=True,
        )
        tutorial = load_tutorial_locked(conn)
        live = load_live_day_locked(conn, int(game["day"]))
        acceptance = load_acceptance_locked(conn)
        rent = sum(int(store["rent_per_day"]) for store in stores)
        owner = load_owner_view(
            conn,
            day=int(game["day"]),
            cash=int(game["cash"]),
            rent=rent,
            phase=str(game["phase"]),
        )
        revenue_total, sold_total, net_profit_total = trading_totals(conn)

    shell = LayoutState(
        day=int(game["day"]),
        phase=str(game["phase"]),
        phase_label=PHASE_LABELS.get(str(game["phase"]), str(game["phase"])),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(store.name for store in store_views),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )
    return DashboardView(
        shell=shell,
        stores=store_views,
        products=products,
        totals=totals,
        progress=_build_progress(
            level=int(game["level"]),
            day=int(game["day"]),
            cash=int(game["cash"]),
            phase=str(game["phase"]),
            outcome=str(game["outcome"]),
            revenue=revenue_total,
            sold=sold_total,
            net_profit=net_profit_total,
        ),
        owner=owner,
        events=events,
        yesterday=yesterday,
        yesterday_title=yesterday_title,
        season_label=str(day_row["season_label"]),
        season_factor=season_factor,
        open_day=str(day_row["status"]) == "open" and str(game["phase"]) == "morning",
        goal=goal_progress(
            day=int(game["day"]),
            cash=int(game["cash"]),
            level=int(game["level"]),
            outcome=str(game["outcome"]),
            outcome_day=game["outcome_day"],
            goal_day=int(game["goal_day"]),
            goal_cash=int(game["goal_cash"]),
        ),
        pending_event=pending_event,
        tutorial=tutorial,
        live=live,
        acceptance=acceptance,
        toast_event=next(
            (
                event
                for event in events
                if event.day == int(game["day"])
                and (
                    event.kind in {"sale", "goal", "progress", "event"}
                    or event.title.startswith("Автозаказ")
                )
            ),
            None,
        ),
    )


def _load_day(conn: sqlite3.Connection, game: sqlite3.Row) -> sqlite3.Row:
    phase = str(game["phase"])
    if phase == "morning":
        day_row = fetch_one(conn, "SELECT * FROM days WHERE status = 'open'")
        if day_row is None:
            raise DashboardStateError("no open day")
    elif phase == "evening":
        day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (game["day"],))
        if day_row is None:
            raise DashboardStateError("current day is missing")
        if str(day_row["status"]) != "closed":
            raise DashboardStateError("evening day is not closed")
    else:
        raise DashboardStateError("unknown game phase")

    if int(day_row["day"]) != int(game["day"]):
        raise DashboardStateError("open day does not match game day")
    return day_row


def _load_listings(conn: sqlite3.Connection) -> list[sqlite3.Row]:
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
        raise DashboardStateError("no active listings")
    return rows


def _load_weights(
    conn: sqlite3.Connection,
    product_ids: list[int],
) -> dict[int, dict[str, float]]:
    placeholders = ", ".join("?" for _ in product_ids)
    rows = fetch_all(
        conn,
        f"SELECT product_id, factor, value FROM weights "
        f"WHERE product_id IN ({placeholders})",
        product_ids,
    )
    weights: dict[int, dict[str, float]] = {
        product_id: {} for product_id in product_ids
    }
    for row in rows:
        weights[int(row["product_id"])][str(row["factor"])] = float(row["value"])

    for product_id, values in weights.items():
        missing = set(FACTORS) - set(values)
        if missing:
            raise DashboardStateError(
                f"product {product_id} is missing weights: {sorted(missing)}"
            )
    return weights


def _compute_listings(
    listings: list[sqlite3.Row],
    *,
    weights: dict[int, dict[str, float]],
    season_factor: float,
) -> list[_ComputedListing]:
    computed: list[_ComputedListing] = []
    for row in listings:
        stock_qty = int(row["stock_qty"])
        effective_price = apply_discount(
            int(row["price"]),
            int(row["promo_discount"]),
        )
        forecast = forecast_units(
            base_demand=float(row["base_demand"]),
            traffic=float(row["traffic"]),
            effective_price=effective_price,
            ref_price=int(row["ref_price"]),
            elasticity=float(row["elasticity"]),
            season_factor=season_factor,
            promo_discount=int(row["promo_discount"]),
            stock_qty=stock_qty,
            weights=weights[int(row["product_id"])],
        )
        expected_units = min(stock_qty, forecast)
        computed.append(
            _ComputedListing(
                store_id=int(row["store_id"]),
                product_id=int(row["product_id"]),
                sku=str(row["sku"]),
                name=str(row["name"]),
                category=str(row["category"]),
                unit=str(row["unit"]),
                price=int(row["price"]),
                promo_discount=int(row["promo_discount"]),
                promo_source=(
                    str(row["promo_source"])
                    if row["promo_source"] is not None
                    else None
                ),
                stock_qty=stock_qty,
                cost=int(row["cost"]),
                effective_price=effective_price,
                forecast_units=forecast,
                expected_units=expected_units,
                expected_revenue=expected_units * effective_price,
                expected_gross=expected_units * (effective_price - int(row["cost"])),
                stock_cost=stock_qty * int(row["cost"]),
                retail_value=stock_qty * effective_price,
            )
        )
    return computed


def _build_products(computed: list[_ComputedListing]) -> tuple[ProductView, ...]:
    grouped: dict[int, list[_ComputedListing]] = defaultdict(list)
    for item in computed:
        grouped[item.product_id].append(item)

    products: list[ProductView] = []
    for product_id in sorted(grouped):
        items = grouped[product_id]
        first = items[0]
        stock_qty = sum(item.stock_qty for item in items)
        forecast = sum(item.forecast_units for item in items)
        expected_units = sum(item.expected_units for item in items)
        discounts = {item.promo_discount for item in items}
        promo_discount = max(discounts)
        has_promo = promo_discount > 0
        promo_label = ""
        if has_promo:
            promo_label = (
                f"−{promo_discount}%"
                if len(discounts) == 1
                else f"до −{promo_discount}%"
            )
        sources = {
            item.promo_source for item in items if item.promo_source is not None
        }
        if len(sources) == 1:
            promo_source_label = PROMO_SOURCE_LABELS.get(next(iter(sources)), "")
        elif sources:
            promo_source_label = "смешанное"
        else:
            promo_source_label = ""

        shortfall = sum(
            max(0, item.forecast_units - item.stock_qty) for item in items
        )
        risk_revenue = sum(
            max(0, item.forecast_units - item.stock_qty) * item.effective_price
            for item in items
        )
        stock_status, status_label, status_note = _product_status(items)

        products.append(
            ProductView(
                product_id=product_id,
                sku=first.sku,
                name=first.name,
                category=first.category,
                unit=first.unit,
                price_min=min(item.price for item in items),
                price_max=max(item.price for item in items),
                effective_price_min=min(item.effective_price for item in items),
                effective_price_max=max(item.effective_price for item in items),
                has_promo=has_promo,
                promo_discount=promo_discount,
                promo_label=promo_label,
                promo_source_label=promo_source_label,
                stock_qty=stock_qty,
                forecast_units=forecast,
                expected_units=expected_units,
                expected_revenue=sum(item.expected_revenue for item in items),
                expected_gross=sum(item.expected_gross for item in items),
                stock_cost=sum(item.stock_cost for item in items),
                retail_value=sum(item.retail_value for item in items),
                shortfall_units=shortfall,
                risk_revenue=risk_revenue,
                store_count=len({item.store_id for item in items}),
                stock_status=stock_status,
                status_label=status_label,
                status_note=status_note,
            )
        )
    return tuple(products)


def _product_status(items: list[_ComputedListing]) -> tuple[str, str, str]:
    empty = [item for item in items if item.stock_qty == 0]
    if len(empty) == len(items):
        return "out", "нет в наличии", "нужно закупить"
    if empty:
        return "low", "риск дефицита", "нет в одной точке"

    shortfall = sum(max(0, item.forecast_units - item.stock_qty) for item in items)
    if shortfall > 0:
        return "low", "риск дефицита", f"не хватит {shortfall} {items[0].unit}"
    return "ok", "запас", ""


def _build_totals(
    computed: list[_ComputedListing],
    products: tuple[ProductView, ...],
    *,
    stores: list[sqlite3.Row],
    cash: int,
) -> DashboardTotals:
    expected_revenue = sum(item.expected_revenue for item in computed)
    expected_gross = sum(item.expected_gross for item in computed)
    rent = sum(int(store["rent_per_day"]) for store in stores)
    expected_net = expected_gross - rent
    margin_percent = (
        round(expected_gross * 100 / expected_revenue)
        if expected_revenue > 0
        else 0
    )
    return DashboardTotals(
        sku_count=len(products),
        stock_units=sum(item.stock_qty for item in computed),
        stock_cost=sum(item.stock_cost for item in computed),
        retail_value=sum(item.retail_value for item in computed),
        forecast_units=sum(item.forecast_units for item in computed),
        expected_units=sum(item.expected_units for item in computed),
        expected_revenue=expected_revenue,
        expected_gross=expected_gross,
        promo_count=sum(1 for product in products if product.has_promo),
        low_stock_count=sum(1 for item in products if item.stock_status != "ok"),
        out_of_stock_count=sum(
            1 for item in products if item.stock_status == "out"
        ),
        risk_units=sum(item.shortfall_units for item in products),
        risk_revenue=sum(item.risk_revenue for item in products),
        rent=rent,
        expected_net=expected_net,
        cash_after_day=cash + expected_revenue - rent,
        margin_percent=margin_percent,
    )


def _build_stores(
    stores: list[sqlite3.Row],
    computed: list[_ComputedListing],
    *,
    yesterday_by_store: dict[int, tuple[int, int]] | None = None,
) -> tuple[StoreView, ...]:
    yesterday_by_store = yesterday_by_store or {}
    views: list[StoreView] = []
    for store in stores:
        store_id = int(store["id"])
        items = [item for item in computed if item.store_id == store_id]
        forecast_units = sum(item.forecast_units for item in items)
        sold_units, lost_units = yesterday_by_store.get(store_id, (0, 0))
        views.append(
            StoreView(
                id=store_id,
                name=str(store["name"]),
                kind=str(store["kind"]),
                kind_label=STORE_KIND_LABELS.get(str(store["kind"]), str(store["kind"])),
                traffic=float(store["traffic"]),
                rent=int(store["rent_per_day"]),
                sku_count=len(items),
                stock_units=sum(item.stock_qty for item in items),
                stock_cost=sum(item.stock_cost for item in items),
                promo_count=sum(1 for item in items if item.promo_discount > 0),
                expected_revenue=sum(item.expected_revenue for item in items),
                forecast_units=forecast_units,
                yesterday_sold_units=sold_units,
                yesterday_lost_units=lost_units,
                shoppers_expected=max(2, min(6, 1 + forecast_units // 18)),
                shoppers_bought=(
                    0
                    if sold_units == 0
                    else max(1, min(5, (sold_units + 19) // 20))
                ),
                shoppers_lost=max(0, min(2, lost_units)),
            )
        )
    return tuple(views)


def _build_progress(
    *,
    level: int,
    day: int,
    cash: int,
    phase: str = "morning",
    outcome: str = "active",
    revenue: int = 0,
    sold: int = 0,
    net_profit: int = 0,
) -> ProgressView:
    levels = tuple(
        LevelStep(
            level=value,
            label=LEVEL_LABELS[value],
            state=(
                "done"
                if value < level
                else "current"
                if value == level
                else "locked"
            ),
        )
        for value in (1, 2, 3)
    )
    if level >= MAX_LEVEL:
        return ProgressView(
            level=level,
            level_label=LEVEL_LABELS[level],
            is_max=True,
            levels=levels,
            target_title="Все точки открыты",
            min_day=0,
            min_cash=0,
            day_met=True,
            cash_met=True,
            days_left=0,
            cash_left=0,
            day_percent=100,
            cash_percent=100,
            perk="Максимальный уровень: сеть из двух точек.",
        )

    rule = LEVEL_RULES[level]
    day_met = day >= rule.min_day
    cash_met = cash >= rule.min_cash
    criteria_values = (
        ("day", "День", day, rule.min_day, "day"),
        ("cash", "Касса", cash, rule.min_cash, "money"),
        ("revenue", "Выручка за партию", revenue, rule.min_revenue, "money"),
        ("sold", "Продано единиц", sold, rule.min_sold, "count"),
        (
            "net_profit",
            "Чистая прибыль",
            net_profit,
            rule.min_net_profit,
            "money",
        ),
    )
    criteria = tuple(
        ProgressCriterion(
            key=key,
            label=label,
            current=current,
            target=target,
            kind=kind,
            met=current >= target,
            percent=100 if target <= 0 else min(100, current * 100 // target),
        )
        for key, label, current, target, kind in criteria_values
    )
    if level == 1:
        perk = (
            f"Трафик {format_ru_number(SHOP_TRAFFIC)} · аренда {SHOP_RENT} ₽/день · "
            f"взнос {format_money(rule.fee)} ₽ · выручка от {format_money(rule.min_revenue)} ₽ · "
            f"продаж от {rule.min_sold} · чистая прибыль от {format_money(rule.min_net_profit)} ₽"
        )
    else:
        perk = (
            f"Трафик {format_ru_number(POINT_TRAFFIC)} · аренда {POINT_RENT} ₽/день · "
            f"взнос {format_money(rule.fee)} ₽ · выручка от {format_money(rule.min_revenue)} ₽ · "
            f"продаж от {rule.min_sold} · чистая прибыль от {format_money(rule.min_net_profit)} ₽"
        )

    return ProgressView(
        level=level,
        level_label=LEVEL_LABELS[level],
        is_max=False,
        levels=levels,
        target_title=NEXT_LEVEL_TITLES[level],
        min_day=rule.min_day,
        min_cash=rule.min_cash,
        day_met=day_met,
        cash_met=cash_met,
        days_left=max(0, rule.min_day - day),
        cash_left=max(0, rule.min_cash - cash),
        day_percent=min(100, day * 100 // rule.min_day),
        cash_percent=min(100, cash * 100 // rule.min_cash),
        perk=perk,
        fee=int(rule.fee),
        can_buy=(
            all(criterion.met for criterion in criteria)
            and cash - int(rule.fee) >= 0
            and phase == "morning"
            and outcome == "active"
        ),
        criteria=criteria,
    )


def _load_events(conn: sqlite3.Connection, *, limit: int) -> tuple[EventView, ...]:
    rows = fetch_all(
        conn,
        "SELECT id, day, kind, title, detail, amount FROM events "
        "ORDER BY day DESC, id DESC LIMIT ?",
        (limit,),
    )
    return tuple(
        EventView(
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


def _load_yesterday(
    conn: sqlite3.Connection,
    *,
    day: int,
    phase: str,
) -> tuple[YesterdayView | None, str, dict[int, tuple[int, int]]]:
    target = day - 1 if phase == "morning" else day
    if target < 1:
        return None, "Вчера", {}
    row = fetch_one(
        conn,
        "SELECT day, season_label, revenue, net_profit, sold_units, "
        "lost_units, lost_revenue FROM days WHERE day = ? AND status = 'closed'",
        (target,),
    )
    if row is None:
        return None, "Вчера" if phase == "morning" else "Итог дня", {}
    title = "Вчера" if phase == "morning" else "Итог дня"
    store_rows = fetch_all(
        conn,
        """
        SELECT store_id,
               COALESCE(SUM(sold_units), 0) AS sold_units,
               COALESCE(SUM(lost_units), 0) AS lost_units
        FROM sales
        WHERE day = ?
        GROUP BY store_id
        """,
        (target,),
    )
    by_store = {
        int(item["store_id"]): (
            int(item["sold_units"]),
            int(item["lost_units"]),
        )
        for item in store_rows
    }
    return (
        YesterdayView(
            day=int(row["day"]),
            season_label=str(row["season_label"]),
            revenue=int(row["revenue"]),
            net_profit=int(row["net_profit"]),
            sold_units=int(row["sold_units"]),
            lost_units=int(row["lost_units"]),
            lost_revenue=int(row["lost_revenue"]),
        ),
        title,
        by_store,
    )
