"""Next-day transaction: calendar, promo reset, progression, automation."""

from pathlib import Path

import pytest

from app.db import connection, fetch_all, fetch_one
from app.seed_demo import ensure_demo_seed
from app.services import day_cycle
from app.services.daily_events import load_pending_daily_event, resolve_daily_event
from app.services.day import close_day
from app.services.day_cycle import DayCycleStateError, start_next_day
from app.services.progression import buy_progression


@pytest.fixture
def evening_db(tmp_path: Path) -> Path:
    path = tmp_path / "day-cycle.db"
    ensure_demo_seed(path)
    close_day(path)
    return path


def set_automation(db_path: Path, *, order: bool, promo: bool) -> None:
    with connection(db_path) as conn:
        conn.execute(
            "UPDATE game SET auto_order_enabled = ?, auto_promo_enabled = ? "
            "WHERE id = 1",
            (int(order), int(promo)),
        )


def set_evening_cash(db_path: Path, cash: int) -> None:
    with connection(db_path) as conn:
        conn.execute("UPDATE game SET cash = ? WHERE id = 1", (cash,))
        conn.execute(
            "UPDATE days SET end_cash = ? WHERE status = 'closed'",
            (cash,),
        )


def test_next_day_is_rejected_in_the_morning(tmp_path: Path) -> None:
    path = tmp_path / "morning.db"
    ensure_demo_seed(path)

    with pytest.raises(DayCycleStateError):
        start_next_day(path)

    with connection(path) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        days = fetch_one(conn, "SELECT COUNT(*) AS n FROM days")
    assert game is not None
    assert game["day"] == 4
    assert game["phase"] == "morning"
    assert game["cash"] == 19_943
    assert days is not None and days["n"] == 4


def test_next_day_opens_friday_without_automation(evening_db: Path) -> None:
    result = start_next_day(evening_db)

    assert result.previous_day == 4
    assert result.day == 5
    assert result.season.factor == 1.10
    assert result.season.label == "Пятница, начало выходных"
    assert result.start_cash == 24_975
    assert result.cash_after == 24_975
    assert result.reset_promos == 0
    assert result.kept_manual_promos == 1
    assert result.automation.order_enabled is False
    assert result.automation.promo_enabled is False
    assert result.automation.orders_total == 0

    with connection(evening_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        day = fetch_one(conn, "SELECT * FROM days WHERE day = 5")
        days = fetch_one(conn, "SELECT COUNT(*) AS n FROM days")
        purchases = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases WHERE day = 5")
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE day = 5 AND title = 'День 5 открыт'",
        )
    assert game is not None
    assert game["day"] == 5
    assert game["phase"] == "morning"
    assert game["cash"] == 24_975
    assert day is not None
    assert day["status"] == "open"
    assert day["start_cash"] == 24_975
    assert day["season_factor"] == 1.10
    assert day["season_label"] == "Пятница, начало выходных"
    assert days is not None and days["n"] == 5
    assert purchases is not None and purchases["n"] == 0
    assert event is not None
    assert event["kind"] == "system"
    assert "Пятница, начало выходных" in event["detail"]
    assert "24 975 ₽" in event["detail"]
    assert "Ручные промо сохранены: 1" in event["detail"]
    assert "выключены" in event["detail"]


def test_auto_promos_are_cleared_and_manual_promos_kept(evening_db: Path) -> None:
    with connection(evening_db) as conn:
        conn.execute(
            "UPDATE listings SET promo_discount = 10, promo_source = 'auto' "
            "WHERE product_id = (SELECT id FROM products WHERE sku = 'MILK')"
        )

    result = start_next_day(evening_db)

    assert result.reset_promos == 1
    assert result.kept_manual_promos == 1

    with connection(evening_db) as conn:
        rows = fetch_all(
            conn,
            """
            SELECT p.sku, l.promo_discount, l.promo_source
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku IN ('MILK', 'CHOC')
            ORDER BY p.sku
            """,
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE day = 5 AND title = 'День 5 открыт'",
        )
    assert [(row["sku"], row["promo_discount"], row["promo_source"]) for row in rows] == [
        ("CHOC", 10, "manual"),
        ("MILK", 0, None),
    ]
    assert event is not None
    assert "Автоматические промо сняты: 1" in event["detail"]
    assert "Ручные промо сохранены: 1" in event["detail"]


def test_enabled_automation_buys_stock_and_writes_events(evening_db: Path) -> None:
    set_automation(evening_db, order=True, promo=True)
    with connection(evening_db) as conn:
        conn.execute("UPDATE game SET level = 2 WHERE id = 1")

    result = start_next_day(evening_db)

    assert result.automation.order_enabled is True
    assert result.automation.promo_enabled is True
    assert result.automation.orders_total > 0
    assert result.cash_after == result.start_cash - result.automation.orders_total
    assert result.cash_after == result.automation.cash_after

    with connection(evening_db) as conn:
        day = fetch_one(conn, "SELECT * FROM days WHERE day = 5")
        purchases = fetch_one(
            conn,
            "SELECT COUNT(*) AS n, COALESCE(SUM(total_cost), 0) AS total "
            "FROM purchases WHERE day = 5 AND source = 'auto'",
        )
        order_events = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events "
            "WHERE day = 5 AND kind = 'purchase' AND title LIKE 'Автозаказ:%'",
        )
        stock = fetch_one(
            conn,
            "SELECT COALESCE(SUM(stock_qty), 0) AS total FROM listings",
        )
        summary = fetch_one(
            conn,
            "SELECT * FROM events WHERE day = 5 AND title = 'Автоматизация дня 5'",
        )
    assert day is not None
    assert day["purchases_cost"] == result.automation.orders_total
    assert purchases is not None
    assert purchases["n"] == len(result.automation.orders)
    assert purchases["total"] == result.automation.orders_total
    assert order_events is not None
    assert order_events["n"] == len(result.automation.orders)
    assert stock is not None and stock["total"] > 80
    assert summary is not None
    assert summary["amount"] == -result.automation.orders_total
    assert f"Автозаказ: {len(result.automation.orders)} позиций" in summary["detail"]
    assert "Автопромо:" in summary["detail"]

    names = [order.name for order in result.automation.orders]
    assert "Хлеб «Кирпичик»" in names


def test_enabled_but_idle_automation_is_not_reported_as_worked(
    evening_db: Path,
) -> None:
    with connection(evening_db) as conn:
        conn.execute("UPDATE listings SET stock_qty = 20")
        conn.execute(
            """
            UPDATE game
            SET auto_order_enabled = 1,
                auto_order_target_days = 0.5,
                auto_promo_enabled = 1,
                auto_promo_trigger_days = 30,
                level = 2
            WHERE id = 1
            """
        )

    result = start_next_day(evening_db)

    assert result.automation.orders == ()
    assert result.automation.promos == ()
    assert result.automation.orders_total == 0

    with connection(evening_db) as conn:
        event = fetch_one(
            conn,
            "SELECT detail FROM events WHERE day = 5 AND title = 'День 5 открыт'",
        )
        summary = fetch_one(
            conn,
            "SELECT id FROM events WHERE day = 5 AND title = 'Автоматизация дня 5'",
        )
    assert event is not None
    assert "проверены при открытии утра" in event["detail"]
    assert "Сработали включённые правила" not in event["detail"]
    assert summary is None


def test_next_day_does_not_buy_progression_automatically(evening_db: Path) -> None:
    set_evening_cash(evening_db, 60_000)
    set_automation(evening_db, order=True, promo=False)

    result = start_next_day(evening_db)

    assert result.automation.rent == 150
    assert result.automation.order_enabled is False
    assert result.automation.orders_total == 0

    with connection(evening_db) as conn:
        store = fetch_one(conn, "SELECT * FROM stores ORDER BY id LIMIT 1")
        products = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM products WHERE is_active = 1",
        )
        titles = [
            str(event["title"])
            for event in fetch_all(
                conn,
                "SELECT title FROM events WHERE day = 5 ORDER BY id",
            )
        ]
    assert store is not None
    assert store["kind"] == "stall"
    assert store["rent_per_day"] == 150
    assert products is not None and products["n"] == 8
    assert "Магазин открыт" not in titles

    bought = buy_progression(evening_db, level=2)

    assert bought.level_after == 2
    assert bought.openings[0].fee == 5_000
    with connection(evening_db) as conn:
        store = fetch_one(conn, "SELECT * FROM stores ORDER BY id LIMIT 1")
        products = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM products WHERE is_active = 1",
        )
    assert store is not None
    assert store["kind"] == "shop"
    assert store["rent_per_day"] == 350
    assert products is not None and products["n"] == 12


def test_cash_mismatch_rolls_back_the_new_day(evening_db: Path) -> None:
    with connection(evening_db) as conn:
        conn.execute("UPDATE game SET cash = 24962 WHERE id = 1")
        before = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")

    with pytest.raises(DayCycleStateError):
        start_next_day(evening_db)

    with connection(evening_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        day_five = fetch_one(conn, "SELECT * FROM days WHERE day = 5")
        after = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
    assert game is not None
    assert game["day"] == 4
    assert game["phase"] == "evening"
    assert day_five is None
    assert before is not None and after is not None
    assert before["n"] == after["n"]


def test_automation_failure_rolls_back_the_opened_morning(
    evening_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with connection(evening_db) as conn:
        conn.execute(
            "UPDATE listings SET promo_discount = 10, promo_source = 'auto' "
            "WHERE product_id = (SELECT id FROM products WHERE sku = 'MILK')"
        )
        before = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")

    def explode(conn) -> None:
        raise RuntimeError("automation exploded")

    monkeypatch.setattr(day_cycle, "run_automation_locked", explode)

    with pytest.raises(RuntimeError, match="automation exploded"):
        start_next_day(evening_db)

    with connection(evening_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        day_five = fetch_one(conn, "SELECT * FROM days WHERE day = 5")
        promo = fetch_one(
            conn,
            "SELECT promo_discount, promo_source FROM listings "
            "WHERE product_id = (SELECT id FROM products WHERE sku = 'MILK')",
        )
        after = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
    assert game is not None
    assert game["day"] == 4
    assert game["phase"] == "evening"
    assert day_five is None
    assert promo is not None
    assert promo["promo_discount"] == 10
    assert promo["promo_source"] == "auto"
    assert before is not None and after is not None
    assert before["n"] == after["n"]


def test_two_mornings_in_a_row_follow_the_calendar(evening_db: Path) -> None:
    first = start_next_day(evening_db)
    assert first.day == 5
    pending = load_pending_daily_event(evening_db)
    assert pending is not None
    resolve_daily_event(evening_db, choice=pending.options[0].choice)

    closed = close_day(evening_db)
    assert closed.day == 5
    assert closed.end_cash == 24_975 + closed.revenue - closed.rent - closed.event_fees

    second = start_next_day(evening_db)
    assert second.previous_day == 5
    assert second.day == 6
    assert second.season.factor == 1.20
    assert second.season.label == "Суббота, выходной день"
    assert second.start_cash == closed.end_cash

    with connection(evening_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        day = fetch_one(conn, "SELECT * FROM days WHERE day = 6")
    assert game is not None and game["day"] == 6 and game["phase"] == "morning"
    assert day is not None and day["status"] == "open"
    assert day["season_factor"] == 1.20
