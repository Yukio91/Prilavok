"""Closed-day report projection and day-cycle page tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.day import close_day
from app.services.report import ReportStateError, load_report


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "report.db"
    ensure_demo_seed(path)
    return path


@pytest.fixture
def evening_db(demo_db: Path) -> Path:
    close_day(demo_db)
    return demo_db


def test_morning_report_shows_the_latest_closed_day(demo_db: Path) -> None:
    view = load_report(demo_db)

    assert view.report is not None
    assert view.report.day == 3
    assert view.report.status == "closed"
    assert view.report.start_cash == 18_070
    assert view.report.revenue == 5_492
    assert view.report.cogs == 3_359
    assert view.report.gross_profit == 2_133
    assert view.report.rent == 150
    assert view.report.net_profit == 1_983
    assert view.report.end_cash == 19_943
    assert view.report.sold_units == 84
    assert view.report.lost_units == 1
    assert len(view.lines) == 8
    assert view.lines[0].store_name == "Ларёк на Садовой"
    assert view.lines[0].revenue == 840
    assert sum(line.revenue for line in view.lines) == view.report.revenue
    assert sum(line.cogs for line in view.lines) == view.report.cogs
    assert sum(line.gross_profit for line in view.lines) == view.report.gross_profit
    assert sum(line.sold_units for line in view.lines) == view.report.sold_units
    assert view.can_start_next is False
    assert view.next_day is None
    assert view.next_season is None
    assert view.is_current is False
    assert view.latest_closed_day == 3
    assert view.is_latest is True
    assert view.shell.day == 4
    assert view.shell.phase == "morning"
    assert view.shell.cash == 19_943


def test_evening_report_shows_the_current_day(evening_db: Path) -> None:
    view = load_report(evening_db)

    assert view.report is not None
    assert view.report.day == 4
    assert view.report.revenue == 5_182
    assert view.report.cogs == 3_211
    assert view.report.gross_profit == 1_971
    assert view.report.net_profit == 1_821
    assert view.report.end_cash == 24_975
    assert view.report.sold_units == 78
    assert view.report.lost_units == 7
    assert view.report.lost_revenue == 778
    assert len(view.lines) == 8
    assert sum(line.revenue for line in view.lines) == 5_182
    assert sum(line.lost_units for line in view.lines) == 7
    assert view.can_start_next is True
    assert view.next_day == 5
    assert view.next_season is not None
    assert view.next_season.factor == 1.10
    assert view.next_season.label == "Пятница, начало выходных"
    assert view.is_current is True
    assert view.is_latest is True
    assert view.shell.phase == "evening"
    assert view.shell.cash == 24_975


def test_report_accepts_explicit_day(demo_db: Path) -> None:
    view = load_report(demo_db, day=2)

    assert view.report is not None
    assert view.report.day == 2
    assert view.is_current is False
    assert view.latest_closed_day == 3
    assert view.is_latest is False
    assert view.can_start_next is False

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/report?day=2")

    assert response.status_code == 200
    assert "Исторический день" in response.text
    assert "Последний закрытый" not in response.text
    assert "Архивный отчёт" in response.text


def test_report_rejects_an_open_day(demo_db: Path) -> None:
    with pytest.raises(ReportStateError):
        load_report(demo_db, day=4)


def test_empty_database_has_no_report(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    ensure_demo_seed(path)
    with connection(path) as conn:
        conn.execute("DELETE FROM sales")
        conn.execute("DELETE FROM purchases")
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM days")
        conn.execute(
            "UPDATE game SET day = 1, phase = 'morning', cash = 17000 WHERE id = 1"
        )

    view = load_report(path)

    assert view.report is None
    assert view.lines == ()
    assert view.can_start_next is False
    assert view.next_day is None
    assert view.shell.day == 1
    assert view.shell.cash == 17000


def test_report_page_renders_the_morning_report(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/report")

    assert response.status_code == 200
    text = response.text
    assert "Отчёт за день 3" in text
    assert "5 492 ₽" in text
    assert "3 359 ₽" in text
    assert "1 983 ₽" in text
    assert "Как сложились деньги" in text
    assert "Движение кассы" in text
    assert "Прибыль дня" in text
    assert "К текущему дню" in text
    assert "Следующий день →" not in text
    assert 'href="/report"' in text
    assert 'aria-current="page"' in text


def test_close_day_action_redirects_to_the_report(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post("/day/close", follow_redirects=True)
        dashboard = client.get("/")

    assert response.status_code == 200
    assert "Отчёт за день 4" in response.text
    assert "Следующий день →" in response.text
    assert 'action="/day/next"' in response.text
    assert "5 182 ₽" in response.text
    assert "24 975 ₽" in response.text

    text = dashboard.text
    assert "Итог дня" in text
    assert "День 4" in text
    assert 'href="/report"' in text
    assert 'action="/day/next"' in text
    assert ">Закрыть день</button>" not in text


def test_close_day_action_is_idempotent_in_the_evening(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        first = client.post("/day/close", follow_redirects=True)
        assert first.status_code == 200
        with connection(demo_db) as conn:
            before = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        second = client.post("/day/close", follow_redirects=False)
        with connection(demo_db) as conn:
            after = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    assert second.status_code == 303
    assert second.headers["location"] == "/report"
    assert after == before


def test_next_day_action_opens_the_morning(evening_db: Path) -> None:
    application = create_app(evening_db)
    with TestClient(application) as client:
        response = client.post("/day/next", follow_redirects=True)
        report = client.get("/report")

    assert response.status_code == 200
    text = response.text
    assert "День 5 открыт" in text
    assert "Пятница, начало выходных" in text
    assert "24 975 ₽" in text
    assert "Закрыть день" in text
    assert "/manage" in text

    assert report.status_code == 200
    assert "Отчёт за день 4" in report.text
    assert "К текущему дню" in report.text


def test_next_day_action_is_ignored_in_the_morning(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post("/day/next", follow_redirects=False)
        dashboard = client.get("/")

    assert response.status_code == 303
    assert response.headers["location"] == "/report"
    assert "День 4" in dashboard.text
    assert "Утро" in dashboard.text


def test_report_page_shows_an_empty_state(
    demo_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with connection(demo_db) as conn:
        conn.execute("DELETE FROM sales")
        conn.execute("DELETE FROM purchases")
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM days")
        conn.execute(
            "UPDATE game SET day = 1, phase = 'morning', cash = 17000 WHERE id = 1"
        )

    monkeypatch.setattr("app.main.ensure_game_seed", lambda db_path: False)
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/report")

    assert response.status_code == 200
    assert "Закрытых дней пока нет" in response.text
    assert "На дашборд" in response.text


def test_report_rejects_an_unknown_day(demo_db: Path) -> None:
    with pytest.raises(ReportStateError):
        load_report(demo_db, day=99)


def test_report_page_rejects_an_invalid_day(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        invalid = client.get("/report?day=0")
        unknown = client.get("/report?day=99")

    assert invalid.status_code == 400
    assert "Отчёт недоступен" in invalid.text
    assert unknown.status_code == 400
    assert "Отчёт недоступен" in unknown.text
