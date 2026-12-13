"""Shared cash-ledger sums used by reports and reconciliation."""

from __future__ import annotations

import sqlite3

from app.db import fetch_one


def investments_for_day(conn: sqlite3.Connection, day: int) -> int:
    """Return store-development fees paid during one game day."""
    row = fetch_one(
        conn,
        """
        SELECT COALESCE(SUM(amount), 0) AS total
        FROM store_investments
        WHERE day = ?
        """,
        (day,),
    )
    return 0 if row is None else int(row["total"])


def event_fees_for_day(conn: sqlite3.Connection, day: int) -> int:
    """Return morning-event fees paid during one game day."""
    row = fetch_one(
        conn,
        """
        SELECT COALESCE(SUM(amount), 0) AS total
        FROM event_fees
        WHERE day = ?
        """,
        (day,),
    )
    return 0 if row is None else int(row["total"])


def trading_totals(conn: sqlite3.Connection) -> tuple[int, int, int]:
    """Return cumulative revenue, sold units, and net profit of closed days."""
    row = fetch_one(
        conn,
        """
        SELECT
            COALESCE(SUM(revenue), 0) AS revenue,
            COALESCE(SUM(sold_units), 0) AS sold,
            COALESCE(SUM(net_profit), 0) AS net_profit
        FROM days
        WHERE status = 'closed'
        """,
    )
    if row is None:
        return (0, 0, 0)
    return (int(row["revenue"]), int(row["sold"]), int(row["net_profit"]))


def live_demand_snapshot(
    conn: sqlite3.Connection,
    day: int,
) -> dict[tuple[int, int], tuple[int, int]]:
    """Return forecast/demand snapshot rows keyed by store and product."""
    rows = conn.execute(
        """
        SELECT store_id, product_id, forecast_units, demand_units
        FROM live_demand
        WHERE day = ?
        """,
        (day,),
    ).fetchall()
    return {
        (int(row["store_id"]), int(row["product_id"])): (
            int(row["forecast_units"]),
            int(row["demand_units"]),
        )
        for row in rows
    }


def live_served(
    conn: sqlite3.Connection,
    day: int,
) -> dict[tuple[int, int], tuple[int, int, int]]:
    """Return sold/lost/revenue already served by live buyers."""
    rows = conn.execute(
        """
        SELECT store_id, product_id, status,
               COUNT(*) AS qty,
               COALESCE(SUM(revenue), 0) AS revenue
        FROM live_sales
        WHERE day = ?
        GROUP BY store_id, product_id, status
        """,
        (day,),
    ).fetchall()
    served: dict[tuple[int, int], list[int]] = {}
    for row in rows:
        key = (int(row["store_id"]), int(row["product_id"]))
        values = served.setdefault(key, [0, 0, 0])
        if str(row["status"]) == "sold":
            values[0] += int(row["qty"])
            values[2] += int(row["revenue"])
        else:
            values[1] += int(row["qty"])
    return {key: tuple(values) for key, values in served.items()}  # type: ignore[return-value]


def live_revenue_for_day(conn: sqlite3.Connection, day: int) -> int:
    """Return revenue already collected from live buyers today."""
    return sum(served[2] for served in live_served(conn, day).values())
