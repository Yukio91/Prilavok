"""Pure morning automation rule tests."""

import pytest

from app.domain.automation import (
    AutomationListing,
    AutomationScope,
    plan_automation,
    plan_orders,
    plan_promos,
    planning_forecast,
)
from app.domain.demand import FACTORS


def neutral_weights() -> dict[str, float]:
    return {factor: 1.0 for factor in FACTORS}


def listing(**overrides: object) -> AutomationListing:
    values: dict[str, object] = {
        "store_id": 1,
        "product_id": 1,
        "sku": "TEST",
        "name": "Тестовый товар",
        "unit": "шт",
        "price": 100,
        "promo_discount": 0,
        "stock_qty": 0,
        "cost": 40,
        "ref_price": 100,
        "base_demand": 10.0,
        "elasticity": 1.5,
        "traffic": 1.0,
        "weights": neutral_weights(),
    }
    values.update(overrides)
    return AutomationListing(**values)


def test_plan_orders_buys_up_to_target_coverage() -> None:
    plans = plan_orders(
        [listing(stock_qty=5)],
        season_factor=1.0,
        target_days=2.0,
        budget=10_000,
    )

    assert len(plans) == 1
    order = plans[0]
    assert order.forecast_units == 10
    assert order.target_units == 20
    assert order.stock_before == 5
    assert order.qty == 15
    assert order.unit_cost == 40
    assert order.total_cost == 600
    assert order.budget_limited is False


def test_plan_orders_respects_store_and_product_scope() -> None:
    listings = [
        listing(store_id=1, product_id=1, stock_qty=0),
        listing(store_id=2, product_id=1, stock_qty=0),
        listing(store_id=1, product_id=2, stock_qty=0),
    ]

    by_product = plan_orders(
        listings,
        season_factor=1.0,
        target_days=2.0,
        budget=10_000,
        scope=AutomationScope(product_id=2),
    )
    by_store = plan_orders(
        listings,
        season_factor=1.0,
        target_days=2.0,
        budget=10_000,
        scope=AutomationScope(store_id=2),
    )

    assert [(p.listing.store_id, p.listing.product_id) for p in by_product] == [(1, 2)]
    assert [(p.listing.store_id, p.listing.product_id) for p in by_store] == [(2, 1)]


def test_plan_promos_respects_scope() -> None:
    listings = [
        listing(store_id=1, product_id=1, stock_qty=100),
        listing(store_id=1, product_id=2, stock_qty=100),
    ]

    plans = plan_promos(
        listings,
        season_factor=1.0,
        trigger_days=3.0,
        discount=10,
        scope=AutomationScope(product_id=2),
    )

    assert [p.listing.product_id for p in plans] == [2]


def test_scope_rejects_non_positive_ids() -> None:
    with pytest.raises(ValueError, match="positive integer"):
        AutomationScope(store_id=0)


def test_plan_orders_skips_a_filled_shelf() -> None:
    assert (
        plan_orders(
            [listing(stock_qty=20)],
            season_factor=1.0,
            target_days=2.0,
            budget=10_000,
        )
        == ()
    )


def test_plan_orders_respects_budget_and_returns_zero_quantity_plans() -> None:
    plans = plan_orders(
        [
            listing(product_id=1, stock_qty=0),
            listing(product_id=2, stock_qty=0),
        ],
        season_factor=1.0,
        target_days=2.0,
        budget=300,
    )

    assert [(plan.qty, plan.total_cost) for plan in plans] == [(7, 280), (0, 0)]
    assert all(plan.budget_limited for plan in plans)
    assert sum(plan.total_cost for plan in plans) == 280


def test_plan_orders_handles_zero_cost_products() -> None:
    plans = plan_orders(
        [listing(stock_qty=0, cost=0)],
        season_factor=1.0,
        target_days=2.0,
        budget=0,
    )

    assert len(plans) == 1
    assert plans[0].qty == 20
    assert plans[0].total_cost == 0
    assert plans[0].budget_limited is False


def test_planning_forecast_ignores_current_stock_and_uses_season() -> None:
    empty = listing(stock_qty=0)
    full = listing(stock_qty=1000)

    assert planning_forecast(empty, season_factor=1.0) == 10
    assert planning_forecast(full, season_factor=1.0) == 10
    assert planning_forecast(empty, season_factor=2.0) == 20


def test_plan_promos_triggers_only_above_the_threshold() -> None:
    above = plan_promos(
        [listing(stock_qty=31)],
        season_factor=1.0,
        trigger_days=3.0,
        discount=10,
    )
    at_threshold = plan_promos(
        [listing(stock_qty=30)],
        season_factor=1.0,
        trigger_days=3.0,
        discount=10,
    )

    assert len(above) == 1
    assert above[0].stock_days == pytest.approx(3.1)
    assert above[0].old_price == 100
    assert above[0].new_price == 90
    assert above[0].new_discount == 10
    assert at_threshold == ()


def test_plan_promos_skips_an_existing_promo() -> None:
    assert (
        plan_promos(
            [listing(stock_qty=100, promo_discount=5)],
            season_factor=1.0,
            trigger_days=3.0,
            discount=10,
        )
        == ()
    )


def test_plan_promos_skips_discounts_below_cost() -> None:
    assert (
        plan_promos(
            [listing(stock_qty=100, price=100, cost=95)],
            season_factor=1.0,
            trigger_days=3.0,
            discount=10,
        )
        == ()
    )


def test_plan_promos_skips_products_without_demand() -> None:
    assert (
        plan_promos(
            [listing(stock_qty=100, base_demand=0.0)],
            season_factor=1.0,
            trigger_days=3.0,
            discount=10,
        )
        == ()
    )


def test_auto_promo_is_ignored_for_the_next_order_target() -> None:
    """A promo applied by automation must not inflate a repeated order."""
    first = plan_automation(
        [listing(stock_qty=0)],
        season_factor=1.0,
        order_enabled=True,
        target_days=4.0,
        budget=10_000,
        promo_enabled=True,
        promo_discount=15,
        promo_trigger_days=3.0,
    )
    assert first.orders[0].qty == 40
    assert first.promos[0].new_discount == 15

    after_promo = listing(
        stock_qty=40,
        promo_discount=15,
        promo_source="auto",
    )
    second = plan_automation(
        [after_promo],
        season_factor=1.0,
        order_enabled=True,
        target_days=4.0,
        budget=10_000,
        promo_enabled=True,
        promo_discount=15,
        promo_trigger_days=3.0,
    )

    assert second.orders == ()
    assert second.promos == ()


def test_manual_promo_still_affects_the_order_target() -> None:
    plans = plan_orders(
        [listing(stock_qty=0, promo_discount=15, promo_source="manual")],
        season_factor=1.0,
        target_days=2.0,
        budget=10_000,
    )

    assert plans[0].forecast_units > 10


def test_plan_automation_orders_low_stock_and_promotes_overstock() -> None:
    low = listing(product_id=1, name="Хлеб", stock_qty=0)
    over = listing(product_id=2, name="Салфетки", stock_qty=40)

    plan = plan_automation(
        [low, over],
        season_factor=1.0,
        order_enabled=True,
        target_days=2.0,
        budget=10_000,
        promo_enabled=True,
        promo_discount=10,
        promo_trigger_days=3.0,
    )

    assert [(order.listing.product_id, order.qty) for order in plan.orders] == [(1, 20)]
    assert [(promo.listing.product_id, promo.new_discount) for promo in plan.promos] == [
        (2, 10)
    ]
    assert plan.total_cost == 800


def test_plan_automation_does_not_promote_a_freshly_filled_shelf() -> None:
    plan = plan_automation(
        [listing(stock_qty=0)],
        season_factor=1.0,
        order_enabled=True,
        target_days=2.0,
        budget=10_000,
        promo_enabled=True,
        promo_discount=10,
        promo_trigger_days=3.0,
    )

    assert plan.orders[0].qty == 20
    assert plan.promos == ()


def test_plan_automation_skips_disabled_rules() -> None:
    plan = plan_automation(
        [listing(stock_qty=0)],
        season_factor=1.0,
        order_enabled=False,
        target_days=2.0,
        budget=0,
        promo_enabled=False,
        promo_discount=10,
        promo_trigger_days=3.0,
    )

    assert plan.orders == ()
    assert plan.promos == ()
    assert plan.total_cost == 0


@pytest.mark.parametrize(
    "bad_value",
    [0, -1, 30.1, float("nan"), float("inf"), True, 10**1000],
)
def test_plan_orders_rejects_invalid_target_days(bad_value: object) -> None:
    with pytest.raises(ValueError):
        plan_orders(
            [],
            season_factor=1.0,
            target_days=bad_value,  # type: ignore[arg-type]
            budget=100,
        )


@pytest.mark.parametrize("bad_budget", [-1, 1.5, float("nan"), True, 10**1000])
def test_plan_orders_rejects_invalid_budget(bad_budget: object) -> None:
    with pytest.raises(ValueError):
        plan_orders(
            [],
            season_factor=1.0,
            target_days=2.0,
            budget=bad_budget,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "bad_value",
    [0, -1, 30.1, float("nan"), True, 10**1000],
)
def test_plan_promos_rejects_invalid_trigger_days(bad_value: object) -> None:
    with pytest.raises(ValueError):
        plan_promos(
            [],
            season_factor=1.0,
            trigger_days=bad_value,  # type: ignore[arg-type]
            discount=10,
        )


def test_plan_promos_rejects_an_unsupported_discount() -> None:
    with pytest.raises(ValueError):
        plan_promos([], season_factor=1.0, trigger_days=3.0, discount=7)


@pytest.mark.parametrize("bad_stock", [-1, 1.5, float("nan"), True])
def test_plan_orders_rejects_invalid_stock(bad_stock: object) -> None:
    with pytest.raises(ValueError):
        plan_orders(
            [listing(stock_qty=bad_stock)],  # type: ignore[arg-type]
            season_factor=1.0,
            target_days=2.0,
            budget=100,
        )


@pytest.mark.parametrize("bad_cost", [-1, 1.5, float("nan"), True])
def test_plan_promos_rejects_invalid_cost(bad_cost: object) -> None:
    with pytest.raises(ValueError):
        plan_promos(
            [listing(stock_qty=100, cost=bad_cost)],  # type: ignore[arg-type]
            season_factor=1.0,
            trigger_days=3.0,
            discount=10,
        )
