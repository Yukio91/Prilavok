# 2026-12-12 — T01–T03: bootstrap

## Цель

Создать Prilavok в `Q:\Projects\__My\TestApps\Prilavok`: пустое, но
разворачиваемое приложение с `/health`, Render Blueprint и quality gate.

## Решения

- Стек: FastAPI + Jinja2 + HTMX, один CSS-файл, без npm и ORM.
- HTMX 2.0.4 лежит в `app/static/htmx.min.js`, без CDN в рантайме.
- Python: WSL Ubuntu 3.12.3 локально, Render — 3.12.7.
- На Windows нет рабочего Python; для разработки используем WSL.
- SQLite и игровая логика намеренно не добавлены в этот шаг.
- Bootstrap-коммит допускается напрямую в `main` по правилам AGENTS.md.

## Сделано

- `app/main.py`: `create_app()`, `/`, `/health`, статика, Jinja2.
- `app/templates/index.html` + `app/static/style.css`: заглушка в стиле проекта.
- `render.yaml`: free native Python, health check `/health`.
- `scripts/gate.py`: ruff + pytest, печатает `GATE PASSED`.
- `tests/test_health.py`: два smoke-теста.
- `AGENTS.md`, `docs/TASKS.md`, `docs/ai/INDEX.md`, README.

## Проверка

```text
ruff: OK
pytest: 2 passed
GATE PASSED
```

Локальный smoke:

```text
GET /health -> {"status":"ok"}
GET / -> 200, <title>Прилавок — от ларька до торговой сети</title>
```

## Ревью

Reviewer: **APPROVE**. Gate и runtime smoke перепроверены на `13ae5be`.
Non-blocking замечания закрыты: убран преждевременный auto-seed из README,
ветка bootstrap отражена как `main`, версия берётся из `app.__version__`.

## Дальше

T04: `schema.sql`, `db.py`, транзакции и bootstrap SQLite.
