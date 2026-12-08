import csv

from stockmesh.services.csv_import import import_sales_csv

from test_inventory_service import make_database


def test_csv_import_accepts_valid_rows_and_quarantines_unknown_products(
    tmp_path, monkeypatch
):
    database = make_database(tmp_path)
    with database.transaction() as connection:
        database.execute(
            connection,
            "UPDATE shop_products SET source_sku = 'SKU-1' WHERE shop_product_id = 11",
        )
    import_directory = tmp_path / "quarantine"
    monkeypatch.setattr("stockmesh.services.csv_import.QUARANTINE_DIR", import_directory)
    content = (
        "source_sku,sale_date,quantity_sold,unit,sales_amount\n"
        "SKU-1,2026-05-01,2,pack,20\n"
        "UNKNOWN,2026-05-01,1,pack,\n"
    ).encode()

    result = import_sales_csv(database, 1, content)

    assert result["status"] == "partial"
    assert result["accepted_rows"] == 1
    assert result["rejected_rows"] == 1
    assert result["quarantine_file"]
    with open(result["quarantine_file"], newline="", encoding="utf-8") as file:
        quarantined = list(csv.DictReader(file))
    assert quarantined[0]["source_sku"] == "UNKNOWN"
    with database.connection() as connection:
        sales = database.execute(
            connection,
            "SELECT quantity_sold, sales_amount, is_synthetic "
            "FROM historical_sales WHERE shop_product_id = 11",
        ).fetchone()
    assert sales["quantity_sold"] == 2
    assert sales["sales_amount"] == 20
    assert sales["is_synthetic"] == 0

