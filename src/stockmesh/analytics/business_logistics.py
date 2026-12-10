from collections import defaultdict

from stockmesh.analytics.business_common import ZERO, metric, number, quantity_metrics, ratio, utc
from stockmesh.analytics.business_schemas import ReportRecord, Section
from stockmesh.services.execution_store import units


def logistics_report(lines, snapshots, verified, flows, period, shop):
    start, end = period.bounds
    routes = defaultdict(set)
    route_items = {}
    quality = defaultdict(lambda: defaultdict(list))
    cost_rates = defaultdict(list)
    on_time = finished = measured_durations = failures = matured = 0
    observed = []
    records, comparable = [], []
    freight = 0
    for line in lines:
        tx, line_id = line["transaction_id"], line["line_id"]
        key = tx, line_id
        plan = snapshots[tx]
        frozen = plan.get("lines", {}).get(line_id, {})
        buyer = shop is None or shop == line["destination_shop_id"]
        newly_planned = start <= line["created_epoch"] < end and not line["voided"]
        route_key = tx, line["route_id"]
        if newly_planned:
            routes[route_key].add(line_id)
        if route_key not in route_items:
            route_items[route_key] = next((item for item in plan.get("logistics", {}).get("routes", [])
                                           if item["route_id"] == line["route_id"]), None)
        route = route_items[route_key]
        charge = next((item for item in route["charges"] if item["shipment_id"] == line_id), {}) if route else {}
        if buyer and newly_planned and charge.get("independent_paise") is not None:
            comparable.append((charge["independent_paise"], charge["total_paise"]))
        accepted, fully_accepted_at = 0, None
        unit_key = line["canonical_product_id"], line["unit"]
        for row in verified[key]:
            if row["event_type"] != "delivery_verified":
                continue
            detail = row["detail"]
            accepted += detail["accepted_ticks"]
            if accepted == line["quantity_ticks"] and fully_accepted_at is None:
                fully_accepted_at = row["occurred_epoch"]
            if start <= row["occurred_epoch"] < end:
                for label in ("damaged", "missing", "rejected"):
                    if detail.get(f"{label}_ticks"):
                        quality[label][unit_key].append(units(detail[f"{label}_ticks"]))
        deadline = frozen.get("delivery_deadline")
        if fully_accepted_at is not None and start <= fully_accepted_at < end:
            finished += 1
            if deadline is not None:
                measured_durations += 1
                on_time += fully_accepted_at <= deadline
            if line["dispatched_epoch"] is not None:
                observed.append(fully_accepted_at - line["dispatched_epoch"])
        if deadline is not None and start <= deadline < end and line["dispatched_epoch"] is not None:
            matured += 1
            failures += accepted < line["quantity_ticks"]
        posted = flows.get(key, {}).get("freight")
        if buyer and posted is not None:
            freight += posted
            cost_rates[unit_key].append((posted, units(line["quantity_ticks"])))
        records.append(ReportRecord(label=line["standard_name"], values={
            "transaction_id": tx, "shipment_id": line_id, "route_id": line["route_id"], "product_id": unit_key[0],
            "current_state": line["state"], "planned_arrival": utc(frozen["delivery_epoch"]).isoformat() if frozen.get("delivery_epoch") else None,
            "complete_acceptance_at": utc(fully_accepted_at).isoformat() if fully_accepted_at is not None else None,
            **({"estimated_freight_paise": charge.get("total_paise"), "posted_freight_paise": posted,
                "independent_estimate_paise": charge.get("independent_paise")} if buyer else {}),
        }))
    complete_routes = {
        key: route_items[key] for key, ids in routes.items()
        if shop is None and route_items[key] and ids == {row["shipment_id"] for row in route_items[key]["charges"]}
    }
    route_count = len(complete_routes)
    distance = sum(item["distance_m"] for item in complete_routes.values()) if route_count else None
    independent = sum(value for value, _ in comparable)
    allocated = sum(value for _, value in comparable)
    route_coverage = {"observed": route_count, "eligible": len(routes), "observation": "route groups",
                      "partial": route_count < len(routes)}
    metrics = [
        metric("planned_routes", "Routes assigned to visible proposal lines", len(routes), "routes", "projected",
               "execution_versions", "Distinct transaction and route IDs from non-voided lines created in the period."),
        metric("consolidated_trips", "Planned consolidated trips",
               sum(len(item["charges"]) > 1 for item in complete_routes.values()) if route_count else None,
               "routes", "projected", "execution_versions", "Complete admin-visible routes with two or more assigned shipments.", **route_coverage),
        metric("estimated_distance", "Estimated route distance", distance, "m", "projected",
               "execution_versions", "Sum of stored route lengths for fully in-scope route plans, once per route.", **route_coverage),
        metric("estimated_duration", "Estimated route duration",
               sum(item["duration_seconds"] for item in complete_routes.values()) if route_count else None,
               "seconds", "projected", "execution_versions", "Sum of planned route elapsed durations.", **route_coverage),
        metric("route_load", "Mean planned vehicle weight utilization",
               ratio(sum((number(item["weight_utilization"]) for item in complete_routes.values()), ZERO), route_count),
               "ratio", "projected", "execution_versions", "Average of peak planned weight ÷ vehicle weight capacity.", **route_coverage),
        metric("tracked_distance", "Actual tracked journey distance", None, "m", "recorded", "execution_events",
               "Requires trip odometer or telematics records; verified handovers record timestamps only."),
        metric("on_time_delivery", "On-time full delivery rate", ratio(on_time, measured_durations), "ratio", "recorded",
               "execution_events", "Fully accepted by the approved deadline ÷ fully accepted lines with a known deadline.",
               observed=measured_durations, eligible=finished, observation="fully accepted shipment lines"),
        metric("delivery_failure_rate", "Due shipment incomplete rate", ratio(failures, matured), "ratio", "recorded",
               "execution_events", "Incomplete dispatched shipments ÷ dispatched shipments with a deadline within the window.",
               observed=failures, eligible=matured, observation="dispatched shipment lines due in period"),
        metric("verified_duration", "Mean verified dispatch-to-delivery duration", ratio(sum(observed), len(observed)), "seconds",
               "recorded", "execution_events", "Elapsed seconds from dispatch to full acceptance.", observed=len(observed)),
        metric("completed_shipments", "Completed shipments", finished, "count", "recorded", "execution_events",
               "Distinct shipment lines reaching full verified acceptance during the window.", observed=finished),
        metric("transport_paid_obligation", "Posted transportation expenses", freight if shop is None or cost_rates else None,
               "paise", "recorded", "execution_finance", "Freight posted at dispatch for each authorized paying line."),
        metric("estimated_independent_cost", "Comparable independent delivery cost", independent if comparable else None,
               "paise", "projected", "execution_versions", "Sum of Phase 4 comparable independent costs on priced shipment lines.",
               observed=len(comparable)),
        metric("estimated_consolidated_cost", "Comparable consolidated cost", allocated if comparable else None,
               "paise", "projected", "execution_versions", "Phase 4 allocated charges on the same comparable shipment lines.",
               observed=len(comparable)),
        metric("logistics_savings", "Estimated consolidation savings", independent - allocated if comparable else None,
               "paise", "projected", "execution_versions", "Independent estimates minus allocated route expense on matched shipments.",
               observed=len(comparable)),
        metric("realized_logistics_savings", "Realized consolidation savings", None, "paise", "recorded",
               "execution_finance", "A verified actual-cost counterfactual is required."),
        metric("unscheduled", "Unscheduled optimization shipments", None, "count", "projected", "execution_versions",
               "Execution retains accepted, fully routed plans. Unexecuted optimizer outputs are not durably archived."),
    ]
    for kind in ("damaged", "missing", "rejected"):
        metrics.extend(quantity_metrics(kind, f"{kind.title()} delivery quantities", quality[kind], "recorded",
                                        "execution_events", "Verified handover quantities by product and standardized unit."))
    for (product, unit), values in sorted(cost_rates.items()):
        amounts, quantities = map(sum, zip(*values))
        metrics.append(metric("cost_per_unit", "Freight per dispatched unit", ratio(amounts, quantities), f"paise/{unit}",
                              "recorded", "execution_finance", "Posted freight ÷ dispatched quantity of the same product.",
                              observed=len(values), product_id=product))
    return Section(name="logistics", metrics=metrics, records=records)
