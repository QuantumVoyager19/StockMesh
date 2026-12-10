CREATE TABLE execution_transactions (
    transaction_id TEXT PRIMARY KEY,
    recommendation_hash TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL CHECK (state IN (
        'proposed','awaiting_approval','reserved','scheduled','dispatched',
        'partially_delivered','delivered','completed','rejected','cancelled',
        'expired','failed','disputed','returned'
    )),
    version INTEGER NOT NULL CHECK (version > 0),
    created_epoch BIGINT NOT NULL,
    approval_deadline BIGINT NOT NULL,
    reservation_expires BIGINT,
    suppliers_confirmed INTEGER NOT NULL DEFAULT 0 CHECK (suppliers_confirmed IN (0, 1))
);

CREATE TABLE execution_versions (
    transaction_id TEXT NOT NULL REFERENCES execution_transactions(transaction_id),
    version INTEGER NOT NULL CHECK (version > 0),
    snapshot TEXT NOT NULL,
    PRIMARY KEY (transaction_id, version)
);

CREATE TABLE execution_participants (
    transaction_id TEXT NOT NULL REFERENCES execution_transactions(transaction_id),
    shop_id BIGINT NOT NULL REFERENCES shops(shop_id),
    PRIMARY KEY (transaction_id, shop_id)
);

CREATE TABLE execution_approvals (
    transaction_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    shop_id BIGINT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('approved','rejected')),
    decided_epoch BIGINT NOT NULL,
    PRIMARY KEY (transaction_id, version, shop_id),
    FOREIGN KEY (transaction_id, shop_id) REFERENCES execution_participants(transaction_id, shop_id),
    FOREIGN KEY (transaction_id, version) REFERENCES execution_versions(transaction_id, version)
);

CREATE TABLE execution_lines (
    transaction_id TEXT NOT NULL REFERENCES execution_transactions(transaction_id),
    line_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('transfer','procurement')),
    source_product_id BIGINT REFERENCES shop_products(shop_product_id),
    destination_product_id BIGINT NOT NULL REFERENCES shop_products(shop_product_id),
    source_shop_id BIGINT REFERENCES shops(shop_id),
    destination_shop_id BIGINT NOT NULL REFERENCES shops(shop_id),
    canonical_product_id BIGINT NOT NULL REFERENCES canonical_products(canonical_product_id),
    unit TEXT NOT NULL,
    quantity_ticks BIGINT NOT NULL CHECK (quantity_ticks > 0),
    reserved_ticks BIGINT NOT NULL DEFAULT 0 CHECK (reserved_ticks >= 0),
    transit_ticks BIGINT NOT NULL DEFAULT 0 CHECK (transit_ticks >= 0),
    accepted_ticks BIGINT NOT NULL DEFAULT 0 CHECK (accepted_ticks >= 0),
    held_ticks BIGINT NOT NULL DEFAULT 0 CHECK (held_ticks >= 0),
    returned_ticks BIGINT NOT NULL DEFAULT 0 CHECK (returned_ticks >= 0),
    lost_ticks BIGINT NOT NULL DEFAULT 0 CHECK (lost_ticks >= 0),
    dispatched_epoch BIGINT,
    voided INTEGER NOT NULL DEFAULT 0 CHECK (voided IN (0, 1)),
    purchase_id BIGINT UNIQUE REFERENCES incoming_purchases(purchase_id),
    product_paise BIGINT NOT NULL CHECK (product_paise >= 0),
    freight_paise BIGINT NOT NULL CHECK (freight_paise >= 0),
    platform_paise BIGINT NOT NULL CHECK (platform_paise >= 0),
    PRIMARY KEY (transaction_id, line_id),
    FOREIGN KEY (source_shop_id, source_product_id) REFERENCES shop_products(shop_id, shop_product_id),
    FOREIGN KEY (destination_shop_id, destination_product_id) REFERENCES shop_products(shop_id, shop_product_id),
    CHECK (reserved_ticks + transit_ticks + accepted_ticks + held_ticks + returned_ticks + lost_ticks <= quantity_ticks),
    CHECK ((source_kind = 'transfer' AND source_product_id IS NOT NULL AND source_shop_id IS NOT NULL)
        OR (source_kind = 'procurement' AND source_product_id IS NULL AND source_shop_id IS NULL))
);

CREATE TABLE execution_claims (
    claim_key TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL REFERENCES execution_transactions(transaction_id)
);

CREATE TABLE execution_commands (
    actor TEXT NOT NULL,
    command_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (actor, command_key)
);

CREATE TABLE execution_events (
    event_id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL REFERENCES execution_transactions(transaction_id),
    sequence BIGINT NOT NULL,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT NOT NULL,
    occurred_epoch BIGINT NOT NULL,
    detail TEXT NOT NULL,
    UNIQUE (transaction_id, sequence)
);

CREATE TABLE execution_tokens (
    transaction_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('delivery','return')),
    token_hash TEXT NOT NULL UNIQUE,
    expires_epoch BIGINT NOT NULL,
    attempts_left INTEGER NOT NULL CHECK (attempts_left >= 0),
    used_epoch BIGINT,
    PRIMARY KEY (transaction_id, line_id, purpose),
    FOREIGN KEY (transaction_id, line_id) REFERENCES execution_lines(transaction_id, line_id)
);

CREATE TABLE execution_disputes (
    dispute_id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    category TEXT NOT NULL,
    opened_by TEXT NOT NULL,
    opened_epoch BIGINT NOT NULL,
    resolved_epoch BIGINT,
    FOREIGN KEY (transaction_id, line_id) REFERENCES execution_lines(transaction_id, line_id)
);

CREATE TABLE execution_finance (
    entry_id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('product','freight','platform','payment','payment_failed','credit','refund')),
    amount_paise BIGINT NOT NULL CHECK (amount_paise >= 0),
    occurred_epoch BIGINT NOT NULL,
    FOREIGN KEY (transaction_id, line_id) REFERENCES execution_lines(transaction_id, line_id)
);

CREATE TABLE execution_dispatch_grants (
    grant_id TEXT PRIMARY KEY,
    transaction_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    expires_epoch BIGINT NOT NULL,
    revoked_epoch BIGINT,
    FOREIGN KEY (transaction_id, line_id) REFERENCES execution_lines(transaction_id, line_id)
);

CREATE INDEX ix_execution_participant_shop ON execution_participants(shop_id, transaction_id);
CREATE INDEX ix_execution_expiration ON execution_transactions(state, approval_deadline, reservation_expires);
CREATE INDEX ix_execution_reservation ON execution_lines(source_product_id, reserved_ticks);
CREATE INDEX ix_execution_disputes ON execution_disputes(transaction_id, line_id, resolved_epoch);
CREATE INDEX ix_execution_finance ON execution_finance(transaction_id, line_id);
