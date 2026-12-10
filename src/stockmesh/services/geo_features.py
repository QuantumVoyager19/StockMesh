from pydantic import ValidationError

from stockmesh.api.geo_schemas import Feature, GeoCollection, LineString, Point, Polygon


def position(row):
    return (float(row["longitude"]), float(row["latitude"]))


def point(key, coordinates, **properties):
    return Feature(id=str(key), geometry=Point(coordinates=coordinates), properties=properties)


def line(key, coordinates, **properties):
    return Feature(id=str(key), geometry=LineString(coordinates=coordinates), properties=properties)


def polygon(key, west, south, east, north, **properties):
    ring = [(west, south), (east, south), (east, north), (west, north), (west, south)]
    return Feature(id=key, geometry=Polygon(coordinates=[ring]), properties=properties)


def route_feature(route, *, transaction_id=None, status="proposed"):
    legs = [(stop.coordinates.longitude, stop.coordinates.latitude) for stop in route.stops]
    properties = {
        "kind": "vehicle_route", "label": route.route_id, "vehicle_id": route.vehicle_id,
        "status": status, "transaction_id": transaction_id,
        "distance_m": route.distance_m, "duration_seconds": route.duration_seconds,
        "estimated_logistics_paise": route.costs.total_paise,
        "ordered_stops": [
            {"location_id": stop.location_id, "kind": stop.kind,
             "arrival": stop.arrival.isoformat(), "shipment_id": stop.shipment_id}
            for stop in route.stops
        ],
    }
    if route.road_geometry:
        try:
            return line(route.route_id, route.road_geometry, **properties, geometry_provenance="osrm_estimated_road")
        except ValidationError:
            properties["geometry_warning"] = "invalid_road_geometry"
    return line(route.route_id, legs, **properties, geometry_provenance="schematic_stop_sequence")


def collection(features, **metadata):
    return GeoCollection(features=features, metadata=metadata)
