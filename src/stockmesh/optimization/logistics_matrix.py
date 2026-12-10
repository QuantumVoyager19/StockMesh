import json
import os
from dataclasses import dataclass
from functools import lru_cache
from math import ceil, isfinite
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from stockmesh.optimization.geography import haversine_km
from stockmesh.optimization.logistics_schemas import Coordinates, MatrixConfig, SuppliedMatrix


class MatrixError(ValueError):
    pass


@dataclass(frozen=True)
class TravelMatrix:
    positions: dict[str, int]
    distances: tuple[tuple[int | None, ...], ...]
    durations: tuple[tuple[int | None, ...], ...]
    provenance: str
    assumption: str | None = None

    def leg(self, source: str, destination: str) -> tuple[int, int] | None:
        i, j = self.positions[source], self.positions[destination]
        distance, duration = self.distances[i][j], self.durations[i][j]
        return (distance, duration) if distance is not None and duration is not None else None


def build_matrix(config: MatrixConfig, locations: dict[str, Coordinates]) -> TravelMatrix:
    keys = tuple(sorted(locations))
    if not keys or len(keys) > 250:
        raise MatrixError("location_count_outside_matrix_limits")
    if config.provider == "supplied":
        if not set(keys) <= set(config.supplied.location_ids):
            raise MatrixError("supplied_matrix_missing_required_locations")
        return _matrix(config.supplied, "supplied")
    if config.provider == "haversine":
        return _offline(config, keys, locations, "haversine_estimate")
    try:
        coordinates = tuple((locations[key].longitude, locations[key].latitude) for key in keys)
        distances, durations = _osrm_table(_service_url(), coordinates, config.timeout_seconds, int(monotonic() // 300))
        size = len(keys)
        if len(distances) != size or len(durations) != size or any(
            len(row) != size for row in (*distances, *durations)
        ):
            raise MatrixError("invalid_osrm_matrix_shape")
        if len(keys) > 1 and not any(
            i != j and value is not None for i, row in enumerate(distances) for j, value in enumerate(row)
        ):
            raise MatrixError("osrm_returned_no_reachable_locations")
        supplied = SuppliedMatrix(
            location_ids=list(keys), distances_m=distances, durations_seconds=durations
        )
        return _matrix(supplied, "osrm_road_estimate")
    except (OSError, ValueError, KeyError, TypeError) as error:
        if config.allow_offline_fallback:
            return _offline(config, keys, locations, "haversine_fallback_after_osrm_failure")
        raise MatrixError("osrm_table_unavailable_or_invalid") from error


def _matrix(supplied, provenance):
    return TravelMatrix(
        {key: index for index, key in enumerate(supplied.location_ids)},
        tuple(map(tuple, supplied.distances_m)), tuple(map(tuple, supplied.durations_seconds)),
        provenance,
    )


def _offline(config, keys, locations, provenance):
    distances = [
        [ceil(haversine_km(locations[source], locations[destination]) * 1000) for destination in keys]
        for source in keys
    ]
    speed = config.approximate_speed_kmph
    durations = [[ceil(distance * 36 / (speed * 10)) for distance in row] for row in distances]
    return TravelMatrix(
        {key: index for index, key in enumerate(keys)},
        tuple(map(tuple, distances)), tuple(map(tuple, durations)), provenance,
        f"Great-circle distances and constant speed {speed} km/h, without road geometry.",
    )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _service_url() -> str:
    url = os.environ.get("STOCKMESH_OSRM_URL", "").rstrip("/")
    parsed = urlsplit(url)
    if not (
        parsed.scheme in {"http", "https"} and parsed.hostname
        and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
    ):
        raise MatrixError("authorized_osrm_service_url_missing_or_invalid")
    return url


def _coordinate_path(coordinates):
    return ";".join(f"{lon:.8f},{lat:.8f}" for lon, lat in coordinates)


def _read_json(url, timeout):
    with build_opener(_NoRedirect()).open(url, timeout=timeout) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise MatrixError("osrm_response_too_large")
    result = json.loads(data)
    if not isinstance(result, dict) or result.get("code") != "Ok":
        raise MatrixError("osrm_did_not_return_success")
    return result


def _entries(rows):
    result = []
    for row in rows:
        converted = []
        for value in row:
            if value is None:
                converted.append(None)
            elif type(value) not in (int, float) or not isfinite(value) or value < 0:
                raise MatrixError("invalid_osrm_matrix_value")
            else:
                converted.append(ceil(value))
        result.append(tuple(converted))
    return tuple(result)


@lru_cache(maxsize=32)
def _osrm_table(base, coordinates, timeout, cache_period):
    url = f"{base}/table/v1/driving/{_coordinate_path(coordinates)}?annotations=distance,duration"
    result = _read_json(url, timeout)
    return _entries(result["distances"]), _entries(result["durations"])


def road_geometry(coordinates: list[Coordinates], timeout: float) -> list[tuple[float, float]]:
    waypoints = tuple((point.longitude, point.latitude) for point in coordinates)
    return list(_osrm_route(_service_url(), waypoints, timeout, int(monotonic() // 300)))


@lru_cache(maxsize=32)
def _osrm_route(base, waypoints, timeout, cache_period):
    url = f"{base}/route/v1/driving/{_coordinate_path(waypoints)}?overview=full&geometries=geojson&steps=false"
    result = _read_json(url, timeout)
    coordinates = tuple(
        (Coordinates(longitude=lon, latitude=lat).longitude, float(lat))
        for lon, lat in result["routes"][0]["geometry"]["coordinates"]
    )
    if not 2 <= len(coordinates) <= 25000:
        raise MatrixError("invalid_osrm_geometry_length")
    return coordinates
