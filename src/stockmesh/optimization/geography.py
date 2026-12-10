from typing import Protocol

import numpy as np


EARTH_RADIUS_KM = 6371.0088


class GeoPoint(Protocol):
    @property
    def latitude(self) -> float: ...

    @property
    def longitude(self) -> float: ...


def haversine_km(source: GeoPoint, destination: GeoPoint) -> float:
    """Great-circle distance between two validated shop locations."""
    lat1, lon1, lat2, lon2 = np.radians(
        [source.latitude, source.longitude, destination.latitude, destination.longitude]
    )
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return float(2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0))))
