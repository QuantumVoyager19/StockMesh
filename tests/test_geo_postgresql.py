import os
from datetime import date

import pytest

from stockmesh.api.geo_schemas import HeatFilters, MapFilters
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services.geo_layers import heat_layer
from stockmesh.services.geo_snapshots import record_geo_snapshot
from stockmesh.services.spatial import SpatialUnavailable, search_shops, spatial_status


def test_postgresql_spatial_upgrade_and_backend_agreement(monkeypatch):
    url = os.getenv("STOCKMESH_GEO_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set STOCKMESH_GEO_TEST_DATABASE_URL to an empty disposable PostgreSQL database")
    db = Database(url)
    assert not db.is_sqlite
    with db.connection() as connection:
        assert db.execute(connection, "SELECT to_regclass('shops') AS present").fetchone()["present"] is None
    monkeypatch.setenv("STOCKMESH_SPATIAL_BACKEND", "haversine")
    assert migrate(db) == ["001", "002", "003", "004", "005", "006", "007", "009"]
    with db.transaction() as connection:
        db.executemany(connection, "INSERT INTO shops (name, city, latitude, longitude) VALUES (?, 'Pune', ?, ?)", [
            ("[SYNTHETIC] Donor", 18.5204, 73.8567), ("[SYNTHETIC] Receiver", 18.531, 73.846),
            ("[SYNTHETIC] Out of range", 18.7, 73.8567), ("[SYNTHETIC] Missing", None, None),
            ("[SYNTHETIC] Invalid", 18.5, 200),
        ])
        db.execute(connection, "INSERT INTO canonical_products (canonical_product_id, standard_name, brand, variant, "
                   "package_size, package_unit, category, base_unit) "
                   "VALUES (1001, 'Synthetic milk', 'Demo', 'Plain', 1, 'pack', 'Dairy', 'pack')")
        db.execute(connection, "INSERT INTO shop_products (shop_id, canonical_product_id, raw_name, unit, "
                   "lead_time_days, reorder_point, selling_price, procurement_cost) "
                   "VALUES (1, 1001, 'Synthetic milk', 'pack', 1, 0, 3, 1)")
        db.execute(connection, "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (1, 8, 0)")
        record_geo_snapshot(db, connection, {
            "shop_product_id": 1, "forecast_horizon_days": 7, "as_of_date": date.today().isoformat(),
            "current_stock": 8, "reserved_stock": 0, "outstanding_backorders": 0, "predicted_demand": 4,
            "shortage": 0, "transferable_surplus": 3, "target_inventory": 5,
            "forecast_freshness": "fresh", "forecast_confidence": "high", "data_provenance": "synthetic",
        })
    filters = MapFilters(latitude=18.5204, longitude=73.8567, radius_km=5)
    with db.connection() as connection:
        approximate, _, state = search_shops(db, connection, filters)
        assert state.backend == "postgresql_haversine"
        assert [row["shop_id"] for row in approximate] == [1, 2]
    monkeypatch.setenv("STOCKMESH_SPATIAL_BACKEND", "postgis")
    with db.connection() as connection:
        if spatial_status(db, connection).backend is None:
            with pytest.raises(SpatialUnavailable, match="PostGIS requested but unavailable"):
                search_shops(db, connection, filters)
    applied = migrate(db)
    assert migrate(db) == []
    if "008" not in applied and not os.getenv("STOCKMESH_REQUIRE_POSTGIS"):
        pytest.skip("PostgreSQL fallback verified, but PostGIS extension or permission unavailable")
    assert applied == ["008"]
    with db.connection() as connection:
        exact, _, state = search_shops(db, connection, filters)
        assert state.backend == "postgis_spheroid" and state.indexed
        assert [row["shop_id"] for row in exact] == [1, 2]
        assert abs(exact[1]["distance_m"] - approximate[1]["distance_m"]) <= filters.radius_km * 1000 * .006
    features = heat_layer(db, HeatFilters(product_id=1001, metric="surplus")).features
    assert len(features) == 1 and features[0].properties["value"] == 3
    assert features[0].geometry.coordinates == (73.8567, 18.5204)
