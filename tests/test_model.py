"""Model screen: current weights, aggregates, history, and reset."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.dashboard import load_dashboard
from app.services.day import close_day
from app.services.model import (
    ModelInputError,
    ModelStateError,
    load_model,
    reset_weights,
)


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "model.db"
    ensure_demo_seed(path)
    return path


def test_model_page_shows_current_weights_and_history(demo_db: Path) -> None:
    view = load_model(demo_db)

    assert view.shell.day == 4
    assert view.shell.phase == "morning"
    assert view.shell.phase_label == "Утро"
    assert view.totals.products == 8
    assert view.totals.weights == 32
    assert view.totals.changed > 0
    assert view.totals.neutral + view.totals.changed == view.totals.weights
    assert view.totals.last_day == 3
    assert view.can_reset is True

    assert [factor.factor for factor in view.factors] == [
        "price",
        "season",
        "promo",
        "availability",
    ]
    assert all(factor.hint for factor in view.factors)

    assert view.history_total > 0
    assert len(view.history) == min(view.history_total, 60)
    assert view.history[0].day == 3
    assert all(event.detail for event in view.history)
    assert all(event.product_name for event in view.history)


def test_model_page_http_markup(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/model")

    assert response.status_code == 200
    text = response.text
    for fragment in (
        "Модель спроса",
        "Веса по товарам",
        "EMA α = 0.15",
        "диапазон 0.2–2.0",
        "среднее",
        "день 3",
        "Автоматические сдвиги объясняют факт",
        "Как менялись веса",
        "Сбросить все веса",
        "Хлеб «Кирпичик»",
        "Демо-калибровка",
    ):
        assert fragment in text
    assert 'href="/model"' in text
    assert 'aria-current="page"' in text
    assert 'action="/model/reset"' in text
    assert "1.020" in text
    assert "▲" in text
    assert "▼" in text


def test_factor_summaries_match_the_weight_table(demo_db: Path) -> None:
    view = load_model(demo_db)

    for summary in view.factors:
        values = [
            next(cell.value for cell in row.cells if cell.factor == summary.factor)
            for row in view.rows
        ]
        assert summary.average == round(sum(values) / len(values), 3)
        assert summary.minimum == min(values)
        assert summary.maximum == max(values)
        assert summary.above == sum(1 for value in values if value > 1.0)
        assert summary.below == sum(1 for value in values if value < 1.0)


def test_reset_all_returns_neutral_weights_and_logs_events(demo_db: Path) -> None:
    before = load_model(demo_db)
    dashboard_before = load_dashboard(demo_db)

    action = reset_weights(demo_db)

    assert action.day == 4
    assert action.product_id is None
    assert action.product_name is None
    assert action.changed == before.totals.changed
    assert action.title == "Модель сброшена"
    assert f"из {before.totals.weights}" in action.detail
    assert len(action.event_ids) == action.changed

    with connection(demo_db) as conn:
        weights = conn.execute("SELECT value, updated_day FROM weights").fetchall()
        reset_events = conn.execute(
            "SELECT title, detail, product_id, factor, old_value, new_value "
            "FROM events WHERE title LIKE 'Сброс веса%' ORDER BY id"
        ).fetchall()
        game = fetch_one(conn, "SELECT cash FROM game WHERE id = 1")
    assert all(float(row["value"]) == 1.0 for row in weights)
    assert sum(1 for row in weights if int(row["updated_day"]) == 4) == action.changed
    assert len(reset_events) == action.changed
    assert all(row["new_value"] == 1.0 for row in reset_events)
    assert all(abs(float(row["old_value"]) - 1.0) >= 0.0005 for row in reset_events)
    assert game is not None and int(game["cash"]) == dashboard_before.shell.cash

    after = load_model(demo_db)
    assert after.totals.changed == 0
    assert after.totals.neutral == before.totals.weights
    assert after.totals.last_day == 4
    assert after.can_reset is False

    with pytest.raises(ModelInputError, match="уже нейтральные"):
        reset_weights(demo_db)


def test_reset_one_product_touches_only_its_weights(demo_db: Path) -> None:
    before = load_model(demo_db)
    bread = next(row for row in before.rows if row.sku == "BREAD")
    assert bread.changed_count > 0
    changed_factors = {
        cell.factor for cell in bread.cells if abs(cell.value - 1.0) >= 0.0005
    }
    unchanged_before = {
        cell.factor: (cell.value, cell.updated_day)
        for cell in bread.cells
        if cell.factor not in changed_factors
    }

    action = reset_weights(demo_db, product_id=bread.product_id)

    assert action.product_id == bread.product_id
    assert action.product_name == bread.name
    assert action.changed == bread.changed_count
    assert action.title == f"Сброс модели: {bread.name}"
    assert len(action.event_ids) == action.changed

    after = load_model(demo_db)
    updated = next(row for row in after.rows if row.sku == "BREAD")
    assert updated.changed_count == 0
    assert all(cell.value == 1.0 for cell in updated.cells)
    assert {
        cell.factor for cell in updated.cells if cell.updated_day == 4
    } == changed_factors
    assert {
        cell.factor: (cell.value, cell.updated_day)
        for cell in updated.cells
        if cell.factor in unchanged_before
    } == unchanged_before
    assert after.totals.changed == before.totals.changed - bread.changed_count

    with connection(demo_db) as conn:
        events = conn.execute(
            "SELECT product_id FROM events WHERE title LIKE 'Сброс веса%'"
        ).fetchall()
    assert len(events) == action.changed
    assert {int(row["product_id"]) for row in events} == {bread.product_id}

    with pytest.raises(ModelInputError, match="уже нейтральные"):
        reset_weights(demo_db, product_id=bread.product_id)


def test_reset_is_rejected_in_the_evening(demo_db: Path) -> None:
    close_day(demo_db)
    with connection(demo_db) as conn:
        before = fetch_one(conn, "SELECT value FROM weights WHERE factor = 'price'")

    with pytest.raises(ModelStateError, match="только утром"):
        reset_weights(demo_db)

    with connection(demo_db) as conn:
        after = fetch_one(conn, "SELECT value FROM weights WHERE factor = 'price'")
        reset_events = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events WHERE title LIKE 'Сброс веса%'",
        )
    assert before is not None and after is not None
    assert before["value"] == after["value"]
    assert reset_events is not None and int(reset_events["n"]) == 0

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/model")
        post = client.post("/model/reset", data={})

    assert response.status_code == 200
    text = response.text
    assert "Модель зафиксирована" in text
    assert "Сброс доступен утром" in text
    assert 'action="/model/reset"' not in text
    assert post.status_code == 400
    assert "только утром" in post.text
    assert "Сброс доступен только утром" in post.text

    with connection(demo_db) as conn:
        reset_events = fetch_one(
            conn,
            "SELECT COUNT(*) AS n FROM events WHERE title LIKE 'Сброс веса%'",
        )
    assert reset_events is not None and int(reset_events["n"]) == 0


def test_reset_before_close_restarts_learning_from_neutral(demo_db: Path) -> None:
    reset_weights(demo_db)
    report = close_day(demo_db)

    assert report.day == 4
    assert report.revenue == 5_182
    assert report.net_profit == 1_821
    assert report.end_cash == 24_961

    view = load_model(demo_db)
    learning = [
        event for event in view.history if event.day == 4 and not event.is_reset
    ]
    assert len(learning) == 3
    assert {event.product_name for event in learning} == {"Хлеб «Кирпичик»"}
    assert all(event.old_value == 1.0 for event in learning)
    assert view.totals.changed == 3
    assert view.totals.last_day == 4


def test_http_reset_all_and_invalid_product(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post("/model/reset")
        assert response.status_code == 200
        text = response.text
        assert "Модель сброшена" in text
        assert "Все веса возвращены к 1.000" in text
        assert "все веса нейтральные" in text
        assert "Все веса уже нейтральные" in text

        invalid = client.post("/model/reset", data={"product_id": "99999"})
        assert invalid.status_code == 400
        assert "не найден" in invalid.text


def test_http_reset_one_product(demo_db: Path) -> None:
    bread = next(row for row in load_model(demo_db).rows if row.sku == "BREAD")
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/model/reset",
            data={"product_id": bread.product_id},
        )

    assert response.status_code == 200
    assert f"Сброс модели: {bread.name}" in response.text
    assert f"весов изменено {bread.changed_count}" in response.text


def test_http_non_numeric_product_is_a_russian_400_without_cash_change(
    demo_db: Path,
) -> None:
    cash_before = load_dashboard(demo_db).shell.cash
    weights_before = load_model(demo_db).totals.changed

    application = create_app(demo_db)
    with TestClient(application) as client:
        invalid = client.post("/model/reset", data={"product_id": "abc"})
        huge = client.post("/model/reset", data={"product_id": "9" * 40})

    for response in (invalid, huge):
        assert response.status_code == 400
        assert "Товар для сброса не найден" in response.text
        assert "Проверьте выбранный товар" in response.text

    assert load_dashboard(demo_db).shell.cash == cash_before
    assert load_model(demo_db).totals.changed == weights_before


def test_model_history_can_be_empty(demo_db: Path) -> None:
    with connection(demo_db) as conn:
        conn.execute("DELETE FROM events WHERE kind = 'weight'")

    view = load_model(demo_db)
    assert view.history == ()
    assert view.history_total == 0
    assert view.history_truncated is False

    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.get("/model")

    assert response.status_code == 200
    assert "Изменений пока нет" in response.text


def test_model_history_is_truncated_to_the_latest_limit(demo_db: Path) -> None:
    product_id = load_model(demo_db).rows[0].product_id
    with connection(demo_db) as conn:
        conn.executemany(
            """
            INSERT INTO events
                (day, kind, title, detail, product_id, factor, old_value, new_value)
            VALUES (4, 'weight', ?, ?, ?, 'price', 1.0, 1.001)
            """,
            [
                (
                    f"Тестовое изменение веса {index}",
                    f"Проверка обрезки истории модели {index}.",
                    product_id,
                )
                for index in range(70)
            ],
        )

    view = load_model(demo_db)

    assert view.history_total > 60
    assert len(view.history) == 60
    assert view.history_truncated is True
    assert view.history[0].detail == "Проверка обрезки истории модели 69."
