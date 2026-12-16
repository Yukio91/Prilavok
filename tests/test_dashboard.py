"""Dashboard projection and page tests against the demo state."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one, init_db
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.dashboard import (
    DashboardStateError,
    LayoutState,
    ProductView,
    load_dashboard,
)
from app.services.day import close_day
from app.services.progression import buy_progression


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "dashboard.db"
    ensure_demo_seed(path)
    return path


def test_dashboard_orders_goal_live_and_kpi_first(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")

    assert page.status_code == 200
    text = page.text
    assert 'class="head-goal' in text
    assert "Сеть · 1/3" in text
    assert "Касса · 19 943 / 100 000 ₽" in text
    assert "До вечера дня 26" in text
    assert "22 дня" in text
    assert 'class="goal-strip' not in text
    assert 'class="goal-box"' not in text
    assert "Осталось дней" not in text
    assert text.count('id="live-panel"') == 1
    assert 'href="/demo/history"' in text
    assert "Симуляция · до 30 дней" in text
    goal_at = text.index("head-goal")
    live_at = text.index('id="live-panel"')
    kpi_at = text.index('class="kpi-grid"')
    assert goal_at < live_at < kpi_at
    hero_at = text.index('class="panel hero-live"')
    assert hero_at < live_at
    assert text.index("world-art") < kpi_at


def test_dashboard_side_keeps_points_owner_and_yesterday_in_order(
    demo_db: Path,
) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")

    text = page.text
    assert "Условия дня" not in text
    side = text.split('class="dashboard-side"', 1)[1]
    points_at = side.index("Точки продаж")
    owner_at = side.index("Деньги владельца")
    yesterday_at = side.index("Полный отчёт")
    assert points_at < owner_at < yesterday_at


def test_dashboard_header_goal_reports_final_outcome(demo_db: Path) -> None:
    application = create_app(demo_db)
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET outcome = 'won', outcome_day = 7, "
            "level = 3, cash = 120000 WHERE id = 1"
        )
    with TestClient(application) as client:
        won = client.get("/")

    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET outcome = 'lost', outcome_day = 26, "
            "level = 1, cash = 19943 WHERE id = 1"
        )
    with TestClient(application) as client:
        lost = client.get("/")

    assert won.status_code == 200
    assert "Победа: сеть построена, касса 120 000 ₽" in won.text
    assert "Сеть · 3/3" in won.text
    assert "До вечера дня" not in won.text
    assert "Поражение: к дню 26 цель не достигнута" in lost.text
    assert "Касса · 19 943 / 100 000 ₽" in lost.text


def test_dashboard_day_event_sits_above_live_trade(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute(
            """
            INSERT INTO daily_events (day, code, status)
            VALUES (4, 'supplier_delay', 'pending')
            ON CONFLICT(day) DO UPDATE
            SET code = excluded.code, status = 'pending'
            """
        )

    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")

    text = page.text
    assert "Событие дня 4" in text
    assert "400 ₽" in text
    assert "Спишется с кассы" in text
    assert 'daily-event-banner' not in text
    assert text.index('class="head-card"') < text.index("Событие дня 4")
    assert text.index("Событие дня 4") < text.index('id="acceptance-drawer"')
    assert text.index("Событие дня 4") < text.index('id="live-panel"')
    assert text.index('id="live-panel"') < text.index('class="kpi-grid"')


def test_dashboard_header_goal_tolerates_zero_goal_cash(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET goal_cash = 0 WHERE id = 1")

    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")

    assert page.status_code == 200
    assert "Касса · 19 943 / 0 ₽" in page.text
    assert 'aria-valuenow="100"' in page.text
    assert 'style="width: 100%"' in page.text


def set_morning(db_path: Path, *, day: int, cash: int) -> None:
    """Move the open morning to the requested day and cash."""
    with connection(db_path) as conn:
        conn.execute("UPDATE game SET day = ?, cash = ? WHERE id = 1", (day, cash))
        conn.execute(
            "UPDATE days SET day = ?, start_cash = ?, purchases_cost = 0 "
            "WHERE status = 'open'",
            (day, cash),
        )
        conn.execute(
            """
            UPDATE days
            SET revenue = 70000, sold_units = 900,
                net_profit = 30000, gross_profit = 31000
            WHERE day = 1
            """
        )


def product_by_sku(view_products: tuple[ProductView, ...], sku: str) -> ProductView:
    return next(product for product in view_products if product.sku == sku)


def test_demo_dashboard_matches_the_morning_state(demo_db: Path) -> None:
    view = load_dashboard(demo_db)

    assert view.shell == LayoutState(
        day=4,
        phase="morning",
        phase_label="Утро",
        cash=19_943,
        level=1,
        level_label="Ларёк",
        store_names=("Ларёк на Садовой",),
        season_label="Четверг, вечерние покупки",
    )
    assert view.headline == "Ларёк на Садовой"
    assert view.season_label == "Четверг, вечерние покупки"
    assert view.season_factor == 1.05
    assert view.open_day is True

    assert len(view.stores) == 1
    store = view.stores[0]
    assert store.name == "Ларёк на Садовой"
    assert store.kind == "stall"
    assert store.kind_label == "Ларёк"
    assert store.traffic == 1.0
    assert store.rent == 150
    assert store.sku_count == 8
    assert store.stock_units == 80
    assert store.stock_cost == 3_301
    assert store.promo_count == 1
    assert store.expected_revenue == 5_182

    totals = view.totals
    assert totals.sku_count == 8
    assert totals.stock_units == 80
    assert totals.stock_cost == 3_301
    assert totals.retail_value == 5_332
    assert totals.forecast_units == 84
    assert totals.expected_units == 78
    assert totals.expected_revenue == 5_182
    assert totals.expected_gross == 1_971
    assert totals.promo_count == 1
    assert totals.low_stock_count == 3
    assert totals.out_of_stock_count == 1
    assert totals.risk_units == 6
    assert totals.risk_revenue == 743
    assert totals.rent == 150
    assert totals.expected_net == 1_821
    assert totals.cash_after_day == 24_975
    assert totals.margin_percent == 38

    assert len(view.products) == 8
    assert sum(product.stock_qty for product in view.products) == 80
    assert sum(product.forecast_units for product in view.products) == 84
    assert sum(product.expected_revenue for product in view.products) == 5_182

    coffee = product_by_sku(view.products, "COFFEE")
    assert coffee.stock_qty == 0
    assert coffee.forecast_units == 1
    assert coffee.expected_revenue == 0
    assert coffee.stock_status == "out"
    assert coffee.status_label == "нет в наличии"

    chocolate = product_by_sku(view.products, "CHOC")
    assert chocolate.price_min == 89
    assert chocolate.effective_price_min == 80
    assert chocolate.has_promo is True
    assert chocolate.promo_discount == 10
    assert chocolate.promo_label == "−10%"
    assert chocolate.promo_source_label == "ручное"
    assert chocolate.expected_revenue == 640
    assert chocolate.stock_status == "low"
    assert chocolate.shortfall_units == 3

    bread = product_by_sku(view.products, "BREAD")
    assert bread.stock_status == "low"
    assert bread.status_note == "не хватит 2 шт"

    milk = product_by_sku(view.products, "MILK")
    assert milk.stock_status == "ok"
    assert milk.status_label == "запас"


def test_progress_shows_both_requirements(demo_db: Path) -> None:
    progress = load_dashboard(demo_db).progress

    assert progress.level == 1
    assert progress.level_label == "Ларёк"
    assert progress.is_max is False
    assert progress.target_title == "Магазин"
    assert progress.min_day == 4
    assert progress.min_cash == 30_000
    assert progress.day_met is True
    assert progress.cash_met is False
    assert progress.days_left == 0
    assert progress.cash_left == 10_057
    assert progress.day_percent == 100
    assert progress.cash_percent == 66
    assert progress.perk == (
        "Трафик 1,6 · аренда 350 ₽/день · взнос 5 000 ₽ · "
        "выручка от 15 000 ₽ · продаж от 200 · чистая прибыль от 6 000 ₽"
    )
    assert [criterion.key for criterion in progress.criteria] == [
        "day",
        "cash",
        "revenue",
        "sold",
        "net_profit",
    ]
    assert progress.criteria[2].percent == 100
    assert progress.criteria[3].percent == 100
    assert [step.state for step in progress.levels] == [
        "current",
        "locked",
        "locked",
    ]


def test_events_and_yesterday_report(demo_db: Path) -> None:
    view = load_dashboard(demo_db)

    assert len(view.events) == 6
    assert view.events[0].title == "День 4 открыт"
    assert view.events[0].day == 4
    assert [event.day for event in view.events] == [4, 4, 3, 3, 3, 2]

    assert view.yesterday is not None
    assert view.yesterday_title == "Вчера"
    assert view.yesterday.day == 3
    assert view.yesterday.revenue == 5_492
    assert view.yesterday.net_profit == 1_983
    assert view.yesterday.sold_units == 84
    assert view.yesterday.lost_units == 1
    assert view.yesterday.lost_revenue == 419


def test_event_limit_can_be_reduced(demo_db: Path) -> None:
    view = load_dashboard(demo_db, event_limit=2)

    assert [event.title for event in view.events] == [
        "День 4 открыт",
        "Промо 10% на шоколад",
    ]


def test_invalid_event_limit_is_rejected(demo_db: Path) -> None:
    with pytest.raises(ValueError, match="event_limit"):
        load_dashboard(demo_db, event_limit=-1)
    with pytest.raises(ValueError, match="event_limit"):
        load_dashboard(demo_db, event_limit=True)  # type: ignore[arg-type]


def test_dashboard_page_renders_the_filled_demo(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/")

    assert response.status_code == 200
    text = response.text
    assert "Ларёк на Садовой" in text
    assert "19 943 ₽" in text
    assert "3 301 ₽ по закупке" in text
    assert "5 182 ₽" in text
    assert "1 971 ₽" in text
    assert "743 ₽" in text
    assert "Среда, середина недели" in text
    assert "День 4 открыт" in text
    assert "Кофе в зёрнах 250 г" in text
    assert "нет в наличии" in text
    assert "Шоколад молочный" in text
    for name in (
        "Хлеб «Кирпичик»",
        "Молоко 1 л",
        "Яйца 10 шт",
        "Кофе в зёрнах 250 г",
        "Чай чёрный 25 пак.",
        "Вода 0,5 л",
        "Шоколад молочный",
        "Салфетки бумажные",
    ):
        assert name in text
    assert "−10%" in text
    assert "Игровой мир" in text
    assert "Один ларёк на улице" in text
    assert "hero-live" in text
    assert "world-art" in text
    assert "ещё 10 057 ₽" in text
    assert "Управление" in text
    assert 'href="/manage"' in text
    assert 'href="/report"' in text
    assert 'href="/model"' in text
    assert 'href="/journal"' in text
    assert 'href="/automation"' in text
    assert 'href="/demo/history"' in text
    assert "Каркас запущен" not in text


def test_shop_upgrade_refreshes_the_dashboard(demo_db: Path) -> None:
    set_morning(demo_db, day=4, cash=30_000)

    buy_progression(demo_db, level=2)
    view = load_dashboard(demo_db)

    assert view.shell.level == 2
    assert view.shell.level_label == "Магазин"
    assert view.headline == "Магазин на Садовой"
    assert view.open_day is True
    assert view.totals.sku_count == 12
    assert view.totals.rent == 350
    assert view.totals.expected_revenue == 5_332
    assert view.totals.expected_gross == 2_031
    assert view.totals.expected_net == 1_681
    assert view.totals.cash_after_day == 29_982
    assert view.totals.low_stock_count == 11
    assert view.totals.out_of_stock_count == 5
    assert view.progress.target_title == "Вторая точка"
    assert view.progress.min_day == 7
    assert view.progress.min_cash == 60_000

    store = view.stores[0]
    assert store.kind == "shop"
    assert store.traffic == 1.6
    assert store.rent == 350
    assert store.sku_count == 12

    cheese = product_by_sku(view.products, "CHEESE")
    assert cheese.stock_qty == 0
    assert cheese.stock_status == "out"


def test_second_point_dashboard_aggregates_stores(demo_db: Path) -> None:
    set_morning(demo_db, day=7, cash=100_000)

    shop_result = buy_progression(demo_db, level=2)
    point_result = buy_progression(demo_db, level=3)
    assert [opening.level for opening in shop_result.openings] == [2]
    assert [opening.level for opening in point_result.openings] == [3]

    view = load_dashboard(demo_db)

    assert view.headline == "Сеть из 2 точек"
    assert view.shell.level == 3
    assert view.progress.is_max is True
    assert view.progress.target_title == "Все точки открыты"
    assert [step.state for step in view.progress.levels] == [
        "done",
        "done",
        "current",
    ]

    assert [store.name for store in view.stores] == [
        "Магазин на Садовой",
        "Вторая точка на Озёрной",
    ]
    shop, point = view.stores
    assert (shop.kind, shop.traffic, shop.rent) == ("shop", 1.6, 350)
    assert (point.kind, point.traffic, point.rent) == ("point", 0.8, 250)
    assert shop.sku_count == point.sku_count == 16
    assert shop.stock_units == 80
    assert point.stock_units == 0

    assert len(view.products) == 16
    assert all(product.store_count == 2 for product in view.products)
    assert view.totals.sku_count == 16
    assert view.totals.stock_units == 80
    assert view.totals.rent == 600
    assert view.totals.expected_revenue == 5_332
    assert view.totals.expected_gross == 2_031
    assert view.totals.expected_net == 1_431
    assert view.totals.cash_after_day == 84_732
    assert view.totals.low_stock_count == 16
    assert view.totals.out_of_stock_count == 9
    assert view.totals.promo_count == 1

    assert view.events[0].title == "Вторая точка открыта"
    assert view.events[0].day == 7

    application = create_app(demo_db)
    client = TestClient(application)
    response = client.get("/")

    assert response.status_code == 200
    text = response.text
    assert "Сеть из 2 точек" in text
    assert "Максимальный уровень: сеть из двух точек." in text
    assert "80–89 ₽" in text
    assert "трафик ×1,6" in text
    assert "трафик ×0,8" in text
    assert "Сеть из двух точек" in text
    assert text.count('class="world-store"') == 2
    assert "трёх точек" not in text


def test_evening_dashboard_shows_the_closed_day(demo_db: Path) -> None:
    report = close_day(demo_db)

    view = load_dashboard(demo_db)

    assert view.shell.phase == "evening"
    assert view.shell.phase_label == "Вечер"
    assert view.open_day is False
    assert view.yesterday is not None
    assert view.yesterday_title == "Итог дня"
    assert view.yesterday.day == report.day
    assert view.yesterday.revenue == report.revenue
    assert view.yesterday.net_profit == report.net_profit

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "День закрыт" in response.text
    head_card = response.text.split('class="head-card"', 1)[1].split("</aside>", 1)[0]
    assert "Вечер" in head_card
    assert "Отчёт за день" in head_card
    assert "Следующий день" in head_card
    assert "Итог дня" in response.text
    assert f"День {report.day}" in response.text
    assert "Вчера:" not in response.text


def test_missing_game_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    init_db(path)

    with pytest.raises(DashboardStateError, match="game row is missing"):
        load_dashboard(path)


def test_no_active_stores_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE stores SET is_active = 0")

    with pytest.raises(DashboardStateError, match="no active stores"):
        load_dashboard(demo_db)


def test_no_active_listings_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("DELETE FROM listings")

    with pytest.raises(DashboardStateError, match="no active listings"):
        load_dashboard(demo_db)


def test_no_open_day_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE days SET status = 'closed' WHERE status = 'open'")

    with pytest.raises(DashboardStateError, match="no open day"):
        load_dashboard(demo_db)


def test_day_mismatch_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET day = 5 WHERE id = 1")

    with pytest.raises(DashboardStateError, match="does not match"):
        load_dashboard(demo_db)


def test_evening_with_open_day_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET phase = 'evening' WHERE id = 1")

    with pytest.raises(DashboardStateError, match="evening day is not closed"):
        load_dashboard(demo_db)


def test_inconsistent_state_renders_the_russian_error_page(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        with connection(demo_db) as conn:
            conn.execute("UPDATE game SET phase = 'evening' WHERE id = 1")
        response = client.get("/")

    assert response.status_code == 500
    assert "Не удалось открыть экран" in response.text
    assert "Игра сейчас недоступна" in response.text
    assert 'href="/"' in response.text


def test_missing_weights_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        product = fetch_one(conn, "SELECT id FROM products WHERE sku = 'BREAD'")
        assert product is not None
        conn.execute(
            "DELETE FROM weights WHERE product_id = ? AND factor = 'price'",
            (product["id"],),
        )

    with pytest.raises(DashboardStateError, match="missing weights"):
        load_dashboard(demo_db)


def test_dashboard_does_not_change_state(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        before = fetch_one(
            conn,
            "SELECT day, phase, cash, level, updated_at FROM game WHERE id = 1",
        )
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        stock = fetch_one(
            conn,
            "SELECT COALESCE(SUM(stock_qty), 0) AS units FROM listings",
        )

    load_dashboard(demo_db)

    with connection(demo_db) as conn:
        after = fetch_one(
            conn,
            "SELECT day, phase, cash, level, updated_at FROM game WHERE id = 1",
        )
        events_after = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        stock_after = fetch_one(
            conn,
            "SELECT COALESCE(SUM(stock_qty), 0) AS units FROM listings",
        )

    assert dict(after) == dict(before)
    assert events_after["n"] == events["n"]
    assert stock_after["units"] == stock["units"]
