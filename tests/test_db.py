"""Database bootstrap and constraint tests."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, connection, fetch_one, init_db
from app.main import create_app

CORE_TABLES = {
    "game",
    "stores",
    "products",
    "listings",
    "days",
    "purchases",
    "sales",
    "weights",
    "events",
    "meta",
}


def test_init_db_creates_schema_and_version(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connect(db_path) as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        version = fetch_one(conn, "SELECT value FROM meta WHERE key = 'schema_version'")

    assert CORE_TABLES <= tables
    assert version is not None
    assert version["value"] == "1"


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")
    init_db(db_path)

    with connect(db_path) as conn:
        count = fetch_one(conn, "SELECT COUNT(*) AS n FROM meta")

    assert count is not None
    assert count["n"] == 1


def test_foreign_keys_are_enabled(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with connect(db_path) as conn:
        enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]

    assert enabled == 1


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


def test_connection_rolls_back_on_error(tmp_path: Path) -> None:
    db_path = init_db(tmp_path / "test.db")

    with pytest.raises(RuntimeError):
        with connection(db_path) as conn:
            conn.execute("INSERT INTO meta (key, value) VALUES ('rollback', 'yes')")
            raise RuntimeError("rollback")

    with connect(db_path) as conn:
        row = fetch_one(conn, "SELECT value FROM meta WHERE key = 'rollback'")

    assert row is None


def test_app_startup_initializes_database(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    application = create_app(db_path)

    with TestClient(application) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert db_path.exists()

    with connect(db_path) as conn:
        version = fetch_one(conn, "SELECT value FROM meta WHERE key = 'schema_version'")

    assert version is not None
    assert version["value"] == "1"
