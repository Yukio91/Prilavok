"""Automation settings: configure auto-order and auto-promo rules."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.automation import ORDER_MIN_LEVEL
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState

MIN_RULE_DAYS = 0.5
MAX_RULE_DAYS = 30.0
MAX_CASH_RESERVE = 10**12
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
    """The rules stored on the game row."""

    order_enabled: bool
    target_days: float
    promo_enabled: bool
    promo_discount: int
    trigger_days: float
    cash_reserve: int = 0
    order_store_id: int | None = None
    order_product_id: int | None = None
    promo_store_id: int | None = None
    promo_product_id: int | None = None


@dataclass(frozen=True)
class ScopeOption:
    """One store or product choice shown in a rule scope selector."""

    id: int
    name: str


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
    cash_reserve: int
    budget: int
    next_day: int
    can_edit: bool
    stores: tuple[ScopeOption, ...] = ()
    products: tuple[ScopeOption, ...] = ()
    runs: tuple[AutomationRun, ...] = ()
    runs_total: int = 0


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
        settings = _settings_from_game(game)
        stores = _load_scope_options(conn, "stores")
        products = _load_scope_options(conn, "products")
        runs, runs_total = _load_runs(conn)

    reserve = settings.cash_reserve
    return AutomationSettingsView(
        shell=shell,
        settings=settings,
        rent=rent,
        cash_reserve=reserve,
        budget=max(0, shell.cash - rent - reserve),
        next_day=shell.day + 1,
        can_edit=shell.phase == "morning" and shell.outcome == "active",
        stores=stores,
        products=products,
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
    cash_reserve: str | int = 0,
    order_store_id: str | int | None = None,
    order_product_id: str | int | None = None,
    promo_store_id: str | int | None = None,
    promo_product_id: str | int | None = None,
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
        if order_enabled and int(game["level"]) < ORDER_MIN_LEVEL:
            raise AutomationSettingsInputError(
                "Автозаказ откроется со 2 уровня «Магазин». "
                "Сейчас доступны автопромо и ручная закупка."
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
        reserve = _parse_reserve(cash_reserve)
        parsed_scopes = {
            "order_store_id": _parse_scope_id(
                order_store_id, "Область автозаказа: точка"
            ),
            "order_product_id": _parse_scope_id(
                order_product_id, "Область автозаказа: товар"
            ),
            "promo_store_id": _parse_scope_id(
                promo_store_id, "Область автопромо: точка"
            ),
            "promo_product_id": _parse_scope_id(
                promo_product_id, "Область автопромо: товар"
            ),
        }
        store_names = _validated_scope_names(conn, parsed_scopes)

        old = _settings_from_game(game)
        new = AutomationSettings(
            order_enabled=bool(order_enabled),
            target_days=target_days,
            promo_enabled=bool(promo_enabled),
            promo_discount=discount,
            trigger_days=trigger_days,
            cash_reserve=reserve,
            order_store_id=parsed_scopes["order_store_id"],
            order_product_id=parsed_scopes["order_product_id"],
            promo_store_id=parsed_scopes["promo_store_id"],
            promo_product_id=parsed_scopes["promo_product_id"],
        )

        changes = _describe_changes(old, new, store_names)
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
                auto_cash_reserve = ?,
                auto_order_store_id = ?,
                auto_order_product_id = ?,
                auto_promo_store_id = ?,
                auto_promo_product_id = ?,
                updated_at = datetime('now')
            WHERE id = 1
            """,
            (
                int(new.order_enabled),
                new.target_days,
                int(new.promo_enabled),
                new.promo_discount,
                new.trigger_days,
                new.cash_reserve,
                new.order_store_id,
                new.order_product_id,
                new.promo_store_id,
                new.promo_product_id,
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


def _settings_from_game(game: sqlite3.Row) -> AutomationSettings:
    """Read rules tolerating databases created before the scope columns."""
    keys = set(game.keys())

    def optional_int(name: str) -> int | None:
        if name not in keys or game[name] is None:
            return None
        return int(game[name])

    reserve = 0
    if "auto_cash_reserve" in keys and game["auto_cash_reserve"] is not None:
        reserve = int(game["auto_cash_reserve"])

    return AutomationSettings(
        order_enabled=int(game["auto_order_enabled"]) == 1,
        target_days=float(game["auto_order_target_days"]),
        promo_enabled=int(game["auto_promo_enabled"]) == 1,
        promo_discount=int(game["auto_promo_discount"]),
        trigger_days=float(game["auto_promo_trigger_days"]),
        cash_reserve=reserve,
        order_store_id=optional_int("auto_order_store_id"),
        order_product_id=optional_int("auto_order_product_id"),
        promo_store_id=optional_int("auto_promo_store_id"),
        promo_product_id=optional_int("auto_promo_product_id"),
    )


def _load_scope_options(
    conn: sqlite3.Connection, table: str
) -> tuple[ScopeOption, ...]:
    """Load active stores/products for the scope selectors."""
    rows = fetch_all(
        conn,
        f"SELECT id, name FROM {table} WHERE is_active = 1 ORDER BY name, id",
    )
    return tuple(
        ScopeOption(id=int(row["id"]), name=str(row["name"])) for row in rows
    )


def _validated_scope_names(
    conn: sqlite3.Connection, scopes: dict[str, int | None]
) -> dict[tuple[str, int], str]:
    """Check chosen store/product ids exist and return their labels."""
    names: dict[tuple[str, int], str] = {}
    checks = (
        ("order_store_id", "stores", "Область автозаказа: точка"),
        ("promo_store_id", "stores", "Область автопромо: точка"),
        ("order_product_id", "products", "Область автозаказа: товар"),
        ("promo_product_id", "products", "Область автопромо: товар"),
    )
    for key, table, label in checks:
        scope_id = scopes[key]
        if scope_id is None:
            continue
        row = fetch_one(
            conn,
            f"SELECT name FROM {table} WHERE id = ? AND is_active = 1",
            (scope_id,),
        )
        if row is None:
            kind = "точку" if table == "stores" else "товар"
            raise AutomationSettingsInputError(
                f"{label}: выберите существующую активную {kind}."
            )
        names[(table, scope_id)] = str(row["name"])
    # Labels for the previous values, so a change can be described fully.
    for table in ("stores", "products"):
        rows = fetch_all(
            conn,
            f"SELECT id, name FROM {table} WHERE is_active = 1 ORDER BY id",
        )
        for row in rows:
            names.setdefault((table, int(row["id"])), str(row["name"]))
    return names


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
        "OR (kind = 'system' AND title LIKE 'Автозаказ ограничен%') "
        "OR (kind = 'system' AND title = 'Автозаказ пропущен вне области') "
        "OR (kind = 'system' AND title = 'Автопромо пропущено вне области')"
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
    if title.startswith("Автозаказ пропущен"):
        return "Автозаказ"
    if title.startswith("Автопромо пропущено"):
        return "Автопромо"
    return RUN_KIND_LABELS.get(kind, kind)


def _parse_reserve(value: str | int) -> int:
    if isinstance(value, bool):
        raise AutomationSettingsInputError(
            "Резерв кассы: укажите целое число рублей от 0."
        )
    text = str(value).strip().replace(" ", "").replace("\u00a0", "")
    if text == "":
        return 0
    try:
        reserve = int(text, 10)
    except ValueError as exc:
        raise AutomationSettingsInputError(
            "Резерв кассы: укажите целое число рублей от 0."
        ) from exc
    if reserve < 0 or reserve > MAX_CASH_RESERVE:
        raise AutomationSettingsInputError(
            "Резерв кассы: укажите целое число рублей от 0."
        )
    return reserve


def _parse_scope_id(value: str | int | None, label: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise AutomationSettingsInputError(f"{label}: выберите значение из списка.")
    text = str(value).strip()
    if text == "":
        return None
    try:
        scope_id = int(text, 10)
    except ValueError as exc:
        raise AutomationSettingsInputError(
            f"{label}: выберите значение из списка."
        ) from exc
    if scope_id <= 0:
        raise AutomationSettingsInputError(f"{label}: выберите значение из списка.")
    return scope_id


def _scope_label(
    store_id: int | None,
    product_id: int | None,
    names: dict[tuple[str, int], str],
) -> str:
    parts: list[str] = []
    if store_id is not None:
        parts.append(names.get(("stores", store_id), f"точка {store_id}"))
    if product_id is not None:
        parts.append(names.get(("products", product_id), f"товар {product_id}"))
    return " · ".join(parts) if parts else "все полки"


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
    names: dict[tuple[str, int], str] | None = None,
) -> list[str]:
    labels = names or {}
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
    if old.cash_reserve != new.cash_reserve:
        changes.append(
            f"резерв кассы {old.cash_reserve} → {new.cash_reserve} ₽"
        )
    if (old.order_store_id, old.order_product_id) != (
        new.order_store_id,
        new.order_product_id,
    ):
        changes.append(
            "область автозаказа "
            f"{_scope_label(old.order_store_id, old.order_product_id, labels)} → "
            f"{_scope_label(new.order_store_id, new.order_product_id, labels)}"
        )
    if (old.promo_store_id, old.promo_product_id) != (
        new.promo_store_id,
        new.promo_product_id,
    ):
        changes.append(
            "область автопромо "
            f"{_scope_label(old.promo_store_id, old.promo_product_id, labels)} → "
            f"{_scope_label(new.promo_store_id, new.promo_product_id, labels)}"
        )
    return changes
