"""Owner withdrawals, cash reconciliation, and the dashboard action."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.dashboard import load_dashboard
from app.services.day import close_day, get_day_report
from app.services.day_cycle import start_next_day
from app.services.management import load_management, purchase
from app.services.owner import (
    OwnerInputError,
    OwnerStateError,
    total_withdrawn,
    withdraw,
)
from app.services.report import load_report


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "owner.db"
    ensure_demo_seed(path)
    return path


def test_owner_starts_empty_and_available_excludes_rent(demo_db: Path) -> None:
    view = load_dashboard(demo_db)

    assert view.owner.total_withdrawn == 0
    assert view.owner.withdrawn_today == 0
    assert view.owner.rent == 150
    assert view.owner.available == 19_793
    assert view.owner.can_withdraw is True


def test_withdraw_moves_cash_to_the_owner(demo_db: Path) -> None:
    action = withdraw(5_000, demo_db)

    assert action.day == 4
    assert action.amount == 5_000
    assert action.cash_before == 19_943
    assert action.cash_after == 14_943
    assert action.available_before == 19_793
    assert action.available_after == 14_793
    assert action.total_withdrawn == 5_000
    assert action.event_id > 0

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        row = fetch_one(conn, "SELECT * FROM owner_withdrawals")
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE kind = 'owner' ORDER BY id DESC LIMIT 1",
        )
    assert game is not None and game["cash"] == 14_943
    assert row is not None
    assert row["day"] == 4
    assert row["amount"] == 5_000
    assert row["cash_before"] == 19_943
    assert row["cash_after"] == 14_943
    assert event is not None
    assert event["day"] == 4
    assert event["amount"] == -5_000
    assert "Владелец забрал 5 000 ₽" == event["title"]
    assert "Всего владельцу: 5 000 ₽" in event["detail"]

    view = load_dashboard(demo_db)
    assert view.shell.cash == 14_943
    assert view.owner.total_withdrawn == 5_000
    assert view.owner.withdrawn_today == 5_000
    assert view.owner.available == 14_793


def test_withdraw_rejects_more_than_free_cash_without_changes(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        before_events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")

    with pytest.raises(OwnerInputError, match="не больше 19 793 ₽"):
        withdraw(19_794, demo_db)

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        owners = fetch_one(conn, "SELECT COUNT(*) AS n FROM owner_withdrawals")
        after_events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
    assert game is not None and game["cash"] == 19_943
    assert owners is not None and owners["n"] == 0
    assert before_events is not None and after_events is not None
    assert before_events["n"] == after_events["n"]


@pytest.mark.parametrize("amount", [0, -100])
def test_withdraw_rejects_non_positive_amounts(demo_db: Path, amount: int) -> None:
    with pytest.raises(OwnerInputError):
        withdraw(amount, demo_db)

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        owners = fetch_one(conn, "SELECT COUNT(*) AS n FROM owner_withdrawals")
    assert game is not None and game["cash"] == 19_943
    assert owners is not None and owners["n"] == 0


def test_withdraw_is_rejected_in_the_evening(demo_db: Path) -> None:
    close_day(demo_db)

    with pytest.raises(OwnerStateError, match="только утром"):
        withdraw(1_000, demo_db)

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        owners = fetch_one(conn, "SELECT COUNT(*) AS n FROM owner_withdrawals")
    assert game is not None and game["cash"] == 24_975
    assert owners is not None and owners["n"] == 0


def test_report_reconciles_cash_with_a_withdrawal(demo_db: Path) -> None:
    withdraw(5_000, demo_db)
    report = close_day(demo_db)

    assert report.withdrawn == 5_000
    assert report.start_cash == 19_943
    assert report.purchases_cost == 0
    assert report.revenue == 5_182
    assert report.rent == 150
    assert report.end_cash == 19_975
    assert (
        report.start_cash
        - report.purchases_cost
        - report.withdrawn
        + report.revenue
        - report.rent
        == report.end_cash
    )

    stored = get_day_report(4, demo_db)
    assert stored is not None
    assert stored.withdrawn == 5_000
    assert stored.end_cash == 19_975

    view = load_report(demo_db)
    assert view.report is not None
    assert view.report.withdrawn == 5_000
    assert view.owner_total == 5_000

    earlier = load_report(demo_db, day=2)
    assert earlier.report is not None
    assert earlier.report.withdrawn == 0
    assert earlier.owner_total == 0


def test_purchase_after_withdrawal_keeps_cash_reconciled(demo_db: Path) -> None:
    withdraw(5_000, demo_db)
    bread = next(row for row in load_management(demo_db).rows if row.sku == "BREAD")

    action = purchase(demo_db, bread.listing_id, 2)

    assert action.cash_after == 14_887
    report = close_day(demo_db)
    assert report.purchases_cost == 56
    assert report.withdrawn == 5_000
    assert report.end_cash == report.start_cash - 56 - 5_000 + report.revenue - report.rent

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
    assert game is not None and game["cash"] == report.end_cash


def test_withdrawal_is_carried_into_the_next_morning(demo_db: Path) -> None:
    withdraw(5_000, demo_db)
    close_day(demo_db)
    result = start_next_day(demo_db)

    assert result.start_cash == 19_975
    assert result.cash_after == 19_975

    view = load_dashboard(demo_db)
    assert view.shell.day == 5
    assert view.shell.cash == 19_975
    assert view.owner.total_withdrawn == 5_000
    assert view.owner.withdrawn_today == 0
    assert view.owner.available == 19_825
    assert view.owner.can_withdraw is True

    with connection(demo_db) as conn:
        assert total_withdrawn(conn) == 5_000


def test_withdrawals_accumulate_across_days(demo_db: Path) -> None:
    withdraw(1_000, demo_db)
    close_day(demo_db)
    start_next_day(demo_db)
    second = withdraw(2_000, demo_db)

    assert second.day == 5
    assert second.cash_before == 23_975
    assert second.cash_after == 21_975
    assert second.total_withdrawn == 3_000

    with connection(demo_db) as conn:
        rows = conn.execute(
            "SELECT day, amount FROM owner_withdrawals ORDER BY id"
        ).fetchall()
    assert [(row["day"], row["amount"]) for row in rows] == [(4, 1_000), (5, 2_000)]

    report = load_report(demo_db, day=4)
    assert report.report is not None
    assert report.report.withdrawn == 1_000
    assert report.owner_total == 1_000


def test_dashboard_post_withdraws_and_shows_the_result(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post("/owner/withdraw", data={"amount": "5000"})

    assert response.status_code == 200
    text = response.text
    assert "Забрано 5 000 ₽" in text
    assert "Всего владельцем забрано" in text
    assert "14 943 ₽" in text
    assert "Деньги владельца" in text
    assert "Владелец забрал 5 000 ₽" in text
    assert 'action="/owner/withdraw"' in text


def test_dashboard_post_rejects_an_oversized_withdrawal(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post("/owner/withdraw", data={"amount": "999999"})

    assert response.status_code == 400
    assert "Можно забрать не больше 19 793 ₽" in response.text
    assert "Касса бизнеса не изменилась" in response.text

    with connection(demo_db) as conn:
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    assert game is not None and game["cash"] == 19_943


def test_dashboard_post_rejects_non_numeric_amount_without_changes(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        before = fetch_one(
            conn,
            """
            SELECT
                (SELECT cash FROM game WHERE id = 1) AS cash,
                (SELECT COUNT(*) FROM owner_withdrawals) AS withdrawals,
                (SELECT COUNT(*) FROM events) AS events
            """,
        )

    application = create_app(demo_db)
    with TestClient(application) as client:
        invalid = client.post("/owner/withdraw", data={"amount": "abc"})
        missing = client.post("/owner/withdraw", data={})
        huge = client.post("/owner/withdraw", data={"amount": "9" * 40})

    for response in (invalid, missing, huge):
        assert response.status_code == 400
        assert "Сумма забора должна быть целым числом" in response.text
        assert "Деньги владельца" in response.text

    with connection(demo_db) as conn:
        after = fetch_one(
            conn,
            """
            SELECT
                (SELECT cash FROM game WHERE id = 1) AS cash,
                (SELECT COUNT(*) FROM owner_withdrawals) AS withdrawals,
                (SELECT COUNT(*) FROM events) AS events
            """,
        )
    assert before is not None and after is not None
    assert dict(after) == dict(before)


def test_dashboard_post_is_rejected_in_the_evening(demo_db: Path) -> None:
    close_day(demo_db)
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post("/owner/withdraw", data={"amount": "1000"})

    assert response.status_code == 400
    assert "только утром" in response.text


def test_report_page_shows_the_owner_reconciliation(demo_db: Path) -> None:
    withdraw(5_000, demo_db)
    close_day(demo_db)
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/report?day=4")

    assert response.status_code == 200
    text = response.text
    assert "Забрано владельцем" in text
    assert "−5 000 ₽" in text
    assert "Забрано за день" in text
    assert "Владельцу всего" in text
    assert "19 975 ₽" in text


def test_demo_rebuild_clears_owner_withdrawals(demo_db: Path) -> None:
    withdraw(5_000, demo_db)
    with connection(demo_db) as conn:
        conn.execute("DELETE FROM meta WHERE key = 'demo_seed'")

    assert ensure_demo_seed(demo_db) is True

    with connection(demo_db) as conn:
        owners = fetch_one(conn, "SELECT COUNT(*) AS n FROM owner_withdrawals")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    assert owners is not None and owners["n"] == 0
    assert game is not None
    assert game["day"] == 4
    assert game["phase"] == "morning"
    assert game["cash"] == 19_943
    assert load_dashboard(demo_db).owner.total_withdrawn == 0
