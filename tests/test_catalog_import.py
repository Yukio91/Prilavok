"""CSV catalog import: validation, atomicity, listings, and initial weights."""

import re
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connection, fetch_all, fetch_one
from app.main import create_app
from app.seed_demo import ensure_demo_seed
from app.services.catalog_import import (
    CatalogImportInputError,
    CatalogImportStateError,
    import_catalog_csv,
    load_catalog,
    parse_catalog_csv,
)
from app.services.day import close_day
from app.services.management import load_management

NEW_PRODUCT_CSV = (
    "Артикул;Название;Категория;Единица;Себестоимость;Опорная цена;"
    "Базовый спрос;Эластичность;Цена\n"
    "GREEN_TEA;Чай зелёный 25 пак.;Напитки;упак;95;149;5;1,4;145\n"
).encode()


@pytest.fixture
def demo_db(tmp_path: Path) -> Path:
    path = tmp_path / "catalog.db"
    ensure_demo_seed(path)
    return path


def _snapshot(db_path: Path) -> tuple[int, int, int, int]:
    with connection(db_path) as conn:
        return (
            int(fetch_one(conn, "SELECT COUNT(*) AS n FROM products")["n"]),
            int(fetch_one(conn, "SELECT COUNT(*) AS n FROM listings")["n"]),
            int(fetch_one(conn, "SELECT COUNT(*) AS n FROM weights")["n"]),
            int(fetch_one(conn, "SELECT COUNT(*) AS n FROM events")["n"]),
        )


def test_parse_supports_semicolons_russian_headers_and_decimal_commas() -> None:
    rows = parse_catalog_csv(NEW_PRODUCT_CSV)

    assert len(rows) == 1
    assert rows[0].sku == "GREEN_TEA"
    assert rows[0].name == "Чай зелёный 25 пак."
    assert rows[0].elasticity == 1.4


def test_import_creates_product_listings_and_category_average_weights(
    demo_db: Path,
) -> None:
    result = import_catalog_csv(demo_db, raw=NEW_PRODUCT_CSV)

    assert result.imported == 1
    assert result.updated == 0
    assert result.listings_added == 1
    assert result.imported_skus == ("GREEN_TEA",)

    with connection(demo_db) as conn:
        product = fetch_one(
            conn,
            "SELECT * FROM products WHERE sku = 'GREEN_TEA'",
        )
        assert product is not None
        weights = {
            str(row["factor"]): float(row["value"])
            for row in fetch_all(
                conn,
                "SELECT factor, value FROM weights WHERE product_id = ?",
                (product["id"],),
            )
        }
        listing = fetch_one(
            conn,
            "SELECT * FROM listings WHERE product_id = ?",
            (product["id"],),
        )
        event = fetch_one(
            conn,
            "SELECT * FROM events WHERE kind = 'catalog'",
        )
    assert weights == {
        "price": 0.996,
        "season": 0.998,
        "promo": 1.0,
        "availability": 0.975,
    }
    assert listing is not None
    assert (listing["price"], listing["stock_qty"]) == (145, 0)
    assert event is not None
    assert "Импорт каталога: +1, обновлено 0" in event["title"]

    catalog = load_catalog(demo_db, query="зелёный")
    assert [item.sku for item in catalog.products] == ["GREEN_TEA"]

    management = load_management(demo_db, query="GREEN_TEA")
    assert [row.sku for row in management.rows] == ["GREEN_TEA"]


def test_existing_sku_updates_catalog_but_preserves_shelf_and_weights(
    demo_db: Path,
) -> None:
    with connection(demo_db) as conn:
        before_listing = fetch_one(
            conn,
            """
            SELECT l.price, l.stock_qty
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku = 'BREAD'
            """,
        )
        before_weights = [
            dict(row)
            for row in fetch_all(
                conn,
                """
                SELECT w.factor, w.value, w.updated_day
                FROM weights AS w
                JOIN products AS p ON p.id = w.product_id
                WHERE p.sku = 'BREAD'
                ORDER BY w.factor
                """,
            )
        ]

    raw = (
        "sku,name,category,unit,cost,ref_price,base_demand,elasticity,price\n"
        "BREAD,Хлеб обновлённый,Продукты,шт,31,45,18,1.3,999\n"
    ).encode()
    result = import_catalog_csv(demo_db, raw=raw)

    assert result.imported == 0
    assert result.updated == 1
    assert result.listings_added == 0
    with connection(demo_db) as conn:
        product = fetch_one(conn, "SELECT * FROM products WHERE sku = 'BREAD'")
        listing = fetch_one(
            conn,
            """
            SELECT l.price, l.stock_qty
            FROM listings AS l
            JOIN products AS p ON p.id = l.product_id
            WHERE p.sku = 'BREAD'
            """,
        )
        after_weights = [
            dict(row)
            for row in fetch_all(
                conn,
                """
                SELECT w.factor, w.value, w.updated_day
                FROM weights AS w
                JOIN products AS p ON p.id = w.product_id
                WHERE p.sku = 'BREAD'
                ORDER BY w.factor
                """,
            )
        ]
    assert product is not None
    assert (product["name"], product["cost"]) == ("Хлеб обновлённый", 31)
    assert before_listing is not None and listing is not None
    assert (listing["price"], listing["stock_qty"]) == (
        before_listing["price"],
        before_listing["stock_qty"],
    )
    assert after_weights == before_weights


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        "sku,name\nX,Товар\n".encode(),
        (
            "sku,name,category,cost,ref_price,base_demand,elasticity,price\n"
            "NEW1,Товар,Категория,10,20,1,1.2,25\n"
            "NEW1,Дубль,Категория,10,20,1,1.2,25\n"
        ).encode(),
        (
            "sku,name,category,cost,ref_price,base_demand,elasticity,price\n"
            "NEW1,Товар,Категория,-1,20,1,1.2,25\n"
        ).encode(),
        (
            "sku,name,category,cost,ref_price,base_demand,elasticity,price\n"
            "NEW1,Товар,Категория,abc,20,1,1.2,25\n"
        ).encode(),
    ],
)
def test_invalid_csv_changes_nothing(demo_db: Path, raw: bytes) -> None:
    before = _snapshot(demo_db)

    with pytest.raises(CatalogImportInputError):
        import_catalog_csv(demo_db, raw=raw)

    assert _snapshot(demo_db) == before


def test_evening_import_is_rejected_without_changes(demo_db: Path) -> None:
    close_day(demo_db)
    before = _snapshot(demo_db)

    with pytest.raises(CatalogImportStateError, match="только утром"):
        import_catalog_csv(demo_db, raw=NEW_PRODUCT_CSV)

    assert _snapshot(demo_db) == before


def test_catalog_http_upload_and_missing_file(demo_db: Path) -> None:
    application = create_app(demo_db)
    with TestClient(application) as client:
        page = client.get("/catalog")
        missing = client.post("/catalog/import")
        uploaded = client.post(
            "/catalog/import",
            files={
                "file": (
                    "catalog.csv",
                    BytesIO(NEW_PRODUCT_CSV),
                    "text/csv",
                )
            },
        )

    assert page.status_code == 200
    assert "Каталог товаров" in page.text
    assert 'href="/catalog"' in page.text
    assert 'aria-current="page"' in page.text
    assert 'enctype="multipart/form-data"' in page.text
    categories_kpi = re.search(
        r'<span class="kpi-label">Категорий</span>\s*'
        r'<strong class="kpi-value">\d+</strong>',
        page.text,
    )
    assert categories_kpi is not None

    assert missing.status_code == 400
    assert "Выберите CSV-файл" in missing.text

    assert uploaded.status_code == 200
    assert "Импорт завершён" in uploaded.text
    assert "GREEN_TEA" in uploaded.text
    assert "Чай зелёный" in uploaded.text
