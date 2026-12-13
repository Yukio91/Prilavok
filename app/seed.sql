-- Static new-game base: one stall, eight SKUs, starting prices and neutral weights.
-- The fresh day-one party is built by app/seed_demo.py without a sales prologue.

INSERT INTO game (id, day, phase, cash, level)
VALUES (1, 1, 'morning', 20000, 1);

INSERT INTO stores (name, kind, traffic, rent_per_day, opened_day)
VALUES ('Ларёк на Садовой', 'stall', 1.0, 150, 1);

INSERT INTO products (sku, name, category, unit, cost, ref_price, base_demand, elasticity)
VALUES
    ('BREAD', 'Хлеб «Кирпичик»', 'Продукты', 'шт', 28, 45, 18, 1.3),
    ('MILK', 'Молоко 1 л', 'Продукты', 'шт', 45, 70, 14, 1.5),
    ('EGGS', 'Яйца 10 шт', 'Продукты', 'упак', 70, 109, 9, 1.4),
    ('COFFEE', 'Кофе в зёрнах 250 г', 'Напитки', 'упак', 260, 399, 4, 1.8),
    ('TEA', 'Чай чёрный 25 пак.', 'Напитки', 'упак', 110, 169, 5, 1.6),
    ('WATER', 'Вода 0,5 л', 'Напитки', 'шт', 18, 35, 22, 1.2),
    ('CHOC', 'Шоколад молочный', 'Снеки', 'шт', 55, 89, 8, 1.7),
    ('NAPKIN', 'Салфетки бумажные', 'Бытовое', 'упак', 30, 59, 6, 1.3);

INSERT INTO listings (store_id, product_id, price, promo_discount, promo_source, stock_qty)
SELECT
    s.id,
    p.id,
    CASE p.sku
        WHEN 'BREAD' THEN 42
        WHEN 'MILK' THEN 75
        WHEN 'EGGS' THEN 109
        WHEN 'COFFEE' THEN 419
        WHEN 'TEA' THEN 165
        WHEN 'WATER' THEN 35
        WHEN 'CHOC' THEN 89
        WHEN 'NAPKIN' THEN 59
        ELSE p.ref_price
    END,
    0,
    NULL,
    0
FROM stores AS s
CROSS JOIN products AS p;

INSERT INTO weights (product_id, factor, value, updated_day)
SELECT id, 'price', 1.0, 1 FROM products;

INSERT INTO weights (product_id, factor, value, updated_day)
SELECT id, 'season', 1.0, 1 FROM products;

INSERT INTO weights (product_id, factor, value, updated_day)
SELECT id, 'promo', 1.0, 1 FROM products;

INSERT INTO weights (product_id, factor, value, updated_day)
SELECT id, 'availability', 1.0, 1 FROM products;
