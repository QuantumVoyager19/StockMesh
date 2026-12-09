from collections import Counter
from collections.abc import Mapping
from datetime import date
from decimal import Decimal

from pydantic import ValidationError

from stockmesh.optimization.schemas import NetworkRow, Rejection, ShortageStore, SurplusStore
from stockmesh.preprocessing.units import normalize_unit


def adapt_network_analysis(
    payload: Mapping, *, today: date, include_demo_data: bool
) -> tuple[list[SurplusStore], list[ShortageStore], list[Rejection]]:
    """Validate both the service result and its serialized HTTP form."""
    rows = payload.get("recommendations")
    if not isinstance(rows, list):
        raise ValueError("Network analysis must contain a recommendations list")

    ids = Counter(
        row["shop_product_id"]
        for row in rows
        if isinstance(row, Mapping) and type(row.get("shop_product_id")) is int
    )
    shop_products = Counter(
        (row["shop_id"], row["canonical_product_id"])
        for row in rows
        if isinstance(row, Mapping)
        and type(row.get("shop_id")) is int
        and type(row.get("canonical_product_id")) is int
    )
    surplus, shortages, rejected = [], [], []
    for index, raw in enumerate(rows):
        try:
            row = NetworkRow.model_validate(raw)
        except ValidationError as error:
            reasons = [
                f"{'.'.join(map(str, item['loc'])) or 'row'}:{item['type']}"
                for item in error.errors()
            ]
            if isinstance(raw, Mapping) and isinstance(raw.get("non_actionable_reasons"), list):
                reasons.extend(reason for reason in raw["non_actionable_reasons"] if isinstance(reason, str))
            rejected.append(Rejection(row_index=index, reasons=reasons))
            continue

        reasons = _row_reasons(row, today, include_demo_data)
        if ids[row.shop_product_id] > 1:
            reasons.append("duplicate_shop_product_id")
        if shop_products[row.shop_id, row.canonical_product_id] > 1:
            reasons.append("duplicate_shop_canonical_product")
        try:
            unit = normalize_unit(row.unit)
        except ValueError:
            unit = row.unit
            reasons.append("invalid_unit")
        if reasons:
            rejected.append(Rejection(row_index=index, reasons=list(dict.fromkeys(reasons))))
            continue

        values = row.model_dump()
        values["unit"] = unit
        if row.transferable_surplus > 0:
            surplus.append(SurplusStore.model_validate(values))
        if row.shortage > 0:
            shortages.append(ShortageStore.model_validate(values))
    return surplus, shortages, rejected


def _row_reasons(row: NetworkRow, today: date, include_demo_data: bool) -> list[str]:
    reasons = list(row.non_actionable_reasons)
    if not row.actionable:
        reasons.append("not_actionable")
    if not row.transfer_allowed:
        reasons.append("transfer_blocked")
    age = (today - row.as_of_date).days
    if (
        row.forecast_freshness != "fresh"
        or row.data_age_days != age
        or not 0 <= age <= min(row.freshness_threshold_days, 2)
    ):
        reasons.append("forecast_not_fresh")
    if row.data_provenance == "no_data":
        reasons.append("no_demand_provenance")
    elif row.data_provenance != "merchant" and not include_demo_data:
        reasons.append("demo_provenance_disabled")
    # Source values are serialized floats. Tolerate float conversion noise only.
    unreserved = row.current_stock - row.reserved_stock
    if (
        unreserved < 0
        or abs(row.available_stock - unreserved) > Decimal("0.000001")
        or row.transferable_surplus > min(unreserved, row.available_stock) + Decimal("0.000001")
        or (row.transferable_surplus > 0 and row.shortage > 0)
    ):
        reasons.append("unsafe_stock_quantities")
    return reasons
