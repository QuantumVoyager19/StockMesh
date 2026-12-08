import csv
from pathlib import Path

from stockmesh.db.database import Database, PROJECT_ROOT
from stockmesh.db.migrate import migrate
from stockmesh.preprocessing.product_standardization import normalize_product_name


SAMPLE_DIR = PROJECT_ROOT / "data" / "sample"


def _read_rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _bool(value: str) -> bool:
    return value.strip().casefold() in {"true", "1", "yes"}


def _optional(value: str):
    return value if value not in (None, "") else None


def _synchronize_identity_sequences(database: Database, connection) -> None:
    if database.is_sqlite:
        return

    seeded_identity_columns = (
        ("shops", "shop_id"),
        ("canonical_products", "canonical_product_id"),
        ("shop_products", "shop_product_id"),
        ("inventory_movements", "movement_id"),
        ("incoming_purchases", "purchase_id"),
        ("unmet_demand", "unmet_demand_id"),
    )
    for table, column in seeded_identity_columns:
        maximum = database.execute(
            connection, f'SELECT MAX("{column}") AS max_id FROM "{table}"'
        ).fetchone()["max_id"]
        sequence = database.execute(
            connection,
            "SELECT pg_get_serial_sequence(?, ?)",
            (table, column),
        ).fetchone()["pg_get_serial_sequence"]
        if sequence:
            database.execute(
                connection,
                "SELECT setval(?::regclass, ?, ?)",
                (sequence, maximum or 1, maximum is not None),
            )


def seed_demo_data(
    database: Database | None = None,
    sample_dir: str | Path = SAMPLE_DIR,
) -> dict:
    """Load the labelled synthetic CSV fixture once without clearing existing data."""
    database = database or Database()
    migrate(database)
    sample_dir = Path(sample_dir)

    with database.transaction() as connection:
        existing = database.execute(
            connection, "SELECT COUNT(*) AS count FROM shops"
        ).fetchone()["count"]
        if existing:
            _synchronize_identity_sequences(database, connection)
            return {"seeded": False, "reason": "Database already contains shops"}

        shops = _read_rows(sample_dir / "shops.csv")
        canonical_products = _read_rows(sample_dir / "canonical_products.csv")
        aliases = _read_rows(sample_dir / "product_aliases.csv")
        shop_products = _read_rows(sample_dir / "shop_products.csv")
        inventory = _read_rows(sample_dir / "inventory.csv")
        movements = _read_rows(sample_dir / "inventory_movements.csv")
        purchases = _read_rows(sample_dir / "incoming_purchases.csv")
        sales = _read_rows(sample_dir / "historical_sales.csv")
        unmet = _read_rows(sample_dir / "unmet_demand.csv")
        events = _read_rows(sample_dir / "event_calendar.csv")

        database.executemany(
            connection,
            "INSERT INTO shops "
            "(shop_id, name, city, timezone, latitude, longitude, size_tier) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["shop_id"]), row["name"], row["city"], row["timezone"],
                    row["latitude"], row["longitude"], row["size_tier"],
                )
                for row in shops
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO canonical_products "
            "(canonical_product_id, standard_name, brand, variant, package_size, "
            "package_unit, category, base_unit) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["canonical_product_id"]), row["standard_name"],
                    row["brand"], row["variant"], row["package_size"],
                    row["package_unit"], row["category"], row["base_unit"],
                )
                for row in canonical_products
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO product_aliases "
            "(shop_id, canonical_product_id, alias_text, normalized_alias, is_confirmed) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (
                    int(row["shop_id"]), int(row["canonical_product_id"]),
                    row["alias"], normalize_product_name(row["alias"]),
                    _bool(row["is_confirmed"]),
                )
                for row in aliases
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO shop_products "
            "(shop_product_id, shop_id, canonical_product_id, source_sku, raw_name, "
            "unit, barcode, lead_time_days, reorder_point, selling_price, "
            "procurement_cost) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["shop_product_id"]), int(row["shop_id"]),
                    int(row["canonical_product_id"]), row["source_sku"],
                    row["raw_name"], row["unit"], row["barcode"],
                    int(row["lead_time_days"]), row["reorder_point"],
                    row["selling_price"], row["procurement_cost"],
                )
                for row in shop_products
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO inventory "
            "(shop_product_id, current_stock, reserved_stock, "
            "outstanding_backorders, updated_at) VALUES (?, ?, ?, 0, ?)",
            [
                (
                    int(row["shop_product_id"]), row["current_stock"],
                    row["reserved_stock"], row["updated_at"],
                )
                for row in inventory
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO inventory_movements "
            "(movement_id, shop_product_id, movement_type, quantity_delta, "
            "reserved_delta, idempotency_key, note, occurred_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["movement_id"]), int(row["shop_product_id"]),
                    row["movement_type"], row["quantity_delta"], row["reserved_delta"],
                    _optional(row["idempotency_key"]), row["note"], row["occurred_at"],
                )
                for row in movements
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO incoming_purchases "
            "(purchase_id, shop_id, shop_product_id, order_number, quantity_ordered, "
            "quantity_received, ordered_at, expected_at, status, invoice_number) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["purchase_id"]), int(row["shop_id"]),
                    int(row["shop_product_id"]), row["order_number"],
                    row["quantity_ordered"], row["quantity_received"],
                    row["ordered_at"], row["expected_at"], row["status"],
                    _optional(row["invoice_number"]),
                )
                for row in purchases
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO historical_sales "
            "(shop_product_id, sale_date, quantity_sold, sales_amount, "
            "is_local_event, is_synthetic) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["shop_product_id"]), row["sale_date"],
                    row["quantity_sold"], row["sales_amount"],
                    _bool(row["is_local_event"]), _bool(row["is_synthetic"]),
                )
                for row in sales
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO unmet_demand "
            "(unmet_demand_id, shop_id, shop_product_id, unresolved_product_name, "
            "requested_quantity, fulfilled_quantity, unmet_quantity, occurred_at, "
            "reason, confirmed_shared_id, source, is_synthetic) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(row["unmet_demand_id"]), int(row["shop_id"]),
                    int(row["shop_product_id"]) if row["shop_product_id"] else None,
                    _optional(row["unresolved_product_name"]), row["requested_quantity"],
                    row["fulfilled_quantity"], row["unmet_quantity"], row["occurred_at"],
                    row["reason"], _optional(row["confirmed_shared_id"]), row["source"],
                    _bool(row["is_synthetic"]),
                )
                for row in unmet
            ],
        )
        database.executemany(
            connection,
            "INSERT INTO event_calendar (shop_id, event_date, event_name, is_synthetic) "
            "VALUES (?, ?, ?, ?)",
            [
                (
                    int(row["shop_id"]), row["event_date"], row["event_name"],
                    _bool(row["is_synthetic"]),
                )
                for row in events
            ],
        )
        _synchronize_identity_sequences(database, connection)

    return {
        "seeded": True,
        "shops": len(shops),
        "canonical_products": len(canonical_products),
        "product_aliases": len(aliases),
        "shop_products": len(shop_products),
        "sales": len(sales),
        "unmet_demand_events": len(unmet),
        "calendar_events": len(events),
    }
