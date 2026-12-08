import csv
from pathlib import Path


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"


def read_csv(name):
    with (SAMPLE_DIR / name).open("r", encoding="utf-8-sig", newline="") as file:
        yield from csv.DictReader(file)


def test_synthetic_dataset_has_requested_scale_and_reconciles_inventory():
    shops = list(read_csv("shops.csv"))
    canonical_products = list(read_csv("canonical_products.csv"))
    shop_products = list(read_csv("shop_products.csv"))
    assert len(shops) == 10
    assert len(canonical_products) == 50
    assert len(shop_products) == 500
    assert all(row["is_synthetic"] == "true" for row in shops)

    ending_inventory = {
        int(row["shop_product_id"]): (
            float(row["current_stock"]),
            float(row["reserved_stock"]),
        )
        for row in read_csv("inventory.csv")
    }
    ledger_stock = {}
    ledger_reserved = {}
    sales_rows = 0
    for row in read_csv("inventory_movements.csv"):
        product_id = int(row["shop_product_id"])
        ledger_stock[product_id] = ledger_stock.get(product_id, 0.0) + float(
            row["quantity_delta"]
        )
        ledger_reserved[product_id] = ledger_reserved.get(product_id, 0.0) + float(
            row["reserved_delta"]
        )
        assert ledger_stock[product_id] >= -1e-9
        assert ledger_reserved[product_id] >= -1e-9
        assert ledger_reserved[product_id] <= ledger_stock[product_id] + 1e-9
        sales_rows += row["movement_type"] == "sale"

    assert sales_rows > 0
    for product_id, (current, reserved) in ending_inventory.items():
        assert abs(ledger_stock[product_id] - current) < 1e-9
        assert abs(ledger_reserved[product_id] - reserved) < 1e-9
    assert sum(1 for _ in read_csv("historical_sales.csv")) == 90_000
    assert sum(1 for _ in read_csv("simulated_demand.csv")) == 90_000
