from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from math import ceil, floor
from time import perf_counter
from uuid import uuid4

from stockmesh.api.execution_schemas import ProposalRequest
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.logistics import route_proposals
from stockmesh.optimization.logistics_shipments import build_shipments
from stockmesh.optimization.procurement import plan_procurement
from stockmesh.optimization.procurement_costs import merchandise_cost
from stockmesh.optimization.procurement_schemas import ProcurementRequest, ProcurementResult
from stockmesh.preprocessing.units import normalize_unit
from stockmesh.services.analysis import analyze_network_inventory
from stockmesh.services.replay_clock import replay_clock
from stockmesh.services.execution_store import (
    ADMIN, ExecutionConflict, claim_command, db_ticks, digest, dump, event, finish_command,
    inventory_versions, replay, ticks,
)


def create_proposal(db, body: ProposalRequest, key: str, now: int, *, replacement_of: str | None = None,
                    shop_scope: frozenset[int] | None = None, observe_plan=None):
    started = perf_counter()
    signature = ("propose", replacement_of, body.model_dump(mode="json"))
    request_hash = digest(signature if shop_scope is None else (*signature, sorted(shop_scope)))
    withdrawn = set()
    with db.connection() as connection:
        previous = replay(db, connection, ADMIN, key, request_hash)
        if not previous and replacement_of:
            row = db.execute(
                connection, "SELECT state FROM execution_transactions WHERE transaction_id = ?", (replacement_of,),
            ).fetchone()
            if row is None or row["state"] not in {"cancelled", "rejected", "expired"}:
                raise ExecutionConflict("Replacement requires a cancelled, rejected or expired undelivered proposal")
            actors = db.execute(
                connection, "SELECT actor FROM execution_events WHERE transaction_id = ? "
                "AND event_type IN ('proposal_rejected','group_cancelled_requires_fresh_procurement_and_routing')",
                (replacement_of,),
            ).fetchall()
            withdrawn = {int(row["actor"].split(":")[1]) for row in actors if row["actor"].startswith("shop:")}
    if previous is not None:
        return previous
    if body.planning.matrix.provider == "osrm":
        raise ValueError("Execution proposals require a supplied or offline matrix")
    deadline = floor(body.approval_deadline.timestamp())
    if not now < deadline <= now + 3600:
        raise ValueError("Approval deadline must be within the next hour")
    planning = body.planning
    horizon = planning.procurement.allocation.policy.horizon_days
    analysis_options = {"shop_ids": shop_scope} if shop_scope is not None else {}
    network = analyze_network_inventory(db, requested_horizon_days=horizon, **analysis_options)
    if withdrawn:
        network["recommendations"] = [row for row in network["recommendations"] if row["shop_id"] not in withdrawn]
    clock = replay_clock.get()
    today = clock.now().date() if clock else date.today()
    allocation = allocate_inventory(network, planning.procurement.allocation, today=today)
    procurement = plan_procurement(network, allocation, planning.procurement, today=today)
    routing = route_proposals(network, allocation, procurement, planning, today=today)
    if observe_plan:
        observe_plan(network, allocation, procurement, routing)
    if (
        allocation.status not in {"OPTIMAL", "FEASIBLE"} or procurement.status not in {"OPTIMAL", "FEASIBLE"}
        or routing.status not in {"OPTIMAL", "FEASIBLE"} or not routing.routes or routing.unscheduled
    ):
        raise ExecutionConflict("An executable plan needs complete validated routes and available upstream plans")
    sources = build_shipments(network, allocation, procurement, planning)
    rows = {row["shop_product_id"]: row for row in network["recommendations"]}
    if clock is None:
        now += floor(perf_counter() - started)
    if now >= deadline:
        raise ExecutionConflict("Approval deadline elapsed while validating the plan")
    lines = _plan_lines(sources, routing, rows, planning, deadline, now)
    terms = {
        "horizon_days": horizon, "payment_terms": body.payment_terms,
        "reservation_minutes": body.reservation_minutes, "approval_deadline": deadline,
        "lines": lines, "logistics": routing.model_dump(mode="json"),
        "procurement": procurement.model_dump(mode="json"),
        "transfer_allocations": [item.model_dump(mode="json") for item in allocation.allocations],
        "policy": planning.procurement.allocation.policy.model_dump(mode="json"),
        "planning_input": planning.model_dump(mode="json"),
        "replacement_of": replacement_of, "withdrawn_shops": sorted(withdrawn),
        "approved_overstock": {
            str(row.snapshot.shop_product_id): str(row.overstock_quantity) for row in procurement.shortages
        },
    }
    recommendation = digest({
        "lines": lines, "route": terms["logistics"]["routes"], "payment_terms": body.payment_terms,
    })
    participants = {
        shop for line in lines.values() for shop in (line["source_shop_id"], line["destination_shop_id"])
        if shop is not None
    }
    tx_id = uuid4().hex
    with db.transaction() as connection:
        repeated = claim_command(db, connection, ADMIN, key, request_hash)
        if repeated is not None:
            return repeated
        product_ids = {
            product for line in lines.values()
            for product in (line["source_product_id"], line["destination_product_id"]) if product is not None
        }
        versions = inventory_versions(db, connection, product_ids)
        for product_id in product_ids:
            row, version = rows[product_id], versions[str(product_id)]
            if (
                version["current_stock"] != db_ticks(row["current_stock"])
                or version["reserved_stock"] != db_ticks(row["reserved_stock"])
                or version["shop_id"] != row["shop_id"]
                or version["canonical_product_id"] != row["canonical_product_id"]
                or normalize_unit(version["unit"]) != normalize_unit(row["unit"])
                or Decimal(version["selling_price"]) != Decimal(str(row["selling_price"]))
                or Decimal(version["procurement_cost"]) != Decimal(str(row["procurement_cost"]))
            ):
                raise ExecutionConflict("Inventory or catalog changed during recommendation generation")
        terms["inventory_versions"] = versions
        inserted = db.execute(
            connection, "INSERT INTO execution_transactions (transaction_id, recommendation_hash, state, version, "
            "created_epoch, approval_deadline) VALUES (?, ?, 'proposed', 1, ?, ?) "
            "ON CONFLICT (recommendation_hash) DO NOTHING RETURNING transaction_id",
            (tx_id, recommendation, now, deadline),
        ).fetchone()
        if inserted is None:
            raise ExecutionConflict("Recommendation was already converted")
        db.execute(connection, "INSERT INTO execution_versions VALUES (?, 1, ?)", (tx_id, dump(terms)))
        for shop_id in sorted(participants):
            db.execute(connection, "INSERT INTO execution_participants VALUES (?, ?)", (tx_id, shop_id))
        for line_id, line in sorted(lines.items(), key=lambda pair: pair[1]["claim"]):
            claim = db.execute(
                connection, "INSERT INTO execution_claims VALUES (?, ?) "
                "ON CONFLICT (claim_key) DO NOTHING RETURNING claim_key", (line["claim"], tx_id),
            ).fetchone()
            if claim is None:
                raise ExecutionConflict("A shipment from this recommendation is already claimed")
            db.execute(
                connection,
                "INSERT INTO execution_lines (transaction_id, line_id, route_id, source_kind, source_product_id, "
                "destination_product_id, source_shop_id, destination_shop_id, canonical_product_id, unit, "
                "quantity_ticks, product_paise, freight_paise, platform_paise) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (tx_id, line_id, *(
                    line[field] for field in (
                        "route_id", "source_kind", "source_product_id", "destination_product_id",
                        "source_shop_id", "destination_shop_id", "canonical_product_id", "unit",
                        "quantity_ticks", "product_paise", "freight_paise", "platform_paise",
                    )
                )),
            )
        transaction = {"transaction_id": tx_id, "state": "proposed"}
        event(db, connection, transaction, ADMIN, "recommendation_converted", now,
              {"hash": recommendation, "replacement_of": replacement_of})
        event(db, connection, transaction, ADMIN, "approval_requested", now, state="awaiting_approval")
        result = {"transaction_id": tx_id, "state": transaction["state"], "version": 1}
        finish_command(db, connection, ADMIN, key, result)
        return result


def _plan_lines(sources, routing, rows, planning, approval_deadline, now):
    economics = {item.shipment_id: item for item in routing.economics if item.source == "transfer"}
    wholesale = {item.shop_id: item for item in routing.economics if item.source == "procurement"}
    lines = {}
    fleet = {vehicle.vehicle_id: vehicle for vehicle in planning.fleet}
    for route in routing.routes:
        remaining_duty_slack = (
            floor(planning.planning_start.timestamp()) + fleet[route.vehicle_id].availability.end_seconds
            - ceil(route.stops[-1].arrival.timestamp())
        )
        for charge in route.charges:
            key = charge.shipment_id
            shipment = sources.shipments[key]
            if key in lines:
                raise ExecutionConflict("Duplicate routed shipment")
            pickup = next(stop for stop in route.stops if stop.shipment_id == key and stop.kind == "pickup")
            delivery = next(stop for stop in route.stops if stop.shipment_id == key and stop.kind == "delivery")
            earliest_pickup = ceil(pickup.arrival.timestamp())
            expected_delivery = ceil(delivery.departure.timestamp())
            pickup_end = floor(planning.planning_start.timestamp()) + shipment.pickup.window.end_seconds
            delivery_end = floor(planning.planning_start.timestamp()) + shipment.delivery.window.end_seconds
            latest_dispatch = min(
                pickup_end - shipment.pickup.service_seconds,
                delivery_end - (expected_delivery - earliest_pickup),
                earliest_pickup + remaining_duty_slack,
            )
            if latest_dispatch < max(earliest_pickup, approval_deadline, now):
                raise ExecutionConflict("Route has no usable dispatch window after approval")
            buyer = shipment.recipient_shop_product_id
            source = sources.transfers.get(key)
            item = sources.purchases.get(key)
            source_product = source.supplier.shop_product_id if source else None
            claim = digest((
                shipment.source, source_product if source else shipment.supplier_id, buyer,
                shipment.canonical_product_id, rows[buyer]["as_of_date"],
            ))
            lines[key] = {
                "route_id": route.route_id, "source_kind": shipment.source,
                "source_product_id": source_product, "destination_product_id": buyer,
                "source_shop_id": shipment.supplier_shop_id, "destination_shop_id": shipment.recipient_shop_id,
                "canonical_product_id": shipment.canonical_product_id, "unit": shipment.unit,
                "quantity_ticks": ticks(shipment.quantity), "claim": claim,
                "product_paise": _whole_paise(source.economics.transfer_subtotal_inr * 100) if source else item.product_paise,
                "freight_paise": charge.total_paise,
                "platform_paise": _whole_paise(source.economics.platform_fee_inr * 100) if source else item.platform_paise,
                "buyer_margin": str(economics[key].expected_margin if source else wholesale[shipment.recipient_shop_id].expected_margin),
                "seller_margin": str(source.economics.supplier_margin) if source else None,
                "pickup_epoch": earliest_pickup, "delivery_epoch": expected_delivery,
                "delivery_not_before": ceil(planning.planning_start.timestamp()) + shipment.delivery.window.start_seconds,
                "dispatch_by": latest_dispatch, "delivery_deadline": delivery_end,
                "order_id": shipment.procurement_order_id, "quote_id": shipment.supplier_quote_id,
                "forecast_date": rows[buyer]["as_of_date"],
            }
    return lines


def _whole_paise(value):
    if value < 0 or value != value.to_integral_value():
        raise ExecutionConflict("Agreed transaction totals must be exact integer paise")
    return int(value)


def verify_supplier_group(terms, lines, now):
    """Recheck the frozen quotation, MOQ, tier, and split before any PO is created."""
    planning = terms["planning_input"]
    request = ProcurementRequest.model_validate(planning["procurement"])
    result = ProcurementResult.model_validate(terms["procurement"])
    planning_zone = datetime.fromisoformat(planning["planning_start"].replace("Z", "+00:00")).tzinfo
    market_day = datetime.fromtimestamp(now, planning_zone).date()
    suppliers = {profile.supplier_id: profile for profile in request.suppliers}
    by_line = {line["line_id"]: line for line in lines}
    aggregate = defaultdict(int)
    matched = set()
    for order_index, order in enumerate(result.orders, start=1):
        supplier = suppliers[order.supplier_id]
        quoted = {quote.quote_id: quote for quote in supplier.catalogue}
        order_value, order_units = 0, defaultdict(int)
        for product_index, item in enumerate(order.products, start=1):
            quote = quoted[item.quote.quote_id]
            quantity = ticks(item.quantity)
            if (
                quote != item.quote or not quote.valid_from <= market_day <= quote.valid_until
                or quantity % ticks(quote.order_multiple or quote.pack_size)
                or (quote.minimum_quantity is not None and quantity < ticks(quote.minimum_quantity))
                or (quote.maximum_quantity is not None and quantity > ticks(quote.maximum_quantity))
            ):
                raise ExecutionConflict("Supplier quotation or product order limits require re-optimization")
            bucket = supplier.supplier_id, quote.quote_id
            aggregate[bucket] += quantity
            if aggregate[bucket] > ticks(quote.available_quantity):
                raise ExecutionConflict("Collective order exceeds confirmed quote capacity")
            cost, tiers = merchandise_cost(quote, quantity)
            if tiers != item.applied_tiers or cost != sum(purchase.product_paise for purchase in item.purchases):
                raise ExecutionConflict("Collective product prices no longer reconcile with the discount tier")
            order_value += cost
            order_units[quote.unit] += quantity
            for purchase in item.purchases:
                line_id = f"procurement:{order_index}:{product_index}:{purchase.shop_product.shop_product_id}"
                line = by_line.get(line_id)
                if line is None or (
                    line["quantity_ticks"] != ticks(purchase.quantity)
                    or line["product_paise"] != purchase.product_paise
                    or line["destination_shop_id"] not in supplier.covered_shop_ids
                    or line["quantity_ticks"] % ticks(quote.pack_size)
                ):
                    raise ExecutionConflict("Approved procurement group no longer matches the supplier order")
                matched.add(line_id)
        if order_value < supplier.minimum_order_value_paise or (
            supplier.minimum_order_quantity is not None
            and order_units[supplier.minimum_order_unit] < ticks(supplier.minimum_order_quantity)
        ):
            raise ExecutionConflict("Supplier MOQ requires re-optimization")
    if matched != set(by_line):
        raise ExecutionConflict("Procurement group is incomplete")
