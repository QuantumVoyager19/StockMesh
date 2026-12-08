from decimal import Decimal

import pytest

from stockmesh.services.inventory import (
    IdempotencyConflict,
    InsufficientStock,
    apply_inventory_operation,
    set_inventory_count,
)

from test_inventory_service import make_database


def test_stock_count_records_delta_and_is_idempotent(tmp_path):
    database = make_database(tmp_path)

    counted = set_inventory_count(
        database, 11, 12, idempotency_key="count-1", note="shelf count"
    )
    repeated = set_inventory_count(
        database, 11, 12, idempotency_key="count-1", note="shelf count"
    )

    assert counted["current_stock"] == Decimal("12")
    assert repeated["current_stock"] == Decimal("12")
    with pytest.raises(IdempotencyConflict):
        set_inventory_count(database, 11, 13, idempotency_key="count-1")


def test_stock_count_cannot_below_reserved_stock(tmp_path):
    database = make_database(tmp_path)

    with pytest.raises(InsufficientStock):
        set_inventory_count(database, 11, 1, idempotency_key="count-2")


def test_noop_count_key_remains_idempotent_after_later_stock_changes(tmp_path):
    database = make_database(tmp_path)

    set_inventory_count(database, 11, 10, idempotency_key="count-noop")
    apply_inventory_operation(database, 11, "sale", 2)

    replayed = set_inventory_count(database, 11, 10, idempotency_key="count-noop")

    assert replayed["current_stock"] == Decimal("8")
    with pytest.raises(IdempotencyConflict):
        apply_inventory_operation(
            database, 11, "sale", 1, idempotency_key="count-noop"
        )
