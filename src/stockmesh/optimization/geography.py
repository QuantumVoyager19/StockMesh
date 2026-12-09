import numpy as np

from stockmesh.optimization.schemas import NetworkRow


EARTH_RADIUS_KM = 6371.0088


def haversine_km(source: NetworkRow, destination: NetworkRow) -> float:
    """Great-circle distance between two validated shop locations."""
    lat1, lon1, lat2, lon2 = np.radians(
        [source.latitude, source.longitude, destination.latitude, destination.longitude]
    )
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return float(2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0))))
