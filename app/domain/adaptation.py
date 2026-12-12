"""EMA adaptation of demand weights from daily outcomes."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from app.domain.demand import FACTORS, clamp_weight

EMA_ALPHA = 0.15
MIN_LOG_FACTOR = 0.04
MAX_TARGET_DELTA = 0.5
WEIGHT_PRECISION = 3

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
    shared: bool = False


def _validate_units(actual_units: int, forecast_units: int) -> None:
    actual = float(actual_units)
    forecast = float(forecast_units)
    if not math.isfinite(actual) or not math.isfinite(forecast):
        raise ValueError("units must be finite")
    if actual < 0 or forecast < 0:
        raise ValueError("units must be non-negative")


def _log_factor(factor_value: float) -> float:
    value = float(factor_value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("factor value must be positive and finite")
    return math.log(value)


def _bounded_target(current_weight: float, delta: float) -> float:
    """Move a weight by a bounded delta and keep it inside the schema range."""
    bounded = max(-MAX_TARGET_DELTA, min(MAX_TARGET_DELTA, delta))
    return clamp_weight(current_weight + bounded)


def infer_target(
    *,
    current_weight: float,
    factor_value: float,
    actual_units: int,
    forecast_units: int,
) -> float | None:
    """Infer the factor strength implied by actual demand versus forecast.

    With ``demand = base * factor ** weight``, solving for the exponent gives
    ``weight + ln(actual / forecast) / ln(factor)``. This single-factor view is
    useful for diagnostics; ``adapt_weights`` distributes the residual across
    all informative factors. Factors close to neutral carry no usable signal.
    """
    _validate_units(actual_units, forecast_units)
    log_factor = _log_factor(factor_value)
    if actual_units == 0 or forecast_units == 0:
        return None
    if abs(log_factor) < MIN_LOG_FACTOR:
        return None

    log_error = math.log(actual_units / forecast_units)
    return _bounded_target(current_weight, log_error / log_factor)


def adapt_weights(
    *,
    factors: Mapping[str, float],
    weights: Mapping[str, float],
    actual_units: int,
    forecast_units: int,
) -> list[WeightUpdate]:
    """Update informative factor weights with one shared EMA step.

    A daily total only identifies the combined multiplier, not each exponent.
    The forecast error is therefore projected onto the informative factor
    directions: each factor receives a share proportional to its log value.
    With a single informative factor this is exactly
    ``ln(actual / forecast) / ln(factor)``. Repeated observations with varying
    factors converge to the hidden strengths when the factors are identifiable.
    """
    _validate_units(actual_units, forecast_units)
    if actual_units == 0 or forecast_units == 0:
        return []

    informative: list[tuple[str, float, float]] = []
    for factor in FACTORS:
        factor_value = float(factors.get(factor, 1.0))
        log_factor = _log_factor(factor_value)
        if abs(log_factor) >= MIN_LOG_FACTOR:
            informative.append((factor, factor_value, log_factor))

    if not informative:
        return []

    denominator = sum(log_factor**2 for _, _, log_factor in informative)
    log_error = math.log(actual_units / forecast_units)
    shared = len(informative) > 1
    updates: list[WeightUpdate] = []

    for factor, factor_value, log_factor in informative:
        current = round(
            clamp_weight(weights.get(factor, 1.0)),
            WEIGHT_PRECISION,
        )
        target = _bounded_target(current, log_error * log_factor / denominator)
        new_value = round(
            clamp_weight((1.0 - EMA_ALPHA) * current + EMA_ALPHA * target),
            WEIGHT_PRECISION,
        )
        if new_value == current:
            continue

        updates.append(
            WeightUpdate(
                factor=factor,
                old_value=current,
                new_value=new_value,
                target=target,
                factor_value=factor_value,
                shared=shared,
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
    """Signed forecast error in percent; a zero forecast is not comparable."""
    actual = float(actual_units)
    forecast = float(forecast_units)
    if not math.isfinite(actual) or not math.isfinite(forecast):
        raise ValueError("units must be finite")
    if actual < 0 or forecast <= 0:
        raise ValueError("actual must be non-negative and forecast must be positive")
    return (actual - forecast) / forecast * 100.0


def format_title(update: WeightUpdate) -> str:
    """Short journal title for one weight change."""
    return (
        f"Вес «{FACTOR_TITLES[update.factor]}»: "
        f"{update.old_value:.3f} → {update.new_value:.3f}"
    )


def _format_factor_value(value: float) -> str:
    """Show a factor value with up to three decimals and no trailing zeros."""
    return f"{value:.3f}".rstrip("0").rstrip(".")


def format_reason(
    update: WeightUpdate,
    *,
    day: int,
    product_name: str,
    unit: str,
    actual_units: int,
    forecast_units: int,
) -> str:
    """Human-readable explanation of why a weight moved."""
    unit_value = unit.strip()
    if not unit_value:
        raise ValueError("unit must not be empty")

    delta = error_percent(actual_units, forecast_units)
    cause = "часть отклонения" if update.shared else "отклонение"
    return (
        f"День {day}. {product_name}: факт {actual_units} {unit_value} "
        f"при прогнозе {forecast_units} {unit_value} ({delta:+.1f}%). "
        f"Фактор «{FACTOR_TITLES[update.factor]}» = "
        f"{_format_factor_value(update.factor_value)} объясняет {cause}: "
        f"вес {update.old_value:.3f} → {update.new_value:.3f}."
    )
