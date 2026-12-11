import json

from fastapi.testclient import TestClient

import stockmesh.api.app as api_module
from stockmesh.api.app import create_app
from stockmesh.services.inventory import apply_inventory_operation

from test_inventory_service import make_database


def test_api_requires_shop_key_and_limits_access_to_its_shop(tmp_path, monkeypatch):
    database = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    app = create_app(database)
    client = TestClient(app)

    specification = client.get("/openapi.json").json()
    assert specification["components"]["securitySchemes"]["ShopKey"]["scheme"] == "bearer"
    for path in ("/shops/{shop_id}", "/shops/{shop_id}/geo/businesses", "/shops/{shop_id}/analytics",
                 "/shops/{shop_id}/execution/transactions"):
        operation = specification["paths"][path]["get"]
        assert operation["security"] == [{"ShopKey": []}]
        assert not any(param["name"].lower() == "authorization" for param in operation.get("parameters", []))

    unauthorized = client.get("/shops/1")
    assert unauthorized.status_code == 401
    key_response = client.post(
        "/admin/shops/1/api-keys",
        headers={"X-Admin-Token": "test-admin-token"},
    )
    assert key_response.status_code == 200
    api_key = key_response.json()["api_key"]
    headers = {"Authorization": f"Bearer {api_key}"}

    assert client.get("/shops/1", headers=headers).status_code == 200
    assert client.get("/shops/2", headers=headers).status_code == 401
    response = client.post(
        "/shops/1/inventory/11/operations",
        headers=headers,
        json={
            "operation": "sale",
            "quantity": "2",
            "idempotency_key": "api-sale-1",
        },
    )
    assert response.status_code == 200
    assert response.json()["current_stock"] == 8
    assert client.get(
        "/shops/1/inventory/11", headers=headers
    ).json()["available_stock"] == 6


def test_api_voice_requires_explicit_confirmation(tmp_path, monkeypatch):
    database = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    client = TestClient(create_app(database))
    key = client.post(
        "/admin/shops/1/api-keys",
        headers={"X-Admin-Token": "test-admin-token"},
    ).json()["api_key"]
    headers = {"Authorization": f"Bearer {key}"}

    parsed = client.post(
        "/shops/1/voice/parse",
        headers=headers,
        json={"transcript": "Mere paas Amul milk ke bees packet bache hain."},
    )
    assert parsed.status_code == 200
    assert parsed.json()["command"]["requires_confirmation"] is True

    declined = client.post(
        "/shops/1/voice/confirm",
        headers=headers,
        json={
            "shop_product_id": 11,
            "operation": "sale",
            "quantity": "1",
            "unit": "pack",
            "idempotency_key": "voice-1",
            "confirmed": False,
        },
    )
    assert declined.status_code == 409
    assert apply_inventory_operation(database, 11, "sale", 1)["current_stock"] == 9


def test_admin_catalog_and_shopkeeper_product_registration(tmp_path, monkeypatch):
    database = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    client = TestClient(create_app(database))
    admin_headers = {"X-Admin-Token": "test-admin-token"}
    shop = client.post(
        "/admin/shops",
        headers=admin_headers,
        json={"name": "Second Shop", "city": "Pune"},
    ).json()
    canonical = client.post(
        "/admin/catalog/products",
        headers=admin_headers,
        json={
            "standard_name": "Test Oil 1 L",
            "brand": "Brand",
            "variant": "Sunflower",
            "package_size": "1",
            "package_unit": "l",
            "category": "oil",
            "base_unit": "ml",
        },
    )
    assert canonical.status_code == 200
    api_key = client.post(
        f"/admin/shops/{shop['shop_id']}/api-keys",
        headers=admin_headers,
    ).json()
    shop_headers = {"Authorization": f"Bearer {api_key['api_key']}"}

    product = client.post(
        f"/shops/{shop['shop_id']}/products",
        headers=shop_headers,
        json={
            "canonical_product_id": canonical.json()["canonical_product_id"],
            "source_sku": "OIL-1",
            "raw_name": "Test Oil",
            "unit": "bottle",
            "selling_price": "100",
            "procurement_cost": "75",
            "initial_stock": "4",
        },
    )
    assert product.status_code == 200
    assert product.json()["initial_stock"] == 4
    assert client.post(
        f"/admin/shops/{shop['shop_id']}/api-keys/{api_key['api_key_id']}/revoke",
        headers=admin_headers,
    ).json()["revoked"] is True
    assert client.get(
        f"/shops/{shop['shop_id']}/products",
        headers=shop_headers,
    ).status_code == 401


def test_scheduler_lifecycle_starts_and_stops_cleanly(tmp_path, monkeypatch):
    database = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "true")
    monkeypatch.setenv("STOCKMESH_ALERT_INTERVAL_MINUTES", "60")
    app = create_app(database)

    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert app.state.scheduler.running

    assert not app.state.scheduler.running


def test_model_evaluation_exposes_validation_selection_and_supports_old_metadata(
    tmp_path, monkeypatch
):
    database = make_database(tmp_path)
    monkeypatch.setenv("STOCKMESH_ADMIN_TOKEN", "test-admin-token")
    model_directory = tmp_path / "models"
    model_directory.mkdir()
    (model_directory / "metadata.json").write_text(
        json.dumps(
            {
                "selected_method": "xgboost",
                "training_date": "2026-01-01T00:00:00+00:00",
                "synthetic_data_warning": "Synthetic evaluation only.",
                "evaluation": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(api_module, "MODEL_DIRECTORY", model_directory)
    client = TestClient(create_app(database))
    key = client.post(
        "/admin/shops/1/api-keys",
        headers={"X-Admin-Token": "test-admin-token"},
    ).json()["api_key"]

    response = client.get(
        "/shops/1/model-evaluation",
        headers={"Authorization": f"Bearer {key}"},
    )

    assert response.status_code == 200
    assert response.json()["selection_horizon_days"] is None
    assert response.json()["validation_metrics"] is None
