from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from time import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from stockmesh.api.app import create_app
from stockmesh.api.geo_schemas import Bounds, HeatFilters, MapFilters, Point, Polygon
from stockmesh.optimization.logistics_schemas import Coordinates, RouteRecommendation
from stockmesh.services import geo_layers
from stockmesh.services.analysis import analyze_network_inventory, refresh_alerts
from stockmesh.services.geo_features import route_feature
from stockmesh.services.geo_snapshots import record_geo_snapshot
from stockmesh.services.inventory import apply_inventory_operation
from stockmesh.services.spatial import location_distance, search_shops

from test_optimization_integration import _inventory_state, seeded_network


ADMIN = {"X-Admin-Token": "optimizer-test-token"}


@pytest.fixture
def refreshed(seeded_network, monkeypatch):
    monkeypatch.setenv("STOCKMESH_SPATIAL_BACKEND", "haversine")
    with seeded_network.connection() as connection:
        shops = [row["shop_id"] for row in seeded_network.execute(
            connection, "SELECT shop_id FROM shops ORDER BY shop_id"
        ).fetchall()]
    for shop in shops:
        refresh_alerts(seeded_network, shop)
    return seeded_network, shops


def test_boundary_validators_and_wrapped_bbox():
    box = Bounds(west=179, east=-179, south=-10, north=10)
    assert box.contains(179.9, 0) and box.contains(-179.9, 0)
    assert not box.contains(0, 0)
    with pytest.raises(ValidationError):
        Bounds(west=180, east=-180, south=-10, north=10)
    with pytest.raises(ValidationError):
        Point(coordinates=(18, 95))
    with pytest.raises(ValidationError):
        Polygon(coordinates=[[(0, 0), (1, 1), (2, 2), (0, 0)]])
    with pytest.raises(ValidationError):
        MapFilters(start=date.today() - timedelta(days=90), end=date.today())
    with pytest.raises(ValidationError):
        MapFilters(latitude=0, longitude=0, radius_km=101)


def test_spatial_radius_bbox_product_and_nearest(refreshed):
    db, shops = refreshed
    with db.connection() as connection:
        rows, more, backend = search_shops(db, connection, MapFilters(
            latitude=18.5204, longitude=73.8567, radius_km=3, product_id=1001,
        ))
        assert [row["shop_id"] for row in rows] == shops
        assert rows[0]["distance_m"] == 0 and 1700 < rows[1]["distance_m"] < 1800
        assert not more and backend.backend == "sqlite_haversine"
        eligible, _, _ = search_shops(db, connection, MapFilters(latitude=18.5204, longitude=73.8567,
                                      radius_km=3, product_id=1001, role="surplus"))
        assert [row["shop_id"] for row in eligible] == shops[:1]
        boxed, _, _ = search_shops(db, connection, MapFilters(
            west=73.84, east=73.85, south=18.52, north=18.54, category="dairy",
        ))
        assert [row["shop_id"] for row in boxed] == shops[1:]
        point_a, point_b = Coordinates(latitude=0, longitude=179.99), Coordinates(latitude=0, longitude=-179.99)
        assert 2200 < location_distance(db, connection, point_a, point_b)["distance_m"] < 2250


def test_map_read_only_privacy_and_missing_coordinates(refreshed, monkeypatch):
    db, shops = refreshed
    with db.transaction() as connection:
        db.execute(connection, "INSERT INTO shops (name, city, latitude, longitude) VALUES ('Missing coords', 'Pune', NULL, NULL)")
    before = _inventory_state(db)
    def fail_if_recomputed(*args, **kwargs):
        pytest.fail("A map read must use persisted data")

    monkeypatch.setattr("stockmesh.services.analysis.analyze_shop_inventory", fail_if_recomputed)
    monkeypatch.setattr("stockmesh.services.geo_plans.analyze_network_inventory", fail_if_recomputed)
    with TestClient(create_app(db)) as client:
        assert client.get("/admin/geo/businesses").status_code == 401
        response = client.get("/admin/geo/businesses?product_id=1001&horizon=7", headers=ADMIN)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["type"] == "FeatureCollection"
        assert response.headers["cache-control"] == "private, no-store"
        assert body["features"][0]["geometry"]["coordinates"] == [73.8567, 18.5204]
        assert client.get("/admin/geo/businesses", headers=ADMIN).json()["metadata"]["missing_locations"] == 1
        key = client.post(f"/admin/shops/{shops[0]}/api-keys", headers=ADMIN).json()["api_key"]
        partner = {"Authorization": f"Bearer {key}"}
        own = client.get(f"/shops/{shops[0]}/geo/businesses", headers=partner).json()
        assert [feature["properties"]["shop_id"] for feature in own["features"]] == shops[:1]
        assert not client.get(f"/shops/{shops[0]}/geo/businesses?shop_id={shops[1]}", headers=partner).json()["features"]
        assert client.get(f"/shops/{shops[1]}/geo/businesses", headers=partner).status_code == 401
        assert all(key not in str(own) for key in ("procurement_cost", "minimum_supplier_margin", "api_key"))
        empty = client.get("/admin/geo/heat?metric=expiry_surplus", headers=ADMIN).json()
        assert empty["features"] == [] and "expiry" in empty["metadata"]["diagnostic"]
        monkeypatch.setenv("STOCKMESH_SPATIAL_BACKEND", "postgis")
        assert client.get("/admin/geo/businesses", headers=ADMIN).status_code == 503
        assert client.get("/admin/geo/status", headers=ADMIN).json()["backend"] is None
    assert before == _inventory_state(db)


def test_snapshot_ordering_and_unmet_date_range(refreshed):
    db, _ = refreshed
    _additional_businesses(db)
    today = date.today()
    with db.connection() as connection:
        product = db.execute(connection, "SELECT MAX(shop_product_id) AS id FROM shop_products").fetchone()["id"]
    item = {
        "shop_product_id": product, "forecast_horizon_days": 7, "as_of_date": today.isoformat(),
        "current_stock": 2, "reserved_stock": 0, "outstanding_backorders": 0,
        "predicted_demand": 9, "shortage": 7, "transferable_surplus": 0, "target_inventory": 9,
        "forecast_freshness": "fresh", "forecast_confidence": "high", "data_provenance": "synthetic",
    }
    newest = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=2)
    with db.transaction() as connection:
        record_geo_snapshot(db, connection, item, newest)
        record_geo_snapshot(db, connection, item | {"predicted_demand": 999}, newest - timedelta(minutes=1))
    prediction = geo_layers.heat_layer(db, HeatFilters(metric="predicted", product_id=1001))
    assert next(f.properties["value"] for f in prediction.features if f.properties["shop_product_id"] == product) == 9
    unmet = geo_layers.heat_layer(db, HeatFilters(metric="unmet", product_id=1001, start=today, end=today))
    record = next(f.properties for f in unmet.features if f.properties["shop_product_id"] == product)
    assert record["value"] == 3 and record["unmet_provenance"] == "includes_synthetic"


def test_product_heat_reuses_analysis_and_flags_inventory_change(refreshed):
    db, _ = refreshed
    report = analyze_network_inventory(db)["recommendations"]
    by_key = {item["shop_product_id"]: item for item in report}
    heat = geo_layers.heat_layer(db, HeatFilters(metric="shortage", product_id=1001))
    assert len(heat.features) == 2
    for feature in heat.features:
        p = feature.properties
        assert p["value"] == by_key[p["shop_product_id"]]["shortage"]
        assert 0 <= p["intensity"] <= 1
    affected = heat.features[0].properties["shop_product_id"]
    apply_inventory_operation(db, affected, "purchase", 1)
    heat = geo_layers.heat_layer(db, HeatFilters(metric="shortage", product_id=1001))
    assert all(feature.properties["shop_product_id"] != affected for feature in heat.features)
    map_view = geo_layers.business_layer(db, MapFilters(product_id=1001))
    assert map_view.features[0].properties["products"][0]["freshness"] == "inventory_changed"
    refresh_alerts(db, map_view.features[0].properties["shop_id"])
    assert len(geo_layers.heat_layer(db, HeatFilters(product_id=1001)).features) == 2


def _additional_businesses(db):
    for index in range(4):
        with db.transaction() as connection:
            shop = db.execute(
                connection, "INSERT INTO shops (name, city, latitude, longitude) VALUES (?, 'Pune', 18.531, 73.846) "
                "RETURNING shop_id", (f"[SYNTHETIC DEMO] Grouped {index}",)
            ).fetchone()["shop_id"]
            product = db.execute(
                connection, "INSERT INTO shop_products (shop_id, canonical_product_id, raw_name, unit, "
                "lead_time_days, reorder_point, selling_price, procurement_cost) VALUES (?,1001,'Milk',?,1,0,3,1) "
                "RETURNING shop_product_id", (shop, "kg" if index == 3 else "pack"),
            ).fetchone()["shop_product_id"]
            db.execute(connection, "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (?, 2, 0)", (product,))
            today = date.today()
            record_geo_snapshot(db, connection, {
                "shop_product_id": product, "forecast_horizon_days": 7, "as_of_date": today.isoformat(),
                "current_stock": 2, "reserved_stock": 0, "outstanding_backorders": 0, "predicted_demand": 8,
                "shortage": 6, "transferable_surplus": 0, "target_inventory": 8,
                "forecast_freshness": "fresh", "forecast_confidence": "high", "data_provenance": "synthetic",
            }, datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc))
            for days_ago in (0, 1):
                db.execute(connection, "INSERT INTO unmet_demand (shop_id, shop_product_id, requested_quantity, "
                           "fulfilled_quantity, unmet_quantity, occurred_at, reason, is_synthetic) "
                           "VALUES (?, ?, 4, 1, 3, ?, 'Synthetic shortage', TRUE)",
                           (shop, product, (today - timedelta(days=days_ago)).isoformat() + "T09:00:00+00:00"))


def test_cells_suppress_small_groups_and_keep_mixed_units_separate(refreshed):
    db, shops = refreshed
    filters = HeatFilters(product_id=1001, grouped=True)
    assert not geo_layers.heat_layer(db, filters, visible_shop=shops[0], neighbourhood=True).features
    _additional_businesses(db)
    private = geo_layers.heat_layer(db, filters, visible_shop=shops[0], neighbourhood=True)
    assert len(private.features) == 1
    assert private.features[0].properties["unit"] == "pack"
    assert not {"participants", "shortage", "predicted", "shop_id"} & private.features[0].properties.keys()
    cropped = filters.model_copy(update={"west": 73.845, "east": 73.847, "south": 18.5305, "north": 18.532})
    assert geo_layers.heat_layer(db, cropped, visible_shop=shops[0], neighbourhood=True).features == private.features
    admin = geo_layers.heat_layer(db, filters, opportunity=True)
    assert admin.features[0].properties["unit"] == "pack"
    assert admin.features[0].properties["persistent_unmet_businesses"] >= 2


def test_routes_preserve_stop_order_and_reject_bad_road_geometry():
    stops = [
        {"kind": kind, "location_id": str(index), "coordinates": {"longitude": lon, "latitude": 18},
         "arrival": "2026-12-09T08:00:00+00:00", "departure": "2026-12-09T08:00:00+00:00",
         "load_grams": 0, "load_ml": 0}
        for index, (kind, lon) in enumerate((("start", 73.2), ("pickup", 73.1), ("delivery", 73.3), ("end", 73.2)))
    ]
    route = RouteRecommendation(
        route_id="r", vehicle_id="v", stops=stops, distance_m=100, travel_seconds=5,
        service_seconds=0, duration_seconds=5, number_of_stops=2, peak_load_grams=1,
        peak_load_ml=1, weight_utilization=0.1, volume_utilization=0.1,
        costs={"activation_paise": 5, "distance_paise": 0, "time_paise": 0, "handling_paise": 0, "total_paise": 5},
        charges=[], road_geometry=[(73.2, 18), (73.4, 91)],
    )
    feature = route_feature(route)
    assert feature.geometry.coordinates == [(73.2, 18), (73.1, 18), (73.3, 18), (73.2, 18)]
    assert feature.properties["geometry_provenance"] == "schematic_stop_sequence"
    assert feature.properties["estimated_logistics_paise"] == 5
    route.road_geometry = [(73.2, 18), (73.1, 18), (73.3, 18), (73.2, 18)]
    assert route_feature(route).properties["geometry_provenance"] == "osrm_estimated_road"


def test_preview_and_live_transaction_projection(refreshed, monkeypatch):
    from stockmesh.services.execution_plan import create_proposal
    from stockmesh.services.execution_views import transaction_view
    from test_execution import Life

    db, shops = refreshed
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from demo_execution import proposal_request

    now = int(time())
    proposal = proposal_request(analyze_network_inventory(db), now)
    before = _inventory_state(db)
    with TestClient(create_app(db)) as client:
        preview = client.post("/admin/geo/preview", headers=ADMIN, json={
            "planning": proposal.planning.model_dump(mode="json"), "filters": {"product_id": 1001},
        })
        assert preview.status_code == 200, preview.text
        features = preview.json()["features"]
        assert {item["properties"]["kind"] for item in features} >= {"candidate", "allocation", "procurement", "supplier", "vehicle_route"}
        assert not client.get("/admin/geo/transactions", headers=ADMIN).json()["features"]
        assert before == _inventory_state(db)
        created = create_proposal(db, proposal, "geo-test", now)
        life = Life(db, created["transaction_id"], now)
        assert not client.get("/admin/geo/transactions?status=approved", headers=ADMIN).json()["features"]
        life.approve()
        layer = client.get("/admin/geo/transactions?status=approved", headers=ADMIN).json()
        assert any(feature["properties"]["status"] == "approved" for feature in layer["features"])
        buyer_key = client.post(f"/admin/shops/{shops[1]}/api-keys", headers=ADMIN).json()["api_key"]
        private = client.get(f"/shops/{shops[1]}/geo/transactions", headers={"Authorization": f"Bearer {buyer_key}"}).json()
        assert private["features"] and all(feature["properties"]["kind"].startswith("transaction_") for feature in private["features"])
        from stockmesh.api.execution_schemas import DeliveryRequest, LineRequest

        life.command("reserve")
        life.command("confirm-suppliers")
        life.command("schedule")
        for shipment in sorted(life.view().lines, key=lambda item: (item.pickup_epoch, item.line_id)):
            life.command("dispatch", LineRequest(line_id=shipment.line_id), key=f"map-dispatch:{shipment.line_id}", now=shipment.pickup_epoch)
        assert client.get("/admin/geo/transactions?status=dispatched", headers=ADMIN).json()["features"]
        for shipment in life.view().lines:
            life.command("deliver", DeliveryRequest(
                line_id=shipment.line_id, canonical_product_id=shipment.canonical_product_id,
                received=shipment.quantity, accepted=shipment.quantity, token=life.token(shipment),
            ), f"shop:{shipment.destination_shop_id}", key=f"map-delivery:{shipment.line_id}", now=shipment.delivery_epoch)
        layer = client.get("/admin/geo/transactions?status=delivered", headers=ADMIN).json()
        assert sum(item["properties"].get("accepted_quantity", 0) for item in layer["features"]) == 45
        refresh_alerts(db, shops[1])
        view = client.get(f"/shops/{shops[1]}/geo/businesses?product_id=1001",
                          headers={"Authorization": f"Bearer {buyer_key}"}).json()
        assert view["features"][0]["properties"]["products"][0]["observed_stock"] == 47
