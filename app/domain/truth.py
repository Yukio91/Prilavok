"""Hidden per-category demand strengths used by the simulation."""

from __future__ import annotations

from app.domain.demand import FACTORS

CATEGORY_STRENGTHS: dict[str, dict[str, float]] = {
    "Продукты": {
        "price": 1.02,
        "season": 0.99,
        "promo": 1.00,
        "availability": 1.00,
    },
    "Напитки": {
        "price": 1.04,
        "season": 1.02,
        "promo": 1.03,
        "availability": 0.98,
    },
    "Снеки": {
        "price": 1.01,
        "season": 1.03,
        "promo": 1.04,
        "availability": 1.01,
    },
    "Бытовое": {
        "price": 0.98,
        "season": 0.97,
        "promo": 1.00,
        "availability": 0.99,
    },
}

DEFAULT_STRENGTHS: dict[str, float] = {factor: 1.0 for factor in FACTORS}


def true_strengths(category: str) -> dict[str, float]:
    """Return a copy of the hidden strengths for a product category."""
    profile = CATEGORY_STRENGTHS.get(category, DEFAULT_STRENGTHS)
    return {factor: float(profile[factor]) for factor in FACTORS}
