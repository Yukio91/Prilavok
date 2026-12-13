"""Demo seed integration tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.seed_demo as seed_demo
from app.db import connection, fetch_all, fetch_one
from app.main import create_app
from app.seed_demo import DEMO_SEED_VERSION, ensure_demo_seed, ensure_game_seed
from app.services.dashboard import load_dashboard

DEMO_CASH = 19_943

EXPECTED_DAYS = [
    {
        "day": 1,
        "status": "closed",
        "start_cash": 17_000,
        "purchases_cost": 7_700,
        "revenue": 6_153,
        "cogs": 3_784,
        "rent": 150,
        "gross_profit": 2_369,
        "net_profit": 2_219,
        "forecast_units": 77,
        "demand_units": 77,
        "sold_units": 77,
        "lost_units": 0,
        "lost_revenue": 0,
        "end_cash": 15_303,
    },
    {
        "day": 2,
        "status": "closed",
        "start_cash": 15_303,
        "purchases_cost": 2_895,
        "revenue": 5_812,
        "cogs": 3_620,
        "rent": 150,
        "gross_profit": 2_192,
        "net_profit": 2_042,
        "forecast_units": 83,
        "demand_units": 84,
        "sold_units": 83,
        "lost_units": 1,
        "lost_revenue": 419,
        "end_cash": 18_070,
    },
    {
        "day": 3,
        "status": "closed",
        "start_cash": 18_070,
        "purchases_cost": 3_469,
        "revenue": 5_492,
        "cogs": 3_359,
        "rent": 150,
        "gross_profit": 2_133,
        "net_profit": 1_983,
        "forecast_units": 84,
        "demand_units": 85,
        "sold_units": 84,
        "lost_units": 1,
        "lost_revenue": 419,
        "end_cash": DEMO_CASH,
    },
]


def test_demo_seed_creates_consistent_state(tmp_path: Path) -> None:
    db_path = tmp_path / "seed.db"

    assert ensure_demo_seed(db_path) is True
    assert ensure_demo_seed(db_path) is False

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        assert game is not None
        assert game["day"] == 4
        assert game["phase"] == "morning"
        assert game["level"] == 1
        assert game["cash"] == DEMO_CASH

        counts = {
            table: fetch_one(conn, f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in (
                "stores",
                "products",
                "listings",
                "weights",
                "purchases",
                "sales",
                "events",
            )
        }
        assert counts == {
            "stores": 1,
            "products": 8,
            "listings": 8,
            "weights": 32,
            "purchases": 22,
            "sales": 24,
            "events": 16,
        }

        product_ids = [
            row["id"] for row in fetch_all(conn, "SELECT id FROM products ORDER BY id")
        ]
        assert product_ids == list(range(1, 9))

        days = fetch_all(conn, "SELECT * FROM days ORDER BY day")
        assert [row["day"] for row in days] == [1, 2, 3, 4]
        assert [row["status"] for row in days] == [
            "closed",
            "closed",
            "closed",
            "open",
        ]

        for row, expected in zip(days[:3], EXPECTED_DAYS, strict=True):
            actual = {
                "day": row["day"],
                "status": row["status"],
                "start_cash": row["start_cash"],
                "purchases_cost": row["purchases_cost"],
                "revenue": row["revenue"],
                "cogs": row["cogs"],
                "rent": row["rent"],
                "gross_profit": row["gross_profit"],
                "net_profit": row["net_profit"],
                "forecast_units": row["forecast_units"],
                "demand_units": row["demand_units"],
                "sold_units": row["sold_units"],
                "lost_units": row["lost_units"],
                "lost_revenue": row["lost_revenue"],
                "end_cash": row["end_cash"],
            }
            assert actual == expected

            totals = fetch_one(
                conn,
                """
                SELECT
                    COALESCE(SUM(revenue), 0) AS revenue,
                    COALESCE(SUM(cogs), 0) AS cogs,
                    COALESCE(SUM(sold_units), 0) AS sold_units,
                    COALESCE(SUM(lost_units), 0) AS lost_units,
                    COALESCE(SUM(lost_units * price), 0) AS lost_revenue
                FROM sales WHERE day = ?
                """,
                (row["day"],),
            )
            assert totals is not None
            assert row["revenue"] == totals["revenue"]
            assert row["cogs"] == totals["cogs"]
            assert row["sold_units"] == totals["sold_units"]
            assert row["lost_units"] == totals["lost_units"]
            assert row["lost_revenue"] == totals["lost_revenue"]

            purchases = fetch_one(
                conn,
                "SELECT COALESCE(SUM(total_cost), 0) AS total FROM purchases "
                "WHERE day = ?",
                (row["day"],),
            )
            assert purchases is not None
            assert row["purchases_cost"] == purchases["total"]

        open_day = days[3]
        assert open_day["start_cash"] == game["cash"]
        assert open_day["purchases_cost"] == 0
        assert open_day["revenue"] == 0

        for row in days[:3]:
            assert row["gross_profit"] == row["revenue"] - row["cogs"]
            assert row["net_profit"] == row["gross_profit"] - row["rent"]
            assert row["end_cash"] == (
                row["start_cash"] - row["purchases_cost"] + row["revenue"] - row["rent"]
            )

        open_days = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM days WHERE status = 'open'",
        )
        assert open_days is not None and open_days["n"] == 1

        coffee = fetch_one(
            conn,
            """
            SELECT l.stock_qty
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku = 'COFFEE'
            """,
        )
        assert coffee is not None and coffee["stock_qty"] == 0

        coffee_sales = fetch_all(
            conn,
            """
            SELECT day, sold_units, lost_units
            FROM sales AS s
            JOIN products AS p ON p.id = s.product_id
            WHERE p.sku = 'COFFEE'
            ORDER BY day
            """,
        )
        assert [row["day"] for row in coffee_sales] == [1, 2, 3]
        assert [row["sold_units"] for row in coffee_sales] == [3, 1, 0]
        assert [row["lost_units"] for row in coffee_sales] == [0, 1, 1]

        choc = fetch_one(
            conn,
            """
            SELECT l.promo_discount, l.promo_source
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku = 'CHOC'
            """,
        )
        assert choc is not None
        assert choc["promo_discount"] == 10
        assert choc["promo_source"] == "manual"

        weight_history = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events WHERE kind = 'weight'",
        )
        assert weight_history is not None and weight_history["n"] == 3

        seeded = fetch_one(conn, "SELECT value FROM meta WHERE key = 'demo_seed'")
        version = fetch_one(
            conn,
            "SELECT value FROM meta WHERE key = 'demo_seed_version'",
        )
        assert seeded is not None and seeded["value"] == "1"
        assert version is not None and version["value"] == DEMO_SEED_VERSION


def test_failed_seed_rolls_back_completely(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "seed.db"

    def explode(conn: object) -> None:
        raise RuntimeError("seed failed")

    monkeypatch.setattr(seed_demo, "_build_prologue", explode)

    with pytest.raises(RuntimeError, match="seed failed"):
        ensure_demo_seed(db_path)

    with connection(db_path) as conn:
        assert fetch_one(conn, "SELECT * FROM game") is None
        assert fetch_one(conn, "SELECT * FROM stores") is None
        counts = {
            table: fetch_one(conn, f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in (
                "products",
                "listings",
                "weights",
                "days",
                "purchases",
                "sales",
                "events",
            )
        }
        assert counts == {
            "products": 0,
            "listings": 0,
            "weights": 0,
            "days": 0,
            "purchases": 0,
            "sales": 0,
            "events": 0,
        }
        assert fetch_one(conn, "SELECT * FROM meta WHERE key = 'demo_seed'") is None

    monkeypatch.undo()
    assert ensure_demo_seed(db_path) is True

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        product_ids = [
            row["id"] for row in fetch_all(conn, "SELECT id FROM products ORDER BY id")
        ]

    assert game is not None and game["cash"] == DEMO_CASH
    assert product_ids == list(range(1, 9))


def test_failed_reseed_preserves_previous_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "seed.db"
    ensure_demo_seed(db_path)

    with connection(db_path) as conn:
        conn.execute("UPDATE game SET cash = 12345 WHERE id = 1")
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'demo_seed_version'")

    def explode(conn: object) -> None:
        raise RuntimeError("seed failed")

    monkeypatch.setattr(seed_demo, "_build_prologue", explode)

    with pytest.raises(RuntimeError, match="seed failed"):
        ensure_demo_seed(db_path)

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales")
        flag = fetch_one(conn, "SELECT value FROM meta WHERE key = 'demo_seed'")

    assert game is not None and game["cash"] == 12_345
    assert sales is not None and sales["n"] == 24
    assert flag is not None and flag["value"] == "1"


def test_broken_demo_is_rebuilt_deterministically(tmp_path: Path) -> None:
    db_path = tmp_path / "seed.db"
    ensure_demo_seed(db_path)

    with connection(db_path) as conn:
        for table in ("sales", "purchases", "days", "events", "weights"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("UPDATE game SET cash = 1 WHERE id = 1")

    assert ensure_demo_seed(db_path) is True

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT day, phase, cash FROM game WHERE id = 1")
        product_ids = [
            row["id"] for row in fetch_all(conn, "SELECT id FROM products ORDER BY id")
        ]
        days = fetch_one(conn, "SELECT COUNT(*) AS n FROM days")
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales")

    assert game is not None
    assert dict(game) == {"day": 4, "phase": "morning", "cash": DEMO_CASH}
    assert product_ids == list(range(1, 9))
    assert days is not None and days["n"] == 4
    assert sales is not None and sales["n"] == 24


def test_seed_version_change_rebuilds_demo(tmp_path: Path) -> None:
    db_path = tmp_path / "seed.db"
    ensure_demo_seed(db_path)

    with connection(db_path) as conn:
        conn.execute("UPDATE game SET cash = 12345 WHERE id = 1")
        conn.execute(
            "UPDATE meta SET value = '1' WHERE key = 'demo_seed_version'"
        )

    assert ensure_demo_seed(db_path) is True

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")

    assert game is not None and game["cash"] == DEMO_CASH


def test_evening_state_without_open_day_is_preserved(tmp_path: Path) -> None:
    db_path = tmp_path / "seed.db"
    ensure_demo_seed(db_path)

    with connection(db_path) as conn:
        conn.execute("UPDATE days SET status = 'closed' WHERE day = 4")
        conn.execute(
            "UPDATE game SET phase = 'evening', cash = 20000 WHERE id = 1"
        )

    assert ensure_demo_seed(db_path) is False

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT phase, cash FROM game WHERE id = 1")
        day_four = fetch_one(conn, "SELECT status FROM days WHERE day = 4")
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales")

    assert game is not None
    assert dict(game) == {"phase": "evening", "cash": 20_000}
    assert day_four is not None and day_four["status"] == "closed"
    assert sales is not None and sales["n"] == 24


def test_app_startup_seeds_demo(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    application = create_app(db_path)

    with TestClient(application) as client:
        assert client.get("/health").json() == {"status": "ok"}

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        products = fetch_one(conn, "SELECT COUNT(*) AS n FROM products")

    assert game is not None and game["day"] == 1 and game["cash"] == 20_000
    assert products is not None and products["n"] == 8


def test_fresh_game_starts_on_day_one_with_starting_capital(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "fresh.db"

    assert ensure_game_seed(db_path) is True
    assert ensure_game_seed(db_path) is False

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        days = fetch_all(conn, "SELECT * FROM days ORDER BY day")
        stock = fetch_one(
            conn,
            "SELECT COALESCE(SUM(stock_qty), 0) AS n FROM listings",
        )
        weights = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, MIN(value) AS lo, MAX(value) AS hi FROM weights",
        )
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales")
        purchases = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")
        events = fetch_all(conn, "SELECT title FROM events ORDER BY id")

    assert game is not None
    assert (game["day"], game["phase"], game["cash"], game["level"]) == (
        1,
        "morning",
        20_000,
        1,
    )
    assert game["outcome"] == "active"
    assert len(days) == 1
    assert (days[0]["status"], days[0]["start_cash"]) == ("open", 20_000)
    assert stock is not None and stock["n"] == 0
    assert weights is not None
    assert (weights["n"], weights["lo"], weights["hi"]) == (32, 1.0, 1.0)
    assert sales is not None and sales["n"] == 0
    assert purchases is not None and purchases["n"] == 0
    assert [row["title"] for row in events] == [
        "Ларёк открыт",
        "День 1 открыт",
    ]


def test_app_startup_on_empty_db_starts_day_one(tmp_path: Path) -> None:
    db_path = tmp_path / "app-fresh.db"
    application = create_app(db_path)

    with TestClient(application) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "Подготовительное утро" in response.text or "День 1" in response.text
    view = load_dashboard(db_path)
    assert view.shell.day == 1
    assert view.shell.cash == 20_000
    assert view.totals.stock_units == 0
    assert view.yesterday is None


def test_existing_prologue_db_is_not_wiped_on_startup(tmp_path: Path) -> None:
    db_path = tmp_path / "prologue.db"
    assert ensure_demo_seed(db_path) is True

    assert ensure_game_seed(db_path) is False

    view = load_dashboard(db_path)
    assert view.shell.day == 4
    assert view.shell.cash == DEMO_CASH
