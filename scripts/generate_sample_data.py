import csv
import math
import random
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path


OUTPUT_DIR = Path(__file__).resolve().parents[1] / "data" / "sample"
SEED = 20261207
FIRST_DAY = date(2026, 1, 1)
DAY_COUNT = 180
INDIA_TZ = timezone(timedelta(hours=5, minutes=30))

SHOP_PROFILES = [
    ("Pune", "small", 0.65, 18.5204, 73.8567),
    ("Mumbai", "large", 1.45, 19.0760, 72.8777),
    ("Nashik", "medium", 0.95, 19.9975, 73.7898),
    ("Pune", "medium", 1.05, 18.5314, 73.8446),
    ("Thane", "large", 1.30, 19.2183, 72.9781),
    ("Mumbai", "small", 0.70, 19.1136, 72.8697),
    ("Nagpur", "medium", 0.90, 21.1458, 79.0882),
    ("Kolhapur", "small", 0.60, 16.7050, 74.2433),
    ("Aurangabad", "medium", 0.85, 19.8762, 75.3433),
    ("Solapur", "large", 1.20, 17.6599, 75.9064),
]

# Each item is (brand, variant, package size, size unit, selling price,
# procurement cost, average daily packages sold).
FAMILIES = [
    ("dairy", [
        ("Amul", "Taaza Milk", 500, "ml", 32, 27, 8),
        ("Amul", "Gold Milk", 500, "ml", 35, 29, 6),
        ("Amul", "Taaza Milk", 1000, "ml", 62, 53, 5),
        ("Mother Dairy", "Toned Milk", 500, "ml", 31, 26, 5),
        ("Mother Dairy", "Full Cream Milk", 1000, "ml", 68, 58, 3),
    ]),
    ("grains", [
        ("India Gate", "Basmati Rice", 1000, "g", 145, 123, 3),
        ("India Gate", "Classic Basmati Rice", 5000, "g", 620, 535, 1),
        ("Kohinoor", "Basmati Rice", 1000, "g", 132, 112, 2),
        ("Daawat", "Rozana Basmati Rice", 5000, "g", 455, 390, 1),
        ("Local Harvest", "Kolam Rice", 1000, "g", 78, 64, 4),
    ]),
    ("flour", [
        ("Aashirvaad", "Whole Wheat Atta", 1000, "g", 68, 57, 3),
        ("Aashirvaad", "Whole Wheat Atta", 5000, "g", 285, 245, 2),
        ("Pillsbury", "Chakki Fresh Atta", 1000, "g", 72, 60, 2),
        ("Pillsbury", "Chakki Fresh Atta", 5000, "g", 310, 268, 1),
        ("Local Harvest", "Whole Wheat Atta", 5000, "g", 230, 195, 2),
    ]),
    ("pulses", [
        ("Tata Sampann", "Toor Dal", 1000, "g", 185, 157, 2),
        ("Tata Sampann", "Chana Dal", 1000, "g", 112, 94, 2),
        ("Fortune", "Moong Dal", 1000, "g", 138, 116, 2),
        ("Fortune", "Masoor Dal", 1000, "g", 108, 91, 2),
        ("Local Harvest", "Toor Dal", 1000, "g", 155, 130, 1),
    ]),
    ("cooking_oil", [
        ("Fortune", "Sunflower Oil", 1000, "ml", 148, 129, 2),
        ("Fortune", "Sunflower Oil", 5000, "ml", 690, 612, 1),
        ("Saffola", "Gold Oil", 1000, "ml", 175, 151, 1),
        ("Freedom", "Refined Sunflower Oil", 1000, "ml", 142, 123, 2),
        ("Fortune", "Soybean Oil", 1000, "ml", 139, 120, 1),
    ]),
    ("grocery", [
        ("Tata", "Iodized Salt", 1000, "g", 28, 21, 4),
        ("Tata", "Iodized Salt", 500, "g", 15, 11, 3),
        ("Local Harvest", "White Sugar", 1000, "g", 48, 41, 5),
        ("Local Harvest", "Jaggery Powder", 500, "g", 42, 34, 1),
        ("Tata Sampann", "Poha", 500, "g", 52, 43, 2),
    ]),
    ("eggs", [
        ("Local Farm", "White Eggs", 6, "piece", 48, 39, 3),
        ("Local Farm", "White Eggs", 12, "piece", 92, 76, 2),
        ("Eggoz", "Farm Fresh Eggs", 6, "piece", 72, 59, 1),
        ("Eggoz", "Brown Eggs", 6, "piece", 84, 69, 1),
        ("Local Farm", "Brown Eggs", 12, "piece", 108, 90, 1),
    ]),
    ("personal_care", [
        ("Dove", "Cream Beauty Bathing Bar", 100, "g", 58, 48, 2),
        ("Dove", "Cream Beauty Bathing Bar", 50, "g", 32, 26, 2),
        ("Lifebuoy", "Total Soap", 100, "g", 36, 29, 3),
        ("Lux", "Velvet Touch Soap", 100, "g", 38, 31, 2),
        ("Pears", "Pure and Gentle Soap", 100, "g", 62, 51, 1),
    ]),
    ("beverages", [
        ("Bisleri", "Packaged Water", 1000, "ml", 20, 13, 7),
        ("Bisleri", "Packaged Water", 500, "ml", 10, 6, 9),
        ("Kinley", "Packaged Water", 1000, "ml", 20, 13, 4),
        ("Aquafina", "Packaged Water", 1000, "ml", 20, 13, 3),
        ("Coca-Cola", "Coke Bottle", 750, "ml", 40, 31, 3),
    ]),
    ("tea", [
        ("Tata Tea", "Gold Tea", 250, "g", 155, 129, 2),
        ("Tata Tea", "Agni Tea", 250, "g", 78, 64, 2),
        ("Wagh Bakri", "Premium Tea", 250, "g", 145, 121, 2),
        ("Red Label", "Natural Care Tea", 250, "g", 130, 108, 1),
        ("Tata Tea", "Premium Tea", 500, "g", 245, 207, 1),
    ]),
]

EVENTS = {
    date(2026, 1, 14): ("Makar Sankranti", 1.35),
    date(2026, 2, 15): ("Maha Shivratri", 1.20),
    date(2026, 3, 4): ("Holi", 1.55),
    date(2026, 4, 14): ("Gudi Padwa", 1.40),
    date(2026, 5, 1): ("Maharashtra Day", 1.25),
    date(2026, 6, 26): ("Local Market Festival", 1.50),
}

NAME_VARIANTS = {
    1001: "Amul Taaza Milk 500ml",
    1002: "Amul Gold Milk 500 ml",
    1003: "AMUL Taaza 1 L",
    1004: "Mother Dairy Toned Milk 0.5L",
    1005: "Mother Dairy Full Cream Milk 1 litre",
    1011: "Ashirvaad Whole Wheat Atta 1kg",
    1021: "Fortune sunflower oil 1 L",
    1031: "Farm eggs 6 pcs",
    1041: "Bisleri water 1 litre",
}


def all_products():
    products = []
    canonical_product_id = 1001
    for category, variants in FAMILIES:
        for brand, variant, size, size_unit, price, cost, daily_demand in variants:
            products.append(
                {
                    "canonical_product_id": canonical_product_id,
                    "standard_name": f"{brand} {variant} {size} {size_unit}",
                    "brand": brand,
                    "variant": variant,
                    "package_size": size,
                    "package_unit": size_unit,
                    "category": category,
                    "base_unit": "pack",
                    "selling_price": price,
                    "procurement_cost": cost,
                    "average_daily_demand": daily_demand,
                }
            )
            canonical_product_id += 1
    return products


def write_csv(filename, fieldnames, rows):
    with (OUTPUT_DIR / filename).open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def as_timestamp(day, hour=12):
    return datetime.combine(day, time(hour), tzinfo=INDIA_TZ).isoformat()


def generate_dataset(output_dir=OUTPUT_DIR, seed=SEED, day_count=DAY_COUNT, *,
                     first_day=FIRST_DAY, profiles=SHOP_PROFILES, events=EVENTS,
                     assortments=None, name_prefix="", snapshot_targets=None):
    output_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    products = all_products()
    final_day = first_day + timedelta(days=day_count - 1)

    shops = []
    for shop_id, profile in enumerate(profiles, start=1):
        city, tier, _, latitude, longitude = profile
        shops.append(
            {
                "shop_id": shop_id,
                "name": f"{name_prefix}{city} Neighborhood Market {shop_id:02}",
                "city": city,
                "timezone": "Asia/Kolkata",
                "latitude": f"{latitude + rng.uniform(-0.02, 0.02):.6f}",
                "longitude": f"{longitude + rng.uniform(-0.02, 0.02):.6f}",
                "size_tier": tier,
                "is_synthetic": "true",
            }
        )

    canonical_products = [
        {**product, "is_synthetic": "true"} for product in products
    ]
    shop_products = []
    inventory = []
    movements = []
    purchases = []
    sales = []
    simulated_demand = []
    unmet_demand = []
    aliases = []
    event_calendar = []
    movement_id = 1
    purchase_id = 1
    unmet_id = 1
    snapshot_timestamp = as_timestamp(final_day, 23)

    for event_date, (event_name, _) in events.items():
        if first_day <= event_date <= final_day:
            for shop_id, *_ in enumerate(profiles, start=1):
                event_calendar.append(
                    {
                        "shop_id": shop_id,
                        "event_date": event_date.isoformat(),
                        "event_name": event_name,
                        "is_synthetic": "true",
                    }
                )

    for shop_id, (_, _, shop_multiplier, *_rest) in enumerate(
        profiles, start=1
    ):
        for product_index, product in enumerate(products, start=1):
            shop_product_id = shop_id * 1000 + product_index
            canonical_id = product["canonical_product_id"]
            if assortments is not None and canonical_id not in assortments[shop_id - 1]:
                continue
            average_demand = product["average_daily_demand"] * shop_multiplier
            lead_time_days = 2 + (shop_id + product_index) % 6
            reorder_point = max(1, math.ceil(average_demand * lead_time_days * 1.1))
            opening_stock = max(
                reorder_point + 1,
                round(average_demand * rng.uniform(lead_time_days + 3, lead_time_days + 8)),
            )
            shop_product_name = NAME_VARIANTS.get(canonical_id, product["standard_name"])
            barcode = f"8900000{canonical_id:06d}"

            shop_products.append(
                {
                    "shop_product_id": shop_product_id,
                    "shop_id": shop_id,
                    "canonical_product_id": canonical_id,
                    "source_sku": f"S{shop_id:02}-P{canonical_id}",
                    "raw_name": shop_product_name,
                    "unit": product["base_unit"],
                    "barcode": barcode,
                    "lead_time_days": lead_time_days,
                    "reorder_point": reorder_point,
                    "selling_price": f"{product['selling_price']:.2f}",
                    "procurement_cost": f"{product['procurement_cost']:.2f}",
                    "is_synthetic": "true",
                }
            )
            if shop_product_name != product["standard_name"]:
                aliases.append(
                    {
                        "shop_id": shop_id,
                        "alias": shop_product_name,
                        "canonical_product_id": canonical_id,
                        "is_confirmed": "true",
                        "is_synthetic": "true",
                    }
                )

            stock = opening_stock
            reserved = 0
            pending_orders = []
            total_received = 0
            movements.append(
                {
                    "movement_id": movement_id,
                    "shop_product_id": shop_product_id,
                    "shop_id": shop_id,
                    "movement_type": "initial_stock",
                    "quantity_delta": opening_stock,
                    "reserved_delta": 0,
                    "occurred_at": as_timestamp(first_day - timedelta(days=1)),
                    "idempotency_key": f"initial-{shop_product_id}",
                    "note": "Synthetic opening stock",
                    "is_synthetic": "true",
                }
            )
            movement_id += 1

            for day_offset in range(day_count):
                current_day = first_day + timedelta(days=day_offset)

                still_pending = []
                for order in pending_orders:
                    if order["expected_at"][:10] <= current_day.isoformat():
                        stock += order["quantity_ordered"]
                        total_received += order["quantity_ordered"]
                        order["quantity_received"] = order["quantity_ordered"]
                        order["status"] = "received"
                        movements.append(
                            {
                                "movement_id": movement_id,
                                "shop_product_id": shop_product_id,
                                "shop_id": shop_id,
                                "movement_type": "purchase_received",
                                "quantity_delta": order["quantity_ordered"],
                                "reserved_delta": 0,
                                "occurred_at": as_timestamp(current_day, 8),
                                "idempotency_key": f"receipt-{order['purchase_id']}",
                                "note": f"Receipt for {order['order_number']}",
                                "is_synthetic": "true",
                            }
                        )
                        movement_id += 1
                    else:
                        still_pending.append(order)
                pending_orders = still_pending

                if rng.random() < 0.012 and stock > 1:
                    adjustment = -min(stock - 1, rng.randint(1, 2))
                    stock += adjustment
                    movements.append(
                        {
                            "movement_id": movement_id,
                            "shop_product_id": shop_product_id,
                            "shop_id": shop_id,
                            "movement_type": "adjustment",
                            "quantity_delta": adjustment,
                            "reserved_delta": 0,
                            "occurred_at": as_timestamp(current_day, 9),
                            "idempotency_key": f"count-{shop_product_id}-{current_day}",
                            "note": "Synthetic cycle-count correction",
                            "is_synthetic": "true",
                        }
                    )
                    movement_id += 1

                event_name, event_factor = events.get(current_day, ("", 1.0))
                weekend_factor = 1.2 if current_day.weekday() >= 5 else 1.0
                seasonal_factor = 1.0 + 0.12 * math.sin(
                    2 * math.pi * day_offset / 180
                )
                trend_factor = 0.92 + 0.16 * day_offset / max(day_count - 1, 1)
                expected_demand = (
                    average_demand
                    * weekend_factor
                    * seasonal_factor
                    * trend_factor
                    * event_factor
                )
                latent_quantity = max(
                    0,
                    round(
                        rng.gauss(
                            expected_demand,
                            max(0.8, math.sqrt(max(expected_demand, 0.1)) * 0.55),
                        )
                    ),
                )
                sold_quantity = min(stock, latent_quantity)
                unmet_quantity = latent_quantity - sold_quantity
                stock -= sold_quantity

                sales.append(
                    {
                        "shop_product_id": shop_product_id,
                        "shop_id": shop_id,
                        "canonical_product_id": canonical_id,
                        "sale_date": current_day.isoformat(),
                        "quantity_sold": sold_quantity,
                        "sales_amount": f"{sold_quantity * product['selling_price']:.2f}",
                        "is_local_event": str(bool(event_name)).lower(),
                        "is_synthetic": "true",
                    }
                )
                simulated_demand.append(
                    {
                        "shop_product_id": shop_product_id,
                        "shop_id": shop_id,
                        "canonical_product_id": canonical_id,
                        "demand_date": current_day.isoformat(),
                        "latent_demand": latent_quantity,
                        "is_synthetic": "true",
                    }
                )

                if sold_quantity:
                    movements.append(
                        {
                            "movement_id": movement_id,
                            "shop_product_id": shop_product_id,
                            "shop_id": shop_id,
                            "movement_type": "sale",
                            "quantity_delta": -sold_quantity,
                            "reserved_delta": 0,
                            "occurred_at": as_timestamp(current_day, 17),
                            "idempotency_key": f"sale-{shop_product_id}-{current_day}",
                            "note": "Synthetic daily sales",
                            "is_synthetic": "true",
                        }
                    )
                    movement_id += 1

                if unmet_quantity:
                    unmet_demand.append(
                        {
                            "unmet_demand_id": unmet_id,
                            "shop_id": shop_id,
                            "shop_product_id": shop_product_id,
                            "unresolved_product_name": "",
                            "requested_quantity": latent_quantity,
                            "fulfilled_quantity": sold_quantity,
                            "unmet_quantity": unmet_quantity,
                            "occurred_at": as_timestamp(current_day, 17),
                            "reason": "out_of_stock" if sold_quantity == 0 else "partial_fill",
                            "confirmed_shared_id": "",
                            "source": "synthetic_simulation",
                            "is_synthetic": "true",
                        }
                    )
                    unmet_id += 1

                if stock <= reorder_point and not pending_orders:
                    quantity_ordered = max(
                        reorder_point * 2,
                        math.ceil(average_demand * (lead_time_days + 5)),
                    )
                    expected_at = current_day + timedelta(days=lead_time_days)
                    order = {
                        "purchase_id": purchase_id,
                        "shop_id": shop_id,
                        "shop_product_id": shop_product_id,
                        "order_number": f"PO-{shop_product_id}-{purchase_id}",
                        "quantity_ordered": quantity_ordered,
                        "quantity_received": 0,
                        "ordered_at": as_timestamp(current_day, 18),
                        "expected_at": as_timestamp(expected_at, 9),
                        "status": "confirmed",
                        "invoice_number": "",
                        "is_synthetic": "true",
                    }
                    purchases.append(order)
                    pending_orders.append(order)
                    purchase_id += 1

            planned_stock = (snapshot_targets or {}).get((shop_id, canonical_id))
            if planned_stock is not None:
                for order in pending_orders:
                    order["status"] = "cancelled"
                if stock != planned_stock:
                    movements.append({
                        "movement_id": movement_id, "shop_product_id": shop_product_id, "shop_id": shop_id,
                        "movement_type": "adjustment", "quantity_delta": planned_stock - stock, "reserved_delta": 0,
                        "occurred_at": snapshot_timestamp, "idempotency_key": f"scenario-stock-{shop_product_id}",
                        "note": "Synthetic closing stock count for the hackathon scenario", "is_synthetic": "true",
                    })
                    movement_id += 1
                stock = planned_stock
            if reserved == 0 and stock > 4 and rng.random() < 0.15:
                reserved = min(stock, max(1, round(stock * 0.05)))
                movements.append(
                    {
                        "movement_id": movement_id,
                        "shop_product_id": shop_product_id,
                        "shop_id": shop_id,
                        "movement_type": "reservation",
                        "quantity_delta": 0,
                        "reserved_delta": reserved,
                        "occurred_at": snapshot_timestamp,
                        "idempotency_key": f"reservation-{shop_product_id}",
                        "note": "Synthetic reserved stock at snapshot",
                        "is_synthetic": "true",
                    }
                )
                movement_id += 1

            inventory.append(
                {
                    "shop_product_id": shop_product_id,
                    "shop_id": shop_id,
                    "canonical_product_id": canonical_id,
                    "current_stock": stock,
                    "reserved_stock": reserved,
                    "available_stock": stock - reserved,
                    "updated_at": snapshot_timestamp,
                    "is_synthetic": "true",
                }
            )

    write_csv(
        output_dir / "shops.csv",
        ["shop_id", "name", "city", "timezone", "latitude", "longitude", "size_tier", "is_synthetic"],
        shops,
    )
    write_csv(
        output_dir / "canonical_products.csv",
        [
            "canonical_product_id", "standard_name", "brand", "variant",
            "package_size", "package_unit", "category", "base_unit",
            "selling_price", "procurement_cost", "average_daily_demand", "is_synthetic",
        ],
        canonical_products,
    )
    write_csv(
        output_dir / "shop_products.csv",
        [
            "shop_product_id", "shop_id", "canonical_product_id", "source_sku",
            "raw_name", "unit", "barcode", "lead_time_days", "reorder_point",
            "selling_price", "procurement_cost", "is_synthetic",
        ],
        shop_products,
    )
    write_csv(
        output_dir / "inventory.csv",
        [
            "shop_product_id", "shop_id", "canonical_product_id", "current_stock",
            "reserved_stock", "available_stock", "updated_at", "is_synthetic",
        ],
        inventory,
    )
    write_csv(
        output_dir / "inventory_movements.csv",
        [
            "movement_id", "shop_product_id", "shop_id", "movement_type",
            "quantity_delta", "reserved_delta", "occurred_at", "idempotency_key",
            "note", "is_synthetic",
        ],
        movements,
    )
    write_csv(
        output_dir / "incoming_purchases.csv",
        [
            "purchase_id", "shop_id", "shop_product_id", "order_number",
            "quantity_ordered", "quantity_received", "ordered_at", "expected_at",
            "status", "invoice_number", "is_synthetic",
        ],
        purchases,
    )
    write_csv(
        output_dir / "historical_sales.csv",
        [
            "shop_product_id", "shop_id", "canonical_product_id", "sale_date",
            "quantity_sold", "sales_amount", "is_local_event", "is_synthetic",
        ],
        sales,
    )
    write_csv(
        output_dir / "simulated_demand.csv",
        [
            "shop_product_id", "shop_id", "canonical_product_id", "demand_date",
            "latent_demand", "is_synthetic",
        ],
        simulated_demand,
    )
    write_csv(
        output_dir / "unmet_demand.csv",
        [
            "unmet_demand_id", "shop_id", "shop_product_id",
            "unresolved_product_name", "requested_quantity", "fulfilled_quantity",
            "unmet_quantity", "occurred_at", "reason", "confirmed_shared_id",
            "source", "is_synthetic",
        ],
        unmet_demand,
    )
    write_csv(
        output_dir / "product_aliases.csv",
        ["shop_id", "alias", "canonical_product_id", "is_confirmed", "is_synthetic"],
        aliases,
    )
    write_csv(
        output_dir / "event_calendar.csv",
        ["shop_id", "event_date", "event_name", "is_synthetic"],
        event_calendar,
    )


if __name__ == "__main__":
    generate_dataset()
