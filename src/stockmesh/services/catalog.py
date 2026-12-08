import hashlib
from decimal import Decimal, InvalidOperation

from stockmesh.db.database import Database
from stockmesh.preprocessing.units import normalize_unit
from stockmesh.services.inventory import IdempotencyConflict, InventoryNotFound


def register_shop_product(
    database: Database,
    shop_id: int,
    *,
    canonical_product_id: int,
    source_sku: str | None,
    raw_name: str,
    unit: str,
    barcode: str | None,
    lead_time_days: int,
    reorder_point,
    selling_price,
    procurement_cost,
    initial_stock=0,
) -> dict:
    try:
        values = {
            "reorder_point": Decimal(str(reorder_point)),
            "selling_price": Decimal(str(selling_price)),
            "procurement_cost": Decimal(str(procurement_cost)),
            "initial_stock": Decimal(str(initial_stock)),
        }
    except (InvalidOperation, ValueError) as error:
        raise ValueError("Product quantities and prices must be finite numbers") from error
    if any(not value.is_finite() or value < 0 for value in values.values()):
        raise ValueError("Product quantities and prices must be finite and nonnegative")
    if not raw_name.strip():
        raise ValueError("Product name cannot be blank")
    normalized_unit = normalize_unit(unit)
    normalized_sku = source_sku.strip() or None if source_sku else None
    normalized_barcode = barcode.strip() or None if barcode else None
    with database.transaction() as connection:
        shop = database.execute(
            connection, "SELECT shop_id FROM shops WHERE shop_id = ?", (shop_id,)
        ).fetchone()
        if shop is None:
            raise InventoryNotFound(f"Unknown shop: {shop_id}")
        canonical = database.execute(
            connection,
            "SELECT canonical_product_id FROM canonical_products "
            "WHERE canonical_product_id = ?",
            (canonical_product_id,),
        ).fetchone()
        if canonical is None:
            raise InventoryNotFound(
                f"Unknown canonical product: {canonical_product_id}"
            )
        duplicate = database.execute(
            connection,
            "SELECT shop_product_id FROM shop_products "
            "WHERE shop_id = ? AND "
            "(canonical_product_id = ? OR (? IS NOT NULL AND source_sku = ?) "
            "OR (? IS NOT NULL AND barcode = ?))",
            (
                shop_id,
                canonical_product_id,
                normalized_sku,
                normalized_sku,
                normalized_barcode,
                normalized_barcode,
            ),
        ).fetchone()
        if duplicate is not None:
            raise IdempotencyConflict(
                "This shop already has the canonical product, SKU, or barcode"
            )

        product_cursor = database.execute(
            connection,
            "INSERT INTO shop_products "
            "(shop_id, canonical_product_id, source_sku, raw_name, unit, barcode, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING shop_product_id",
            (
                shop_id,
                canonical_product_id,
                normalized_sku,
                raw_name.strip(),
                normalized_unit,
                normalized_barcode,
                lead_time_days,
                values["reorder_point"],
                values["selling_price"],
                values["procurement_cost"],
            ),
        )
        shop_product_id = product_cursor.fetchone()["shop_product_id"]
        database.execute(
            connection,
            "INSERT INTO inventory "
            "(shop_product_id, current_stock, reserved_stock) VALUES (?, ?, 0)",
            (shop_product_id, values["initial_stock"]),
        )
        if values["initial_stock"] > 0:
            initial_hash = hashlib.sha256(
                f"initial_stock|{values['initial_stock'].normalize()}".encode("utf-8")
            ).hexdigest()
            database.execute(
                connection,
                "INSERT INTO inventory_movements "
                "(shop_product_id, movement_type, quantity_delta, reserved_delta, "
                "request_hash, note) "
                "VALUES (?, 'initial_stock', ?, 0, ?, 'Initial stock')",
                (shop_product_id, values["initial_stock"], initial_hash),
            )

    return {
        "shop_product_id": shop_product_id,
        "shop_id": shop_id,
        "canonical_product_id": canonical_product_id,
        "source_sku": normalized_sku,
        "raw_name": raw_name.strip(),
        "unit": normalized_unit,
        "initial_stock": values["initial_stock"],
    }
