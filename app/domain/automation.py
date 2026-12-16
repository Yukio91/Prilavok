"""Pure morning automation rules: planned orders and promo discounts."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from app.domain.demand import (
    apply_discount,
    demand_breakdown,
    finite_float,
    round_units,
    season_multiplier,
)

UNLIMITED_STOCK = 10**9
MAX_RULE_DAYS = 30.0
ORDER_MIN_LEVEL = 2


@dataclass(frozen=True)
class AutomationListing:
    """One active listing as seen by the morning automation rules."""

    store_id: int
    product_id: int
    sku: str
    name: str
    unit: str
    price: int
    promo_discount: int
    stock_qty: int
    cost: int
    ref_price: int
    base_demand: float
    elasticity: float
    traffic: float
    weights: Mapping[str, float]
    promo_source: str | None = None


@dataclass(frozen=True)
class AutomationScope:
    """Optional store/product restriction for one automation rule.

    A ``None`` side matches every store or product, so the empty scope is
    the historical behaviour for all shelves.
    """

    store_id: int | None = None
    product_id: int | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("store_id", self.store_id),
            ("product_id", self.product_id),
        ):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"scope {name} must be a positive integer or None")

    @property
    def is_unrestricted(self) -> bool:
        return self.store_id is None and self.product_id is None

    def matches(self, listing: AutomationListing) -> bool:
        if self.store_id is not None and listing.store_id != self.store_id:
            return False
        return self.product_id is None or listing.product_id == self.product_id


@dataclass(frozen=True)
class OrderPlan:
    """How many units to buy for one listing and why."""

    listing: AutomationListing
    forecast_units: int
    target_units: int
    stock_before: int
    qty: int
    unit_cost: int
    total_cost: int
    budget_limited: bool


@dataclass(frozen=True)
class PromoPlan:
    """One automatic discount that should be applied this morning."""

    listing: AutomationListing
    forecast_units: int
    stock_qty: int
    stock_days: float
    old_discount: int
    new_discount: int
    old_price: int
    new_price: int


@dataclass(frozen=True)
class AutomationPlan:
    """Orders and promos produced by one planning pass."""

    orders: tuple[OrderPlan, ...]
    promos: tuple[PromoPlan, ...]
    total_cost: int
    budget: int


def _whole(value: object, name: str) -> int:
    """Validate a non-negative whole number without overflowing floats."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number")
    number = finite_float(value, name)
    if number < 0 or int(number) != number:
        raise ValueError(f"{name} must be a whole number")
    return int(number)


def _rule_days(value: float, name: str) -> float:
    """Keep automation horizons finite and inside the supported range."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    number = finite_float(value, name)
    if not 0 < number <= MAX_RULE_DAYS:
        raise ValueError(f"{name} must be between 0 and {MAX_RULE_DAYS:g}")
    return number


def planning_forecast(
    listing: AutomationListing,
    *,
    season_factor: float,
    ignore_auto_promo: bool = False,
) -> int:
    """Forecast daily demand as if the shelf were never empty.

    The morning rules must not under-order a product merely because its
    current stock is low. The availability factor is therefore disabled by
    using a sentinel stock far above any realistic demand.

    When ``ignore_auto_promo`` is true, a promo previously applied by this
    same automation is treated as absent. This keeps a repeated morning run
    from raising the order target just because the first run discounted an
    overstocked shelf. Manual promos are always included.
    """
    promo_discount = listing.promo_discount
    if ignore_auto_promo and listing.promo_source == "auto":
        promo_discount = 0

    effective_price = apply_discount(listing.price, promo_discount)
    breakdown = demand_breakdown(
        base_demand=listing.base_demand,
        traffic=listing.traffic,
        effective_price=effective_price,
        ref_price=listing.ref_price,
        elasticity=listing.elasticity,
        season_factor=season_multiplier(season_factor),
        promo_discount=promo_discount,
        stock_qty=UNLIMITED_STOCK,
        weights=listing.weights,
    )
    return round_units(breakdown.expected_units)


def plan_orders(
    listings: Iterable[AutomationListing],
    *,
    season_factor: float,
    target_days: float,
    budget: int,
    scope: AutomationScope | None = None,
) -> tuple[OrderPlan, ...]:
    """Plan purchases up to the target coverage, spending at most ``budget``.

    Listings are processed in the order supplied by the caller. A listing
    whose budget is exhausted is still returned with ``qty == 0`` so the
    service can explain the skip. Listings outside ``scope`` are not planned.
    """
    active_scope = scope if scope is not None else AutomationScope()
    days = _rule_days(target_days, "target days")
    remaining = _whole(budget, "budget")
    plans: list[OrderPlan] = []

    for listing in listings:
        if not active_scope.matches(listing):
            continue
        stock_before = _whole(listing.stock_qty, "stock")
        unit_cost = _whole(listing.cost, "cost")
        forecast = planning_forecast(
            listing,
            season_factor=season_factor,
            ignore_auto_promo=True,
        )
        raw_target = forecast * days
        if not math.isfinite(raw_target):
            raise ValueError("target units are out of range")
        target_units = math.ceil(raw_target)
        need = max(0, target_units - stock_before)
        if need == 0:
            continue

        affordable = need if unit_cost == 0 else min(need, remaining // unit_cost)
        qty = max(0, affordable)
        total_cost = qty * unit_cost
        plans.append(
            OrderPlan(
                listing=listing,
                forecast_units=forecast,
                target_units=target_units,
                stock_before=stock_before,
                qty=qty,
                unit_cost=unit_cost,
                total_cost=total_cost,
                budget_limited=qty < need,
            )
        )
        remaining -= total_cost

    return tuple(plans)


def plan_promos(
    listings: Iterable[AutomationListing],
    *,
    season_factor: float,
    trigger_days: float,
    discount: int,
    scope: AutomationScope | None = None,
) -> tuple[PromoPlan, ...]:
    """Plan discounts for stock that would last longer than the threshold.

    A listing with any existing promo is left alone: manual discounts have
    priority, and an already applied automatic promo makes a repeated morning
    run idempotent. Promos that would sell below cost are skipped. Listings
    outside ``scope`` are not planned.
    """
    active_scope = scope if scope is not None else AutomationScope()
    threshold = _rule_days(trigger_days, "promo trigger days")
    if discount not in (5, 10, 15):
        raise ValueError("promo discount must be 5, 10, or 15")
    plans: list[PromoPlan] = []

    for listing in listings:
        if not active_scope.matches(listing):
            continue
        if listing.promo_discount != 0:
            continue

        stock_qty = _whole(listing.stock_qty, "stock")
        unit_cost = _whole(listing.cost, "cost")
        forecast = planning_forecast(listing, season_factor=season_factor)
        if forecast <= 0:
            continue

        stock_days = stock_qty / forecast
        if stock_days <= threshold:
            continue

        new_price = apply_discount(listing.price, discount)
        if new_price <= unit_cost:
            continue

        plans.append(
            PromoPlan(
                listing=listing,
                forecast_units=forecast,
                stock_qty=stock_qty,
                stock_days=stock_days,
                old_discount=0,
                new_discount=discount,
                old_price=listing.price,
                new_price=new_price,
            )
        )

    return tuple(plans)


def plan_automation(
    listings: Iterable[AutomationListing],
    *,
    season_factor: float,
    order_enabled: bool,
    target_days: float,
    budget: int,
    promo_enabled: bool,
    promo_discount: int,
    promo_trigger_days: float,
    order_scope: AutomationScope | None = None,
    promo_scope: AutomationScope | None = None,
) -> AutomationPlan:
    """Run enabled rules in order, using post-order stock for promo checks."""
    season = season_multiplier(season_factor)
    items = tuple(listings)

    orders = (
        plan_orders(
            items,
            season_factor=season,
            target_days=target_days,
            budget=budget,
            scope=order_scope,
        )
        if order_enabled
        else ()
    )

    if promo_enabled:
        ordered_qty = {
            (order.listing.store_id, order.listing.product_id): order.qty
            for order in orders
        }
        updated = tuple(
            replace(
                item,
                stock_qty=item.stock_qty
                + ordered_qty.get((item.store_id, item.product_id), 0),
            )
            for item in items
        )
        promos = plan_promos(
            updated,
            season_factor=season,
            trigger_days=promo_trigger_days,
            discount=promo_discount,
            scope=promo_scope,
        )
    else:
        promos = ()

    return AutomationPlan(
        orders=orders,
        promos=promos,
        total_cost=sum(order.total_cost for order in orders),
        budget=_whole(budget, "budget"),
    )
