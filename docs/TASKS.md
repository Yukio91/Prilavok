# Prilavok — доска задач

Статусы: `todo` · `doing` · `review` · `done` · `cut`.
Статус меняется только после зелёного `python scripts/gate.py`.
Ревью выполняет отдельный агент с чистым контекстом.
Статус `review` ставится только после запуска субагента и записи его session ID
в `docs/ai/REVIEWS.md`; это проверяет `scripts/check_reviews.py` внутри gate.

## M0 — Каркас и процесс

| ID | Задача | P | Статус | Ветка |
|---|---|---|---|---|
| T01 | AGENTS.md, README, TASKS, docs/ai, gitignore | P0 | done | `main` (bootstrap) |
| T02 | FastAPI-скелет: `/health`, `/`, Jinja2, CSS, HTMX, render.yaml, gate | P0 | done | `main` (bootstrap) |
| T03 | Локальная проверка скелета, gate, первый коммит | P0 | done | `main` (bootstrap) |

## M1 — Данные и домен

| ID | Задача | P | Статус | Ветка |
|---|---|---|---|---|
| T04 | `schema.sql`, `db.py`, транзакции, bootstrap, `meta` | P0 | done | `feat/T04-db-schema` |
| T05 | `seed.sql` + демо-сид трёх сыгранных дней | P0 | done | `feat/T05-demo-seed` |
| T06 | `domain/demand.py`: факторы, прогноз, шум, тесты | P0 | done | `feat/T06-demand` |
| T07 | `domain/adaptation.py`: EMA α=0.15, причины, история, тесты | P0 | review | `feat/T07-adaptation` |
| T08 | `domain/simulation.py` + транзакция дня + отчёт, тесты | P0 | todo | — |
| T09 | Автозаказ и автопромо по правилам, тесты | P0 | todo | — |
| T10 | Прогрессия: магазин, вторая точка, ассортимент, тесты | P0 | todo | — |

## M2 — Интерфейс

| ID | Задача | P | Статус | Ветка |
|---|---|---|---|---|
| T11 | Базовый layout и заполненный дашборд | P0 | todo | — |
| T12 | Управление: закупка, цены, промо | P0 | todo | — |
| T13 | Запуск дня, отчёт, следующий день | P0 | todo | — |
| T14 | Экран «Модель», текущие веса и сброс | P0 | todo | — |
| T15 | Журнал операций и фильтры | P0 | todo | — |
| T16 | Полировка демо: прогресс, flash, пустые состояния | P0 | todo | — |

## M3 — Дополнения и выпуск

| ID | Задача | P | Статус | Ветка |
|---|---|---|---|---|
| T17 | CSV-импорт каталога, веса от средней по категории | P2 | todo | — |
| T18 | README деплоя, финальный gate и ревью | P0 | todo | — |
| T19 | Экспорт состояния | — | cut | — |

## Критерии приёмки текущего шага

- `uvicorn app.main:app` запускается без ошибок.
- `GET /health` возвращает `{"status":"ok"}`.
- `GET /` отдаёт русскую заглушку с названием «Прилавок».
- `python scripts/gate.py` печатает `GATE PASSED`.
- `render.yaml` описывает free native Python сервис с health check.
- Нет секретов, npm, ORM и внешних API.
