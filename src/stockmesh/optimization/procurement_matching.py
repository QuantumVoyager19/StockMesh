from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Mapping

from stockmesh.optimization.allocation_problem import TICKS_PER_UNIT
from stockmesh.optimization.allocation_schemas import AllocationResult, InventoryAllocation, StockBalance
from stockmesh.optimization.procurement_schemas import (
    ProcurementBudget, ProcurementIssue, ProcurementRequest, ShopRequirement,
    SupplierProfile, SupplierQuote,
)
from stockmesh.preprocessing.units import is_indivisible_unit, normalize_unit


@dataclass(frozen=True)
class Demand:
    balance: StockBalance
    rule: ShopRequirement
    expected_unit_revenue: int
    needed: Decimal

    @property
    def ticks_needed(self) -> int:
        return ticks(self.needed)

    @property
    def maximum_ticks(self) -> int:
        return self.ticks_needed + (ticks(self.rule.overstock.maximum_quantity) if self.rule.overstock else 0)


@dataclass(frozen=True)
class Offer:
    supplier: SupplierProfile
    quote: SupplierQuote
    demand: Demand
    arrival: date

    @property
    def key(self) -> tuple[str, int]:
        return self.supplier.supplier_id, self.demand.balance.snapshot.shop_product_id


def ticks(quantity: Decimal) -> int:
    return int(quantity * TICKS_PER_UNIT)


def units(amount: int) -> Decimal:
    return Decimal(amount) / TICKS_PER_UNIT


def extended(price: int, quantity: int) -> int:
    return (price * quantity + TICKS_PER_UNIT - 1) // TICKS_PER_UNIT


def to_paise(inr: Decimal) -> int:
    return int((inr * 100).to_integral_value(rounding=ROUND_CEILING))


def transfer_landed_paise(transfer: InventoryAllocation) -> int:
    economics = transfer.economics
    return to_paise(
        economics.transfer_subtotal_inr + economics.transport_cost_inr + economics.platform_fee_inr
    )


def prepare_demands(
    network: Mapping, allocation: AllocationResult, request: ProcurementRequest, today: date
) -> tuple[dict[int, Demand], dict[int, ProcurementBudget], dict[int, int], dict[int, Decimal], list[ProcurementIssue]]:
    budgets = {budget.shop_id: budget for budget in request.budgets}
    rules = {rule.shop_product_id: rule for rule in request.requirements}
    rows = network["recommendations"]
    counts = Counter(row.get("shop_product_id") for row in rows if isinstance(row, Mapping))
    by_id = {row.get("shop_product_id"): row for row in rows if isinstance(row, Mapping)}
    proposed, transfer_costs = defaultdict(Decimal), defaultdict(int)
    for transfer in allocation.allocations:
        proposed[transfer.receiver.shop_product_id] += transfer.quantity
        transfer_costs[transfer.receiver.shop_id] += transfer_landed_paise(transfer)

    demands, incoming, issues = {}, {}, []
    seen = set()
    for balance in allocation.shortages:
        snapshot = balance.snapshot
        key = snapshot.shop_product_id
        if (
            key in seen
            or balance.allocated_quantity != proposed.pop(key, Decimal(0))
            or balance.initial_quantity - balance.allocated_quantity != balance.remaining_quantity
        ):
            raise ValueError("Phase 2 shortage balances do not reconcile with proposed transfers")
        seen.add(key)
        row = by_id.get(key, {})
        if counts[key] != 1 or (
            row.get("shop_id"), row.get("canonical_product_id"), normalize_unit(row.get("unit", ""))
        ) != (snapshot.shop_id, snapshot.canonical_product_id, snapshot.unit):
            raise ValueError("Phase 2 shortage identity does not match the network snapshot")
        if Decimal(str(row.get("shortage", -1))) != balance.initial_quantity:
            raise ValueError("Phase 2 initial shortage does not match the network snapshot")
        incoming_value = row.get("confirmed_incoming_stock")
        if incoming_value is not None:
            incoming[key] = Decimal(str(incoming_value))
        rule = rules.get(key)
        reason = None
        if not 0 <= (today - snapshot.as_of_date).days <= 2:
            reason = "stale_phase_2_snapshot"
        elif rule is None:
            reason = "missing_shop_product_deadline_or_sell_through"
        elif rule.deadline < today:
            reason = "procurement_deadline_passed"
        elif snapshot.shop_id not in budgets:
            reason = "missing_shop_budget"
        else:
            selling = Decimal(str(row.get("selling_price", 0)))
            if not selling.is_finite() or selling <= 0:
                reason = "missing_or_invalid_retail_price"
        if reason:
            issues.append(ProcurementIssue(shop_product_id=key, reason=reason))
            continue
        expected = int((selling * rule.expected_sell_through * 100).to_integral_value(rounding=ROUND_HALF_UP))
        demands[key] = Demand(balance, rule, expected, balance.remaining_quantity)
    if proposed:
        raise ValueError("Phase 2 transfer recipient has no corresponding shortage balance")
    for shop, budget in budgets.items():
        if transfer_costs[shop] > budget.budget_paise:
            issues.append(ProcurementIssue(reason=f"proposed_transfers_exceed_budget:shop:{shop}"))
    cash = {key: max(0, budget.budget_paise - transfer_costs[key]) for key, budget in budgets.items()}
    return demands, budgets, cash, incoming, issues


def match_suppliers(
    demands: dict[int, Demand], request: ProcurementRequest, today: date
) -> tuple[list[Offer], list[ProcurementIssue]]:
    offers, issues = [], []
    for key, demand in sorted(demands.items()):
        snapshot = demand.balance.snapshot
        if demand.needed <= 0:
            continue
        found = False
        for supplier in sorted(request.suppliers, key=lambda row: row.supplier_id):
            for quote in supplier.catalogue:
                if quote.canonical_product_id != snapshot.canonical_product_id:
                    continue
                found = True
                arrival = today + timedelta(days=quote.lead_days)
                reason = _rejection(demand, supplier, quote, request, today, arrival)
                if reason is None:
                    offers.append(Offer(supplier, quote, demand, arrival))
                else:
                    issues.append(ProcurementIssue(
                        supplier_id=supplier.supplier_id, quote_id=quote.quote_id,
                        shop_product_id=key, reason=reason,
                    ))
        if not found:
            issues.append(ProcurementIssue(shop_product_id=key, reason="missing_supplier_quote"))
    return offers, issues


def _rejection(demand, supplier, quote, request, today, arrival) -> str | None:
    snapshot = demand.balance.snapshot
    if quote.unit != snapshot.unit:
        return "incompatible_quote_unit"
    if is_indivisible_unit(quote.unit) and any(
        quantity % 1 for quantity in (quote.pack_size, quote.order_multiple or quote.pack_size)
    ):
        return "invalid_pack_or_multiple_for_indivisible_unit"
    if supplier.provenance == "synthetic" and not request.allow_synthetic_suppliers:
        return "synthetic_supplier_not_enabled"
    if snapshot.shop_id not in supplier.covered_shop_ids:
        return "outside_supplier_service_coverage"
    if request.minimum_reliability is not None:
        if supplier.reliability_score is None:
            return "missing_supplier_reliability"
        if supplier.reliability_score < request.minimum_reliability:
            return "supplier_reliability_below_minimum"
    if not quote.valid_from <= today <= quote.valid_until:
        return "quote_outside_validity_window"
    if arrival > demand.rule.deadline:
        return "delivery_after_deadline"
    if quote.expiry_date is None:
        if demand.rule.require_expiry or demand.rule.minimum_shelf_life_days:
            return "missing_required_expiry_date"
    elif (
        quote.expiry_date <= arrival
        or (quote.expiry_date - arrival).days < demand.rule.minimum_shelf_life_days
    ):
        return "insufficient_shelf_life"
    if request.shared_cost_basis == "weight" and quote.weight_grams_per_unit is None:
        return "missing_weight_for_cost_allocation"
    if min(ticks(quote.available_quantity), demand.maximum_ticks) < ticks(quote.pack_size):
        return "no_compatible_pack_fits"
    return None
