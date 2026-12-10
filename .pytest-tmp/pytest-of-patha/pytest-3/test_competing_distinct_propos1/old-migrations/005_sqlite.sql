ALTER TABLE forecasts
    ADD COLUMN data_freshness TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE forecasts
    ADD COLUMN contains_synthetic_data BOOLEAN NOT NULL DEFAULT FALSE;
