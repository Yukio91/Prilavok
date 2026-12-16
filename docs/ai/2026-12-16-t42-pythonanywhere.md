# 2026-12-16 — T42: деплой на PythonAnywhere

## Цель

Отказаться от Render и подготовить запуск на PythonAnywhere: ASGI-сайт
с uvicorn на Unix-сокете и SQLite на постоянном диске.

## Решения

- `render.yaml` удалён; README и AGENTS.md описывают хостинг
  PythonAnywhere.
- `docs/DEPLOY_PYTHONANYWHERE.md`: клонирование репозитория, venv,
  `pip install -r requirements.txt`, установка CLI `pa`, создание ASGI-сайта
  командой
  `uvicorn --app-dir /home/USERNAME/Prilavok --uds ${DOMAIN_SOCKET} app.main:app`,
  проверка `/health`, обновление через `git pull` + `pa website reload`,
  пути логов, база `~/Prilavok/data/prilavok.db` (`APP_DB_PATH`), перенос
  партии через `/state`, статика силами FastAPI.
- Учтены ограничения beta-режима: нет static mappings, сайта нет в веб-UI,
  команды могут меняться; EU-домен отличается от US.

## Проверка

```text
ruff: OK
review guard: OK (41 reviews, 41 active tasks)
pytest: 406 passed
GATE PASSED
```

Смоук точной формы запуска: uvicorn с `--app-dir . --uds /tmp/...` и
временной `APP_DB_PATH` отдал `/health` → `{"status":"ok"}`, `/` → 200,
`/static/style.css` → 200. Ревьюер повторил проверку независимо.

## Ревью

Сессия `ses_d80aaa985ffeH6eyyE6i0emcNe`, коммит `f8a906e`, вердикт
**APPROVE**; merge `46fdbfb`, после merge gate зелёный. Ветка задачи после
merge удалена.

## Non-blocking follow-ups

- в документе были только US-домены — добавлена оговорка про EU;
- фраза про создание демо-партии исправлена: сид выполняется при старте
  сайта (lifespan), а не на первый запрос.
