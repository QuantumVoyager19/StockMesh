import logging
from datetime import date
from time import perf_counter

from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.logistics_economics import reprice
from stockmesh.optimization.logistics_matrix import MatrixError, build_matrix, road_geometry
from stockmesh.optimization.logistics_routes import independent_costs, route_recommendation, validate_trip
from stockmesh.optimization.logistics_schemas import LogisticsIssue, LogisticsRequest, LogisticsResult
from stockmesh.optimization.logistics_shipments import build_shipments
from stockmesh.optimization.logistics_solver import RoutingOutcome, solve_routes
from stockmesh.optimization.procurement import plan_procurement
from stockmesh.optimization.procurement_matching import prepare_demands


logger = logging.getLogger(__name__)


def plan_logistics(network, request: LogisticsRequest, *, today: date | None = None) -> LogisticsResult:
    started = perf_counter()
    today = today or date.today()
    allocation = allocate_inventory(network, request.procurement.allocation, today=today)
    procurement = plan_procurement(network, allocation, request.procurement, today=today)
    result = route_proposals(network, allocation, procurement, request, today=today)
    result.execution_time_ms = (perf_counter() - started) * 1000
    return result


def route_proposals(network, allocation, procurement, request: LogisticsRequest, *, today: date):
    """Plan against verified upstream quantities, then validate and reprice each route."""
    started = perf_counter()
    source = build_shipments(network, allocation, procurement, request)
    excluded = {
        issue.shipment_id: issue.reason for issue in source.rejected
        if issue.reason != "shipment_override_does_not_match_current_plan"
    }
    diagnostics = [
        issue for issue in source.rejected if issue.reason == "shipment_override_does_not_match_current_plan"
    ]
    matrix, routes, economics = None, [], []
    standalone, remaining = {}, {}
    rounds, solver_time = 0, 0.0
    outcome = RoutingOutcome("UNKNOWN", "not_run", {})
    try:
        excluded.update(_order_holds(source, set(excluded)))
        remaining = {key: item for key, item in source.shipments.items() if key not in excluded}
        if allocation.status not in {"OPTIMAL", "FEASIBLE"} or procurement.status not in {"OPTIMAL", "FEASIBLE"}:
            diagnostics.append(LogisticsIssue(reason="upstream_plan_unavailable_or_partial"))
        if not remaining:
            outcome = RoutingOutcome("FEASIBLE", "no_eligible_shipments", {})
        else:
            if len(remaining) > 150:
                raise ValueError("shipment_count_exceeds_routing_model_limit")
            used = {
                location for item in remaining.values()
                for location in (item.pickup_location_id, item.delivery_location_id)
            }
            used.update(
                location for vehicle in request.fleet
                for location in (vehicle.start_location_id, vehicle.end_location_id)
            )
            if used - source.locations.keys():
                raise ValueError("missing_fleet_depot_coordinates")
            matrix = build_matrix(request.matrix, {key: source.locations[key] for key in used})
            standalone = independent_costs(remaining, request.fleet, matrix)
            demands, _, _, _, _ = prepare_demands(network, allocation, request.procurement, today)
            deadline = perf_counter() + request.search_seconds
            for attempt in range(request.max_reoptimization_rounds + 1):
                if not remaining:
                    outcome = RoutingOutcome("FEASIBLE", "all_remaining_shipments_excluded", {})
                    break
                rounds = attempt
                solver_started = perf_counter()
                budget = max(0, deadline - solver_started) / (request.max_reoptimization_rounds + 1 - attempt)
                options = {"solution_limit": request.solution_limit} if request.solution_limit is not None else {}
                outcome = solve_routes(remaining, request.fleet, matrix, request.method, budget, **options)
                solver_time += (perf_counter() - solver_started) * 1000
                if outcome.status not in {"OPTIMAL", "FEASIBLE"}:
                    break
                candidate_routes, rejected, covered = _validate_routes(
                    outcome, remaining, source, matrix, standalone, request
                )
                # An incomplete procurement order cannot keep its pooled quote.
                rejected.update(_order_holds(source, set(excluded) | (set(remaining) - covered) | set(rejected)))
                if not rejected:
                    updated, financial, warnings = reprice(
                        candidate_routes, source, procurement, demands, request,
                    )
                    rejected.update(financial)
                    rejected.update(_order_holds(source, set(excluded) | set(rejected)))
                    if not rejected:
                        routes, economics = candidate_routes, updated
                        diagnostics.extend(warnings)
                        break
                excluded.update(rejected)
                remaining = {key: item for key, item in remaining.items() if key not in excluded}
                if not remaining:
                    outcome = RoutingOutcome("FEASIBLE", "all_remaining_shipments_excluded", {})
                    break
                if attempt == request.max_reoptimization_rounds:
                    diagnostics.append(LogisticsIssue(reason="bounded_reoptimization_limit_reached"))
                    excluded.update(dict.fromkeys(remaining, "route_withheld_after_reoptimization_limit"))
                    outcome = RoutingOutcome("UNKNOWN", "bounded_reoptimization_limit_reached", {})
    except MatrixError as error:
        diagnostics.append(LogisticsIssue(reason=str(error)))
        outcome = RoutingOutcome("ERROR", "matrix_provider_failure", {})
    except ValueError as error:
        diagnostics.append(LogisticsIssue(reason=str(error)))
        outcome = RoutingOutcome("MODEL_INVALID", "routing_validation_or_input_failure", {})
    except Exception as error:
        logger.exception("Logistics routing failed")
        diagnostics.append(LogisticsIssue(reason=f"routing_backend_exception:{type(error).__name__}"))
        outcome = RoutingOutcome("ERROR", "routing_backend_failure", {})

    if matrix and matrix.provenance == "osrm_road_estimate" and request.matrix.include_road_geometry:
        for route in routes:
            try:
                route.road_geometry = road_geometry(
                    [stop.coordinates for stop in route.stops], request.matrix.timeout_seconds,
                )
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                diagnostics.append(LogisticsIssue(reason=f"osrm_geometry_unavailable:{route.route_id}"))
    covered = {charge.shipment_id for route in routes for charge in route.charges}
    if routes and set(source.transfers) - covered and source.orders:
        diagnostics.append(LogisticsIssue(reason="procurement_quantities_remain_conditional_on_unrouted_transfers"))
    for order, members in source.orders.items():
        if not members <= covered:
            diagnostics.append(LogisticsIssue(reason=f"supplier_order_requires_procurement_reoptimization:{order}"))
    for key in source.shipments.keys() - covered:
        excluded.setdefault(key, (
            "routing_plan_unavailable" if outcome.status not in {"OPTIMAL", "FEASIBLE"}
            else "no_independent_trip_found_and_shipment_not_routed" if standalone.get(key) is None
            else "not_selected_within_fleet_or_search_limits"
        ))
    total = sum(route.costs.total_paise for route in routes)
    counterfactual = [charge.independent_paise for route in routes for charge in route.charges]
    savings = sum(counterfactual) - total if counterfactual and all(value is not None for value in counterfactual) else None
    assumptions = [
        "Proposed shipments only. Every supplier order is held together if a delivery is removed.",
        "A vehicle runs at most one trip. The recipient pays its shipment's allocated freight.",
        "Consolidation savings use independent feasible trips for the same routed shipments.",
        "Forecasts, supplier terms, and route geometry are planning estimates.",
    ]
    if matrix and matrix.assumption:
        assumptions.append(matrix.assumption)
    return LogisticsResult(
        status="FEASIBLE" if outcome.status == "OPTIMAL" and excluded else outcome.status,
        backend_status=outcome.backend_status, method=request.method,
        execution_time_ms=(perf_counter() - started) * 1000, solver_time_ms=solver_time,
        matrix_provenance=matrix.provenance if matrix else None,
        allocation_status=allocation.status, procurement_status=procurement.status,
        shipments=list(source.shipments.values()), routes=routes, economics=economics,
        total_logistics_paise=total, estimated_consolidation_savings_paise=savings,
        unscheduled=[LogisticsIssue(shipment_id=key, reason=reason) for key, reason in sorted(excluded.items())],
        diagnostics=diagnostics, reoptimization_rounds=rounds, assumptions=assumptions,
    )


def _order_holds(source, excluded):
    return {
        key: f"supplier_order_requires_procurement_reoptimization:{order}"
        for order, members in source.orders.items() if members & excluded
        for key in members - excluded
    }


def _validate_routes(outcome, remaining, source, matrix, standalone, request):
    routes, rejected, covered = [], {}, set()
    fleet = {vehicle.vehicle_id: vehicle for vehicle in request.fleet}
    for vehicle_id, events in sorted(outcome.trips.items()):
        keys = {key for key, _ in events}
        if not keys <= remaining.keys() or covered & keys or vehicle_id not in fleet:
            raise ValueError("routing_returned_unknown_or_duplicate_shipment_or_vehicle")
        try:
            trip = validate_trip(fleet[vehicle_id], events, remaining, matrix)
            route = route_recommendation(trip, remaining, source.locations, matrix, standalone, request)
        except ValueError as error:
            rejected.update(dict.fromkeys(keys, f"route_failed_independent_validation:{error}"))
        else:
            routes.append(route)
        covered.update(keys)
    return routes, rejected, covered
