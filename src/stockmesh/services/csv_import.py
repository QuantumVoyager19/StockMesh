import csv
import hashlib
import io
from decimal import Decimal
from pathlib import Path

import pandas as pd

from stockmesh.db.database import Database, PROJECT_ROOT
from stockmesh.ingestion.csv_loader import validate_csv_bytes
from stockmesh.preprocessing.units import convert_quantity
from stockmesh.services.inventory import IdempotencyConflict, InventoryNotFound


MAX_CSV_BYTES = 10 * 1024 * 1024
QUARANTINE_DIR = PROJECT_ROOT / "data" / "quarantine"


def _write_quarantine(shop_id: int, file_hash: str, rows: list[dict]) -> str | None:
    if not rows:
        return None
    directory = QUARANTINE_DIR / f"shop-{shop_id}"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{file_hash}.csv"
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def import_sales_csv(database: Database, shop_id: int, content: bytes) -> dict:
    if len(content) > MAX_CSV_BYTES:
        raise ValueError(f"CSV file exceeds the {MAX_CSV_BYTES // (1024 * 1024)} MB limit")
    file_hash = hashlib.sha256(content).hexdigest()
    headers = [
        header.strip()
        for header in next(csv.reader(io.StringIO(content.decode("utf-8-sig"))), [])
    ]
    initial = validate_csv_bytes(
        content,
        required_columns=["source_sku", "sale_date", "quantity_sold"],
        quantity_columns=["quantity_sold"],
        optional_quantity_columns=["sales_amount"] if "sales_amount" in headers else [],
        date_columns=["sale_date"],
        unit_columns=["unit"] if "unit" in headers else [],
        unique_by=["source_sku", "sale_date"],
    )
    rejected_rows = [
        {
            key: "" if pd.isna(value) else value
            for key, value in row.items()
        }
        for row in initial.rejected_rows.to_dict("records")
    ]

    accepted_rows = []
    with database.transaction() as connection:
        shop = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        duplicate_file = database.execute(
            connection,
            "SELECT csv_import_id FROM csv_imports "
            "WHERE shop_id = ? AND file_sha256 = ?",
            (shop_id, file_hash),
        ).fetchone()
        if duplicate_file is not None:
            raise IdempotencyConflict("This CSV file has already been imported")

        for row in initial.valid_rows.to_dict("records"):
            source_sku = str(row["source_sku"]).strip()
            product = database.execute(
                connection,
                "SELECT shop_product_id, unit, selling_price "
                "FROM shop_products WHERE shop_id = ? AND source_sku = ?",
                (shop_id, source_sku),
            ).fetchone()
            if product is None:
                rejected_rows.append(
                    {**row, "validation_errors": "source_sku: no product in this shop"}
                )
                continue

            quantity = Decimal(str(row["quantity_sold"]))
            if "unit" in initial.valid_rows.columns:
                try:
                    quantity = convert_quantity(quantity, row["unit"], product["unit"])
                except ValueError as error:
                    rejected_rows.append(
                        {**row, "validation_errors": f"unit: {error}"}
                    )
                    continue
            existing_sale = database.execute(
                connection,
                "SELECT sale_id FROM historical_sales "
                "WHERE shop_product_id = ? AND sale_date = ?",
                (product["shop_product_id"], row["sale_date"]),
            ).fetchone()
            if existing_sale is not None:
                rejected_rows.append(
                    {
                        **row,
                        "validation_errors": "sale_date: product already has a record for this day",
                    }
                )
                continue

            amount = row.get("sales_amount")
            sales_amount = None if pd.isna(amount) else Decimal(str(amount))
            if sales_amount is None:
                sales_amount = quantity * Decimal(str(product["selling_price"]))
            database.execute(
                connection,
                "INSERT INTO historical_sales "
                "(shop_product_id, sale_date, quantity_sold, sales_amount, is_synthetic) "
                "VALUES (?, ?, ?, ?, FALSE)",
                (
                    product["shop_product_id"],
                    row["sale_date"],
                    quantity,
                    sales_amount,
                ),
            )
            accepted_rows.append(row)

        quarantine_path = _write_quarantine(shop_id, file_hash, rejected_rows)
        status = (
            "accepted"
            if not rejected_rows
            else "partial"
            if accepted_rows
            else "quarantined"
        )
        database.execute(
            connection,
            "INSERT INTO csv_imports "
            "(shop_id, file_sha256, status, accepted_rows, rejected_rows) "
            "VALUES (?, ?, ?, ?, ?)",
            (shop_id, file_hash, status, len(accepted_rows), len(rejected_rows)),
        )

    return {
        "shop_id": shop_id,
        "status": status,
        "accepted_rows": len(accepted_rows),
        "rejected_rows": len(rejected_rows),
        "quarantine_file": quarantine_path,
        "validation_errors": [
            row.get("validation_errors", "")
            for row in rejected_rows[:20]
        ],
    }
