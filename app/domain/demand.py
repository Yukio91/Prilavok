"""Pure demand model: factors, weighted forecast, and daily noise."""

from __future__ import annotations

import math
import zlib
from collections.abc import Mapping

FACTORS = ("price", "season", "promo", "availability")
WEIGHT_MIN = 0.2
WEIGHT_MAX = 2.0
AVAILABILITY_FLOOR = 0.2
NOISE_MIN = 0.92
NOISE_STEP = 0.03
NOISE_STATES = 5


def clamp_weight(value: float) -> float:
    """Keep learned factor strengths inside the supported range."""
    return min(WEIGHT_MAX, max(WEIGHT_MIN, float(value)))


def price_factor(price: int, ref_price: int, elasticity: float) -> float:
    """Demand multiplier from the price relative to the reference price."""
    if price <= 0 or ref_price <= 0:
        raise ValueError("price and ref_price must be positive")
    if elasticity < 0:
        raise ValueError("elasticity must be non-negative")
    return (price / ref_price) ** (-elasticity)


def season_multiplier(value: float) -> float:
    """Pass a calendar season multiplier through with validation."""
    if value <= 0:
        raise ValueError("season factor must be positive")
    return float(value)


def promo_factor(discount: int) -> float:
    """Visibility boost from a promo, on top of the discounted price."""
    if discount < 0:
        raise ValueError("promo discount must be non-negative")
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
    return multiplier


def daily_noise(sku: str, day: int) -> float:
    """Deterministic day-to-day noise derived from a stable SKU."""
    if day < 1:
        raise ValueError("day must be at least 1")
    checksum = zlib.crc32(f"{sku}:{day}".encode())
    return NOISE_MIN + NOISE_STEP * (checksum % NOISE_STATES)


def forecast_units(
    *,
    base_demand: float,
    traffic: float,
    price: int,
    ref_price: int,
    elasticity: float,
    season_factor: float,
    promo_discount: int,
    stock_qty: int,
    weights: Mapping[str, float],
    noise: float = 1.0,
) -> int:
    """Forecast demand for one listing, rounded to whole units.

    Availability is evaluated against demand before the shelf factor, so the
    stock multiplier cannot feed back into its own coverage estimate.
    """
    if base_demand < 0:
        raise ValueError("base demand must be non-negative")
    if traffic <= 0:
        raise ValueError("traffic must be positive")
    if stock_qty < 0:
        raise ValueError("stock must be non-negative")
    if noise < 0:
        raise ValueError("noise must be non-negative")

    factors = {
        "price": price_factor(price, ref_price, elasticity),
        "season": season_multiplier(season_factor),
        "promo": promo_factor(promo_discount),
    }
    partial = {
        name: clamp_weight(weights.get(name, 1.0)) for name in FACTORS
    }

    expected = base_demand * traffic
    for name in ("price", "season", "promo"):
        expected *= factors[name] ** partial[name]

    factors["availability"] = availability_factor(stock_qty, expected)
    expected *= factors["availability"] ** partial["availability"]

    return max(0, int(math.floor(expected * noise + 0.5)))
