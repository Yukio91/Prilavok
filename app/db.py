"""SQLite connection, schema bootstrap, and small query helpers."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.config import DEFAULT_DB_PATH

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve an explicit path, the APP_DB_PATH env var, or the default."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()

    env_path = os.getenv("APP_DB_PATH")
    if env_path:
        return Path(env_path).expanduser().resolve()

    return DEFAULT_DB_PATH.resolve()


def connect(db_path: str | Path) -> sqlite3.Connection:
    """Open a configured SQLite connection and create its parent directory."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def connection(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Yield a connection, committing on success and rolling back on error."""
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | Path | None = None) -> Path:
    """Create the database if needed and apply the idempotent schema."""
    path = resolve_db_path(db_path)
    schema = SCHEMA_PATH.read_text(encoding="utf-8")

    with connection(path) as conn:
        execute_script(conn, schema)
        _apply_migrations(conn)

    return path


def _apply_migrations(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the first schema version."""
    columns = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(game)").fetchall()
    }
    additions = {
        "goal_day": "INTEGER NOT NULL DEFAULT 26 CHECK (goal_day >= 1)",
        "goal_cash": "INTEGER NOT NULL DEFAULT 100000 CHECK (goal_cash >= 0)",
        "outcome": (
            "TEXT NOT NULL DEFAULT 'active' "
            "CHECK (outcome IN ('active', 'won', 'lost'))"
        ),
        "outcome_day": "INTEGER CHECK (outcome_day IS NULL OR outcome_day >= 1)",
        "auto_order_store_id": "INTEGER REFERENCES stores(id) ON DELETE SET NULL",
        "auto_order_product_id": "INTEGER REFERENCES products(id) ON DELETE SET NULL",
        "auto_promo_store_id": "INTEGER REFERENCES stores(id) ON DELETE SET NULL",
        "auto_promo_product_id": "INTEGER REFERENCES products(id) ON DELETE SET NULL",
        "auto_cash_reserve": "INTEGER NOT NULL DEFAULT 0 CHECK (auto_cash_reserve >= 0)",
    }
    for name, definition in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE game ADD COLUMN {name} {definition}")
    conn.execute(
        """
        INSERT INTO meta (key, value) VALUES ('schema_version', '3')
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """
    )


def execute_script(conn: sqlite3.Connection, script: str) -> None:
    """Execute a SQL script inside the current transaction.

    ``executescript`` commits any pending transaction first, which makes a
    multi-step seed non-atomic. This helper runs complete statements through
    ``execute`` so callers keep control over commit and rollback. Statements
    may share a line; splitting happens at complete semicolons.
    """
    buffer = ""
    for char in script:
        buffer += char
        if char == ";" and sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                conn.execute(statement)
            buffer = ""

    remainder = buffer.strip()
    if remainder:
        conn.execute(remainder)


def fetch_one(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[Any] = (),
) -> sqlite3.Row | None:
    """Return the first row for a query, if any."""
    return conn.execute(sql, params).fetchone()


def fetch_all(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[Any] = (),
) -> list[sqlite3.Row]:
    """Return all rows for a query."""
    return conn.execute(sql, params).fetchall()


def execute(
    conn: sqlite3.Connection,
    sql: str,
    params: Sequence[Any] = (),
) -> sqlite3.Cursor:
    """Execute a statement on an existing connection."""
    return conn.execute(sql, params)
