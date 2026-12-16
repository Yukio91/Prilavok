"""Morning automation transaction tests against SQLite."""

from pathlib import Path

import pytest

import app.services.automation as automation_service
from app.db import connection, fetch_all, fetch_one
from app.seed_demo import ensure_demo_seed
from app.services.automation import AutomationStateError, run_automation
from app.services.day import close_day


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    """A day-4 morning demo with neutral weights for stable forecasts."""
    path = tmp_path / "automation.db"
    ensure_demo_seed(path)
    with connection(path) as conn:
        conn.execute("UPDATE weights SET value = 1.0, updated_day = 4")
        conn.execute("DELETE FROM events WHERE day = 4 AND kind = 'weight'")
        conn.execute("UPDATE game SET level = 2 WHERE id = 1")
    return path


def only_products(db_path: Path, *skus: str) -> None:
    """Deactivate everything except the named SKUs to isolate a rule."""
    with connection(db_path) as conn:
        conn.execute("UPDATE products SET is_active = 0")
        for sku in skus:
            conn.execute(
                "UPDATE products SET is_active = 1 WHERE sku = ?",
                (sku,),
            )


def set_stock(db_path: Path, sku: str, qty: int) -> None:
    with connection(db_path) as conn:
        conn.execute(
            "UPDATE listings SET stock_qty = ? "
            "WHERE product_id = (SELECT id FROM products WHERE sku = ?)",
            (qty, sku),
        )


def product_id(db_path: Path, sku: str) -> int:
    with connection(db_path) as conn:
        row = fetch_one(conn, "SELECT id FROM products WHERE sku = ?", (sku,))
    assert row is not None
    return int(row["id"])


def enable_order(db_path: Path, *, target_days: float = 2.0) -> None:
    with connection(db_path) as conn:
        conn.execute(
            "UPDATE game SET auto_order_enabled = 1, auto_order_target_days = ? "
            "WHERE id = 1",
            (target_days,),
        )


def enable_promo(
    db_path: Path,
    *,
    discount: int = 10,
    trigger_days: float = 3.0,
) -> None:
    with connection(db_path) as conn:
        conn.execute(
            "UPDATE game SET auto_promo_enabled = 1, auto_promo_discount = ?, "
            "auto_promo_trigger_days = ? WHERE id = 1",
            (discount, trigger_days),
        )


def snapshot(db_path: Path) -> dict[str, object]:
    """Capture mutable state that must survive a failed automation pass."""
    with connection(db_path) as conn:
        game = fetch_one(
            conn,
            "SELECT day, phase, cash, auto_order_enabled, auto_promo_enabled "
            "FROM game WHERE id = 1",
        )
        day = fetch_one(
            conn,
            "SELECT status, start_cash, purchases_cost, end_cash "
            "FROM days WHERE day = 4",
        )
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, COALESCE(SUM(total_cost), 0) AS total "
            "FROM purchases WHERE day = 4",
        )
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        stock = tuple(
            (int(row["store_id"]), int(row["product_id"]), int(row["stock_qty"]))
            for row in fetch_all(
                conn,
                "SELECT store_id, product_id, stock_qty FROM listings "
                "ORDER BY store_id, product_id",
            )
        )
        promos = tuple(
            (int(row["store_id"]), int(row["product_id"]), int(row["promo_discount"]),
             row["promo_source"])
            for row in fetch_all(
                conn,
                "SELECT store_id, product_id, promo_discount, promo_source "
                "FROM listings ORDER BY store_id, product_id",
            )
        )

    return {
        "game": dict(game) if game is not None else None,
        "day": dict(day) if day is not None else None,
        "purchases": dict(purchases) if purchases is not None else None,
        "events": int(events["n"]) if events is not None else 0,
        "stock": stock,
        "promos": promos,
    }


def test_auto_order_persists_purchase_and_keeps_the_day_closable(
    demo_db: Path,
) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    bread_id = product_id(demo_db, "BREAD")

    result = run_automation(demo_db)

    assert result.day == 4
    assert result.order_enabled is True
    assert result.promo_enabled is False
    assert len(result.orders) == 1
    order = result.orders[0]
    assert order.name == "Хлеб «Кирпичик»"
    assert order.stock_before == 0
    assert order.qty == order.target_units
    assert order.qty > 0
    assert order.total_cost == order.qty * order.unit_cost
    assert result.orders_total == order.total_cost
    assert result.cash_after == result.cash_before - order.total_cost

    with connection(demo_db) as conn:
        listing = fetch_one(
            conn,
            "SELECT stock_qty FROM listings WHERE product_id = ?",
            (bread_id,),
        )
        purchase = fetch_one(
            conn,
            "SELECT * FROM purchases WHERE day = 4 AND product_id = ? "
            "AND source = 'auto'",
            (bread_id,),
        )
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        day = fetch_one(
            conn,
            "SELECT purchases_cost FROM days WHERE day = 4",
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'purchase' "
            "AND product_id = ?",
            (bread_id,),
        )

    assert listing is not None and listing["stock_qty"] == order.qty
    assert purchase is not None
    assert purchase["qty"] == order.qty
    assert purchase["unit_cost"] == order.unit_cost
    assert purchase["total_cost"] == order.total_cost
    assert game is not None and game["cash"] == result.cash_after
    assert day is not None and day["purchases_cost"] == order.total_cost
    assert event is not None
    assert event["title"].startswith("Автозаказ")
    assert f"заказано {order.qty}" in event["detail"]

    report = close_day(demo_db)
    assert report.purchases_cost == order.total_cost
    assert report.start_cash == result.cash_before


def test_auto_order_accounts_for_an_existing_manual_purchase(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    bread_id = product_id(demo_db, "BREAD")
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE listings SET stock_qty = stock_qty + 1 "
            "WHERE product_id = ?",
            (bread_id,),
        )
        conn.execute(
            """
            INSERT INTO purchases
                (day, store_id, product_id, qty, unit_cost, total_cost, source)
            VALUES (4, 1, ?, 1, 28, 28, 'manual')
            """,
            (bread_id,),
        )
        conn.execute("UPDATE game SET cash = cash - 28 WHERE id = 1")
        conn.execute("UPDATE days SET purchases_cost = 28 WHERE day = 4")

    result = run_automation(demo_db)

    with connection(demo_db) as conn:
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, SUM(total_cost) AS total FROM purchases "
            "WHERE day = 4",
        )
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        day = fetch_one(conn, "SELECT purchases_cost FROM days WHERE day = 4")

    assert purchases is not None
    assert purchases["n"] == 2
    assert purchases["total"] == 28 + result.orders_total
    assert game is not None
    assert day is not None
    assert day["purchases_cost"] == purchases["total"]
    assert game["cash"] == result.cash_before - result.orders_total

    report = close_day(demo_db)
    assert report.purchases_cost == purchases["total"]


def test_auto_order_stops_at_the_rent_reserve(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET cash = 500 WHERE id = 1",
        )
        conn.execute(
            "UPDATE days SET start_cash = 500, purchases_cost = 0 WHERE day = 4",
        )

    result = run_automation(demo_db)

    assert result.rent == 150
    assert result.budget == 350
    assert result.orders_total == 336
    assert len(result.orders) == 1
    assert result.orders[0].qty == 12
    assert result.orders[0].budget_limited is True
    assert result.cash_after == 164
    assert result.skipped_orders[0].needed_qty == (
        result.orders[0].target_units - result.orders[0].qty
    )

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        day = fetch_one(conn, "SELECT purchases_cost FROM days WHERE day = 4")
        budget_event = fetch_one(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'system' "
            "AND title = 'Автозаказ ограничен бюджетом'",
        )

    assert game is not None and game["cash"] == 164
    assert day is not None and day["purchases_cost"] == 336
    assert budget_event is not None
    assert "нужно ещё" in budget_event["detail"]
    assert "Хлеб" in budget_event["detail"]


def test_auto_order_without_free_budget_spends_nothing(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET cash = 100 WHERE id = 1")
        conn.execute(
            "UPDATE days SET start_cash = 100, purchases_cost = 0 WHERE day = 4",
        )

    result = run_automation(demo_db)

    assert result.budget == 0
    assert result.orders == ()
    assert result.orders_total == 0
    assert result.skipped_orders
    assert result.cash_after == 100

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM purchases WHERE day = 4",
        )
        budget_event = fetch_one(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'system' "
            "AND title = 'Автозаказ ограничен бюджетом'",
        )

    assert game is not None and game["cash"] == 100
    assert purchases is not None and purchases["n"] == 0
    assert budget_event is not None


def test_auto_promo_discounts_overstock_and_keeps_manual_promo(
    demo_db: Path,
) -> None:
    only_products(demo_db, "NAPKIN", "CHOC")
    set_stock(demo_db, "NAPKIN", 100)
    set_stock(demo_db, "CHOC", 100)
    enable_promo(demo_db, discount=10, trigger_days=3.0)
    napkin_id = product_id(demo_db, "NAPKIN")
    choc_id = product_id(demo_db, "CHOC")

    result = run_automation(demo_db)

    assert result.order_enabled is False
    assert result.promo_enabled is True
    assert len(result.promos) == 1
    promo = result.promos[0]
    assert promo.name == "Салфетки бумажные"
    assert promo.old_discount == 0
    assert promo.new_discount == 10
    assert promo.new_price < promo.old_price
    assert promo.stock_days > 3.0
    assert result.cash_after == result.cash_before

    with connection(demo_db) as conn:
        napkin = fetch_one(
            conn,
            "SELECT promo_discount, promo_source FROM listings WHERE product_id = ?",
            (napkin_id,),
        )
        choc = fetch_one(
            conn,
            "SELECT promo_discount, promo_source FROM listings WHERE product_id = ?",
            (choc_id,),
        )
        promo_events = fetch_all(
            conn,
            "SELECT * FROM events WHERE day = 4 AND kind = 'promo' "
            "AND product_id = ?",
            (napkin_id,),
        )

    assert napkin is not None
    assert (napkin["promo_discount"], napkin["promo_source"]) == (10, "auto")
    assert choc is not None
    assert (choc["promo_discount"], choc["promo_source"]) == (10, "manual")
    assert len(promo_events) == 1
    assert promo_events[0]["title"].startswith("Автопромо 10%")


def test_second_automation_run_is_idempotent(demo_db: Path) -> None:
    only_products(demo_db, "BREAD", "NAPKIN")
    set_stock(demo_db, "BREAD", 0)
    set_stock(demo_db, "NAPKIN", 100)
    enable_order(demo_db)
    enable_promo(demo_db)
    bread_id = product_id(demo_db, "BREAD")
    napkin_id = product_id(demo_db, "NAPKIN")

    first = run_automation(demo_db)
    second = run_automation(demo_db)

    assert first.orders
    assert first.promos
    assert second.orders == ()
    assert second.promos == ()
    assert second.skipped_orders == ()
    assert second.orders_total == 0
    assert second.cash_after == first.cash_after

    with connection(demo_db) as conn:
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM purchases WHERE day = 4 "
            "AND product_id = ? AND source = 'auto'",
            (bread_id,),
        )
        promo_events = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events WHERE day = 4 AND kind = 'promo' "
            "AND product_id = ?",
            (napkin_id,),
        )

    assert purchases is not None and purchases["n"] == 1
    assert promo_events is not None and promo_events["n"] == 1


def test_auto_promo_does_not_trigger_a_second_order(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db, target_days=4.0)
    enable_promo(demo_db, discount=10, trigger_days=3.0)
    bread_id = product_id(demo_db, "BREAD")

    first = run_automation(demo_db)
    second = run_automation(demo_db)

    assert len(first.orders) == 1
    assert len(first.promos) == 1
    assert first.promos[0].product_id == bread_id
    assert second.orders == ()
    assert second.promos == ()
    assert second.skipped_orders == ()

    with connection(demo_db) as conn:
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM purchases WHERE day = 4 "
            "AND product_id = ? AND source = 'auto'",
            (bread_id,),
        )
        listing = fetch_one(
            conn,
            "SELECT promo_discount, promo_source FROM listings WHERE product_id = ?",
            (bread_id,),
        )

    assert purchases is not None and purchases["n"] == 1
    assert listing is not None
    assert (listing["promo_discount"], listing["promo_source"]) == (10, "auto")


def test_repeated_budget_blocked_run_does_not_duplicate_event(
    demo_db: Path,
) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET cash = 100 WHERE id = 1")
        conn.execute(
            "UPDATE days SET start_cash = 100, purchases_cost = 0 WHERE day = 4",
        )

    first = run_automation(demo_db)
    second = run_automation(demo_db)

    assert first.orders == ()
    assert first.skipped_orders
    assert second.orders == ()
    assert second.skipped_orders
    with connection(demo_db) as conn:
        budget_events = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events WHERE day = 4 AND kind = 'system' "
            "AND title = 'Автозаказ ограничен бюджетом'",
        )
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM purchases WHERE day = 4",
        )

    assert budget_events is not None and budget_events["n"] == 1
    assert purchases is not None and purchases["n"] == 0


def test_free_order_updates_purchases_cost_and_is_idempotent(
    demo_db: Path,
) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    bread_id = product_id(demo_db, "BREAD")
    with connection(demo_db) as conn:
        conn.execute("UPDATE products SET cost = 0 WHERE id = ?", (bread_id,))
        conn.execute("UPDATE days SET purchases_cost = 999 WHERE day = 4")

    result = run_automation(demo_db)
    second = run_automation(demo_db)

    assert result.orders_total == 0
    assert len(result.orders) == 1
    assert result.orders[0].total_cost == 0
    assert result.cash_after == result.cash_before
    assert second.orders == ()

    with connection(demo_db) as conn:
        purchase = fetch_one(
            conn,
            "SELECT qty, total_cost FROM purchases WHERE day = 4 "
            "AND product_id = ? AND source = 'auto'",
            (bread_id,),
        )
        day = fetch_one(conn, "SELECT purchases_cost FROM days WHERE day = 4")
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        listing = fetch_one(
            conn,
            "SELECT stock_qty FROM listings WHERE product_id = ?",
            (bread_id,),
        )
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM purchases WHERE day = 4 "
            "AND product_id = ? AND source = 'auto'",
            (bread_id,),
        )

    assert purchase is not None
    assert purchase["qty"] > 0
    assert purchase["total_cost"] == 0
    assert day is not None and day["purchases_cost"] == 0
    assert game is not None and game["cash"] == result.cash_before
    assert listing is not None and listing["stock_qty"] == result.orders[0].qty
    assert purchases is not None and purchases["n"] == 1


def test_shared_rent_and_budget_cover_all_active_stores(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    bread_id = product_id(demo_db, "BREAD")
    with connection(demo_db) as conn:
        cursor = conn.execute(
            """
            INSERT INTO stores
                (name, kind, traffic, rent_per_day, opened_day)
            VALUES ('Вторая точка', 'point', 1.0, 100, 1)
            """
        )
        second_store_id = int(cursor.lastrowid)
        conn.execute(
            """
            INSERT INTO listings
                (store_id, product_id, price, promo_discount, promo_source,
                 stock_qty)
            VALUES (?, ?, 42, 0, NULL, 0)
            """,
            (second_store_id, bread_id),
        )
        conn.execute(
            "UPDATE listings SET stock_qty = 0 WHERE product_id = ?",
            (bread_id,),
        )
        conn.execute(
            "UPDATE game SET cash = 500, auto_order_enabled = 1, "
            "auto_order_target_days = 2.0 WHERE id = 1",
        )
        conn.execute(
            "UPDATE days SET start_cash = 500, purchases_cost = 0 WHERE day = 4",
        )

    result = run_automation(demo_db)

    assert result.rent == 250
    assert result.budget == 250
    assert len(result.orders) == 1
    assert result.orders[0].store_id == 1
    assert result.orders_total == 224
    skipped_by_store = {item.store_id: item for item in result.skipped_orders}
    assert skipped_by_store[1].needed_qty == (
        result.orders[0].target_units - result.orders[0].qty
    )
    assert skipped_by_store[second_store_id].needed_qty == 42

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        day = fetch_one(conn, "SELECT purchases_cost FROM days WHERE day = 4")
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, SUM(total_cost) AS total FROM purchases "
            "WHERE day = 4",
        )

    assert game is not None and game["cash"] == 276
    assert day is not None and day["purchases_cost"] == 224
    assert purchases is not None
    assert purchases["n"] == 1
    assert purchases["total"] == 224

    report = close_day(demo_db)
    assert report.rent == 250
    assert report.purchases_cost == 224
    assert len(report.lines) == 2


def test_disabled_automation_is_a_noop(demo_db: Path) -> None:
    before = snapshot(demo_db)

    result = run_automation(demo_db)

    assert result.order_enabled is False
    assert result.promo_enabled is False
    assert result.orders == ()
    assert result.promos == ()
    assert result.cash_after == result.cash_before
    assert snapshot(demo_db) == before


def test_auto_order_is_skipped_below_level_two(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET level = 1 WHERE id = 1")

    result = run_automation(demo_db)

    assert result.order_enabled is False
    assert result.orders == ()
    assert result.orders_total == 0
    with connection(demo_db) as conn:
        purchases = fetch_one(
            conn, "SELECT COUNT(*) AS n FROM purchases WHERE day = 4"
        )
    assert purchases is not None
    assert int(purchases["n"]) == 0


def test_automation_requires_the_morning_phase(demo_db: Path) -> None:
    close_day(demo_db)

    with pytest.raises(AutomationStateError, match="already closed"):
        run_automation(demo_db)


def test_cash_mismatch_is_rejected(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET cash = cash + 1 WHERE id = 1")

    corrupted = snapshot(demo_db)

    with pytest.raises(AutomationStateError, match="cash mismatch"):
        run_automation(demo_db)

    assert snapshot(demo_db) == corrupted


def test_missing_weights_are_rejected(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    enable_order(demo_db)
    bread_id = product_id(demo_db, "BREAD")
    with connection(demo_db) as conn:
        conn.execute(
            "DELETE FROM weights WHERE product_id = ? AND factor = 'availability'",
            (bread_id,),
        )

    before = snapshot(demo_db)

    with pytest.raises(AutomationStateError, match="missing weights"):
        run_automation(demo_db)

    assert snapshot(demo_db) == before


def test_no_active_stores_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE stores SET is_active = 0")

    with pytest.raises(AutomationStateError, match="no active stores"):
        run_automation(demo_db)


def test_no_active_listings_is_rejected(demo_db: Path) -> None:
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute("UPDATE products SET is_active = 0")

    before = snapshot(demo_db)

    with pytest.raises(AutomationStateError, match="no active listings"):
        run_automation(demo_db)

    assert snapshot(demo_db) == before


def test_failed_event_insert_rolls_back_purchases(
    demo_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    before = snapshot(demo_db)
    original = automation_service._insert_event

    def explode(
        conn: object,
        *,
        day: int,
        kind: str,
        title: str,
        detail: str,
        **kwargs: object,
    ) -> None:
        if title.startswith("Автозаказ:"):
            raise RuntimeError("purchase event failed")
        original(  # type: ignore[arg-type]
            conn,
            day=day,
            kind=kind,
            title=title,
            detail=detail,
            **kwargs,
        )

    monkeypatch.setattr(automation_service, "_insert_event", explode)

    with pytest.raises(RuntimeError, match="purchase event failed"):
        run_automation(demo_db)

    assert snapshot(demo_db) == before


def test_auto_order_scope_orders_only_the_chosen_product(
    demo_db: Path,
) -> None:
    only_products(demo_db, "BREAD", "MILK")
    set_stock(demo_db, "BREAD", 0)
    set_stock(demo_db, "MILK", 0)
    enable_order(demo_db)
    bread_id = product_id(demo_db, "BREAD")
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET auto_order_product_id = ? WHERE id = 1",
            (bread_id,),
        )

    result = run_automation(demo_db)
    second = run_automation(demo_db)

    assert [order.product_id for order in result.orders] == [bread_id]
    scope_skipped = [
        item
        for item in result.skipped_orders
        if item.reason == "вне области автозаказа"
    ]
    assert [item.product_id for item in scope_skipped] == [
        product_id(demo_db, "MILK")
    ]
    assert scope_skipped[0].needed_qty > 0
    assert second.orders == ()

    with connection(demo_db) as conn:
        purchases = fetch_all(
            conn,
            "SELECT product_id FROM purchases WHERE day = 4 AND source = 'auto'",
        )
        events = fetch_all(
            conn,
            "SELECT title, detail FROM events WHERE day = 4 AND kind = 'system' "
            "AND title = 'Автозаказ пропущен вне области'",
        )
    assert [int(row["product_id"]) for row in purchases] == [bread_id]
    assert len(events) == 1
    assert "Молоко" in events[0]["detail"]


def test_auto_order_respects_cash_reserve(demo_db: Path) -> None:
    only_products(demo_db, "BREAD")
    set_stock(demo_db, "BREAD", 0)
    enable_order(demo_db)
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET cash = 500, auto_cash_reserve = 200 WHERE id = 1"
        )
        conn.execute(
            "UPDATE days SET start_cash = 500, purchases_cost = 0 WHERE day = 4"
        )

    result = run_automation(demo_db)

    assert result.cash_reserve == 200
    assert result.rent == 150
    assert result.budget == 150
    assert result.orders_total == 140
    assert result.cash_after == 360
    assert result.orders[0].budget_limited is True


def test_auto_promo_scope_skips_other_products_with_reason(
    demo_db: Path,
) -> None:
    only_products(demo_db, "NAPKIN", "CHOC")
    set_stock(demo_db, "NAPKIN", 100)
    set_stock(demo_db, "CHOC", 100)
    enable_promo(demo_db, discount=10, trigger_days=3.0)
    napkin_id = product_id(demo_db, "NAPKIN")
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET auto_promo_product_id = ? WHERE id = 1",
            (napkin_id,),
        )
        conn.execute(
            """
            UPDATE listings SET promo_discount = 0, promo_source = NULL
            WHERE product_id = (SELECT id FROM products WHERE sku = 'CHOC')
            """
        )

    result = run_automation(demo_db)

    assert [promo.product_id for promo in result.promos] == [napkin_id]
    assert [item.product_id for item in result.skipped_promos] == [
        product_id(demo_db, "CHOC")
    ]
    assert result.skipped_promos[0].reason == "вне области автопромо"

    with connection(demo_db) as conn:
        events = fetch_all(
            conn,
            "SELECT title FROM events WHERE day = 4 AND kind = 'system' "
            "AND title = 'Автопромо пропущено вне области'",
        )
        choc = fetch_one(
            conn,
            """
            SELECT l.promo_discount, l.promo_source
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku = 'CHOC'
            """,
        )
    assert len(events) == 1
    assert choc is not None
    assert (choc["promo_discount"], choc["promo_source"]) == (0, None)
