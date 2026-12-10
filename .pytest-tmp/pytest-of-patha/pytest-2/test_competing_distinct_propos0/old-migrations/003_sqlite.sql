CREATE TABLE inventory_idempotency (
    shop_product_id INTEGER NOT NULL REFERENCES shop_products(shop_product_id),
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (shop_product_id, idempotency_key)
);
