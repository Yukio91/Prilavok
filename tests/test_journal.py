"""Operations journal: search, filters, pagination, and reconciliation."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services import journal
from app.services.day import close_day
from app.services.journal import PAGE_SIZE, load_journal
from app.services.owner import withdraw


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "journal.db"
    ensure_demo_seed(path)
    return path


def test_journal_shows_operations_and_reconciles_closed_days(demo_db: Path) -> None:
    view = load_journal(demo_db)

    assert view.shell.day == 4
    assert view.shell.phase == "morning"
    assert view.total == 16
    assert PAGE_SIZE == 25
    assert view.pages == 1
    assert len(view.entries) == view.total
    assert view.entries[0].day == 4
    assert view.entries[0].title == "День 4 открыт"
    assert view.entries[0].kind_label == "Система"

    assert view.totals.days == 3
    assert view.totals.start_cash == 17_000
    assert view.totals.purchases == 14_064
    assert view.totals.withdrawn == 0
    assert view.totals.revenue == 17_457
    assert view.totals.rent == 450
    assert view.totals.end_cash == 19_943
    assert view.totals.net_profit == 6_244
    assert view.totals.difference == 0
    assert view.totals.mismatch_days == 0
    assert view.totals.matches is True
    assert all(day.matches for day in view.days)
    assert [day.day for day in view.days] == [1, 2, 3]
    assert view.days[2].end_cash == 19_943


def test_journal_http_page_renders_the_table_and_reconciliation(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/journal")

    assert response.status_code == 200
    text = response.text
    for fragment in (
        "Журнал операций",
        "Найти операцию",
        "Записи журнала",
        "Итоги и записи",
        "День 4 открыт",
        "Закупка",
        "Модель",
        "17 000 ₽",
        "14 064 ₽",
        "19 943 ₽",
        "6 244 ₽",
        "✓ сходится",
    ):
        assert fragment in text
    assert 'href="/journal"' in text
    assert 'aria-current="page"' in text


def test_filters_narrow_entries_and_reconciliation(demo_db: Path) -> None:
    purchases = load_journal(demo_db, kind="purchase")
    assert purchases.total == 3
    assert all(entry.kind == "purchase" for entry in purchases.entries)

    with connection(demo_db) as conn:
        coffee = fetch_one(conn, "SELECT id, name FROM products WHERE sku = 'COFFEE'")
        assert coffee is not None
        coffee_id = int(coffee["id"])
        coffee_name = str(coffee["name"])

    by_product = load_journal(demo_db, product_id=coffee_id)
    assert by_product.total == 4
    assert all(entry.product_name == coffee_name for entry in by_product.entries)
    assert all(entry.sku == "COFFEE" for entry in by_product.entries)

    second_day = load_journal(demo_db, day_from=2, day_to=2)
    assert second_day.total > 0
    assert all(entry.day == 2 for entry in second_day.entries)
    assert [day.day for day in second_day.days] == [2]
    assert second_day.totals.start_cash == 15_303
    assert second_day.totals.end_cash == 18_070
    assert second_day.totals.revenue == 5_812

    unknown_store = load_journal(demo_db, store_id=999)
    assert unknown_store.total == 0
    assert unknown_store.entries == ()
    assert unknown_store.totals.days == 3


def test_search_is_case_insensitive_over_titles_and_details(demo_db: Path) -> None:
    lower = load_journal(demo_db, query="кирпичик")
    upper = load_journal(demo_db, query="КИРПИЧИК")

    assert lower.total > 0
    assert lower.total == upper.total
    assert all(
        "кирпичик" in f"{entry.title} {entry.detail}".casefold()
        for entry in lower.entries
    )

    missing = load_journal(demo_db, query="нет такой операции")
    assert missing.total == 0
    assert missing.entries == ()
    assert len(missing.days) == 3


def test_pagination_clamps_and_preserves_filters(demo_db: Path, monkeypatch) -> None:
    monkeypatch.setattr(journal, "PAGE_SIZE", 7)

    first = load_journal(demo_db, page=0)
    assert first.page == 1
    assert first.pages == 3
    assert first.prev_url is None
    assert first.next_url is not None and "page=2" in first.next_url

    monkeypatch.setattr(journal, "PAGE_SIZE", 2)
    second = load_journal(demo_db, kind="weight", query="вес", page=2)
    assert second.page == 2
    assert second.pages == 2
    assert second.total == 3
    assert len(second.entries) == 1
    assert second.prev_url is not None
    assert "kind=weight" in second.prev_url
    assert "page=1" in second.prev_url
    assert "q=" in second.prev_url
    assert second.next_url is None

    last = load_journal(demo_db, page=99)
    assert last.page == last.pages
    assert last.next_url is None


def test_reconciliation_detects_report_and_sales_mismatches(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("UPDATE days SET revenue = revenue + 100 WHERE day = 2")

    view = load_journal(demo_db)
    day_two = next(day for day in view.days if day.day == 2)
    assert day_two.matches is False
    assert day_two.difference == 0
    assert any("выручка в отчёте" in issue for issue in day_two.issues)
    assert view.totals.matches is False
    assert view.totals.mismatch_days == 1
    assert view.totals.difference == 0

    application = create_app(demo_db)
    with TestClient(application) as client:
        rendered = client.get("/journal")

    assert rendered.status_code == 200
    assert "✗ расхождение" in rendered.text
    assert "✗ 0 ₽" not in rendered.text
    assert "Период сверки: все дни" in rendered.text

    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE sales SET revenue = revenue + 10 "
            "WHERE day = 2 AND product_id = (SELECT id FROM products WHERE sku = 'BREAD')"
        )

    broken = load_journal(demo_db)
    day_two = next(day for day in broken.days if day.day == 2)
    assert day_two.matches is False
    assert day_two.difference == 10
    assert any("касса расходится" in issue for issue in day_two.issues)
    assert any("выручка в отчёте" in issue for issue in day_two.issues)
    assert any("валовой прибыли" in issue for issue in day_two.issues)
    assert broken.totals.matches is False
    assert broken.totals.difference == 10
    assert broken.totals.mismatch_days == 1


def test_budget_limited_event_uses_the_automation_label(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute(
            """
            INSERT INTO events (day, kind, title, detail)
            VALUES (
                4,
                'system',
                'Автозаказ ограничен бюджетом',
                'Свободной кассы после аренды не хватило на нужный объём.'
            )
            """
        )

    view = load_journal(demo_db, query="ограничен бюджетом")

    assert view.total == 1
    assert view.entries[0].kind == "system"
    assert view.entries[0].kind_label == "Автозаказ"


def test_reconciliation_includes_owner_withdrawals(demo_db: Path) -> None:
    withdraw(5_000, demo_db)
    close_day(demo_db)

    view = load_journal(demo_db)
    day_four = next(day for day in view.days if day.day == 4)

    assert day_four.withdrawn == 5_000
    assert day_four.end_cash == 19_975
    assert day_four.matches is True
    assert view.totals.days == 4
    assert view.totals.withdrawn == 5_000
    assert view.totals.end_cash == 19_975
    assert view.totals.matches is True


def test_invalid_filter_values_are_ignored_or_swapped(demo_db: Path) -> None:
    unknown_kind = load_journal(demo_db, kind="unknown")
    assert unknown_kind.total == 16
    assert unknown_kind.filters.kind is None

    swapped = load_journal(demo_db, day_from=5, day_to=4)
    assert swapped.filters.day_from == 4
    assert swapped.filters.day_to == 5
    assert swapped.total == 2
    assert all(entry.day in (4, 5) for entry in swapped.entries)
    assert swapped.days == ()

    long_query = load_journal(demo_db, query="x" * 200)
    assert len(long_query.filters.query) == 80


def test_http_filters_owner_entries_and_empty_state(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        search = client.get("/journal", params={"q": "кирпичик"})
        empty = client.get("/journal", params={"q": "нет такой операции"})
        second_day = client.get(
            "/journal",
            params={"day_from": 2, "day_to": 2},
        )

        withdraw(5_000, demo_db)
        owner = client.get("/journal", params={"kind": "owner"})

    assert search.status_code == 200
    assert "Кирпичик" in search.text
    assert "Сбросить всё" in search.text

    assert empty.status_code == 200
    assert "Ничего не найдено" in empty.text

    assert second_day.status_code == 200
    assert "Период: день 2" in second_day.text

    assert owner.status_code == 200
    assert "Владелец забрал 5 000 ₽" in owner.text
    assert "14 943 ₽" in owner.text
    assert "-5 000 ₽" in owner.text


def test_http_filter_form_accepts_blank_and_invalid_numbers(demo_db: Path) -> None:
    """The plain GET form submits empty optional fields as empty strings."""
    application = create_app(demo_db)
    with TestClient(application) as client:
        blank = client.get(
            "/journal",
            params={
                "q": "",
                "kind": "",
                "store": "",
                "product": "",
                "day_from": "",
                "day_to": "",
            },
        )
        search = client.get(
            "/journal",
            params={
                "q": "кирпичик",
                "kind": "",
                "store": "",
                "product": "",
                "day_from": "",
                "day_to": "",
            },
        )
        invalid = client.get(
            "/journal",
            params={
                "store": "abc",
                "product": "1.5",
                "day_from": "abc",
                "day_to": "",
                "page": "abc",
            },
        )
        overflow = client.get(
            "/journal",
            params={"store": "9" * 40, "product": "9" * 40},
        )

    assert blank.status_code == 200
    assert "Журнал операций" in blank.text
    assert "Найдено: 16" in blank.text

    assert search.status_code == 200
    assert "Найдено: 3" in search.text
    assert "Кирпичик" in search.text

    assert invalid.status_code == 200
    assert "Найдено: 16" in invalid.text

    assert overflow.status_code == 200
    assert "Найдено: 16" in overflow.text
