"""Seven-day season calendar used when a new game day opens."""

from __future__ import annotations

from dataclasses import dataclass

WEEK_LENGTH = 7


@dataclass(frozen=True)
class Season:
    """Season factor and player-facing label for one game day."""

    day: int
    weekday: int
    factor: float
    label: str


SEASON_CYCLE = (
    Season(day=1, weekday=1, factor=0.90, label="Понедельник, тихий старт"),
    Season(day=2, weekday=2, factor=0.95, label="Вторник, промо на шоколад"),
    Season(day=3, weekday=3, factor=1.00, label="Среда, середина недели"),
    Season(day=4, weekday=4, factor=1.05, label="Четверг, вечерние покупки"),
    Season(day=5, weekday=5, factor=1.10, label="Пятница, начало выходных"),
    Season(day=6, weekday=6, factor=1.20, label="Суббота, выходной день"),
    Season(day=7, weekday=7, factor=1.15, label="Воскресенье, семейные покупки"),
)


def season_for_day(day: int) -> Season:
    """Return the deterministic season for a positive game day."""
    if isinstance(day, bool) or not isinstance(day, int) or day < 1:
        raise ValueError("day must be a positive integer")

    template = SEASON_CYCLE[(day - 1) % WEEK_LENGTH]
    return Season(
        day=day,
        weekday=template.weekday,
        factor=template.factor,
        label=template.label,
    )
