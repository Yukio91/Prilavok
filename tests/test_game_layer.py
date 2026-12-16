"""Party goal, daily events, paid progression, and manage filtering."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.bulk_history import generate_bulk_history
from app.services.daily_events import load_pending_daily_event, resolve_daily_event
from app.services.day import close_day
from app.services.day_cycle import DayCycleStateError, start_next_day
from app.services.goal import load_goal, restart_game
from app.services.journal import load_journal
from app.services.management import ManagementStateError, load_management, purchase
from app.services.progression import buy_progression


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "game-layer.db"
    ensure_demo_seed(path)
    return path


def set_open_day(db_path: Path, *, day: int, cash: int) -> None:
    """Move the demo open day to a consistent artificial morning."""
    with connection(db_path) as conn:
        conn.execute(
            "UPDATE game SET day = ?, cash = ?, outcome = 'active' WHERE id = 1",
            (day, cash),
        )
        conn.execute(
            """
            UPDATE days
            SET day = ?, start_cash = ?, purchases_cost = 0
            WHERE status = 'open'
            """,
            (day, cash),
        )


def test_goal_latches_win_after_buying_the_network(demo_db: Path) -> None:
    set_open_day(demo_db, day=7, cash=120_000)
    with connection(demo_db) as conn:
        conn.execute(
            """
            UPDATE days
            SET revenue = 70000, sold_units = 900,
                net_profit = 30000, gross_profit = 31000
            WHERE day = 1
            """
        )

    buy_progression(demo_db, level=2)
    result = buy_progression(demo_db, level=3)

    assert result.cash_after == 100_000
    goal = load_goal(demo_db)
    assert goal.is_won is True
    assert goal.outcome_day == 7

    with connection(demo_db) as conn:
        event = fetch_one(
            conn,
            "SELECT title, detail FROM events WHERE kind = 'goal'",
        )
        listing_id = fetch_one(
            conn,
            "SELECT id FROM listings ORDER BY id LIMIT 1",
        )
    assert event is not None
    assert event["title"] == "Цель партии достигнута"
    assert listing_id is not None
    with pytest.raises(ManagementStateError, match="Партия завершена"):
        purchase(demo_db, int(listing_id["id"]), 1)


def test_goal_latches_loss_at_deadline_and_restart_rebuilds(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET goal_cash = 999999999 WHERE id = 1")

    result = generate_bulk_history(demo_db, days=23)

    assert result.days == 23
    assert result.last_closed_day == 26
    goal = load_goal(demo_db)
    assert goal.is_lost is True
    assert goal.outcome_day == 26
    with pytest.raises(DayCycleStateError, match="Партия завершена"):
        start_next_day(demo_db)

    restarted = restart_game(demo_db)

    assert restarted.is_active is True
    assert restarted.day == 1
    assert restarted.cash == 20_000


def test_daily_event_blocks_close_until_choice_is_applied(demo_db: Path) -> None:
    close_day(demo_db)
    start_next_day(demo_db)

    pending = load_pending_daily_event(demo_db)
    assert pending is not None
    assert pending.day == 5
    assert pending.code == "supplier_delay"
    assert [option.choice for option in pending.options] == ["neighbor", "wait"]

    with pytest.raises(Exception, match="Сначала выберите вариант"):
        close_day(demo_db)

    action = resolve_daily_event(demo_db, choice="neighbor")

    assert action.day == 5
    assert "Вода 0,5 л" in action.detail
    with connection(demo_db) as conn:
        water = fetch_one(
            conn,
            """
            SELECT l.stock_qty
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku = 'WATER'
            """,
        )
        event = fetch_one(
            conn,
            "SELECT kind, title FROM events WHERE kind = 'event'",
        )
    assert water is not None and water["stock_qty"] == 4
    assert event is not None and event["title"] == "Событие дня: Поставка задержана"

    report = close_day(demo_db)
    assert report.day == 5


def test_paid_progression_reconciles_in_the_journal(demo_db: Path) -> None:
    set_open_day(demo_db, day=4, cash=30_000)
    with connection(demo_db) as conn:
        conn.execute("UPDATE days SET start_cash = 27057, end_cash = 25360 WHERE day = 1")
        conn.execute("UPDATE days SET start_cash = 25360, end_cash = 28127 WHERE day = 2")
        conn.execute("UPDATE days SET start_cash = 28127, end_cash = 30000 WHERE day = 3")

    buy_progression(demo_db, level=2)
    report = close_day(demo_db)
    journal = load_journal(demo_db)

    assert report.investments == 5_000
    assert journal.totals.investments == 5_000
    assert journal.totals.matches is True
    assert journal.totals.difference == 0
    day_four = next(day for day in journal.days if day.day == 4)
    assert day_four.investments == 5_000
    assert day_four.matches is True


def test_dashboard_shows_goal_and_paid_progression_http(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")
        too_early = client.post(
            "/progression/buy",
            data={"level": "2"},
        )
        set_open_day(demo_db, day=4, cash=30_000)
        bought = client.post(
            "/progression/buy",
            data={"level": "2"},
        )

    assert page.status_code == 200
    assert "Сеть · 1/3" in page.text
    assert "100 000 ₽" in page.text
    assert "До вечера дня 26" in page.text

    assert too_early.status_code == 400
    assert "Развитие не открыто" in too_early.text
    assert "Взнос развития" in too_early.text

    assert bought.status_code == 200
    assert "Магазин открыт" in bought.text
    assert "Взнос на развитие 5 000 ₽" in bought.text
    assert "25 000 ₽" in bought.text


def test_manage_filters_and_htmx_partial(demo_db: Path) -> None:
    filtered = load_management(demo_db, query="кофе")
    assert [row.sku for row in filtered.rows] == ["COFFEE"]
    assert filtered.totals.sku_count == 1

    out = load_management(demo_db, status="out")
    assert [row.sku for row in out.rows] == ["COFFEE"]

    application = create_app(demo_db)
    with TestClient(application) as client:
        full = client.get("/manage", params={"q": "кофе"})
        partial = client.get(
            "/manage",
            params={"q": "кофе"},
            headers={"HX-Request": "true"},
        )

    assert full.status_code == 200
    assert 'hx-get="/manage"' in full.text
    assert 'hx-target="#shelf-panel"' in full.text

    assert partial.status_code == 200
    assert "<!doctype" not in partial.text.lower()
    assert 'id="shelf-panel"' in partial.text
    assert "Кофе в зёрнах" in partial.text
    assert "Хлеб «Кирпичик»" not in partial.text


def test_daily_event_http_choice(demo_db: Path) -> None:
    close_day(demo_db)
    start_next_day(demo_db)
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")
        chosen = client.post("/events/choose", data={"choice": "neighbor"})
        repeated = client.post("/events/choose", data={"choice": "neighbor"})

    assert page.status_code == 200
    assert "Событие дня 5" in page.text
    assert "Поставка задержана" in page.text
    assert 'action="/events/choose"' in page.text

    assert chosen.status_code == 200
    assert "Событие разрешено" in chosen.text
    assert "Взять партию у соседа" in chosen.text

    assert repeated.status_code == 400
    assert "Событие не выбрано" in repeated.text
