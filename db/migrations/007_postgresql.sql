CREATE TABLE geo_analytics (
    shop_product_id BIGINT NOT NULL REFERENCES shop_products(shop_product_id),
    horizon_days INTEGER NOT NULL,
    recorded_day TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    captured_epoch BIGINT NOT NULL,
    movement_version BIGINT NOT NULL,
    stock DOUBLE PRECISION NOT NULL,
    reserved DOUBLE PRECISION NOT NULL,
    backorders DOUBLE PRECISION NOT NULL,
    predicted DOUBLE PRECISION NOT NULL,
    shortage DOUBLE PRECISION NOT NULL,
    transferable DOUBLE PRECISION NOT NULL,
    target_inventory DOUBLE PRECISION NOT NULL,
    freshness TEXT NOT NULL,
    confidence TEXT NOT NULL,
    provenance TEXT NOT NULL,
    PRIMARY KEY (shop_product_id, horizon_days, recorded_day)
);
CREATE INDEX ix_geo_analytics_horizon_day ON geo_analytics(horizon_days, recorded_day);
CREATE INDEX ix_shops_geo_lat_lon ON shops(latitude, longitude);
