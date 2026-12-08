import csv
import json
import random
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path


PRODUCTS = (
    {
        "canonical_product_id": 1001,
        "standard_name": "Amul Taaza Milk 500 ml",
        "brand": "Amul",
        "variant": "Taaza Milk",
        "package_size": 500,
        "package_unit": "ml",
        "category": "dairy",
        "selling_price": 32.0,
        "procurement_cost": 27.0,
        "average_daily_demand": 8.0,
    },
    {
        "canonical_product_id": 1004,
        "standard_name": "Mother Dairy Toned Milk 500 ml",
        "brand": "Mother Dairy",
        "variant": "Toned Milk",
        "package_size": 500,
        "package_unit": "ml",
        "category": "dairy",
        "selling_price": 31.0,
        "procurement_cost": 26.0,
        "average_daily_demand": 5.0,
    },
    {
        "canonical_product_id": 1021,
        "standard_name": "Fortune Sunflower Oil 1000 ml",
        "brand": "Fortune",
        "variant": "Sunflower Oil",
        "package_size": 1000,
        "package_unit": "ml",
        "category": "cooking_oil",
        "selling_price": 148.0,
        "procurement_cost": 129.0,
        "average_daily_demand": 2.0,
    },
)

SHOPS = (
    {
        "demo_key": "pune_donor",
        "name": "[SYNTHETIC DEMO] Pune Donor Market",
        "city": "Pune",
        "timezone": "Asia/Kolkata",
        "latitude": 18.5204,
        "longitude": 73.8567,
        "size_tier": "medium",
        "is_synthetic": "true",
    },
    {
        "demo_key": "pune_shortage",
        "name": "[SYNTHETIC DEMO] Pune Shortage Market",
        "city": "Pune",
        "timezone": "Asia/Kolkata",
        "latitude": 18.5314,
        "longitude": 73.8446,
        "size_tier": "small",
        "is_synthetic": "true",
    },
)

INDIA_TZ = timezone(timedelta(hours=5, minutes=30))


def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        raise ValueError(f"Cannot write an empty demo dataset file: {path.name}")
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def generate_fresh_demo_dataset(
    output_dir: str | Path,
    *,
    as_of_date: date | None = None,
    seed: int = 20261208,
) -> dict:
    """Write a reproducible synthetic dataset anchored to a chosen current date."""
    anchor = as_of_date or date.today()
    if not isinstance(anchor, date):
        raise TypeError("as_of_date must be a datetime.date")
    first_day = anchor - timedelta(days=179)
    rng = random.Random(seed)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)

    shop_products = []
    inventory = []
    sales = []
    unmet_demand = []
    purchases = []
    for shop in SHOPS:
        is_donor = shop["demo_key"] == "pune_donor"
        for product in PRODUCTS:
            canonical_id = product["canonical_product_id"]
            average = product["average_daily_demand"] * (
                1.0 if is_donor else 0.9
            )
            lead_time = 3 + canonical_id % 3
            shop_products.append(
                {
                    "demo_key": shop["demo_key"],
                    "canonical_product_id": canonical_id,
                    "standard_name": product["standard_name"],
                    "source_sku": f"FRESH-{shop['demo_key']}-{canonical_id}",
                    "raw_name": product["standard_name"],
                    "unit": "pack",
                    "lead_time_days": lead_time,
                    "reorder_point": round(average * lead_time * 1.2, 2),
                    "selling_price": product["selling_price"],
                    "procurement_cost": product["procurement_cost"],
                    "is_synthetic": "true",
                }
            )

            physical_stock = (
                round(average * 14)
                if is_donor
                else max(1, round(average * 0.25))
            )
            reserved_stock = max(0, round(physical_stock * 0.05)) if is_donor else 0
            inventory.append(
                {
                    "demo_key": shop["demo_key"],
                    "canonical_product_id": canonical_id,
                    "current_stock": physical_stock,
                    "reserved_stock": reserved_stock,
                    "updated_at": datetime.combine(
                        anchor, time(9), tzinfo=INDIA_TZ
                    ).isoformat(),
                    "is_synthetic": "true",
                }
            )

            for offset in range(180):
                current_day = first_day + timedelta(days=offset)
                weekend_factor = 1.15 if current_day.weekday() >= 5 else 1.0
                seasonal_factor = 1.0 + 0.06 * (
                    (offset % 30) / 30.0
                )
                expected = average * weekend_factor * seasonal_factor
                quantity = max(
                    0,
                    round(rng.gauss(expected, max(0.65, expected ** 0.5 * 0.3))),
                )
                sales.append(
                    {
                        "demo_key": shop["demo_key"],
                        "canonical_product_id": canonical_id,
                        "sale_date": current_day.isoformat(),
                        "quantity_sold": quantity,
                        "sales_amount": f"{quantity * product['selling_price']:.2f}",
                        "is_local_event": "false",
                        "is_synthetic": "true",
                    }
                )

            if not is_donor:
                event_offsets = {
                    1001: (1, 0),
                    1004: (2,),
                    1021: (1,),
                }[canonical_id]
                for event_index, days_ago in enumerate(event_offsets, start=1):
                    occurred = anchor - timedelta(days=days_ago)
                    quantity = event_index + 1
                    unmet_demand.append(
                        {
                            "demo_key": shop["demo_key"],
                            "canonical_product_id": canonical_id,
                            "requested_quantity": quantity,
                            "fulfilled_quantity": 0,
                            "unmet_quantity": quantity,
                            "occurred_at": datetime.combine(
                                occurred, time(11), tzinfo=INDIA_TZ
                            ).isoformat(),
                            "reason": "out_of_stock",
                            "source": "synthetic_fresh_demo",
                            "is_synthetic": "true",
                        }
                    )

                order_quantity = max(4, round(average * 1.5))
                ordered_at = anchor - timedelta(days=1)
                expected_at = anchor + timedelta(days=2)
                purchases.append(
                    {
                        "demo_key": shop["demo_key"],
                        "canonical_product_id": canonical_id,
                        "order_number": (
                            f"SYNTHETIC-DEMO-{shop['demo_key']}-{canonical_id}"
                        ),
                        "quantity_ordered": order_quantity,
                        "quantity_received": 0,
                        "ordered_at": datetime.combine(
                            ordered_at, time(10), tzinfo=INDIA_TZ
                        ).isoformat(),
                        "expected_at": datetime.combine(
                            expected_at, time(10), tzinfo=INDIA_TZ
                        ).isoformat(),
                        "status": "confirmed",
                        "is_synthetic": "true",
                    }
                )

    metadata = {
        "dataset_name": "stockmesh_fresh_demonstration",
        "dataset_version": 1,
        "is_synthetic": True,
        "seed": seed,
        "as_of_date": anchor.isoformat(),
        "first_sales_date": first_day.isoformat(),
        "historical_days": 180,
        "shops": len(SHOPS),
        "canonical_products": len(PRODUCTS),
        "shop_products": len(shop_products),
        "sales_rows": len(sales),
        "unmet_demand_events": len(unmet_demand),
        "confirmed_incoming_orders": len(purchases),
    }
    (output / "metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    _write_csv(output / "shops.csv", list(SHOPS))
    _write_csv(output / "shop_products.csv", shop_products)
    _write_csv(output / "inventory.csv", inventory)
    _write_csv(output / "historical_sales.csv", sales)
    _write_csv(output / "unmet_demand.csv", unmet_demand)
    _write_csv(output / "incoming_purchases.csv", purchases)
    return metadata
