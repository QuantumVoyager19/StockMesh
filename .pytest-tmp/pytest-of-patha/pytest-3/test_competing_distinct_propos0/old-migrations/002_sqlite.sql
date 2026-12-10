ALTER TABLE incoming_purchases
    ADD COLUMN unit_cost NUMERIC CHECK (unit_cost IS NULL OR unit_cost >= 0);

CREATE TABLE csv_imports (
    csv_import_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    file_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    accepted_rows INTEGER NOT NULL DEFAULT 0,
    rejected_rows INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (shop_id, file_sha256)
);

CREATE TABLE job_leases (
    job_name TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    lease_expires_epoch INTEGER NOT NULL
);

CREATE TABLE shop_api_keys (
    api_key_id INTEGER PRIMARY KEY,
    shop_id INTEGER NOT NULL REFERENCES shops(shop_id),
    key_hash TEXT NOT NULL UNIQUE,
    key_name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    revoked_at TEXT
);

CREATE UNIQUE INDEX ux_invoice_shop_number
    ON invoice_imports(shop_id, invoice_number)
    WHERE invoice_number IS NOT NULL AND invoice_number != '';
