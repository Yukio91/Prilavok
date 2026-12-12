# Prilavok

**«Прилавок»** — игра-симулятор «от ларька до торговой сети».
Один день — один цикл: утро (закупка, цены, промо, автоматизация),
день (симуляция спроса и продаж), вечер (отчёт).

Сейчас в репозитории находится **рабочий скелет**: приложение запускается,
`/health` отвечает, подготовлены Render Blueprint, quality gate и процессные документы.
Игровая логика и экраны — следующие задачи из [docs/TASKS.md](docs/TASKS.md).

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

Бесплатный Render не даёт постоянный диск. Когда появится SQLite (T04–T05),
файл будет жить в файловой системе инстанса и может исчезнуть при рестарте,
деплое или засыпании сервиса. Игра будет автосидировать демо-данные при
холодном старте. Требование «состояние в БД, а не в памяти» будет выполнено
в рамках жизни инстанса; межрестартовая сохранность на free не гарантируется.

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
