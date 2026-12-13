"""Acceptance checklist and dashboard toast derived from SQLite state."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.acceptance import load_acceptance
from app.services.day import close_day
from app.services.live_day import arrive_buyer
from app.services.model import reset_weights


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "acceptance.db"
    ensure_demo_seed(path)
    return path


def _by_id(db_path: Path) -> dict[str, bool]:
    return {item.id: item.done for item in load_acceptance(db_path).items}


def test_checklist_reflects_fresh_demo_state(demo_db: Path) -> None:
    view = load_acceptance(demo_db)
    states = {item.id: item.done for item in view.items}

    assert view.total == 13
    assert states["purchase"] is True
    assert states["sale"] is True
    assert states["reconciled"] is True
    assert states["adaptation"] is True
    assert states["automation_on"] is False
    assert states["automation_worked"] is False
    assert states["shop"] is False
    assert states["model_reset"] is False
    assert states["live_buyer"] is False
    assert states["goal"] is False


def test_checklist_updates_after_actions(demo_db: Path) -> None:
    arrive_buyer(demo_db)
    assert _by_id(demo_db)["live_buyer"] is True

    with connection(demo_db) as conn:
        conn.execute(
            "UPDATE game SET auto_order_enabled = 1 WHERE id = 1"
        )
    assert _by_id(demo_db)["automation_on"] is True

    reset_weights(demo_db)
    assert _by_id(demo_db)["model_reset"] is True


def test_dashboard_drawer_and_toast(demo_db: Path) -> None:
    arrive_buyer(demo_db)
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/")

    assert page.status_code == 200
    assert 'id="acceptance-drawer"' in page.text
    assert "Проверка по ТЗ" in page.text
    assert "Живой покупатель обслужен" in page.text
    assert 'class="toast"' in page.text
    assert "data-event-id=" in page.text


def test_checklist_after_close_stays_reconciled(demo_db: Path) -> None:
    close_day(demo_db)
    states = _by_id(demo_db)

    assert states["reconciled"] is True
    assert states["sale"] is True
