"""Hidden category strengths and EMA weight adaptation tests."""

import math

import pytest

from app.domain.adaptation import (
    EMA_ALPHA,
    FACTOR_TITLES,
    adapt_weights,
    apply_updates,
    error_percent,
    format_reason,
    format_title,
    infer_target,
)
from app.domain.demand import (
    FACTORS,
    WEIGHT_MAX,
    WEIGHT_MIN,
    demand_breakdown,
    demand_from_strengths,
    forecast_units,
    round_units,
)
from app.domain.truth import CATEGORY_STRENGTHS, DEFAULT_STRENGTHS, true_strengths


def neutral_weights() -> dict[str, float]:
    return {factor: 1.0 for factor in FACTORS}


def single_factor(
    factor: str,
    value: float,
) -> dict[str, float]:
    factors = neutral_weights()
    factors[factor] = value
    return factors


def test_category_strengths_cover_all_factors_and_bounds() -> None:
    assert CATEGORY_STRENGTHS
    for profile in CATEGORY_STRENGTHS.values():
        assert set(profile) == set(FACTORS)
        assert all(WEIGHT_MIN <= value <= WEIGHT_MAX for value in profile.values())
    assert set(DEFAULT_STRENGTHS) == set(FACTORS)


def test_true_strengths_returns_copy_and_default() -> None:
    profile = true_strengths("Продукты")
    profile["price"] = 99.0
    assert true_strengths("Продукты")["price"] == pytest.approx(1.02)
    assert true_strengths("Неизвестная категория") == DEFAULT_STRENGTHS


def test_infer_target_solves_the_exponent() -> None:
    target = infer_target(
        current_weight=1.0,
        factor_value=0.9,
        actual_units=863,
        forecast_units=900,
    )
    expected = 1.0 + math.log(863 / 900) / math.log(0.9)
    assert target == pytest.approx(expected)


def test_infer_target_skips_neutral_and_empty_observations() -> None:
    assert (
        infer_target(
            current_weight=1.0,
            factor_value=1.0,
            actual_units=120,
            forecast_units=100,
        )
        is None
    )
    assert (
        infer_target(
            current_weight=1.0,
            factor_value=0.9,
            actual_units=0,
            forecast_units=100,
        )
        is None
    )
    assert (
        infer_target(
            current_weight=1.0,
            factor_value=0.9,
            actual_units=100,
            forecast_units=0,
        )
        is None
    )


def test_infer_target_rejects_invalid_input() -> None:
    with pytest.raises(ValueError):
        infer_target(
            current_weight=1.0,
            factor_value=0.0,
            actual_units=10,
            forecast_units=10,
        )
    with pytest.raises(ValueError):
        infer_target(
            current_weight=1.0,
            factor_value=0.9,
            actual_units=-1,
            forecast_units=10,
        )
    with pytest.raises(ValueError):
        infer_target(
            current_weight=1.0,
            factor_value=0.9,
            actual_units=10,
            forecast_units=-1,
        )


def test_one_ema_step() -> None:
    updates = adapt_weights(
        factors=single_factor("price", 0.9),
        weights=neutral_weights(),
        actual_units=863,
        forecast_units=900,
    )

    assert len(updates) == 1
    update = updates[0]
    expected_target = 1.0 + math.log(863 / 900) / math.log(0.9)
    expected_new = round((1 - EMA_ALPHA) * 1.0 + EMA_ALPHA * expected_target, 3)

    assert update.factor == "price"
    assert update.old_value == 1.0
    assert update.target == pytest.approx(expected_target)
    assert update.new_value == pytest.approx(expected_new)
    assert update.new_value == pytest.approx(1.06)


@pytest.mark.parametrize(
    ("factor", "factor_value", "true_weight", "start"),
    [
        ("price", 0.90, 1.20, 0.80),
        ("season", 1.08, 0.85, 1.15),
        ("promo", 1.10, 1.30, 1.00),
        ("availability", 0.50, 1.25, 0.70),
    ],
)
def test_ema_converges_to_hidden_strength(
    factor: str,
    factor_value: float,
    true_weight: float,
    start: float,
) -> None:
    weight = start
    for _ in range(80):
        factors = single_factor(factor, factor_value)
        weights = neutral_weights()
        weights[factor] = weight
        forecast = round_units(1000 * factor_value**weight)
        actual = round_units(1000 * factor_value**true_weight)
        updates = adapt_weights(
            factors=factors,
            weights=weights,
            actual_units=actual,
            forecast_units=forecast,
        )
        assert len(updates) <= 1
        if updates:
            weight = updates[0].new_value

    assert weight == pytest.approx(true_weight, abs=0.02)


def test_weight_is_clamped_to_schema_range() -> None:
    weight = 1.99
    for _ in range(40):
        updates = adapt_weights(
            factors=single_factor("availability", 0.5),
            weights={**neutral_weights(), "availability": weight},
            actual_units=round_units(1000 * 0.5**2.5),
            forecast_units=round_units(1000 * 0.5**weight),
        )
        if updates:
            weight = updates[0].new_value
    assert weight == pytest.approx(WEIGHT_MAX, abs=0.01)


def test_multiple_informative_factors_update_together() -> None:
    factors = neutral_weights()
    factors.update({"price": 0.9, "season": 1.1, "promo": 1.1})
    updates = adapt_weights(
        factors=factors,
        weights=neutral_weights(),
        actual_units=1200,
        forecast_units=1000,
    )

    assert {update.factor for update in updates} == {"price", "season", "promo"}
    assert all(WEIGHT_MIN <= update.new_value <= WEIGHT_MAX for update in updates)


def test_no_update_when_forecast_matches_actual() -> None:
    updates = adapt_weights(
        factors={"price": 0.9, "season": 1.1, "promo": 1.1, "availability": 0.8},
        weights=neutral_weights(),
        actual_units=1000,
        forecast_units=1000,
    )
    assert updates == []


def test_updates_are_rounded_to_three_decimals() -> None:
    updates = adapt_weights(
        factors=single_factor("price", 0.9),
        weights=neutral_weights(),
        actual_units=863,
        forecast_units=900,
    )
    assert updates[0].new_value == round(updates[0].new_value, 3)


def test_apply_updates_returns_new_mapping() -> None:
    updates = adapt_weights(
        factors=single_factor("price", 0.9),
        weights=neutral_weights(),
        actual_units=863,
        forecast_units=900,
    )
    original = neutral_weights()
    updated = apply_updates(original, updates)

    assert original["price"] == 1.0
    assert updated["price"] == pytest.approx(1.06)
    assert updated["season"] == 1.0


def test_journal_title_and_reason() -> None:
    updates = adapt_weights(
        factors=single_factor("price", 0.9),
        weights=neutral_weights(),
        actual_units=863,
        forecast_units=900,
    )
    update = updates[0]

    assert FACTOR_TITLES["price"] == "Цена"
    assert format_title(update) == "Вес «Цена»: 1.00 → 1.06"
    assert format_reason(
        update,
        day=4,
        product_name="Хлеб",
        actual_units=863,
        forecast_units=900,
    ) == (
        "День 4. Хлеб: факт 863 шт. при прогнозе 900 шт. (-4.1%). "
        "Фактор «Цена» = 0.90 объясняет отклонение: вес 1.00 → 1.06."
    )
    assert error_percent(863, 900) == pytest.approx(-4.111, rel=1e-3)
    assert error_percent(10, 0) == 1000.0


def test_adaptation_works_with_shared_demand_factors() -> None:
    breakdown = demand_breakdown(
        base_demand=1000,
        traffic=1.0,
        effective_price=40,
        ref_price=50,
        elasticity=1.5,
        season_factor=1.0,
        promo_discount=0,
        stock_qty=10_000,
        weights=neutral_weights(),
    )
    forecast = forecast_units(
        base_demand=1000,
        traffic=1.0,
        effective_price=40,
        ref_price=50,
        elasticity=1.5,
        season_factor=1.0,
        promo_discount=0,
        stock_qty=10_000,
        weights=neutral_weights(),
    )
    actual = demand_from_strengths(breakdown, true_strengths("Продукты"))

    updates = adapt_weights(
        factors=breakdown.factors,
        weights=neutral_weights(),
        actual_units=actual,
        forecast_units=forecast,
    )

    assert {update.factor for update in updates} == {"price"}
    assert updates[0].new_value > 1.0
