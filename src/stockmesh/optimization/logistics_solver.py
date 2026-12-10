from dataclasses import dataclass
from math import ceil

from stockmesh.optimization.logistics_routes import Event, baseline
from stockmesh.optimization.logistics_schemas import HORIZON_SECONDS, Status


# Thousandths of km and sixtieths of a minute share denominator 3000.
COST_SCALE = 3000


@dataclass
class RoutingOutcome:
    status: Status
    backend_status: str
    trips: dict[str, list[Event]]


def solve_routes(shipments, fleet, matrix, method, seconds, *, solution_limit=None) -> RoutingOutcome:
    if method != "ortools":
        trips = baseline(shipments, fleet, matrix, independent=method == "independent")
        return RoutingOutcome("FEASIBLE", "deterministic_baseline", trips)
    if seconds <= 0:
        return RoutingOutcome("UNKNOWN", "search_budget_exhausted", {})
    return _optimize(shipments, fleet, matrix, seconds, solution_limit)


def _optimize(shipments, fleet, matrix, seconds, solution_limit):
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2

    keys = sorted(shipments)
    fleet = sorted(fleet, key=lambda vehicle: vehicle.vehicle_id)
    events = [(key, kind) for key in keys for kind in ("pickup", "delivery")]
    locations = [
        shipments[key].pickup_location_id if kind == "pickup" else shipments[key].delivery_location_id
        for key, kind in events
    ]
    terms = [getattr(shipments[key], kind) for key, kind in events]
    handling = [
        term.handling_paise + (shipments[key].extra_cost_paise if kind == "pickup" else 0)
        for (key, kind), term in zip(events, terms)
    ]
    size = len(events)
    starts = list(range(size, size + len(fleet)))
    ends = list(range(size + len(fleet), size + 2 * len(fleet)))
    locations.extend(vehicle.start_location_id for vehicle in fleet)
    locations.extend(vehicle.end_location_id for vehicle in fleet)
    service = [term.service_seconds for term in terms] + [0] * (2 * len(fleet))
    handling += [0] * (2 * len(fleet))
    travel = [[matrix.leg(source, destination) for destination in locations] for source in locations]
    empty_arcs = set(zip(starts, ends))
    upper_cost = sum(
        vehicle.activation_paise * COST_SCALE
        + vehicle.max_distance_m * vehicle.distance_paise_per_km * 3
        + vehicle.max_duration_seconds * vehicle.time_paise_per_minute * 50
        for vehicle in fleet
    ) + sum(handling) * COST_SCALE
    priority_cost = upper_cost + 1
    if priority_cost * (1 + sum(item.priority for item in shipments.values())) > 2**60:
        return RoutingOutcome("MODEL_INVALID", "scaled_routing_cost_exceeds_safe_integer_range", {})

    manager = pywrapcp.RoutingIndexManager(len(locations), len(fleet), starts, ends)
    routing = pywrapcp.RoutingModel(manager)
    solver = routing.solver()
    nodes = [manager.IndexToNode(index) for index in range(routing.Size() + len(fleet))]

    def leg(source, destination):
        node_pair = nodes[source], nodes[destination]
        return (0, 0) if node_pair in empty_arcs else travel[node_pair[0]][node_pair[1]]

    for source in range(routing.Size()):
        for destination in range(len(nodes)):
            if source != destination and leg(source, destination) is None:
                routing.NextVar(source).RemoveValue(destination)

    def distance(source, destination):
        segment = leg(source, destination)
        return segment[0] if segment is not None else 0

    def duration(source, destination):
        segment = leg(source, destination)
        return service[nodes[source]] + (segment[1] if segment is not None else 0)

    distance_callback = routing.RegisterTransitCallback(distance)
    duration_callback = routing.RegisterTransitCallback(duration)
    routing.AddDimensionWithVehicleCapacity(
        distance_callback, 0, [vehicle.max_distance_m for vehicle in fleet], True, "distance"
    )
    routing.AddDimension(duration_callback, HORIZON_SECONDS, HORIZON_SECONDS, False, "time")
    time = routing.GetDimensionOrDie("time")
    order_callback = routing.RegisterTransitCallback(lambda source, target: 1)
    routing.AddDimension(order_callback, 0, size + 2, True, "sequence")
    sequence = routing.GetDimensionOrDie("sequence")

    for field, dimension in (("weight_grams", "weight"), ("volume_ml", "volume")):
        loads = [
            getattr(shipments[key], field) * (1 if kind == "pickup" else -1) for key, kind in events
        ] + [0] * (2 * len(fleet))
        callback = routing.RegisterUnaryTransitCallback(lambda index, quantities=loads: quantities[nodes[index]])
        capacity_field = "capacity_grams" if field == "weight_grams" else "capacity_ml"
        routing.AddDimensionWithVehicleCapacity(
            callback, 0, [getattr(vehicle, capacity_field) for vehicle in fleet], True, dimension
        )
        load = routing.GetDimensionOrDie(dimension)
        for vehicle_index in range(len(fleet)):
            load.CumulVar(routing.End(vehicle_index)).SetValue(0)

    for index, vehicle in enumerate(fleet):
        def cost(source, destination, rate=vehicle.distance_paise_per_km):
            return distance(source, destination) * rate * 3 + handling[nodes[source]] * COST_SCALE

        routing.SetArcCostEvaluatorOfVehicle(routing.RegisterTransitCallback(cost), index)
        routing.SetFixedCostOfVehicle(vehicle.activation_paise * COST_SCALE, index)
        time.SetSpanCostCoefficientForVehicle(vehicle.time_paise_per_minute * 50, index)
        start, end = routing.Start(index), routing.End(index)
        for node in (start, end):
            time.CumulVar(node).SetRange(vehicle.availability.start_seconds, vehicle.availability.end_seconds)
        time.SetSpanUpperBoundForVehicle(vehicle.max_duration_seconds, index)
        routing.AddVariableMaximizedByFinalizer(time.CumulVar(start))
        routing.AddVariableMinimizedByFinalizer(time.CumulVar(end))

    for offset, key in enumerate(keys):
        pickup = manager.NodeToIndex(2 * offset)
        delivery = manager.NodeToIndex(2 * offset + 1)
        shipment = shipments[key]
        routing.AddDisjunction([pickup], shipment.priority * priority_cost)
        routing.AddDisjunction([delivery], 0)
        routing.AddPickupAndDelivery(pickup, delivery)
        solver.Add(routing.ActiveVar(pickup) == routing.ActiveVar(delivery))
        solver.Add(routing.VehicleVar(pickup) == routing.VehicleVar(delivery))
        solver.Add(sequence.CumulVar(pickup) < sequence.CumulVar(delivery))
        for node, term in ((pickup, shipment.pickup), (delivery, shipment.delivery)):
            # Inactive nodes retain feasible time domains. Shipment construction
            # has already rejected a window shorter than its service time.
            time.CumulVar(node).SetRange(term.window.start_seconds, term.window.end_seconds - term.service_seconds)
            for index, vehicle in enumerate(fleet):
                if vehicle.storage != shipment.storage:
                    routing.VehicleVar(node).RemoveValue(index)

    parameters = pywrapcp.DefaultRoutingSearchParameters()
    parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION
    parameters.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    parameters.time_limit.FromMilliseconds(max(1, ceil(seconds * 1000)))
    if solution_limit is not None:
        parameters.solution_limit = solution_limit
    parameters.sat_parameters.num_search_workers = 1
    solution = routing.SolveWithParameters(parameters)
    status = routing.status()
    descriptor = routing_enums_pb2.RoutingSearchStatus.DESCRIPTOR.enum_types_by_name["Value"]
    backend = descriptor.values_by_number[status].name
    if solution is None:
        mapped = {
            "ROUTING_INFEASIBLE": "INFEASIBLE", "ROUTING_INVALID": "MODEL_INVALID",
        }.get(backend, "UNKNOWN")
        return RoutingOutcome(mapped, backend, {})
    trips = {}
    for index, vehicle in enumerate(fleet):
        node = solution.Value(routing.NextVar(routing.Start(index)))
        route = []
        while not routing.IsEnd(node):
            route.append(events[nodes[node]])
            node = solution.Value(routing.NextVar(node))
        if route:
            trips[vehicle.vehicle_id] = route
    return RoutingOutcome("OPTIMAL" if backend == "ROUTING_OPTIMAL" else "FEASIBLE", backend, trips)
