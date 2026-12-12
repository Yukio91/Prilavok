"""Pure demand model: factors, weighted forecast, and daily noise."""

from __future__ import annotations

import math
import zlib
from collections.abc import Mapping
from dataclasses import dataclass

FACTORS = ("price", "season", "promo", "availability")
WEIGHT_MIN = 0.2
WEIGHT_MAX = 2.0
AVAILABILITY_FLOOR = 0.2
NOISE_MIN = 0.92
NOISE_STEP = 0.03
NOISE_STATES = 5
NOISE_MAX = NOISE_MIN + NOISE_STEP * (NOISE_STATES - 1)


@dataclass(frozen=True)
class DemandBreakdown:
    """Raw factors and the weighted expectation for one listing."""

    base_units: float
    factors: dict[str, float]
    expected_units: float


def clamp_weight(value: float) -> float:
    """Keep learned factor strengths inside the supported range."""
    number = float(value)
    if math.isnan(number):
        raise ValueError("weight must be a number")
    return min(WEIGHT_MAX, max(WEIGHT_MIN, number))


def price_factor(effective_price: int, ref_price: int, elasticity: float) -> float:
    """Demand multiplier from the price relative to the reference price."""
    if effective_price <= 0 or ref_price <= 0:
        raise ValueError("prices must be positive")
    if elasticity < 0:
        raise ValueError("elasticity must be non-negative")
    try:
        value = (effective_price / ref_price) ** (-elasticity)
    except OverflowError as exc:
        raise ValueError("price factor is out of range") from exc
    if not math.isfinite(value):
        raise ValueError("price factor is out of range")
    return value


def season_multiplier(value: float) -> float:
    """Pass a calendar season multiplier through with validation."""
    if value <= 0:
        raise ValueError("season factor must be positive")
    return float(value)


def promo_factor(discount: int) -> float:
    """Visibility boost from a promo, on top of the discounted price."""
    if discount not in (0, 5, 10, 15):
        raise ValueError("promo discount must be 0, 5, 10, or 15")
    return 1.0 + discount / 100.0


def availability_factor(stock_qty: int, expected_units: float) -> float:
    """Scale demand by shelf coverage, from the floor to full stock."""
    if stock_qty < 0:
        raise ValueError("stock must be non-negative")
    if expected_units < 0:
        raise ValueError("expected units must be non-negative")
    if expected_units == 0:
        return 1.0

    coverage = min(1.0, stock_qty / expected_units)
    return AVAILABILITY_FLOOR + (1.0 - AVAILABILITY_FLOOR) * coverage


def weighted_multiplier(
    factors: Mapping[str, float],
    weights: Mapping[str, float],
) -> float:
    """Multiply factor values raised to their learned weights."""
    multiplier = 1.0
    for name in FACTORS:
        value = float(factors.get(name, 1.0))
        if value <= 0:
            raise ValueError(f"factor {name!r} must be positive")
        weight = clamp_weight(weights.get(name, 1.0))
        multiplier *= value**weight
        if not math.isfinite(multiplier):
            raise ValueError("demand multiplier is out of range")
    return multiplier


def daily_noise(sku: str, day: int) -> float:
    """Deterministic day-to-day noise derived from a stable SKU."""
    if day < 1:
        raise ValueError("day must be at least 1")
    checksum = zlib.crc32(f"{sku}:{day}".encode())
    return NOISE_MIN + NOISE_STEP * (checksum % NOISE_STATES)


def round_units(value: float) -> int:
    """Round non-negative demand half up to whole units."""
    if value < 0:
        raise ValueError("units must be non-negative")
    return int(math.floor(value + 0.5))


def validate_noise(noise: float) -> float:
    """Keep simulated noise inside the documented daily range."""
    value = float(noise)
    if not math.isfinite(value) or not (NOISE_MIN <= value <= NOISE_MAX):
        raise ValueError(f"noise must be between {NOISE_MIN} and {NOISE_MAX}")
    return value


def demand_breakdown(
    *,
    base_demand: float,
    traffic: float,
    effective_price: int,
    ref_price: int,
    elasticity: float,
    season_factor: float,
    promo_discount: int,
    stock_qty: int,
    weights: Mapping[str, float],
) -> DemandBreakdown:
    """Build raw factors and a weighted expectation for one listing.

    ``effective_price`` must already include any promo discount. Availability
    is measured against seasonal baseline traffic, so the same factor values
    can drive both the forecast and the simulated actual demand.
    """
    if base_demand < 0:
        raise ValueError("base demand must be non-negative")
    if traffic <= 0:
        raise ValueError("traffic must be positive")
    if stock_qty < 0:
        raise ValueError("stock must be non-negative")

    base_units = base_demand * traffic
    factors = {
        "price": price_factor(effective_price, ref_price, elasticity),
        "season": season_multiplier(season_factor),
        "promo": promo_factor(promo_discount),
    }
    factors["availability"] = availability_factor(
        stock_qty, base_units * factors["season"]
    )

    expected_units = base_units * weighted_multiplier(factors, weights)
    return DemandBreakdown(
        base_units=base_units,
        factors=factors,
        expected_units=expected_units,
    )


def forecast_units(
    *,
    base_demand: float,
    traffic: float,
    effective_price: int,
    ref_price: int,
    elasticity: float,
    season_factor: float,
    promo_discount: int,
    stock_qty: int,
    weights: Mapping[str, float],
    noise: float = 1.0,
) -> int:
    """Forecast demand for one listing, rounded to whole units."""
    checked_noise = validate_noise(noise)
    breakdown = demand_breakdown(
        base_demand=base_demand,
        traffic=traffic,
        effective_price=effective_price,
        ref_price=ref_price,
        elasticity=elasticity,
        season_factor=season_factor,
        promo_discount=promo_discount,
        stock_qty=stock_qty,
        weights=weights,
    )
    return round_units(breakdown.expected_units * checked_noise)


def demand_from_strengths(
    breakdown: DemandBreakdown,
    strengths: Mapping[str, float],
    noise: float = 1.0,
) -> int:
    """Simulate actual demand with hidden strengths over shared factors."""
    checked_noise = validate_noise(noise)
    weighted = breakdown.base_units * weighted_multiplier(
        breakdown.factors, strengths
    )
    return round_units(weighted * checked_noise)
