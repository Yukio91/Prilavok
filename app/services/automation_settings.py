"""Automation settings: configure auto-order and auto-promo rules."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState

MIN_RULE_DAYS = 0.5
MAX_RULE_DAYS = 30.0
DISCOUNTS = (5, 10, 15)
EVENT_LIMIT = 12

RUN_KIND_LABELS = {
    "automation": "Настройка",
    "purchase": "Автозаказ",
    "promo": "Автопромо",
    "system": "Итог",
}


class AutomationSettingsError(RuntimeError):
    """Base class for automation settings failures."""


class AutomationSettingsStateError(AutomationSettingsError):
    """The game is not in a state where settings can be changed."""


class AutomationSettingsInputError(AutomationSettingsError):
    """A submitted setting is missing or outside its supported range."""


@dataclass(frozen=True)
class AutomationSettings:
    """The four rules stored on the game row."""

    order_enabled: bool
    target_days: float
    promo_enabled: bool
    promo_discount: int
    trigger_days: float


@dataclass(frozen=True)
class AutomationRun:
    """One recent automation action or settings change."""

    id: int
    day: int
    kind: str
    kind_label: str
    title: str
    detail: str
    amount: int | None


@dataclass(frozen=True)
class AutomationSettingsView:
    """Everything the automation template renders."""

    shell: LayoutState
    settings: AutomationSettings
    rent: int
    budget: int
    next_day: int
    can_edit: bool
    runs: tuple[AutomationRun, ...]
    runs_total: int


@dataclass(frozen=True)
class AutomationSettingsAction:
    """Result of saving the settings form."""

    day: int
    changed: bool
    title: str
    detail: str
    event_id: int | None


def load_automation_settings(
    db_path: str | Path | None = None,
) -> AutomationSettingsView:
    """Read the current rules, budget, and recent automation activity."""
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        shell, rent = _load_shell(conn)
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise AutomationSettingsStateError("game row is missing")
        settings = AutomationSettings(
            order_enabled=int(game["auto_order_enabled"]) == 1,
            target_days=float(game["auto_order_target_days"]),
            promo_enabled=int(game["auto_promo_enabled"]) == 1,
            promo_discount=int(game["auto_promo_discount"]),
            trigger_days=float(game["auto_promo_trigger_days"]),
        )
        runs, runs_total = _load_runs(conn)

    return AutomationSettingsView(
        shell=shell,
        settings=settings,
        rent=rent,
        budget=max(0, shell.cash - rent),
        next_day=shell.day + 1,
        can_edit=shell.phase == "morning" and shell.outcome == "active",
        runs=runs,
        runs_total=runs_total,
    )


def save_automation_settings(
    db_path: str | Path | None = None,
    *,
    order_enabled: bool,
    order_target_days: str | float,
    promo_enabled: bool,
    promo_discount: str | int,
    promo_trigger_days: str | float,
) -> AutomationSettingsAction:
    """Validate and save both rules in one morning transaction."""
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise AutomationSettingsStateError("game row is missing")
        day = int(game["day"])
        if str(game["phase"]) != "morning":
            raise AutomationSettingsStateError(
                "Настройки можно менять только утром. "
                "Вернитесь на дашборд или откройте новый день."
            )
        if str(game["outcome"]) != "active":
            raise AutomationSettingsStateError(
                "Партия завершена. Начните новую партию, чтобы менять правила."
            )

        target_days = _parse_days(
            order_target_days,
            "Цель автозаказа",
        )
        trigger_days = _parse_days(
            promo_trigger_days,
            "Порог автопромо",
        )
        discount = _parse_discount(promo_discount)

        old = AutomationSettings(
            order_enabled=int(game["auto_order_enabled"]) == 1,
            target_days=float(game["auto_order_target_days"]),
            promo_enabled=int(game["auto_promo_enabled"]) == 1,
            promo_discount=int(game["auto_promo_discount"]),
            trigger_days=float(game["auto_promo_trigger_days"]),
        )
        new = AutomationSettings(
            order_enabled=bool(order_enabled),
            target_days=target_days,
            promo_enabled=bool(promo_enabled),
            promo_discount=discount,
            trigger_days=trigger_days,
        )

        changes = _describe_changes(old, new)
        if not changes:
            return AutomationSettingsAction(
                day=day,
                changed=False,
                title="Настройки не изменились",
                detail=(
                    "Значения совпадают с текущими. Новое событие в журнал не "
                    "добавлено, касса и полки не меняются."
                ),
                event_id=None,
            )

        cursor = conn.execute(
            """
            UPDATE game
            SET auto_order_enabled = ?,
                auto_order_target_days = ?,
                auto_promo_enabled = ?,
                auto_promo_discount = ?,
                auto_promo_trigger_days = ?,
                updated_at = datetime('now')
            WHERE id = 1
            """,
            (
                int(new.order_enabled),
                new.target_days,
                int(new.promo_enabled),
                new.promo_discount,
                new.trigger_days,
            ),
        )
        if cursor.rowcount != 1:
            raise AutomationSettingsStateError("game row is missing")

        detail = (
            f"{_changes_sentence(changes)} Правила применятся при открытии дня "
            f"{day + 1}; касса и полки сейчас не меняются."
        )
        event = conn.execute(
            "INSERT INTO events (day, kind, title, detail) "
            "VALUES (?, 'automation', 'Настройки автоматизации обновлены', ?)",
            (day, detail),
        )
        event_id = event.lastrowid

    return AutomationSettingsAction(
        day=day,
        changed=True,
        title="Настройки автоматизации сохранены",
        detail=detail,
        event_id=int(event_id) if event_id is not None else None,
    )


def _load_shell(conn: sqlite3.Connection) -> tuple[LayoutState, int]:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise AutomationSettingsStateError("game row is missing")

    day = int(game["day"])
    day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
    if day_row is None:
        raise AutomationSettingsStateError(f"day {day} is missing")

    stores = fetch_all(conn, "SELECT name, rent_per_day FROM stores WHERE is_active = 1")
    rent = sum(int(store["rent_per_day"]) for store in stores)
    phase = str(game["phase"])
    shell = LayoutState(
        day=day,
        phase=phase,
        phase_label=PHASE_LABELS.get(phase, phase),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(store["name"]) for store in stores),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )
    return shell, rent


def _load_runs(
    conn: sqlite3.Connection,
) -> tuple[tuple[AutomationRun, ...], int]:
    where = (
        "kind = 'automation' "
        "OR (kind = 'purchase' AND title LIKE 'Автозаказ:%') "
        "OR (kind = 'promo' AND title LIKE 'Автопромо%') "
        "OR (kind = 'system' AND title LIKE 'Автоматизация дня%') "
        "OR (kind = 'system' AND title LIKE 'Автозаказ ограничен%')"
    )
    total_row = fetch_one(
        conn,
        f"SELECT COUNT(*) AS n FROM events WHERE {where}",
    )
    total = 0 if total_row is None else int(total_row["n"])
    rows = fetch_all(
        conn,
        f"""
        SELECT id, day, kind, title, detail, amount
        FROM events
        WHERE {where}
        ORDER BY day DESC, id DESC
        LIMIT {EVENT_LIMIT}
        """,
    )
    runs = tuple(
        AutomationRun(
            id=int(row["id"]),
            day=int(row["day"]),
            kind=str(row["kind"]),
            kind_label=_run_kind_label(str(row["kind"]), str(row["title"])),
            title=str(row["title"]),
            detail=str(row["detail"]),
            amount=int(row["amount"]) if row["amount"] is not None else None,
        )
        for row in rows
    )
    return runs, total


def _ru_number(value: float) -> str:
    """Format a rule value with a Russian decimal comma."""
    return f"{value:g}".replace(".", ",")


def _run_kind_label(kind: str, title: str) -> str:
    """Use a precise label for the budget-limit system event."""
    if title.startswith("Автозаказ ограничен"):
        return "Автозаказ"
    return RUN_KIND_LABELS.get(kind, kind)


def _parse_days(value: str | float, label: str) -> float:
    if isinstance(value, bool):
        raise AutomationSettingsInputError(
            f"{label}: укажите число от {_ru_number(MIN_RULE_DAYS)} "
            f"до {_ru_number(MAX_RULE_DAYS)} дней."
        )
    try:
        number = float(str(value).strip().replace(",", "."))
    except ValueError as exc:
        raise AutomationSettingsInputError(
            f"{label}: укажите число от {_ru_number(MIN_RULE_DAYS)} "
            f"до {_ru_number(MAX_RULE_DAYS)} дней."
        ) from exc
    if (
        not math.isfinite(number)
        or number < MIN_RULE_DAYS
        or number > MAX_RULE_DAYS
    ):
        raise AutomationSettingsInputError(
            f"{label}: укажите число от {_ru_number(MIN_RULE_DAYS)} "
            f"до {_ru_number(MAX_RULE_DAYS)} дней."
        )
    return number


def _parse_discount(value: str | int) -> int:
    try:
        discount = int(str(value).strip())
    except ValueError as exc:
        raise AutomationSettingsInputError(
            "Скидка автопромо должна быть 5, 10 или 15%."
        ) from exc
    if discount not in DISCOUNTS:
        raise AutomationSettingsInputError(
            "Скидка автопромо должна быть 5, 10 или 15%."
        )
    return discount


def _changes_sentence(changes: list[str]) -> str:
    """Join change fragments into one sentence without doubling periods."""
    text = "; ".join(changes)
    return text if text.endswith(".") else f"{text}."


def _describe_changes(
    old: AutomationSettings,
    new: AutomationSettings,
) -> list[str]:
    changes: list[str] = []
    if old.order_enabled != new.order_enabled:
        changes.append(
            "автозаказ включён" if new.order_enabled else "автозаказ выключен"
        )
    if old.target_days != new.target_days:
        changes.append(
            f"цель автозаказа {_ru_number(old.target_days)} → "
            f"{_ru_number(new.target_days)} дн."
        )
    if old.promo_enabled != new.promo_enabled:
        changes.append(
            "автопромо включено" if new.promo_enabled else "автопромо выключено"
        )
    if old.promo_discount != new.promo_discount:
        changes.append(
            f"скидка автопромо {old.promo_discount}% → {new.promo_discount}%"
        )
    if old.trigger_days != new.trigger_days:
        changes.append(
            f"порог автопромо {_ru_number(old.trigger_days)} → "
            f"{_ru_number(new.trigger_days)} дн."
        )
    return changes
