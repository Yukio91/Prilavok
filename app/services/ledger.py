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
