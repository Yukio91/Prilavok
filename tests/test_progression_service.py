"""Progression transaction tests against SQLite."""

from pathlib import Path

import pytest

import app.services.progression as progression_service
from app.db import connection, fetch_all, fetch_one, init_db
from app.domain.progression import POINT_PRODUCTS, SHOP_PRODUCTS
from app.seed_demo import ensure_demo_seed
from app.services.day import close_day
from app.services.progression import (
    ProgressionInputError,
    ProgressionStateError,
    buy_progression,
)


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "progression.db"
    ensure_demo_seed(path)
    return path


def set_morning(db_path: Path, *, cash: int, day: int | None = None) -> None:
    """Make the open morning consistent with the requested cash and day."""
    with connection(db_path) as conn:
        conn.execute("UPDATE game SET cash = ? WHERE id = 1", (cash,))
        if day is None:
            conn.execute(
                "UPDATE days SET start_cash = ?, purchases_cost = 0 "
                "WHERE status = 'open'",
                (cash,),
            )
            return
        conn.execute("UPDATE game SET day = ? WHERE id = 1", (day,))
        open_day = fetch_one(
            conn,
            "SELECT day FROM days WHERE status = 'open'",
        )
        if open_day is not None and int(open_day["day"]) == day:
            conn.execute(
                "UPDATE days SET start_cash = ?, purchases_cost = 0 "
                "WHERE status = 'open'",
                (cash,),
            )
            return
        conn.execute(
            "UPDATE days SET status = 'closed', end_cash = ? WHERE status = 'open'",
            (cash,),
        )
        conn.execute(
            """
            INSERT INTO days (day, season_factor, season_label, status, start_cash)
            VALUES (?, 1.0, 'Тестовый день', 'open', ?)
            """,
            (day, cash),
        )


def set_trading_stats(db_path: Path) -> None:
    """Give closed-day totals that satisfy both progression levels."""
    with connection(db_path) as conn:
        conn.execute(
            """
            UPDATE days
            SET revenue = 70000, sold_units = 900,
                net_profit = 30000, gross_profit = 31000
            WHERE day = 1
            """
        )


def snapshot(db_path: Path) -> dict[str, object]:
    """Capture state that must survive a no-op or a rolled-back pass."""
    with connection(db_path) as conn:
        game = fetch_one(
            conn,
            "SELECT day, phase, level, cash, outcome, outcome_day FROM game WHERE id = 1",
        )
        stores = tuple(
            dict(row)
            for row in fetch_all(conn, "SELECT * FROM stores ORDER BY id")
        )
        products = tuple(
            dict(row)
            for row in fetch_all(conn, "SELECT * FROM products ORDER BY id")
        )
        listings = tuple(
            dict(row)
            for row in fetch_all(
                conn,
                "SELECT * FROM listings ORDER BY store_id, product_id",
            )
        )
        weights = tuple(
            dict(row)
            for row in fetch_all(
                conn,
                "SELECT * FROM weights ORDER BY product_id, factor",
            )
        )
        days = tuple(
            dict(row)
            for row in fetch_all(conn, "SELECT * FROM days ORDER BY day")
        )
        events = tuple(
            dict(row)
            for row in fetch_all(conn, "SELECT * FROM events ORDER BY id")
        )
        investments = tuple(
            dict(row)
            for row in fetch_all(
                conn,
                "SELECT * FROM store_investments ORDER BY id",
            )
        )

    return {
        "game": dict(game) if game is not None else None,
        "stores": stores,
        "products": products,
        "listings": listings,
        "weights": weights,
        "days": days,
        "events": events,
        "investments": investments,
    }


def test_demo_morning_cannot_buy_shop_yet(demo_db: Path) -> None:
    before = snapshot(demo_db)

    with pytest.raises(ProgressionInputError, match="Взнос развития"):
        buy_progression(demo_db, level=2)

    assert snapshot(demo_db) == before


def test_shop_upgrade_adds_assortment_and_updates_the_store(
    demo_db: Path,
) -> None:
    set_morning(demo_db, cash=30_000)

    result = buy_progression(demo_db, level=2)

    assert result.day == 4
    assert result.level_before == 1
    assert result.level_after == 2
    assert result.cash_before == 30_000
    assert result.cash_after == 25_000
    assert result.changed is True
    assert len(result.openings) == 1
    opening = result.openings[0]
    assert opening.level == 2
    assert opening.title == "Магазин открыт"
    assert opening.store_name == "Магазин на Садовой"
    assert opening.products == tuple(product.name for product in SHOP_PRODUCTS)
    assert opening.fee == 5_000
    assert opening.cash_after == 25_000
    assert "трафик 1 → 1,6" in opening.detail
    assert "аренда 150 → 350" in opening.detail
    assert "Сыр «Российский» 200 г" in opening.detail

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        store = fetch_one(conn, "SELECT * FROM stores ORDER BY id LIMIT 1")
        counts = {
            table: fetch_one(conn, f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in ("products", "listings", "weights")
        }
        new_products = fetch_all(
            conn,
            """
            SELECT
                p.sku,
                p.is_active,
                COUNT(w.factor) AS weight_count,
                MIN(w.value) AS min_weight,
                MAX(w.value) AS max_weight
            FROM products AS p
            LEFT JOIN weights AS w ON w.product_id = p.id
            WHERE p.sku IN (?, ?, ?, ?)
            GROUP BY p.id
            ORDER BY p.id
            """,
            tuple(product.sku for product in SHOP_PRODUCTS),
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE kind = 'progress' "
            "AND title = 'Магазин открыт'",
        )
        investment = fetch_one(conn, "SELECT * FROM store_investments")
        juice_weights = {
            str(row["factor"]): float(row["value"])
            for row in fetch_all(
                conn,
                """
                SELECT w.factor, w.value
                FROM weights AS w
                JOIN products AS p ON p.id = w.product_id
                WHERE p.sku = 'JUICE'
                """,
            )
        }

    assert game is not None
    assert (game["level"], game["cash"]) == (2, 25_000)
    assert store is not None
    assert store["name"] == "Магазин на Садовой"
    assert store["kind"] == "shop"
    assert store["traffic"] == 1.6
    assert store["rent_per_day"] == 350
    assert store["opened_day"] == 1
    assert store["is_active"] == 1
    assert counts == {"products": 12, "listings": 12, "weights": 48}
    assert len(new_products) == 4
    assert all(row["is_active"] == 1 for row in new_products)
    assert all(row["weight_count"] == 4 for row in new_products)
    assert all(row["min_weight"] == 1.0 for row in new_products if row["sku"] != "JUICE")
    assert all(row["max_weight"] == 1.0 for row in new_products if row["sku"] != "JUICE")
    assert juice_weights == {
        "price": 0.996,
        "season": 0.998,
        "promo": 1.0,
        "availability": 0.975,
    }
    assert event is not None
    assert event["title"] == "Магазин открыт"
    assert event["store_id"] == store["id"]
    assert event["amount"] == -5_000
    assert "Новый ассортимент (+4)" in event["detail"]
    assert "Закупите новинки" in event["detail"]
    assert investment is not None
    assert (investment["day"], investment["level"], investment["amount"]) == (
        4,
        2,
        5_000,
    )


def test_shop_upgrade_cannot_be_bought_twice(demo_db: Path) -> None:
    set_morning(demo_db, cash=30_000)
    buy_progression(demo_db, level=2)
    before = snapshot(demo_db)

    with pytest.raises(ProgressionInputError, match="уже открыт"):
        buy_progression(demo_db, level=2)

    assert snapshot(demo_db) == before


def test_second_point_opens_after_shop_and_requires_its_day(
    demo_db: Path,
) -> None:
    set_morning(demo_db, cash=30_000)
    buy_progression(demo_db, level=2)

    set_morning(demo_db, cash=60_000, day=6)
    set_trading_stats(demo_db)
    with pytest.raises(ProgressionInputError, match="Взнос развития"):
        buy_progression(demo_db, level=3)

    set_morning(demo_db, cash=60_000, day=7)
    result = buy_progression(demo_db, level=3)

    assert result.level_before == 2
    assert result.level_after == 3
    assert result.cash_after == 45_000
    assert len(result.openings) == 1
    assert result.openings[0].title == "Вторая точка открыта"
    assert result.openings[0].fee == 15_000


def test_manual_purchases_open_the_whole_chain_and_full_assortment(
    demo_db: Path,
) -> None:
    set_morning(demo_db, cash=100_000, day=10)
    set_trading_stats(demo_db)

    shop_result = buy_progression(demo_db, level=2)
    point_result = buy_progression(demo_db, level=3)
    openings = shop_result.openings + point_result.openings

    assert shop_result.level_before == 1
    assert shop_result.level_after == 2
    assert point_result.level_before == 2
    assert point_result.level_after == 3
    assert [opening.level for opening in openings] == [2, 3]
    assert [opening.title for opening in openings] == [
        "Магазин открыт",
        "Вторая точка открыта",
    ]
    assert point_result.products_added == tuple(
        product.name for product in POINT_PRODUCTS
    )
    assert shop_result.products_added == tuple(
        product.name for product in SHOP_PRODUCTS
    )
    assert point_result.cash_before == 95_000
    assert point_result.cash_after == 80_000

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        stores = fetch_all(conn, "SELECT * FROM stores ORDER BY id")
        point = stores[1]
        counts = {
            table: fetch_one(conn, f"SELECT COUNT(*) AS n FROM {table}")["n"]
            for table in ("products", "listings", "weights")
        }
        shop_listings = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM listings WHERE store_id = ?",
            (stores[0]["id"],),
        )
        point_listings = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM listings WHERE store_id = ?",
            (point["id"],),
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE title = 'Вторая точка открыта'",
        )

    assert game is not None and game["level"] == 3
    assert len(stores) == 2
    assert point["name"] == "Вторая точка на Озёрной"
    assert point["kind"] == "point"
    assert point["traffic"] == 0.8
    assert point["rent_per_day"] == 250
    assert point["opened_day"] == 10
    assert point["is_active"] == 1
    assert counts == {"products": 16, "listings": 32, "weights": 64}
    assert shop_listings is not None and shop_listings["n"] == 16
    assert point_listings is not None and point_listings["n"] == 16
    assert event is not None
    assert event["store_id"] == point["id"]
    assert "трафик 0,8" in event["detail"]
    assert "аренда 250 ₽/день" in event["detail"]
    assert "Новый ассортимент (+4)" in event["detail"]


def test_raised_shop_rent_and_new_listings_close_a_day(demo_db: Path) -> None:
    set_morning(demo_db, cash=30_000)
    buy_progression(demo_db, level=2)

    report = close_day(demo_db)

    assert report.start_cash == 30_000
    assert report.investments == 5_000
    assert report.rent == 350
    assert len(report.lines) == 12
    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")

    assert game is not None and game["cash"] == report.end_cash


def test_failed_progress_event_rolls_back_everything(
    demo_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_morning(demo_db, cash=30_000)
    before = snapshot(demo_db)

    def explode(
        conn: object,
        *,
        day: int,
        kind: str,
        title: str,
        detail: str,
        store_id: int | None = None,
        amount: int | None = None,
    ) -> None:
        raise RuntimeError("progress event failed")

    monkeypatch.setattr(progression_service, "_insert_event", explode)

    with pytest.raises(RuntimeError, match="progress event failed"):
        buy_progression(demo_db, level=2)

    assert snapshot(demo_db) == before


def test_no_active_stores_is_rejected(demo_db: Path) -> None:
    set_morning(demo_db, cash=30_000)
    with connection(demo_db) as conn:
        conn.execute("UPDATE stores SET is_active = 0")

    before = snapshot(demo_db)

    with pytest.raises(ProgressionStateError, match="no active stores"):
        buy_progression(demo_db, level=2)

    assert snapshot(demo_db) == before


def test_missing_game_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    init_db(path)

    with pytest.raises(ProgressionStateError, match="game row is missing"):
        buy_progression(path, level=2)


def test_existing_inactive_product_is_reactivated_without_duplicate(
    demo_db: Path,
) -> None:
    with connection(demo_db) as conn:
        cursor = conn.execute(
            """
            INSERT INTO products
                (sku, name, category, unit, cost, ref_price, base_demand,
                 elasticity, is_active)
            VALUES ('CHEESE', 'Сыр «Российский» 200 г', 'Продукты', 'упак',
                    180, 279, 7.0, 1.4, 0)
            """
        )
        cheese_id = int(cursor.lastrowid)
    set_morning(demo_db, cash=30_000)

    buy_progression(demo_db, level=2)

    with connection(demo_db) as conn:
        rows = fetch_all(
            conn,
            "SELECT id, is_active FROM products WHERE sku = 'CHEESE'",
        )
        weights = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM weights WHERE product_id = ?",
            (cheese_id,),
        )
        listings = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM listings WHERE product_id = ?",
            (cheese_id,),
        )

    assert len(rows) == 1
    assert rows[0]["id"] == cheese_id
    assert rows[0]["is_active"] == 1
    assert weights is not None and weights["n"] == 4
    assert listings is not None and listings["n"] == 1


def test_progressed_demo_is_not_reseeded(demo_db: Path) -> None:
    set_morning(demo_db, cash=100_000)
    buy_progression(demo_db, level=2)

    assert ensure_demo_seed(demo_db) is False
