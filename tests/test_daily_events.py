"""Morning events: paid good options, ledger fees, and reconciliation."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_all, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.daily_events import (
    DailyEventInputError,
    load_pending_daily_event,
    resolve_daily_event,
)
from app.services.day import close_day
from app.services.day_cycle import start_next_day
from app.services.journal import load_journal


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "daily_events.db"
    ensure_demo_seed(path)
    return path


def _open_day5(db_path: Path) -> int:
    close_day(db_path)
    start_next_day(db_path)
    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
    assert game is not None
    return int(game["cash"])


def _set_cash(db_path: Path, day: int, cash: int) -> None:
    with connection(db_path) as conn:
        conn.execute("UPDATE game SET cash = ? WHERE id = 1", (cash,))
        conn.execute(
            "UPDATE days SET start_cash = ?, purchases_cost = 0 WHERE day = ?",
            (cash, day),
        )


def _insert_event(db_path: Path, code: str) -> None:
    with connection(db_path) as conn:
        conn.execute(
            "INSERT INTO daily_events (day, code, detail) VALUES (4, ?, ?)",
            (code, "Тестовое событие."),
        )


def test_neighbor_option_charges_fee_and_reconciles(demo_db: Path) -> None:
    cash_before = _open_day5(demo_db)

    action = resolve_daily_event(demo_db, choice="neighbor")

    assert action.fee == 400
    assert action.cash_after == cash_before - 400
    assert "400" in action.detail
    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        fees = fetch_all(conn, "SELECT * FROM event_fees")
        event = fetch_one(
            conn, "SELECT amount FROM events WHERE kind = 'event'"
        )
    assert game is not None and int(game["cash"]) == cash_before - 400
    assert len(fees) == 1
    assert int(fees[0]["amount"]) == 400
    assert fees[0]["choice"] == "neighbor"
    assert event is not None and int(event["amount"]) == -400

    report = close_day(demo_db)
    journal = load_journal(demo_db)

    assert report.event_fees == 400
    assert journal.totals.event_fees == 400
    assert journal.totals.matches is True
    assert journal.totals.difference == 0
    day_five = next(day for day in journal.days if day.day == 5)
    assert day_five.event_fees == 400
    assert day_five.matches is True


def test_paid_option_is_unavailable_without_cash(demo_db: Path) -> None:
    _open_day5(demo_db)
    _set_cash(demo_db, day=5, cash=100)

    pending = load_pending_daily_event(demo_db)
    assert pending is not None
    by_choice = {option.choice: option for option in pending.options}
    assert by_choice["neighbor"].fee == 400
    assert by_choice["neighbor"].affordable is False
    assert by_choice["wait"].affordable is True

    with pytest.raises(DailyEventInputError, match="Не хватает денег"):
        resolve_daily_event(demo_db, choice="neighbor")

    still_pending = load_pending_daily_event(demo_db)
    assert still_pending is not None
    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        fees = fetch_one(conn, "SELECT COUNT(*) AS n FROM event_fees")
    assert game is not None and int(game["cash"]) == 100
    assert fees is not None and int(fees["n"]) == 0

    free_action = resolve_daily_event(demo_db, choice="wait")
    assert free_action.fee == 0
    assert free_action.cash_after == 100


def test_stand_and_shade_options_charge_their_fees(demo_db: Path) -> None:
    _insert_event(demo_db, "street_fair")
    with connection(demo_db) as conn:
        cash_before = int(fetch_one(conn, "SELECT cash FROM game WHERE id = 1")["cash"])

    stand = resolve_daily_event(demo_db, choice="stand")

    assert stand.fee == 500
    assert stand.cash_after == cash_before - 500
    report = close_day(demo_db)
    journal = load_journal(demo_db)
    assert report.event_fees == 500
    assert journal.totals.matches is True


def test_shade_option_charges_fee(demo_db: Path) -> None:
    _insert_event(demo_db, "heat")

    shade = resolve_daily_event(demo_db, choice="shade")

    assert shade.fee == 300
    with connection(demo_db) as conn:
        fees = fetch_all(conn, "SELECT amount, choice FROM event_fees")
    assert [(int(row["amount"]), row["choice"]) for row in fees] == [(300, "shade")]


def test_dashboard_shows_fee_and_disables_unaffordable_option(
    demo_db: Path,
) -> None:
    _open_day5(demo_db)
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")
    assert "400 ₽" in page.text
    assert "Спишется с кассы" in page.text

    _set_cash(demo_db, day=5, cash=100)
    with TestClient(application) as client:
        poor_page = client.get("/")
    assert "Не хватает денег в кассе" in poor_page.text
    assert "disabled" in poor_page.text


def test_report_page_shows_event_fee(demo_db: Path) -> None:
    _open_day5(demo_db)
    resolve_daily_event(demo_db, choice="neighbor")
    close_day(demo_db)

    application = create_app(demo_db)
    with TestClient(application) as client:
        report = client.get("/report?day=5")
        journal = client.get("/journal")

    assert report.status_code == 200
    assert "Плата за событие дня" in report.text
    assert "400 ₽" in report.text
    assert journal.status_code == 200
    assert "События" in journal.text
