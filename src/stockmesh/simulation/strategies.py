from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
from statistics import mean
from time import perf_counter

import pandas as pd

from stockmesh.analytics.inventory import analyze_inventory_position, estimate_safety_stock
from stockmesh.forecasting.forecast import forecast_demand
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.allocation_schemas import AllocationRequest
from stockmesh.optimization.geography import haversine_km
from stockmesh.optimization.graph import build_business_graph
from stockmesh.simulation.twin import Order
from stockmesh.simulation.world import ANCHOR, DAY, Experiment, simulation_day


def paise(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def rupees(value):
    return Decimal(value) / 100


def product_key(shop_id, product_id):
    return shop_id * 10_000 + product_id


def observed_rows(twin, key):
    # Closed simulated days and fixed pre-simulation history only.
    return [(ANCHOR + timedelta(days=day), sold + missed, missed)
            for day, (sold, missed) in sorted(twin.history[key].items()) if day < twin.day]


def prediction(twin, key):
    rows = observed_rows(twin, key)
    history = pd.DataFrame(rows[-35:], columns=("sale_date", "demand_target", "recorded_unmet"))
    output = forecast_demand(history, 7, shop_id=key[0], canonical_product_id=key[1])
    multiplier = twin.world.scenario.forecast_multiplier
    if twin.world.scenario.name == "forecast_error":
        multiplier *= .55
    return output["predicted_demand"] * multiplier, output


def network_snapshot(twin):
    rows = []
    forecast_day = simulation_day(twin.at) - timedelta(days=1)
    for key in sorted(twin.protected):
        shop_id, product = key
        shop = twin.shops[shop_id]
        predicted, forecast = prediction(twin, key)
        history = [row[1] for row in observed_rows(twin, key)]
        safety = estimate_safety_stock(history, 1)["safety_stock"]
        initial = twin.protected[key] + twin.reserved[key]
        position = analyze_inventory_position(
            current_stock=twin.stock(key), reserved_stock=initial, confirmed_incoming_stock=twin.inbound[key],
            outstanding_backorders=0, predicted_demand=predicted, safety_stock=safety,
            forecast_horizon_days=7, protection_period_days=7, indivisible_unit=True,
        )
        rows.append({
            **position, "shop_id": shop_id, "shop_product_id": product_key(*key), "canonical_product_id": product,
            "unit": "pack", "latitude": shop.latitude, "longitude": shop.longitude, "as_of_date": forecast_day,
            "forecast_freshness": "fresh", "data_age_days": 1, "freshness_threshold_days": 2,
            "data_provenance": "synthetic", "forecast_confidence": forecast["confidence"],
            "selling_price": rupees(twin.products[product].retail),
            "procurement_cost": rupees(twin.products[product].reference_cost),
            "actionable": True, "non_actionable_reasons": [],
        })
    return {"recommendations": rows}


def allocation_request(twin, experiment, *, allow_transfers=True, consolidated=False):
    config = twin.world.scenario
    return AllocationRequest.model_validate({
        "policy": {
            "sourcing_radius_km": config.sourcing_radius_km,
            "transfer_quotes": {
                product.id: {"unit": "pack", "price_per_unit_inr": rupees(
                    product.reference_cost + (product.retail - product.reference_cost) * 2 // 5)}
                for product in twin.products.values() if allow_transfers
            },
            "transport_base_inr": rupees(0 if consolidated else 160),
            "transport_per_km_inr": rupees(0 if consolidated else 2 * config.freight_rate),
            "platform_fee_rate": config.platform_fee_rate,
            "minimum_supplier_margin": config.minimum_margin, "minimum_receiver_margin": config.minimum_margin,
            "include_demo_data": True,
        },
        "solver": {"name": experiment.allocation_solver, "cp_sat_time_limit_seconds": experiment.search_seconds,
                   "random_seed": twin.world.seed % (2**31 - 1)},
        "expected_sell_through": {product: ".99" for product in twin.products},
        "transport_per_unit_km_inr": 0,
    })


def individual_procurement(twin, prediction_by_key, *, only=None):
    config = twin.world.scenario
    for key in sorted(prediction_by_key, key=lambda key: (twin.available(key) + twin.inbound[key], key)):
        shop, product_id = key
        if only is not None and shop not in only:
            continue
        product = twin.products[product_id]
        forecast_daily, safety = prediction_by_key[key]
        peer_incoming = sum(sum(lot.quantity for lot in row[3]) for row in twin.in_transit.values()
                            if (row[1], row[2]) == key)
        position = twin.available(key) + twin.inbound[key] + peer_incoming
        if position > ceil(forecast_daily * 2 + safety):
            continue
        need = max(0, ceil(forecast_daily * min(4, product.shelf_days - 1) + safety) - position)
        if not need:
            continue
        candidates = []
        for supplier in twin.suppliers.values():
            freight = supplier.fixed_freight + ceil(2 * haversine_km(supplier, twin.shops[shop]) * config.freight_rate)
            available = min(need, twin.capacity[twin.day, supplier.id, product_id])
            for quantity in range(available, config.supplier_moq - 1, -1):
                price = supplier.quote(product)
                if quantity >= supplier.discount_min:
                    price = int(Decimal(price) * (1 - supplier.discount_rate))
                cost = quantity * price
                if cost + freight <= twin.available_cash(shop) and cost + freight <= (
                    quantity * product.retail * (1 - config.minimum_margin)
                ):
                    candidates.append((-quantity, (cost + freight) / quantity, supplier.lead_days, supplier.id,
                                       Order(shop, product_id, supplier.id, quantity, cost, freight)))
                    break
        if candidates:
            twin.place(min(candidates)[-1])
        else:
            twin.counts["independent_order_rejections"] += 1


def participating_shops(twin):
    return {shop for shop in twin.shops if twin.world.participates(twin.day, shop)}


def traditional(twin):
    targets = {}
    for key in twin.protected:
        past = [row[1] for row in observed_rows(twin, key)][-28:]
        targets[key] = mean(past), estimate_safety_stock(past, 1)["safety_stock"]
    individual_procurement(twin, targets)


def predictive(twin, experiment: Experiment, *, redistribute=False):
    network = network_snapshot(twin)
    targets = {
        (row["shop_id"], row["canonical_product_id"]): (row["predicted_demand"] / 7, row["safety_stock"])
        for row in network["recommendations"]
    }
    if redistribute:
        participants = participating_shops(twin)
        rows = [row for row in network["recommendations"] if row["shop_id"] in participants]
        request = allocation_request(twin, experiment)
        scoped = {"recommendations": rows}
        day = simulation_day(twin.at)
        graph, _ = build_business_graph(scoped, request.policy, today=day)
        twin.counts["candidate_edges"] += graph.number_of_edges()
        started = perf_counter()
        result = allocate_inventory(scoped, request, today=day)
        twin.statistics["solver_seconds"] += perf_counter() - started
        twin.counts[f"allocation_{result.status.lower()}"] += 1
        for allocation in result.allocations:
            source, destination = allocation.supplier.shop_id, allocation.receiver.shop_id
            product = allocation.supplier.canonical_product_id
            terms = allocation.economics
            identifier = "independent_transfer", next(twin.ids)
            if not twin.dispatch_peer(identifier, source, destination, product, int(allocation.quantity),
                                      paise(terms.transfer_subtotal_inr), paise(terms.transport_cost_inr),
                                      paise(terms.platform_fee_inr), twin.at + 3600):
                twin.counts["transfer_rejections"] += 1
    individual_procurement(twin, targets)
