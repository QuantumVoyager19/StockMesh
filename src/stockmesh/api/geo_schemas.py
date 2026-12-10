from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, Field, JsonValue, field_validator, model_validator

from stockmesh.optimization.allocation_schemas import InputModel
from stockmesh.optimization.logistics_schemas import Coordinates, LogisticsRequest


Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Position = tuple[Longitude, Latitude]
Metric = Literal["surplus", "shortage", "severity", "predicted", "unmet", "expiry_surplus"]
Freshness = Literal["fresh", "stale", "missing", "inventory_changed", "future_dated", "no_history", "outside_date_range"]


class Bounds(InputModel):
    west: Longitude
    south: Latitude
    east: Longitude
    north: Latitude

    @model_validator(mode="after")
    def ordering(self):
        if self.north <= self.south or self.east == self.west or (self.west, self.east) == (180, -180):
            raise ValueError("Bounding box must have positive area")
        return self

    def contains(self, longitude: float, latitude: float) -> bool:
        if not self.south <= latitude <= self.north:
            return False
        if self.west > self.east:
            return longitude >= self.west or longitude <= self.east
        return self.west <= longitude <= self.east


class MapFilters(InputModel):
    west: Longitude | None = None
    south: Latitude | None = None
    east: Longitude | None = None
    north: Latitude | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None
    radius_km: Annotated[float, Field(gt=0, le=100)] | None = None
    product_id: Annotated[int, Field(gt=0)] | None = None
    category: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    name: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    city: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    shop_id: Annotated[int, Field(gt=0)] | None = None
    horizon: int = 7
    start: date | None = None
    end: date | None = None
    freshness: Freshness | None = None
    role: Literal["surplus", "shortage", "balanced"] | None = None
    limit: Annotated[int, Field(ge=1, le=500)] = 100
    offset: Annotated[int, Field(ge=0, le=10000)] = 0

    @field_validator("horizon")
    @classmethod
    def supported_horizon(cls, value):
        if value not in (1, 7, 14, 30):
            raise ValueError("Forecast horizon must be 1, 7, 14 or 30 days")
        return value

    @model_validator(mode="after")
    def combinations(self):
        box = (self.west, self.south, self.east, self.north)
        if any(value is not None for value in box):
            if any(value is None for value in box):
                raise ValueError("All four bounding box coordinates are required")
            self.bounds
        circle = (self.latitude, self.longitude, self.radius_km)
        if any(value is not None for value in circle) and any(value is None for value in circle):
            raise ValueError("Radius search requires latitude, longitude and radius_km")
        if (self.start is None) != (self.end is None):
            raise ValueError("Both date boundaries are required")
        if self.start and not 0 <= (self.end - self.start).days < 90:
            raise ValueError("Date range must span no more than 90 inclusive days")
        if self.end == date.max:
            raise ValueError("End date must allow an exclusive next-day boundary")
        return self

    @property
    def bounds(self) -> Bounds | None:
        return None if self.west is None else Bounds(
            west=self.west, south=self.south, east=self.east, north=self.north,
        )

    @property
    def center(self) -> Coordinates | None:
        return None if self.latitude is None else Coordinates(latitude=self.latitude, longitude=self.longitude)


class HeatFilters(MapFilters):
    metric: Metric = "shortage"
    grouped: bool = False
    cell_degrees: Annotated[float, Field(ge=0.01, le=1)] = 0.05


class TransactionFilters(MapFilters):
    status: Literal[
        "proposed", "approved", "awaiting_approval", "reserved", "scheduled", "dispatched",
        "partially_delivered", "delivered", "completed", "rejected", "cancelled", "expired",
        "failed", "disputed", "returned",
    ] | None = None
    transaction_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None


class PreviewRequest(InputModel):
    planning: LogisticsRequest
    filters: MapFilters = Field(default_factory=MapFilters)
    max_connections: Annotated[int, Field(ge=1, le=500)] = 150


class Point(BaseModel):
    type: Literal["Point"] = "Point"
    coordinates: Position


class LineString(BaseModel):
    type: Literal["LineString"] = "LineString"
    coordinates: Annotated[list[Position], Field(min_length=2, max_length=25000)]


Ring = Annotated[list[Position], Field(min_length=4)]


class Polygon(BaseModel):
    type: Literal["Polygon"] = "Polygon"
    coordinates: Annotated[list[Ring], Field(min_length=1)]

    @model_validator(mode="after")
    def closed(self):
        for ring in self.coordinates:
            if ring[0] != ring[-1] or len(set(ring)) < 3 or not sum(
                a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:])
            ):
                raise ValueError("GeoJSON polygon rings must be closed and have nonzero area")
        return self


class Feature(BaseModel):
    type: Literal["Feature"] = "Feature"
    id: str
    geometry: Annotated[Point | LineString | Polygon, Field(discriminator="type")]
    properties: dict[str, JsonValue]


class GeoCollection(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[Feature]
    metadata: dict[str, JsonValue]
