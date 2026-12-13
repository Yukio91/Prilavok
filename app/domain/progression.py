"""Pure progression rules for shop, second point, and assortment unlocks."""

from __future__ import annotations

from dataclasses import dataclass

MAX_LEVEL = 3
SHOP_LEVEL = 2
POINT_LEVEL = 3

SHOP_MIN_DAY = 4
SHOP_MIN_CASH = 30_000
SHOP_MIN_REVENUE = 15_000
SHOP_MIN_SOLD = 200
SHOP_MIN_NET_PROFIT = 6_000
POINT_MIN_DAY = 7
POINT_MIN_CASH = 60_000
POINT_MIN_REVENUE = 60_000
POINT_MIN_SOLD = 800
POINT_MIN_NET_PROFIT = 25_000

SHOP_FEE = 5_000
POINT_FEE = 15_000
LEVEL_FEES = {SHOP_LEVEL: SHOP_FEE, POINT_LEVEL: POINT_FEE}

SHOP_STORE_NAME = "Магазин на Садовой"
SHOP_TRAFFIC = 1.6
SHOP_RENT = 350

POINT_STORE_NAME = "Вторая точка на Озёрной"
POINT_TRAFFIC = 0.8
POINT_RENT = 250


@dataclass(frozen=True)
class ProductTemplate:
    """Static data used when a new product enters the assortment."""

    sku: str
    name: str
    category: str
    unit: str
    cost: int
    ref_price: int
    base_demand: float
    elasticity: float
    price: int


SHOP_PRODUCTS = (
    ProductTemplate(
        sku="CHEESE",
        name="Сыр «Российский» 200 г",
        category="Продукты",
        unit="упак",
        cost=180,
        ref_price=279,
        base_demand=7.0,
        elasticity=1.4,
        price=269,
    ),
    ProductTemplate(
        sku="SAUSAGE",
        name="Колбаса варёная 300 г",
        category="Продукты",
        unit="упак",
        cost=210,
        ref_price=329,
        base_demand=6.0,
        elasticity=1.5,
        price=319,
    ),
    ProductTemplate(
        sku="JUICE",
        name="Сок яблочный 1 л",
        category="Напитки",
        unit="упак",
        cost=85,
        ref_price=139,
        base_demand=9.0,
        elasticity=1.5,
        price=135,
    ),
    ProductTemplate(
        sku="COOKIES",
        name="Печенье овсяное 300 г",
        category="Снеки",
        unit="упак",
        cost=65,
        ref_price=109,
        base_demand=8.0,
        elasticity=1.4,
        price=105,
    ),
)

POINT_PRODUCTS = (
    ProductTemplate(
        sku="ICE_CREAM",
        name="Мороженое пломбир 100 г",
        category="Снеки",
        unit="шт",
        cost=55,
        ref_price=99,
        base_demand=10.0,
        elasticity=1.6,
        price=95,
    ),
    ProductTemplate(
        sku="CHIPS",
        name="Чипсы картофельные 80 г",
        category="Снеки",
        unit="упак",
        cost=70,
        ref_price=129,
        base_demand=7.0,
        elasticity=1.5,
        price=125,
    ),
    ProductTemplate(
        sku="SOAP",
        name="Мыло туалетное",
        category="Бытовое",
        unit="шт",
        cost=40,
        ref_price=79,
        base_demand=6.0,
        elasticity=1.2,
        price=75,
    ),
    ProductTemplate(
        sku="BATTERY",
        name="Батарейки AA, 2 шт",
        category="Бытовое",
        unit="упак",
        cost=90,
        ref_price=159,
        base_demand=4.0,
        elasticity=1.3,
        price=149,
    ),
)


@dataclass(frozen=True)
class LevelRule:
    """Requirements and assortment for one level-up."""

    next_level: int
    min_day: int
    min_cash: int
    products: tuple[ProductTemplate, ...]
    fee: int = 0
    min_revenue: int = 0
    min_sold: int = 0
    min_net_profit: int = 0


LEVEL_RULES: dict[int, LevelRule] = {
    1: LevelRule(
        next_level=SHOP_LEVEL,
        min_day=SHOP_MIN_DAY,
        min_cash=SHOP_MIN_CASH,
        products=SHOP_PRODUCTS,
        fee=SHOP_FEE,
        min_revenue=SHOP_MIN_REVENUE,
        min_sold=SHOP_MIN_SOLD,
        min_net_profit=SHOP_MIN_NET_PROFIT,
    ),
    2: LevelRule(
        next_level=POINT_LEVEL,
        min_day=POINT_MIN_DAY,
        min_cash=POINT_MIN_CASH,
        products=POINT_PRODUCTS,
        fee=POINT_FEE,
        min_revenue=POINT_MIN_REVENUE,
        min_sold=POINT_MIN_SOLD,
        min_net_profit=POINT_MIN_NET_PROFIT,
    ),
}


@dataclass(frozen=True)
class ProgressionStep:
    """One level-up that is ready to apply."""

    level: int
    products: tuple[ProductTemplate, ...]
    fee: int = 0


@dataclass(frozen=True)
class ProgressionPlan:
    """All level-ups unlocked by the current day, cash, and trading totals."""

    level: int
    day: int
    cash: int
    steps: tuple[ProgressionStep, ...]
    revenue: int = 0
    sold: int = 0
    net_profit: int = 0


def plan_progression(
    *,
    level: int,
    day: int,
    cash: int,
    revenue: int = 0,
    sold: int = 0,
    net_profit: int = 0,
) -> ProgressionPlan:
    """Plan every level-up whose day, cash, and trading requirements are met.

    The plan is pure: it does not touch the database and does not spend cash.
    A high cash balance can unlock several levels in one call, so the service
    can apply the whole chain atomically.
    """
    if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= MAX_LEVEL:
        raise ValueError(f"level must be between 1 and {MAX_LEVEL}")
    if isinstance(day, bool) or not isinstance(day, int) or day < 1:
        raise ValueError("day must be a positive integer")
    if isinstance(cash, bool) or not isinstance(cash, int) or cash < 0:
        raise ValueError("cash must be a non-negative integer")
    for name, value in (
        ("revenue", revenue),
        ("sold", sold),
        ("net profit", net_profit),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")

    current = level
    steps: list[ProgressionStep] = []
    while current in LEVEL_RULES:
        rule = LEVEL_RULES[current]
        if (
            day < rule.min_day
            or cash < rule.min_cash
            or revenue < rule.min_revenue
            or sold < rule.min_sold
            or net_profit < rule.min_net_profit
        ):
            break
        steps.append(
            ProgressionStep(
                level=rule.next_level,
                products=rule.products,
                fee=rule.fee,
            )
        )
        current = rule.next_level

    return ProgressionPlan(
        level=level,
        day=day,
        cash=cash,
        steps=tuple(steps),
        revenue=revenue,
        sold=sold,
        net_profit=net_profit,
    )
