from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from time import perf_counter

from stockmesh.optimization.allocation_problem import AllocationProblem, Arc
from stockmesh.optimization.allocation_schemas import SolverConfiguration, SolverStatus


@dataclass
class SolverOutcome:
    status: SolverStatus
    decisions: dict[int, int] = field(default_factory=dict)
    primary_status: str | None = None
    secondary_status: str | None = None
    messages: list[str] = field(default_factory=list)


def solve_greedy(problem: AllocationProblem, _: SolverConfiguration) -> SolverOutcome:
    supply = {key: position.lots for key, position in problem.donors.items()}
    demand = {key: position.lots for key, position in problem.recipients.items()}
    decisions = {}

    def rank(indexed_arc: tuple[int, Arc]):
        _, arc = indexed_arc
        lots = arc.maximum_lots
        benefit = Fraction(lots * arc.benefit_per_lot - arc.fixed_freight, lots * arc.lot_ticks)
        return -benefit, arc.seller_id, arc.buyer_id

    for index, arc in sorted(enumerate(problem.arcs), key=rank):
        lots = min(arc.maximum_lots, supply[arc.seller_id], demand[arc.buyer_id])
        if lots >= arc.minimum_lots:
            decisions[index] = lots
            supply[arc.seller_id] -= lots
            demand[arc.buyer_id] -= lots
    return SolverOutcome("FEASIBLE", decisions, messages=["greedy_has_no_optimality_guarantee"])


def solve_minimum_cost_flow(problem: AllocationProblem, _: SolverConfiguration) -> SolverOutcome:
    from ortools.graph.python.min_cost_flow import SimpleMinCostFlow

    if any(arc.fixed_freight or arc.minimum_lots > 1 for arc in problem.arcs):
        return SolverOutcome(
            "UNSUPPORTED_CONSTRAINTS",
            messages=["minimum_cost_flow_requires_zero_fixed_freight_and_no_multi_lot_minimum"],
        )

    flow = SimpleMinCostFlow()
    source, sink = 0, 1
    sellers = sorted({arc.seller_id for arc in problem.arcs})
    buyers = sorted({arc.buyer_id for arc in problem.arcs})
    seller_nodes = {key: index for index, key in enumerate(sellers, start=2)}
    buyer_nodes = {key: index for index, key in enumerate(buyers, start=2 + len(sellers))}
    for key, node in seller_nodes.items():
        flow.add_arc_with_capacity_and_unit_cost(source, node, problem.donors[key].lots, 0)
    for key, node in buyer_nodes.items():
        flow.add_arc_with_capacity_and_unit_cost(node, sink, problem.recipients[key].lots, 0)
    handles = [
        flow.add_arc_with_capacity_and_unit_cost(
            seller_nodes[arc.seller_id], buyer_nodes[arc.buyer_id],
            arc.maximum_lots, -arc.benefit_per_lot,
        )
        for arc in problem.arcs
    ]
    target = min(
        sum(problem.donors[key].lots for key in sellers),
        sum(problem.recipients[key].lots for key in buyers),
    )
    flow.set_node_supply(source, target)
    flow.set_node_supply(sink, -target)
    status = flow.solve_max_flow_with_min_cost()
    if status != flow.OPTIMAL:
        mapped = "INFEASIBLE" if status == flow.INFEASIBLE else "MODEL_INVALID"
        return SolverOutcome(mapped, primary_status=status.name)
    return SolverOutcome(
        "OPTIMAL", {index: flow.flow(handle) for index, handle in enumerate(handles) if flow.flow(handle)},
        primary_status=status.name, secondary_status=status.name,
    )


def solve_cp_sat(problem: AllocationProblem, config: SolverConfiguration) -> SolverOutcome:
    from ortools.sat.python import cp_model

    deadline = perf_counter() + config.cp_sat_time_limit_seconds
    model = cp_model.CpModel()
    donor_variables = defaultdict(list)
    recipient_variables = defaultdict(list)
    variables, quantities, benefits = [], [], []
    for index, arc in enumerate(problem.arcs):
        lots = model.new_int_var(0, arc.maximum_lots, f"lots_{index}")
        active = model.new_bool_var(f"active_{index}")
        model.add(lots <= arc.maximum_lots * active)
        model.add(lots >= arc.minimum_lots * active)
        donor_variables[arc.seller_id].append(lots)
        recipient_variables[arc.buyer_id].append(lots)
        variables.append(lots)
        quantities.append(lots * arc.lot_ticks)
        benefits.append(lots * arc.benefit_per_lot - active * arc.fixed_freight)
    for key, outgoing in donor_variables.items():
        model.add(sum(outgoing) <= problem.donors[key].lots)
    for key, incoming in recipient_variables.items():
        model.add(sum(incoming) <= problem.recipients[key].lots)

    validation = model.validate()
    if validation:
        return SolverOutcome("MODEL_INVALID", messages=[validation])
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = config.random_seed

    def solve_until_deadline():
        remaining = deadline - perf_counter()
        if remaining <= 0:
            return cp_model.UNKNOWN
        solver.parameters.max_time_in_seconds = remaining
        return solver.solve(model)

    fulfilled = sum(quantities)
    model.maximize(fulfilled)
    status = solve_until_deadline()
    primary = solver.status_name(status)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return SolverOutcome(primary, primary_status=primary)
    incumbent = _read_decisions(solver, variables)
    if status == cp_model.FEASIBLE:
        return SolverOutcome(
            "FEASIBLE", incumbent, primary_status=primary,
            messages=["primary_optimality_unproven_secondary_not_run"],
        )

    target = solver.value(fulfilled)
    model.add(fulfilled == target)
    model.maximize(sum(benefits))
    for index, variable in enumerate(variables):
        model.add_hint(variable, incumbent.get(index, 0))
    status = solve_until_deadline()
    secondary = solver.status_name(status)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return SolverOutcome(secondary, _read_decisions(solver, variables), primary, secondary)
    if status == cp_model.UNKNOWN:
        return SolverOutcome(
            "FEASIBLE", incumbent, primary, secondary,
            ["secondary_no_incumbent_returning_primary_solution"],
        )
    return SolverOutcome(secondary, primary_status=primary, secondary_status=secondary)


def _read_decisions(solver, variables) -> dict[int, int]:
    return {
        index: amount for index, variable in enumerate(variables)
        if (amount := solver.value(variable))
    }
