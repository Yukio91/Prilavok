"""JSON state export/import: round-trip, validation, and HTTP flow."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed, ensure_game_seed
from app.services.day import close_day
from app.services.journal import load_journal
from app.services.state_transfer import (
    STATE_FORMAT,
    StateTransferInputError,
    export_state,
    import_state,
)


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "state-source.db"
    ensure_demo_seed(path)
    return path


def _snapshot(db_path: Path) -> tuple[object, ...]:
    with connection(db_path) as conn:
        game = fetch_one(
            conn, "SELECT day, phase, cash, level FROM game WHERE id = 1"
        )
        events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        purchases = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")
    return (
        dict(game) if game is not None else None,
        int(events["n"]) if events is not None else 0,
        int(purchases["n"]) if purchases is not None else 0,
    )


def test_export_contains_all_tables(demo_db: Path) -> None:
    document = export_state(demo_db)

    assert document["format"] == STATE_FORMAT
    tables = document["tables"]
    assert isinstance(tables, dict)
    assert tables["game"]
    assert tables["listings"]
    assert tables["purchases"]
    assert tables["events"]


def test_round_trip_restores_party_and_reconciles(
    demo_db: Path, tmp_path: Path
) -> None:
    raw = json.dumps(export_state(demo_db)).encode("utf-8")
    target = tmp_path / "state-target.db"
    ensure_game_seed(target)

    result = import_state(target, raw=raw)

    game_before = _snapshot(demo_db)[0]
    game_after = _snapshot(target)[0]
    assert game_after == game_before
    assert result.day == 4
    assert result.rows > 0

    with connection(target) as conn:
        purchases = fetch_one(conn, "SELECT COUNT(*) AS n FROM purchases")
        source_events = _snapshot(demo_db)[1]
        imported_events = fetch_one(conn, "SELECT COUNT(*) AS n FROM events")
        import_event = fetch_one(
            conn,
            "SELECT title FROM events "
            "WHERE title = 'Состояние импортировано'",
        )
    assert purchases is not None and purchases["n"] > 0
    assert imported_events is not None
    assert int(imported_events["n"]) == source_events + 1
    assert import_event is not None

    report = close_day(target)
    journal = load_journal(target)
    assert report.day == 4
    assert journal.totals.matches is True
    assert journal.totals.difference == 0


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b'{"format": "other", "tables": {}}',
        b'{"format": "prilavok-state-v1", "tables": {"nope": []}}',
    ],
)
def test_invalid_documents_are_rejected_without_changes(
    demo_db: Path, raw: bytes
) -> None:
    before = _snapshot(demo_db)

    with pytest.raises(StateTransferInputError):
        import_state(demo_db, raw=raw)

    assert _snapshot(demo_db) == before


def test_broken_foreign_key_is_rejected_without_changes(demo_db: Path) -> None:
    document = export_state(demo_db)
    tables = document["tables"]
    assert isinstance(tables, dict)
    listings = tables["listings"]
    assert isinstance(listings, list) and listings
    listings[0]["product_id"] = 999_999
    raw = json.dumps(document).encode("utf-8")
    before = _snapshot(demo_db)

    with pytest.raises(StateTransferInputError):
        import_state(demo_db, raw=raw)

    assert _snapshot(demo_db) == before


def test_document_with_only_game_table_is_rejected(demo_db: Path) -> None:
    document = export_state(demo_db)
    tables = document["tables"]
    assert isinstance(tables, dict)
    document["tables"] = {"game": tables["game"]}
    raw = json.dumps(document).encode("utf-8")
    before = _snapshot(demo_db)

    with pytest.raises(StateTransferInputError, match="нет таблиц"):
        import_state(demo_db, raw=raw)

    assert _snapshot(demo_db) == before


def test_invalid_game_values_are_rejected(demo_db: Path) -> None:
    document = export_state(demo_db)
    tables = document["tables"]
    assert isinstance(tables, dict)
    tables["game"][0]["cash"] = "не число"
    raw = json.dumps(document).encode("utf-8")
    before = _snapshot(demo_db)

    with pytest.raises(StateTransferInputError, match="некорректные значения"):
        import_state(demo_db, raw=raw)

    assert _snapshot(demo_db) == before


def test_http_export_and_import(demo_db: Path, tmp_path: Path) -> None:
    source_app = create_app(demo_db)
    target_path = tmp_path / "state-http.db"
    ensure_game_seed(target_path)
    target_app = create_app(target_path)

    with TestClient(source_app) as client:
        page = client.get("/state")
        exported = client.get("/state/export.json")
    assert page.status_code == 200
    assert "Скачать JSON" in page.text
    assert exported.status_code == 200
    assert "prilavok-state.json" in exported.headers["content-disposition"]
    document = exported.json()
    assert document["format"] == STATE_FORMAT

    with TestClient(target_app) as client:
        imported = client.post(
            "/state/import",
            files={
                "file": (
                    "prilavok-state.json",
                    exported.content,
                    "application/json",
                )
            },
        )
        dashboard = client.get("/")
    assert imported.status_code == 200
    assert "Состояние загружено" in imported.text
    assert "19 943 ₽" in dashboard.text


def test_http_import_error_shows_russian_message(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        response = client.post(
            "/state/import",
            files={"file": ("broken.json", b"{}", "application/json")},
        )

    assert response.status_code == 400
    assert "Импорт не выполнен" in response.text
    assert "Неверный формат" in response.text
