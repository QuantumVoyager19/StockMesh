from decimal import Decimal, InvalidOperation

from stockmesh.db.database import Database
from stockmesh.services.inventory import IdempotencyConflict, InventoryNotFound


def _decimal(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError(f"{name} must be a finite number") from error
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return result


def record_unmet_demand(
    database: Database,
    *,
    shop_id: int,
    requested_quantity,
    fulfilled_quantity,
    occurred_at: str,
    reason: str,
    shop_product_id: int | None = None,
    unresolved_product_name: str | None = None,
    confirmed_shared_id: str | None = None,
    source: str = "merchant",
):
    requested = _decimal(requested_quantity, "Requested quantity")
    fulfilled = _decimal(fulfilled_quantity, "Fulfilled quantity")
    if requested <= 0 or fulfilled < 0 or fulfilled > requested:
        raise ValueError("Quantities must satisfy requested > 0 and 0 <= fulfilled <= requested")
    unmet = requested - fulfilled
    if unmet <= 0:
        raise ValueError("A fully fulfilled request is not an unmet-demand event")
    if not shop_product_id and not (unresolved_product_name or "").strip():
        raise ValueError("Provide a matched product or unresolved product description")

    with database.transaction() as connection:
        if shop_product_id is not None:
            product = database.execute(
                connection,
                "SELECT shop_id FROM shop_products WHERE shop_product_id = ?",
                (shop_product_id,),
            ).fetchone()
            if product is None or product["shop_id"] != shop_id:
                raise InventoryNotFound("Product does not belong to the requested shop")

        if confirmed_shared_id:
            previous = database.execute(
                connection,
                "SELECT * FROM unmet_demand WHERE confirmed_shared_id = ?",
                (confirmed_shared_id,),
            ).fetchone()
            if previous is not None:
                same_event = (
                    previous["shop_id"] == shop_id
                    and previous["shop_product_id"] == shop_product_id
                    and previous["unresolved_product_name"]
                    == (unresolved_product_name.strip() if unresolved_product_name else None)
                    and _decimal(previous["requested_quantity"], "Requested quantity") == requested
                    and _decimal(previous["fulfilled_quantity"], "Fulfilled quantity") == fulfilled
                    and str(previous["occurred_at"]) == occurred_at
                    and previous["reason"] == reason
                    and previous["source"] == source
                )
                if not same_event:
                    raise IdempotencyConflict(
                        "Confirmed shared identifier was already used for a different request"
                    )
                return dict(previous)

        cursor = database.execute(
            connection,
            "INSERT INTO unmet_demand "
            "(shop_id, shop_product_id, unresolved_product_name, requested_quantity, "
            "fulfilled_quantity, unmet_quantity, occurred_at, reason, "
            "confirmed_shared_id, source, is_synthetic) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, FALSE) "
            "RETURNING unmet_demand_id",
            (
                shop_id,
                shop_product_id,
                unresolved_product_name.strip() if unresolved_product_name else None,
                requested,
                fulfilled,
                unmet,
                occurred_at,
                reason,
                confirmed_shared_id,
                source,
            ),
        )
        return {
            "unmet_demand_id": cursor.fetchone()["unmet_demand_id"],
            "shop_id": shop_id,
            "shop_product_id": shop_product_id,
            "unresolved_product_name": unresolved_product_name,
            "requested_quantity": requested,
            "fulfilled_quantity": fulfilled,
            "unmet_quantity": unmet,
            "occurred_at": occurred_at,
            "reason": reason,
            "confirmed_shared_id": confirmed_shared_id,
            "source": source,
            "is_synthetic": False,
        }
