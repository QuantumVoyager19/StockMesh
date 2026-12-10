from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, SecretStr, StringConstraints, model_validator

from stockmesh.optimization.allocation_schemas import InputModel
from stockmesh.optimization.logistics_schemas import LogisticsRequest
from stockmesh.optimization.schemas import PositiveId


Quantity = Annotated[Decimal, Field(ge=0, le=Decimal("999999999"), decimal_places=3, allow_inf_nan=False)]
Paise = Annotated[int, Field(strict=True, ge=0, le=10**14)]
Memo = Annotated[str, StringConstraints(min_length=1, max_length=600, strip_whitespace=True)]
State = Literal[
    "proposed", "awaiting_approval", "reserved", "scheduled", "dispatched", "partially_delivered",
    "delivered", "completed", "rejected", "cancelled", "expired", "failed", "disputed", "returned",
]


class ProposalRequest(InputModel):
    planning: LogisticsRequest
    approval_deadline: AwareDatetime
    reservation_minutes: Annotated[int, Field(strict=True, ge=1, le=120)] = 30
    payment_terms: Memo


class RevisionRequest(InputModel):
    expected_version: PositiveId
    approval_deadline: AwareDatetime
    payment_terms: Memo


class ApprovalRequest(InputModel):
    version: PositiveId
    decision: Literal["approved", "rejected"]


class LineRequest(InputModel):
    line_id: Annotated[str, Field(min_length=1, max_length=200)]


class TokenRequest(LineRequest):
    purpose: Literal["delivery", "return"]


class TokenResponse(BaseModel):
    line_id: str
    purpose: Literal["delivery", "return"]
    verification_token: str
    expires_epoch: int


class DispatchGrantResponse(BaseModel):
    line_id: str
    dispatch_token: str
    expires_epoch: int


class DeliveryRequest(LineRequest):
    token: SecretStr
    canonical_product_id: PositiveId
    received: Quantity
    accepted: Quantity
    damaged: Quantity = Decimal(0)
    rejected: Quantity = Decimal(0)
    missing: Quantity = Decimal(0)
    batch_reference: Memo | None = None

    @model_validator(mode="after")
    def quantity_breakdown(self):
        if self.received != self.accepted + self.damaged + self.rejected or not self.received + self.missing:
            raise ValueError("Received must equal accepted plus damaged plus rejected and the handover must be nonempty")
        return self


class ReturnRequest(LineRequest):
    token: SecretStr
    canonical_product_id: PositiveId
    quantity: Annotated[Quantity, Field(gt=0)]
    resalable: bool


class DisputeRequest(LineRequest):
    category: Literal["incorrect_product", "missing", "damaged", "rejected", "delay", "freight", "payment"]
    evidence: Memo


class ResolutionRequest(InputModel):
    dispute_id: str
    lost_quantity: Quantity = Decimal(0)
    resolution: Memo


class SettlementRequest(LineRequest):
    operation: Literal["payment", "payment_failed", "credit", "refund"]
    amount_paise: Paise
    reference: Memo

    @model_validator(mode="after")
    def amount_required(self):
        if (self.operation == "payment_failed") != (self.amount_paise == 0):
            raise ValueError("Failed payments record zero paise, other settlement entries require a positive amount")
        return self


class LineView(BaseModel):
    line_id: str
    route_id: str
    source_kind: Literal["transfer", "procurement"]
    source_shop_id: int | None
    destination_shop_id: int
    canonical_product_id: int
    unit: str
    quantity: Decimal
    reserved: Decimal
    in_transit: Decimal
    accepted: Decimal
    held: Decimal
    returned: Decimal
    lost: Decimal
    shipment_status: str
    purchase_id: int | None
    product_paise: int
    freight_paise: int | None
    platform_paise: int | None
    own_expected_margin: Decimal | None
    pickup_epoch: int
    delivery_epoch: int
    obligations_paise: int | None
    amount_paid_paise: int | None
    outstanding_paise: int | None
    refund_due_paise: int | None
    payment_status: str | None
    accrued_product_paise: int
    incurred_logistics_paise: int | None
    charged_platform_paise: int | None
    credited_paise: int | None
    refunded_paise: int | None


class TransactionView(BaseModel):
    transaction_id: str
    state: State
    version: int
    approval_deadline: int
    reservation_expires: int | None
    payment_terms: str
    suppliers_confirmed: bool
    simulated: Literal[True] = True
    lines: list[LineView]
    approvals: dict[int, str]
    recommendation_hash: str


class AuditEvent(BaseModel):
    sequence: int
    actor: str
    event_type: str
    from_state: State | None
    to_state: State
    occurred_epoch: int
    detail: dict


class CommandResult(BaseModel):
    transaction_id: str
    state: State
    version: int
