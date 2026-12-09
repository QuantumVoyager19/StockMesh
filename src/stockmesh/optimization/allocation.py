import logging
from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from time import perf_counter

from stockmesh.optimization.allocation_problem import (
    TICKS_PER_UNIT,
    AllocationProblem,
    Position,
    compile_problem,
)
from stockmesh.optimization.allocation_schemas import (
    AllocationDiagnostics,
    AllocationRequest,
    AllocationResult,
    AllocationTotals,
    InventoryAllocation,
    StockBalance,
    StockSnapshot,
)
from stockmesh.optimization.allocation_solvers import (
    SolverOutcome,
    solve_cp_sat,
    solve_greedy,
    solve_minimum_cost_flow,
)


logger = logging.getLogger(__name__)


def allocate_inventory(
    payload: Mapping, request: AllocationRequest, *, today: date | None = None
) -> AllocationResult:
    """Generate a read-only, solver-validated allocation from the network snapshot."""
    started = perf_counter()
    problem = compile_problem(payload, request, today or date.today())
    solve = {
        "greedy": solve_greedy,
        "minimum_cost_flow": solve_minimum_cost_flow,
        "cp_sat": solve_cp_sat,
    }[request.solver.name]

    solver_started = perf_counter()
    if not problem.arcs:
        status = "FEASIBLE" if request.solver.name == "greedy" else "OPTIMAL"
        outcome = SolverOutcome(status, messages=["no_eligible_edges"])
    elif request.solver.name != "greedy" and _exceeds_solver_range(problem):
        outcome = SolverOutcome("MODEL_INVALID", messages=["scaled_model_exceeds_safe_integer_range"])
    else:
        try:
            outcome = solve(problem, request.solver)
        except Exception as error:
            logger.exception("Allocation solver %s failed", request.solver.name)
            outcome = SolverOutcome("ERROR", messages=[f"solver_exception:{type(error).__name__}"])
    solver_time_ms = (perf_counter() - solver_started) * 1000

    allocations = []
    if outcome.status in {"OPTIMAL", "FEASIBLE"}:
        try:
            allocations = _validate_solution(problem, request, outcome.decisions)
        except ValueError as error:
            outcome.status = "ERROR"
            outcome.messages.append(f"solution_validation_failed:{error}")
    shortages = _balances(problem.recipients, allocations, role="receiver")
    surplus = _balances(problem.donors, allocations, role="supplier")
    return AllocationResult(
        solver=request.solver.name,
        status=outcome.status,
        execution_time_ms=(perf_counter() - started) * 1000,
        solver_time_ms=solver_time_ms,
        allocations=allocations,
        shortages=shortages,
        remaining_surplus=surplus,
        totals=_totals(shortages, allocations),
        diagnostics=AllocationDiagnostics(
            eligible_edges=len(problem.arcs),
            primary_status=outcome.primary_status,
            secondary_status=outcome.secondary_status,
            messages=problem.messages + outcome.messages,
            rejected_rows=problem.rejected_rows,
            rejected_candidates=problem.rejected_candidates,
            unverified_delivery=problem.unverified_delivery,
        ),
    )


def _exceeds_solver_range(problem: AllocationProblem) -> bool:
    # Leave headroom for OR-Tools' signed int64 arithmetic and internal bounds.
    return sum(
        arc.maximum_lots * (abs(arc.benefit_per_lot) + arc.lot_ticks) + arc.fixed_freight
        for arc in problem.arcs
    ) > 2**60


def _validate_solution(
    problem: AllocationProblem, request: AllocationRequest, decisions: dict[int, int]
) -> list[InventoryAllocation]:
    allocated_out = defaultdict(Decimal)
    allocated_in = defaultdict(Decimal)
    allocations = []
    if any(type(index) is not int or not 0 <= index < len(problem.arcs) for index in decisions):
        raise ValueError("unknown_candidate")
    for index, lots in sorted(decisions.items()):
        arc = problem.arcs[index]
        if type(lots) is not int or not arc.minimum_lots <= lots <= arc.maximum_lots:
            raise ValueError("invalid_lot_count")
        supplier = arc.candidate.supplier
        receiver = arc.candidate.receiver
        if (
            supplier.shop_id == receiver.shop_id
            or supplier.canonical_product_id != receiver.canonical_product_id
            or supplier.unit != receiver.unit
        ):
            raise ValueError("incompatible_candidate")
        lot = Decimal(arc.lot_ticks) / TICKS_PER_UNIT
        quantity = lots * lot
        if quantity > arc.candidate.quantity:
            raise ValueError("quantity_exceeds_graph_capacity")
        allocated_out[arc.seller_id] += quantity
        allocated_in[arc.buyer_id] += quantity
        if allocated_out[arc.seller_id] > problem.donors[arc.seller_id].quantity:
            raise ValueError("donor_overallocated")
        if allocated_in[arc.buyer_id] > problem.recipients[arc.buyer_id].quantity:
            raise ValueError("recipient_overallocated")

        economics = arc.economics(lots)
        if (
            economics.expected_supplier_profit_inr
            < request.minimum_supplier_profit_inr_by_shop.get(supplier.shop_id, 0)
            or economics.expected_receiver_profit_inr
            < request.minimum_receiver_profit_inr_by_shop.get(receiver.shop_id, 0)
            or economics.supplier_margin < request.policy.minimum_supplier_margin
            or economics.expected_receiver_margin < request.policy.minimum_receiver_margin
        ):
            raise ValueError("profit_floor_violated")
        allocations.append(
            InventoryAllocation(
                supplier=StockSnapshot.model_validate(supplier.model_dump()),
                receiver=StockSnapshot.model_validate(receiver.model_dump()),
                quantity=quantity,
                lot_size=lot,
                distance_km=arc.candidate.distance_km,
                expected_sell_through=arc.sell_through,
                expected_arrival_date=arc.arrival,
                economics=economics,
                demo_only=arc.candidate.demo_only,
            )
        )
    return allocations


def _balances(
    positions: dict[int, Position], allocations: list[InventoryAllocation], *, role: str
) -> list[StockBalance]:
    allocated = defaultdict(Decimal)
    for allocation in allocations:
        allocated[getattr(allocation, role).shop_product_id] += allocation.quantity
    return [
        StockBalance(
            snapshot=StockSnapshot.model_validate(position.store.model_dump()),
            initial_quantity=position.quantity,
            allocated_quantity=allocated[key],
            remaining_quantity=position.quantity - allocated[key],
            below_lot_quantity=position.quantity
            - Decimal(position.lots * position.lot_ticks) / TICKS_PER_UNIT,
        )
        for key, position in positions.items()
    ]


def _totals(shortages: list[StockBalance], allocations: list[InventoryAllocation]) -> AllocationTotals:
    fulfilled, unfulfilled = defaultdict(Decimal), defaultdict(Decimal)
    for balance in shortages:
        fulfilled[balance.snapshot.unit] += balance.allocated_quantity
        unfulfilled[balance.snapshot.unit] += balance.remaining_quantity
    economics = [allocation.economics for allocation in allocations]
    return AllocationTotals(
        fulfilled_quantity_by_unit=dict(fulfilled),
        unfulfilled_quantity_by_unit=dict(unfulfilled),
        transport_cost_inr=sum(item.transport_cost_inr for item in economics),
        platform_fee_inr=sum(item.platform_fee_inr for item in economics),
        expected_supplier_profit_inr=sum(item.expected_supplier_profit_inr for item in economics),
        expected_receiver_profit_inr=sum(item.expected_receiver_profit_inr for item in economics),
        expected_incremental_benefit_inr=sum(item.expected_incremental_benefit_inr for item in economics),
    )
