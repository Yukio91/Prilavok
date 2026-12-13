"""Management projection, manual actions, and page tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one, init_db
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.dashboard import load_dashboard
from app.services.day import close_day
from app.services.management import (
    ManagementInputError,
    ManagementStateError,
    load_management,
    purchase,
    set_price,
    set_promo,
)


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "management.db"
    ensure_demo_seed(path)
    return path


def row_by_sku(view_rows, sku: str):
    return next(row for row in view_rows if row.sku == sku)


def test_demo_management_matches_the_morning_state(demo_db: Path) -> None:
    view = load_management(demo_db)

    assert view.shell.day == 4
    assert view.shell.phase == "morning"
    assert view.shell.phase_label == "Утро"
    assert view.shell.cash == 19_943
    assert view.shell.level_label == "Ларёк"
    assert view.can_edit is True
    assert view.closed_note == ""
    assert view.season_label == "Четверг, вечерние покупки"
    assert view.season_factor == 1.05

    totals = view.totals
    assert totals.sku_count == 8
    assert totals.stock_units == 80
    assert totals.stock_cost == 3_301
    assert totals.forecast_units == 84
    assert totals.expected_revenue == 5_182
    assert totals.expected_gross == 1_971
    assert totals.promo_count == 1
    assert totals.low_stock_count == 3
    assert totals.cash == 19_943
    assert totals.rent == 150
    assert totals.budget == 19_793
    assert totals.margin_percent == 38

    assert len(view.rows) == 8
    bread = row_by_sku(view.rows, "BREAD")
    assert bread.store_name == "Ларёк на Садовой"
    assert bread.price == 42
    assert bread.effective_price == 42
    assert bread.stock_qty == 16
    assert bread.forecast_units == 18
    assert bread.recommended_qty == 2
    assert bread.status == "low"
    assert bread.status_note == "не хватит 2 шт"
    assert bread.unit_margin == 14
    assert bread.margin_percent == 33

    coffee = row_by_sku(view.rows, "COFFEE")
    assert coffee.stock_qty == 0
    assert coffee.forecast_units == 1
    assert coffee.recommended_qty == 1
    assert coffee.status == "out"
    assert coffee.status_label == "нет в наличии"

    chocolate = row_by_sku(view.rows, "CHOC")
    assert chocolate.price == 89
    assert chocolate.effective_price == 80
    assert chocolate.promo_discount == 10
    assert chocolate.promo_source == "manual"
    assert chocolate.promo_label == "скидка 10% (ручное)"
    assert chocolate.recommended_qty == 3
    assert chocolate.margin_percent == 31

    milk = row_by_sku(view.rows, "MILK")
    assert milk.recommended_qty == 0
    assert milk.status == "ok"

    assert view.events[0].title == "День 4 открыт"


def test_management_page_renders_all_shelves(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/manage")

    assert response.status_code == 200
    text = response.text
    assert "Управление полками" in text
    assert "19 943 ₽" in text
    assert "19 793 ₽" in text
    assert "5 182 ₽" in text
    assert "Купить" in text
    assert "Ларёк на Садовой" in text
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
    assert 'href="/manage"' in text
    assert 'aria-current="page"' in text
    assert "Управление" in text


def test_purchase_adds_stock_cash_and_journal(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/manage/purchase",
            data={"listing_id": bread.listing_id, "qty": 2},
        )

    assert response.status_code == 200
    text = response.text
    assert text.count("Закупка: Хлеб «Кирпичик»") >= 2
    assert "остаток 16 → 18" in text
    assert "-56 ₽" in text
    assert "19 887 ₽" in text

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        assert game is not None and game["cash"] == 19_887
        stock = fetch_one(
            conn,
            "SELECT stock_qty FROM listings WHERE id = ?",
            (bread.listing_id,),
        )
        assert stock is not None and stock["stock_qty"] == 18
        day = fetch_one(conn, "SELECT purchases_cost FROM days WHERE status = 'open'")
        assert day is not None and day["purchases_cost"] == 56
        bought = fetch_one(
            conn,
            "SELECT qty, unit_cost, total_cost, source FROM purchases "
            "WHERE day = 4 ORDER BY id DESC LIMIT 1",
        )
        assert bought is not None
        assert (bought["qty"], bought["unit_cost"], bought["total_cost"]) == (2, 28, 56)
        assert bought["source"] == "manual"
        event = fetch_one(
            conn,
            "SELECT kind, title, amount FROM events ORDER BY id DESC LIMIT 1",
        )
        assert event is not None
        assert event["kind"] == "purchase"
        assert event["title"] == "Закупка: Хлеб «Кирпичик»"
        assert event["amount"] == -56

    updated = load_management(demo_db)
    bread = row_by_sku(updated.rows, "BREAD")
    assert bread.stock_qty == 18
    assert bread.forecast_units == 20
    assert bread.expected_revenue == 756
    assert bread.recommended_qty == 2

    dashboard = load_dashboard(demo_db)
    assert dashboard.shell.cash == 19_887
    assert dashboard.totals.stock_units == 82
    assert dashboard.totals.expected_revenue == 5_266


def test_purchase_respects_the_rent_reserve(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")
    with connection(demo_db) as conn:
        purchases_before = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/manage/purchase",
            data={"listing_id": bread.listing_id, "qty": 1_000},
        )

    assert response.status_code == 400
    assert "Не хватает денег" in response.text
    assert "доступно 19 793 ₽" in response.text

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        assert game is not None and game["cash"] == 19_943
        stock = fetch_one(
            conn,
            "SELECT stock_qty FROM listings WHERE id = ?",
            (bread.listing_id,),
        )
        assert stock is not None and stock["stock_qty"] == 16
        purchases = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")
        assert purchases is not None and purchases_before is not None
        assert purchases["n"] == purchases_before["n"]


@pytest.mark.parametrize("qty", [0, -1, True, 1.5])
def test_purchase_rejects_invalid_quantity(demo_db: Path, qty: object) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")

    with pytest.raises(ManagementInputError):
        purchase(demo_db, bread.listing_id, qty)  # type: ignore[arg-type]


def test_purchase_rejects_unknown_listing(demo_db: Path) -> None:
    with pytest.raises(ManagementInputError, match="не найдена"):
        purchase(demo_db, 99_999, 1)


def test_price_change_updates_shelf_and_margin(demo_db: Path) -> None:
    view = load_management(demo_db)
    chocolate = row_by_sku(view.rows, "CHOC")

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/manage/price",
            data={"listing_id": chocolate.listing_id, "price": 99},
        )

    assert response.status_code == 200
    text = response.text
    assert text.count("Цена: Шоколад молочный") >= 2
    assert "цена 89 → 99 ₽" in text
    assert "эффективная цена 89 ₽" in text
    assert "Маржа 34 ₽ с единицы (38%)." in text

    with connection(demo_db) as conn:
        listing = fetch_one(
            conn,
            "SELECT price, promo_discount FROM listings WHERE id = ?",
            (chocolate.listing_id,),
        )
        assert listing is not None
        assert (listing["price"], listing["promo_discount"]) == (99, 10)
        event = fetch_one(
            conn,
            "SELECT kind, old_value, new_value FROM events ORDER BY id DESC LIMIT 1",
        )
        assert event is not None
        assert (event["kind"], event["old_value"], event["new_value"]) == (
            "price",
            89,
            99,
        )

    updated = load_management(demo_db)
    chocolate = row_by_sku(updated.rows, "CHOC")
    assert chocolate.price == 99
    assert chocolate.effective_price == 89
    assert chocolate.forecast_units == 9
    assert chocolate.expected_revenue == 712
    assert chocolate.unit_margin == 34
    assert chocolate.margin_percent == 38
    assert updated.totals.expected_revenue == 5_254
    assert updated.totals.expected_gross == 2_043
    assert updated.totals.margin_percent == 39


def test_price_rejects_same_and_non_positive_values(demo_db: Path) -> None:
    view = load_management(demo_db)
    chocolate = row_by_sku(view.rows, "CHOC")

    with pytest.raises(ManagementInputError, match="уже 89"):
        set_price(demo_db, chocolate.listing_id, 89)
    for price in (0, -5, True):
        with pytest.raises(ManagementInputError):
            set_price(demo_db, chocolate.listing_id, price)  # type: ignore[arg-type]


def test_price_can_go_below_cost(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")

    action = set_price(demo_db, bread.listing_id, 20)

    assert "ниже закупки на 8 ₽" in action.detail
    assert "Промо нет, эффективная цена 20 ₽" in action.detail
    updated = load_management(demo_db)
    bread = row_by_sku(updated.rows, "BREAD")
    assert bread.unit_margin == -8


def test_promo_applies_and_clears(demo_db: Path) -> None:
    view = load_management(demo_db)
    chocolate = row_by_sku(view.rows, "CHOC")

    application = create_app(demo_db)
    with TestClient(application) as client:
        applied = client.post(
            "/manage/promo",
            data={"listing_id": chocolate.listing_id, "discount": 15},
        )
        cleared = client.post(
            "/manage/promo",
            data={"listing_id": chocolate.listing_id, "discount": 0},
        )

    assert applied.status_code == 200
    assert applied.text.count("Промо 15%: Шоколад молочный") >= 2
    assert "скидка 10% (ручное) → скидка 15% (ручное)" in applied.text
    assert cleared.status_code == 200
    assert cleared.text.count("Промо снято: Шоколад молочный") >= 2

    with connection(demo_db) as conn:
        listing = fetch_one(
            conn,
            "SELECT promo_discount, promo_source FROM listings WHERE id = ?",
            (chocolate.listing_id,),
        )
        assert listing is not None
        assert listing["promo_discount"] == 0
        assert listing["promo_source"] is None
        events = conn.execute(
            "SELECT kind, old_value, new_value FROM events "
            "ORDER BY id DESC LIMIT 2"
        ).fetchall()
        assert [event["kind"] for event in events] == ["promo", "promo"]
        assert (events[1]["old_value"], events[1]["new_value"]) == (10, 15)
        assert (events[0]["old_value"], events[0]["new_value"]) == (15, 0)

    updated = load_management(demo_db)
    chocolate = row_by_sku(updated.rows, "CHOC")
    assert chocolate.effective_price == 89
    assert chocolate.promo_source is None
    assert chocolate.promo_label == "без промо"


def test_manual_promo_replaces_an_automatic_one(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")
    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE listings SET promo_discount = 10, promo_source = 'auto' WHERE id = ?",
            (bread.listing_id,),
        )

    action = set_promo(demo_db, bread.listing_id, 5)

    assert "скидка 10% (авто) → скидка 5% (ручное)" in action.detail
    with connection(demo_db) as conn:
        listing = fetch_one(
            conn,
            "SELECT promo_discount, promo_source FROM listings WHERE id = ?",
            (bread.listing_id,),
        )
        assert listing is not None
        assert (listing["promo_discount"], listing["promo_source"]) == (5, "manual")


def test_promo_rejects_same_and_invalid_discount(demo_db: Path) -> None:
    view = load_management(demo_db)
    chocolate = row_by_sku(view.rows, "CHOC")

    with pytest.raises(ManagementInputError, match="уже стоит"):
        set_promo(demo_db, chocolate.listing_id, 10)
    for discount in (7, -5, 20, True):
        with pytest.raises(ManagementInputError, match="0, 5, 10 или 15"):
            set_promo(demo_db, chocolate.listing_id, discount)  # type: ignore[arg-type]

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/manage/promo",
            data={"listing_id": chocolate.listing_id, "discount": 7},
        )
    assert response.status_code == 400
    assert "0, 5, 10 или 15" in response.text


def test_page_rejects_unknown_listing_without_state_changes(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        before = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        events_before = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")

    application = create_app(demo_db)
    with TestClient(application) as client:
        responses = [
            client.post("/manage/purchase", data={"listing_id": 99_999, "qty": 1}),
            client.post("/manage/price", data={"listing_id": 99_999, "price": 50}),
            client.post("/manage/promo", data={"listing_id": 99_999, "discount": 5}),
        ]

    for response in responses:
        assert response.status_code == 400
        assert "Полка 99999 не найдена" in response.text

    with connection(demo_db) as conn:
        after = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        events_after = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        assert before is not None and after is not None
        assert after["cash"] == before["cash"]
        assert events_before is not None and events_after is not None
        assert events_after["n"] == events_before["n"]


def test_actions_are_blocked_after_close(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")
    close_day(demo_db)

    closed = load_management(demo_db)
    assert closed.can_edit is False
    assert "День закрыт" in closed.closed_note

    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/manage")
        purchase_response = client.post(
            "/manage/purchase",
            data={"listing_id": bread.listing_id, "qty": 1},
        )
        price_response = client.post(
            "/manage/price",
            data={"listing_id": bread.listing_id, "price": 50},
        )
        promo_response = client.post(
            "/manage/promo",
            data={"listing_id": bread.listing_id, "discount": 5},
        )

    assert page.status_code == 200
    assert "Управление закрыто" in page.text
    assert 'action="/manage/purchase"' not in page.text
    for response in (purchase_response, price_response, promo_response):
        assert response.status_code == 400
        assert "День закрыт" in response.text
        assert "day is already closed" not in response.text

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        assert game is not None
        assert game["cash"] == 24_975
        listing = fetch_one(
            conn,
            "SELECT price, promo_discount, stock_qty FROM listings WHERE id = ?",
            (bread.listing_id,),
        )
        assert listing is not None
        assert (listing["price"], listing["promo_discount"]) == (42, 0)


def test_non_numeric_management_forms_are_russian_400s(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")
    with connection(demo_db) as conn:
        before = fetch_one(
            conn,
            """
            SELECT
                (SELECT cash FROM game WHERE id = 1) AS cash,
                (SELECT price FROM listings WHERE id = ?) AS price,
                (SELECT stock_qty FROM listings WHERE id = ?) AS stock,
                (SELECT COUNT(*) FROM events) AS events,
                (SELECT COUNT(*) FROM purchases) AS purchases
            """,
            (bread.listing_id, bread.listing_id),
        )

    application = create_app(demo_db)
    with TestClient(application) as client:
        purchase_response = client.post(
            "/manage/purchase",
            data={"listing_id": "abc", "qty": "1"},
        )
        price_response = client.post(
            "/manage/price",
            data={"listing_id": bread.listing_id, "price": ""},
        )
        promo_response = client.post(
            "/manage/promo",
            data={"listing_id": bread.listing_id, "discount": "abc"},
        )
        missing_response = client.post("/manage/purchase", data={})

    for response in (
        purchase_response,
        price_response,
        promo_response,
        missing_response,
    ):
        assert response.status_code == 400
        assert "Действие не выполнено" in response.text
    assert "положительным целым числом" in purchase_response.text
    assert "положительным целым числом" in price_response.text
    assert "Скидка должна быть" in promo_response.text

    with connection(demo_db) as conn:
        after = fetch_one(
            conn,
            """
            SELECT
                (SELECT cash FROM game WHERE id = 1) AS cash,
                (SELECT price FROM listings WHERE id = ?) AS price,
                (SELECT stock_qty FROM listings WHERE id = ?) AS stock,
                (SELECT COUNT(*) FROM events) AS events,
                (SELECT COUNT(*) FROM purchases) AS purchases
            """,
            (bread.listing_id, bread.listing_id),
        )
    assert before is not None and after is not None
    assert dict(after) == dict(before)


def test_manual_purchase_flows_into_close_day(demo_db: Path) -> None:
    view = load_management(demo_db)
    bread = row_by_sku(view.rows, "BREAD")
    purchase(demo_db, bread.listing_id, 2)

    report = close_day(demo_db)

    assert report.purchases_cost == 56
    assert report.rent == 150
    assert report.end_cash == 19_887 + report.revenue - 150
    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash, phase FROM game WHERE id = 1")
        assert game is not None
        assert game["phase"] == "evening"
        assert game["cash"] == report.end_cash


def test_management_page_does_not_change_state(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        with connection(demo_db) as conn:
            events_before = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
            purchases_before = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")
        client.get("/manage")

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT day, phase, cash, level FROM game WHERE id = 1")
        assert game is not None
        assert dict(game) == {"day": 4, "phase": "morning", "cash": 19_943, "level": 1}
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        purchases = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")
        products = fetch_one(conn, "SELECT COUNT(*) AS n FROM products")
        weights = fetch_one(conn, "SELECT COUNT(*) AS n FROM weights")
        assert events is not None and purchases is not None
        assert products is not None and weights is not None
        assert events["n"] == events_before["n"]
        assert purchases["n"] == purchases_before["n"]
        assert products["n"] == 8
        assert weights["n"] == 32


def test_missing_game_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    init_db(path)

    with pytest.raises(ManagementStateError, match="game row is missing"):
        load_management(path)


def test_no_active_listings_is_rejected(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("DELETE FROM listings")

    with pytest.raises(ManagementStateError, match="no active listings"):
        load_management(demo_db)


def test_invalid_event_limit_is_rejected(demo_db: Path) -> None:
    with pytest.raises(ValueError, match="event_limit"):
        load_management(demo_db, event_limit=-1)
    with pytest.raises(ValueError, match="event_limit"):
        load_management(demo_db, event_limit=True)  # type: ignore[arg-type]
