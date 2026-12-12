# Prilavok

**«Прилавок»** — игра-симулятор «от ларька до торговой сети».
Один день — один цикл: утро (закупка, цены, промо, автоматизация),
день (симуляция спроса и продаж), вечер (отчёт).

Сейчас в репозитории находится **рабочий каркас с данными**: приложение запускается,
`/health` отвечает, SQLite-схема создаётся при старте, а демо-состояние
автоматически заполняется тремя сыгранными днями. Игровые экраны — следующие
задачи из [docs/TASKS.md](docs/TASKS.md).

## Стек

- Python 3.12, FastAPI, Jinja2 + HTMX
- SQLite, чистый SQL, без ORM
- Один CSS-файл, без npm и сборки фронтенда
- Render: free plan, native Python

## Локальный запуск

На этой машине удобнее работать через WSL: в Windows нет рабочего `python`,
а в Ubuntu доступен Python 3.12.

```bash
cd /mnt/q/Projects/__My/TestApps/Prilavok
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Открыть:

- <http://localhost:8000> — заглушка скелета
- <http://localhost:8000/health> — проверка живости

Альтернатива для Windows: установить Python 3.12 с python.org и выполнить
те же команды в PowerShell (`.venv\Scripts\activate`).

Демо-состояние создаётся автоматически при первом старте. Повторно запустить
сид вручную:

```bash
python -m app.seed_demo
```

Сид идемпотентен: если флаг `demo_seed` уже стоит, данные не перезаписываются.

## Quality gate

```bash
python scripts/gate.py
```

Скрипт запускает `ruff check .` и `pytest`, а при успехе печатает `GATE PASSED`.

## Деплой на Render

1. Запушить репозиторий на GitHub/GitLab.
2. В Render выбрать **New → Blueprint** и указать репозиторий.
3. Render прочитает `render.yaml`, соберёт и запустит приложение.
4. Health check: `/health`.

Бесплатный Render не даёт постоянный диск. SQLite-файл создаётся при старте
(T04) и будет автосидироваться демо-данными (T05); он живёт в файловой системе
инстанса и может исчезнуть при рестарте, деплое или засыпании сервиса.
Требование «состояние в БД, а не в памяти» выполняется в рамках жизни инстанса;
межрестартовая сохранность на free не гарантируется.

## Структура

```text
app/          FastAPI, шаблоны, статика
tests/        pytest
scripts/      gate.py
docs/         доска задач и выгрузки AI-сессий
```

## Документы

- [AGENTS.md](AGENTS.md) — роли и процесс
- [docs/TASKS.md](docs/TASKS.md) — доска задач
- [docs/ai/INDEX.md](docs/ai/INDEX.md) — индекс сессий
