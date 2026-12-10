from decimal import ROUND_HALF_UP, Decimal

from stockmesh.optimization.schemas import (
    OptimizationPolicy,
    ShortageStore,
    SurplusStore,
    TransferEconomics,
)


def evaluate_profitability(
    supplier: SurplusStore,
    receiver: ShortageStore,
    quantity: Decimal,
    distance_km: float,
    unit_price: Decimal,
    policy: OptimizationPolicy,
) -> TransferEconomics | None:
    subtotal = _rupees(quantity * unit_price)
    receiver_revenue = _rupees(quantity * receiver.selling_price)
    if not subtotal or not receiver_revenue:
        return None
    transport = _rupees(
        policy.transport_base_inr + Decimal(str(distance_km)) * policy.transport_per_km_inr
    )
    platform_fee = _rupees(subtotal * policy.platform_fee_rate)
    landed = subtotal + transport + platform_fee
    supplier_profit = subtotal - _rupees(quantity * supplier.procurement_cost)
    receiver_profit = receiver_revenue - landed
    return TransferEconomics(
        transfer_price_per_unit_inr=unit_price,
        transfer_subtotal_inr=subtotal,
        transport_cost_inr=transport,
        platform_fee_inr=platform_fee,
        receiver_landed_cost_inr=landed,
        supplier_profit_inr=supplier_profit,
        receiver_profit_inr=receiver_profit,
        supplier_margin=supplier_profit / subtotal,
        receiver_margin=receiver_profit / receiver_revenue,
    )


def _rupees(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
