"""Automation settings: UI, validation, persistence, and next-morning rules."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_all, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.automation_settings import (
    AutomationSettingsInputError,
    AutomationSettingsStateError,
    load_automation_settings,
    save_automation_settings,
)
from app.services.day import close_day
from app.services.day_cycle import start_next_day


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "automation.db"
    ensure_demo_seed(path)
    with connection(path) as conn:
        conn.execute("UPDATE game SET level = 2 WHERE id = 1")
    return path


def _event_count(path: Path) -> int:
    with connection(path) as conn:
        row = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events WHERE kind = 'automation'",
        )
    assert row is not None
    return int(row["n"])


def test_automation_view_shows_the_demo_defaults(demo_db: Path) -> None:
    view = load_automation_settings(demo_db)

    assert view.shell.day == 4
    assert view.shell.phase == "morning"
    assert view.shell.cash == 19_943
    assert view.rent == 150
    assert view.budget == 19_793
    assert view.next_day == 5
    assert view.can_edit is True
    assert view.settings.order_enabled is False
    assert view.settings.target_days == 2.0
    assert view.settings.promo_enabled is False
    assert view.settings.promo_discount == 10
    assert view.settings.trigger_days == 3.0
    assert view.runs == ()
    assert view.runs_total == 0


def test_automation_page_renders_the_form_and_navigation(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/automation")

    assert response.status_code == 200
    text = response.text
    for fragment in (
        "Автоматизация",
        "Автозаказ",
        "Автопромо",
        "Цель запаса, дней",
        "Порог запаса, дней",
        "Сохранить настройки",
        "Последние срабатывания",
        "Автоматизация пока не срабатывала",
        "19 793 ₽",
    ):
        assert fragment in text
    assert 'href="/automation"' in text
    assert 'aria-current="page"' in text


def test_auto_order_is_locked_until_level_two(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE game SET level = 1 WHERE id = 1")

    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/automation")
        rejected = client.post(
            "/automation",
            data={
                "order_enabled": "on",
                "order_target_days": "2",
                "promo_discount": "10",
                "promo_trigger_days": "3",
            },
        )
        promo_saved = client.post(
            "/automation",
            data={
                "order_target_days": "2",
                "promo_enabled": "on",
                "promo_discount": "10",
                "promo_trigger_days": "3",
            },
        )

    assert page.status_code == 200
    assert "Автозаказ откроется со 2 уровня" in page.text
    assert "Со 2 уровня" in page.text
    assert rejected.status_code == 400
    assert "Автозаказ откроется со 2 уровня" in rejected.text
    assert promo_saved.status_code == 200
    assert "Настройки автоматизации сохранены" in promo_saved.text

    with connection(demo_db) as conn:
        game = fetch_one(
            conn,
            "SELECT auto_order_enabled, auto_promo_enabled FROM game WHERE id = 1",
        )
    assert game is not None
    assert int(game["auto_order_enabled"]) == 0
    assert int(game["auto_promo_enabled"]) == 1


def test_save_updates_settings_writes_event_and_keeps_money(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        before = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        stock_before = fetch_all(
            conn,
            "SELECT store_id, product_id, stock_qty FROM listings "
            "ORDER BY store_id, product_id",
        )
    assert before is not None

    action = save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="3.5",
        promo_enabled=True,
        promo_discount="15",
        promo_trigger_days="4.5",
    )

    assert action.changed is True
    assert action.event_id is not None
    view = load_automation_settings(demo_db)
    assert view.settings.order_enabled is True
    assert view.settings.target_days == 3.5
    assert view.settings.promo_enabled is True
    assert view.settings.promo_discount == 15
    assert view.settings.trigger_days == 4.5
    assert view.runs_total == 1
    assert view.runs[0].kind == "automation"
    assert view.runs[0].kind_label == "Настройка"
    assert "автозаказ включён" in view.runs[0].detail
    assert "цель автозаказа 2 → 3,5 дн." in view.runs[0].detail
    assert "порог автопромо 3 → 4,5 дн." in view.runs[0].detail
    assert "дня 5" in view.runs[0].detail
    assert "дн.." not in view.runs[0].detail

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        after = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        stock_after = fetch_all(
            conn,
            "SELECT store_id, product_id, stock_qty FROM listings "
            "ORDER BY store_id, product_id",
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE kind = 'automation'",
        )
    assert game is not None
    assert after == before
    assert stock_after == stock_before
    assert event is not None
    assert event["title"] == "Настройки автоматизации обновлены"


def test_save_without_changes_writes_no_event(demo_db: Path) -> None:
    first = save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="2.5",
        promo_enabled=False,
        promo_discount="10",
        promo_trigger_days="3",
    )
    assert first.changed is True

    second = save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="2.5",
        promo_enabled=False,
        promo_discount="10",
        promo_trigger_days="3",
    )

    assert second.changed is False
    assert second.event_id is None
    assert second.title == "Настройки не изменились"
    assert _event_count(demo_db) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("order_target_days", "abc"),
        ("order_target_days", "0"),
        ("order_target_days", "31"),
        ("promo_trigger_days", ""),
        ("promo_trigger_days", "inf"),
        ("promo_discount", "7"),
        ("promo_discount", "abc"),
    ],
)
def test_invalid_values_are_rejected_without_changes(
    demo_db: Path,
    field: str,
    value: str,
) -> None:
    kwargs = {
        "order_enabled": True,
        "order_target_days": "2",
        "promo_enabled": True,
        "promo_discount": "10",
        "promo_trigger_days": "3",
    }
    kwargs[field] = value

    with pytest.raises(AutomationSettingsInputError):
        save_automation_settings(demo_db, **kwargs)

    view = load_automation_settings(demo_db)
    assert view.settings.order_enabled is False
    assert view.settings.promo_enabled is False
    assert _event_count(demo_db) == 0


def test_evening_rejects_the_form_and_hides_save(demo_db: Path) -> None:
    close_day(demo_db)

    view = load_automation_settings(demo_db)
    assert view.can_edit is False

    with pytest.raises(AutomationSettingsStateError):
        save_automation_settings(
            demo_db,
            order_enabled=True,
            order_target_days="2",
            promo_enabled=False,
            promo_discount="10",
            promo_trigger_days="3",
        )

    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/automation")
        post = client.post(
            "/automation",
            data={
                "order_enabled": "on",
                "order_target_days": "2",
                "promo_discount": "10",
                "promo_trigger_days": "3",
            },
        )

    assert page.status_code == 200
    assert "Настройки зафиксированы" in page.text
    assert "Сохранить настройки" not in page.text
    assert post.status_code == 400
    assert "только утром" in post.text
    assert _event_count(demo_db) == 0


def test_evening_state_is_checked_before_field_validation(demo_db: Path) -> None:
    close_day(demo_db)

    with pytest.raises(
        AutomationSettingsStateError,
        match="только утром",
    ):
        save_automation_settings(
            demo_db,
            order_enabled=True,
            order_target_days="",
            promo_enabled=False,
            promo_discount="",
            promo_trigger_days="",
        )

    application = create_app(demo_db)
    with TestClient(application) as client:
        post = client.post("/automation", data={})

    assert post.status_code == 400
    assert "Настройки можно менять только утром" in post.text
    assert "Цель автозаказа" not in post.text.split("Настройки не сохранены", 1)[-1]


def test_http_save_shows_banner_and_journal_entry(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/automation",
            data={
                "order_enabled": "on",
                "order_target_days": "3",
                "promo_enabled": "on",
                "promo_discount": "15",
                "promo_trigger_days": "4",
            },
        )
        journal = client.get("/journal", params={"kind": "automation"})

    assert response.status_code == 200
    assert "Настройки автоматизации сохранены" in response.text
    assert "при открытии дня 5" in response.text
    assert 'value="3"' in response.text
    assert '<option value="15" selected' in response.text
    assert 'value="4"' in response.text

    assert journal.status_code == 200
    assert "Настройки автоматизации обновлены" in journal.text
    assert "Автоматизация" in journal.text


def test_invalid_http_value_returns_russian_error(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/automation",
            data={
                "order_target_days": "abc",
                "promo_discount": "10",
                "promo_trigger_days": "3",
            },
        )

    assert response.status_code == 400
    assert "Цель автозаказа: укажите число" in response.text
    assert "от 0,5 до 30 дней" in response.text
    assert "Настройки не сохранены" in response.text
    assert _event_count(demo_db) == 0


def test_saved_rules_run_when_the_next_day_opens(demo_db: Path) -> None:
    save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="2",
        promo_enabled=False,
        promo_discount="10",
        promo_trigger_days="3",
    )
    close_day(demo_db)
    result = start_next_day(demo_db)

    assert result.day == 5
    assert result.automation.order_enabled is True
    assert result.automation.orders_total > 0
    assert len(result.automation.orders) > 0

    view = load_automation_settings(demo_db)
    assert view.settings.order_enabled is True
    assert view.settings.target_days == 2.0
    assert view.runs_total >= 2
    assert any(run.title.startswith("Автозаказ:") for run in view.runs)

    with connection(demo_db) as conn:
        auto_rows = fetch_all(
            conn,
            "SELECT * FROM purchases WHERE day = 5 AND source = 'auto'",
        )
    assert auto_rows


def test_automation_event_is_labelled_on_dashboard_and_management(
    demo_db: Path,
) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        saved = client.post(
            "/automation",
            data={
                "order_enabled": "on",
                "order_target_days": "2.5",
                "promo_discount": "10",
                "promo_trigger_days": "3",
            },
        )
        dashboard = client.get("/")
        management = client.get("/manage")

    expected = '<span class="event-kind kind-automation">Автоматизация</span>'
    assert saved.status_code == 200
    assert expected in dashboard.text
    assert expected in management.text


def test_saved_promo_rule_runs_when_the_next_day_opens(demo_db: Path) -> None:
    save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="2",
        promo_enabled=True,
        promo_discount="10",
        promo_trigger_days="0.5",
    )
    close_day(demo_db)
    result = start_next_day(demo_db)

    assert result.automation.promo_enabled is True
    assert len(result.automation.promos) > 0

    view = load_automation_settings(demo_db)
    assert any(run.title.startswith("Автопромо ") for run in view.runs)

    with connection(demo_db) as conn:
        promo_rows = fetch_all(
            conn,
            "SELECT * FROM listings WHERE promo_source = 'auto' "
            "AND promo_discount > 0",
        )
    assert promo_rows


def test_budget_limited_order_is_listed_as_automation(demo_db: Path) -> None:
    save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="30",
        promo_enabled=False,
        promo_discount="10",
        promo_trigger_days="3",
    )
    close_day(demo_db)
    start_next_day(demo_db)

    view = load_automation_settings(demo_db)
    limited = [run for run in view.runs if "ограничен бюджетом" in run.title]
    assert limited
    assert limited[0].kind_label == "Автозаказ"


def test_scope_and_reserve_defaults_are_unrestricted(demo_db: Path) -> None:
    view = load_automation_settings(demo_db)

    assert view.settings.cash_reserve == 0
    assert view.settings.order_store_id is None
    assert view.settings.order_product_id is None
    assert view.settings.promo_store_id is None
    assert view.settings.promo_product_id is None
    assert view.cash_reserve == 0
    assert view.budget == 19_793
    assert view.stores
    assert view.products


def test_save_scope_and_reserve_persists_and_describes(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        store = fetch_one(conn, "SELECT id, name FROM stores ORDER BY id LIMIT 1")
        product = fetch_one(
            conn, "SELECT id, name FROM products ORDER BY id LIMIT 1"
        )
    assert store is not None and product is not None

    action = save_automation_settings(
        demo_db,
        order_enabled=True,
        order_target_days="2",
        promo_enabled=True,
        promo_discount="10",
        promo_trigger_days="3",
        cash_reserve="1 500",
        order_store_id=str(store["id"]),
        order_product_id=str(product["id"]),
        promo_product_id=str(product["id"]),
    )

    assert action.changed is True
    view = load_automation_settings(demo_db)
    assert view.settings.cash_reserve == 1500
    assert view.settings.order_store_id == int(store["id"])
    assert view.settings.order_product_id == int(product["id"])
    assert view.settings.promo_product_id == int(product["id"])
    assert view.budget == 19_943 - 150 - 1500
    detail = view.runs[0].detail
    assert "резерв кассы 0 → 1500 ₽" in detail
    assert "область автозаказа все полки →" in detail
    assert str(store["name"]) in detail
    assert str(product["name"]) in detail


@pytest.mark.parametrize(
    "extra",
    [
        {"cash_reserve": "-1"},
        {"cash_reserve": "abc"},
        {"order_store_id": "999999"},
        {"order_product_id": "x"},
        {"promo_store_id": "0"},
    ],
)
def test_invalid_scope_or_reserve_is_rejected(
    demo_db: Path, extra: dict[str, object]
) -> None:
    kwargs: dict[str, object] = {
        "order_enabled": True,
        "order_target_days": "2",
        "promo_enabled": False,
        "promo_discount": "10",
        "promo_trigger_days": "3",
    }
    kwargs.update(extra)

    with pytest.raises(AutomationSettingsInputError):
        save_automation_settings(demo_db, **kwargs)  # type: ignore[arg-type]

    assert _event_count(demo_db) == 0
    view = load_automation_settings(demo_db)
    assert view.settings.cash_reserve == 0
    assert view.settings.order_store_id is None


def test_automation_page_shows_scope_and_reserve_controls(
    demo_db: Path,
) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/automation")

    assert response.status_code == 200
    for fragment in (
        "Область автозаказа: точка",
        "Область автозаказа: товар",
        "Область автопромо: точка",
        "Область автопромо: товар",
        "Резерв кассы, ₽",
        "Все точки",
        "Все товары",
    ):
        assert fragment in response.text

