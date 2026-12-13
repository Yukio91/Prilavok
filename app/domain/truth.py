"""Hidden per-category demand strengths used by the simulation."""

from __future__ import annotations

from app.domain.demand import FACTORS

CATEGORY_STRENGTHS: dict[str, dict[str, float]] = {
    "Продукты": {
        "price": 1.06,
        "season": 0.97,
        "promo": 1.00,
        "availability": 1.00,
    },
    "Напитки": {
        "price": 1.12,
        "season": 1.06,
        "promo": 1.09,
        "availability": 0.94,
    },
    "Снеки": {
        "price": 1.03,
        "season": 1.09,
        "promo": 1.12,
        "availability": 1.03,
    },
    "Бытовое": {
        "price": 0.94,
        "season": 0.91,
        "promo": 1.00,
        "availability": 0.97,
    },
}

DEFAULT_STRENGTHS: dict[str, float] = {factor: 1.0 for factor in FACTORS}


def true_strengths(category: str) -> dict[str, float]:
    """Return a copy of the hidden strengths for a product category."""
    profile = CATEGORY_STRENGTHS.get(category, DEFAULT_STRENGTHS)
    return {factor: float(profile[factor]) for factor in FACTORS}
