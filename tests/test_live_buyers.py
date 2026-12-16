"""Live buyers: real intraday sales inside the normal day accounting."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_all, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.daily_events import load_pending_daily_event, resolve_daily_event
from app.services.day import close_day
from app.services.day_cycle import start_next_day
from app.services.journal import load_journal
from app.services.live_day import LiveDayInputError, arrive_buyer, load_live_day
from app.services.management import ManagementInputError, load_management, set_price


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "live.db"
    ensure_demo_seed(path)
    return path


def _listing(db_path: Path, sku: str) -> dict:
    with connection(db_path) as conn:
        row = fetch_one(
            conn,
            """
            SELECT l.id, l.price, l.stock_qty, l.promo_discount, s.name AS store_name
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            JOIN stores AS s ON s.id = l.store_id
            WHERE p.sku = ?
            ORDER BY l.id
            LIMIT 1
            """,
            (sku,),
        )
    assert row is not None
    return dict(row)


def test_first_live_buyer_creates_snapshot_and_real_sale(demo_db: Path) -> None:
    before_cash = 19_943

    result = arrive_buyer(demo_db)

    assert result.status in {"sold", "lost"}
    assert result.day == 4
    assert result.served_total == 1
    assert result.remaining_total > 0

    listing_before = _listing(demo_db, result.sku)
    view = load_live_day(demo_db)
    assert view.has_snapshot is True
    assert view.served_total == 1
    assert view.demand_total > 0
    assert view.remaining_total == view.demand_total - 1

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        live_rows = fetch_all(conn, "SELECT * FROM live_sales")
        events = fetch_all(conn, "SELECT * FROM events WHERE kind = 'sale'")
        snapshot_rows = fetch_all(
            conn,
            "SELECT COUNT(*) AS n, COALESCE(SUM(demand_units),0) AS demand "
            "FROM live_demand WHERE day = 4",
        )
    assert game is not None
    assert int(game["cash"]) == result.cash_after
    assert result.cash_after == before_cash + result.revenue - result.auto_order_qty * 0
    assert len(live_rows) == 1
    assert len(events) == 1
    assert listing_before["stock_qty"] == result.stock_after
    assert snapshot_rows and int(snapshot_rows[0]["demand"]) == view.demand_total


def test_live_buyers_until_exhaustion_reconcile_at_close(demo_db: Path) -> None:
    results = []
    for _ in range(300):
        result = arrive_buyer(demo_db)
        results.append(result)
        if result.status == "exhausted":
            break

    assert results[-1].status == "exhausted"
    view = load_live_day(demo_db)
    assert view.remaining_total == 0
    assert view.served_total == view.demand_total
    assert view.sold_total + view.lost_total == view.served_total

    report = close_day(demo_db)
    journal = load_journal(demo_db)

    assert report.sold_units == view.sold_total
    assert report.demand_units == view.demand_total
    assert report.revenue == view.revenue_total
    assert journal.totals.matches is True
    assert journal.totals.difference == 0

    sales = load_journal(demo_db, kind="sale")
    assert sales.total > 0


def test_price_is_locked_after_live_buyers_start(demo_db: Path) -> None:
    arrive_buyer(demo_db)
    view = load_management(demo_db)
    row = next(item for item in view.rows if item.sku == "BREAD")

    with pytest.raises(ManagementInputError, match="День уже открыт"):
        set_price(demo_db, row.listing_id, row.price + 1)


def test_pending_event_blocks_live_buyers(demo_db: Path) -> None:
    close_day(demo_db)
    start_next_day(demo_db)
    pending = load_pending_daily_event(demo_db)
    assert pending is not None

    with pytest.raises(LiveDayInputError, match="Сначала выберите"):
        arrive_buyer(demo_db)

    resolve_daily_event(demo_db, choice=pending.options[0].choice)
    result = arrive_buyer(demo_db)
    assert result.day == 5
    assert result.status in {"sold", "lost", "exhausted"}


def test_auto_order_supplies_a_live_buyer_at_an_empty_shelf(
    demo_db: Path,
) -> None:
    with connection(demo_db) as conn:
        conn.execute(
            """
            UPDATE game
            SET auto_order_enabled = 1, auto_order_target_days = 2.0,
                level = 2
            WHERE id = 1
            """
        )

    for _ in range(300):
        result = arrive_buyer(demo_db)
        if result.status == "exhausted":
            break
        if result.auto_order_qty > 0:
            break

    with connection(demo_db) as conn:
        auto_purchase = fetch_one(
            conn,
            """
            SELECT * FROM purchases
            WHERE day = 4 AND source = 'auto' AND product_id =
                (SELECT id FROM products WHERE sku = 'COFFEE')
            """,
        )
        coffee_live = fetch_one(
            conn,
            """
            SELECT * FROM live_sales
            WHERE day = 4 AND auto_order_qty > 0
            ORDER BY id DESC
            LIMIT 1
            """,
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE kind = 'purchase' AND title LIKE 'Автозаказ:%'",
        )
    assert auto_purchase is not None
    assert coffee_live is not None
    assert event is not None

    report = close_day(demo_db)
    journal = load_journal(demo_db)
    assert report.day == 4
    assert journal.totals.matches is True


def test_live_auto_supply_respects_order_scope(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE listings SET stock_qty = 0")
        conn.execute(
            """
            UPDATE game
            SET auto_order_enabled = 1, auto_order_target_days = 2.0,
                level = 2,
                auto_order_product_id =
                    (SELECT id FROM products WHERE sku = 'WATER')
            WHERE id = 1
            """
        )

    for _ in range(300):
        result = arrive_buyer(demo_db)
        if result.auto_order_qty > 0:
            assert result.sku == "WATER"
        if result.status == "exhausted":
            break

    with connection(demo_db) as conn:
        purchases = fetch_all(
            conn,
            "SELECT product_id FROM purchases WHERE day = 4 AND source = 'auto'",
        )
        water = fetch_one(
            conn, "SELECT id FROM products WHERE sku = 'WATER'"
        )
    assert water is not None
    assert purchases
    assert {int(row["product_id"]) for row in purchases} == {int(water["id"])}


def test_close_without_live_buyers_writes_sale_events(demo_db: Path) -> None:
    report = close_day(demo_db)
    sales = load_journal(demo_db, kind="sale")

    assert report.revenue == 5_182
    assert sales.total == 8
    assert sum(entry.amount or 0 for entry in sales.entries) == report.revenue
    assert all(entry.product_name for entry in sales.entries)


def test_live_buyer_http_partial(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")
        partial = client.post(
            "/live/buyer",
            headers={"HX-Request": "true"},
        )

    assert page.status_code == 200
    assert "Покупатели по одному" in page.text
    assert 'hx-post="/live/buyer"' in page.text
    assert 'data-live-speed="3"' in page.text

    assert partial.status_code == 200
    assert 'id="live-panel"' in partial.text
    assert "<!doctype" not in partial.text.lower()
    assert load_live_day(demo_db).served_total == 1
