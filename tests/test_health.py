"""Smoke tests for the bootstrap application."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app, create_app

client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_index_renders_dashboard(tmp_path: Path) -> None:
    application = create_app(tmp_path / "health.db")
    with TestClient(application) as test_client:
        response = test_client.get("/")

    assert response.status_code == 200
    assert "Прилавок" in response.text
    assert "От ларька до торговой сети".lower() in response.text.lower()
    assert "Ларёк на Садовой" in response.text
