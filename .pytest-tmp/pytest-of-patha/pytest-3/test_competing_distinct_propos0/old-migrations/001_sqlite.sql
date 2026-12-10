CREATE TABLE shops (
    shop_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    latitude NUMERIC,
    longitude NUMERIC,
    size_tier TEXT NOT NULL DEFAULT 'medium',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE canonical_products (
    canonical_product_id INTEGER PRIMARY KEY,
    standard_name TEXT NOT NULL,
    brand TEXT NOT NULL,
    variant TEXT NOT NULL,
    package_size NUMERIC NOT NULL CHECK (package_size > 0),
    package_unit TEXT NOT NULL,
    category TEXT NOT NULL,
    base_unit TEXT NOT NULL
);

CREATE TABLE product_aliases (
    alias_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    canonical_product_id INTEGER NOT NULL REFERENCES canonical_products(canonical_product_id),
    alias_text TEXT NOT NULL,
    normalized_alias TEXT NOT NULL,
    is_confirmed INTEGER NOT NULL DEFAULT 0,
    UNIQUE (shop_id, normalized_alias)
);

CREATE TABLE shop_products (
    shop_product_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    canonical_product_id INTEGER NOT NULL REFERENCES canonical_products(canonical_product_id),
    source_sku TEXT,
    raw_name TEXT NOT NULL,
    unit TEXT NOT NULL,
    barcode TEXT,
    lead_time_days INTEGER NOT NULL CHECK (lead_time_days >= 0),
    reorder_point NUMERIC NOT NULL CHECK (reorder_point >= 0),
    selling_price NUMERIC NOT NULL CHECK (selling_price >= 0),
    procurement_cost NUMERIC NOT NULL CHECK (procurement_cost >= 0),
    UNIQUE (shop_id, source_sku),
    UNIQUE (shop_id, canonical_product_id),
    UNIQUE (shop_id, shop_product_id),
    UNIQUE (shop_id, barcode)
);

CREATE TABLE inventory (
    shop_product_id INTEGER PRIMARY KEY REFERENCES shop_products(shop_product_id),
    current_stock NUMERIC NOT NULL CHECK (current_stock >= 0),
    reserved_stock NUMERIC NOT NULL CHECK (
        reserved_stock >= 0 AND reserved_stock <= current_stock
    ),
    outstanding_backorders NUMERIC NOT NULL DEFAULT 0 CHECK (outstanding_backorders >= 0),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE inventory_movements (
    movement_id INTEGER PRIMARY KEY,
    shop_product_id INTEGER NOT NULL REFERENCES shop_products(shop_product_id),
    movement_type TEXT NOT NULL CHECK (movement_type IN (
        'initial_stock', 'purchase_received', 'sale', 'adjustment',
        'reservation', 'reservation_release', 'waste'
    )),
    quantity_delta NUMERIC NOT NULL DEFAULT 0,
    reserved_delta NUMERIC NOT NULL DEFAULT 0,
    idempotency_key TEXT,
    request_hash TEXT,
    note TEXT,
    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (quantity_delta != 0 OR reserved_delta != 0),
    UNIQUE (shop_product_id, idempotency_key)
);

CREATE TABLE incoming_purchases (
    purchase_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    shop_product_id INTEGER NOT NULL,
    order_number TEXT,
    quantity_ordered NUMERIC NOT NULL CHECK (quantity_ordered > 0),
    quantity_received NUMERIC NOT NULL DEFAULT 0 CHECK (
        quantity_received >= 0 AND quantity_received <= quantity_ordered
    ),
    ordered_at TEXT NOT NULL,
    expected_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'confirmed', 'received', 'cancelled')),
    invoice_number TEXT,
    FOREIGN KEY (shop_id, shop_product_id)
        REFERENCES shop_products(shop_id, shop_product_id),
    UNIQUE (shop_id, order_number)
);

CREATE TABLE historical_sales (
    sale_id INTEGER PRIMARY KEY,
    shop_product_id INTEGER NOT NULL REFERENCES shop_products(shop_product_id),
    sale_date TEXT NOT NULL,
    quantity_sold NUMERIC NOT NULL CHECK (quantity_sold >= 0),
    sales_amount NUMERIC CHECK (sales_amount IS NULL OR sales_amount >= 0),
    is_local_event INTEGER NOT NULL DEFAULT 0,
    is_synthetic INTEGER NOT NULL DEFAULT 0,
    UNIQUE (shop_product_id, sale_date)
);

CREATE TABLE unmet_demand (
    unmet_demand_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    shop_product_id INTEGER,
    unresolved_product_name TEXT,
    requested_quantity NUMERIC NOT NULL CHECK (requested_quantity > 0),
    fulfilled_quantity NUMERIC NOT NULL CHECK (
        fulfilled_quantity >= 0 AND fulfilled_quantity <= requested_quantity
    ),
    unmet_quantity NUMERIC NOT NULL CHECK (
        unmet_quantity > 0 AND requested_quantity = fulfilled_quantity + unmet_quantity
    ),
    occurred_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    confirmed_shared_id TEXT UNIQUE,
    source TEXT NOT NULL DEFAULT 'merchant',
    is_synthetic INTEGER NOT NULL DEFAULT 0,
    CHECK (
        shop_product_id IS NOT NULL OR
        (unresolved_product_name IS NOT NULL AND unresolved_product_name != '')
    ),
    FOREIGN KEY (shop_id, shop_product_id)
        REFERENCES shop_products(shop_id, shop_product_id)
);

CREATE TABLE forecasts (
    forecast_id INTEGER PRIMARY KEY,
    shop_product_id INTEGER NOT NULL REFERENCES shop_products(shop_product_id),
    as_of_date TEXT NOT NULL,
    generated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    horizon_days INTEGER NOT NULL CHECK (horizon_days > 0),
    predicted_demand NUMERIC NOT NULL CHECK (predicted_demand >= 0),
    confidence TEXT NOT NULL,
    forecast_method TEXT NOT NULL,
    UNIQUE (shop_product_id, as_of_date, horizon_days, forecast_method)
);

CREATE TABLE inventory_alerts (
    alert_id INTEGER PRIMARY KEY,
    shop_product_id INTEGER NOT NULL REFERENCES shop_products(shop_product_id),
    alert_type TEXT NOT NULL CHECK (
        alert_type IN ('low_stock', 'surplus', 'stockout_risk', 'stale_forecast')
    ),
    as_of_date TEXT NOT NULL,
    message TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (shop_product_id, alert_type, as_of_date)
);

CREATE TABLE invoice_imports (
    invoice_import_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    file_sha256 TEXT NOT NULL,
    invoice_number TEXT,
    status TEXT NOT NULL DEFAULT 'pending_review',
    extracted_json TEXT NOT NULL,
    imported_at TEXT,
    UNIQUE (shop_id, file_sha256)
);

CREATE TABLE event_calendar (
    event_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    event_date TEXT NOT NULL,
    event_name TEXT NOT NULL,
    is_synthetic INTEGER NOT NULL DEFAULT 0,
    UNIQUE (shop_id, event_date, event_name)
);

CREATE INDEX ix_sales_product_date ON historical_sales(shop_product_id, sale_date);
CREATE INDEX ix_unmet_shop_time ON unmet_demand(shop_id, occurred_at);
CREATE INDEX ix_purchase_expected_status ON incoming_purchases(status, expected_at);
CREATE INDEX ix_alias_normalized ON product_aliases(normalized_alias);
CREATE INDEX ix_event_shop_date ON event_calendar(shop_id, event_date);
