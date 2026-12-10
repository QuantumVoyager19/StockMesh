from datetime import date

import pytest

from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import generate_fresh_demo_dataset
from stockmesh.optimization.graph import build_business_graph
from stockmesh.optimization.schemas import OptimizationPolicy
from stockmesh.services.analysis import analyze_network_inventory

from test_fresh_demo import _catalog_database


@pytest.fixture
def seeded_network(tmp_path, monkeypatch):
    database = _catalog_database(tmp_path)
    dataset = tmp_path / "optimization-demo"
    generate_fresh_demo_dataset(dataset, as_of_date=date.today(), seed=42)
    seed_fresh_demo_data(database, dataset)
    monkeypatch.setattr("stockmesh.services.analysis._load_model", lambda: (None, "moving_average"))
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "optimizer-test-token")
    return database


@pytest.fixture
def demo_policy():
    return OptimizationPolicy(
        sourcing_radius_km=8,
        transfer_quotes={1001: {"unit": "pack", "price_per_unit_inr": "29.00"}},
        transport_base_inr=0,
        transport_per_km_inr=1,
        platform_fee_rate="0.01",
        minimum_supplier_margin="0.01",
        minimum_receiver_margin="0.01",
        include_demo_data=True,
    )


def _inventory_state(database):
    with database.connection() as connection:
        return [
            tuple(row)
            for query in [
                "SELECT * FROM inventory ORDER BY shop_product_id",
                "SELECT * FROM inventory_movements ORDER BY movement_id",
            ]
            for row in database.execute(connection, query).fetchall()
        ]


def test_service_uses_fresh_fixture_and_leaves_inventory_unchanged(seeded_network, demo_policy):
    before = _inventory_state(seeded_network)
    network = analyze_network_inventory(seeded_network)
    _, result = build_business_graph(network, demo_policy)
    assert result.candidates
    assert all(candidate.demo_only for candidate in result.candidates)
    assert _inventory_state(seeded_network) == before


def test_admin_route_matches_serialized_network_contract(seeded_network, demo_policy):
    from fastapi.testclient import TestClient
    from stockmesh.api.app import create_app

    headers = {"X-Admin-Token": "optimizer-test-token"}
    body = demo_policy.model_dump(mode="json")
    before = _inventory_state(seeded_network)
    with TestClient(create_app(seeded_network)) as client:
        url = "/admin/optimization/candidates"
        assert client.post(url, json=body).status_code == 401
        network = client.get("/admin/network/analysis?horizon_days=7", headers=headers)
        assert network.status_code == 200
        response = client.post(url, json=body, headers=headers)
        assert response.status_code == 200
        _, expected = build_business_graph(network.json(), demo_policy)
        assert response.json() == expected.model_dump(mode="json")
        assert response.json()["candidates"]
        blocked = client.post(url, json={**body, "include_demo_data": False}, headers=headers)
        assert blocked.status_code == 200
        assert blocked.json()["candidates"] == []
        assert client.post(url, json={**body, "horizon_days": 5}, headers=headers).status_code == 422
    assert _inventory_state(seeded_network) == before
