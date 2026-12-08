from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _finite_decimal(value: Decimal, field_name: str) -> Decimal:
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return value


class StockOperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["purchase", "sale", "adjustment", "reserve", "release", "waste"]
    quantity: Decimal
    idempotency_key: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=500)

    @field_validator("quantity")
    @classmethod
    def quantity_is_finite(cls, value):
        return _finite_decimal(value, "Quantity")

    @model_validator(mode="after")
    def validate_quantity_sign(self):
        if self.quantity == 0:
            raise ValueError("Quantity must be nonzero")
        if self.operation != "adjustment" and self.quantity < 0:
            raise ValueError("Quantity must be positive for this operation")
        return self


class ShopCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    city: str = Field(min_length=1, max_length=120)
    timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=80)
    latitude: Decimal | None = Field(default=None, ge=-90, le=90)
    longitude: Decimal | None = Field(default=None, ge=-180, le=180)
    size_tier: Literal["small", "medium", "large"] = "medium"

    @field_validator("name", "city")
    @classmethod
    def labels_are_not_blank(cls, value):
        if not value.strip():
            raise ValueError("Shop name and city cannot be blank")
        return value.strip()

    @field_validator("latitude", "longitude")
    @classmethod
    def coordinates_are_finite(cls, value):
        if value is not None:
            return _finite_decimal(value, "Coordinate")
        return value

    @field_validator("timezone")
    @classmethod
    def timezone_is_valid(cls, value):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as error:
            raise ValueError(f"Unknown timezone: {value}") from error
        return value


class CanonicalProductCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    standard_name: str = Field(min_length=1, max_length=240)
    brand: str = Field(min_length=1, max_length=120)
    variant: str = Field(min_length=1, max_length=120)
    package_size: Decimal = Field(gt=0)
    package_unit: str = Field(min_length=1, max_length=24)
    category: str = Field(min_length=1, max_length=120)
    base_unit: str = Field(min_length=1, max_length=24)

    @field_validator("standard_name", "brand", "variant", "category")
    @classmethod
    def labels_are_not_blank(cls, value):
        if not value.strip():
            raise ValueError("Product names, brand, variant, and category cannot be blank")
        return value.strip()

    @field_validator("package_size")
    @classmethod
    def package_size_is_finite(cls, value):
        return _finite_decimal(value, "Package size")


class ShopProductCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    canonical_product_id: int = Field(gt=0)
    source_sku: str | None = Field(default=None, max_length=120)
    raw_name: str = Field(min_length=1, max_length=240)
    unit: str = Field(min_length=1, max_length=24)
    barcode: str | None = Field(default=None, max_length=80)
    lead_time_days: int = Field(default=3, ge=0, le=365)
    reorder_point: Decimal = Field(default=Decimal("0"), ge=0)
    selling_price: Decimal = Field(ge=0)
    procurement_cost: Decimal = Field(ge=0)
    initial_stock: Decimal = Field(default=Decimal("0"), ge=0)

    @field_validator("raw_name")
    @classmethod
    def raw_name_is_not_blank(cls, value):
        if not value.strip():
            raise ValueError("Product name cannot be blank")
        return value.strip()

    @field_validator("reorder_point", "selling_price", "procurement_cost", "initial_stock")
    @classmethod
    def values_are_finite(cls, value):
        return _finite_decimal(value, "Product amount")


class PurchaseOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    expected_at: datetime
    order_number: str = Field(min_length=1, max_length=120)

    @field_validator("quantity")
    @classmethod
    def quantity_is_finite(cls, value):
        return _finite_decimal(value, "Quantity")

    @field_validator("expected_at")
    @classmethod
    def timestamp_has_timezone(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expected_at must include a timezone offset")
        return value


class InventoryCountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_stock: Decimal = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=128)
    note: str | None = Field(default=None, max_length=500)

    @field_validator("current_stock")
    @classmethod
    def count_is_finite(cls, value):
        return _finite_decimal(value, "Current stock")


class PurchaseReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: Decimal = Field(gt=0)
    idempotency_key: str = Field(min_length=1, max_length=128)

    @field_validator("quantity")
    @classmethod
    def quantity_is_finite(cls, value):
        return _finite_decimal(value, "Quantity")


class UnmetDemandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_product_id: int | None = Field(default=None, gt=0)
    unresolved_product_name: str | None = Field(default=None, max_length=240)
    requested_quantity: Decimal = Field(gt=0)
    fulfilled_quantity: Decimal = Field(ge=0)
    occurred_at: datetime
    reason: Literal["out_of_stock", "partial_fill", "not_carried", "other"]
    confirmed_shared_id: str | None = Field(default=None, max_length=128)

    @field_validator("requested_quantity", "fulfilled_quantity")
    @classmethod
    def quantities_are_finite(cls, value):
        return _finite_decimal(value, "Quantity")

    @field_validator("occurred_at")
    @classmethod
    def timestamp_has_timezone(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value

    @model_validator(mode="after")
    def validate_request(self):
        if self.fulfilled_quantity > self.requested_quantity:
            raise ValueError("Fulfilled quantity cannot exceed requested quantity")
        if self.shop_product_id is None and not (
            self.unresolved_product_name and self.unresolved_product_name.strip()
        ):
            raise ValueError("Provide a matched product or unresolved product name")
        if self.fulfilled_quantity == self.requested_quantity:
            raise ValueError("A fully fulfilled request is not unmet demand")
        return self


class ConfirmInvoiceLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_product_id: int = Field(gt=0)
    quantity: Decimal = Field(gt=0)
    unit: str = Field(min_length=1, max_length=24)
    unit_cost: Decimal | None = Field(default=None, ge=0)

    @field_validator("quantity", "unit_cost")
    @classmethod
    def amounts_are_finite(cls, value):
        if value is not None:
            return _finite_decimal(value, "Amount")
        return value


class ConfirmInvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lines: list[ConfirmInvoiceLine] = Field(min_length=1, max_length=100)


class ManualInvoiceLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=240)
    quantity: Decimal = Field(gt=0)
    unit: str = Field(min_length=1, max_length=24)
    unit_cost: Decimal | None = Field(default=None, ge=0)

    @field_validator("quantity", "unit_cost")
    @classmethod
    def values_are_finite(cls, value):
        if value is not None:
            return _finite_decimal(value, "Invoice amount")
        return value


class ManualInvoiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_number: str = Field(min_length=1, max_length=120)
    invoice_date: date | None = None
    supplier_name: str | None = Field(default=None, max_length=160)
    lines: list[ManualInvoiceLine] = Field(min_length=1, max_length=100)

    @field_validator("invoice_number")
    @classmethod
    def invoice_number_is_not_blank(cls, value):
        if not value.strip():
            raise ValueError("Invoice number cannot be blank")
        return value.strip()

    @field_validator("supplier_name")
    @classmethod
    def supplier_is_not_blank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("Supplier name cannot be blank")
        return value.strip() if value is not None else None


class VoiceConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shop_product_id: int = Field(gt=0)
    operation: Literal["purchase", "sale", "adjustment", "waste", "set_current_stock"]
    quantity: Decimal
    unit: str = Field(min_length=1, max_length=24)
    idempotency_key: str = Field(min_length=1, max_length=128)
    confirmed: bool

    @field_validator("quantity")
    @classmethod
    def quantity_is_finite(cls, value):
        return _finite_decimal(value, "Quantity")

    @model_validator(mode="after")
    def validate_quantity(self):
        if self.operation == "adjustment":
            if self.quantity == 0:
                raise ValueError("Adjustment quantity must be nonzero")
        elif self.operation == "set_current_stock":
            if self.quantity < 0:
                raise ValueError("Current stock cannot be negative")
        elif self.quantity <= 0:
            raise ValueError("Quantity must be positive for this operation")
        return self


class VoiceTranscriptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transcript: str = Field(min_length=1, max_length=5000)
