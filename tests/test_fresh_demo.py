import csv
from datetime import date, timedelta

import pytest

from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import PRODUCTS, generate_fresh_demo_dataset
from stockmesh.services.analysis import analyze_shop_inventory


def _catalog_database(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'fresh-demo.sqlite').as_posix()}")
    migrate(database)
    with database.transaction() as connection:
        for product in PRODUCTS:
            database.execute(
                connection,
                "INSERT INTO canonical_products "
                "(canonical_product_id, standard_name, brand, variant, package_size, "
                "package_unit, category, base_unit) VALUES (?, ?, ?, ?, ?, ?, ?, 'pack')",
                (
                    product["canonical_product_id"],
                    product["standard_name"],
                    product["brand"],
                    product["variant"],
                    product["package_size"],
                    product["package_unit"],
                    product["category"],
                ),
            )
    return database


def test_fresh_demo_generation_is_reproducible_and_recent(tmp_path):
    anchor = date(2026, 12, 8)
    first = tmp_path / "first"
    second = tmp_path / "second"

    metadata = generate_fresh_demo_dataset(first, as_of_date=anchor, seed=42)
    generate_fresh_demo_dataset(second, as_of_date=anchor, seed=42)

    assert metadata["first_sales_date"] == (anchor - timedelta(days=179)).isoformat()
    assert metadata["historical_days"] == 180
    assert metadata["is_synthetic"] is True
    for path in first.iterdir():
        assert path.read_bytes() == (second / path.name).read_bytes()
    with (first / "historical_sales.csv").open(newline="", encoding="utf-8") as file:
        sales = list(csv.DictReader(file))
    assert len(sales) == 2 * len(PRODUCTS) * 180
    assert {row["sale_date"] for row in sales} == {
        (anchor - timedelta(days=offset)).isoformat() for offset in range(180)
    }
    assert all(row["is_synthetic"] == "true" for row in sales)


def test_seeded_fresh_demo_has_shared_product_surplus_shortage_and_incoming(
    tmp_path, monkeypatch
):
    database = _catalog_database(tmp_path)
    dataset = tmp_path / "fresh-data"
    anchor = date.today()
    generate_fresh_demo_dataset(dataset, as_of_date=anchor, seed=42)
    monkeypatch.setattr(
        "stockmesh.services.analysis._load_model",
        lambda: (None, "moving_average"),
    )

    seeded = seed_fresh_demo_data(database, dataset, today=anchor)
    repeated = seed_fresh_demo_data(database, dataset, today=anchor)

    assert seeded["seeded"] is True
    assert seeded["sales"] == 2 * len(PRODUCTS) * 180
    assert seeded["unmet_demand_events"] == 4
    assert repeated["seeded"] is False
    with database.connection() as connection:
        shops = database.execute(
            connection, "SELECT shop_id, name FROM shops ORDER BY shop_id"
        ).fetchall()
    assert len(shops) == 2
    reports = {
        shop["name"]: analyze_shop_inventory(database, int(shop["shop_id"]))
        for shop in shops
    }
    donor = reports["[SYNTHETIC DEMO] Pune Donor Market"]["products"]
    shortage = reports["[SYNTHETIC DEMO] Pune Shortage Market"]["products"]

    donor_by_canonical = {item["canonical_product_id"]: item for item in donor}
    shortage_by_canonical = {item["canonical_product_id"]: item for item in shortage}
    assert donor_by_canonical.keys() == shortage_by_canonical.keys()
    assert all(item["forecast_freshness"] == "fresh" for item in donor + shortage)
    assert all(item["data_provenance"] == "synthetic" for item in donor + shortage)
    assert any(item["transferable_surplus"] > 0 for item in donor)
    assert any(item["shortage"] > 0 for item in shortage)
    assert any(item["confirmed_incoming_stock"] > 0 for item in shortage)
    for item in donor + shortage:
        assert item["transferable_surplus"] <= item["available_stock"]


def test_seed_rejects_stale_synthetic_dataset_without_writing(tmp_path):
    database = _catalog_database(tmp_path)
    dataset = tmp_path / "stale-data"
    anchor = date(2026, 12, 1)
    generate_fresh_demo_dataset(dataset, as_of_date=anchor)

    with pytest.raises(ValueError, match="not current"):
        seed_fresh_demo_data(database, dataset, today=date(2026, 12, 8))

    with database.connection() as connection:
        count = database.execute(
            connection, "SELECT COUNT(*) AS count FROM shops"
        ).fetchone()["count"]
    assert count == 0
