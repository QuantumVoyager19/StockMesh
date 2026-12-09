from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from stockmesh.preprocessing.units import normalize_unit


PositiveId = Annotated[int, Field(strict=True, gt=0)]
Quantity = Annotated[Decimal, Field(ge=0, le=10**15, allow_inf_nan=False)]
Price = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Charge = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
Rate = Annotated[Decimal, Field(ge=0, le=1, max_digits=8, decimal_places=6)]
Horizon = Literal[1, 7, 14, 30]


class NetworkRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    shop_id: PositiveId
    shop_product_id: PositiveId
    canonical_product_id: PositiveId
    unit: str
    latitude: Annotated[float, Field(strict=True, ge=-90, le=90, allow_inf_nan=False)]
    longitude: Annotated[float, Field(strict=True, ge=-180, le=180, allow_inf_nan=False)]
    current_stock: Quantity
    reserved_stock: Quantity
    available_stock: Quantity
    transferable_surplus: Quantity
    shortage: Quantity
    procurement_cost: Price
    selling_price: Price
    forecast_horizon_days: Horizon
    protection_period_days: Horizon
    forecast_freshness: Literal["fresh", "stale", "no_history", "future_dated"]
    data_age_days: StrictInt | None
    freshness_threshold_days: Annotated[int, Field(strict=True, ge=0)]
    as_of_date: date
    data_provenance: Literal[
        "merchant", "synthetic", "mixed_synthetic_merchant", "no_data"
    ]
    actionable: StrictBool
    transfer_allowed: StrictBool
    non_actionable_reasons: list[str]


class SurplusStore(NetworkRow):
    transferable_surplus: Annotated[Quantity, Field(gt=0)]


class ShortageStore(NetworkRow):
    shortage: Annotated[Quantity, Field(gt=0)]


class TransferQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit: str
    price_per_unit_inr: Price

    @field_validator("unit")
    @classmethod
    def normalize_quote_unit(cls, value: str) -> str:
        return normalize_unit(value)


class OptimizationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    horizon_days: Horizon = 7
    sourcing_radius_km: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    transfer_quotes: dict[Annotated[int, Field(gt=0)], TransferQuote]
    transport_base_inr: Charge
    transport_per_km_inr: Charge
    platform_fee_rate: Rate
    minimum_supplier_margin: Rate
    minimum_receiver_margin: Rate
    include_demo_data: StrictBool = False


class Rejection(BaseModel):
    row_index: int | None = None
    supplying_shop_product_id: int | None = None
    receiving_shop_product_id: int | None = None
    reasons: list[str]


class TransferEconomics(BaseModel):
    transfer_price_per_unit_inr: Decimal
    transfer_subtotal_inr: Decimal
    transport_cost_inr: Decimal
    platform_fee_inr: Decimal
    receiver_landed_cost_inr: Decimal
    supplier_profit_inr: Decimal
    receiver_profit_inr: Decimal
    supplier_margin: Decimal
    receiver_margin: Decimal


class CandidateTransfer(BaseModel):
    supplier: SurplusStore
    receiver: ShortageStore
    quantity: Decimal
    distance_km: float
    economics: TransferEconomics
    demo_only: bool
    status: Literal["pending_both_approvals"] = "pending_both_approvals"


class OptimizationResult(BaseModel):
    candidates: list[CandidateTransfer]
    rejected_rows: list[Rejection]
    rejected_pairs: list[Rejection]
