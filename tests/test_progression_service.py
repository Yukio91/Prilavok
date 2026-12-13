"""Progression transaction tests against SQLite."""

from pathlib import Path

import pytest

import app.services.progression as progression_service
from app.db import connection, fetch_all, fetch_one, init_db
from app.domain.progression import POINT_PRODUCTS, SHOP_PRODUCTS
from app.seed_demo import ensure_demo_seed
from app.services.day import close_day
from app.services.progression import ProgressionStateError, advance_progression


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "progression.db"
    ensure_demo_seed(path)
    return path


def set_morning(db_path: Path, *, cash: int, day: int | None = None) -> None:
    """Make the open morning consistent with the requested cash and day."""
    with connection(db_path) as conn:
        conn.execute("UPDATE game SET cash = ? WHERE id = 1", (cash,))
        conn.execute(
            "UPDATE days SET start_cash = ?, purchases_cost = 0 "
            "WHERE status = 'open'",
            (cash,),
        )
        if day is not None:
            conn.execute("UPDATE game SET day = ? WHERE id = 1", (day,))


def snapshot(db_path: Path) -> dict[str, object]:
    """Capture state that must survive a no-op or a rolled-back pass."""
    with connection(db_path) as conn:
        game = fetch_one(
            conn,
            "SELECT day, phase, level, cash FROM game WHERE id = 1",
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

    return {
        "game": dict(game) if game is not None else None,
        "stores": stores,
        "products": products,
        "listings": listings,
        "weights": weights,
        "days": days,
        "events": events,
    }


def test_demo_morning_is_a_noop(demo_db: Path) -> None:
    before = snapshot(demo_db)

    result = advance_progression(demo_db)

    assert result.day == 4
    assert result.level_before == 1
    assert result.level_after == 1
    assert result.cash_before == 19_929
    assert result.cash_after == 19_929
    assert result.openings == ()
    assert result.changed is False
    assert result.products_added == ()
    assert snapshot(demo_db) == before


def test_shop_upgrade_adds_assortment_and_updates_the_store(
    demo_db: Path,
) -> None:
    set_morning(demo_db, cash=30_000)

    result = advance_progression(demo_db)

    assert result.day == 4
    assert result.level_before == 1
    assert result.level_after == 2
    assert result.cash_before == 30_000
    assert result.cash_after == 30_000
    assert result.changed is True
    assert len(result.openings) == 1
    opening = result.openings[0]
    assert opening.level == 2
    assert opening.title == "Магазин открыт"
    assert opening.store_name == "Магазин на Садовой"
    assert opening.products == tuple(product.name for product in SHOP_PRODUCTS)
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

    assert game is not None
    assert (game["level"], game["cash"]) == (2, 30_000)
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
    assert all(row["min_weight"] == 1.0 for row in new_products)
    assert all(row["max_weight"] == 1.0 for row in new_products)
    assert event is not None
    assert event["title"] == "Магазин открыт"
    assert event["store_id"] == store["id"]
    assert "Новый ассортимент (+4)" in event["detail"]
    assert "Закупите новинки" in event["detail"]


def test_shop_upgrade_is_idempotent(demo_db: Path) -> None:
    set_morning(demo_db, cash=30_000)
    advance_progression(demo_db)
    before = snapshot(demo_db)

    second = advance_progression(demo_db)

    assert second.level_before == 2
    assert second.level_after == 2
    assert second.openings == ()
    assert second.changed is False
    assert snapshot(demo_db) == before


def test_second_point_opens_after_shop_and_requires_its_day(
    demo_db: Path,
) -> None:
    set_morning(demo_db, cash=30_000)
    advance_progression(demo_db)

    set_morning(demo_db, cash=60_000, day=6)
    too_early = advance_progression(demo_db)
    assert too_early.level_before == 2
    assert too_early.openings == ()

    set_morning(demo_db, cash=60_000, day=7)
    result = advance_progression(demo_db)

    assert result.level_before == 2
    assert result.level_after == 3
    assert len(result.openings) == 1
    assert result.openings[0].title == "Вторая точка открыта"


def test_high_cash_opens_the_whole_chain_and_full_assortment(
    demo_db: Path,
) -> None:
    set_morning(demo_db, cash=100_000, day=10)

    result = advance_progression(demo_db)

    assert result.level_before == 1
    assert result.level_after == 3
    assert [opening.level for opening in result.openings] == [2, 3]
    assert [opening.title for opening in result.openings] == [
        "Магазин открыт",
        "Вторая точка открыта",
    ]
    assert result.products_added == tuple(
        product.name for product in SHOP_PRODUCTS + POINT_PRODUCTS
    )
    assert result.cash_before == 100_000
    assert result.cash_after == 100_000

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
    advance_progression(demo_db)

    report = close_day(demo_db)

    assert report.start_cash == 30_000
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
    ) -> None:
        raise RuntimeError("progress event failed")

    monkeypatch.setattr(progression_service, "_insert_event", explode)

    with pytest.raises(RuntimeError, match="progress event failed"):
        advance_progression(demo_db)

    assert snapshot(demo_db) == before


def test_no_active_stores_is_rejected(demo_db: Path) -> None:
    set_morning(demo_db, cash=30_000)
    with connection(demo_db) as conn:
        conn.execute("UPDATE stores SET is_active = 0")

    before = snapshot(demo_db)

    with pytest.raises(ProgressionStateError, match="no active stores"):
        advance_progression(demo_db)

    assert snapshot(demo_db) == before


def test_missing_game_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    init_db(path)

    with pytest.raises(ProgressionStateError, match="game row is missing"):
        advance_progression(path)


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

    advance_progression(demo_db)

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
    set_morning(demo_db, cash=100_000, day=10)
    advance_progression(demo_db)

    assert ensure_demo_seed(demo_db) is False
