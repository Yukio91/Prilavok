"""EMA adaptation of demand weights from daily outcomes."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from app.domain.demand import FACTORS, clamp_weight

EMA_ALPHA = 0.15
MIN_LOG_FACTOR = 0.02
WEIGHT_PRECISION = 3
WEIGHT_EPSILON = 10**-WEIGHT_PRECISION

FACTOR_TITLES = {
    "price": "Цена",
    "season": "Сезонность",
    "promo": "Промо",
    "availability": "Наличие",
}


@dataclass(frozen=True)
class WeightUpdate:
    """One changed factor weight with the observation behind it."""

    factor: str
    old_value: float
    new_value: float
    target: float
    factor_value: float


def infer_target(
    *,
    current_weight: float,
    factor_value: float,
    actual_units: int,
    forecast_units: int,
) -> float | None:
    """Infer the factor strength implied by actual demand versus forecast.

    With ``demand = base * factor ** weight``, solving for the exponent gives
    ``weight + ln(actual / forecast) / ln(factor)``. Factors close to neutral
    carry no usable signal and return ``None``.
    """
    if actual_units < 0 or forecast_units < 0:
        raise ValueError("units must be non-negative")
    if factor_value <= 0:
        raise ValueError("factor value must be positive")
    if actual_units == 0 or forecast_units == 0:
        return None

    log_factor = math.log(factor_value)
    if abs(log_factor) < MIN_LOG_FACTOR:
        return None

    log_error = math.log(actual_units / forecast_units)
    return clamp_weight(current_weight + log_error / log_factor)


def adapt_weights(
    *,
    factors: Mapping[str, float],
    weights: Mapping[str, float],
    actual_units: int,
    forecast_units: int,
) -> list[WeightUpdate]:
    """Update every informative factor weight with one EMA step."""
    if actual_units < 0 or forecast_units < 0:
        raise ValueError("units must be non-negative")

    updates: list[WeightUpdate] = []
    for factor in FACTORS:
        current = round(
            clamp_weight(weights.get(factor, 1.0)),
            WEIGHT_PRECISION,
        )
        factor_value = float(factors.get(factor, 1.0))
        target = infer_target(
            current_weight=current,
            factor_value=factor_value,
            actual_units=actual_units,
            forecast_units=forecast_units,
        )
        if target is None:
            continue

        new_value = round(
            clamp_weight((1.0 - EMA_ALPHA) * current + EMA_ALPHA * target),
            WEIGHT_PRECISION,
        )
        if abs(new_value - current) < WEIGHT_EPSILON:
            continue

        updates.append(
            WeightUpdate(
                factor=factor,
                old_value=current,
                new_value=new_value,
                target=target,
                factor_value=factor_value,
            )
        )

    return updates


def apply_updates(
    weights: Mapping[str, float],
    updates: Iterable[WeightUpdate],
) -> dict[str, float]:
    """Return a new weight mapping with the updates applied."""
    result = {factor: float(weights.get(factor, 1.0)) for factor in FACTORS}
    for update in updates:
        result[update.factor] = update.new_value
    return result


def error_percent(actual_units: int, forecast_units: int) -> float:
    """Signed forecast error in percent, safe for a zero forecast."""
    return (actual_units - forecast_units) / max(forecast_units, 1) * 100.0


def format_title(update: WeightUpdate) -> str:
    """Short journal title for one weight change."""
    return (
        f"Вес «{FACTOR_TITLES[update.factor]}»: "
        f"{update.old_value:.2f} → {update.new_value:.2f}"
    )


def format_reason(
    update: WeightUpdate,
    *,
    day: int,
    product_name: str,
    actual_units: int,
    forecast_units: int,
) -> str:
    """Human-readable explanation of why a weight moved."""
    delta = error_percent(actual_units, forecast_units)
    return (
        f"День {day}. {product_name}: факт {actual_units} шт. "
        f"при прогнозе {forecast_units} шт. ({delta:+.1f}%). "
        f"Фактор «{FACTOR_TITLES[update.factor]}» = "
        f"{update.factor_value:.2f} объясняет отклонение: "
        f"вес {update.old_value:.2f} → {update.new_value:.2f}."
    )
