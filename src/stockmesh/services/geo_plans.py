from datetime import date, datetime, timedelta, timezone

from stockmesh.api.geo_schemas import PreviewRequest, TransactionFilters
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.graph import build_business_graph
from stockmesh.optimization.logistics import route_proposals
from stockmesh.optimization.logistics_schemas import RouteRecommendation, Shipment
from stockmesh.optimization.procurement import plan_procurement
from stockmesh.services.analysis import analyze_network_inventory
from stockmesh.services.execution_store import ADMIN, load_transaction, snapshot
from stockmesh.services.execution_views import transaction_view
from stockmesh.services.geo_features import collection, line, point, position, route_feature


def _visible(filters, coordinates):
    bounds = filters.bounds
    return bounds is None or any(bounds.contains(*coordinate) for coordinate in coordinates)


def _matches(filters, product_id, shops, categories):
    return (
        (filters.product_id is None or filters.product_id == product_id)
        and (filters.shop_id is None or filters.shop_id in shops)
        and (filters.category is None or categories.get(product_id, "").lower() == filters.category.lower())
    )


def _categories(db, connection):
    return {row["canonical_product_id"]: row["category"] for row in db.execute(
        connection, "SELECT canonical_product_id, category FROM canonical_products"
    ).fetchall()}


def preview_layer(db, body: PreviewRequest):
    request, filters = body.planning, body.filters
    policy = request.procurement.allocation.policy
    network = analyze_network_inventory(db, requested_horizon_days=policy.horizon_days)
    graph, phase_one = build_business_graph(network, policy)
    allocation = allocate_inventory(network, request.procurement.allocation)
    procurement = plan_procurement(network, allocation, request.procurement)
    logistics = route_proposals(network, allocation, procurement, request, today=date.today())
    by_shop_product = {item["shop_product_id"]: item for item in network["recommendations"]}
    categories = {item["canonical_product_id"]: item["product_category"] for item in network["recommendations"]}
    features = []
    for donor, receiver, edge in sorted(graph.edges(data=True)):
        candidate = edge["candidate"]
        coordinates = [position(by_shop_product[key]) for key in (donor, receiver)]
        shops = (candidate.supplier.shop_id, candidate.receiver.shop_id)
        if _visible(filters, coordinates) and _matches(filters, candidate.supplier.canonical_product_id, shops, categories):
            features.append(line(
                f"candidate:{donor}:{receiver}", coordinates, kind="candidate",
                label=f"Candidate {shops[0]} → {shops[1]}", status="eligible_candidate",
                supplier_shop_id=shops[0], recipient_shop_id=shops[1],
                canonical_product_id=candidate.supplier.canonical_product_id,
                category=categories.get(candidate.supplier.canonical_product_id),
                quantity=float(candidate.quantity), unit=candidate.supplier.unit,
                direction="pickup_to_delivery", transfer_distance_km=candidate.distance_km,
                freshness=candidate.supplier.forecast_freshness,
                forecast_as_of=candidate.supplier.as_of_date.isoformat(),
                synthetic=candidate.demo_only, geometry_provenance="conceptual_transfer",
            ))
    for transfer in allocation.allocations:
        donor, recipient = transfer.supplier, transfer.receiver
        coordinates = [position(by_shop_product[item.shop_product_id]) for item in (donor, recipient)]
        if _visible(filters, coordinates) and _matches(
            filters, donor.canonical_product_id, (donor.shop_id, recipient.shop_id), categories
        ):
            features.append(line(
                f"allocation:{donor.shop_product_id}:{recipient.shop_product_id}", coordinates,
                kind="allocation", label=f"Proposed transfer {donor.shop_id} → {recipient.shop_id}",
                status=transfer.status, supplier_shop_id=donor.shop_id, recipient_shop_id=recipient.shop_id,
                canonical_product_id=donor.canonical_product_id, quantity=float(transfer.quantity),
                category=categories.get(donor.canonical_product_id),
                unit=donor.unit, solver_status=allocation.status, freshness=donor.forecast_freshness,
                forecast_as_of=donor.as_of_date.isoformat(), synthetic=transfer.demo_only,
                estimated_transfer_inr=str(transfer.economics.transfer_subtotal_inr),
                estimated_logistics_inr=str(transfer.economics.transport_cost_inr),
                direction="pickup_to_delivery", geometry_provenance="conceptual_transfer",
            ))
    suppliers = set()
    shop_savings = {result.shop_id: result.savings_paise for result in procurement.shops}
    for index, order in enumerate(procurement.orders, 1):
        origin = request.locations.get(f"supplier:{order.supplier_id}")
        if origin is None:
            continue
        origin_position = (origin.longitude, origin.latitude)
        for item in order.products:
            for purchase in item.purchases:
                buyer = purchase.shop_product
                coordinates = [origin_position, position(by_shop_product[buyer.shop_product_id])]
                if not _visible(filters, coordinates) or not _matches(filters, buyer.canonical_product_id, (buyer.shop_id,), categories):
                    continue
                if order.supplier_id not in suppliers:
                    suppliers.add(order.supplier_id)
                    features.append(point(
                        f"supplier:{order.supplier_id}", origin_position, kind="supplier",
                        label=order.supplier_id, supplier_id=order.supplier_id,
                        status="proposed_supplier", synthetic=order.supplier_provenance == "synthetic",
                        geometry_provenance="provided_location",
                    ))
                features.append(line(
                    f"procurement:{index}:{item.quote.quote_id}:{buyer.shop_product_id}", coordinates,
                    kind="procurement", label=f"Proposed procurement {order.supplier_id} → {buyer.shop_id}",
                    status=order.status, supplier_id=order.supplier_id, recipient_shop_id=buyer.shop_id,
                    canonical_product_id=buyer.canonical_product_id, quantity=float(purchase.quantity),
                    order_quantity=float(item.quantity), quote_id=item.quote.quote_id, unit=buyer.unit,
                    category=categories.get(buyer.canonical_product_id),
                    quote_unit_price_paise=item.quote.unit_price_paise,
                    quote_valid_until=item.quote.valid_until.isoformat(),
                    approved_quantity=0, supplier_order_landed_paise=order.landed_paise,
                    shop_order_landed_paise=order.cost_by_shop[buyer.shop_id].landed,
                    shop_basket_savings_paise=shop_savings.get(buyer.shop_id),
                    expected_arrival=item.expected_arrival.isoformat(), solver_status=procurement.status,
                    freshness=buyer.forecast_freshness, forecast_as_of=buyer.as_of_date.isoformat(),
                    synthetic=order.supplier_provenance == "synthetic" or buyer.data_provenance != "merchant",
                    geometry_provenance="conceptual_procurement", direction="pickup_to_delivery",
                ))
    features.extend(_routes(logistics.routes, logistics.shipments, filters, categories))
    # Keep a dense candidate graph from consuming all space needed for the
    # selected allocations, routes and suppliers.
    features.sort(key=lambda feature: feature.properties["kind"] == "candidate")
    return collection(
        features[:body.max_connections], has_more=len(features) > body.max_connections,
        graph_source="phase_1_networkx", allocation_status=allocation.status,
        procurement_status=procurement.status, routing_status=logistics.status,
        routing_geometry_source=logistics.matrix_provenance,
        missing_supplier_locations=sum(
            f"supplier:{order.supplier_id}" not in request.locations for order in procurement.orders
        ),
        rejected_pairs=[
            rejection.model_dump(mode="json") for rejection in phase_one.rejected_pairs
            if (shop_row := by_shop_product.get(rejection.supplying_shop_product_id)) is not None
            and (buyer_row := by_shop_product.get(rejection.receiving_shop_product_id)) is not None
            and _matches(filters, shop_row["canonical_product_id"], (shop_row["shop_id"], buyer_row["shop_id"]), categories)
            and _visible(filters, [position(shop_row), position(buyer_row)])
        ][:body.max_connections],
        rejected_rows=[
            item.model_dump(mode="json") for item in phase_one.rejected_rows[:body.max_connections]
        ],
        unscheduled=[item.model_dump(mode="json") for item in logistics.unscheduled[:body.max_connections]],
        assumptions="Explicit planning preview. Candidate and recommended connections create no transactions.",
    )


def _routes(routes, shipments, filters, categories, *, transaction_id=None, status="proposed", states=None):
    by_id = {item.shipment_id: item for item in shipments}
    output, depots = [], set()
    for route in routes:
        relevant = [
            by_id[charge.shipment_id] for charge in route.charges if charge.shipment_id in by_id
            and _matches(filters, by_id[charge.shipment_id].canonical_product_id, (
                by_id[charge.shipment_id].supplier_shop_id, by_id[charge.shipment_id].recipient_shop_id,
            ), categories)
        ]
        coordinates = [(stop.coordinates.longitude, stop.coordinates.latitude) for stop in route.stops]
        if not relevant or not _visible(filters, coordinates):
            continue
        feature = route_feature(route, transaction_id=transaction_id, status=status)
        scope = transaction_id or "preview"
        feature.id = f"route:{scope}:{route.route_id}"
        feature.properties["synthetic"] = any(by_id[charge.shipment_id].demo_only for charge in route.charges if charge.shipment_id in by_id)
        output.append(feature)
        for index, stop in enumerate(route.stops):
            if stop.kind in {"start", "end"} and stop.location_id in depots:
                continue
            if stop.kind in {"start", "end"}:
                depots.add(stop.location_id)
            output.append(point(
                f"stop:{scope}:{route.route_id}:{index}", coordinates[index],
                kind="depot" if stop.kind in {"start", "end"} else "route_stop",
                label=f"{stop.kind.replace('_', ' ').title()} · {stop.location_id}",
                status=(states or {}).get(stop.shipment_id, status), sequence=index,
                route_id=route.route_id, transaction_id=transaction_id,
                shipment_id=stop.shipment_id, arrival=stop.arrival.isoformat(),
                geometry_provenance="planned_stop",
            ))
    return output


def transaction_layer(db, filters: TransactionFilters, actor=ADMIN):
    with db.connection() as connection:
        return _read_transactions(db, connection, filters, actor)


def _read_transactions(db, connection, filters, actor):
    visible_shop = int(actor.removeprefix("shop:")) if actor != ADMIN else None
    categories = _categories(db, connection)
    clauses, params = [], []
    if visible_shop is not None:
        clauses.append("EXISTS (SELECT 1 FROM execution_participants p WHERE p.transaction_id = t.transaction_id AND p.shop_id = ?)")
        params.append(visible_shop)
    if filters.transaction_id:
        load_transaction(db, connection, filters.transaction_id, actor)
        clauses.append("t.transaction_id = ?")
        params.append(filters.transaction_id)
    if filters.start:
        for clause, day in (("t.created_epoch >= ?", filters.start), ("t.created_epoch < ?", filters.end + timedelta(days=1))):
            clauses.append(clause)
            params.append(int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()))
    pending_approval = (
        "EXISTS (SELECT 1 FROM execution_participants p LEFT JOIN execution_approvals a "
        "ON a.transaction_id=p.transaction_id AND a.shop_id=p.shop_id AND a.version=t.version "
        "WHERE p.transaction_id=t.transaction_id AND (a.decision IS NULL OR a.decision <> 'approved'))"
    )
    if filters.status == "approved":
        clauses.append(f"t.state = 'awaiting_approval' AND NOT {pending_approval}")
    elif filters.status == "awaiting_approval":
        clauses.append(f"t.state = 'awaiting_approval' AND {pending_approval}")
    elif filters.status:
        clauses.append("t.state = ?")
        params.append(filters.status)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    rows = db.execute(
        connection, "SELECT t.* FROM execution_transactions t" + where
        + " ORDER BY t.created_epoch DESC, t.transaction_id LIMIT ? OFFSET ?",
        [*params, min(filters.limit, 25) + 1, filters.offset],
    ).fetchall()
    features = []
    for row in rows[:min(filters.limit, 25)]:
        tx_id = row["transaction_id"]
        if row["state"] == "awaiting_approval":
            pending = db.execute(
                connection, "SELECT 1 FROM execution_participants p LEFT JOIN execution_approvals a "
                "ON a.transaction_id=p.transaction_id AND a.shop_id=p.shop_id AND a.version=? "
                "WHERE p.transaction_id=? AND (a.decision IS NULL OR a.decision <> 'approved') LIMIT 1",
                (row["version"], tx_id),
            ).fetchone()
            display_status = "awaiting_approval" if pending else "approved"
        else:
            display_status = row["state"]
        view = transaction_view(db, connection, tx_id, actor)
        plan = snapshot(db, connection, dict(row))
        log = plan["logistics"]
        shipments = [Shipment.model_validate(item) for item in log["shipments"]]
        by_shipment = {item.shipment_id: item for item in shipments}
        states = {item.line_id: item.shipment_status for item in view.lines}
        for item in view.lines:
            if not _matches(filters, item.canonical_product_id, (item.source_shop_id, item.destination_shop_id), categories):
                continue
            planned = by_shipment.get(item.line_id)
            if not planned:
                continue
            # Only a line visible through the existing participant projection
            # can disclose its endpoints. Shops never receive the pooled route.
            coordinates = []
            for route in log["routes"]:
                for stop in route["stops"]:
                    if stop.get("shipment_id") == item.line_id:
                        coordinates.append(position(stop["coordinates"]))
            if len(coordinates) != 2 or not _visible(filters, coordinates):
                continue
            properties = {
                "kind": "transaction_procurement" if item.source_kind == "procurement" else "transaction_transfer",
                "label": f"{item.source_kind.title()} · {display_status.replace('_', ' ')}",
                "status": display_status, "transaction_state": row["state"], "shipment_status": item.shipment_status,
                "transaction_id": tx_id, "shipment_id": item.line_id, "supplier_shop_id": item.source_shop_id,
                "supplier_id": planned.supplier_id, "recipient_shop_id": item.destination_shop_id,
                "canonical_product_id": item.canonical_product_id, "unit": item.unit, "quantity": float(item.quantity),
                "category": categories.get(item.canonical_product_id),
                "accepted_quantity": float(item.accepted), "in_transit_quantity": float(item.in_transit),
                "confirmed_purchase_id": item.purchase_id, "synthetic": planned.demo_only,
                "pickup_epoch": item.pickup_epoch, "delivery_epoch": item.delivery_epoch,
                "geometry_provenance": "conceptual_participant_connection", "direction": "pickup_to_delivery",
            }
            if item.freight_paise is not None:
                properties["estimated_logistics_paise"] = item.freight_paise
            features.append(line(f"{tx_id}:{item.line_id}", coordinates, **properties))
        if visible_shop is None:
            features.extend(_routes(
                [RouteRecommendation.model_validate(route) for route in log["routes"]],
                shipments, filters, categories, transaction_id=tx_id, status=display_status, states=states,
            ))
    return collection(
        features[:500], has_more=len(rows) > min(filters.limit, 25) or len(features) > 500,
        offset=filters.offset, transaction_page_size=min(filters.limit, 25), audience="shop" if visible_shop else "administrator",
        assumptions="Stored itinerary and current transaction states, not vehicle tracking.",
    )
