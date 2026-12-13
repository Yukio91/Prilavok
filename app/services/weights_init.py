"""Initial demand weights for newly introduced products."""

from __future__ import annotations

import sqlite3

from app.db import fetch_one
from app.domain.demand import FACTORS, clamp_weight


def category_average_weights(
    conn: sqlite3.Connection,
    category: str,
    *,
    exclude_product_id: int | None = None,
) -> dict[str, float]:
    """Average current weights in a category, falling back to all products."""
    averages: dict[str, float] = {}
    for factor in FACTORS:
        average = _average_for_factor(
            conn,
            factor,
            category=category,
            exclude_product_id=exclude_product_id,
        )
        if average is None:
            average = _average_for_factor(
                conn,
                factor,
                category=None,
                exclude_product_id=exclude_product_id,
            )
        averages[factor] = 1.0 if average is None else round(clamp_weight(average), 3)
    return averages


def insert_initial_weights(
    conn: sqlite3.Connection,
    product_id: int,
    category: str,
    day: int,
) -> dict[str, float]:
    """Insert missing weights from the category average and return them."""
    averages = category_average_weights(
        conn,
        category,
        exclude_product_id=product_id,
    )
    for factor in FACTORS:
        conn.execute(
            """
            INSERT OR IGNORE INTO weights (product_id, factor, value, updated_day)
            VALUES (?, ?, ?, ?)
            """,
            (product_id, factor, averages[factor], day),
        )
    return averages


def _average_for_factor(
    conn: sqlite3.Connection,
    factor: str,
    *,
    category: str | None,
    exclude_product_id: int | None,
) -> float | None:
    clauses = ["w.factor = ?", "p.is_active = 1"]
    params: list[object] = [factor]
    if category is not None:
        clauses.append("p.category = ?")
        params.append(category)
    if exclude_product_id is not None:
        clauses.append("p.id != ?")
        params.append(exclude_product_id)
    row = fetch_one(
        conn,
        f"""
        SELECT AVG(w.value) AS average
        FROM weights AS w
        JOIN products AS p ON p.id = w.product_id
        WHERE {' AND '.join(clauses)}
        """,
        params,
    )
    if row is None or row["average"] is None:
        return None
    return float(row["average"])
