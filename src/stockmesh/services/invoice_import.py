import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal

from stockmesh.db.database import Database
from stockmesh.preprocessing.units import convert_quantity
from stockmesh.services.inventory import IdempotencyConflict, InventoryNotFound


def save_invoice_scan(
    database: Database,
    shop_id: int,
    file_hash: str,
    extracted: dict,
) -> dict:
    with database.transaction() as connection:
        shop = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        previous = database.execute(
            connection,
            "SELECT invoice_import_id FROM invoice_imports "
            "WHERE shop_id = ? AND file_sha256 = ?",
            (shop_id, file_hash),
        ).fetchone()
        if previous is not None:
            raise IdempotencyConflict("This invoice file has already been scanned")
        invoice_number = extracted.get("invoice_number")
        if invoice_number:
            previous_number = database.execute(
                connection,
                "SELECT invoice_import_id FROM invoice_imports "
                "WHERE shop_id = ? AND invoice_number = ?",
                (shop_id, invoice_number),
            ).fetchone()
            if previous_number is not None:
                raise IdempotencyConflict("This invoice number has already been imported")
        cursor = database.execute(
            connection,
            "INSERT INTO invoice_imports "
            "(shop_id, file_sha256, invoice_number, status, extracted_json) "
            "VALUES (?, ?, ?, 'pending_review', ?) "
            "ON CONFLICT DO NOTHING RETURNING invoice_import_id",
            (
                shop_id,
                file_hash,
                invoice_number,
                json.dumps(extracted, ensure_ascii=False, allow_nan=False),
            ),
        )
        inserted = cursor.fetchone()
        if inserted is None:
            raise IdempotencyConflict(
                "This invoice file or invoice number has already been imported"
            )
        return {
            "invoice_import_id": inserted["invoice_import_id"],
            "shop_id": shop_id,
            "status": "pending_review",
            "extracted": extracted,
        }


def save_manual_invoice(
    database: Database,
    shop_id: int,
    invoice_number: str,
    extracted: dict,
) -> dict:
    file_hash = hashlib.sha256(
        f"manual-invoice|{shop_id}|{invoice_number.strip()}".encode("utf-8")
    ).hexdigest()
    extracted = {**extracted, "invoice_number": invoice_number.strip()}
    return save_invoice_scan(database, shop_id, file_hash, extracted)


def confirm_invoice(
    database: Database,
    shop_id: int,
    invoice_import_id: int,
    lines,
) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    received_lines = []
    with database.transaction() as connection:
        invoice = database.execute(
            connection,
            "SELECT invoice_import_id, invoice_number, status "
            "FROM invoice_imports WHERE invoice_import_id = ? AND shop_id = ?",
            (invoice_import_id, shop_id),
        ).fetchone()
        if invoice is None:
            raise InventoryNotFound("Invoice scan does not belong to the requested shop")
        if invoice["status"] != "pending_review":
            raise IdempotencyConflict("Invoice scan has already been confirmed")

        for line_number, line in enumerate(lines, start=1):
            product = database.execute(
                connection,
                "SELECT sp.shop_product_id, sp.unit FROM shop_products sp "
                "JOIN inventory i USING (shop_product_id) "
                "WHERE sp.shop_id = ? AND sp.shop_product_id = ?",
                (shop_id, line.shop_product_id),
            ).fetchone()
            if product is None:
                raise InventoryNotFound(
                    f"Product {line.shop_product_id} does not belong to this shop"
                )

            unit_factor = convert_quantity(1, line.unit, product["unit"])
            quantity = convert_quantity(line.quantity, line.unit, product["unit"])
            unit_cost = (
                Decimal(str(line.unit_cost)) / unit_factor
                if line.unit_cost is not None
                else None
            )
            order_number = (
                f"invoice-{invoice_import_id}-{line_number}"
            )
            purchase_cursor = database.execute(
                connection,
                "INSERT INTO incoming_purchases "
                "(shop_id, shop_product_id, order_number, quantity_ordered, "
                "quantity_received, ordered_at, expected_at, status, invoice_number, unit_cost) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'received', ?, ?) RETURNING purchase_id",
                (
                    shop_id,
                    line.shop_product_id,
                    order_number,
                    quantity,
                    quantity,
                    now,
                    now,
                    invoice["invoice_number"],
                    unit_cost,
                ),
            )
            purchase_id = purchase_cursor.fetchone()["purchase_id"]
            movement_key = f"invoice-{invoice_import_id}-{line_number}"
            note = f"Manually confirmed invoice {invoice_import_id}"
            request_hash = hashlib.sha256(
                f"purchase|{quantity.normalize()}|{note}".encode("utf-8")
            ).hexdigest()
            database.execute(
                connection,
                "UPDATE inventory SET current_stock = current_stock + ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE shop_product_id = ?",
                (quantity, line.shop_product_id),
            )
            database.execute(
                connection,
                "INSERT INTO inventory_movements "
                "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
                "idempotency_key, request_hash, note) "
                "VALUES (?, 'purchase_received', ?, 0, ?, ?, ?)",
                (
                    line.shop_product_id,
                    quantity,
                    movement_key,
                    request_hash,
                    note,
                ),
            )
            received_lines.append(
                {
                    "purchase_id": purchase_id,
                    "shop_product_id": line.shop_product_id,
                    "quantity_received": quantity,
                    "unit": product["unit"],
                }
            )

        database.execute(
            connection,
            "UPDATE invoice_imports SET status = 'confirmed', imported_at = ? "
            "WHERE invoice_import_id = ?",
            (now, invoice_import_id),
        )

    return {
        "invoice_import_id": invoice_import_id,
        "shop_id": shop_id,
        "status": "confirmed",
        "received_lines": received_lines,
    }
