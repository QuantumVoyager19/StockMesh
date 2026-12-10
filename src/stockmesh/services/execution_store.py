import hashlib
import json
from decimal import Decimal
from uuid import uuid4

from stockmesh.services.inventory import IdempotencyConflict, InventoryNotFound, InventoryOperationError


class ExecutionConflict(InventoryOperationError):
    pass


ADMIN = "admin"
SCALE = Decimal(1000)


def dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def ticks(value):
    quantity = Decimal(str(value)) * SCALE
    if not quantity.is_finite() or quantity != quantity.to_integral_value():
        raise ValueError("Quantity must be exactly representable in thousandths")
    return int(quantity)


def units(value):
    return Decimal(value) / SCALE


def db_ticks(value):
    # SQLite exposes legacy NUMERIC quantities as floats. Normalize binary
    # representation noise only, and reject genuine sub-thousandth stock.
    quantity = Decimal(str(value)) * SCALE
    nearest = quantity.to_integral_value()
    if abs(quantity - nearest) > Decimal("0.00001"):
        raise ExecutionConflict("Inventory value is outside the execution quantity scale")
    return int(nearest)


def load_transaction(db, connection, transaction_id, actor, *, lock=False):
    suffix = " FOR UPDATE" if lock and not db.is_sqlite else ""
    row = db.execute(
        connection, "SELECT * FROM execution_transactions WHERE transaction_id = ?" + suffix,
        (transaction_id,),
    ).fetchone()
    if row is None:
        raise InventoryNotFound("Transaction not found")
    if actor != ADMIN and db.execute(
        connection, "SELECT shop_id FROM execution_participants WHERE transaction_id = ? AND shop_id = ?",
        (transaction_id, shop_actor(actor)),
    ).fetchone() is None:
        raise InventoryNotFound("Transaction not found")
    return dict(row)


def shop_actor(actor):
    return int(actor.removeprefix("shop:")) if actor.startswith("shop:") else None


def load_lines(db, connection, transaction_id):
    return [
        dict(line) for line in db.execute(
            connection, "SELECT * FROM execution_lines WHERE transaction_id = ? ORDER BY line_id", (transaction_id,)
        ).fetchall()
    ]


def snapshot(db, connection, transaction):
    return json.loads(db.execute(
        connection, "SELECT snapshot FROM execution_versions WHERE transaction_id = ? AND version = ?",
        (transaction["transaction_id"], transaction["version"]),
    ).fetchone()["snapshot"])


def claim_command(db, connection, actor, key, request_hash):
    if not key.strip() or len(key) > 128:
        raise ValueError("Idempotency-Key must contain between 1 and 128 characters")
    inserted = db.execute(
        connection, "INSERT INTO execution_commands (actor, command_key, request_hash, result) "
        "VALUES (?, ?, ?, '') ON CONFLICT (actor, command_key) DO NOTHING RETURNING command_key",
        (actor, key, request_hash),
    ).fetchone()
    return None if inserted is not None else replay(db, connection, actor, key, request_hash)


def replay(db, connection, actor, key, request_hash):
    row = db.execute(
        connection, "SELECT request_hash, result FROM execution_commands WHERE actor = ? AND command_key = ?",
        (actor, key),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise IdempotencyConflict("Idempotency key was reused with a different command")
    return json.loads(row["result"])


def finish_command(db, connection, actor, key, result):
    db.execute(
        connection, "UPDATE execution_commands SET result = ? WHERE actor = ? AND command_key = ?",
        (dump(result), actor, key),
    )


def event(db, connection, transaction, actor, event_type, now, detail=None, *, state=None):
    tx_id, previous = transaction["transaction_id"], transaction["state"]
    sequence = db.execute(
        connection, "SELECT COALESCE(MAX(sequence), 0) + 1 AS sequence FROM execution_events WHERE transaction_id = ?",
        (tx_id,),
    ).fetchone()["sequence"]
    if state is not None and state != previous:
        db.execute(connection, "UPDATE execution_transactions SET state = ? WHERE transaction_id = ?", (state, tx_id))
        transaction["state"] = state
    db.execute(
        connection,
        "INSERT INTO execution_events (event_id, transaction_id, sequence, actor, event_type, from_state, "
        "to_state, occurred_epoch, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (uuid4().hex, tx_id, sequence, actor, event_type, previous, transaction["state"], now, dump(detail or {})),
    )


def inventory_versions(db, connection, product_ids, *, lock=True):
    results = {}
    suffix = " FOR UPDATE OF i" if lock and not db.is_sqlite else ""
    for product_id in sorted(set(product_ids)):
        row = db.execute(
            connection,
            "SELECT i.current_stock, i.reserved_stock, sp.shop_id, sp.canonical_product_id, sp.unit, "
            "sp.procurement_cost, sp.selling_price, "
            "(SELECT COALESCE(MAX(movement_id), 0) FROM inventory_movements m "
            " WHERE m.shop_product_id = i.shop_product_id) AS movement_version "
            "FROM inventory i JOIN shop_products sp USING (shop_product_id) WHERE i.shop_product_id = ?" + suffix,
            (product_id,),
        ).fetchone()
        if row is None:
            raise ExecutionConflict("Planned inventory no longer exists")
        data = dict(row)
        if lock and not db.is_sqlite:
            # A lock may have waited on a concurrent inventory writer. Read
            # the ledger version in a new READ COMMITTED statement.
            data["movement_version"] = db.execute(
                connection, "SELECT COALESCE(MAX(movement_id), 0) AS version FROM inventory_movements WHERE shop_product_id = ?",
                (product_id,),
            ).fetchone()["version"]
        data.update(current_stock=db_ticks(data["current_stock"]), reserved_stock=db_ticks(data["reserved_stock"]))
        for key in ("procurement_cost", "selling_price"):
            data[key] = str(Decimal(str(data[key])).normalize())
        results[str(product_id)] = data
    return results
