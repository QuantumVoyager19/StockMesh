from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal
from math import ceil

from pydantic import ValidationError

from stockmesh.optimization.allocation_schemas import AllocationResult, InventoryAllocation
from stockmesh.optimization.logistics_schemas import (
    Coordinates, LogisticsIssue, LogisticsRequest, Shipment, ShipmentTerms, StopTerms, Window,
)
from stockmesh.optimization.procurement_costs import apportion
from stockmesh.optimization.procurement_schemas import ProcurementResult


@dataclass(frozen=True)
class ProcurementTerms:
    product_paise: int
    platform_paise: int


@dataclass
class ShipmentSet:
    shipments: dict[str, Shipment]
    locations: dict[str, Coordinates]
    transfers: dict[str, InventoryAllocation]
    purchases: dict[str, ProcurementTerms]
    orders: dict[str, set[str]]
    rejected: list[LogisticsIssue]


def build_shipments(network, allocation: AllocationResult, procurement: ProcurementResult, request: LogisticsRequest):
    locations = dict(request.locations)
    for row in network["recommendations"]:
        try:
            coordinates = Coordinates(latitude=row["latitude"], longitude=row["longitude"])
        except ValidationError:
            continue
        locations[f"shop:{row['shop_id']}"] = coordinates

    result = ShipmentSet({}, locations, {}, {}, {}, [])
    default = ShipmentTerms()
    windows = {
        (window.supplying_shop_product_id, window.receiving_shop_product_id): window
        for window in request.procurement.allocation.delivery_windows
    }
    requirements = {rule.shop_product_id: rule for rule in request.procurement.requirements}
    seen = set()
    for item in allocation.allocations:
        seller, buyer = item.supplier, item.receiver
        identity = seller.shop_product_id, buyer.shop_product_id
        shipment_id = f"transfer:{identity[0]}:{identity[1]}"
        _unique(seen, shipment_id)
        metadata = request.shipments.get(shipment_id, default)
        window = windows.get(identity)
        requirement = requirements.get(buyer.shop_product_id)
        expiry = _midnight(window.expiry_date, request) if window and window.expiry_date else None
        deadline = _end_of_day(window.latest_arrival_date, request) if window and window.latest_arrival_date else None
        if requirement:
            received_by = _end_of_day(requirement.deadline, request)
            deadline = min(deadline, received_by) if deadline else received_by
        result.transfers[shipment_id] = item
        _add(
            result, request, metadata, expiry, deadline, None,
            shipment_id=shipment_id, source_recommendation_id=shipment_id,
            source="transfer", source_approval_status=item.status,
            pickup_location_id=f"shop:{seller.shop_id}", delivery_location_id=f"shop:{buyer.shop_id}",
            supplier_shop_id=seller.shop_id, recipient_shop_id=buyer.shop_id,
            recipient_shop_product_id=buyer.shop_product_id, canonical_product_id=buyer.canonical_product_id,
            quantity=item.quantity, unit=buyer.unit, demo_only=item.demo_only,
        )

    purchased = defaultdict(Decimal)
    for index, order in enumerate(procurement.orders, start=1):
        order_id = f"order:{index}"
        records = []
        for product_index, line in enumerate(order.products, start=1):
            if sum(purchase.quantity for purchase in line.purchases) != line.quantity:
                raise ValueError("procurement_order_quantity_mismatch")
            for purchase in line.purchases:
                shop_product = purchase.shop_product
                if line.quote.canonical_product_id != shop_product.canonical_product_id or line.quote.unit != shop_product.unit:
                    raise ValueError("procurement_quote_identity_mismatch")
                shipment_id = f"procurement:{index}:{product_index}:{shop_product.shop_product_id}"
                _unique(seen, shipment_id)
                purchased[shop_product.shop_product_id] += purchase.quantity
                records.append((shipment_id, line, purchase))
        result.orders[order_id] = {key for key, _, _ in records}
        flags = {}
        for shop, cost in order.cost_by_shop.items():
            weights = {
                position: purchase.product_paise
                for position, (_, _, purchase) in enumerate(records)
                if purchase.shop_product.shop_id == shop
            }
            weights = weights if any(weights.values()) else dict.fromkeys(weights, 1)
            flags.update(apportion(cost.platform_fee_paise, weights))
        for position, (shipment_id, line, purchase) in enumerate(records):
            buyer = purchase.shop_product
            if position not in flags:
                raise ValueError("procurement_fee_allocation_mismatch")
            requirement = requirements.get(buyer.shop_product_id)
            deadline = _end_of_day(requirement.deadline, request) if requirement else None
            expiry = _midnight(line.quote.expiry_date, request) if line.quote.expiry_date else None
            if expiry and requirement:
                expiry -= timedelta(days=requirement.minimum_shelf_life_days)
            result.purchases[shipment_id] = ProcurementTerms(purchase.product_paise, flags[position])
            profile = request.cargo.get(buyer.canonical_product_id)
            if profile and line.quote.weight_grams_per_unit is not None:
                if profile.weight_grams_per_unit != line.quote.weight_grams_per_unit:
                    result.rejected.append(LogisticsIssue(
                        shipment_id=shipment_id, reason="cargo_weight_disagrees_with_supplier_quote",
                    ))
                    continue
            _add(
                result, request, request.shipments.get(shipment_id, default), expiry, deadline,
                _end_of_day(line.quote.valid_until, request),
                shipment_id=shipment_id, source_recommendation_id=shipment_id,
                source="procurement", source_approval_status=order.status,
                pickup_location_id=f"supplier:{order.supplier_id}", delivery_location_id=f"shop:{buyer.shop_id}",
                supplier_id=order.supplier_id, supplier_quote_id=line.quote.quote_id,
                procurement_order_id=order_id, recipient_shop_id=buyer.shop_id,
                recipient_shop_product_id=buyer.shop_product_id, canonical_product_id=buyer.canonical_product_id,
                quantity=purchase.quantity, unit=buyer.unit,
                demo_only=order.supplier_provenance == "synthetic" or buyer.data_provenance != "merchant",
            )
    balances = {row.snapshot.shop_product_id: row.procurement_quantity for row in procurement.shortages}
    if {key: value for key, value in balances.items() if value} != dict(purchased):
        raise ValueError("procurement_shipment_totals_do_not_match_shortages")
    if any(key not in seen for key in request.shipments):
        result.rejected.extend(
            LogisticsIssue(shipment_id=key, reason="shipment_override_does_not_match_current_plan")
            for key in sorted(set(request.shipments) - seen)
        )
    return result


def _unique(seen, shipment_id):
    if shipment_id in seen:
        raise ValueError("duplicate_source_recommendation")
    seen.add(shipment_id)


def _midnight(day, request):
    return datetime.combine(day, time.min, tzinfo=request.planning_start.tzinfo)


def _end_of_day(day, request):
    return _midnight(day, request) + timedelta(days=1)


def _restricted(terms, upper, start):
    limit = min(terms.window.end_seconds, ceil((upper - start).total_seconds()) - 1) if upper else terms.window.end_seconds
    if terms.window.start_seconds + terms.service_seconds > limit:
        return None
    return terms.model_copy(update={"window": Window(start_seconds=terms.window.start_seconds, end_seconds=limit)})


def _add(result, request, metadata, expiry, deadline, pickup_deadline, **fields):
    key = fields["shipment_id"]
    source, destination = fields["pickup_location_id"], fields["delivery_location_id"]
    cargo = request.cargo.get(fields["canonical_product_id"])
    pickup = metadata.pickup or getattr(request.stop_terms.get(source), "pickup", None)
    delivery = metadata.delivery or getattr(request.stop_terms.get(destination), "delivery", None)
    expiries = [date for date in (expiry, metadata.expires_at) if date is not None]
    expiry = min(expiries) if expiries else None
    if source not in result.locations or destination not in result.locations:
        reason = "missing_pickup_or_delivery_coordinates"
    elif cargo is None or cargo.unit != fields["unit"]:
        reason = "missing_or_incompatible_cargo_profile"
    elif not pickup or not delivery:
        reason = "missing_pickup_or_delivery_terms"
    elif cargo.requires_expiry and expiry is None:
        reason = "missing_required_expiry"
    else:
        cutoffs = [date for date in (expiry, deadline) if date is not None]
        pickup = _restricted(pickup, pickup_deadline, request.planning_start)
        delivery = _restricted(delivery, min(cutoffs) if cutoffs else None, request.planning_start)
        if pickup and delivery:
            grams = _load(fields["quantity"], cargo.weight_grams_per_unit)
            volume = _load(fields["quantity"], cargo.volume_ml_per_unit)
            if max(grams, volume) <= 10**12:
                result.shipments[key] = Shipment(
                    **fields, weight_grams=grams, volume_ml=volume, storage=cargo.storage,
                    pickup_coordinates=result.locations[source], delivery_coordinates=result.locations[destination],
                    pickup=pickup, delivery=delivery, priority=metadata.priority,
                    extra_cost_paise=metadata.extra_cost_paise,
                )
                return
            reason = "shipment_capacity_integer_range_exceeded"
        else:
            reason = "pickup_or_delivery_deadline_impossible"
    result.rejected.append(LogisticsIssue(shipment_id=key, reason=reason))


def _load(quantity, coefficient):
    return int((quantity * coefficient).to_integral_value(rounding=ROUND_CEILING))
