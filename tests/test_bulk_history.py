"""Bulk history generator: multi-day flow, reconciliation, and HTTP UI."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.bulk_history import (
    BulkHistoryInputError,
    BulkHistoryStateError,
    generate_bulk_history,
    load_bulk_history,
)
from app.services.day import close_day
from app.services.journal import load_journal


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "bulk.db"
    ensure_demo_seed(path)
    return path


def _counts(path: Path) -> dict[str, int]:
    with connection(path) as conn:
        row = fetch_one(
            conn,
            """
            SELECT
                (SELECT COUNT(*) FROM events) AS events,
                (SELECT COUNT(*) FROM purchases) AS purchases,
                (SELECT COUNT(*) FROM sales) AS sales,
                (SELECT COUNT(*) FROM days WHERE status = 'closed') AS closed
            """,
        )
        game = fetch_one(conn, "SELECT day, phase, cash FROM game WHERE id = 1")
    assert row is not None
    assert game is not None
    return {
        "events": int(row["events"]),
        "purchases": int(row["purchases"]),
        "sales": int(row["sales"]),
        "closed": int(row["closed"]),
        "day": int(game["day"]),
        "cash": int(game["cash"]),
        "phase": str(game["phase"]),
    }


def test_view_describes_the_demo_before_generation(demo_db: Path) -> None:
    view = load_bulk_history(demo_db)

    assert view.shell.day == 4
    assert view.shell.phase == "morning"
    assert view.shell.cash == 19_929
    assert view.events_total == 37
    assert view.closed_days == 3
    assert view.listings_total == 8
    assert view.can_generate is True
    assert view.max_days == 30


def test_generation_creates_a_reconciled_stream(demo_db: Path) -> None:
    before = _counts(demo_db)
    result = generate_bulk_history(demo_db, days=5)

    assert result.days == 5
    assert result.start_day == 4
    assert result.last_closed_day == 8
    assert result.end_day == 9
    assert result.purchases >= 5
    assert result.sales >= 40
    assert result.events > 100
    assert result.cash_after != result.cash_before
    assert "Дни 4–8" in result.detail
    assert "41 закупка, 44 строки продаж и 101 новое событие" in result.detail
    assert "Сейчас утро дня 9" in result.detail
    assert "Касса 19 929 → 35 664 ₽" in result.detail

    counts = _counts(demo_db)
    assert counts["day"] == 9
    assert counts["phase"] == "morning"
    assert counts["closed"] == 8
    assert counts["purchases"] - before["purchases"] == result.purchases
    assert counts["sales"] - before["sales"] == result.sales
    assert counts["events"] - before["events"] == result.events
    assert counts["cash"] == result.cash_after

    journal = load_journal(demo_db)
    assert journal.total == before["events"] + result.events
    assert journal.pages > 1
    assert len(journal.days) == 8
    assert journal.totals.matches is True
    assert journal.totals.difference == 0
    assert all(day.matches for day in journal.days)

    purchases = load_journal(demo_db, kind="purchase", day_from=4, day_to=8)
    assert purchases.total == result.purchases
    assert all(entry.kind == "purchase" for entry in purchases.entries)

    ranged = load_journal(demo_db, day_from=6, day_to=7)
    assert ranged.total > 0
    assert all(6 <= entry.day <= 7 for entry in ranged.entries)


def test_one_day_generation_uses_singular_wording(demo_db: Path) -> None:
    result = generate_bulk_history(demo_db, days=1)

    assert result.start_day == 4
    assert result.last_closed_day == 4
    assert result.end_day == 5
    assert result.detail.startswith("День 4:")
    assert "Дни 4–4" not in result.detail


def test_invalid_day_counts_change_nothing(demo_db: Path) -> None:
    before = _counts(demo_db)

    for value in ("", "0", "31", "abc", "2.5", "-3"):
        with pytest.raises(BulkHistoryInputError):
            generate_bulk_history(demo_db, days=value)

    assert _counts(demo_db) == before


def test_evening_generation_is_rejected(demo_db: Path) -> None:
    close_day(demo_db)
    before = _counts(demo_db)

    view = load_bulk_history(demo_db)
    assert view.can_generate is False

    with pytest.raises(BulkHistoryStateError):
        generate_bulk_history(demo_db, days=3)

    assert _counts(demo_db) == before


def test_http_generates_the_stream_and_links_to_the_journal(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/demo/history")
        generated = client.post("/demo/history", data={"days": "5"})
        refreshed = client.get("/demo/history")
        journal = client.get("/journal")
        invalid = client.post("/demo/history", data={"days": "0"})

    after = _counts(demo_db)

    assert page.status_code == 200
    assert "Демо-поток" in page.text
    assert "Сгенерировать поток" in page.text
    assert "Сейчас утро дня 4" in page.text
    assert 'href="/demo/history"' in page.text
    assert 'aria-current="page"' in page.text

    assert generated.status_code == 200
    assert "Поток операций создан" in generated.text
    assert "Дни 4–8" in generated.text
    assert "Сейчас утро дня 9" in generated.text
    assert "Строки продаж" in generated.text
    assert 'href="/journal"' in generated.text

    assert refreshed.status_code == 200
    assert "Закрыто дней: 8" in refreshed.text
    assert "Событий:" in refreshed.text

    assert journal.status_code == 200
    assert f"Найдено: {after['events']}" in journal.text
    assert "Старее" in journal.text

    assert invalid.status_code == 400
    assert "Укажите целое число дней" in invalid.text
    assert "Поток не создан" in invalid.text
    assert 'value="0"' in invalid.text
    assert "Состояние игры не изменилось" in invalid.text
