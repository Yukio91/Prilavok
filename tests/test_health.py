"""Smoke tests for the bootstrap application."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_index_renders_skeleton() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "Прилавок" in response.text
    assert "От ларька до торговой сети".lower() in response.text.lower()
