"""Day transaction and report tests against SQLite."""

from pathlib import Path

import pytest

import app.services.day as day_service
from app.db import connection, fetch_all, fetch_one
from app.seed_demo import ensure_demo_seed
from app.services.day import (
    DayBalanceError,
    DayStateError,
    close_day,
    get_day_report,
)


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    """A demo at day 4 morning with neutral weights, ready to close."""
    path = tmp_path / "day.db"
    ensure_demo_seed(path)
    with connection(path) as conn:
        conn.execute("UPDATE weights SET value = 1.0, updated_day = 4")
        conn.execute("DELETE FROM events WHERE day = 4 AND kind = 'weight'")
    return path


def snapshot(db_path: Path) -> dict[str, object]:
    """Capture mutable state that must survive a failed transaction."""
    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT day, phase, cash FROM game WHERE id = 1")
        day = fetch_one(
            conn,
            "SELECT status, revenue, cogs, end_cash FROM days WHERE day = 4",
        )
        sales = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, COALESCE(SUM(revenue), 0) AS revenue "
            "FROM sales WHERE day = 4",
        )
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        stock = [
            (row["store_id"], row["product_id"], row["stock_qty"])
            for row in fetch_all(
                conn,
                "SELECT store_id, product_id, stock_qty FROM listings "
                "ORDER BY store_id, product_id",
            )
        ]
        weights = [
            (row["product_id"], row["factor"], row["value"], row["updated_day"])
            for row in fetch_all(
                conn,
                "SELECT product_id, factor, value, updated_day FROM weights "
                "ORDER BY product_id, factor",
            )
        ]

    return {
        "game": dict(game) if game is not None else None,
        "day": dict(day) if day is not None else None,
        "sales": dict(sales) if sales is not None else None,
        "events": int(events["n"]) if events is not None else 0,
        "stock": stock,
        "weights": weights,
    }


def test_close_day_persists_report(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        stock_before = {
            (int(row["store_id"]), int(row["product_id"])): int(row["stock_qty"])
            for row in fetch_all(
                conn,
                "SELECT store_id, product_id, stock_qty FROM listings",
            )
        }

    report = close_day(demo_db)

    assert report.day == 4
    assert report.status == "closed"
    assert report.start_cash == 19_943
    assert report.purchases_cost == 0
    assert report.rent == 150
    assert report.revenue == sum(line.revenue for line in report.lines)
    assert report.cogs == sum(line.cogs for line in report.lines)
    assert report.gross_profit == report.revenue - report.cogs
    assert report.net_profit == report.gross_profit - report.rent
    assert report.forecast_units == sum(line.forecast_units for line in report.lines)
    assert report.demand_units == sum(line.demand_units for line in report.lines)
    assert report.sold_units == sum(line.sold_units for line in report.lines)
    assert report.lost_units == sum(line.lost_units for line in report.lines)
    assert report.lost_revenue == sum(
        line.lost_units * line.price for line in report.lines
    )
    assert report.end_cash == report.start_cash + report.revenue - report.rent
    assert len(report.lines) == 8
    assert all(
        line.sold_units + line.lost_units == line.demand_units
        for line in report.lines
    )
    choc = next(line for line in report.lines if line.sku == "CHOC")
    assert choc.price == 80
    assert choc.revenue == choc.sold_units * 80

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        day = fetch_one(conn, "SELECT * FROM days WHERE day = 4")
        sales = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM sales WHERE day = 4",
        )
        day_events = fetch_all(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'day'",
        )
        weight_events = fetch_all(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'weight'",
        )
        lost_events = fetch_all(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'system' "
            "AND title = 'Упущенные продажи'",
        )
        stock_after = {
            (int(row["store_id"]), int(row["product_id"])): int(row["stock_qty"])
            for row in fetch_all(
                conn,
                "SELECT store_id, product_id, stock_qty FROM listings",
            )
        }

    assert game is not None
    assert (game["day"], game["phase"], game["cash"]) == (
        4,
        "evening",
        report.end_cash,
    )
    assert day is not None
    assert day["status"] == "closed"
    assert day["revenue"] == report.revenue
    assert day["cogs"] == report.cogs
    assert day["rent"] == report.rent
    assert day["gross_profit"] == report.gross_profit
    assert day["net_profit"] == report.net_profit
    assert day["forecast_units"] == report.forecast_units
    assert day["demand_units"] == report.demand_units
    assert day["sold_units"] == report.sold_units
    assert day["lost_units"] == report.lost_units
    assert day["lost_revenue"] == report.lost_revenue
    assert day["end_cash"] == report.end_cash
    assert sales is not None and sales["n"] == 8
    assert len(day_events) == 1
    assert weight_events
    assert all(event["title"].startswith("Вес «") for event in weight_events)
    assert all("День 4." in event["detail"] for event in weight_events)
    assert len(lost_events) == 1
    assert lost_events[0]["title"] == "Упущенные продажи"
    assert "Хлеб «Кирпичик» — 2 шт" in lost_events[0]["detail"]
    assert "Кофе в зёрнах 250 г — 1 упак" in lost_events[0]["detail"]

    for line in report.lines:
        key = (line.store_id, line.product_id)
        assert stock_after[key] == stock_before[key] - line.sold_units

    persisted = get_day_report(4, demo_db)
    assert persisted == report


def test_close_day_twice_is_rejected(demo_db: Path) -> None:
    close_day(demo_db)

    with pytest.raises(DayStateError, match="already closed"):
        close_day(demo_db)

    with connection(demo_db) as conn:
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales WHERE day = 4")

    assert sales is not None and sales["n"] == 8


def test_close_day_requires_morning_phase(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE days SET status = 'closed' WHERE day = 4")
        conn.execute("UPDATE game SET phase = 'evening' WHERE id = 1")

    with pytest.raises(DayStateError, match="already closed"):
        close_day(demo_db)


def test_close_day_rejects_day_gap(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("DELETE FROM sales WHERE day = 2")
        conn.execute("DELETE FROM purchases WHERE day = 2")
        conn.execute("DELETE FROM days WHERE day = 2")

    with pytest.raises(DayStateError, match="gaps"):
        close_day(demo_db)

    with connection(demo_db) as conn:
        sales = fetch_one(conn, "SELECT COUNT(*) AS n FROM sales WHERE day = 4")

    assert sales is not None and sales["n"] == 0


def test_close_day_rejects_missing_weights(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute(
            "DELETE FROM weights WHERE product_id = 1 AND factor = 'price'"
        )

    with pytest.raises(DayStateError, match="missing weights"):
        close_day(demo_db)


def test_failed_day_rolls_back_everything(
    demo_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = snapshot(demo_db)
    original = day_service._insert_event

    def explode(conn: object, *, day: int, kind: str, title: str, detail: str,
                store_id: int | None = None, product_id: int | None = None,
                amount: int | None = None) -> None:
        if kind == "day":
            raise RuntimeError("day event failed")
        original(conn, day=day, kind=kind, title=title, detail=detail,
                 store_id=store_id, product_id=product_id, amount=amount)

    monkeypatch.setattr(day_service, "_insert_event", explode)

    with pytest.raises(RuntimeError, match="day event failed"):
        close_day(demo_db)

    assert snapshot(demo_db) == before


def test_negative_end_cash_is_rejected(demo_db: Path) -> None:
    before = snapshot(demo_db)

    with connection(demo_db) as conn:
        conn.execute("UPDATE stores SET rent_per_day = 100000")

    with pytest.raises(DayBalanceError, match="negative cash"):
        close_day(demo_db)

    assert snapshot(demo_db) == before


def test_cash_mismatch_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET cash = cash + 1 WHERE id = 1")

    corrupted = snapshot(demo_db)

    with pytest.raises(DayStateError, match="cash mismatch"):
        close_day(demo_db)

    assert snapshot(demo_db) == corrupted


def test_no_active_stores_is_rejected(demo_db: Path) -> None:
    before = snapshot(demo_db)

    with connection(demo_db) as conn:
        conn.execute("UPDATE stores SET is_active = 0")

    with pytest.raises(DayStateError, match="no active stores"):
        close_day(demo_db)

    assert snapshot(demo_db) == before


def test_close_day_accounts_for_purchases(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute(
            """
            INSERT INTO purchases
                (day, store_id, product_id, qty, unit_cost, total_cost, source)
            VALUES (4, 1, 1, 1, 28, 28, 'manual')
            """
        )
        conn.execute("UPDATE game SET cash = cash - 28 WHERE id = 1")
        conn.execute("UPDATE days SET purchases_cost = 28 WHERE day = 4")

    report = close_day(demo_db)

    assert report.purchases_cost == 28
    assert report.end_cash == (
        report.start_cash - 28 + report.revenue - report.rent
    )
    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")

    assert game is not None and game["cash"] == report.end_cash


def test_get_day_report_reads_seeded_day(demo_db: Path) -> None:
    report = get_day_report(3, demo_db)

    assert report is not None
    assert report.status == "closed"
    assert report.revenue == 5_492
    assert report.net_profit == 1_983
    assert len(report.lines) == 8
    assert get_day_report(99, demo_db) is None
