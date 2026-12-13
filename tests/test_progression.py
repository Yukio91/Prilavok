"""Pure progression rule tests."""

import pytest

from app.domain.progression import (
    MAX_LEVEL,
    POINT_MIN_CASH,
    POINT_MIN_DAY,
    POINT_MIN_NET_PROFIT,
    POINT_MIN_REVENUE,
    POINT_MIN_SOLD,
    POINT_PRODUCTS,
    SHOP_MIN_CASH,
    SHOP_MIN_DAY,
    SHOP_MIN_NET_PROFIT,
    SHOP_MIN_REVENUE,
    SHOP_MIN_SOLD,
    SHOP_PRODUCTS,
    plan_progression,
)

QUALIFYING = {
    "revenue": POINT_MIN_REVENUE,
    "sold": POINT_MIN_SOLD,
    "net_profit": POINT_MIN_NET_PROFIT,
}


def test_demo_morning_is_below_the_shop_threshold() -> None:
    plan = plan_progression(level=1, day=4, cash=19_943)

    assert plan.steps == ()
    assert plan.level == 1


def test_shop_unlocks_exactly_at_its_thresholds() -> None:
    plan = plan_progression(
        level=1,
        day=SHOP_MIN_DAY,
        cash=SHOP_MIN_CASH,
        revenue=SHOP_MIN_REVENUE,
        sold=SHOP_MIN_SOLD,
        net_profit=SHOP_MIN_NET_PROFIT,
    )

    assert [step.level for step in plan.steps] == [2]
    assert plan.steps[0].products == SHOP_PRODUCTS


@pytest.mark.parametrize(
    ("day", "cash"),
    [
        (SHOP_MIN_DAY - 1, 100_000),
        (SHOP_MIN_DAY, SHOP_MIN_CASH - 1),
    ],
)
def test_shop_requires_both_day_and_cash(day: int, cash: int) -> None:
    assert plan_progression(level=1, day=day, cash=cash, **QUALIFYING).steps == ()


def test_level_two_can_unlock_the_second_point() -> None:
    plan = plan_progression(
        level=2, day=POINT_MIN_DAY, cash=POINT_MIN_CASH, **QUALIFYING
    )

    assert [step.level for step in plan.steps] == [3]
    assert plan.steps[0].products == POINT_PRODUCTS


@pytest.mark.parametrize(
    ("day", "cash"),
    [
        (POINT_MIN_DAY - 1, 100_000),
        (POINT_MIN_DAY, POINT_MIN_CASH - 1),
    ],
)
def test_point_requires_both_day_and_cash(day: int, cash: int) -> None:
    assert plan_progression(level=2, day=day, cash=cash, **QUALIFYING).steps == ()


def test_high_cash_unlocks_the_whole_chain() -> None:
    plan = plan_progression(
        level=1, day=POINT_MIN_DAY, cash=100_000, **QUALIFYING
    )

    assert [step.level for step in plan.steps] == [2, 3]
    assert plan.steps[0].products == SHOP_PRODUCTS
    assert plan.steps[1].products == POINT_PRODUCTS


def test_max_level_is_a_noop() -> None:
    plan = plan_progression(level=MAX_LEVEL, day=100, cash=10_000_000)

    assert plan.steps == ()


@pytest.mark.parametrize("level", [0, 4, -1])
def test_invalid_level_is_rejected(level: int) -> None:
    with pytest.raises(ValueError, match="level"):
        plan_progression(level=level, day=1, cash=0)


@pytest.mark.parametrize("day", [0, -1])
def test_invalid_day_is_rejected(day: int) -> None:
    with pytest.raises(ValueError, match="day"):
        plan_progression(level=1, day=day, cash=0)


def test_invalid_cash_is_rejected() -> None:
    with pytest.raises(ValueError, match="cash"):
        plan_progression(level=1, day=1, cash=-1)


def test_boolean_values_are_rejected() -> None:
    with pytest.raises(ValueError, match="level"):
        plan_progression(level=True, day=1, cash=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="day"):
        plan_progression(level=1, day=True, cash=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="cash"):
        plan_progression(level=1, day=1, cash=True)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "stats",
    [
        {"revenue": SHOP_MIN_REVENUE - 1, "sold": 10_000, "net_profit": 100_000},
        {"revenue": 100_000, "sold": SHOP_MIN_SOLD - 1, "net_profit": 100_000},
        {"revenue": 100_000, "sold": 10_000, "net_profit": SHOP_MIN_NET_PROFIT - 1},
    ],
)
def test_shop_requires_trading_totals(stats: dict[str, int]) -> None:
    plan = plan_progression(
        level=1,
        day=SHOP_MIN_DAY,
        cash=SHOP_MIN_CASH,
        **stats,
    )

    assert plan.steps == ()


def test_catalogs_have_four_unique_products_each() -> None:
    products = SHOP_PRODUCTS + POINT_PRODUCTS
    skus = [product.sku for product in products]

    assert len(SHOP_PRODUCTS) == 4
    assert len(POINT_PRODUCTS) == 4
    assert len(set(skus)) == len(skus)
    assert all(product.price > 0 and product.cost >= 0 for product in products)
