from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from math import ceil

from stockmesh.optimization.allocation_schemas import (
    AllocationEconomics,
    AllocationRequest,
    DeliveryWindow,
    ProductAllocationRule,
)
from stockmesh.optimization.graph import build_business_graph
from stockmesh.optimization.schemas import CandidateTransfer, NetworkRow, Rejection, SurplusStore
from stockmesh.preprocessing.units import is_indivisible_unit


TICKS_PER_UNIT = 1000
MILLIPAISE_PER_INR = 100 * TICKS_PER_UNIT


@dataclass(frozen=True)
class Position:
    store: NetworkRow
    quantity: Decimal
    lot_ticks: int

    @property
    def lots(self) -> int:
        return int(self.quantity * TICKS_PER_UNIT // self.lot_ticks)


@dataclass(frozen=True)
class UnitEconomics:
    quote: int
    inventory_cost: int
    expected_revenue: int
    freight: int
    fee: int

    @property
    def seller_profit(self) -> int:
        return self.quote - self.inventory_cost

    @property
    def buyer_profit(self) -> int:
        return self.expected_revenue - self.quote - self.freight - self.fee


@dataclass(frozen=True)
class Arc:
    candidate: CandidateTransfer
    lot_ticks: int
    minimum_lots: int
    maximum_lots: int
    unit: UnitEconomics
    fixed_freight: int
    sell_through: Decimal
    arrival: date | None

    @property
    def seller_id(self) -> int:
        return self.candidate.supplier.shop_product_id

    @property
    def buyer_id(self) -> int:
        return self.candidate.receiver.shop_product_id

    @property
    def benefit_per_lot(self) -> int:
        return (self.unit.seller_profit + self.unit.buyer_profit) * self.lot_ticks

    def economics(self, lots: int) -> AllocationEconomics:
        ticks = lots * self.lot_ticks
        subtotal = self.unit.quote * ticks
        revenue = self.unit.expected_revenue * ticks
        inventory_cost = self.unit.inventory_cost * ticks
        variable_freight = self.unit.freight * ticks
        fee = self.unit.fee * ticks
        freight = variable_freight + self.fixed_freight
        seller_profit = subtotal - inventory_cost
        buyer_profit = revenue - subtotal - freight - fee
        return AllocationEconomics(
            transfer_price_per_unit_inr=Decimal(self.unit.quote) / 100,
            transfer_subtotal_inr=_inr(subtotal),
            expected_retail_revenue_inr=_inr(revenue),
            supplier_inventory_cost_inr=_inr(inventory_cost),
            fixed_transport_inr=_inr(self.fixed_freight),
            variable_transport_inr=_inr(variable_freight),
            transport_cost_inr=_inr(freight),
            platform_fee_inr=_inr(fee),
            expected_supplier_profit_inr=_inr(seller_profit),
            expected_receiver_profit_inr=_inr(buyer_profit),
            expected_incremental_benefit_inr=_inr(seller_profit + buyer_profit),
            supplier_margin=Decimal(seller_profit) / subtotal,
            expected_receiver_margin=Decimal(buyer_profit) / revenue,
        )


@dataclass
class AllocationProblem:
    donors: dict[int, Position]
    recipients: dict[int, Position]
    arcs: list[Arc]
    rejected_rows: list[Rejection]
    rejected_candidates: list[Rejection]
    unverified_delivery: list[Rejection]
    messages: list[str]


def compile_problem(payload: Mapping, request: AllocationRequest, today: date) -> AllocationProblem:
    graph, phase_one = build_business_graph(payload, request.policy, today=today)
    problem = AllocationProblem(
        {}, {}, [], phase_one.rejected_rows, list(phase_one.rejected_pairs), [], []
    )
    windows = {
        (window.supplying_shop_product_id, window.receiving_shop_product_id): window
        for window in request.delivery_windows
    }
    default_rule = ProductAllocationRule()
    for product_id, node in sorted(graph.nodes.items()):
        store = node["store"]
        rule = request.product_rules.get(store.canonical_product_id, default_rule)
        indivisible = is_indivisible_unit(store.unit)
        lot_size = rule.lot_size or Decimal("1" if indivisible else "0.001")
        donor = isinstance(store, SurplusStore)
        quantity = (
            min(store.transferable_surplus, store.available_stock, store.current_stock - store.reserved_stock)
            if donor else store.shortage
        )
        lot_ticks = int(lot_size * TICKS_PER_UNIT)
        if indivisible and lot_ticks % TICKS_PER_UNIT:
            problem.messages.append(f"invalid_lot_size_for_indivisible_shop_product:{product_id}")
        positions = problem.donors if donor else problem.recipients
        positions[product_id] = Position(store, quantity, lot_ticks)

    for seller, buyer, data in sorted(graph.edges(data=True)):
        candidate = data["candidate"]
        rule = request.product_rules.get(candidate.supplier.canonical_product_id, default_rule)
        arc, reasons, warnings = _compile_arc(
            candidate, problem.donors[seller], problem.recipients[buyer],
            rule, windows.get((seller, buyer)), request, today,
        )
        if warnings:
            problem.unverified_delivery.append(_rejection(seller, buyer, warnings))
        if arc is None:
            problem.rejected_candidates.append(_rejection(seller, buyer, reasons))
        else:
            problem.arcs.append(arc)
    return problem


def _compile_arc(
    candidate: CandidateTransfer,
    donor: Position,
    recipient: Position,
    rule: ProductAllocationRule,
    window: DeliveryWindow | None,
    request: AllocationRequest,
    today: date,
) -> tuple[Arc | None, list[str], list[str]]:
    lot_ticks = donor.lot_ticks
    if is_indivisible_unit(candidate.supplier.unit) and lot_ticks % TICKS_PER_UNIT:
        return None, ["invalid_lot_size_for_indivisible_unit"], []
    arrival, reasons, warnings = _delivery(window, rule, today)
    sell_through = request.expected_sell_through.get(candidate.supplier.canonical_product_id)
    if sell_through is None:
        return None, [*reasons, "missing_expected_sell_through"], warnings
    if reasons:
        return None, reasons, warnings

    quote = candidate.economics.transfer_price_per_unit_inr
    unit = UnitEconomics(
        quote=_paise(quote),
        inventory_cost=_paise(candidate.supplier.procurement_cost),
        expected_revenue=_paise(candidate.receiver.selling_price * sell_through),
        freight=_paise(Decimal(str(candidate.distance_km)) * request.transport_per_unit_km_inr),
        fee=_paise(quote * request.policy.platform_fee_rate),
    )
    fixed = _paise(candidate.economics.transport_cost_inr) * TICKS_PER_UNIT
    if (
        unit.expected_revenue <= 0
        or unit.seller_profit < request.policy.minimum_supplier_margin * unit.quote
    ):
        return None, ["expected_revenue_or_supplier_margin_below_minimum"], warnings

    buyer_margin_per_lot = (
        unit.buyer_profit - request.policy.minimum_receiver_margin * unit.expected_revenue
    ) * lot_ticks
    seller_floor = request.minimum_supplier_profit_inr_by_shop.get(candidate.supplier.shop_id, 0)
    buyer_floor = request.minimum_receiver_profit_inr_by_shop.get(candidate.receiver.shop_id, 0)
    lower_bounds = [
        _lower_bound(fixed, buyer_margin_per_lot),
        _lower_bound(seller_floor * MILLIPAISE_PER_INR, unit.seller_profit * lot_ticks),
        _lower_bound(fixed + buyer_floor * MILLIPAISE_PER_INR, unit.buyer_profit * lot_ticks),
    ]
    feasible_bounds = [bound for bound in lower_bounds if bound is not None]
    if len(feasible_bounds) != len(lower_bounds):
        return None, ["profit_requirements_unattainable"], warnings
    maximum = min(donor.lots, recipient.lots, _floor_lots(candidate.quantity, lot_ticks))
    if rule.maximum_transfer is not None:
        maximum = min(maximum, _floor_lots(rule.maximum_transfer, lot_ticks))
    minimum = max(1, _ceil_lots(rule.minimum_transfer or 0, lot_ticks), *feasible_bounds)
    if maximum < minimum:
        return None, ["capacity_below_minimum_transfer_or_profit_threshold"], warnings
    return Arc(candidate, lot_ticks, minimum, maximum, unit, fixed, sell_through, arrival), [], warnings


def _delivery(
    window: DeliveryWindow | None, rule: ProductAllocationRule, today: date
) -> tuple[date | None, list[str], list[str]]:
    arrival = today + timedelta(days=window.transit_days) if window is not None else None
    reasons, warnings = [], []
    latest = window.latest_arrival_date if window else None
    expiry = window.expiry_date if window else None
    if latest is None:
        (reasons if rule.require_delivery_window else warnings).append("missing_delivery_window")
    elif arrival is not None and arrival > latest:
        reasons.append("delivery_after_latest_arrival")
    if expiry is None:
        (reasons if rule.require_expiry else warnings).append("missing_expiry_date")
    elif arrival is not None and arrival >= expiry:
        reasons.append("expires_by_arrival")
    return arrival, reasons, warnings


def _rejection(seller: int, buyer: int, reasons: list[str]) -> Rejection:
    return Rejection(
        supplying_shop_product_id=seller, receiving_shop_product_id=buyer, reasons=reasons
    )


def _floor_lots(quantity: Decimal, lot_ticks: int) -> int:
    return int(quantity * TICKS_PER_UNIT // lot_ticks)


def _ceil_lots(quantity: Decimal | int, lot_ticks: int) -> int:
    return ceil(Fraction(quantity) * TICKS_PER_UNIT / lot_ticks)


def _lower_bound(required: int | Decimal, contribution: int | Decimal) -> int | None:
    if contribution < 0 or (contribution == 0 and required > 0):
        return None
    return ceil(Fraction(required) / Fraction(contribution)) if required > 0 else 0


def _paise(amount: Decimal) -> int:
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _inr(millipaise: int) -> Decimal:
    return Decimal(millipaise) / MILLIPAISE_PER_INR
