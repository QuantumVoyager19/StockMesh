from datetime import date, timedelta

from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from stockmesh.services.analysis import analyze_network_inventory

from test_inventory_service import make_database


def test_network_payload_has_optimizer_fields_and_blocks_invalid_or_stale_data(
    tmp_path, monkeypatch
):
    database = make_database(tmp_path)
    today = date.today()
    monkeypatch.setattr(
        "stockmesh.services.analysis._load_model",
        lambda: (None, "moving_average"),
    )
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO historical_sales "
            "(shop_product_id, sale_date, quantity_sold, is_synthetic) "
            "VALUES (11, ?, 3, 1)",
            (today.isoformat(),),
        )
    client = TestClient(create_app(database))

    unauthorized = client.get("/admin/network/analysis")
    response = client.get(
        "/admin/network/analysis?horizon_days=7",
        headers={"X-Admin-Token": "test-admin-token"},
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    recommendation = response.json()["recommendations"][0]
    required_fields = {
        "canonical_product_id",
        "shop_id",
        "latitude",
        "longitude",
        "available_stock",
        "transferable_surplus",
        "shortage",
        "procurement_cost",
        "selling_price",
        "predicted_demand",
        "forecast_horizon_days",
        "replenishment_lead_time",
        "forecast_freshness",
        "data_provenance",
        "actionable",
        "non_actionable_reasons",
    }
    assert required_fields.issubset(recommendation)
    assert recommendation["actionable"] is False
    assert "missing_or_invalid_coordinates" in recommendation["non_actionable_reasons"]
    assert recommendation["transfer_recommendation_status"] == (
        "blocked_missing_or_invalid_coordinates"
    )
    key_response = client.post(
        "/admin/shops/1/api-keys",
        headers={"X-Admin-Token": "test-admin-token"},
    )
    csv_response = client.get(
        "/shops/1/exports/analysis?format=csv",
        headers={
            "Authorization": f"Bearer {key_response.json()['api_key']}"
        },
    )
    assert csv_response.status_code == 200
    assert "actionable" in csv_response.text.splitlines()[0]
    assert "non_actionable_reasons" in csv_response.text.splitlines()[0]

    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE shops SET latitude = 18.52, longitude = 73.85 WHERE shop_id = 1",
        )
        database.execute(
            connection,
            "UPDATE historical_sales SET sale_date = ? WHERE shop_product_id = 11",
            ((today - timedelta(days=3)).isoformat(),),
        )
    stale = analyze_network_inventory(database)["recommendations"][0]
    assert stale["actionable"] is False
    assert "stale" in stale["non_actionable_reasons"]
    assert stale["transfer_recommendation_status"] == "blocked_stale"
