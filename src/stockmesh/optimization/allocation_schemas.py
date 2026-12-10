from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from stockmesh.optimization.schemas import Charge, OptimizationPolicy, PositiveId, Rate, Rejection


SolverName = Literal["greedy", "minimum_cost_flow", "cp_sat"]
SolverStatus = Literal[
    "OPTIMAL", "FEASIBLE", "INFEASIBLE", "MODEL_INVALID", "UNKNOWN",
    "UNSUPPORTED_CONSTRAINTS", "ERROR",
]
SizedQuantity = Annotated[Decimal, Field(gt=0, max_digits=15, decimal_places=3)]
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SolverConfiguration(InputModel):
    name: SolverName = "cp_sat"
    cp_sat_time_limit_seconds: Annotated[float, Field(gt=0, le=120)] = 5
    random_seed: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)] = 0


class ProductAllocationRule(InputModel):
    lot_size: SizedQuantity | None = None
    minimum_transfer: SizedQuantity | None = None
    maximum_transfer: SizedQuantity | None = None
    require_delivery_window: bool = False
    require_expiry: bool = False

    @model_validator(mode="after")
    def check_range(self):
        if (
            self.minimum_transfer is not None
            and self.maximum_transfer is not None
            and self.minimum_transfer > self.maximum_transfer
        ):
            raise ValueError("minimum_transfer cannot exceed maximum_transfer")
        return self


class DeliveryWindow(InputModel):
    supplying_shop_product_id: PositiveId
    receiving_shop_product_id: PositiveId
    transit_days: Annotated[int, Field(strict=True, ge=0, le=365)]
    latest_arrival_date: date | None = None
    expiry_date: date | None = None


class AllocationRequest(InputModel):
    policy: OptimizationPolicy
    solver: SolverConfiguration = Field(default_factory=SolverConfiguration)
    expected_sell_through: dict[Annotated[int, Field(gt=0)], Rate]
    transport_per_unit_km_inr: Charge
    product_rules: dict[Annotated[int, Field(gt=0)], ProductAllocationRule] = Field(
        default_factory=dict
    )
    minimum_supplier_profit_inr_by_shop: dict[Annotated[int, Field(gt=0)], Money] = Field(
        default_factory=dict
    )
    minimum_receiver_profit_inr_by_shop: dict[Annotated[int, Field(gt=0)], Money] = Field(
        default_factory=dict
    )
    delivery_windows: list[DeliveryWindow] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_unique_windows(self):
        keys = {
            (window.supplying_shop_product_id, window.receiving_shop_product_id)
            for window in self.delivery_windows
        }
        if len(keys) != len(self.delivery_windows):
            raise ValueError("duplicate delivery window for a shop-product pair")
        return self


class StockSnapshot(BaseModel):
    shop_id: PositiveId
    shop_product_id: PositiveId
    canonical_product_id: PositiveId
    unit: str
    as_of_date: date
    forecast_freshness: Literal["fresh"]
    data_age_days: Annotated[int, Field(ge=0)]
    data_provenance: Literal["merchant", "synthetic", "mixed_synthetic_merchant"]


class StockBalance(BaseModel):
    snapshot: StockSnapshot
    initial_quantity: Annotated[Decimal, Field(ge=0)]
    allocated_quantity: Annotated[Decimal, Field(ge=0)]
    remaining_quantity: Annotated[Decimal, Field(ge=0)]
    below_lot_quantity: Annotated[Decimal, Field(ge=0)]


class AllocationEconomics(BaseModel):
    transfer_price_per_unit_inr: Money
    transfer_subtotal_inr: Decimal
    expected_retail_revenue_inr: Decimal
    supplier_inventory_cost_inr: Decimal
    fixed_transport_inr: Decimal
    variable_transport_inr: Decimal
    transport_cost_inr: Decimal
    platform_fee_inr: Decimal
    expected_supplier_profit_inr: Decimal
    expected_receiver_profit_inr: Decimal
    expected_incremental_benefit_inr: Decimal
    supplier_margin: Decimal
    expected_receiver_margin: Decimal


class InventoryAllocation(BaseModel):
    supplier: StockSnapshot
    receiver: StockSnapshot
    quantity: Annotated[Decimal, Field(gt=0, le=10**15, decimal_places=3)]
    lot_size: SizedQuantity
    distance_km: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    expected_sell_through: Rate
    expected_arrival_date: date | None
    economics: AllocationEconomics
    demo_only: bool
    status: Literal["pending_both_approvals"] = "pending_both_approvals"


class AllocationTotals(BaseModel):
    fulfilled_quantity_by_unit: dict[str, Decimal]
    unfulfilled_quantity_by_unit: dict[str, Decimal]
    transport_cost_inr: Decimal
    platform_fee_inr: Decimal
    expected_supplier_profit_inr: Decimal
    expected_receiver_profit_inr: Decimal
    expected_incremental_benefit_inr: Decimal


class AllocationDiagnostics(BaseModel):
    eligible_edges: Annotated[int, Field(ge=0)]
    primary_status: str | None
    secondary_status: str | None
    messages: list[str]
    rejected_rows: list[Rejection]
    rejected_candidates: list[Rejection]
    unverified_delivery: list[Rejection]


class AllocationResult(BaseModel):
    solver: SolverName
    status: SolverStatus
    execution_time_ms: Annotated[float, Field(ge=0)]
    solver_time_ms: Annotated[float, Field(ge=0)]
    allocations: list[InventoryAllocation]
    shortages: list[StockBalance]
    remaining_surplus: list[StockBalance]
    totals: AllocationTotals
    diagnostics: AllocationDiagnostics
