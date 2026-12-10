from datetime import datetime, timezone


def record_geo_snapshot(database, connection, item, captured: datetime | None = None, movement_version=None):
    """Persist the existing analysis output during alert refresh."""
    captured = captured or datetime.now(timezone.utc)
    database.execute(
        connection,
        "INSERT INTO geo_analytics (shop_product_id, horizon_days, recorded_day, as_of_date, captured_epoch, "
        "movement_version, stock, reserved, backorders, predicted, shortage, transferable, target_inventory, "
        "freshness, confidence, provenance) "
        "VALUES (?, ?, ?, ?, ?, COALESCE(?, (SELECT COALESCE(MAX(movement_id), 0) FROM inventory_movements "
        "WHERE shop_product_id = ?)), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (shop_product_id, horizon_days, recorded_day) DO UPDATE SET "
        "as_of_date = excluded.as_of_date, captured_epoch = excluded.captured_epoch, "
        "movement_version = excluded.movement_version, stock = excluded.stock, reserved = excluded.reserved, "
        "backorders = excluded.backorders, predicted = excluded.predicted, shortage = excluded.shortage, "
        "transferable = excluded.transferable, target_inventory = excluded.target_inventory, "
        "freshness = excluded.freshness, confidence = excluded.confidence, provenance = excluded.provenance "
        "WHERE excluded.captured_epoch > geo_analytics.captured_epoch",
        (
            item["shop_product_id"], item["forecast_horizon_days"], captured.date().isoformat(),
            item["as_of_date"], int(captured.timestamp() * 1000), movement_version, item["shop_product_id"],
            item["current_stock"], item["reserved_stock"], item["outstanding_backorders"],
            item["predicted_demand"], item["shortage"], item["transferable_surplus"], item["target_inventory"],
            item["forecast_freshness"], item["forecast_confidence"], item["data_provenance"],
        ),
    )
