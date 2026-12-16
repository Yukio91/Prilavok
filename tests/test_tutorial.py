"""First-run tutorial: persisted steps and dashboard guidance."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.tutorial import (
    TutorialInputError,
    advance_tutorial,
    load_tutorial,
)


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "tutorial.db"
    ensure_demo_seed(path)
    return path


def _game_snapshot(db_path: Path) -> tuple[int, int]:
    with connection(db_path) as conn:
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
    assert game is not None and events is not None
    return int(game["cash"]), int(events["n"])


def test_tutorial_state_persists_in_sqlite(demo_db: Path) -> None:
    before = _game_snapshot(demo_db)

    assert load_tutorial(demo_db) == load_tutorial(demo_db)
    assert load_tutorial(demo_db).step == 0
    assert load_tutorial(demo_db).done is False

    assert advance_tutorial(demo_db, action="next").step == 1
    assert advance_tutorial(demo_db, action="next").step == 2
    assert advance_tutorial(demo_db, action="prev").step == 1
    assert load_tutorial(demo_db).step == 1

    skipped = advance_tutorial(demo_db, action="skip")
    assert skipped.done is True
    assert load_tutorial(demo_db).done is True

    restarted = advance_tutorial(demo_db, action="restart")
    assert (restarted.step, restarted.done) == (0, False)

    finished = advance_tutorial(demo_db, action="finish")
    assert finished.done is True

    with pytest.raises(TutorialInputError):
        advance_tutorial(demo_db, action="unknown")

    assert _game_snapshot(demo_db) == before


def test_dashboard_tutorial_flow_and_reopen(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        first = client.get("/")
        assert first.status_code == 200
        assert 'class="tutorial-drawer"' in first.text
        assert "<details" in first.text
        assert "Обучение · шаг 1 из 5" in first.text
        assert "Цель и цикл дня" in first.text
        assert "Закрыть день" in first.text
        assert "Пропустить обучение" in first.text
        assert 'action="/tutorial/reset"' in first.text

        nxt = client.post(
            "/tutorial/step",
            data={"action": "next"},
            follow_redirects=False,
        )
        assert nxt.status_code == 303
        assert nxt.headers["location"] == "/#tutorial"

        second = client.get("/")
        assert "Обучение · шаг 2 из 5" in second.text
        assert "Утром подготовьте полки" in second.text
        assert 'href="/manage"' in second.text

        client.post("/tutorial/step", data={"action": "finish"})
        hidden = client.get("/")
        assert 'id="tutorial"' not in hidden.text
        assert "Обучение" in hidden.text

        reopened = client.post("/tutorial/reset", follow_redirects=False)
        assert reopened.status_code == 303

    with TestClient(application) as client:
        again = client.get("/")
    assert "Обучение · шаг 1 из 5" in again.text
    assert load_tutorial(demo_db).step == 0
