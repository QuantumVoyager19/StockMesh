from datetime import datetime, timezone
from decimal import Decimal

import pytest

from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services.inventory import (
    IdempotencyConflict,
    InsufficientStock,
    apply_inventory_operation,
    create_purchase_order,
    receive_purchase,
)


def make_database(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'inventory.sqlite').as_posix()}")
    migrate(database)
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO shops (shop_id, name, city) VALUES (1, 'Test Shop', 'Pune')",
        )
        database.execute(
            connection,
            "INSERT INTO canonical_products "
            "(canonical_product_id, standard_name, brand, variant, package_size, "
            "package_unit, category, base_unit) "
            "VALUES (1, 'Test Product 1 kg', 'Brand', 'Variant', 1, 'kg', 'test', 'pack')",
        )
        database.execute(
            connection,
            "INSERT INTO shop_products "
            "(shop_product_id, shop_id, canonical_product_id, raw_name, unit, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) "
            "VALUES (11, 1, 1, 'Test Product 1 kg', 'pack', 3, 2, 10, 7)",
        )
        database.execute(
            connection,
            "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) "
            "VALUES (11, 10, 2)",
        )
    return database


def test_sale_reservation_and_release_preserve_available_stock(tmp_path):
    database = make_database(tmp_path)

    reserved = apply_inventory_operation(database, 11, "reserve", 3)
    assert reserved["reserved_stock"] == Decimal("5")
    assert reserved["available_stock"] == Decimal("5")

    with pytest.raises(InsufficientStock):
        apply_inventory_operation(database, 11, "sale", 6)

    sold = apply_inventory_operation(database, 11, "sale", 4)
    assert sold["current_stock"] == Decimal("6")
    assert sold["reserved_stock"] == Decimal("5")
    assert sold["available_stock"] == Decimal("1")

    released = apply_inventory_operation(database, 11, "release", 2)
    assert released["reserved_stock"] == Decimal("3")
    assert released["available_stock"] == Decimal("3")


def test_historical_synthetic_sale_retains_its_day_and_provenance(tmp_path):
    db = make_database(tmp_path)
    when = datetime(2026, 10, 4, 9, tzinfo=timezone.utc)
    for _ in range(2):
        apply_inventory_operation(db, 11, 'sale', 2, idempotency_key='historical-sale', recorded_at=when, synthetic=True)
    with db.connection() as connection:
        row = db.execute(connection, 'SELECT sale_date, quantity_sold, sales_amount, is_synthetic FROM historical_sales').fetchone()
        assert tuple(row) == ('2026-10-04', 2, 20, 1)
        assert db.execute(connection, 'SELECT occurred_at FROM inventory_movements').fetchone()[0].startswith('2026-10-04 09:00:00')


def test_idempotency_prevents_duplicate_changes_and_rejects_key_reuse(tmp_path):
    database = make_database(tmp_path)

    first = apply_inventory_operation(
        database, 11, "sale", 2, idempotency_key="sale-001"
    )
    repeated = apply_inventory_operation(
        database, 11, "sale", 2, idempotency_key="sale-001"
    )

    assert first["current_stock"] == repeated["current_stock"] == Decimal("8")
    with pytest.raises(IdempotencyConflict):
        apply_inventory_operation(
            database, 11, "sale", 1, idempotency_key="sale-001"
        )


def test_purchase_order_receipt_is_atomic_and_cannot_over_receive(tmp_path):
    database = make_database(tmp_path)
    order = create_purchase_order(
        database, 1, 11, 5, "2026-07-05T10:00:00+05:30", "PO-001"
    )

    partial = receive_purchase(
        database, order["purchase_id"], 2, idempotency_key="receipt-1"
    )
    repeated = receive_purchase(
        database, order["purchase_id"], 2, idempotency_key="receipt-1"
    )
    assert partial["quantity_received"] == repeated["quantity_received"] == Decimal("2")
    assert partial["inventory"]["current_stock"] == Decimal("12")

    with pytest.raises(ValueError, match="exceeds"):
        receive_purchase(
            database, order["purchase_id"], 4, idempotency_key="receipt-2"
        )
