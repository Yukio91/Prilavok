"""Deterministic seven-day season calendar tests."""

import pytest

from app.domain.calendar import WEEK_LENGTH, season_for_day


def test_week_cycle_is_deterministic() -> None:
    expected = [
        (1, 1, 0.90, "Понедельник, тихий старт"),
        (2, 2, 0.95, "Вторник, промо на шоколад"),
        (3, 3, 1.00, "Среда, середина недели"),
        (4, 4, 1.05, "Четверг, вечерние покупки"),
        (5, 5, 1.10, "Пятница, начало выходных"),
        (6, 6, 1.20, "Суббота, выходной день"),
        (7, 7, 1.15, "Воскресенье, семейные покупки"),
    ]

    for day, weekday, factor, label in expected:
        season = season_for_day(day)
        assert season.day == day
        assert season.weekday == weekday
        assert season.factor == factor
        assert season.label == label

    eighth = season_for_day(8)
    assert eighth.day == 8
    assert eighth.weekday == 1
    assert eighth.factor == 0.90
    assert eighth.label == "Понедельник, тихий старт"
    assert WEEK_LENGTH == 7


def test_calendar_keeps_the_weekday_and_factor_in_sync() -> None:
    for day in range(1, 30):
        season = season_for_day(day)
        assert season.weekday == ((day - 1) % WEEK_LENGTH) + 1
        assert season.factor == season_for_day(season.weekday).factor


@pytest.mark.parametrize("day", [0, -1, -7])
def test_calendar_rejects_non_positive_days(day: int) -> None:
    with pytest.raises(ValueError):
        season_for_day(day)


@pytest.mark.parametrize("day", [True, False, "1", 1.5, None])
def test_calendar_rejects_non_integer_days(day: object) -> None:
    with pytest.raises(ValueError):
        season_for_day(day)  # type: ignore[arg-type]
