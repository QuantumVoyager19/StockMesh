from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from stockmesh.optimization.allocation_schemas import InputModel
from stockmesh.optimization.procurement_schemas import Identifier, Paise, ProcurementRequest
from stockmesh.optimization.schemas import PositiveId
from stockmesh.preprocessing.units import normalize_unit


HORIZON_SECONDS = 7 * 24 * 3600
Seconds = Annotated[int, Field(strict=True, ge=0, le=HORIZON_SECONDS)]
Meters = Annotated[int, Field(strict=True, ge=0, le=10**8)]
Capacity = Annotated[int, Field(strict=True, gt=0, le=10**12)]
Storage = Literal["ambient", "chilled", "frozen"]
Method = Literal["independent", "nearest_neighbour", "ortools"]
Status = Literal["OPTIMAL", "FEASIBLE", "INFEASIBLE", "UNKNOWN", "MODEL_INVALID", "ERROR"]


class Coordinates(InputModel):
    latitude: Annotated[float, Field(strict=True, ge=-90, le=90, allow_inf_nan=False)]
    longitude: Annotated[float, Field(strict=True, ge=-180, le=180, allow_inf_nan=False)]


class Window(InputModel):
    start_seconds: Seconds
    end_seconds: Seconds

    @model_validator(mode="after")
    def ordered(self):
        if self.end_seconds < self.start_seconds:
            raise ValueError("window ends before it starts")
        return self


class StopTerms(InputModel):
    window: Window
    service_seconds: Seconds
    handling_paise: Paise


class LocationTerms(InputModel):
    pickup: StopTerms | None = None
    delivery: StopTerms | None = None


class CargoProfile(InputModel):
    unit: str
    weight_grams_per_unit: Capacity
    volume_ml_per_unit: Capacity
    storage: Storage
    requires_expiry: bool = False

    @field_validator("unit")
    @classmethod
    def normalize(cls, value):
        return normalize_unit(value)


class ShipmentTerms(InputModel):
    priority: Annotated[int, Field(strict=True, ge=1, le=100)] = 1
    expires_at: AwareDatetime | None = None
    pickup: StopTerms | None = None
    delivery: StopTerms | None = None
    extra_cost_paise: Paise = 0


class Vehicle(InputModel):
    vehicle_id: Identifier
    start_location_id: Identifier
    end_location_id: Identifier
    capacity_grams: Capacity
    capacity_ml: Capacity
    storage: Storage
    availability: Window
    max_distance_m: Annotated[Meters, Field(gt=0)]
    max_duration_seconds: Annotated[Seconds, Field(gt=0)]
    activation_paise: Paise
    distance_paise_per_km: Paise
    time_paise_per_minute: Paise


class SuppliedMatrix(InputModel):
    location_ids: list[Identifier] = Field(min_length=1, max_length=250)
    distances_m: list[list[Meters | None]]
    durations_seconds: list[list[Seconds | None]]

    @model_validator(mode="after")
    def dimensions(self):
        size = len(self.location_ids)
        if len(set(self.location_ids)) != size:
            raise ValueError("duplicate matrix location")
        for grid in (self.distances_m, self.durations_seconds):
            if len(grid) != size or any(len(row) != size for row in grid):
                raise ValueError("matrix dimensions must match location_ids")
            if any(grid[index][index] != 0 for index in range(size)):
                raise ValueError("matrix diagonal must be zero")
        if any(
            (distance is None) != (duration is None)
            for row_d, row_t in zip(self.distances_m, self.durations_seconds)
            for distance, duration in zip(row_d, row_t)
        ):
            raise ValueError("unreachable legs need both distance and duration set to null")
        return self


class MatrixConfig(InputModel):
    provider: Literal["supplied", "haversine", "osrm"]
    supplied: SuppliedMatrix | None = None
    approximate_speed_kmph: Annotated[Decimal, Field(gt=0, le=200)] | None = None
    allow_offline_fallback: bool = False
    include_road_geometry: bool = False
    timeout_seconds: Annotated[float, Field(gt=0, le=15)] = 3

    @model_validator(mode="after")
    def provider_options(self):
        if (self.provider == "supplied") != (self.supplied is not None):
            raise ValueError("supplied matrix is required only for the supplied provider")
        if self.allow_offline_fallback and self.provider != "osrm":
            raise ValueError("offline fallback applies to the OSRM provider")
        if (self.provider == "haversine" or self.allow_offline_fallback) and self.approximate_speed_kmph is None:
            raise ValueError("offline travel requires an explicit approximate speed")
        if self.include_road_geometry and self.provider != "osrm":
            raise ValueError("road geometry requires the OSRM provider")
        return self


class LogisticsRequest(InputModel):
    procurement: ProcurementRequest
    planning_start: AwareDatetime
    locations: dict[Identifier, Coordinates]
    stop_terms: dict[Identifier, LocationTerms]
    cargo: dict[Annotated[int, Field(gt=0)], CargoProfile]
    shipments: dict[str, ShipmentTerms] = Field(default_factory=dict)
    fleet: list[Vehicle] = Field(min_length=1, max_length=30)
    matrix: MatrixConfig
    method: Method = "ortools"
    shared_cost_basis: Literal["weight", "volume", "direct_cost", "distance_weighted"] = "weight"
    participation_policy: Literal["reject_worse_off", "flag_worse_off"] = "reject_worse_off"
    search_seconds: Annotated[float, Field(gt=0, le=120)] = 5
    solution_limit: Annotated[int, Field(strict=True, ge=1, le=100_000)] | None = None
    max_reoptimization_rounds: Annotated[int, Field(strict=True, ge=0, le=8)] = 2

    @field_validator("locations")
    @classmethod
    def network_shops_are_authoritative(cls, value):
        if any(key.startswith("shop:") for key in value):
            raise ValueError("shop coordinates come from the network snapshot")
        return value

    @model_validator(mode="after")
    def unique_fleet(self):
        if len({vehicle.vehicle_id for vehicle in self.fleet}) != len(self.fleet):
            raise ValueError("duplicate vehicle ID")
        return self


class Shipment(BaseModel):
    shipment_id: str
    source_recommendation_id: str
    source: Literal["transfer", "procurement"]
    state: Literal["proposed"] = "proposed"
    source_approval_status: Literal["pending_both_approvals", "pending_buyer_and_supplier_approval"]
    pickup_location_id: str
    delivery_location_id: str
    pickup_coordinates: Coordinates
    delivery_coordinates: Coordinates
    supplier_shop_id: int | None = None
    supplier_id: str | None = None
    supplier_quote_id: str | None = None
    procurement_order_id: str | None = None
    recipient_shop_id: PositiveId
    recipient_shop_product_id: PositiveId
    canonical_product_id: PositiveId
    quantity: Annotated[Decimal, Field(gt=0)]
    unit: str
    weight_grams: Capacity
    volume_ml: Capacity
    storage: Storage
    pickup: StopTerms
    delivery: StopTerms
    priority: Annotated[int, Field(ge=1, le=100)]
    extra_cost_paise: Paise
    demo_only: bool


class LogisticsIssue(BaseModel):
    shipment_id: str | None = None
    reason: str


class RouteStop(BaseModel):
    kind: Literal["start", "pickup", "delivery", "end"]
    location_id: str
    coordinates: Coordinates
    shipment_id: str | None = None
    arrival: datetime
    departure: datetime
    load_grams: int
    load_ml: int


class RouteCosts(BaseModel):
    activation_paise: int
    distance_paise: int
    time_paise: int
    handling_paise: int
    total_paise: int


class ShipmentCharge(BaseModel):
    shipment_id: str
    paying_shop_id: int
    activation_paise: int
    distance_paise: int
    time_paise: int
    handling_paise: int
    total_paise: int
    independent_paise: int | None


class RouteRecommendation(BaseModel):
    route_id: str
    vehicle_id: str
    stops: list[RouteStop]
    distance_m: int
    travel_seconds: int
    service_seconds: int
    duration_seconds: int
    number_of_stops: int
    peak_load_grams: int
    peak_load_ml: int
    weight_utilization: Decimal
    volume_utilization: Decimal
    costs: RouteCosts
    charges: list[ShipmentCharge]
    road_geometry: list[tuple[float, float]] | None = None


class RevisedEconomics(BaseModel):
    shipment_id: str | None = None
    shop_id: int
    source: Literal["transfer", "procurement"]
    logistics_paise: int
    platform_fee_paise: Decimal
    landed_paise: Decimal
    expected_profit_paise: Decimal
    expected_margin: Decimal
    expected_seller_profit_paise: Decimal | None = None
    expected_seller_margin: Decimal | None = None
    expected_combined_benefit_paise: Decimal | None = None
    procurement_savings_paise: int | None = None


class LogisticsResult(BaseModel):
    status: Status
    backend_status: str
    method: Method
    execution_time_ms: float
    solver_time_ms: float
    matrix_provenance: str | None
    allocation_status: str
    procurement_status: str
    shipments: list[Shipment]
    routes: list[RouteRecommendation]
    economics: list[RevisedEconomics]
    total_logistics_paise: int
    estimated_consolidation_savings_paise: int | None
    unscheduled: list[LogisticsIssue]
    diagnostics: list[LogisticsIssue]
    reoptimization_rounds: int
    assumptions: list[str]
