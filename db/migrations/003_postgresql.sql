CREATE TABLE inventory_idempotency (
    shop_product_id BIGINT NOT NULL REFERENCES shop_products(shop_product_id),
    idempotency_key TEXT NOT NULL,
    request_hash CHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (shop_product_id, idempotency_key)
);
