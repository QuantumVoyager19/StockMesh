from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


SectionName = Literal["overview", "finance", "inventory", "demand", "procurement", "logistics",
                      "transactions", "sustainability", "recommendations"]
TransactionStatus = Literal["proposed", "awaiting_approval", "approved", "reserved", "scheduled",
                            "dispatched", "partially_delivered", "delivered", "completed", "rejected",
                            "cancelled", "expired", "failed", "disputed", "returned"]
Identifier = Annotated[int, Field(gt=0)]
FilterText = Annotated[str, Field(min_length=1, max_length=80)]


class Period(BaseModel):
    start: date
    end: date

    @model_validator(mode="after")
    def validate_span(self):
        if not 0 <= (self.end - self.start).days <= 91:
            raise ValueError("Choose an inclusive period of 1 to 92 days")
        if self.start < date(2000, 1, 1) or self.end > datetime.now(timezone.utc).date():
            raise ValueError("Report dates must be between 2000 and the current UTC date")
        return self

    @property
    def day_count(self) -> int:
        return (self.end - self.start).days + 1

    @property
    def bounds(self) -> tuple[int, int]:
        midnight = datetime.fromordinal(self.start.toordinal()).replace(tzinfo=timezone.utc)
        return int(midnight.timestamp()), int((midnight + timedelta(days=self.day_count)).timestamp())

    def previous(self):
        return Period(start=self.start - timedelta(days=self.day_count), end=self.start - timedelta(days=1))


class ReportFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: date | None = None
    end: date | None = None
    shop_id: Identifier | None = None
    product_id: Identifier | None = None
    category: FilterText | None = None
    supplier: FilterText | None = None
    transaction_id: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    transaction_type: Literal["transfer", "procurement"] | None = None
    status: TransactionStatus | None = None
    horizon: Annotated[int, Field(ge=1, le=30)] = 7
    interval: Literal["day", "week", "month"] = "week"
    compare_previous: bool = False
    dead_days: Annotated[int, Field(ge=15, le=365)] = 90
    slow_days: Annotated[int, Field(ge=2, le=180)] = 30
    co2e_grams_per_km: Annotated[Decimal, Field(gt=0, le=100_000, allow_inf_nan=False)] | None = None
    factor_source: Annotated[str, Field(min_length=3, max_length=250)] | None = None
    independent_distance_m: Annotated[int, Field(gt=0, le=100_000_000)] | None = None
    distance_baseline_source: Annotated[str, Field(min_length=3, max_length=250)] | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    offset: Annotated[int, Field(ge=0, le=5000)] = 0

    @model_validator(mode="after")
    def validate_options(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("Supply both date boundaries")
        if self.horizon not in (1, 7, 14, 30):
            raise ValueError("Forecast horizon must be 1, 7, 14 or 30 days")
        if self.dead_days <= self.slow_days:
            raise ValueError("The dead stock threshold must exceed the slow stock threshold")
        if (self.co2e_grams_per_km is None) != (self.factor_source is None):
            raise ValueError("Supply both the emissions factor and its source")
        if (self.independent_distance_m is None) != (self.distance_baseline_source is None):
            raise ValueError("Supply both the independent distance and its source")
        if self.independent_distance_m is not None and (not self.transaction_id or self.shop_id or
                self.product_id or self.category or self.supplier or self.transaction_type):
            raise ValueError("A distance counterfactual requires one unfiltered transaction group")
        if self.compare_previous:
            self.period.previous()
        else:
            self.period
        return self

    @property
    def period(self) -> Period:
        today = datetime.now(timezone.utc).date()
        return Period(start=self.start or today - timedelta(days=29), end=self.end or today)


class Coverage(BaseModel):
    observed: int = Field(ge=0)
    eligible: int | None = Field(default=None, ge=0)
    observation: str


class Comparison(BaseModel):
    period: Period
    previous_value: Decimal | None
    delta: Decimal | None
    relative_change: Decimal | None
    note: str


class Metric(BaseModel):
    key: str
    label: str
    value: Decimal | None
    unit: str
    basis: Literal["recorded", "current", "projected", "estimated", "benchmark"]
    status: Literal["available", "partial", "unavailable"]
    period: Period | None = None
    provenance: tuple[str, ...]
    coverage: Coverage
    assumption: str
    reason: str | None = None
    product_id: int | None = None
    cohort_unit: str | None = None
    comparison: Comparison | None = None


class ReportRecord(BaseModel):
    label: str
    values: dict[str, JsonValue]

    @field_validator("values")
    @classmethod
    def exact_paise(cls, values):
        return {key: str(value) if key.endswith("_paise") and value is not None else value for key, value in values.items()}


class TrendPoint(BaseModel):
    start: date
    through: date
    partial: bool
    value: Decimal | None


class Trend(BaseModel):
    key: str
    label: str
    unit: str
    provenance: str
    product_id: int | None = None
    points: list[TrendPoint]


class Recommendation(BaseModel):
    shop_id: int
    product_id: int
    action: str
    priority: Literal["high", "medium", "low"]
    metric: str
    evidence: str
    data_quality: str
    benefit_paise: int | None = None
    reference: str


class Section(BaseModel):
    name: SectionName
    metrics: list[Metric]
    records: list[ReportRecord] = Field(default_factory=list)
    trends: list[Trend] = Field(default_factory=list)
    has_more: bool = False


class BusinessReport(BaseModel):
    scope: Literal["network", "shop"]
    shop_id: int | None
    period: Period
    filters: ReportFilters
    generated_at: datetime
    latest_forecast_at: datetime | None
    latest_inventory_at: datetime | None
    data_provenance: list[str]
    sections: list[Section]
    recommendations: list[Recommendation] = Field(default_factory=list)
    has_more_recommendations: bool = False
    assumptions: list[str]
