"""CSV catalog import and the catalog screen projection."""

from __future__ import annotations

import csv
import io
import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.db import connection, fetch_all, fetch_one, resolve_db_path
from app.services.dashboard import LEVEL_LABELS, PHASE_LABELS, LayoutState
from app.services.weights_init import insert_initial_weights

MAX_FILE_BYTES = 256_000
MAX_ROWS = 200
DEFAULT_UNIT = "шт"

HEADER_ALIASES = {
    "sku": "sku",
    "артикул": "sku",
    "код": "sku",
    "name": "name",
    "название": "name",
    "товар": "name",
    "наименование": "name",
    "category": "category",
    "категория": "category",
    "unit": "unit",
    "единица": "unit",
    "единица измерения": "unit",
    "ед": "unit",
    "cost": "cost",
    "себестоимость": "cost",
    "закупка": "cost",
    "закупочная цена": "cost",
    "ref_price": "ref_price",
    "refprice": "ref_price",
    "референсная цена": "ref_price",
    "опорная цена": "ref_price",
    "справочная цена": "ref_price",
    "base_demand": "base_demand",
    "basedemand": "base_demand",
    "базовый спрос": "base_demand",
    "спрос": "base_demand",
    "elasticity": "elasticity",
    "эластичность": "elasticity",
    "price": "price",
    "цена": "price",
    "цена полки": "price",
}
REQUIRED_COLUMNS = (
    "sku",
    "name",
    "category",
    "cost",
    "ref_price",
    "base_demand",
    "elasticity",
    "price",
)
COLUMN_TITLES = {
    "sku": "sku",
    "name": "name",
    "category": "category",
    "unit": "unit",
    "cost": "cost",
    "ref_price": "ref_price",
    "base_demand": "base_demand",
    "elasticity": "elasticity",
    "price": "price",
}


class CatalogImportError(RuntimeError):
    """Base class for catalog failures."""


class CatalogImportStateError(CatalogImportError):
    """The game is not in a state where the catalog can change."""


class CatalogImportInputError(CatalogImportError):
    """The uploaded CSV cannot be imported safely."""


@dataclass(frozen=True)
class CatalogRow:
    """One validated catalog row."""

    sku: str
    name: str
    category: str
    unit: str
    cost: int
    ref_price: int
    base_demand: float
    elasticity: float
    price: int


@dataclass(frozen=True)
class CatalogProductView:
    """One product as shown on the catalog screen."""

    id: int
    sku: str
    name: str
    category: str
    unit: str
    cost: int
    ref_price: int
    base_demand: float
    elasticity: float
    price_min: int | None
    price_max: int | None
    listings_count: int
    stores_label: str


@dataclass(frozen=True)
class CatalogTotals:
    """Headline counters for the catalog screen."""

    products: int
    categories: int
    listings: int


@dataclass(frozen=True)
class CatalogView:
    """Everything the catalog template renders."""

    shell: LayoutState
    products: tuple[CatalogProductView, ...]
    totals: CatalogTotals
    query: str
    can_import: bool


@dataclass(frozen=True)
class CatalogImportResult:
    """Summary of one successful catalog import."""

    imported: int
    updated: int
    listings_added: int
    event_id: int
    detail: str
    imported_skus: tuple[str, ...]
    updated_skus: tuple[str, ...]


def load_catalog(
    db_path: str | Path | None = None,
    *,
    query: str = "",
) -> CatalogView:
    """Read the active catalog without changing state."""
    path = resolve_db_path(db_path)
    normalized_query = query.strip()

    with connection(path) as conn:
        shell = _load_shell(conn)
        rows = fetch_all(
            conn,
            """
            SELECT
                p.id, p.sku, p.name, p.category, p.unit, p.cost, p.ref_price,
                p.base_demand, p.elasticity,
                MIN(l.price) AS price_min,
                MAX(l.price) AS price_max,
                COUNT(l.id) AS listings_count,
                GROUP_CONCAT(s.name, ' · ') AS stores_label
            FROM products AS p
            LEFT JOIN listings AS l ON l.product_id = p.id
            LEFT JOIN stores AS s ON s.id = l.store_id AND s.is_active = 1
            WHERE p.is_active = 1
            GROUP BY p.id
            ORDER BY p.category, p.name, p.sku
            """,
        )

    products = tuple(
        CatalogProductView(
            id=int(row["id"]),
            sku=str(row["sku"]),
            name=str(row["name"]),
            category=str(row["category"]),
            unit=str(row["unit"]),
            cost=int(row["cost"]),
            ref_price=int(row["ref_price"]),
            base_demand=float(row["base_demand"]),
            elasticity=float(row["elasticity"]),
            price_min=None if row["price_min"] is None else int(row["price_min"]),
            price_max=None if row["price_max"] is None else int(row["price_max"]),
            listings_count=int(row["listings_count"]),
            stores_label=str(row["stores_label"] or "—"),
        )
        for row in rows
    )
    if normalized_query:
        needle = normalized_query.casefold()
        products = tuple(
            product
            for product in products
            if needle
            in f"{product.name} {product.sku} {product.category}".casefold()
        )

    return CatalogView(
        shell=shell,
        products=products,
        totals=CatalogTotals(
            products=len(products),
            categories=len({product.category for product in products}),
            listings=sum(product.listings_count for product in products),
        ),
        query=normalized_query,
        can_import=shell.phase == "morning" and shell.outcome == "active",
    )


def import_catalog_csv(
    db_path: str | Path | None = None,
    *,
    raw: bytes,
) -> CatalogImportResult:
    """Validate and import a CSV catalog in one morning transaction."""
    rows = parse_catalog_csv(raw)
    path = resolve_db_path(db_path)

    with connection(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
        if game is None:
            raise CatalogImportStateError("game row is missing")
        if str(game["outcome"]) != "active":
            raise CatalogImportStateError(
                "Партия завершена. Начните новую партию, чтобы менять каталог."
            )
        if str(game["phase"]) != "morning":
            raise CatalogImportStateError(
                "Каталог можно менять только утром, до расчёта дня."
            )

        day = int(game["day"])
        stores = fetch_all(
            conn,
            "SELECT id FROM stores WHERE is_active = 1 ORDER BY id",
        )
        if not stores:
            raise CatalogImportStateError("no active stores")

        imported_skus: list[str] = []
        updated_skus: list[str] = []
        listings_added = 0

        for row in rows:
            existing = fetch_one(
                conn,
                "SELECT id FROM products WHERE sku = ?",
                (row.sku,),
            )
            if existing is None:
                cursor = conn.execute(
                    """
                    INSERT INTO products
                        (sku, name, category, unit, cost, ref_price,
                         base_demand, elasticity, is_active)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        row.sku,
                        row.name,
                        row.category,
                        row.unit,
                        row.cost,
                        row.ref_price,
                        row.base_demand,
                        row.elasticity,
                    ),
                )
                product_id = int(cursor.lastrowid)
                insert_initial_weights(conn, product_id, row.category, day)
                imported_skus.append(row.sku)
            else:
                product_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE products
                    SET name = ?, category = ?, unit = ?, cost = ?,
                        ref_price = ?, base_demand = ?, elasticity = ?,
                        is_active = 1
                    WHERE id = ?
                    """,
                    (
                        row.name,
                        row.category,
                        row.unit,
                        row.cost,
                        row.ref_price,
                        row.base_demand,
                        row.elasticity,
                        product_id,
                    ),
                )
                updated_skus.append(row.sku)

            for store in stores:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO listings
                        (store_id, product_id, price, promo_discount,
                         promo_source, stock_qty)
                    VALUES (?, ?, ?, 0, NULL, 0)
                    """,
                    (int(store["id"]), product_id, row.price),
                )
                listings_added += cursor.rowcount

        detail = _import_detail(rows, imported_skus, updated_skus, listings_added)
        cursor = conn.execute(
            """
            INSERT INTO events (day, kind, title, detail)
            VALUES (?, 'catalog', ?, ?)
            """,
            (
                day,
                f"Импорт каталога: +{len(imported_skus)}, обновлено {len(updated_skus)}",
                detail,
            ),
        )
        return CatalogImportResult(
            imported=len(imported_skus),
            updated=len(updated_skus),
            listings_added=listings_added,
            event_id=int(cursor.lastrowid),
            detail=detail,
            imported_skus=tuple(imported_skus),
            updated_skus=tuple(updated_skus),
        )


def parse_catalog_csv(raw: bytes) -> tuple[CatalogRow, ...]:
    """Parse and validate the whole CSV before any database writes."""
    if not raw:
        raise CatalogImportInputError("Файл каталога пустой. Загрузите CSV с товарами.")
    if len(raw) > MAX_FILE_BYTES:
        raise CatalogImportInputError(
            f"Файл слишком большой: максимум {MAX_FILE_BYTES // 1000} КБ."
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CatalogImportInputError(
            "Файл должен быть CSV в кодировке UTF-8."
        ) from exc
    if not text.strip():
        raise CatalogImportInputError("Файл каталога пустой. Загрузите CSV с товарами.")

    first_line = next(
        (line for line in text.splitlines() if line.strip()),
        "",
    )
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if reader.fieldnames is None:
        raise CatalogImportInputError("В CSV нет строки заголовков.")

    column_map: dict[str, str] = {}
    for fieldname in reader.fieldnames:
        if fieldname is None:
            continue
        normalized = fieldname.strip().strip("\ufeff").casefold()
        canonical = HEADER_ALIASES.get(normalized)
        if canonical is not None and canonical not in column_map:
            column_map[canonical] = fieldname
    missing = [name for name in REQUIRED_COLUMNS if name not in column_map]
    if missing:
        titles = ", ".join(COLUMN_TITLES[name] for name in missing)
        raise CatalogImportInputError(
            f"В CSV не хватает колонок: {titles}. Нужны sku, name, category, "
            "cost, ref_price, base_demand, elasticity, price."
        )

    rows: list[CatalogRow] = []
    seen_skus: dict[str, int] = {}
    data_row_number = 0
    for raw_row in reader:
        values = [
            (value or "").strip()
            for value in raw_row.values()
            if value is not None
        ]
        if not any(values):
            continue
        data_row_number += 1
        if data_row_number > MAX_ROWS:
            raise CatalogImportInputError(
                f"В каталоге больше {MAX_ROWS} строк. Разделите импорт на части."
            )
        line_number = data_row_number + 1
        row = _parse_row(raw_row, column_map, line_number)
        key = row.sku.casefold()
        if key in seen_skus:
            raise CatalogImportInputError(
                f"Строка {line_number}: SKU «{row.sku}» повторяется "
                f"(уже был в строке {seen_skus[key]})."
            )
        seen_skus[key] = line_number
        rows.append(row)

    if not rows:
        raise CatalogImportInputError("В CSV нет ни одной строки товара.")
    return tuple(rows)


def _parse_row(
    raw_row: dict,
    column_map: dict[str, str],
    line_number: int,
) -> CatalogRow:
    def value(column: str) -> str:
        fieldname = column_map.get(column)
        if fieldname is None:
            return ""
        return str(raw_row.get(fieldname) or "").strip()

    sku = _text(value("sku"), "sku", line_number, max_length=32)
    name = _text(value("name"), "name", line_number, max_length=120)
    category = _text(value("category"), "category", line_number, max_length=80)
    unit = value("unit") or DEFAULT_UNIT
    if len(unit) > 20:
        raise CatalogImportInputError(
            f"Строка {line_number}: единица измерения длиннее 20 символов."
        )
    cost = _int_value(value("cost"), "cost", line_number)
    ref_price = _int_value(value("ref_price"), "ref_price", line_number)
    price = _int_value(value("price"), "price", line_number)
    base_demand = _float_value(value("base_demand"), "base_demand", line_number)
    elasticity = _float_value(value("elasticity"), "elasticity", line_number)
    if cost < 0:
        raise CatalogImportInputError(
            f"Строка {line_number}: cost не может быть отрицательным."
        )
    if ref_price <= 0:
        raise CatalogImportInputError(
            f"Строка {line_number}: ref_price должен быть больше нуля."
        )
    if price <= 0:
        raise CatalogImportInputError(
            f"Строка {line_number}: price должен быть больше нуля."
        )
    if base_demand < 0:
        raise CatalogImportInputError(
            f"Строка {line_number}: base_demand не может быть отрицательным."
        )
    if elasticity <= 0:
        raise CatalogImportInputError(
            f"Строка {line_number}: elasticity должен быть больше нуля."
        )
    return CatalogRow(
        sku=sku,
        name=name,
        category=category,
        unit=unit,
        cost=cost,
        ref_price=ref_price,
        base_demand=base_demand,
        elasticity=elasticity,
        price=price,
    )


def _text(value: str, column: str, line_number: int, *, max_length: int) -> str:
    if not value:
        raise CatalogImportInputError(
            f"Строка {line_number}: колонка {COLUMN_TITLES[column]} пустая."
        )
    if len(value) > max_length:
        raise CatalogImportInputError(
            f"Строка {line_number}: колонка {COLUMN_TITLES[column]} "
            f"длиннее {max_length} символов."
        )
    return value


def _float_value(value: str, column: str, line_number: int) -> float:
    normalized = value.replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        number = float(normalized)
    except ValueError as exc:
        raise CatalogImportInputError(
            f"Строка {line_number}: колонка {COLUMN_TITLES[column]} "
            "должна быть числом."
        ) from exc
    if not math.isfinite(number):
        raise CatalogImportInputError(
            f"Строка {line_number}: колонка {COLUMN_TITLES[column]} "
            "должна быть конечным числом."
        )
    return number


def _int_value(value: str, column: str, line_number: int) -> int:
    number = _float_value(value, column, line_number)
    if not number.is_integer():
        raise CatalogImportInputError(
            f"Строка {line_number}: колонка {COLUMN_TITLES[column]} "
            "должна быть целым числом."
        )
    return int(number)


def _import_detail(
    rows: tuple[CatalogRow, ...],
    imported_skus: list[str],
    updated_skus: list[str],
    listings_added: int,
) -> str:
    names = {row.sku: row.name for row in rows}
    parts: list[str] = []
    if imported_skus:
        preview = ", ".join(
            f"«{names[sku]}» ({sku})" for sku in imported_skus[:12]
        )
        suffix = (
            f" и ещё {len(imported_skus) - 12}" if len(imported_skus) > 12 else ""
        )
        parts.append(f"Новые товары: {preview}{suffix}.")
    if updated_skus:
        preview = ", ".join(updated_skus[:12])
        suffix = f" и ещё {len(updated_skus) - 12}" if len(updated_skus) > 12 else ""
        parts.append(f"Обновлены SKU: {preview}{suffix}.")
    parts.append(
        f"Добавлено полок: {listings_added}. Новые веса инициализированы "
        "средним по категории."
    )
    return " ".join(parts)


def _load_shell(conn: sqlite3.Connection) -> LayoutState:
    game = fetch_one(conn, "SELECT * FROM game WHERE id = 1")
    if game is None:
        raise CatalogImportStateError("game row is missing")

    day = int(game["day"])
    day_row = fetch_one(conn, "SELECT * FROM days WHERE day = ?", (day,))
    if day_row is None:
        raise CatalogImportStateError(f"day {day} is missing")

    stores = fetch_all(
        conn,
        "SELECT name FROM stores WHERE is_active = 1 ORDER BY id",
    )
    phase = str(game["phase"])
    return LayoutState(
        day=day,
        phase=phase,
        phase_label=PHASE_LABELS.get(phase, phase),
        cash=int(game["cash"]),
        level=int(game["level"]),
        level_label=LEVEL_LABELS[int(game["level"])],
        store_names=tuple(str(row["name"]) for row in stores),
        season_label=str(day_row["season_label"]),
        outcome=str(game["outcome"]),
        outcome_day=game["outcome_day"],
        goal_day=int(game["goal_day"]),
        goal_cash=int(game["goal_cash"]),
    )
