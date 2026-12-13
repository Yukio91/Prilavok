PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', '1');

CREATE TABLE IF NOT EXISTS game (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    day INTEGER NOT NULL DEFAULT 1 CHECK (day >= 1),
    phase TEXT NOT NULL DEFAULT 'morning' CHECK (phase IN ('morning', 'evening')),
    cash INTEGER NOT NULL CHECK (cash >= 0),
    level INTEGER NOT NULL DEFAULT 1 CHECK (level BETWEEN 1 AND 3),
    auto_order_enabled INTEGER NOT NULL DEFAULT 0 CHECK (auto_order_enabled IN (0, 1)),
    auto_order_target_days REAL NOT NULL DEFAULT 2.0 CHECK (auto_order_target_days > 0),
    auto_promo_enabled INTEGER NOT NULL DEFAULT 0 CHECK (auto_promo_enabled IN (0, 1)),
    auto_promo_discount INTEGER NOT NULL DEFAULT 10
        CHECK (auto_promo_discount IN (5, 10, 15)),
    auto_promo_trigger_days REAL NOT NULL DEFAULT 3.0 CHECK (auto_promo_trigger_days > 0),
    auto_order_store_id INTEGER REFERENCES stores(id) ON DELETE SET NULL,
    auto_order_product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
    auto_promo_store_id INTEGER REFERENCES stores(id) ON DELETE SET NULL,
    auto_promo_product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
    auto_cash_reserve INTEGER NOT NULL DEFAULT 0 CHECK (auto_cash_reserve >= 0),
    goal_day INTEGER NOT NULL DEFAULT 26 CHECK (goal_day >= 1),
    goal_cash INTEGER NOT NULL DEFAULT 100000 CHECK (goal_cash >= 0),
    outcome TEXT NOT NULL DEFAULT 'active'
        CHECK (outcome IN ('active', 'won', 'lost')),
    outcome_day INTEGER CHECK (outcome_day IS NULL OR outcome_day >= 1),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('stall', 'shop', 'point')),
    traffic REAL NOT NULL CHECK (traffic > 0),
    rent_per_day INTEGER NOT NULL CHECK (rent_per_day >= 0),
    opened_day INTEGER NOT NULL CHECK (opened_day >= 1),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'шт',
    cost INTEGER NOT NULL CHECK (cost >= 0),
    ref_price INTEGER NOT NULL CHECK (ref_price > 0),
    base_demand REAL NOT NULL CHECK (base_demand >= 0),
    elasticity REAL NOT NULL DEFAULT 1.5 CHECK (elasticity > 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    price INTEGER NOT NULL CHECK (price > 0),
    promo_discount INTEGER NOT NULL DEFAULT 0 CHECK (promo_discount IN (0, 5, 10, 15)),
    promo_source TEXT CHECK (promo_source IN ('manual', 'auto') OR promo_source IS NULL),
    stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    CHECK (
        (promo_discount = 0 AND promo_source IS NULL)
        OR (promo_discount > 0 AND promo_source IS NOT NULL)
    ),
    UNIQUE (store_id, product_id)
);

CREATE TABLE IF NOT EXISTS days (
    day INTEGER PRIMARY KEY CHECK (day >= 1),
    season_factor REAL NOT NULL CHECK (season_factor > 0),
    season_label TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    start_cash INTEGER NOT NULL DEFAULT 0 CHECK (start_cash >= 0),
    purchases_cost INTEGER NOT NULL DEFAULT 0 CHECK (purchases_cost >= 0),
    revenue INTEGER NOT NULL DEFAULT 0 CHECK (revenue >= 0),
    cogs INTEGER NOT NULL DEFAULT 0 CHECK (cogs >= 0),
    rent INTEGER NOT NULL DEFAULT 0 CHECK (rent >= 0),
    gross_profit INTEGER NOT NULL DEFAULT 0,
    net_profit INTEGER NOT NULL DEFAULT 0,
    forecast_units INTEGER NOT NULL DEFAULT 0 CHECK (forecast_units >= 0),
    demand_units INTEGER NOT NULL DEFAULT 0 CHECK (demand_units >= 0),
    sold_units INTEGER NOT NULL DEFAULT 0 CHECK (sold_units >= 0),
    lost_units INTEGER NOT NULL DEFAULT 0 CHECK (lost_units >= 0),
    lost_revenue INTEGER NOT NULL DEFAULT 0 CHECK (lost_revenue >= 0),
    end_cash INTEGER NOT NULL DEFAULT 0 CHECK (end_cash >= 0),
    closed_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS one_open_day ON days(status) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL REFERENCES days(day),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_cost INTEGER NOT NULL CHECK (unit_cost >= 0),
    total_cost INTEGER NOT NULL CHECK (total_cost >= 0),
    source TEXT NOT NULL CHECK (source IN ('manual', 'auto', 'starter')),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS store_investments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL REFERENCES days(day),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    level INTEGER NOT NULL CHECK (level IN (2, 3)),
    amount INTEGER NOT NULL CHECK (amount > 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS daily_events (
    day INTEGER PRIMARY KEY REFERENCES days(day),
    code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'resolved')),
    choice TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS event_fees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL REFERENCES days(day),
    code TEXT NOT NULL,
    choice TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS live_demand (
    day INTEGER NOT NULL REFERENCES days(day),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    forecast_units INTEGER NOT NULL CHECK (forecast_units >= 0),
    demand_units INTEGER NOT NULL CHECK (demand_units >= 0),
    PRIMARY KEY (day, store_id, product_id)
);

CREATE TABLE IF NOT EXISTS live_sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL REFERENCES days(day),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    status TEXT NOT NULL CHECK (status IN ('sold', 'lost')),
    price INTEGER NOT NULL CHECK (price >= 0),
    revenue INTEGER NOT NULL DEFAULT 0 CHECK (revenue >= 0),
    lost_revenue INTEGER NOT NULL DEFAULT 0 CHECK (lost_revenue >= 0),
    auto_order_qty INTEGER NOT NULL DEFAULT 0 CHECK (auto_order_qty >= 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL REFERENCES days(day),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    price INTEGER NOT NULL CHECK (price > 0),
    forecast_units INTEGER NOT NULL CHECK (forecast_units >= 0),
    demand_units INTEGER NOT NULL CHECK (demand_units >= 0),
    sold_units INTEGER NOT NULL CHECK (sold_units >= 0),
    lost_units INTEGER NOT NULL CHECK (lost_units >= 0),
    revenue INTEGER NOT NULL CHECK (revenue >= 0),
    cogs INTEGER NOT NULL CHECK (cogs >= 0),
    gross_profit INTEGER NOT NULL,
    UNIQUE (day, store_id, product_id)
);

CREATE TABLE IF NOT EXISTS owner_withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL REFERENCES days(day),
    amount INTEGER NOT NULL CHECK (amount > 0),
    cash_before INTEGER NOT NULL CHECK (cash_before >= 0),
    cash_after INTEGER NOT NULL CHECK (cash_after >= 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS weights (
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    factor TEXT NOT NULL CHECK (factor IN ('price', 'season', 'promo', 'availability')),
    value REAL NOT NULL CHECK (value BETWEEN 0.2 AND 2.0),
    updated_day INTEGER NOT NULL CHECK (updated_day >= 1),
    PRIMARY KEY (product_id, factor)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day INTEGER NOT NULL CHECK (day >= 1),
    store_id INTEGER REFERENCES stores(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    product_id INTEGER REFERENCES products(id),
    factor TEXT,
    old_value REAL,
    new_value REAL,
    amount INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_sales_day ON sales(day);
CREATE INDEX IF NOT EXISTS idx_sales_store ON sales(store_id);
CREATE INDEX IF NOT EXISTS idx_sales_product ON sales(product_id);
CREATE INDEX IF NOT EXISTS idx_purchases_day ON purchases(day);
CREATE INDEX IF NOT EXISTS idx_purchases_store ON purchases(store_id);
CREATE INDEX IF NOT EXISTS idx_purchases_product ON purchases(product_id);
CREATE INDEX IF NOT EXISTS idx_store_investments_day ON store_investments(day);
CREATE INDEX IF NOT EXISTS idx_event_fees_day ON event_fees(day);
CREATE INDEX IF NOT EXISTS idx_live_sales_day ON live_sales(day);
CREATE INDEX IF NOT EXISTS idx_owner_withdrawals_day ON owner_withdrawals(day);
CREATE INDEX IF NOT EXISTS idx_listings_product ON listings(product_id);
CREATE INDEX IF NOT EXISTS idx_events_day ON events(day DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS idx_events_product ON events(product_id);
CREATE INDEX IF NOT EXISTS idx_events_store ON events(store_id);
