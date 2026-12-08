import csv
import json
from datetime import date
from pathlib import Path

from stockmesh.db.database import Database, PROJECT_ROOT
from stockmesh.db.migrate import migrate


FRESH_DEMO_DIR = PROJECT_ROOT / "data" / "fresh_demo"
MAX_SEED_AGE_DAYS = 2


def _read_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _as_bool(value: str) -> bool:
    return value.strip().casefold() in {"true", "1", "yes"}


def seed_fresh_demo_data(
    database: Database | None = None,
    dataset_dir: str | Path = FRESH_DEMO_DIR,
    *,
    today: date | None = None,
) -> dict:
    """Add the separate, synthetic fresh demo without modifying existing records."""
    database = database or Database()
    migrate(database)
    source = Path(dataset_dir)
    metadata = json.loads((source / "metadata.json").read_text(encoding="utf-8"))
    anchor = date.fromisoformat(metadata["as_of_date"])
    current_day = today or date.today()
    age = (current_day - anchor).days
    if not metadata.get("is_synthetic"):
        raise ValueError("Fresh demo dataset must be explicitly labelled synthetic")
    if metadata.get("historical_days") != 180:
        raise ValueError("Fresh demo dataset must contain exactly 180 days")
    if age < 0 or age > MAX_SEED_AGE_DAYS:
        raise ValueError(
            "Fresh demo dataset is not current; regenerate it with "
            "scripts/generate_fresh_demo_data.py before seeding"
        )

    shops = _read_csv(source / "shops.csv")
    products = _read_csv(source / "shop_products.csv")
    inventory = _read_csv(source / "inventory.csv")
    sales = _read_csv(source / "historical_sales.csv")
    unmet = _read_csv(source / "unmet_demand.csv")
    purchases = _read_csv(source / "incoming_purchases.csv")
    expected_shop_names = {row["name"] for row in shops}
    if not shops or any(not _as_bool(row["is_synthetic"]) for row in shops):
        raise ValueError("Every fresh demo shop must be labelled synthetic")
    if any(not _as_bool(row["is_synthetic"]) for row in sales + inventory):
        raise ValueError("Every fresh demo sale and inventory row must be synthetic")
    if any(not _as_bool(row["is_synthetic"]) for row in unmet + purchases):
        raise ValueError("Every fresh demo order and unmet-demand row must be synthetic")

    with database.transaction() as connection:
        existing = database.execute(
            connection,
            "SELECT shop_id, name FROM shops WHERE name IN "
            f"({', '.join('?' for _ in expected_shop_names)})",
            tuple(expected_shop_names),
        ).fetchall()
        if existing:
            if {row["name"] for row in existing} == expected_shop_names:
                return {
                    "seeded": False,
                    "reason": "Fresh demonstration shops already exist",
                    "shop_ids": [int(row["shop_id"]) for row in existing],
                    "as_of_date": anchor.isoformat(),
                }
            raise ValueError(
                "Only part of the fresh demo already exists; no rows were changed"
            )

        canonical_rows = database.execute(
            connection,
            "SELECT canonical_product_id, standard_name FROM canonical_products",
        ).fetchall()
        canonical_ids = {
            row["standard_name"]: int(row["canonical_product_id"])
            for row in canonical_rows
        }
        missing_names = sorted(
            {row["standard_name"] for row in products} - canonical_ids.keys()
        )
        if missing_names:
            raise ValueError(
                "Seed the base catalogue before the fresh demo; missing canonical "
                f"products: {', '.join(missing_names)}"
            )

        shop_ids = {}
        for row in shops:
            cursor = database.execute(
                connection,
                "INSERT INTO shops "
                "(name, city, timezone, latitude, longitude, size_tier) "
                "VALUES (?, ?, ?, ?, ?, ?) RETURNING shop_id",
                (
                    row["name"],
                    row["city"],
                    row["timezone"],
                    row["latitude"],
                    row["longitude"],
                    row["size_tier"],
                ),
            )
            shop_ids[row["demo_key"]] = int(cursor.fetchone()["shop_id"])

        shop_product_ids = {}
        product_by_key = {
            (row["demo_key"], int(row["canonical_product_id"])): row
            for row in products
        }
        for key, row in product_by_key.items():
            shop_id = shop_ids[row["demo_key"]]
            cursor = database.execute(
                connection,
                "INSERT INTO shop_products "
                "(shop_id, canonical_product_id, source_sku, raw_name, unit, "
                "lead_time_days, reorder_point, selling_price, procurement_cost) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING shop_product_id",
                (
                    shop_id,
                    canonical_ids[row["standard_name"]],
                    row["source_sku"],
                    row["raw_name"],
                    row["unit"],
                    int(row["lead_time_days"]),
                    row["reorder_point"],
                    row["selling_price"],
                    row["procurement_cost"],
                ),
            )
            shop_product_ids[key] = int(cursor.fetchone()["shop_product_id"])

        for row in inventory:
            product_id = shop_product_ids[
                (row["demo_key"], int(row["canonical_product_id"]))
            ]
            stock = row["current_stock"]
            reserved = row["reserved_stock"]
            database.execute(
                connection,
                "INSERT INTO inventory "
                "(shop_product_id, current_stock, reserved_stock, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (product_id, stock, reserved, row["updated_at"]),
            )
            database.execute(
                connection,
                "INSERT INTO inventory_movements "
                "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
                "idempotency_key, note, occurred_at) "
                "VALUES (?, 'initial_stock', ?, 0, ?, ?, ?)",
                (
                    product_id,
                    stock,
                    f"fresh-demo-initial-{product_id}",
                    "Synthetic fresh demo opening inventory",
                    row["updated_at"],
                ),
            )
            if float(reserved) > 0:
                database.execute(
                    connection,
                    "INSERT INTO inventory_movements "
                    "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
                    "idempotency_key, note, occurred_at) "
                    "VALUES (?, 'reservation', 0, ?, ?, ?, ?)",
                    (
                        product_id,
                        reserved,
                        f"fresh-demo-reserved-{product_id}",
                        "Synthetic fresh demo reservation",
                        row["updated_at"],
                    ),
                )

        for row in sales:
            product_id = shop_product_ids[
                (row["demo_key"], int(row["canonical_product_id"]))
            ]
            database.execute(
                connection,
                "INSERT INTO historical_sales "
                "(shop_product_id, sale_date, quantity_sold, sales_amount, "
                "is_local_event, is_synthetic) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    product_id,
                    row["sale_date"],
                    row["quantity_sold"],
                    row["sales_amount"],
                    _as_bool(row["is_local_event"]),
                    _as_bool(row["is_synthetic"]),
                ),
            )

        for row in unmet:
            shop_id = shop_ids[row["demo_key"]]
            product_id = shop_product_ids[
                (row["demo_key"], int(row["canonical_product_id"]))
            ]
            database.execute(
                connection,
                "INSERT INTO unmet_demand "
                "(shop_id, shop_product_id, requested_quantity, fulfilled_quantity, "
                "unmet_quantity, occurred_at, reason, source, is_synthetic) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    shop_id,
                    product_id,
                    row["requested_quantity"],
                    row["fulfilled_quantity"],
                    row["unmet_quantity"],
                    row["occurred_at"],
                    row["reason"],
                    row["source"],
                    _as_bool(row["is_synthetic"]),
                ),
            )

        for row in purchases:
            product_id = shop_product_ids[
                (row["demo_key"], int(row["canonical_product_id"]))
            ]
            database.execute(
                connection,
                "INSERT INTO incoming_purchases "
                "(shop_id, shop_product_id, order_number, quantity_ordered, "
                "quantity_received, ordered_at, expected_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    shop_ids[row["demo_key"]],
                    product_id,
                    row["order_number"],
                    row["quantity_ordered"],
                    row["quantity_received"],
                    row["ordered_at"],
                    row["expected_at"],
                    row["status"],
                ),
            )

    return {
        "seeded": True,
        "as_of_date": anchor.isoformat(),
        "shops": len(shops),
        "shop_ids": list(shop_ids.values()),
        "canonical_products": len({row["canonical_product_id"] for row in products}),
        "shop_products": len(products),
        "sales": len(sales),
        "unmet_demand_events": len(unmet),
        "confirmed_incoming_orders": len(purchases),
        "synthetic": True,
    }
