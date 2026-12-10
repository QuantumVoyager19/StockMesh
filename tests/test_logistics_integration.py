from datetime import date, timedelta

from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from stockmesh.optimization.logistics_schemas import LogisticsRequest

from test_logistics import request_data, stop
from test_optimization_integration import _inventory_state, seeded_network
from test_procurement import quote, supplier


def test_admin_logistics_proposes_both_sources_and_keeps_database_read_only(seeded_network):
    headers = {"X-Admin-Token": "optimizer-test-token"}
    today = date.today()

    def orders():
        with seeded_network.connection() as connection:
            return [
                tuple(row) for row in seeded_network.execute(
                    connection, "SELECT * FROM incoming_purchases ORDER BY purchase_id"
                ).fetchall()
            ]

    before, incoming = _inventory_state(seeded_network), orders()
    with TestClient(create_app(seeded_network)) as client:
        network = client.get("/admin/network/analysis", headers=headers).json()
        rows = [row for row in network["recommendations"] if row["canonical_product_id"] == 1001]
        donor = next(row for row in rows if row["transferable_surplus"] > 0)
        buyer = next(row for row in rows if row["shortage"] > 0)
        terms = supplier(
            fixed_delivery_paise=700,
            coverage=[buyer["shop_id"]], catalogue=[quote(
                valid_from=today, valid_until=today + timedelta(days=3), available_quantity=6,
                unit_price_paise=2500,
            )],
        )
        payload = request_data([], [terms])
        payload["planning_start"] = f"{today}T08:00:00+05:30"
        payload["procurement"]["allocation"]["policy"].update(
            include_demo_data=True, sourcing_radius_km=8,
            transfer_quotes={1001: {"unit": "pack", "price_per_unit_inr": "29"}},
        )
        payload["procurement"]["allocation"]["expected_sell_through"] = {1001: "0.99"}
        payload["procurement"]["requirements"] = [{
            "shop_product_id": buyer["shop_product_id"], "deadline": today + timedelta(days=3),
            "expected_sell_through": "0.99",
        }]
        payload["procurement"]["budgets"] = [{"shop_id": buyer["shop_id"], "budget_paise": 500000}]
        payload["locations"]["depot"] = {"latitude": donor["latitude"], "longitude": donor["longitude"]}
        payload["locations"]["supplier:wholesale"] = payload["locations"]["depot"]
        payload["stop_terms"][f"shop:{donor['shop_id']}"] = {"pickup": stop()}
        payload["stop_terms"][f"shop:{buyer['shop_id']}"] = {"delivery": stop()}
        for vehicle in payload["fleet"]:
            vehicle.update(capacity_grams=40000, capacity_ml=40000)
        body = LogisticsRequest.model_validate(payload).model_dump(mode="json")
        url = "/admin/optimization/logistics"
        assert client.post(url, json=body).status_code == 401
        assert client.post(url, json={**body, "fleet": []}, headers=headers).status_code == 422
        response = client.post(url, json=body, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] in {"FEASIBLE", "OPTIMAL"}, result
        assert {item["source"] for item in result["shipments"]} == {"transfer", "procurement"}
        assert not result["unscheduled"], result
        assert all(item["state"] == "proposed" for item in result["shipments"])
        assert sum(len(route["charges"]) for route in result["routes"]) == 2
        assert all(route["road_geometry"] is None for route in result["routes"])
    assert before == _inventory_state(seeded_network)
    assert incoming == orders()
