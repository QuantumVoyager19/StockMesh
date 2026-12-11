CREATE TABLE shop_accounts (
    shop_id INTEGER PRIMARY KEY REFERENCES shops(shop_id),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL CHECK (substr(password_hash, 1, 10) = '$argon2id$')
);

CREATE TABLE shop_sessions (
    token_hash TEXT PRIMARY KEY,
    shop_id BIGINT NOT NULL REFERENCES shop_accounts(shop_id) ON DELETE CASCADE,
    expires_at BIGINT NOT NULL
);

CREATE INDEX ix_shop_sessions_expiry ON shop_sessions(expires_at);

CREATE TABLE shop_login_attempts (
    scope TEXT NOT NULL,
    window_start BIGINT NOT NULL,
    attempts INTEGER NOT NULL,
    PRIMARY KEY (scope, window_start)
);

CREATE INDEX ix_shop_login_attempts_window ON shop_login_attempts(window_start);
