"""Demand factor and forecast tests."""

import math
from typing import Any

import pytest

from app.domain.demand import (
    AVAILABILITY_FLOOR,
    FACTORS,
    WEIGHT_MAX,
    WEIGHT_MIN,
    apply_discount,
    availability_factor,
    clamp_weight,
    daily_noise,
    demand_breakdown,
    demand_from_strengths,
    forecast_units,
    price_factor,
    promo_factor,
    round_units,
    season_multiplier,
    weighted_multiplier,
)

BASE_WEIGHTS = {name: 1.0 for name in FACTORS}
BASE_FORECAST = {
    "base_demand": 10.0,
    "traffic": 1.0,
    "effective_price": 50,
    "ref_price": 50,
    "elasticity": 1.5,
    "season_factor": 1.0,
    "promo_discount": 0,
    "stock_qty": 100,
    "weights": BASE_WEIGHTS,
}


def forecast(**overrides: Any) -> int:
    params = {**BASE_FORECAST, **overrides}
    return forecast_units(**params)


def test_price_factor_is_neutral_at_reference_price() -> None:
    assert price_factor(50, 50, 1.5) == pytest.approx(1.0)
    assert price_factor(40, 50, 1.5) > 1.0
    assert price_factor(60, 50, 1.5) < 1.0


def test_price_factor_grows_with_elasticity() -> None:
    assert price_factor(40, 50, 2.0) > price_factor(40, 50, 1.0)


def test_price_factor_rejects_invalid_input() -> None:
    with pytest.raises(ValueError):
        price_factor(0, 50, 1.5)
    with pytest.raises(ValueError):
        price_factor(50, 0, 1.5)
    with pytest.raises(ValueError):
        price_factor(50, 50, -1.0)
    with pytest.raises(ValueError):
        price_factor(50, 50, float("nan"))
    with pytest.raises(ValueError):
        price_factor(50, 50, float("inf"))
    with pytest.raises(ValueError):
        price_factor(float("nan"), 50, 1.5)
    with pytest.raises(ValueError):
        price_factor(50, float("inf"), 1.5)


def test_season_multiplier_passes_value_through() -> None:
    assert season_multiplier(0.9) == pytest.approx(0.9)
    assert season_multiplier(1.05) == pytest.approx(1.05)
    with pytest.raises(ValueError):
        season_multiplier(0)
    with pytest.raises(ValueError):
        season_multiplier(float("nan"))
    with pytest.raises(ValueError):
        season_multiplier(float("inf"))


def test_promo_factor_matches_discount() -> None:
    assert promo_factor(0) == pytest.approx(1.0)
    assert promo_factor(5) == pytest.approx(1.05)
    assert promo_factor(10) == pytest.approx(1.10)
    assert promo_factor(15) == pytest.approx(1.15)
    with pytest.raises(ValueError):
        promo_factor(-1)
    with pytest.raises(ValueError):
        promo_factor(7)


def test_apply_discount_rounds_half_up() -> None:
    assert apply_discount(45, 0) == 45
    assert apply_discount(45, 10) == 41
    assert apply_discount(89, 10) == 80
    assert apply_discount(100, 15) == 85
    with pytest.raises(ValueError):
        apply_discount(0, 10)
    with pytest.raises(ValueError):
        apply_discount(45, 7)
    with pytest.raises(ValueError):
        apply_discount(True, 10)


def test_availability_factor_scales_with_coverage() -> None:
    assert availability_factor(0, 10) == pytest.approx(AVAILABILITY_FLOOR)
    assert availability_factor(5, 10) == pytest.approx(0.6)
    assert availability_factor(10, 10) == pytest.approx(1.0)
    assert availability_factor(20, 10) == pytest.approx(1.0)
    assert availability_factor(0, 0) == pytest.approx(1.0)


def test_availability_factor_rejects_invalid_input() -> None:
    with pytest.raises(ValueError):
        availability_factor(-1, 10)
    with pytest.raises(ValueError):
        availability_factor(1, -1)
    with pytest.raises(ValueError):
        availability_factor(float("nan"), 10)
    with pytest.raises(ValueError):
        availability_factor(1, float("nan"))
    with pytest.raises(ValueError):
        availability_factor(1, float("inf"))


def test_availability_uses_seasonal_baseline() -> None:
    # Season 2.0 doubles the expected baseline, so stock 10 is only half coverage.
    assert forecast(season_factor=2.0, stock_qty=10) == 12
    assert forecast(season_factor=2.0, stock_qty=20) == 20


def test_availability_ignores_price_and_promo() -> None:
    """Availability depends on seasonal baseline, not on price or promo."""
    base = demand_breakdown(
        base_demand=10,
        traffic=1,
        effective_price=50,
        ref_price=50,
        elasticity=1.5,
        season_factor=1.0,
        promo_discount=0,
        stock_qty=5,
        weights=BASE_WEIGHTS,
    )
    cheaper = demand_breakdown(
        base_demand=10,
        traffic=1,
        effective_price=40,
        ref_price=50,
        elasticity=1.5,
        season_factor=1.0,
        promo_discount=0,
        stock_qty=5,
        weights=BASE_WEIGHTS,
    )
    promo = demand_breakdown(
        base_demand=10,
        traffic=1,
        effective_price=50,
        ref_price=50,
        elasticity=1.5,
        season_factor=1.0,
        promo_discount=10,
        stock_qty=5,
        weights=BASE_WEIGHTS,
    )

    assert base.factors["availability"] == pytest.approx(0.6)
    assert cheaper.factors["availability"] == base.factors["availability"]
    assert promo.factors["availability"] == base.factors["availability"]
    assert cheaper.expected_units > base.expected_units
    assert promo.expected_units > base.expected_units


def test_clamp_weight_enforces_range() -> None:
    assert clamp_weight(0.1) == WEIGHT_MIN
    assert clamp_weight(1.25) == pytest.approx(1.25)
    assert clamp_weight(99) == WEIGHT_MAX
    with pytest.raises(ValueError):
        clamp_weight(float("nan"))
    with pytest.raises(ValueError):
        clamp_weight(float("inf"))
    with pytest.raises(ValueError):
        clamp_weight(float("-inf"))


def test_weighted_multiplier_applies_exponents() -> None:
    factors = {name: 1.1 for name in FACTORS}
    assert weighted_multiplier(factors, BASE_WEIGHTS) == pytest.approx(1.1**4)

    doubled = {name: 2.0 for name in FACTORS}
    assert weighted_multiplier(factors, doubled) == pytest.approx(1.1**8)

    damped = {name: 0.2 for name in FACTORS}
    assert weighted_multiplier(factors, damped) < weighted_multiplier(
        factors, BASE_WEIGHTS
    )


def test_weighted_multiplier_rejects_non_positive_factor() -> None:
    with pytest.raises(ValueError):
        weighted_multiplier({"price": 0.0}, BASE_WEIGHTS)
    with pytest.raises(ValueError):
        weighted_multiplier({"price": float("nan")}, BASE_WEIGHTS)


def test_baseline_forecast() -> None:
    assert forecast() == 10


def test_lower_price_increases_forecast() -> None:
    assert forecast(effective_price=40) == 14
    assert forecast(effective_price=60) == 8
    assert (
        forecast(effective_price=40)
        > forecast(effective_price=50)
        > forecast(effective_price=60)
    )


def test_promo_and_season_increase_forecast() -> None:
    assert forecast(promo_discount=10) == 11
    assert forecast(promo_discount=15) == 12
    assert forecast(season_factor=0.9) == 9
    assert forecast(season_factor=1.1) == 11


def test_promo_composes_with_discounted_price() -> None:
    # 50 rubles with 10% off is 45, then the promo adds visibility on top.
    assert forecast(effective_price=45, promo_discount=10) == 13


def test_availability_reduces_forecast_when_stock_is_low() -> None:
    assert forecast(stock_qty=5) == 6
    assert forecast(stock_qty=10) == 10
    assert forecast(stock_qty=0) == 2
    assert forecast(stock_qty=0) < forecast(stock_qty=10)


def test_weights_amplify_and_clamp() -> None:
    amplified = {**BASE_WEIGHTS, "price": 2.0}
    clamped = {**BASE_WEIGHTS, "price": 99.0}
    neutral = {name: 1.0 for name in FACTORS}

    assert forecast(effective_price=40, weights=amplified) == 20
    assert forecast(effective_price=40, weights=clamped) == 20
    assert forecast(effective_price=40, weights=amplified) > forecast(
        effective_price=40, weights=neutral
    )


def test_missing_weights_default_to_neutral() -> None:
    assert forecast(weights={}) == forecast()


def test_season_promo_and_availability_weights_reach_forecast() -> None:
    season_heavy = {**BASE_WEIGHTS, "season": 2.0}
    promo_heavy = {**BASE_WEIGHTS, "promo": 2.0}
    availability_heavy = {**BASE_WEIGHTS, "availability": 2.0}

    assert forecast(season_factor=0.9, weights=season_heavy) == 8
    assert forecast(promo_discount=10, weights=promo_heavy) == 12
    assert forecast(stock_qty=5, weights=availability_heavy) == 4


def test_round_units_uses_half_up() -> None:
    assert round_units(10.5) == 11
    assert round_units(10.49) == 10
    assert round_units(0) == 0
    assert forecast(base_demand=10.5) == 11
    with pytest.raises(ValueError):
        round_units(-1)
    with pytest.raises(ValueError):
        round_units(float("nan"))
    with pytest.raises(ValueError):
        round_units(float("inf"))
    with pytest.raises(ValueError):
        round_units(10**1000)


def test_demand_breakdown_shares_factors_with_actual_demand() -> None:
    breakdown = demand_breakdown(
        base_demand=10,
        traffic=1,
        effective_price=40,
        ref_price=50,
        elasticity=1.5,
        season_factor=1.0,
        promo_discount=0,
        stock_qty=100,
        weights=BASE_WEIGHTS,
    )

    assert breakdown.base_units == pytest.approx(10)
    assert breakdown.factors["price"] == pytest.approx(1.3975, rel=1e-4)
    assert breakdown.expected_units == pytest.approx(13.975, rel=1e-4)
    assert demand_from_strengths(breakdown, BASE_WEIGHTS) == 14
    assert demand_from_strengths(
        breakdown, {**BASE_WEIGHTS, "price": 2.0}
    ) == 20
    assert demand_from_strengths(breakdown, BASE_WEIGHTS, noise=0.95) == 13

    with pytest.raises(ValueError):
        demand_from_strengths(breakdown, BASE_WEIGHTS, noise=0.5)


def test_noise_is_deterministic_and_bounded() -> None:
    assert daily_noise("BREAD", 1) == daily_noise("BREAD", 1)
    assert daily_noise("BREAD", 1) != daily_noise("BREAD", 2)
    assert daily_noise("BREAD", 1) != daily_noise("MILK", 1)

    values = [daily_noise(f"SKU-{index}", day) for index in range(8) for day in (1, 2)]
    assert all(0.92 <= value <= 1.04 for value in values)
    assert len(set(values)) > 1

    with pytest.raises(ValueError):
        daily_noise("BREAD", 0)
    for bad_day in (float("nan"), float("inf"), 1.5, True):
        with pytest.raises(ValueError):
            daily_noise("BREAD", bad_day)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        daily_noise("", 1)
    with pytest.raises(ValueError):
        daily_noise(123, 1)  # type: ignore[arg-type]


def test_forecast_applies_noise() -> None:
    noise = daily_noise("BREAD", 1)
    assert noise != 1.0
    assert forecast(base_demand=100, noise=noise) == math.floor(100 * noise + 0.5)
    assert forecast(base_demand=100, noise=0.92) == 92
    assert forecast(base_demand=100, noise=1.04) == 104


def test_forecast_rejects_invalid_input() -> None:
    with pytest.raises(ValueError):
        forecast(base_demand=-1)
    with pytest.raises(ValueError):
        forecast(base_demand=float("nan"))
    with pytest.raises(ValueError):
        forecast(traffic=0)
    with pytest.raises(ValueError):
        forecast(traffic=float("nan"))
    with pytest.raises(ValueError):
        forecast(stock_qty=-1)
    with pytest.raises(ValueError):
        forecast(stock_qty=float("nan"))
    with pytest.raises(ValueError):
        forecast(season_factor=float("nan"))
    with pytest.raises(ValueError):
        forecast(noise=0)
    with pytest.raises(ValueError):
        forecast(noise=1.05)
    with pytest.raises(ValueError):
        price_factor(1, 1000, 1000)
    with pytest.raises(ValueError):
        price_factor(10**1000, 50, 1.5)
    with pytest.raises(ValueError):
        forecast(base_demand=10**1000)
