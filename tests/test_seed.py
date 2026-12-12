"""Demo seed integration tests."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.db import connection, fetch_all, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed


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
        assert game["cash"] > 0

        products = fetch_one(conn, "SELECT COUNT(*) AS n FROM products")
        listings = fetch_one(conn, "SELECT COUNT(*) AS n FROM listings")
        weights = fetch_one(conn, "SELECT COUNT(*) AS n FROM weights")
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales")
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        assert products is not None and products["n"] == 8
        assert listings is not None and listings["n"] == 8
        assert weights is not None and weights["n"] == 32
        assert sales is not None and sales["n"] == 24
        assert events is not None and events["n"] > 0

        days = fetch_all(conn, "SELECT * FROM days ORDER BY day")
        assert [row["day"] for row in days] == [1, 2, 3, 4]
        assert [row["status"] for row in days] == ["closed", "closed", "closed", "open"]
        assert days[3]["start_cash"] == game["cash"]
        assert days[1]["lost_units"] > 0
        assert days[2]["lost_units"] > 0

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

        for day in (1, 2, 3):
            day_row = next(row for row in days if row["day"] == day)
            totals = fetch_one(
                conn,
                """
                SELECT
                    COALESCE(SUM(revenue), 0) AS revenue,
                    COALESCE(SUM(cogs), 0) AS cogs,
                    COALESCE(SUM(sold_units), 0) AS sold_units,
                    COALESCE(SUM(lost_units), 0) AS lost_units
                FROM sales WHERE day = ?
                """,
                (day,),
            )
            assert totals is not None
            assert day_row["revenue"] == totals["revenue"]
            assert day_row["cogs"] == totals["cogs"]
            assert day_row["sold_units"] == totals["sold_units"]
            assert day_row["lost_units"] == totals["lost_units"]
            assert day_row["end_cash"] == (
                day_row["start_cash"]
                - day_row["purchases_cost"]
                + day_row["revenue"]
                - day_row["rent"]
            )
            assert day_row["net_profit"] == day_row["gross_profit"] - day_row["rent"]

        open_days = fetch_one(conn, "SELECT COUNT(*) AS n FROM days WHERE status = 'open'")
        assert open_days is not None and open_days["n"] == 1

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
        assert weight_history is not None and weight_history["n"] > 0

        seeded = fetch_one(conn, "SELECT value FROM meta WHERE key = 'demo_seed'")
        assert seeded is not None and seeded["value"] == "1"


def test_app_startup_seeds_demo(tmp_path: Path) -> None:
    db_path = tmp_path / "app.db"
    application = create_app(db_path)

    with TestClient(application) as client:
        assert client.get("/health").json() == {"status": "ok"}

    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        products = fetch_one(conn, "SELECT COUNT(*) AS n FROM products")

    assert game is not None and game["day"] == 4
    assert products is not None and products["n"] == 8
