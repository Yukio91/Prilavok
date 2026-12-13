"""Database bootstrap and constraint tests."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one, init_db, resolve_db_path
from app.main import create_app

CORE_TABLES = {
    "game",
    "stores",
    "products",
    "listings",
    "days",
    "purchases",
    "store_investments",
    "daily_events",
    "owner_withdrawals",
    "sales",
    "weights",
    "events",
    "meta",
}


def test_init_db_creates_schema_and_version(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        version = fetch_one(conn, "SELECT value FROM meta WHERE key = 'schema_version'")

    assert CORE_TABLES <= tables
    assert version is not None
    assert version["value"] == "3"


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")
    init_db(db_path)

    with connection(db_path) as conn:
        version = fetch_one(conn, "SELECT value FROM meta WHERE key = 'schema_version'")

    assert version is not None
    assert version["value"] == "3"


def test_connection_pragmas(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]

    assert foreign_keys == 1
    assert journal_mode == "wal"
    assert busy_timeout == 5000


def test_game_is_singleton(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        conn.execute("INSERT INTO game (id, cash) VALUES (1, 10000)")

    with pytest.raises(sqlite3.IntegrityError):
        with connection(db_path) as conn:
            conn.execute("INSERT INTO game (id, cash) VALUES (2, 10000)")


def test_only_one_day_can_be_open(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        conn.execute(
            "INSERT INTO days (day, season_factor, season_label, status) "
            "VALUES (1, 1.0, 'Понедельник', 'open')"
        )

    with pytest.raises(sqlite3.IntegrityError):
        with connection(db_path) as conn:
            conn.execute(
                "INSERT INTO days (day, season_factor, season_label, status) "
                "VALUES (2, 1.0, 'Вторник', 'open')"
            )


def test_weights_are_clamped_by_schema(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        conn.execute(
            "INSERT INTO products "
            "(sku, name, category, cost, ref_price, base_demand) "
            "VALUES ('SKU-1', 'Хлеб', 'Продукты', 30, 50, 10)"
        )

    with pytest.raises(sqlite3.IntegrityError):
        with connection(db_path) as conn:
            conn.execute(
                "INSERT INTO weights (product_id, factor, value, updated_day) "
                "VALUES (1, 'price', 2.5, 1)"
            )


def test_purchase_and_sale_require_existing_day(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        conn.execute(
            "INSERT INTO stores (name, kind, traffic, rent_per_day, opened_day) "
            "VALUES ('Ларёк', 'stall', 1.0, 100, 1)"
        )
        conn.execute(
            "INSERT INTO products "
            "(sku, name, category, cost, ref_price, base_demand) "
            "VALUES ('SKU-1', 'Хлеб', 'Продукты', 30, 50, 10)"
        )

    with pytest.raises(sqlite3.IntegrityError):
        with connection(db_path) as conn:
            conn.execute(
                "INSERT INTO purchases "
                "(day, store_id, product_id, qty, unit_cost, total_cost, source) "
                "VALUES (999, 1, 1, 1, 30, 30, 'manual')"
            )

    with pytest.raises(sqlite3.IntegrityError):
        with connection(db_path) as conn:
            conn.execute(
                "INSERT INTO sales "
                "(day, store_id, product_id, price, forecast_units, demand_units, "
                "sold_units, lost_units, revenue, cogs, gross_profit) "
                "VALUES (999, 1, 1, 50, 1, 1, 1, 0, 50, 30, 20)"
            )


def test_promo_source_must_match_discount(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connection(db_path) as conn:
        conn.execute(
            "INSERT INTO stores (name, kind, traffic, rent_per_day, opened_day) "
            "VALUES ('Ларёк', 'stall', 1.0, 100, 1)"
        )
        conn.execute(
            "INSERT INTO products "
            "(sku, name, category, cost, ref_price, base_demand) "
            "VALUES ('SKU-1', 'Хлеб', 'Продукты', 30, 50, 10)"
        )

    with pytest.raises(sqlite3.IntegrityError):
        with connection(db_path) as conn:
            conn.execute(
                "INSERT INTO listings "
                "(store_id, product_id, price, promo_discount, promo_source) "
                "VALUES (1, 1, 50, 10, NULL)"
            )


def test_connection_rolls_back_on_error(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with pytest.raises(RuntimeError):
        with connection(db_path) as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES ('rollback', 'yes')")
            raise RuntimeError("rollback")

    with connection(db_path) as conn:
        row = fetch_one(conn, "SELECT value FROM meta WHERE key = 'rollback'")

    assert row is None


def test_app_startup_uses_env_db_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "env.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_path))

    assert resolve_db_path() == db_path.resolve()

    application = create_app()
    with TestClient(application) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert db_path.exists()

    with connection(db_path) as conn:
        version = fetch_one(conn, "SELECT value FROM meta WHERE key = 'schema_version'")

    assert version is not None
    assert version["value"] == "3"
