"""Export and import the whole game state as one JSON document."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path

STATE_FORMAT = "prilavok-state-v1"
MAX_IMPORT_BYTES = 10 * 1024 * 1024

# Parent tables first so foreign keys hold while importing in order.
TABLE_ORDER = (
    "meta",
    "stores",
    "products",
    "days",
    "game",
    "listings",
    "purchases",
    "store_investments",
    "event_fees",
    "daily_events",
    "live_demand",
    "live_sales",
    "sales",
    "owner_withdrawals",
    "weights",
    "events",
)

ID_TABLES = (
    "stores",
    "products",
    "listings",
    "purchases",
    "store_investments",
    "event_fees",
    "live_sales",
    "sales",
    "owner_withdrawals",
    "events",
)


class StateTransferError(RuntimeError):
    """Base class for state export/import failures."""


class StateTransferInputError(StateTransferError):
    """The uploaded document is not a valid prilavok state export."""


class StateTransferStateError(StateTransferError):
    """The current database cannot be exported or replaced."""


@dataclass(frozen=True)
class ImportResult:
    """Summary of one successful import."""

    day: int
    cash: int
    level: int
    tables: int
    rows: int


def export_state(db_path: str | Path | None = None) -> dict[str, object]:
    """Read every game table into one JSON-ready document."""
    path = resolve_db_path(db_path)
    with connection(path) as conn:
        return export_state_locked(conn)


def export_state_locked(conn: sqlite3.Connection) -> dict[str, object]:
    """Export inside an existing connection."""
    tables: dict[str, list[dict[str, object]]] = {}
    for table in TABLE_ORDER:
        rows = fetch_all(conn, f"SELECT * FROM {table}")
        tables[table] = [dict(row) for row in rows]
    version_row = fetch_one(
        conn, "SELECT value FROM meta WHERE key = 'schema_version'"
    )
    return {
        "format": STATE_FORMAT,
        "schema_version": (
            str(version_row["value"]) if version_row is not None else None
        ),
        "tables": tables,
    }


def import_state(
    db_path: str | Path | None,
    *,
    raw: bytes,
) -> ImportResult:
    """Replace the whole game state from an exported JSON document.

    Validation happens before any write, and the replacement itself runs
    in one immediate transaction: an invalid document or a broken foreign
    key leaves the current party untouched.
    """
    tables = _parse_document(raw)
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        columns = {
            table: [
                str(row["name"])
                for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            ]
            for table in TABLE_ORDER
        }
        _validate_rows(tables, columns)

        for table in reversed(TABLE_ORDER):
            conn.execute(f"DELETE FROM {table}")
        total_rows = 0
        try:
            for table in TABLE_ORDER:
                _insert_rows(conn, table, tables[table], columns[table])
                total_rows += len(tables[table])
        except sqlite3.IntegrityError as exc:
            raise StateTransferInputError(
                "Файл не импортирован: данные нарушают ограничения игры "
                "(связи, диапазоны или уникальность)."
            ) from exc

        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise StateTransferInputError(
                "Файл не импортирован: нарушены связи между таблицами."
            )
        game = fetch_one(conn, "SELECT day, cash, level FROM game WHERE id = 1")
        if game is None:
            raise StateTransferInputError(
                "Файл не импортирован: в нём нет сохранённой игры."
            )
        try:
            day = int(game["day"])
            cash = int(game["cash"])
            level = int(game["level"])
        except (TypeError, ValueError) as exc:
            raise StateTransferInputError(
                "Файл не импортирован: в строке игры некорректные значения."
            ) from exc
        _reset_sequences(conn)
        conn.execute(
            """
            INSERT INTO events (day, kind, title, detail)
            VALUES (?, 'system', 'Состояние импортировано',
                    'Игра заменена загруженным JSON-состоянием.')
            """,
            (day,),
        )
        return ImportResult(
            day=day,
            cash=cash,
            level=level,
            tables=len(TABLE_ORDER),
            rows=total_rows,
        )


def _parse_document(raw: bytes) -> dict[str, list[dict[str, object]]]:
    if len(raw) > MAX_IMPORT_BYTES:
        raise StateTransferInputError(
            "Файл слишком большой: максимум 10 МБ."
        )
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateTransferInputError(
            "Не удалось прочитать файл: нужен JSON, экспортированный из игры."
        ) from exc
    if not isinstance(document, dict):
        raise StateTransferInputError("Неверный формат файла состояния.")
    if document.get("format") != STATE_FORMAT:
        raise StateTransferInputError(
            "Неверный формат файла: ожидался экспорт «Прилавка» "
            f"({STATE_FORMAT})."
        )
    tables = document.get("tables")
    if not isinstance(tables, dict):
        raise StateTransferInputError("В файле нет таблицы состояния.")
    unknown = set(tables) - set(TABLE_ORDER)
    if unknown:
        raise StateTransferInputError(
            f"В файле есть неизвестные таблицы: {', '.join(sorted(unknown))}."
        )
    parsed: dict[str, list[dict[str, object]]] = {}
    missing = [table for table in TABLE_ORDER if table not in tables]
    if missing:
        raise StateTransferInputError(
            "В файле нет таблиц состояния: "
            f"{', '.join(missing)}. Скачайте полный экспорт игры заново."
        )
    for table in TABLE_ORDER:
        rows = tables.get(table, [])
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) for row in rows
        ):
            raise StateTransferInputError(
                f"Таблица {table} повреждена в файле состояния."
            )
        parsed[table] = rows
    return parsed


def _validate_rows(
    tables: dict[str, list[dict[str, object]]],
    columns: dict[str, list[str]],
) -> None:
    for table, rows in tables.items():
        allowed = set(columns[table])
        for row in rows:
            unknown = set(row) - allowed
            if unknown:
                raise StateTransferInputError(
                    f"В таблице {table} есть неизвестные колонки: "
                    f"{', '.join(sorted(unknown))}."
                )
            for value in row.values():
                if not isinstance(value, str | int | float | bool | type(None)):
                    raise StateTransferInputError(
                        f"В таблице {table} есть значение неподходящего типа."
                    )
    if not tables.get("game"):
        raise StateTransferInputError(
            "Файл не импортирован: в нём нет сохранённой игры."
        )


def _insert_rows(
    conn: sqlite3.Connection,
    table: str,
    rows: list[dict[str, object]],
    table_columns: list[str],
) -> None:
    for row in rows:
        keys = [name for name in table_columns if name in row]
        if not keys:
            conn.execute(f"INSERT INTO {table} DEFAULT VALUES")
            continue
        placeholders = ", ".join("?" for _ in keys)
        conn.execute(
            f"INSERT INTO {table} ({', '.join(keys)}) VALUES ({placeholders})",
            [row[name] for name in keys],
        )


def _reset_sequences(conn: sqlite3.Connection) -> None:
    """Restart AUTOINCREMENT counters at the imported maximum ids."""
    conn.execute(
        "DELETE FROM sqlite_sequence WHERE name IN "
        f"({', '.join('?' for _ in ID_TABLES)})",
        ID_TABLES,
    )
    for table in ID_TABLES:
        row = fetch_one(conn, f"SELECT COALESCE(MAX(id), 0) AS n FROM {table}")
        maximum = 0 if row is None else int(row["n"])
        if maximum > 0:
            conn.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                (table, maximum),
            )
