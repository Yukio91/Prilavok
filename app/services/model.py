"""Model screen: demand weights, adaptation history, and reset."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.domain.adaptation import FACTOR_TITLES
from app.domain.demand import FACTORS
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState

HISTORY_LIMIT = 60
NEUTRAL_WEIGHT = 1.0
RESET_EPSILON = 0.0005

FACTOR_HINTS = {
    "price": "Больше 1 — покупатели сильнее реагируют на цену.",
    "season": "Больше 1 — сезонность сильнее меняет спрос.",
    "promo": "Больше 1 — скидки сильнее поднимают спрос.",
    "availability": "Больше 1 — пустые полки сильнее отпугивают.",
}


class ModelError(RuntimeError):
    """Base class for model screen failures."""


class ModelStateError(ModelError):
    """The game is not in a state where the model can be changed."""


class ModelInputError(ModelError):
    """The requested reset has no valid target."""


@dataclass(frozen=True)
class WeightCell:
    """One factor weight of one product."""

    factor: str
    title: str
    value: float
    updated_day: int
    direction: str


@dataclass(frozen=True)
class ModelRow:
    """One product with its four current factor weights."""

    product_id: int
    sku: str
    name: str
    category: str
    unit: str
    stores_label: str
    price_min: int
    price_max: int
    cells: tuple[WeightCell, ...]
    updated_day: int
    changed_count: int


@dataclass(frozen=True)
class FactorSummary:
    """Aggregate view of one factor across the assortment."""

    factor: str
    title: str
    hint: str
    average: float
    minimum: float
    maximum: float
    above: int
    below: int


@dataclass(frozen=True)
class WeightEventView:
    """One weight change from the operations journal."""

    id: int
    day: int
    product_name: str
    factor_label: str
    old_value: float
    new_value: float
    delta_label: str
    direction: str
    detail: str
    is_reset: bool


@dataclass(frozen=True)
class ModelTotals:
    """Headline counters for the model screen."""

    products: int
    weights: int
    changed: int
    neutral: int
    last_day: int


@dataclass(frozen=True)
class ModelView:
    """Everything the model template renders."""

    shell: LayoutState
    rows: tuple[ModelRow, ...]
    factors: tuple[FactorSummary, ...]
    history: tuple[WeightEventView, ...]
    history_total: int
    history_truncated: bool
    totals: ModelTotals
    can_reset: bool


@dataclass(frozen=True)
class ModelResetAction:
    """One successful reset and the journal records behind it."""

    day: int
    product_id: int | None
    product_name: str | None
    changed: int
    title: str
    detail: str
    event_ids: tuple[int, ...]


def load_model(db_path: str | Path | None = None) -> ModelView:
    """Read the current weights, factor aggregates, and change history."""
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        shell = _load_shell(conn)
        rows = _load_rows(conn)
        factors = _summarize_factors(rows)
        history, history_total = _load_history(conn)

    values = [cell.value for row in rows for cell in row.cells]
    if not values:
        raise ModelStateError("weights are missing")

    totals = ModelTotals(
        products=len(rows),
        weights=len(values),
        changed=sum(1 for value in values if _is_changed(value)),
        neutral=sum(1 for value in values if not _is_changed(value)),
        last_day=max(cell.updated_day for row in rows for cell in row.cells),
    )
    return ModelView(
        shell=shell,
        rows=rows,
        factors=factors,
        history=history,
        history_total=history_total,
        history_truncated=history_total > len(history),
        totals=totals,
        can_reset=shell.phase == "morning" and shell.outcome == "active" and totals.changed > 0,
    )


def reset_weights(
    db_path: str | Path | None = None,
    *,
    product_id: int | None = None,
) -> ModelResetAction:
    """Return weights to the neutral 1.000 and log every changed factor."""
    if product_id is not None and (
        isinstance(product_id, bool) or not isinstance(product_id, int) or product_id < 1
    ):
        raise ModelInputError("Товар для сброса не найден.")

    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise ModelStateError("game row is missing")
        if str(game["phase"]) != "morning":
            raise ModelStateError(
                "Сбросить модель можно только утром, до расчёта дня. "
                "Новый вес должен вступить в силу до закрытия дня."
            )
        if str(game["outcome"]) != "active":
            raise ModelStateError(
                "Партия завершена. Начните новую партию, чтобы менять модель."
            )

        day = int(game["day"])
        product_name = _product_name(conn, product_id)
        changes = _changed_weights(conn, product_id)
        if not changes:
            if product_id is None:
                raise ModelInputError(
                    "Все веса уже нейтральные (1.000) — сбрасывать нечего."
                )
            raise ModelInputError(
                f"{product_name}: все веса уже нейтральные (1.000) — "
                "сбрасывать нечего."
            )

        event_ids: list[int] = []
        for change in changes:
            factor = str(change["factor"])
            old_value = float(change["value"])
            name = str(change["product_name"])

            conn.execute(
                "UPDATE weights SET value = ?, updated_day = ? "
                "WHERE product_id = ? AND factor = ?",
                (NEUTRAL_WEIGHT, day, int(change["product_id"]), factor),
            )
            event_ids.append(
                _insert_reset_event(
                    conn,
                    day=day,
                    product_id=int(change["product_id"]),
                    factor=factor,
                    old_value=old_value,
                    product_name=name,
                )
            )

        changed = len(changes)
        if product_id is None:
            title_text = "Модель сброшена"
            detail = (
                f"Все веса возвращены к 1.000: изменено {changed} из "
                f"{_weight_count(conn)}. Прошлые продажи, отчёты и касса "
                "не меняются — новый вес влияет только на будущий спрос."
            )
        else:
            assert product_name is not None
            title_text = f"Сброс модели: {product_name}"
            detail = (
                f"{product_name}: весов изменено {changed}. Прошлые продажи, "
                "отчёты и касса не меняются — новый вес влияет только на "
                "будущий спрос."
            )

        return ModelResetAction(
            day=day,
            product_id=product_id,
            product_name=product_name,
            changed=changed,
            title=title_text,
            detail=detail,
            event_ids=tuple(event_ids),
        )


def _load_shell(conn: sqlite3.Connection) -> LayoutState:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise ModelStateError("game row is missing")

    day = int(game["day"])
    day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
    if day_row is None:
        raise ModelStateError(f"day {day} is missing")

    stores = fetch_all(conn, "SELECT name FROM stores ORDER BY id")
    phase = str(game["phase"])
    return LayoutState(
        day=day,
        phase=phase,
        phase_label=PHASE_LABELS.get(phase, phase),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(row["name"]) for row in stores),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )


def _load_rows(conn: sqlite3.Connection) -> tuple[ModelRow, ...]:
    product_rows = fetch_all(
        conn,
        """
        SELECT p.id, p.sku, p.name, p.category, p.unit,
               MIN(l.price) AS price_min, MAX(l.price) AS price_max
        FROM products p
        JOIN listings l ON l.product_id = p.id
        GROUP BY p.id
        ORDER BY p.id
        """,
    )
    store_rows = fetch_all(
        conn,
        """
        SELECT l.product_id, s.name
        FROM listings l
        JOIN stores s ON s.id = l.store_id
        ORDER BY s.id, l.product_id
        """,
    )
    stores_by_product: dict[int, list[str]] = {}
    for row in store_rows:
        names = stores_by_product.setdefault(int(row["product_id"]), [])
        name = str(row["name"])
        if name not in names:
            names.append(name)

    weight_rows = fetch_all(
        conn,
        "SELECT product_id, factor, value, updated_day FROM weights "
        "ORDER BY product_id, factor",
    )
    weights: dict[int, dict[str, tuple[float, int]]] = {}
    for row in weight_rows:
        weights.setdefault(int(row["product_id"]), {})[str(row["factor"])] = (
            float(row["value"]),
            int(row["updated_day"]),
        )

    result: list[ModelRow] = []
    for product in product_rows:
        product_id = int(product["id"])
        values = weights.get(product_id)
        if values is None or set(values) != set(FACTORS):
            raise ModelStateError(f"product {product_id} is missing weights")

        cells = tuple(
            WeightCell(
                factor=factor,
                title=FACTOR_TITLES[factor],
                value=values[factor][0],
                updated_day=values[factor][1],
                direction=_direction(values[factor][0]),
            )
            for factor in FACTORS
        )
        result.append(
            ModelRow(
                product_id=product_id,
                sku=str(product["sku"]),
                name=str(product["name"]),
                category=str(product["category"]),
                unit=str(product["unit"]),
                stores_label=", ".join(stores_by_product.get(product_id, [])),
                price_min=int(product["price_min"]),
                price_max=int(product["price_max"]),
                cells=cells,
                updated_day=max(cell.updated_day for cell in cells),
                changed_count=sum(1 for cell in cells if _is_changed(cell.value)),
            )
        )
    return tuple(result)


def _summarize_factors(rows: tuple[ModelRow, ...]) -> tuple[FactorSummary, ...]:
    summaries: list[FactorSummary] = []
    for factor in FACTORS:
        values = [
            next(cell.value for cell in row.cells if cell.factor == factor)
            for row in rows
        ]
        if not values:
            continue
        summaries.append(
            FactorSummary(
                factor=factor,
                title=FACTOR_TITLES[factor],
                hint=FACTOR_HINTS[factor],
                average=round(sum(values) / len(values), 3),
                minimum=min(values),
                maximum=max(values),
                above=sum(1 for value in values if value > NEUTRAL_WEIGHT),
                below=sum(1 for value in values if value < NEUTRAL_WEIGHT),
            )
        )
    return tuple(summaries)


def _load_history(
    conn: sqlite3.Connection,
) -> tuple[tuple[WeightEventView, ...], int]:
    total_row = fetch_one(
        conn,
        "SELECT COUNT(*) AS n FROM events WHERE kind = 'weight'",
    )
    total = 0 if total_row is None else int(total_row["n"])
    rows = fetch_all(
        conn,
        """
        SELECT e.id, e.day, e.factor, e.old_value, e.new_value, e.detail, e.title,
               COALESCE(p.name, 'Товар удалён') AS product_name
        FROM events e
        LEFT JOIN products p ON p.id = e.product_id
        WHERE e.kind = 'weight'
        ORDER BY e.day DESC, e.id DESC
        LIMIT ?
        """,
        (HISTORY_LIMIT,),
    )
    history = tuple(
        WeightEventView(
            id=int(row["id"]),
            day=int(row["day"]),
            product_name=str(row["product_name"]),
            factor_label=FACTOR_TITLES.get(str(row["factor"]), str(row["factor"])),
            old_value=float(row["old_value"]),
            new_value=float(row["new_value"]),
            delta_label=f"{float(row['new_value']) - float(row['old_value']):+.3f}",
            direction="down"
            if float(row["new_value"]) < float(row["old_value"])
            else "up",
            detail=str(row["detail"]),
            is_reset=str(row["title"]).startswith("Сброс веса"),
        )
        for row in rows
    )
    return history, total


def _changed_weights(
    conn: sqlite3.Connection,
    product_id: int | None,
) -> list[sqlite3.Row]:
    if product_id is None:
        return fetch_all(
            conn,
            """
            SELECT w.product_id, w.factor, w.value, p.name AS product_name
            FROM weights w
            JOIN products p ON p.id = w.product_id
            WHERE ABS(w.value - 1.0) >= ?
            ORDER BY w.product_id, w.factor
            """,
            (RESET_EPSILON,),
        )
    return fetch_all(
        conn,
        """
        SELECT w.product_id, w.factor, w.value, p.name AS product_name
        FROM weights w
        JOIN products p ON p.id = w.product_id
        WHERE w.product_id = ? AND ABS(w.value - 1.0) >= ?
        ORDER BY w.factor
        """,
        (product_id, RESET_EPSILON),
    )


def _product_name(conn: sqlite3.Connection, product_id: int | None) -> str | None:
    if product_id is None:
        return None
    row = fetch_one(conn, "SELECT name FROM products WHERE id = ?", (product_id,))
    if row is None:
        raise ModelInputError(f"Товар {product_id} не найден.")
    return str(row["name"])


def _weight_count(conn: sqlite3.Connection) -> int:
    row = fetch_one(conn, "SELECT COUNT(*) AS n FROM weights")
    return 0 if row is None else int(row["n"])


def _insert_reset_event(
    conn: sqlite3.Connection,
    *,
    day: int,
    product_id: int,
    factor: str,
    old_value: float,
    product_name: str,
) -> int:
    title = FACTOR_TITLES[factor]
    cursor = conn.execute(
        """
        INSERT INTO events
            (day, kind, title, detail, product_id, factor, old_value, new_value)
        VALUES (?, 'weight', ?, ?, ?, ?, ?, ?)
        """,
        (
            day,
            f"Сброс веса «{title}»: {old_value:.3f} → 1.000",
            f"{product_name}. Ручной сброс модели на дне {day}: вес фактора "
            f"«{title.lower()}» возвращён к нейтральному 1.000. Прошлые "
            "операции не меняются, будущий спрос снова считается без "
            "накопленного отклонения.",
            product_id,
            factor,
            old_value,
            NEUTRAL_WEIGHT,
        ),
    )
    return int(cursor.lastrowid)


def _is_changed(value: float) -> bool:
    return abs(value - NEUTRAL_WEIGHT) >= RESET_EPSILON


def _direction(value: float) -> str:
    if value > NEUTRAL_WEIGHT:
        return "up"
    if value < NEUTRAL_WEIGHT:
        return "down"
    return "neutral"
