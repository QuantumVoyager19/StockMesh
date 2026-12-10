from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stockmesh.api.app import create_app

from test_optimization_integration import _inventory_state, demo_policy, seeded_network


@pytest.mark.parametrize("solver", ("greedy", "minimum_cost_flow", "cp_sat"))
def test_allocation_api_authentication_validation_and_read_only(seeded_network, demo_policy, solver):
    headers = {"X-Admin-Token": "optimizer-test-token"}
    url = "/admin/optimization/allocations"
    policy = demo_policy.model_copy(update={"transport_per_km_inr": Decimal(0)})
    request = {
        "policy": policy.model_dump(mode="json"),
        "solver": {"name": solver},
        "expected_sell_through": {"1001": "0.99"},
        "transport_per_unit_km_inr": "0.25",
    }
    before = _inventory_state(seeded_network)
    with TestClient(create_app(seeded_network)) as client:
        assert client.post(url, json=request).status_code == 401
        incomplete = {key: value for key, value in request.items() if key != "transport_per_unit_km_inr"}
        assert client.post(url, json=incomplete, headers=headers).status_code == 422
        response = client.post(url, json=request, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == ("FEASIBLE" if solver == "greedy" else "OPTIMAL")
        assert result["solver"] == solver
        item, = result["allocations"]
        assert Decimal(item["quantity"]) > 0
        assert item["supplier"]["canonical_product_id"] == 1001
        assert item["supplier"]["forecast_freshness"] == "fresh"
        assert item["receiver"]["data_provenance"] == "synthetic"
        assert item["demo_only"] is True
        assert item["status"] == "pending_both_approvals"
        assert result["diagnostics"]["rejected_candidates"]  # Unquoted fixture products.
        assert result["diagnostics"]["unverified_delivery"]
        phase_one = client.post(
            "/admin/optimization/candidates", json=policy.model_dump(mode="json"), headers=headers
        )
        assert phase_one.status_code == 200
        assert Decimal(item["quantity"]) == Decimal(phase_one.json()["candidates"][0]["quantity"])
    assert _inventory_state(seeded_network) == before
