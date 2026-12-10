from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from stockmesh.optimization import logistics, logistics_matrix
from stockmesh.optimization.logistics_matrix import MatrixError, build_matrix
from stockmesh.optimization.logistics_routes import validate_trip
from stockmesh.optimization.logistics_schemas import Coordinates, LogisticsRequest, MatrixConfig, Shipment, Vehicle
from stockmesh.optimization.logistics_solver import RoutingOutcome, solve_routes

from test_allocation import TODAY, shop
from test_procurement import procurement_request, quote, supplier


def stop(start=0, end=3600, service=60, fee=10):
    return {"window": {"start_seconds": start, "end_seconds": end},
            "service_seconds": service, "handling_paise": fee}


def vehicle(key="van-1", **overrides):
    return {
        "vehicle_id": key, "start_location_id": "depot", "end_location_id": "depot",
        "capacity_grams": 10000, "capacity_ml": 10000, "storage": "ambient",
        "availability": {"start_seconds": 0, "end_seconds": 3600},
        "max_distance_m": 20000, "max_duration_seconds": 3600,
        "activation_paise": 100, "distance_paise_per_km": 30, "time_paise_per_minute": 1,
        **overrides,
    }


def request_data(rows, suppliers, *, transfer=True, **overrides):
    procurement = procurement_request(rows, suppliers, transfer=transfer)
    return {
        "procurement": procurement,
        "planning_start": datetime(2026, 12, 9, 8, tzinfo=timezone.utc),
        "locations": {
            "depot": {"latitude": 0, "longitude": -0.01},
            "supplier:wholesale": {"latitude": 0, "longitude": 0.005},
        },
        "stop_terms": {
            **{f"shop:{row['shop_id']}": {"pickup": stop(), "delivery": stop()} for row in rows},
            "supplier:wholesale": {"pickup": stop()},
        },
        "cargo": {1001: {
            "unit": "packs", "weight_grams_per_unit": 500, "volume_ml_per_unit": 600,
            "storage": "ambient",
        }},
        "fleet": [vehicle(), vehicle("van-2")],
        "matrix": {"provider": "haversine", "approximate_speed_kmph": "30"},
        "search_seconds": 0.4, "max_reoptimization_rounds": 2,
        **overrides,
    }


def mixed_network():
    return [shop(1, 0, supply=2), shop(2, 0.015, shortage=4)]


def delivered_supplier():
    return supplier(fixed_delivery_paise=700)


def solve(rows, suppliers, **options):
    request = LogisticsRequest.model_validate(request_data(rows, suppliers, **options))
    return logistics.plan_logistics({"recommendations": rows}, request, today=TODAY)


def synthetic_shipment(**overrides):
    return Shipment.model_validate({
        "shipment_id": "transfer:1:2", "source_recommendation_id": "transfer:1:2",
        "source": "transfer", "source_approval_status": "pending_both_approvals",
        "pickup_location_id": "pickup", "delivery_location_id": "delivery",
        "pickup_coordinates": {"latitude": 0, "longitude": 0},
        "delivery_coordinates": {"latitude": 0, "longitude": 0.01},
        "supplier_shop_id": 1, "recipient_shop_id": 2, "recipient_shop_product_id": 2,
        "canonical_product_id": 1001, "quantity": 2, "unit": "pack",
        "weight_grams": 1000, "volume_ml": 1200, "storage": "ambient",
        "pickup": stop(), "delivery": stop(), "priority": 1,
        "extra_cost_paise": 5, "demo_only": True, **overrides,
    })


def matrix(locations=("depot", "pickup", "delivery"), distance=None, duration=None):
    distance = distance or [[0, 1000, 9000], [2000, 0, 1500], [800, 1700, 0]]
    duration = duration or [[0, 100, 900], [200, 0, 150], [80, 170, 0]]
    return build_matrix(
        MatrixConfig(provider="supplied", supplied={
            "location_ids": list(locations), "distances_m": distance, "durations_seconds": duration,
        }),
        dict.fromkeys(locations, Coordinates(latitude=0, longitude=0)),
    )


def test_independent_route_accounts_for_directed_depots_service_time_and_cost():
    shipment = synthetic_shipment()
    key = shipment.shipment_id
    trip = validate_trip(Vehicle.model_validate(vehicle()), [(key, "pickup"), (key, "delivery")],
                         {key: shipment}, matrix())
    assert trip.distance_m == 3300
    assert trip.travel_seconds == 330 and trip.duration == 450
    assert trip.loads == [(0, 0), (1000, 1200), (0, 0), (0, 0)]
    assert trip.costs.model_dump() == {
        "activation_paise": 100, "distance_paise": 99, "time_paise": 8,
        "handling_paise": 25, "total_paise": 232,
    }


@pytest.mark.parametrize(("overrides", "error"), [
    ({"capacity_grams": 999}, "vehicle_capacity_exceeded"),
    ({"capacity_ml": 1199}, "vehicle_capacity_exceeded"),
    ({"storage": "chilled"}, "vehicle_storage_incompatible"),
    ({"max_distance_m": 3299}, "maximum_route_distance_exceeded"),
    ({"max_duration_seconds": 449}, "maximum_route_duration_exceeded"),
])
def test_route_validation_independent_of_solver(overrides, error):
    shipment = synthetic_shipment()
    key = shipment.shipment_id
    with pytest.raises(ValueError, match=error):
        validate_trip(Vehicle.model_validate(vehicle(**overrides)), [(key, "pickup"), (key, "delivery")],
                      {key: shipment}, matrix())


def test_invalid_precedence_duplicate_and_deadline_rejected():
    item = synthetic_shipment(delivery=stop(end=320))
    key = item.shipment_id
    van = Vehicle.model_validate(vehicle())
    shipments = {key: item}
    with pytest.raises(ValueError, match="preceding_pickup"):
        validate_trip(van, [(key, "delivery"), (key, "pickup")], shipments, matrix())
    with pytest.raises(ValueError, match="duplicate_pickup"):
        validate_trip(van, [(key, "pickup"), (key, "pickup")], shipments, matrix())
    with pytest.raises(ValueError, match="window_missed"):
        validate_trip(van, [(key, "pickup"), (key, "delivery")], shipments, matrix())


def test_vehicle_can_delay_departure_instead_of_paying_depot_wait():
    item = synthetic_shipment(pickup=stop(start=1200))
    key = item.shipment_id
    trip = validate_trip(Vehicle.model_validate(vehicle()), [(key, "pickup"), (key, "delivery")],
                         {key: item}, matrix())
    assert trip.arrivals[0] == 1100
    assert trip.duration == 450


@pytest.mark.parametrize("method", ("independent", "nearest_neighbour", "ortools"))
def test_mixed_transfer_and_procurement_use_consistent_quantities_and_costs(method):
    result = solve(mixed_network(), [delivered_supplier()], method=method)
    assert result.status in {"OPTIMAL", "FEASIBLE"}, result.diagnostics
    assert {item.source for item in result.shipments} == {"transfer", "procurement"}
    assert not result.unscheduled, result.unscheduled
    assert len(result.routes) == (2 if method == "independent" else 1)
    for route in result.routes:
        assert sum(item.total_paise for item in route.charges) == route.costs.total_paise
        for charge in route.charges:
            stops = [stop.kind for stop in route.stops if stop.shipment_id == charge.shipment_id]
            assert stops == ["pickup", "delivery"]
    assert len(result.economics) == 2
    assert {item.source: item.quantity for item in result.shipments} == {"transfer": 2, "procurement": 2}
    assert sum(item.logistics_paise for item in result.economics) == result.total_logistics_paise


@pytest.mark.parametrize("basis", ("weight", "volume", "direct_cost", "distance_weighted"))
def test_exact_rounding_of_consolidated_cost_allocations(basis):
    result = solve(mixed_network(), [delivered_supplier()], method="nearest_neighbour", shared_cost_basis=basis)
    route, = result.routes
    assert [item.activation_paise for item in route.charges] == [50, 50]
    assert sum(item.distance_paise for item in route.charges) == route.costs.distance_paise
    assert sum(item.time_paise for item in route.charges) == route.costs.time_paise


def test_missing_dimensions_and_expiry_are_explicit():
    rows = mixed_network()
    assert all(item.reason == "missing_or_incompatible_cargo_profile"
               for item in solve(rows, [], cargo={}).unscheduled)
    data = request_data(rows, [])
    data["cargo"][1001]["requires_expiry"] = True
    result = logistics.plan_logistics({"recommendations": rows}, LogisticsRequest.model_validate(data), today=TODAY)
    assert result.unscheduled[0].reason == "missing_required_expiry"


def test_storage_compatibility_and_unreachable_arcs():
    item = synthetic_shipment(storage="frozen")
    key = item.shipment_id
    fleet = [Vehicle.model_validate(vehicle())]
    result = solve_routes({key: item}, fleet, matrix(), "ortools", 0.1)
    assert result.trips == {}
    bad = matrix(distance=[[0, None, 9000], [None, 0, 1500], [800, 1700, 0]],
                 duration=[[0, None, 900], [None, 0, 150], [80, 170, 0]])
    ambient = synthetic_shipment()
    assert solve_routes({key: ambient}, fleet, bad, "ortools", 0.1).trips == {}
    assert solve_routes({key: ambient}, fleet, matrix(), "ortools", 0).status == "UNKNOWN"


def test_supplied_matrix_and_invalid_coordinates_are_validated():
    with pytest.raises(ValidationError, match="latitude"):
        Coordinates(latitude=91, longitude=0)
    with pytest.raises(ValidationError, match="matrix dimensions"):
        MatrixConfig(provider="supplied", supplied={
            "location_ids": ["x", "y"], "distances_m": [[0]], "durations_seconds": [[0]],
        })
    with pytest.raises(ValidationError, match="unreachable"):
        matrix(distance=[[0, None, 9000], [2000, 0, 1500], [800, 1700, 0]])


def test_osrm_only_sends_coordinates_and_preserves_direction(monkeypatch):
    locations = {"private-shop-id": Coordinates(latitude=18, longitude=73),
                 "private-supplier-name": Coordinates(latitude=19, longitude=74)}
    monkeypatch.setenv("STOCKMESH_OSRM_URL", "https://authorized.invalid")
    logistics_matrix._osrm_table.cache_clear()
    calls = []

    def response(url, timeout):
        calls.append(url)
        return {"distances": [[0, 1234.1], [2345, 0]], "durations": [[0, 140], [290, 0]]}

    monkeypatch.setattr(logistics_matrix, "_read_json", response)
    config = MatrixConfig(provider="osrm")
    result = build_matrix(config, locations)
    build_matrix(config, locations)
    assert len(calls) == 1
    assert "private" not in calls[0]
    assert result.leg("private-shop-id", "private-supplier-name") == (1235, 140)
    assert result.leg("private-supplier-name", "private-shop-id") == (2345, 290)


def test_osrm_timeout_fails_closed_and_explicit_fallback_is_labelled(monkeypatch):
    monkeypatch.setenv("STOCKMESH_OSRM_URL", "https://timeout.invalid")
    locations = {"p": Coordinates(latitude=0, longitude=0), "d": Coordinates(latitude=0, longitude=0.01)}

    def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(logistics_matrix, "_read_json", timeout)
    with pytest.raises(MatrixError, match="osrm_table_unavailable"):
        build_matrix(MatrixConfig(provider="osrm"), locations)
    fallback = build_matrix(MatrixConfig(
        provider="osrm", allow_offline_fallback=True, approximate_speed_kmph=30,
    ), locations)
    assert fallback.provenance == "haversine_fallback_after_osrm_failure"
    assert fallback.leg("p", "d")[0] > 0


def test_financial_exclusion_reroutes_and_reprices_remaining_shipments():
    key = "transfer:1:2"
    result = solve(mixed_network(), [delivered_supplier()], method="nearest_neighbour",
                   shipments={key: {"extra_cost_paise": 5000}})
    assert result.reoptimization_rounds == 1
    assert result.unscheduled[0].shipment_id == key
    assert "profit_requirements" in result.unscheduled[0].reason
    route, = result.routes
    charge, = route.charges
    assert charge.activation_paise == route.costs.activation_paise == 100
    assert result.economics[0].source == "procurement"
    assert not solve(mixed_network(), [delivered_supplier()], method="nearest_neighbour",
                     shipments={key: {"extra_cost_paise": 5000}},
                     max_reoptimization_rounds=0).routes


def test_partial_supplier_order_holds_other_shipments_for_procurement_replanning():
    rows = [shop(1, shortage=2), shop(2, shortage=2)]
    profile = supplier(catalogue=[quote(minimum_quantity=4, tiers=[{
        "threshold": 4, "unit_price_paise": 800,
    }])])
    result = solve(rows, [profile], transfer=False, method="nearest_neighbour", stop_terms={
        "shop:1": {"delivery": stop()}, "supplier:wholesale": {"pickup": stop()},
    })
    assert not result.routes
    assert {item.reason for item in result.unscheduled} == {
        "supplier_order_requires_procurement_reoptimization:order:1",
        "missing_pickup_or_delivery_terms",
    }


def test_duplicate_solver_shipments_fail_closed(monkeypatch):
    monkeypatch.setattr(logistics, "solve_routes", lambda *_: RoutingOutcome(
        "FEASIBLE", "test_backend", {key: [("transfer:1:2", "pickup"), ("transfer:1:2", "delivery")]
                                     for key in ("van-1", "van-2")},
    ))
    result = solve(mixed_network(), [])
    assert result.status == "MODEL_INVALID"
    assert not result.routes


def test_ortools_prefers_higher_priority_over_lower_trip_cost():
    low = synthetic_shipment()
    high = synthetic_shipment(shipment_id="important", priority=5, extra_cost_paise=500)
    items = {item.shipment_id: item for item in (low, high)}
    fleet = [Vehicle.model_validate(vehicle(capacity_grams=1000, max_duration_seconds=450))]
    result = solve_routes(items, fleet, matrix(), "ortools", 0.2)
    assert result.trips == {"van-1": [("important", "pickup"), ("important", "delivery")]}


def test_ortools_uses_different_vehicles_for_ambient_and_frozen_shipments():
    ambient = synthetic_shipment()
    frozen = synthetic_shipment(shipment_id="cold", storage="frozen")
    items = {item.shipment_id: item for item in (ambient, frozen)}
    fleet = [Vehicle.model_validate(record) for record in (vehicle(), vehicle("cold-van", storage="frozen"))]
    result = solve_routes(items, fleet, matrix(), "ortools", 0.2)
    assert set(result.trips) == {"van-1", "cold-van"}
    for van in fleet:
        trip = validate_trip(van, result.trips[van.vehicle_id], items, matrix())
        assert trip.loads[-1] == (0, 0)


def test_supplier_individual_cost_protection_is_rechecked_after_routing():
    result = solve(mixed_network(), [supplier()], method="nearest_neighbour")
    assert any(item.reason == "procurement_no_longer_meets_individual_cost_protection"
               for item in result.unscheduled)
    assert any("supplier_order_requires_procurement_reoptimization" in item.reason
               for item in result.diagnostics)


def test_osrm_geometry_is_explicit_and_remains_lon_lat(monkeypatch):
    monkeypatch.setenv("STOCKMESH_OSRM_URL", "https://geometry.invalid")
    paths = []

    def response(url, timeout):
        paths.append(url)
        return {"routes": [{"geometry": {"coordinates": [[73.1, 18.2], [73.2, 18.3]]}}]}

    monkeypatch.setattr(logistics_matrix, "_read_json", response)
    ordered = [Coordinates(latitude=18.2, longitude=73.1), Coordinates(latitude=18.3, longitude=73.2)]
    assert logistics_matrix.road_geometry(ordered, 1) == [
        (73.1, 18.2), (73.2, 18.3)
    ]
    assert "/route/v1/driving/73.10000000,18.20000000;73.20000000,18.30000000?" in paths[0]
