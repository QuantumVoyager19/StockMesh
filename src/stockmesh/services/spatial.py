import os
from dataclasses import dataclass
from datetime import date, timedelta
from math import asin, cos, degrees, radians, sin

from stockmesh.api.geo_schemas import Bounds, MapFilters
from stockmesh.db.database import Database
from stockmesh.optimization.geography import EARTH_RADIUS_KM, haversine_km
from stockmesh.optimization.logistics_schemas import Coordinates


VALID = "s.latitude BETWEEN -90 AND 90 AND s.longitude BETWEEN -180 AND 180"
GEOGRAPHY = f"(CASE WHEN {VALID} THEN ST_SetSRID(ST_MakePoint(s.longitude, s.latitude), 4326)::geography END)"
ORIGIN = "ST_SetSRID(ST_MakePoint(?, ?), 4326)::geography"


class SpatialUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class SpatialStatus:
    configured: str
    backend: str | None
    indexed: bool
    diagnostic: str | None = None


def spatial_status(db: Database, connection) -> SpatialStatus:
    mode = os.getenv("STOCKMESH_SPATIAL_BACKEND", "haversine")
    if mode not in {"haversine", "postgis"}:
        return SpatialStatus(mode, None, False, "Unknown spatial backend. Select haversine or postgis")
    if mode == "haversine":
        return SpatialStatus(mode, "sqlite_haversine" if db.is_sqlite else "postgresql_haversine", False)
    if db.is_sqlite:
        return SpatialStatus(mode, None, False, "PostGIS requires PostgreSQL. Select haversine for SQLite")
    row = db.execute(
        connection, "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis') AS installed, "
        "to_regclass('ix_shops_geography') IS NOT NULL AS indexed, "
        "to_regtype('geography') IS NOT NULL AS usable",
    ).fetchone()
    if not row["installed"]:
        return SpatialStatus(mode, None, False, "PostGIS requested but unavailable. Ask the database owner to install it")
    if not row["usable"]:
        return SpatialStatus(mode, None, False, "PostGIS is installed outside the application search_path")
    indexed = bool(row["indexed"])
    return SpatialStatus(mode, "postgis_spheroid", indexed, None if indexed else "Run the optional PostGIS index migration")


def bounding_clause(bounds: Bounds, *, prefix="s") -> tuple[str, list]:
    if bounds.west <= bounds.east:
        lon = f"{prefix}.longitude BETWEEN ? AND ?"
    else:
        lon = f"({prefix}.longitude >= ? OR {prefix}.longitude <= ?)"
    return f"({prefix}.latitude BETWEEN ? AND ? AND {lon})", [
        bounds.south, bounds.north, bounds.west, bounds.east,
    ]


def _radius_bounds(center, radius_km) -> Bounds:
    angle = (radius_km + 0.000001) / EARTH_RADIUS_KM
    south, north = center.latitude - degrees(angle), center.latitude + degrees(angle)
    if south <= -90 or north >= 90:
        west, east = -180, 180
    else:
        half = degrees(asin(min(1, sin(angle) / cos(radians(center.latitude)))))
        west, east = (center.longitude - half + 180) % 360 - 180, (center.longitude + half + 180) % 360 - 180
    return Bounds(west=west, east=east, south=max(-90, south), north=min(90, north))


def _search_terms(filters: MapFilters, visible_shop: int | None) -> tuple[list[str], list]:
    conditions, params = [], []
    for shop_id in (visible_shop, filters.shop_id):
        if shop_id is not None:
            conditions.append("s.shop_id = ?")
            params.append(shop_id)
    if filters.name:
        pattern = filters.name.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
        conditions.append("LOWER(s.name) LIKE ? ESCAPE '!'")
        params.append(f"%{pattern}%")
    if filters.city:
        conditions.append("LOWER(s.city) = ?")
        params.append(filters.city.lower())
    if filters.product_id is not None or filters.category or filters.role:
        product_terms, product_params = ["sp.shop_id = s.shop_id"], []
        if filters.product_id is not None:
            product_terms.append("sp.canonical_product_id = ?")
            product_params.append(filters.product_id)
        if filters.category:
            product_terms.append("LOWER(cp.category) = ?")
            product_params.append(filters.category.lower())
        extra = ""
        if filters.role:
            extra = (
                " JOIN inventory iv USING (shop_product_id) JOIN geo_analytics g USING (shop_product_id)"
            )
            product_terms.extend([
                "g.horizon_days = ?",
                "g.recorded_day = (SELECT MAX(n.recorded_day) FROM geo_analytics n "
                "WHERE n.shop_product_id = sp.shop_product_id AND n.horizon_days = g.horizon_days)",
                "g.freshness = 'fresh' AND g.as_of_date BETWEEN ? AND ?",
                "ABS(iv.current_stock - g.stock) < 0.000001 AND ABS(iv.reserved_stock - g.reserved) < 0.000001 "
                "AND ABS(iv.outstanding_backorders - g.backorders) < 0.000001",
                "g.movement_version = (SELECT COALESCE(MAX(movement_id), 0) FROM inventory_movements m "
                "WHERE m.shop_product_id = sp.shop_product_id)",
                {"surplus": "g.transferable > 0", "shortage": "g.shortage > 0",
                 "balanced": "g.transferable = 0 AND g.shortage = 0"}[filters.role],
            ])
            product_params.extend([filters.horizon, (date.today() - timedelta(days=2)).isoformat(), date.today().isoformat()])
        conditions.append(
            "EXISTS (SELECT 1 FROM shop_products sp JOIN canonical_products cp USING (canonical_product_id)"
            + extra + " WHERE " + " AND ".join(product_terms) + ")"
        )
        params.extend(product_params)
    return conditions, params


def search_shops(
    db: Database, connection, filters: MapFilters, *, visible_shop=None, scope_limit: int | None = None,
):
    backend = spatial_status(db, connection)
    if backend.backend is None:
        raise SpatialUnavailable(backend.diagnostic)
    where, params = _search_terms(filters, visible_shop)
    where.append(f"({VALID})")
    if filters.bounds:
        condition, match = bounding_clause(filters.bounds)
        where.append(condition)
        params.extend(match)
    center = filters.center
    postgis = backend.backend == "postgis_spheroid"
    distance_sql, select_params = "NULL", []
    if center and postgis:
        select_params = [center.longitude, center.latitude]
        distance_sql = f"ST_Distance({GEOGRAPHY}, {ORIGIN})"
        where.append(f"ST_DWithin({GEOGRAPHY}, {ORIGIN}, ?)")
        params.extend([*select_params, filters.radius_km * 1000])
    elif center:
        condition, match = bounding_clause(_radius_bounds(center, filters.radius_km))
        where.append(condition)
        params.extend(match)
    order = "distance_m, s.shop_id" if center and postgis else "s.shop_id"
    fallback_radius = center is not None and not postgis
    limit = 20001 if fallback_radius else (scope_limit or filters.limit) + 1
    offset = 0 if fallback_radius or scope_limit is not None else filters.offset
    raw = db.execute(
        connection,
        "SELECT s.shop_id, s.name, s.city, s.latitude, s.longitude, "
        f"{distance_sql} AS distance_m FROM shops s WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?",
        [*select_params, *params, limit, offset],
    ).fetchall()
    rows = [dict(row) for row in raw]
    if fallback_radius:
        if len(rows) == limit:
            raise ValueError("Radius search is too broad for the approximate backend")
        for row in rows:
            row["distance_m"] = haversine_km(
                center, Coordinates(latitude=float(row["latitude"]), longitude=float(row["longitude"])),
            ) * 1000
        rows = sorted(
            (row for row in rows if row["distance_m"] <= filters.radius_km * 1000 + 0.000001),
            key=lambda row: (row["distance_m"], row["shop_id"]),
        )
        offset = filters.offset if scope_limit is None else 0
        rows = rows[offset:offset + (scope_limit or filters.limit) + 1]
    page_size = scope_limit or filters.limit
    return rows[:page_size], len(rows) > page_size, backend


def missing_coordinate_count(db, connection, filters, visible_shop=None):
    where, params = _search_terms(filters, visible_shop)
    where.append(f"(({VALID}) IS NOT TRUE)")
    return db.execute(
        connection, f"SELECT COUNT(*) AS count FROM shops s WHERE {' AND '.join(where)}", params,
    ).fetchone()["count"]


def location_distance(db, connection, source: Coordinates, destination: Coordinates):
    status = spatial_status(db, connection)
    if not status.backend:
        raise SpatialUnavailable(status.diagnostic)
    if status.backend == "postgis_spheroid":
        distance = db.execute(
            connection, f"SELECT ST_Distance({ORIGIN}, {ORIGIN}) AS distance_m",
            (source.longitude, source.latitude, destination.longitude, destination.latitude),
        ).fetchone()["distance_m"]
    else:
        distance = haversine_km(source, destination) * 1000
    return {"distance_m": distance, "spatial_backend": status.backend, "road_distance": False}
