"""Pure day simulation: sales, stock outcomes, and weight updates."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from app.domain.adaptation import WeightUpdate, adapt_weights
from app.domain.demand import (
    FACTORS,
    apply_discount,
    daily_noise,
    demand_breakdown,
    demand_from_strengths,
    finite_float,
    round_units,
    season_multiplier,
)


@dataclass(frozen=True)
class ListingInput:
    """Everything the simulation needs to know about one store listing."""

    store_id: int
    product_id: int
    sku: str
    name: str
    category: str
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


@dataclass(frozen=True)
class SimulationLine:
    """One listing's result for a simulated day."""

    listing: ListingInput
    effective_price: int
    forecast_units: int
    demand_units: int
    sold_units: int
    lost_units: int
    revenue: int
    cogs: int
    gross_profit: int
    factors: Mapping[str, float]


@dataclass(frozen=True)
class ProductOutcome:
    """A product's aggregated demand and weight changes for one day."""

    product_id: int
    name: str
    unit: str
    forecast_units: int
    demand_units: int
    updates: tuple[WeightUpdate, ...]


@dataclass(frozen=True)
class DayTotals:
    """Aggregated monetary and unit totals for one day."""

    revenue: int
    cogs: int
    gross_profit: int
    forecast_units: int
    demand_units: int
    sold_units: int
    lost_units: int
    lost_revenue: int


@dataclass(frozen=True)
class DaySimulation:
    """All lines, product outcomes, and totals for one day."""

    lines: tuple[SimulationLine, ...]
    products: tuple[ProductOutcome, ...]
    totals: DayTotals


def simulate_line(
    listing: ListingInput,
    *,
    day: int,
    season_factor: float,
    hidden_strengths: Mapping[str, float],
) -> SimulationLine:
    """Simulate demand, sales, and money for one listing.

    The forecast is the model expectation without daily noise; noise applies
    only to the hidden actual demand, so the morning forecast stays honest.
    """
    stock = finite_float(listing.stock_qty, "stock")
    cost = finite_float(listing.cost, "cost")
    if stock < 0:
        raise ValueError("stock must be non-negative")
    if cost < 0:
        raise ValueError("cost must be non-negative")
    stock_qty = int(stock)
    cost_value = int(cost)
    if stock_qty != stock:
        raise ValueError("stock must be a whole number")
    if cost_value != cost:
        raise ValueError("cost must be a whole number")

    effective_price = apply_discount(listing.price, listing.promo_discount)
    breakdown = demand_breakdown(
        base_demand=listing.base_demand,
        traffic=listing.traffic,
        effective_price=effective_price,
        ref_price=listing.ref_price,
        elasticity=listing.elasticity,
        season_factor=season_factor,
        promo_discount=listing.promo_discount,
        stock_qty=stock_qty,
        weights=listing.weights,
    )
    forecast = round_units(breakdown.expected_units)
    demand = demand_from_strengths(
        breakdown,
        hidden_strengths,
        noise=daily_noise(listing.sku, day),
    )

    sold = min(stock_qty, demand)
    lost = demand - sold
    revenue = sold * effective_price
    cogs = sold * cost_value

    return SimulationLine(
        listing=listing,
        effective_price=effective_price,
        forecast_units=forecast,
        demand_units=demand,
        sold_units=sold,
        lost_units=lost,
        revenue=revenue,
        cogs=cogs,
        gross_profit=revenue - cogs,
        factors=breakdown.factors,
    )


def aggregate_totals(lines: Iterable[SimulationLine]) -> DayTotals:
    """Sum line results into day totals."""
    revenue = 0
    cogs = 0
    forecast_units = 0
    demand_units = 0
    sold_units = 0
    lost_units = 0
    lost_revenue = 0

    for line in lines:
        revenue += line.revenue
        cogs += line.cogs
        forecast_units += line.forecast_units
        demand_units += line.demand_units
        sold_units += line.sold_units
        lost_units += line.lost_units
        lost_revenue += line.lost_units * line.effective_price

    return DayTotals(
        revenue=revenue,
        cogs=cogs,
        gross_profit=revenue - cogs,
        forecast_units=forecast_units,
        demand_units=demand_units,
        sold_units=sold_units,
        lost_units=lost_units,
        lost_revenue=lost_revenue,
    )


def _effective_factors(lines: list[SimulationLine]) -> dict[str, float]:
    """Combine store listings into one logarithmic factor vector.

    With several stores the product-level update uses a forecast-weighted
    geometric mean of their factors. This mirrors the fact that the player
    sees one product total, but it is an approximation of a joint observation.
    """
    if not lines:
        raise ValueError("cannot infer factors from an empty product")
    total_forecast = sum(line.forecast_units for line in lines)
    if total_forecast <= 0:
        return dict(lines[0].factors)

    factors: dict[str, float] = {}
    for factor in FACTORS:
        weighted_log = sum(
            line.forecast_units * math.log(line.factors[factor])
            for line in lines
            if line.forecast_units > 0
        )
        factors[factor] = math.exp(weighted_log / total_forecast)
    return factors


def simulate_day(
    listings: Iterable[ListingInput],
    *,
    day: int,
    season_factor: float,
    hidden_strengths: Mapping[str, Mapping[str, float]],
    demand_snapshot: Mapping[tuple[int, int], tuple[int, int]] | None = None,
    already_served: Mapping[tuple[int, int], tuple[int, int, int]] | None = None,
) -> DaySimulation:
    """Simulate every listing and aggregate weight updates per product.

    The hidden strengths are injected by the caller so the service owns the
    truth profiles and tests can vary them. One product may have several store
    listings; their demand and forecast are summed and adapted once.
    """
    if not isinstance(day, int) or isinstance(day, bool) or day < 1:
        raise ValueError("day must be an integer of at least 1")
    season = season_multiplier(season_factor)

    lines: list[SimulationLine] = []
    for listing in listings:
        strengths = hidden_strengths.get(listing.category)
        if strengths is None:
            raise ValueError(f"missing hidden strengths for {listing.category!r}")
        line = simulate_line(
            listing,
            day=day,
            season_factor=season,
            hidden_strengths=strengths,
        )
        key = (listing.store_id, listing.product_id)
        if demand_snapshot is not None and key in demand_snapshot:
            forecast_units, snapshot_demand = demand_snapshot[key]
            served_sold, served_lost, served_revenue = (already_served or {}).get(
                key,
                (0, 0, 0),
            )
            served_total = served_sold + served_lost
            remaining_demand = max(0, snapshot_demand - served_total)
            remaining_sold = min(listing.stock_qty, remaining_demand)
            total_sold = served_sold + remaining_sold
            total_demand = served_total + remaining_demand
            total_revenue = served_revenue + remaining_sold * line.effective_price
            total_cogs = total_sold * int(listing.cost)
            line = replace(
                line,
                forecast_units=forecast_units,
                demand_units=total_demand,
                sold_units=total_sold,
                lost_units=total_demand - total_sold,
                revenue=total_revenue,
                cogs=total_cogs,
                gross_profit=total_revenue - total_cogs,
            )
        lines.append(line)

    grouped: dict[int, list[SimulationLine]] = {}
    for line in lines:
        grouped.setdefault(line.listing.product_id, []).append(line)

    products: list[ProductOutcome] = []
    for product_lines in grouped.values():
        first = product_lines[0].listing
        forecast_units = sum(line.forecast_units for line in product_lines)
        demand_units = sum(line.demand_units for line in product_lines)
        updates = adapt_weights(
            factors=_effective_factors(product_lines),
            weights=first.weights,
            actual_units=demand_units,
            forecast_units=forecast_units,
        )
        products.append(
            ProductOutcome(
                product_id=first.product_id,
                name=first.name,
                unit=first.unit,
                forecast_units=forecast_units,
                demand_units=demand_units,
                updates=tuple(updates),
            )
        )

    return DaySimulation(
        lines=tuple(lines),
        products=tuple(products),
        totals=aggregate_totals(lines),
    )
