"""Pure day simulation tests."""

import pytest

from app.domain.demand import (
    FACTORS,
    daily_noise,
    demand_breakdown,
    demand_from_strengths,
    round_units,
)
from app.domain.simulation import (
    ListingInput,
    simulate_day,
    simulate_line,
)
from app.domain.truth import true_strengths


def neutral_weights() -> dict[str, float]:
    return {factor: 1.0 for factor in FACTORS}


def listing(**overrides: object) -> ListingInput:
    values: dict[str, object] = {
        "store_id": 1,
        "product_id": 1,
        "sku": "TEST",
        "name": "Тестовый товар",
        "category": "Продукты",
        "unit": "шт",
        "price": 45,
        "promo_discount": 0,
        "stock_qty": 1000,
        "cost": 20,
        "ref_price": 50,
        "base_demand": 100.0,
        "elasticity": 1.5,
        "traffic": 1.0,
        "weights": neutral_weights(),
    }
    values.update(overrides)
    return ListingInput(**values)


def hidden(category: str = "Продукты") -> dict[str, dict[str, float]]:
    return {category: true_strengths(category)}


def test_simulate_line_matches_shared_breakdown() -> None:
    item = listing(price=40)
    strengths = true_strengths("Продукты")
    line = simulate_line(
        item,
        day=1,
        season_factor=1.0,
        hidden_strengths=strengths,
    )

    breakdown = demand_breakdown(
        base_demand=item.base_demand,
        traffic=item.traffic,
        effective_price=40,
        ref_price=item.ref_price,
        elasticity=item.elasticity,
        season_factor=1.0,
        promo_discount=0,
        stock_qty=item.stock_qty,
        weights=item.weights,
    )
    expected_demand = demand_from_strengths(
        breakdown,
        strengths,
        noise=daily_noise(item.sku, 1),
    )

    assert line.effective_price == 40
    assert line.forecast_units == round_units(breakdown.expected_units)
    assert line.demand_units == expected_demand
    assert line.sold_units == min(item.stock_qty, expected_demand)
    assert line.lost_units == expected_demand - line.sold_units
    assert line.revenue == line.sold_units * 40
    assert line.cogs == line.sold_units * 20
    assert line.gross_profit == line.revenue - line.cogs
    assert line.factors == breakdown.factors


def test_simulate_line_limits_sales_to_stock() -> None:
    line = simulate_line(
        listing(stock_qty=5, base_demand=100.0, price=35),
        day=2,
        season_factor=1.0,
        hidden_strengths=true_strengths("Продукты"),
    )

    assert line.demand_units > 5
    assert line.sold_units == 5
    assert line.lost_units == line.demand_units - 5
    assert line.revenue == 5 * 35
    assert line.cogs == 5 * 20


def test_simulate_line_applies_promo_discount() -> None:
    line = simulate_line(
        listing(price=45, promo_discount=10),
        day=1,
        season_factor=1.0,
        hidden_strengths=true_strengths("Продукты"),
    )

    assert line.effective_price == 41
    assert line.factors["promo"] == pytest.approx(1.10)


def test_simulate_day_aggregates_product_across_stores() -> None:
    first = listing(store_id=1, price=45, traffic=1.0)
    second = listing(store_id=2, price=40, traffic=1.2)
    simulation = simulate_day(
        [first, second],
        day=1,
        season_factor=1.0,
        hidden_strengths=hidden("Продукты"),
    )

    assert len(simulation.lines) == 2
    assert len(simulation.products) == 1
    product = simulation.products[0]
    assert product.forecast_units == sum(line.forecast_units for line in simulation.lines)
    assert product.demand_units == sum(line.demand_units for line in simulation.lines)
    assert simulation.totals.forecast_units == product.forecast_units
    assert simulation.totals.demand_units == product.demand_units
    assert simulation.totals.revenue == sum(line.revenue for line in simulation.lines)
    assert simulation.totals.gross_profit == (
        simulation.totals.revenue - simulation.totals.cogs
    )


def test_simulate_day_updates_weights_from_hidden_strengths() -> None:
    simulation = simulate_day(
        [
            listing(
                category="Напитки",
                price=40,
                promo_discount=10,
                stock_qty=30,
                base_demand=100.0,
            )
        ],
        day=1,
        season_factor=1.0,
        hidden_strengths=hidden("Напитки"),
    )

    product = simulation.products[0]
    assert product.updates
    assert {update.factor for update in product.updates} <= set(FACTORS)
    assert all(0.2 <= update.new_value <= 2.0 for update in product.updates)
    assert any(update.factor == "price" for update in product.updates)
    assert all(update.shared for update in product.updates)


def test_simulate_day_empty_is_zeroed() -> None:
    simulation = simulate_day(
        [],
        day=1,
        season_factor=1.0,
        hidden_strengths={},
    )

    assert simulation.lines == ()
    assert simulation.products == ()
    assert simulation.totals.revenue == 0
    assert simulation.totals.cogs == 0
    assert simulation.totals.demand_units == 0
    assert simulation.totals.lost_units == 0


def test_simulate_day_requires_hidden_strengths() -> None:
    with pytest.raises(ValueError, match="missing hidden strengths"):
        simulate_day(
            [listing()],
            day=1,
            season_factor=1.0,
            hidden_strengths={},
        )


def test_simulate_day_rejects_invalid_day() -> None:
    for bad_day in (0, -1, 1.5, float("nan"), True):
        with pytest.raises(ValueError, match="day"):
            simulate_day(
                [],
                day=bad_day,  # type: ignore[arg-type]
                season_factor=1.0,
                hidden_strengths={},
            )


def test_simulate_day_rejects_invalid_season() -> None:
    for bad_season in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            simulate_day(
                [],
                day=1,
                season_factor=bad_season,
                hidden_strengths={},
            )


def test_simulate_line_rejects_fractional_stock_or_cost() -> None:
    for bad_value in (1.5, 2.25):
        with pytest.raises(ValueError, match="whole number"):
            simulate_line(
                listing(stock_qty=bad_value),
                day=1,
                season_factor=1.0,
                hidden_strengths=true_strengths("Продукты"),
            )
        with pytest.raises(ValueError, match="whole number"):
            simulate_line(
                listing(cost=bad_value),
                day=1,
                season_factor=1.0,
                hidden_strengths=true_strengths("Продукты"),
            )


def test_simulation_is_deterministic() -> None:
    item = listing()
    first = simulate_line(
        item,
        day=3,
        season_factor=1.05,
        hidden_strengths=true_strengths("Продукты"),
    )
    second = simulate_line(
        item,
        day=3,
        season_factor=1.05,
        hidden_strengths=true_strengths("Продукты"),
    )

    assert first == second


def test_negative_cost_is_rejected() -> None:
    with pytest.raises(ValueError):
        simulate_line(
            listing(cost=-1),
            day=1,
            season_factor=1.0,
            hidden_strengths=true_strengths("Продукты"),
        )
