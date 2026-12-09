from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from stockmesh.optimization.allocation_schemas import (
    AllocationRequest, InputModel, SizedQuantity, SolverStatus, StockSnapshot,
)
from stockmesh.optimization.schemas import PositiveId, Rate
from stockmesh.preprocessing.units import normalize_unit


Paise = Annotated[int, Field(strict=True, ge=0, le=10**10)]
PositivePaise = Annotated[Paise, Field(gt=0)]
Identifier = Annotated[str, Field(min_length=1, max_length=80)]


class DiscountTier(InputModel):
    threshold: SizedQuantity
    unit_price_paise: PositivePaise


class SupplierQuote(InputModel):
    quote_id: Identifier
    canonical_product_id: PositiveId
    unit: str
    valid_from: date
    valid_until: date
    unit_price_paise: PositivePaise
    available_quantity: SizedQuantity
    pack_size: SizedQuantity
    order_multiple: SizedQuantity | None = None
    minimum_quantity: SizedQuantity | None = None
    maximum_quantity: SizedQuantity | None = None
    discount_mode: Literal["all_unit", "incremental"] = "all_unit"
    tiers: list[DiscountTier] = Field(default_factory=list, max_length=12)
    variable_delivery_paise_per_unit: Paise
    lead_days: Annotated[int, Field(strict=True, ge=0, le=365)]
    expiry_date: date | None = None
    weight_grams_per_unit: PositiveId | None = None

    @field_validator("unit")
    @classmethod
    def unit_name(cls, value: str) -> str:
        return normalize_unit(value)

    @model_validator(mode="after")
    def validate_terms(self):
        if self.valid_from > self.valid_until:
            raise ValueError("quote validity dates are reversed")
        if self.minimum_quantity is not None and self.maximum_quantity is not None:
            if self.minimum_quantity > self.maximum_quantity:
                raise ValueError("quote minimum exceeds maximum")
        threshold, price = Decimal(0), self.unit_price_paise
        for tier in self.tiers:
            if tier.threshold <= threshold or tier.unit_price_paise > price:
                raise ValueError("discount thresholds must increase and prices must not increase")
            threshold, price = tier.threshold, tier.unit_price_paise
        return self


class SupplierProfile(InputModel):
    supplier_id: Identifier
    provenance: Literal["supplied", "synthetic"]
    covered_shop_ids: list[PositiveId] = Field(min_length=1)
    reliability_score: Rate | None = None
    minimum_order_value_paise: Paise = 0
    minimum_order_quantity: SizedQuantity | None = None
    minimum_order_unit: str | None = None
    fixed_delivery_paise: Paise
    platform_fee_paise: Paise
    catalogue: list[SupplierQuote] = Field(max_length=60)

    @field_validator("minimum_order_unit")
    @classmethod
    def normalize_minimum_unit(cls, value: str | None) -> str | None:
        return normalize_unit(value) if value is not None else None

    @model_validator(mode="after")
    def validate_catalogue(self):
        if (self.minimum_order_quantity is None) != (self.minimum_order_unit is None):
            raise ValueError("supplier quantity MOQ requires a minimum order unit")
        if len({quote.canonical_product_id for quote in self.catalogue}) != len(self.catalogue):
            raise ValueError("one quote per supplier and canonical product is required")
        if len({quote.quote_id for quote in self.catalogue}) != len(self.catalogue):
            raise ValueError("duplicate quote ID within supplier")
        return self


class ProcurementBudget(InputModel):
    shop_id: PositiveId
    budget_paise: Paise
    minimum_expected_profit_paise: Paise = 0
    minimum_margin_bps: Annotated[int, Field(strict=True, ge=0, le=10000)] = 0


class OverstockAllowance(InputModel):
    maximum_quantity: SizedQuantity
    holding_risk_paise_per_unit: PositivePaise


class ShopRequirement(InputModel):
    shop_product_id: PositiveId
    deadline: date
    expected_sell_through: Rate
    minimum_shelf_life_days: Annotated[int, Field(strict=True, ge=0, le=365)] = 0
    require_expiry: bool = False
    overstock: OverstockAllowance | None = None


class ProcurementRequest(InputModel):
    allocation: AllocationRequest
    suppliers: list[SupplierProfile] = Field(max_length=40)
    budgets: list[ProcurementBudget] = Field(max_length=200)
    requirements: list[ShopRequirement] = Field(max_length=400)
    shared_cost_basis: Literal["quantity", "weight", "purchase_value"] = "purchase_value"
    mode: Literal["collective", "individual"] = "collective"
    allow_worse_off: bool = False
    compare_direct_wholesale: bool = False
    allow_synthetic_suppliers: bool = False
    minimum_reliability: Rate | None = None
    time_limit_seconds: Annotated[float, Field(gt=0, le=120)] = 10
    random_seed: Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)] = 0

    @model_validator(mode="after")
    def unique_ids(self):
        for rows, key in (
            (self.suppliers, "supplier_id"), (self.budgets, "shop_id"),
            (self.requirements, "shop_product_id"),
        ):
            if len({getattr(row, key) for row in rows}) != len(rows):
                raise ValueError(f"duplicate {key}")
        return self


class ProcurementShortage(BaseModel):
    snapshot: StockSnapshot
    initial_shortage: Decimal
    proposed_transfer_quantity: Decimal
    remaining_after_proposed_transfers: Decimal
    procurement_quantity: Decimal
    overstock_quantity: Decimal
    unfulfilled_quantity: Decimal
    confirmed_incoming_quantity: Decimal | None


class ProcurementCost(BaseModel):
    product_paise: int = 0
    variable_delivery_paise: int = 0
    shared_delivery_paise: int = 0
    platform_fee_paise: int = 0

    @property
    def landed(self) -> int:
        return self.product_paise + self.variable_delivery_paise + self.shared_delivery_paise + self.platform_fee_paise

    def __add__(self, other):
        return ProcurementCost(**{
            key: value + getattr(other, key) for key, value in self.model_dump().items()
        })


class QuotedPurchase(BaseModel):
    shop_product: StockSnapshot
    quantity: Decimal
    product_paise: int
    variable_delivery_paise: int


class ProductOrder(BaseModel):
    quote: SupplierQuote
    quantity: Decimal
    applied_tiers: list[DiscountTier]
    expected_arrival: date
    purchases: list[QuotedPurchase]


class SupplierOrder(BaseModel):
    supplier_id: str
    supplier_provenance: Literal["supplied", "synthetic"]
    reliability_score: Decimal | None
    products: list[ProductOrder]
    cost: ProcurementCost
    landed_paise: int
    cost_by_shop: dict[int, ProcurementCost]
    status: Literal["pending_buyer_and_supplier_approval"] = "pending_buyer_and_supplier_approval"


class ShopProcurement(BaseModel):
    shop_id: int
    cost: ProcurementCost
    landed_paise: int
    holding_risk_paise: int
    expected_retail_revenue_paise: int
    expected_profit_paise: int
    expected_margin: Decimal | None
    individual_landed_paise: int | None
    savings_paise: int | None
    savings_percent: Decimal | None
    individual_status: str


class ProcurementIssue(BaseModel):
    supplier_id: str | None = None
    quote_id: str | None = None
    shop_product_id: int | None = None
    reason: str


class DirectComparison(BaseModel):
    status: str
    sequential_cost_paise: int | None = None
    direct_wholesale_paise: int | None = None
    savings_vs_direct_paise: int | None = None


class ProcurementResult(BaseModel):
    status: SolverStatus
    primary_status: str | None
    secondary_status: str | None
    allocation_status: SolverStatus
    execution_time_ms: float
    solver_time_ms: float
    orders: list[SupplierOrder]
    shops: list[ShopProcurement]
    shortages: list[ProcurementShortage]
    cost: ProcurementCost
    landed_paise: int
    total_individual_paise: int | None
    total_savings_paise: int | None
    total_savings_percent: Decimal | None
    direct_comparison: DirectComparison | None
    diagnostics: list[ProcurementIssue]
    demo_only: bool
    conditional_on_proposed_transfers: bool
