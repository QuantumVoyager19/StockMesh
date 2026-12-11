import hashlib
from contextlib import nullcontext
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from stockmesh.db.database import Database


class InventoryOperationError(Exception):
    pass


class InventoryNotFound(InventoryOperationError):
    pass


class InsufficientStock(InventoryOperationError):
    pass


class IdempotencyConflict(InventoryOperationError):
    pass


def _quantity(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("Quantity must be a finite number") from error


def _snapshot(database: Database, connection, shop_product_id: int):
    row = database.execute(
        connection,
        "SELECT shop_product_id, current_stock, reserved_stock, updated_at "
        "FROM inventory WHERE shop_product_id = ?",
        (shop_product_id,),
    ).fetchone()
    if row is None:
        raise InventoryNotFound(f"Inventory not found for product {shop_product_id}")
    current = _quantity(row["current_stock"])
    reserved = _quantity(row["reserved_stock"])
    return {
        "shop_product_id": shop_product_id,
        "current_stock": current,
        "reserved_stock": reserved,
        "available_stock": current - reserved,
        "updated_at": row["updated_at"],
    }


def _existing_idempotency_record(
    database: Database, connection, shop_product_id: int, idempotency_key: str
):
    row = database.execute(
        connection,
        "SELECT request_hash FROM inventory_movements "
        "WHERE shop_product_id = ? AND idempotency_key = ?",
        (shop_product_id, idempotency_key),
    ).fetchone()
    if row is not None:
        return row
    return database.execute(
        connection,
        "SELECT request_hash FROM inventory_idempotency "
        "WHERE shop_product_id = ? AND idempotency_key = ?",
        (shop_product_id, idempotency_key),
    ).fetchone()


def apply_inventory_operation(
    database: Database,
    shop_product_id: int,
    operation: str,
    quantity,
    *,
    idempotency_key: str | None = None,
    note: str | None = None,
    connection=None,
    managed_reservation: bool = False,
    recorded_at: datetime | None = None,
    synthetic: bool = False,
):
    """Apply one stock-ledger change atomically and return the new stock snapshot."""
    amount = _quantity(quantity)
    if not amount.is_finite() or amount == 0:
        raise ValueError("Quantity must be finite and nonzero")
    if operation not in {"purchase", "sale", "adjustment", "reserve", "release", "waste"}:
        raise ValueError(f"Unsupported inventory operation: {operation}")
    if operation != "adjustment" and amount < 0:
        raise ValueError("Quantity must be positive for this operation")
    if idempotency_key is not None and not idempotency_key.strip():
        raise ValueError("Idempotency key cannot be blank")

    quantity_delta = {
        "purchase": amount,
        "sale": -amount,
        "adjustment": amount,
        "reserve": Decimal("0"),
        "release": Decimal("0"),
        "waste": -amount,
    }[operation]
    reserved_delta = {
        "purchase": Decimal("0"),
        "sale": Decimal("0"),
        "adjustment": Decimal("0"),
        "reserve": amount,
        "release": -amount,
        "waste": Decimal("0"),
    }[operation]
    movement_type = {
        "purchase": "purchase_received",
        "sale": "sale",
        "adjustment": "adjustment",
        "reserve": "reservation",
        "release": "reservation_release",
        "waste": "waste",
    }[operation]
    signature = f"{operation}|{amount.normalize()}|{note or ''}"
    if recorded_at is not None or synthetic:
        if recorded_at is not None and recorded_at.utcoffset() is None:
            raise ValueError("Recorded inventory time must carry a timezone")
        signature += f"|{recorded_at}|{synthetic}"
    request_hash = hashlib.sha256(signature.encode("utf-8")).hexdigest()

    with (database.transaction() if connection is None else nullcontext(connection)) as connection:
        if operation == "release" and not managed_reservation and not database.is_sqlite:
            database.execute(
                connection, "SELECT shop_product_id FROM inventory WHERE shop_product_id = ? FOR UPDATE",
                (shop_product_id,),
            ).fetchone()
        if idempotency_key:
            existing = _existing_idempotency_record(
                database, connection, shop_product_id, idempotency_key
            )
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "Idempotency key was already used for a different operation"
                    )
                return _snapshot(database, connection, shop_product_id)

        before = _snapshot(database, connection, shop_product_id)
        if operation in {"sale", "waste"}:
            update = database.execute(
                connection,
                "UPDATE inventory SET current_stock = current_stock - ?, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE shop_product_id = ? AND current_stock - reserved_stock >= ?",
                (amount, shop_product_id, amount),
            )
        elif operation == "purchase":
            update = database.execute(
                connection,
                "UPDATE inventory SET current_stock = current_stock + ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE shop_product_id = ?",
                (amount, shop_product_id),
            )
        elif operation == "adjustment":
            update = database.execute(
                connection,
                "UPDATE inventory SET current_stock = current_stock + ?, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE shop_product_id = ? AND current_stock + ? >= reserved_stock "
                "AND current_stock + ? >= 0",
                (amount, shop_product_id, amount, amount),
            )
        elif operation == "reserve":
            update = database.execute(
                connection,
                "UPDATE inventory SET reserved_stock = reserved_stock + ?, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE shop_product_id = ? AND current_stock - reserved_stock >= ?",
                (amount, shop_product_id, amount),
            )
        else:
            protected = Decimal(0)
            if not managed_reservation:
                row = database.execute(
                    connection,
                    "SELECT COALESCE(SUM(reserved_ticks), 0) AS ticks "
                    "FROM execution_lines WHERE source_product_id = ? AND reserved_ticks > 0",
                    (shop_product_id,),
                ).fetchone()
                protected = _quantity(row["ticks"]) / 1000
            update = database.execute(
                connection,
                "UPDATE inventory SET reserved_stock = reserved_stock - ?, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE shop_product_id = ? AND reserved_stock >= ?",
                (amount, shop_product_id, amount + protected),
            )

        if update.rowcount != 1:
            if operation in {"sale", "waste", "reserve"}:
                raise InsufficientStock(
                    f"Insufficient available stock for product {shop_product_id}"
                )
            if operation == "release":
                raise InsufficientStock(
                    f"Cannot release more than reserved stock for product {shop_product_id}"
                )
            raise InsufficientStock(
                f"Adjustment would create invalid stock for product {shop_product_id}"
            )

        database.execute(
            connection,
            "INSERT INTO inventory_movements "
            "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
            "idempotency_key, request_hash, note, occurred_at) VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))",
            (
                shop_product_id,
                movement_type,
                quantity_delta,
                reserved_delta,
                idempotency_key,
                request_hash,
                note,
                recorded_at,
            ),
        )
        if operation == "sale":
            price = database.execute(
                connection,
                "SELECT selling_price FROM shop_products WHERE shop_product_id = ?",
                (shop_product_id,),
            ).fetchone()
            if price is None:
                raise InventoryNotFound(f"Product not found: {shop_product_id}")
            database.execute(
                connection,
                "INSERT INTO historical_sales "
                "(shop_product_id, sale_date, quantity_sold, sales_amount, is_synthetic) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (shop_product_id, sale_date) DO UPDATE SET "
                "quantity_sold = historical_sales.quantity_sold + excluded.quantity_sold, "
                "sales_amount = COALESCE(historical_sales.sales_amount, 0) "
                "+ excluded.sales_amount, is_synthetic = historical_sales.is_synthetic AND excluded.is_synthetic",
                (
                    shop_product_id,
                    (recorded_at.date() if recorded_at is not None else date.today()).isoformat(),
                    amount,
                    amount * _quantity(price["selling_price"]),
                    synthetic,
                ),
            )
        return _snapshot(database, connection, shop_product_id)


def create_purchase_order(
    database: Database,
    shop_id: int,
    shop_product_id: int,
    quantity,
    expected_at: str,
    order_number: str,
    *,
    connection=None,
    unit_cost: Decimal | None = None,
):
    amount = _quantity(quantity)
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Purchase quantity must be finite and positive")
    with (database.transaction() if connection is None else nullcontext(connection)) as connection:
        product = database.execute(
            connection,
            "SELECT shop_id FROM shop_products WHERE shop_product_id = ?",
            (shop_product_id,),
        ).fetchone()
        if product is None or product["shop_id"] != shop_id:
            raise InventoryNotFound("Product does not belong to the requested shop")
        existing = database.execute(
            connection,
            "SELECT purchase_id FROM incoming_purchases "
            "WHERE shop_id = ? AND order_number = ?",
            (shop_id, order_number),
        ).fetchone()
        if existing is not None:
            raise IdempotencyConflict(f"Purchase order already exists: {order_number}")
        cursor = database.execute(
            connection,
            "INSERT INTO incoming_purchases "
            "(shop_id, shop_product_id, order_number, quantity_ordered, "
            "quantity_received, ordered_at, expected_at, status, unit_cost) "
            "VALUES (?, ?, ?, ?, 0, CURRENT_TIMESTAMP, ?, 'confirmed', ?) "
            "RETURNING purchase_id",
            (shop_id, shop_product_id, order_number, amount, expected_at, unit_cost),
        )
        purchase_row = cursor.fetchone()
        return {
            "purchase_id": purchase_row["purchase_id"],
            "shop_id": shop_id,
            "shop_product_id": shop_product_id,
            "quantity_ordered": amount,
            "quantity_received": Decimal("0"),
            "expected_at": expected_at,
            "status": "confirmed",
        }


def receive_purchase(
    database: Database,
    purchase_id: int,
    quantity,
    *,
    idempotency_key: str,
    connection=None,
    managed_receipt: bool = False,
):
    amount = _quantity(quantity)
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Received quantity must be finite and positive")
    if not idempotency_key or not idempotency_key.strip():
        raise ValueError("Idempotency key cannot be blank")

    with (database.transaction() if connection is None else nullcontext(connection)) as connection:
        lock = "" if database.is_sqlite else " FOR UPDATE"
        purchase = database.execute(
            connection,
            "SELECT * FROM incoming_purchases WHERE purchase_id = ?" + lock,
            (purchase_id,),
        ).fetchone()
        if purchase is None:
            raise InventoryNotFound(f"Purchase order not found: {purchase_id}")
        if not managed_receipt and database.execute(
            connection, "SELECT line_id FROM execution_lines WHERE purchase_id = ?", (purchase_id,)
        ).fetchone():
            raise InventoryOperationError("This purchase order requires the shipment delivery workflow")
        note = f"Receipt for purchase order {purchase_id}"
        request_hash = hashlib.sha256(
            f"purchase|{amount.normalize()}|{note}".encode("utf-8")
        ).hexdigest()
        previous = _existing_idempotency_record(
            database, connection, purchase["shop_product_id"], idempotency_key
        )
        if previous is not None:
            if previous["request_hash"] != request_hash:
                raise IdempotencyConflict(
                    "Idempotency key was already used for a different receipt"
                )
            return {
                "purchase_id": purchase_id,
                "quantity_received": _quantity(purchase["quantity_received"]),
                "status": purchase["status"],
                "inventory": _snapshot(database, connection, purchase["shop_product_id"]),
            }
        remaining = _quantity(purchase["quantity_ordered"]) - _quantity(
            purchase["quantity_received"]
        )
        if purchase["status"] in {"cancelled", "received"} or amount > remaining:
            raise ValueError("Received quantity exceeds the open purchase quantity")

        update = database.execute(
            connection,
            "UPDATE inventory SET current_stock = current_stock + ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE shop_product_id = ?",
            (amount, purchase["shop_product_id"]),
        )
        if update.rowcount != 1:
            raise InventoryNotFound(
                f"Inventory not found for product {purchase['shop_product_id']}"
            )
        database.execute(
            connection,
            "INSERT INTO inventory_movements "
            "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
            "idempotency_key, request_hash, note) "
            "VALUES (?, 'purchase_received', ?, 0, ?, ?, ?)",
            (purchase["shop_product_id"], amount, idempotency_key, request_hash, note),
        )
        new_received = _quantity(purchase["quantity_received"]) + amount
        new_status = "received" if new_received == _quantity(purchase["quantity_ordered"]) else "confirmed"
        database.execute(
            connection,
            "UPDATE incoming_purchases SET quantity_received = ?, status = ? "
            "WHERE purchase_id = ?",
            (new_received, new_status, purchase_id),
        )
        return {
            "purchase_id": purchase_id,
            "quantity_received": new_received,
            "status": new_status,
            "inventory": _snapshot(database, connection, purchase["shop_product_id"]),
        }


def set_inventory_count(
    database: Database,
    shop_product_id: int,
    current_stock,
    *,
    idempotency_key: str | None = None,
    note: str | None = None,
):
    """Set a confirmed physical count by recording its adjustment delta."""
    target = _quantity(current_stock)
    if not target.is_finite() or target < 0:
        raise ValueError("Current stock must be finite and nonnegative")
    if idempotency_key is not None and not idempotency_key.strip():
        raise ValueError("Idempotency key cannot be blank")
    request_hash = hashlib.sha256(
        f"set_stock|{target.normalize()}|{note or ''}".encode("utf-8")
    ).hexdigest()

    with database.transaction() as connection:
        if idempotency_key:
            existing = _existing_idempotency_record(
                database, connection, shop_product_id, idempotency_key
            )
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "Idempotency key was already used for a different stock count"
                    )
                return _snapshot(database, connection, shop_product_id)

        before = _snapshot(database, connection, shop_product_id)
        delta = target - before["current_stock"]
        if delta == 0:
            if idempotency_key:
                database.execute(
                    connection,
                    "INSERT INTO inventory_idempotency "
                    "(shop_product_id, idempotency_key, request_hash) "
                    "VALUES (?, ?, ?) ON CONFLICT (shop_product_id, idempotency_key) "
                    "DO NOTHING",
                    (shop_product_id, idempotency_key, request_hash),
                )
                existing = _existing_idempotency_record(
                    database, connection, shop_product_id, idempotency_key
                )
                if existing["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "Idempotency key was already used for a different stock count"
                    )
            return before
        update = database.execute(
            connection,
            "UPDATE inventory SET current_stock = ?, updated_at = CURRENT_TIMESTAMP "
            "WHERE shop_product_id = ? AND ? >= reserved_stock",
            (target, shop_product_id, target),
        )
        if update.rowcount != 1:
            raise InsufficientStock(
                "Physical count cannot be below the currently reserved quantity"
            )
        database.execute(
            connection,
            "INSERT INTO inventory_movements "
            "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
            "idempotency_key, request_hash, note) "
            "VALUES (?, 'adjustment', ?, 0, ?, ?, ?)",
            (shop_product_id, delta, idempotency_key, request_hash, note),
        )
        return _snapshot(database, connection, shop_product_id)
