from datetime import date, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from stockmesh.api.app import create_app

from test_optimization_integration import _inventory_state, demo_policy, seeded_network


def test_admin_procurement_uses_phase_2_and_does_not_write(seeded_network, demo_policy):
    headers = {"X-Admin-Token": "optimizer-test-token"}
    today = date.today()
    policy = demo_policy.model_dump(mode="json")
    phase_2 = {
        "policy": policy, "solver": {"name": "cp_sat"},
        "expected_sell_through": {"1001": "0.99"}, "transport_per_unit_km_inr": "0",
    }
    before = _inventory_state(seeded_network)

    def purchase_orders():
        with seeded_network.connection() as connection:
            return seeded_network.execute(
                connection, "SELECT * FROM incoming_purchases ORDER BY purchase_id"
            ).fetchall()

    before_orders = [tuple(row) for row in purchase_orders()]
    with TestClient(create_app(seeded_network)) as client:
        phase_result = client.post("/admin/optimization/allocations", json=phase_2, headers=headers)
        assert phase_result.status_code == 200
        transfer, = phase_result.json()["allocations"]
        receiver = transfer["receiver"]
        shop_id = receiver["shop_id"]
        shop_product_id = receiver["shop_product_id"]
        body = {
            "allocation": phase_2,
            "suppliers": [{
                "supplier_id": "synthetic-wholesale", "provenance": "synthetic",
                "covered_shop_ids": [shop_id], "fixed_delivery_paise": 100, "platform_fee_paise": 0,
                "catalogue": [{
                    "quote_id": "milk-demo", "canonical_product_id": 1001, "unit": "pack",
                    "valid_from": today.isoformat(), "valid_until": (today + timedelta(days=2)).isoformat(),
                    "unit_price_paise": 2500, "available_quantity": "6", "pack_size": "1",
                    "variable_delivery_paise_per_unit": 0, "lead_days": 1,
                }],
            }],
            "budgets": [{"shop_id": shop_id, "budget_paise": 500000}],
            "requirements": [{
                "shop_product_id": shop_product_id, "deadline": (today + timedelta(days=3)).isoformat(),
                "expected_sell_through": "0.99",
            }],
            "allow_synthetic_suppliers": True,
        }
        url = "/admin/optimization/procurement"
        assert client.post(url, json=body).status_code == 401
        assert client.post(url, json={**body, "budgets": [{}]}, headers=headers).status_code == 422
        response = client.post(url, json=body, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "OPTIMAL"
        assert result["conditional_on_proposed_transfers"] and result["demo_only"]
        assert result["landed_paise"] == 15100
        row = next(row for row in result["shortages"] if row["snapshot"]["shop_product_id"] == shop_product_id)
        assert Decimal(row["proposed_transfer_quantity"]) == Decimal(transfer["quantity"])
        assert Decimal(row["procurement_quantity"]) == 6
        assert Decimal(row["unfulfilled_quantity"]) == Decimal(row["remaining_after_proposed_transfers"]) - 6
        assert Decimal(row["confirmed_incoming_quantity"]) > 0
    assert _inventory_state(seeded_network) == before
    assert [tuple(row) for row in purchase_orders()] == before_orders
