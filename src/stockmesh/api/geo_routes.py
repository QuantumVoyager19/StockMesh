import os
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute

from stockmesh.api.auth import ShopBearer
from stockmesh.api.geo_schemas import GeoCollection, HeatFilters, MapFilters, PreviewRequest, TransactionFilters
from stockmesh.db.database import Database
from stockmesh.optimization.logistics_schemas import Coordinates
from stockmesh.services.geo_layers import business_layer, heat_layer
from stockmesh.services.geo_plans import preview_layer, transaction_layer
from stockmesh.services.spatial import SpatialUnavailable, location_distance, spatial_status


class PrivateMapRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request):
            response = await original(request)
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return handle


def geo_router(database, admin_access, shop_access):
    router = APIRouter(tags=["geospatial intelligence"], route_class=PrivateMapRoute)
    admin = "/admin/geo"
    shops = "/shops/{shop_id}/geo"
    protected = [Depends(admin_access)]
    Db = Annotated[Database, Depends(database)]
    Filters = Annotated[MapFilters, Query()]
    Heat = Annotated[HeatFilters, Query()]
    Transactions = Annotated[TransactionFilters, Query()]

    def authenticated_shop(request: Request, shop_id: int, authorization: ShopBearer) -> int:
        shop_access(request, shop_id, authorization, None)
        return shop_id

    Shop = Annotated[int, Depends(authenticated_shop)]

    def read(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except SpatialUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @router.get("/dashboard/map", include_in_schema=False)
    def dashboard_map():
        return FileResponse(Path(__file__).resolve().parents[1] / "static" / "network-map.html")

    @router.get("/geo/config")
    def map_configuration():
        url = os.getenv("STOCKMESH_TILE_URL", "")
        attribution = os.getenv("STOCKMESH_TILE_ATTRIBUTION", "").strip()
        parsed = urlsplit(url)
        enabled = bool(
            attribution and len(attribution) <= 250 and all(token in url for token in ("{z}", "{x}", "{y}"))
            and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
            and ((parsed.scheme == "https" and parsed.hostname) or (url.startswith("/") and not url.startswith("//")))
        )
        return {"tile_url": url if enabled else None, "attribution": attribution if enabled else None,
                "osm_community_tiles": enabled and parsed.hostname == "tile.openstreetmap.org"}

    @router.get(admin + "/status", dependencies=protected)
    def status(db: Db):
        with db.connection() as connection:
            return spatial_status(db, connection)

    @router.get(admin + "/businesses", dependencies=protected, response_model=GeoCollection)
    def businesses(filters: Filters, db: Db):
        return read(business_layer, db, filters)

    @router.get(admin + "/nearby", dependencies=protected, response_model=GeoCollection)
    def nearby(filters: Filters, db: Db):
        if filters.radius_km is None:
            raise ValueError("Nearby search requires latitude, longitude and radius_km")
        return read(business_layer, db, filters)

    @router.get(admin + "/distance", dependencies=protected)
    def distance(
        db: Db, from_latitude: float, from_longitude: float, to_latitude: float, to_longitude: float,
    ):
        source = Coordinates(latitude=from_latitude, longitude=from_longitude)
        target = Coordinates(latitude=to_latitude, longitude=to_longitude)
        with db.connection() as connection:
            return read(location_distance, db, connection, source, target)

    @router.get(shops + "/businesses", response_model=GeoCollection)
    def own_business(filters: Filters, db: Db, shop: Shop):
        return read(business_layer, db, filters, visible_shop=shop)

    @router.get(admin + "/heat", dependencies=protected, response_model=GeoCollection)
    def network_heat(filters: Heat, db: Db):
        return read(heat_layer, db, filters)

    @router.get(shops + "/heat", response_model=GeoCollection)
    def shop_heat(filters: Heat, db: Db, shop: Shop):
        return read(heat_layer, db, filters.model_copy(update={"grouped": False}), visible_shop=shop)

    @router.get(shops + "/neighbourhood", response_model=GeoCollection)
    def neighbourhood(filters: Heat, db: Db, shop: Shop):
        return read(heat_layer, db, filters, visible_shop=shop, neighbourhood=True)

    @router.get(admin + "/opportunities", dependencies=protected, response_model=GeoCollection)
    def opportunities(filters: Heat, db: Db):
        return read(heat_layer, db, filters, opportunity=True)

    @router.get(shops + "/opportunities", response_model=GeoCollection)
    def shop_opportunities(filters: Heat, db: Db, shop: Shop):
        return read(heat_layer, db, filters, visible_shop=shop, neighbourhood=True, opportunity=True)

    @router.post(admin + "/preview", dependencies=protected, response_model=GeoCollection)
    def preview(body: PreviewRequest, db: Db):
        return preview_layer(db, body)

    @router.get(admin + "/transactions", dependencies=protected, response_model=GeoCollection)
    def all_transactions(filters: Transactions, db: Db):
        return transaction_layer(db, filters)

    @router.get(shops + "/transactions", response_model=GeoCollection)
    def related_transactions(filters: Transactions, db: Db, shop: Shop):
        return transaction_layer(db, filters, f"shop:{shop}")

    return router
