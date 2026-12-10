from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Literal

from stockmesh.optimization.logistics_matrix import TravelMatrix
from stockmesh.optimization.logistics_schemas import (
    LogisticsRequest, RouteCosts, RouteRecommendation, RouteStop, Shipment, ShipmentCharge, Vehicle,
)
from stockmesh.optimization.procurement_costs import apportion


Event = tuple[str, Literal["pickup", "delivery"]]


@dataclass
class ValidatedTrip:
    vehicle: Vehicle
    events: list[Event]
    arrivals: list[int]
    departures: list[int]
    distance_m: int
    travel_seconds: int
    service_seconds: int
    loads: list[tuple[int, int]]
    costs: RouteCosts

    @property
    def duration(self) -> int:
        return self.arrivals[-1] - self.arrivals[0]

    @property
    def shipment_ids(self) -> list[str]:
        return [key for key, kind in self.events if kind == "pickup"]


def validate_trip(vehicle: Vehicle, events: list[Event], shipments, matrix: TravelMatrix) -> ValidatedTrip:
    """Rebuild feasibility and economics from the sequence without solver dimensions."""
    if not events:
        raise ValueError("empty_vehicle_route")
    picked, delivered = set(), set()
    weight = volume = handling = 0
    loads = [(0, 0)]
    locations = [vehicle.start_location_id]
    services, starts, ends = [0], [vehicle.availability.start_seconds], [vehicle.availability.end_seconds]
    for key, kind in events:
        if key not in shipments or kind not in {"pickup", "delivery"}:
            raise ValueError("unknown_shipment_event")
        shipment = shipments[key]
        if shipment.storage != vehicle.storage:
            raise ValueError("vehicle_storage_incompatible")
        if kind == "pickup":
            if key in picked:
                raise ValueError("duplicate_pickup")
            picked.add(key)
            weight += shipment.weight_grams
            volume += shipment.volume_ml
            locations.append(shipment.pickup_location_id)
            terms = shipment.pickup
            handling += shipment.extra_cost_paise
        else:
            if key not in picked or key in delivered:
                raise ValueError("delivery_without_unique_preceding_pickup")
            delivered.add(key)
            weight -= shipment.weight_grams
            volume -= shipment.volume_ml
            locations.append(shipment.delivery_location_id)
            terms = shipment.delivery
        if not 0 <= weight <= vehicle.capacity_grams or not 0 <= volume <= vehicle.capacity_ml:
            raise ValueError("vehicle_capacity_exceeded")
        loads.append((weight, volume))
        services.append(terms.service_seconds)
        starts.append(terms.window.start_seconds)
        ends.append(terms.window.end_seconds - terms.service_seconds)
        handling += terms.handling_paise

    if picked != delivered or weight or volume:
        raise ValueError("undelivered_pickup")
    loads.append((0, 0))
    locations.append(vehicle.end_location_id)
    services.append(0)
    starts.append(vehicle.availability.start_seconds)
    ends.append(vehicle.availability.end_seconds)

    distances, travel = [], []
    for source, destination in zip(locations, locations[1:]):
        leg = matrix.leg(source, destination)
        if leg is None:
            raise ValueError("unreachable_route_segment")
        distance, duration = leg
        distances.append(distance)
        travel.append(duration)
    total_distance = sum(distances)
    if total_distance > vehicle.max_distance_m:
        raise ValueError("maximum_route_distance_exceeded")

    earliest_finish = starts[0]
    for index, seconds in enumerate(travel):
        earliest_finish = max(starts[index + 1], earliest_finish + services[index] + seconds)
        if earliest_finish > ends[index + 1]:
            raise ValueError("route_time_window_missed")
    # Delay departure as far as possible while preserving the earliest
    # feasible finish. This eliminates avoidable paid waiting at the depot.
    latest = earliest_finish
    for index in reversed(range(len(travel))):
        latest = min(ends[index], latest - services[index] - travel[index])
        if latest < starts[index]:
            raise ValueError("route_time_window_missed")
    arrivals = [latest]
    for index, seconds in enumerate(travel):
        arrivals.append(max(starts[index + 1], arrivals[-1] + services[index] + seconds))
    duration = arrivals[-1] - arrivals[0]
    if duration > vehicle.max_duration_seconds:
        raise ValueError("maximum_route_duration_exceeded")
    distance_cost = _round_up(total_distance * vehicle.distance_paise_per_km, 1000)
    time_cost = _round_up(duration * vehicle.time_paise_per_minute, 60)
    costs = RouteCosts(
        activation_paise=vehicle.activation_paise, distance_paise=distance_cost,
        time_paise=time_cost, handling_paise=handling,
        total_paise=vehicle.activation_paise + distance_cost + time_cost + handling,
    )
    return ValidatedTrip(
        vehicle, events, arrivals, [arrival + service for arrival, service in zip(arrivals, services)],
        total_distance, sum(travel), sum(services), loads, costs,
    )


def independent_costs(shipments, fleet, matrix) -> dict[str, int | None]:
    costs = {}
    for key in shipments:
        trips = [_try_trip(vehicle, [(key, "pickup"), (key, "delivery")], shipments, matrix) for vehicle in fleet]
        prices = [trip.costs.total_paise for trip in trips if trip is not None]
        costs[key] = min(prices) if prices else None
    return costs


def baseline(shipments, fleet, matrix, *, independent: bool):
    remaining = set(shipments)
    routes = {}
    for vehicle in sorted(fleet, key=lambda item: item.vehicle_id):
        events: list[Event] = []
        location = vehicle.start_location_id
        while remaining:
            candidates = []
            for key in sorted(remaining):
                proposed = [*events, (key, "pickup"), (key, "delivery")]
                trip = _try_trip(vehicle, proposed, shipments, matrix)
                if trip is not None:
                    shipment = shipments[key]
                    distance, _ = matrix.leg(location, shipment.pickup_location_id)
                    candidates.append((-shipment.priority, distance, trip.costs.total_paise, key, proposed))
            if not candidates:
                break
            _, _, _, key, events = min(candidates)
            remaining.remove(key)
            location = shipments[key].delivery_location_id
            if independent:
                break
        if events:
            routes[vehicle.vehicle_id] = events
    return routes


def _try_trip(vehicle, events, shipments, matrix):
    try:
        return validate_trip(vehicle, events, shipments, matrix)
    except ValueError:
        return None


def _round_up(numerator, denominator):
    return (numerator + denominator - 1) // denominator


def route_recommendation(trip, shipments, locations, matrix, standalone, request: LogisticsRequest):
    vehicle = trip.vehicle
    keys = trip.shipment_ids
    handling, weights = {}, {}
    for key in keys:
        item = shipments[key]
        handling[key] = item.pickup.handling_paise + item.delivery.handling_paise + item.extra_cost_paise
        if request.shared_cost_basis == "direct_cost":
            if standalone[key] is None:
                raise ValueError("direct_cost_weights_unavailable")
            weights[key] = standalone[key]
        elif request.shared_cost_basis == "distance_weighted":
            leg = matrix.leg(item.pickup_location_id, item.delivery_location_id)
            if leg is None:
                raise ValueError("direct_distance_weights_unavailable")
            weights[key] = item.weight_grams * leg[0]
        else:
            weights[key] = item.weight_grams if request.shared_cost_basis == "weight" else item.volume_ml
    if not any(weights.values()):
        weights = dict.fromkeys(keys, 1)
    fixed = apportion(trip.costs.activation_paise, dict.fromkeys(keys, 1))
    distance = apportion(trip.costs.distance_paise, weights)
    duration = apportion(trip.costs.time_paise, weights)
    charges = [
        ShipmentCharge(
            shipment_id=key, paying_shop_id=shipments[key].recipient_shop_id,
            activation_paise=fixed[key], distance_paise=distance[key], time_paise=duration[key],
            handling_paise=handling[key], total_paise=fixed[key] + distance[key] + duration[key] + handling[key],
            independent_paise=standalone[key],
        )
        for key in keys
    ]
    if sum(charge.total_paise for charge in charges) != trip.costs.total_paise:
        raise ValueError("route_cost_allocation_does_not_reconcile")
    endpoints = [("start", vehicle.start_location_id, None)]
    endpoints += [
        (kind, shipments[key].pickup_location_id if kind == "pickup" else shipments[key].delivery_location_id, key)
        for key, kind in trip.events
    ]
    endpoints.append(("end", vehicle.end_location_id, None))
    stops = [
        RouteStop(
            kind=kind, location_id=location, coordinates=locations[location], shipment_id=key,
            arrival=request.planning_start + timedelta(seconds=trip.arrivals[index]),
            departure=request.planning_start + timedelta(seconds=trip.departures[index]),
            load_grams=trip.loads[index][0], load_ml=trip.loads[index][1],
        )
        for index, (kind, location, key) in enumerate(endpoints)
    ]
    weight, volume = max(item[0] for item in trip.loads), max(item[1] for item in trip.loads)
    return RouteRecommendation(
        route_id=f"route:{vehicle.vehicle_id}", vehicle_id=vehicle.vehicle_id, stops=stops,
        distance_m=trip.distance_m, travel_seconds=trip.travel_seconds, service_seconds=trip.service_seconds,
        duration_seconds=trip.duration, number_of_stops=len(trip.events),
        peak_load_grams=weight, peak_load_ml=volume,
        weight_utilization=Decimal(weight) / vehicle.capacity_grams,
        volume_utilization=Decimal(volume) / vehicle.capacity_ml, costs=trip.costs, charges=charges,
    )
